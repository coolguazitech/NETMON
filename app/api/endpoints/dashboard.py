"""
Dashboard API endpoints.

提供 Dashboard 所需的數據和前端配置。
"""
from __future__ import annotations

from typing import Any, Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.base import get_async_session
from app.db.models import Device
from app.services import acceptance, history
from app.api.endpoints.auth import check_maintenance_access, get_current_user, require_write

router = APIRouter()  # 不要在這裡設置 prefix


@router.get("/config/frontend")
async def get_frontend_config(
    _user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    """
    獲取前端配置參數。

    Returns:
        dict: 前端所需的配置參數
            - polling_interval_seconds: 前端 polling 間隔（秒）
            - checkpoint_interval_minutes: Checkpoint 快照週期（分鐘）
            - collection_interval_seconds: 後端資料採集間隔（秒）
    """
    return {
        "polling_interval_seconds": settings.frontend_polling_interval_seconds,
        "checkpoint_interval_minutes": settings.checkpoint_interval_minutes,
        "collection_interval_seconds": settings.collection_interval_seconds,
    }


@router.get("/maintenance/{maintenance_id}/summary")
async def get_maintenance_summary(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """
    獲取維護作業的指標摘要。

    用於 Dashboard 上方的快速概覽。

    Args:
        maintenance_id: 維護作業 ID
        session: 資料庫 session

    Returns:
        dict: 包含各指標通過率和整體統計
    """
    check_maintenance_access(user, maintenance_id)
    return await acceptance.dashboard_summary(session, maintenance_id)


@router.get("/maintenance/{maintenance_id}/history")
async def get_maintenance_history(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    hours: Annotated[int, Query(ge=0, le=24 * 365)] = 6,
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """這段時間的驗收統計（趨勢圖用）。hours = 0 是全部。"""
    check_maintenance_access(user, maintenance_id)
    return {
        "points": await history.points(session, maintenance_id, hours),
        "interval_seconds": history.RECORD_SECONDS,
    }


@router.get("/maintenance/{maintenance_id}/indicator/{indicator_type}/details")
async def get_indicator_details(
    maintenance_id: str,
    indicator_type: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    tab: Annotated[str, Query(description="fail / pending / passed / skipped / all；不給就自己挑")] = "",
    q: Annotated[str, Query(max_length=200, description="搜尋設備、IP、細項或原因")] = "",
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=2000)] = 50,
    group: Annotated[str, Query(description="device = 一台設備收成一列")] = "",
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """單一驗收項目的明細，一頁一頁給。

    一列是一個驗收單位：光模組、介面錯誤是一個介面，電源、風扇是一顆，
    其餘是一台設備。
    """
    check_maintenance_access(user, maintenance_id)
    report = await acceptance.shared_report(session, maintenance_id)
    check = report["checks"].get(indicator_type)
    if check is None:
        return {"error": f"Unknown indicator type: {indicator_type}"}
    if group == "device":
        rolled = list(acceptance.by_device(check).values())
        check = {
            **check,
            "items": [u for u in rolled if u["state"] != acceptance.PASS],
            "passed": [u for u in rolled if u["state"] == acceptance.PASS],
        }
    shown_tab, counts, units = acceptance.select_units(check, tab, q)
    total = len(units)
    pages = max(1, -(-total // limit))
    page = min(page, pages)
    return {
        "indicator_type": indicator_type,
        "maintenance_id": maintenance_id,
        **{k: v for k, v in check.items() if k not in ("items", "passed")},
        "tab": shown_tab,
        "tabs": counts,
        "total": total,
        "page": page,
        "limit": limit,
        "items": [
            {**u, "key": acceptance.unit_key(u)}
            for u in units[(page - 1) * limit: page * limit]
        ],
    }


class UnitRef(BaseModel):
    device_id: int
    part: str = Field("", max_length=200)


class IgnoreUnitsIn(BaseModel):
    ignored: bool
    # 指定哪幾個單位；不給就是「符合 tab 和 q 的全部」
    units: list[UnitRef] | None = Field(None, max_length=20000)
    tab: str = ""
    q: str = Field("", max_length=200)


@router.put("/maintenance/{maintenance_id}/indicator/{indicator_type}/ignore")
async def put_ignore_units(
    maintenance_id: str,
    indicator_type: str,
    body: IgnoreUnitsIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """一次略過（或取消略過）好幾個驗收單位：可以只略過某台設備的某個介面。"""
    check_maintenance_access(user, maintenance_id)
    report = await acceptance.evaluate(session, maintenance_id)
    check = report["checks"].get(indicator_type)
    if check is None:
        raise HTTPException(status_code=400, detail=f"不認得的驗收項目：{indicator_type}")
    everything = [*check["items"], *check["passed"]]
    if body.units is None:
        if body.tab not in acceptance.TABS:
            raise HTTPException(status_code=400, detail="不認得的分頁")
        _, _, targets = acceptance.select_units(check, body.tab, body.q)
    else:
        wanted = {(u.device_id, u.part) for u in body.units}
        targets = [u for u in everything if (u["device_id"], u.get("part") or "") in wanted]
    changed = await acceptance.set_ignored(
        session, maintenance_id, indicator_type, targets, body.ignored, everything,
    )
    await session.commit()
    if changed:
        from app.services.system_log import audit

        devices = len({u["device_id"] for u in targets})
        await audit(
            user,
            f"「{check['title']}」{'略過' if body.ignored else '取消略過'} {changed} 項"
            f"（{devices} 台設備）",
            maintenance_id=maintenance_id, module="acceptance",
        )
    return {"changed": changed}


class TrackUnitsIn(BaseModel):
    tracked: bool
    units: list[UnitRef] = Field(min_length=1, max_length=20000)


@router.put("/maintenance/{maintenance_id}/indicator/{indicator_type}/track")
async def put_unit_tracking(
    maintenance_id: str,
    indicator_type: str,
    body: TrackUnitsIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """關注（或取消關注）幾個驗收單位：關注的固定排在最上面，不影響判定。"""
    check_maintenance_access(user, maintenance_id)
    if indicator_type not in acceptance.CHECK_KEYS:
        raise HTTPException(status_code=400, detail=f"不認得的驗收項目：{indicator_type}")
    changed = await acceptance.set_tracked(
        session, maintenance_id, indicator_type,
        [{"device_id": u.device_id, "part": u.part} for u in body.units], body.tracked,
    )
    await session.commit()
    return {"changed": changed}


@router.put("/maintenance/{maintenance_id}/device/{device_ref}/toggle-ignore/{indicator_type}")
async def toggle_device_ignore(
    maintenance_id: str,
    device_ref: str,
    indicator_type: str,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """切換某台設備在某個驗收項目的忽略狀態。device_ref 是設備 id、hostname 或 IP。"""
    check_maintenance_access(user, maintenance_id)
    stmt = select(Device).where(Device.maintenance_id == maintenance_id)
    if device_ref.isascii() and device_ref.isdigit() and len(device_ref) <= 9:
        stmt = stmt.where(Device.id == int(device_ref))
    else:
        stmt = stmt.where(
            or_(Device.hostname == device_ref, Device.ip_address == device_ref)
        )
    device = (await session.execute(stmt)).scalars().first()
    if not device:
        raise HTTPException(status_code=404, detail=f"找不到設備: {device_ref}")
    try:
        ignored = await acceptance.toggle_ignore(session, device, indicator_type)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await session.commit()
    from app.services.system_log import audit

    title = dict(acceptance.CHECKS).get(indicator_type, indicator_type)
    await audit(
        user,
        f"設備 {device.hostname or device.ip_address}：「{title}」{'不列入驗收' if ignored else '重新列入驗收'}",
        maintenance_id=maintenance_id, module="acceptance",
    )
    return {
        "device_id": device.id,
        "hostname": device.hostname,
        "indicator_type": indicator_type,
        "ignored": ignored,
    }
