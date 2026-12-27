"""
Dashboard API endpoints.

提供 Dashboard 所需的數據和前端配置。
"""
from __future__ import annotations

from typing import Any, Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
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
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """單一驗收項目的明細：每台設備的結果（不通過、待確認、被略過的，以及通過的）。"""
    check_maintenance_access(user, maintenance_id)
    report = await acceptance.evaluate(session, maintenance_id)
    check = report["checks"].get(indicator_type)
    if check is None:
        return {"error": f"Unknown indicator type: {indicator_type}"}
    return {
        "indicator_type": indicator_type,
        "maintenance_id": maintenance_id,
        **{k: v for k, v in check.items() if k not in ("items", "passed")},
        # failures 沿用舊欄位名稱；每一列的 state 是 fail 或 pending
        "failures": check["items"],
        "passed": sorted(check["passed"], key=lambda u: u["device"].lower()),
    }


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
