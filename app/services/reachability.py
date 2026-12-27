"""
設備可達性：定時 Ping 清冊裡的設備，只在狀態改變時寫資料庫。

一個專案一次請求（一次專案只有一個廠區）。200 台設備在狀態穩定時，
每一輪是 1 次查詢 + 0 次寫入。
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import TenantGroup
from app.core.timezone import now_utc
from app.db.models import Device, MaintenanceConfig

logger = logging.getLogger(__name__)

PingFn = Callable[[TenantGroup, list[str]], Awaitable[dict[str, bool]]]
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def _default_ping(
    tenant_group: TenantGroup, addresses: list[str],
) -> dict[str, bool]:
    from app.services.ping_service import ping_addresses

    return await ping_addresses(tenant_group, addresses)


def _default_session_factory() -> AbstractAsyncContextManager[AsyncSession]:
    from app.db.base import get_session_context

    return get_session_context()


async def refresh_reachability(
    maintenance_id: str,
    *,
    session_factory: SessionFactory | None = None,
    ping: PingFn | None = None,
) -> dict[str, int]:
    """Ping 一個專案的所有未下線設備，回寫有變化的。

    Ping 服務沒有回答的 IP 維持原狀（不知道 ≠ 不通）。

    Returns:
        {"pinged": 送出的 IP 數, "answered": 有回答的, "changed": 狀態改變的}
    """
    factory = session_factory or _default_session_factory
    do_ping = ping or _default_ping

    # 讀完就釋放連線，等 Ping 回應時不佔用資料庫
    async with factory() as session:
        fab = (
            await session.execute(
                select(MaintenanceConfig.tenant_group).where(
                    MaintenanceConfig.maintenance_id == maintenance_id,
                )
            )
        ).scalar_one_or_none()
        rows = (
            await session.execute(
                select(Device.id, Device.ip_address, Device.is_reachable).where(
                    Device.maintenance_id == maintenance_id,
                )
            )
        ).all()

    stats = {"pinged": len(rows), "answered": 0, "changed": 0}
    if fab is None or not rows:
        return stats

    answers = await do_ping(TenantGroup(fab), [ip for _, ip, _ in rows])
    stats["answered"] = len(answers)

    changed: dict[bool, list[int]] = {True: [], False: []}
    for device_id, ip, previous in rows:
        current = answers.get(ip)
        if current is not None and current != previous:
            changed[current].append(device_id)

    stats["changed"] = len(changed[True]) + len(changed[False])
    if not stats["changed"]:
        return stats

    now = now_utc().replace(tzinfo=None)
    async with factory() as session:
        for state, ids in changed.items():
            if ids:
                await session.execute(
                    update(Device)
                    .where(Device.id.in_(ids))
                    .values(is_reachable=state, last_ping_at=now)
                )

    logger.info(
        "Reachability %s: %d up, %d down (of %d)",
        maintenance_id, len(changed[True]), len(changed[False]), len(rows),
    )
    return stats
