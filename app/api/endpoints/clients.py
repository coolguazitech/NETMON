"""
Client 快照 API：每次撈取留下的快照逐欄列出，最需要注意的 Client 排最前。
"""
from __future__ import annotations

import csv
import io
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.endpoints.auth import (
    check_maintenance_access,
    get_current_user,
    require_write,
)
from app.core.enums import CaseStatus
from app.db.base import get_async_session
from app.db.models import Case
from app.services import client_timeline

router = APIRouter(prefix="/clients", tags=["Clients"])


@router.get("/{maintenance_id}")
async def list_clients(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    search: str = Query("", description="搜尋 MAC、IP 或說明"),
    status: str = Query(
        "", description="ping_fail / lost / unseen / changed / ok / new / ignored",
    ),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    columns: int = Query(12, ge=1, le=60, description="列出最近幾次快照"),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    check_maintenance_access(user, maintenance_id)
    if status and status not in client_timeline.FILTERS:
        raise HTTPException(status_code=400, detail="不認得的狀態")
    return await client_timeline.list_clients(
        session, maintenance_id,
        search=search, status=status, page=page, limit=limit, columns=columns,
    )


@router.get("/{maintenance_id}/export-csv")
async def export_csv(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    search: str = Query(""),
    status: str = Query(""),
    history: bool = Query(False, description="True = 每次快照各一列"),
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """匯出 Client：預設每個 Client 一列（最新狀況），history=true 則每次快照一列。"""
    check_maintenance_access(user, maintenance_id)
    if status and status not in client_timeline.FILTERS:
        raise HTTPException(status_code=400, detail="不認得的狀態")
    table = await client_timeline.export_table(
        session, maintenance_id, search=search, status=status, history=history,
    )
    output = io.StringIO()
    csv.writer(output).writerows(table)
    name = "client_snapshots" if history else "clients"
    return Response(
        content="\ufeff" + output.getvalue(),  # BOM：Excel 才會當成 UTF-8
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.csv"',
        },
    )


@router.get("/{maintenance_id}/{client_id}")
async def client_detail(
    maintenance_id: str,
    client_id: int,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    check_maintenance_access(user, maintenance_id)
    detail = await client_timeline.client_detail(session, maintenance_id, client_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="客戶端不存在")
    return detail


class IgnoreIn(BaseModel):
    ignored: bool


class IgnoreManyIn(BaseModel):
    client_ids: list[int] = Field(min_length=1, max_length=5000)
    ignored: bool


def _set_ignored(case: Case, ignored: bool) -> bool:
    """改一個案件的略過狀態；回傳有沒有真的改到。"""
    if ignored:
        if case.status == CaseStatus.IGNORED:
            return False
        case.status_before_ignore = case.status.value
        case.status = CaseStatus.IGNORED
        return True
    if case.status != CaseStatus.IGNORED:
        return False
    try:
        case.status = CaseStatus(case.status_before_ignore or "")
    except ValueError:
        case.status = CaseStatus.ASSIGNED if case.assignee else CaseStatus.UNASSIGNED
    case.status_before_ignore = None
    return True


@router.put("/{maintenance_id}/ignore")
async def put_ignore_many(
    maintenance_id: str,
    body: IgnoreManyIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """一次略過（或取消略過）好幾個 Client：整區要下線的機台不用一個一個點。"""
    check_maintenance_access(user, maintenance_id)
    changed = 0
    ids = sorted(set(body.client_ids))
    for start in range(0, len(ids), 500):
        cases = (
            await session.execute(
                select(Case).where(
                    Case.maintenance_id == maintenance_id,
                    Case.client_id.in_(ids[start:start + 500]),
                )
            )
        ).scalars().all()
        changed += sum(_set_ignored(case, body.ignored) for case in cases)
    await session.commit()
    from app.services.system_log import audit

    await audit(
        user, f"{'略過' if body.ignored else '取消略過'} {changed} 個客戶端",
        maintenance_id=maintenance_id, module="clients",
    )
    return {"changed": changed}


@router.put("/{maintenance_id}/{client_id}/ignore")
async def put_ignore(
    maintenance_id: str,
    client_id: int,
    body: IgnoreIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, bool]:
    """略過一個 Client：不列入驗收（例如本來就要下線的機台）。可以再取消。"""
    check_maintenance_access(user, maintenance_id)
    case = (
        await session.execute(
            select(Case).where(
                Case.maintenance_id == maintenance_id, Case.client_id == client_id,
            )
        )
    ).scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=404, detail="客戶端不存在")
    _set_ignored(case, body.ignored)
    await session.commit()
    from app.db.models import MaintenanceMacList
    from app.services.system_log import audit

    client = await session.get(MaintenanceMacList, client_id)
    label = (client.ip_address or client.mac_address) if client else f"#{client_id}"
    await audit(
        user, f"{'略過' if body.ignored else '取消略過'}客戶端 {label}",
        maintenance_id=maintenance_id, module="clients",
    )
    return {"ignored": body.ignored}
