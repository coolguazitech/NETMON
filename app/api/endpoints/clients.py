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
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.api.endpoints.auth import (
    check_maintenance_access,
    get_current_user,
    require_write,
)
from app.core.enums import CaseStatus
from app.db.base import get_async_session
from app.db.models import Case, CaseWatch
from app.services import client_timeline

router = APIRouter(prefix="/clients", tags=["Clients"])


@router.get("/{maintenance_id}")
async def list_clients(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    search: str = Query("", description="搜尋 MAC、IP 或說明"),
    status: str = Query(
        "", description="fail / pending / ok / ignored",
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
        watcher_key=_watcher(user)[0],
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
    detail = await client_timeline.client_detail(
        session, maintenance_id, client_id, watcher_key=_watcher(user)[0],
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="客戶端不存在")
    return detail


class IgnoreIn(BaseModel):
    ignored: bool


class WatchIn(BaseModel):
    watching: bool


class IgnoreManyIn(BaseModel):
    client_ids: list[int] = Field(min_length=1, max_length=5000)
    ignored: bool


def _watcher(user: dict[str, Any]) -> tuple[str, str]:
    """(認人的鍵, 顯示的名字)。訪客沒取名字就是空的。"""
    if user.get("user_id") is not None:
        return f"u:{user['user_id']}", str(user.get("display_name") or user.get("username") or "")
    name = user.get("guest_name") or ""
    return (f"g:{name}", str(user.get("display_name") or "")) if name else ("", "")


async def _case(session: AsyncSession, maintenance_id: str, client_id: int) -> Case:
    case = (
        await session.execute(
            select(Case).where(
                Case.maintenance_id == maintenance_id, Case.client_id == client_id,
            )
        )
    ).scalar_one_or_none()
    if case is None:
        raise HTTPException(status_code=404, detail="客戶端不存在")
    return case


@router.put("/{maintenance_id}/{client_id}/watch")
async def put_watch(
    maintenance_id: str,
    client_id: int,
    body: WatchIn,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """自己認領關注（或取消）：誰都可以，訪客要先取名字。按幾次結果都一樣。"""
    key, name = _watcher(user)
    if not key:
        raise HTTPException(status_code=400, detail="訪客請先取個名字再關注")
    case = await _case(session, maintenance_id, client_id)
    if body.watching:
        session.add(CaseWatch(case_id=case.id, watcher_key=key, watcher_name=name))
        try:
            await session.commit()
        except IntegrityError:  # 另一個分頁同時也按了：已經在關注，不算錯
            await session.rollback()
    else:
        await session.execute(
            delete(CaseWatch).where(CaseWatch.case_id == case.id, CaseWatch.watcher_key == key)
        )
        await session.commit()
    case = await _case(session, maintenance_id, client_id)
    return await client_timeline.case_follow(session, case, key)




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


class RemoveIn(BaseModel):
    client_ids: list[int] = Field(min_length=1, max_length=5000)


@router.post("/{maintenance_id}/remove")
async def remove_many(
    maintenance_id: str,
    body: RemoveIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """從清單移除客戶端，紀錄、備註、關注一起刪掉。

    還接在清單裡的設備上的，下一輪撈取會被重新發現、當成新的客戶端；
    不想再看到它請改用「略過」。
    """
    from app.services import inventory
    from app.services.system_log import audit

    check_maintenance_access(user, maintenance_id)
    from app.services import client_assembly

    # 和背景的客戶端拼裝錯開：它正在替這些客戶端寫紀錄時不能同時刪
    async with client_assembly.lock_for(maintenance_id):
        removed = await inventory.remove_clients(session, maintenance_id, body.client_ids)
        await session.commit()
    await audit(
        user, f"從清單移除 {removed} 個客戶端",
        maintenance_id=maintenance_id, module="clients", level="WARNING",
    )
    return {"removed": removed}


class AcceptIn(BaseModel):
    client_ids: list[int] = Field(min_length=1, max_length=5000)
    accepted: bool


@router.put("/{maintenance_id}/accept")
async def put_accept(
    maintenance_id: str,
    body: AcceptIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """負責人把幾個客戶端現在的樣子記成通過（或復原成系統自己的判定）。

    接受的是當下的狀態：之後再變要再確認一次。復原時連略過一起取消。
    按幾次、幾個人同時按，結果都一樣。
    """
    from app.services import client_accept
    from app.services.system_log import audit

    check_maintenance_access(user, maintenance_id)
    ids = sorted(set(body.client_ids))
    if body.accepted:
        changed = await client_accept.accept(session, maintenance_id, ids, user.get("username"))
        await audit(
            user, f"把 {changed} 個客戶端現在的狀態記成通過",
            maintenance_id=maintenance_id, module="clients",
        )
        return {"changed": changed}
    changed = await client_accept.restore(session, maintenance_id, ids)
    unskipped = 0
    for start in range(0, len(ids), 500):
        cases = (
            await session.execute(
                select(Case).where(
                    Case.maintenance_id == maintenance_id,
                    Case.client_id.in_(ids[start:start + 500]),
                )
            )
        ).scalars().all()
        unskipped += sum(_set_ignored(case, False) for case in cases)
    await session.commit()
    await audit(
        user, f"復原客戶端：取消 {changed} 個人工通過、{unskipped} 個略過",
        maintenance_id=maintenance_id, module="clients",
    )
    return {"changed": changed + unskipped}


@router.put("/{maintenance_id}/{client_id}/ignore")
async def put_ignore(
    maintenance_id: str,
    client_id: int,
    body: IgnoreIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, bool]:
    """略過一個 Client：只是排到最後面，照常監控、照常驗收。可以再取消。"""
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
