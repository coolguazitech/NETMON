"""
Client 快照 API：每次撈取留下的快照逐欄列出，最需要注意的 Client 排最前。
"""
from __future__ import annotations

import csv
import io
from datetime import datetime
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


class ColumnFilters:
    """各欄位自己的篩選條件（清單、匯出、「選取全部符合的」共用）。"""

    def __init__(
        self,
        mac: str = Query("", max_length=64, description="MAC 包含"),
        ip: str = Query("", max_length=64, description="IP 包含"),
        has_ip: str = Query("", description="yes / no"),
        switch: str = Query("", max_length=255, description="交換器名稱包含"),
        interface: str = Query("", max_length=128, description="介面包含"),
        ping: str = Query("", description="ok / fail / none"),
        changed: str = Query("", description="any / link / speed / duplex / vlan / acl"),
        place: str = Query("", description="moved / uncertain / suspect / outside / missing"),
        talk: str = Query("", description="watched / noted"),
        skipped_by: str = Query("", description="system / user"),
        blank: str = Query("", description="any：基準和現在都沒有值的指標"),
    ) -> None:
        try:
            self.values = client_timeline.clean_filters({
                "mac": mac, "ip": ip, "has_ip": has_ip, "switch": switch,
                "interface": interface, "ping": ping, "changed": changed, "place": place,
                "talk": talk, "skipped_by": skipped_by, "blank": blank,
            })
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e


@router.get("/{maintenance_id}")
async def list_clients(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    column: Annotated[ColumnFilters, Depends()],
    search: str = Query("", description="全部欄位一起搜；空白隔開的每個字都要有"),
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
        watcher_key=_watcher(user)[0], filters=column.values,
    )


@router.get("/{maintenance_id}/ids")
async def list_client_ids(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    column: Annotated[ColumnFilters, Depends()],
    search: str = Query(""),
    status: str = Query(""),
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, list[int]]:
    """符合條件的每一個客戶端（不只這一頁）：整批通過、略過時用。"""
    check_maintenance_access(user, maintenance_id)
    if status and status not in client_timeline.FILTERS:
        raise HTTPException(status_code=400, detail="不認得的狀態")
    return {
        "client_ids": await client_timeline.matching_ids(
            session, maintenance_id, search=search, status=status, filters=column.values,
        ),
    }


@router.get("/{maintenance_id}/export-csv")
async def export_csv(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    column: Annotated[ColumnFilters, Depends()],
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
        filters=column.values,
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
    client_ids: list[int] = Field(min_length=1, max_length=20000)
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




_set_ignored = client_timeline.set_ignored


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


class BaselineIn(BaseModel):
    client_ids: list[int] = Field(min_length=1, max_length=20000)
    # 哪一張快照（清單回傳的 times 裡的時間）；不給 = 最新的那張
    at: datetime | None = None
    # True：不選了，回到系統自己抓的那一版
    auto: bool = False


@router.put("/{maintenance_id}/baseline")
async def put_baseline(
    maintenance_id: str,
    body: BaselineIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """負責人替幾個客戶端選一張快照當基準：之後拿它和現在比。

    選「最新的那張」就等於「現在這個樣子是對的」。之後可以再改，或回到系統抓的。
    按幾次、幾個人同時按，結果都一樣。
    """
    from app.services import client_accept, client_assembly
    from app.services.system_log import audit

    check_maintenance_access(user, maintenance_id)
    ids = sorted(set(body.client_ids))
    # 和背景的客戶端拼裝錯開：它也會寫基準
    async with client_assembly.lock_for(maintenance_id):
        if body.auto:
            changed = await client_accept.restore(session, maintenance_id, ids)
            await audit(
                user, f"{changed} 個客戶端的基準改回系統自己抓的",
                maintenance_id=maintenance_id, module="clients",
            )
            return {"changed": changed, "skipped": 0}
        try:
            changed, skipped = await client_accept.choose(
                session, maintenance_id, ids, user.get("username"), body.at,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    when = body.at.strftime("%m/%d %H:%M") + " 的快照" if body.at else "最新的快照"
    await audit(
        user, f"把 {changed} 個客戶端的基準改成{when}"
        + (f"（{skipped} 個不在那張快照裡，沒改）" if skipped else ""),
        maintenance_id=maintenance_id, module="clients",
    )
    return {"changed": changed, "skipped": skipped}


class LivePingOut(BaseModel):
    ip: str | None
    # ok / fail / none（沒有 IP、或 Ping 服務沒回答）
    ping: str


@router.post("/{maintenance_id}/{client_id}/ping")
async def ping_now(
    maintenance_id: str,
    client_id: int,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> LivePingOut:
    """現在 Ping 這一個客戶端一次（明細裡的即時 Ping 用）。不存、不影響判定。"""
    from app.core.enums import TenantGroup
    from app.db.models import MaintenanceMacList
    from app.services.ping_service import ping_addresses

    check_maintenance_access(user, maintenance_id)
    client = await session.get(MaintenanceMacList, client_id)
    if client is None or client.maintenance_id != maintenance_id:
        raise HTTPException(status_code=404, detail="客戶端不存在")
    ip = (client.ip_address or "").strip()
    if not ip:
        return LivePingOut(ip=None, ping="none")
    group = client.tenant_group or TenantGroup.F18
    await session.close()  # 等 Ping 回應時不佔用資料庫連線
    results = await ping_addresses(group, [ip])
    return LivePingOut(ip=ip, ping={True: "ok", False: "fail"}.get(results.get(ip), "none"))


@router.put("/{maintenance_id}/{client_id}/ignore")
async def put_ignore(
    maintenance_id: str,
    client_id: int,
    body: IgnoreIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, bool]:
    """略過一個 Client：排到最後面，照常監控，不算在驗收裡。可以再取消。"""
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
