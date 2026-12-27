"""
驗收統計的歷史：每隔一段時間記一筆當時的數字，總覽的趨勢圖用。

只記數量，不記是哪幾台；趨勢圖畫的是通過率怎麼變、什麼時候出現不通過。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import get_session_context
from app.db.models import AcceptanceHistory
from app.services import acceptance

RECORD_SECONDS = 600
KEEP_DAYS = 30
# 一張圖最多畫幾個點；多的平均抽樣
MAX_POINTS = 144


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def record(maintenance_id: str) -> None:
    """記下這個專案現在的驗收統計，順便清掉太舊的。"""
    async with get_session_context() as session:
        report = await acceptance.evaluate(session, maintenance_id)
        clients, overall = report["clients"], report["overall"]
        now = _now()
        session.add(AcceptanceHistory(
            maintenance_id=maintenance_id, recorded_at=now,
            client_total=clients.get("total", 0),
            client_pass=clients.get("ok", 0) + clients.get("moved", 0),
            client_fail=clients.get("fail", 0),
            client_pending=clients.get("pending", 0) or 0,
            device_total=overall.get("total_count", 0),
            device_pass=overall.get("pass_count", 0),
            device_fail=overall.get("fail_count", 0),
            device_pending=overall.get("pending_count", 0),
        ))
        await session.execute(
            delete(AcceptanceHistory).where(
                AcceptanceHistory.maintenance_id == maintenance_id,
                AcceptanceHistory.recorded_at < now - timedelta(days=KEEP_DAYS),
            )
        )
        await session.commit()


def _rate(passed: int, total: int) -> float | None:
    """沒有東西可以驗收時沒有通過率（不是 0%）。"""
    return round(passed * 100 / total, 1) if total else None


async def points(
    session: AsyncSession, maintenance_id: str, hours: int = 0,
) -> list[dict[str, Any]]:
    """這段時間的紀錄，由舊到新。hours = 0 是全部。"""
    query = select(AcceptanceHistory).where(
        AcceptanceHistory.maintenance_id == maintenance_id,
    )
    if hours:
        query = query.where(AcceptanceHistory.recorded_at >= _now() - timedelta(hours=hours))
    rows = (
        await session.execute(query.order_by(AcceptanceHistory.recorded_at))
    ).scalars().all()
    if len(rows) > MAX_POINTS:
        step = len(rows) / MAX_POINTS
        picked = [rows[int(i * step)] for i in range(MAX_POINTS - 1)]
        rows = picked + [rows[-1]]  # 最新的一筆一定要在
    return [
        {
            "at": row.recorded_at.isoformat(timespec="seconds"),
            "client_rate": _rate(row.client_pass, row.client_total),
            "client_fail": row.client_fail, "client_pending": row.client_pending,
            "client_total": row.client_total,
            "device_rate": _rate(row.device_pass, row.device_total),
            "device_fail": row.device_fail, "device_pending": row.device_pending,
            "device_total": row.device_total,
        }
        for row in rows
    ]
