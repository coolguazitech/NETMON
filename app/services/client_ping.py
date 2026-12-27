"""
Client Ping：定時 Ping 專案 MAC 清單裡有 IP 的 Client，結果存入 ping 紀錄。

只負責採集。案件上的 Ping 狀態由 Client 拼裝統一更新。
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from app.core.enums import TenantGroup
from app.parsers.protocols import PingResultData

logger = logging.getLogger(__name__)


async def ping_clients(maintenance_id: str) -> int:
    """Ping 一個專案的所有 Client IP。回傳取得結果的 IP 數。"""
    from app.db.base import get_session_context
    from app.db.models import MaintenanceMacList
    from app.repositories.typed_records import get_typed_repo
    from app.services.ping_service import ping_addresses

    # 讀完就釋放連線，等 Ping 回應時不佔用資料庫
    async with get_session_context() as session:
        rows = (
            await session.execute(
                select(
                    MaintenanceMacList.ip_address, MaintenanceMacList.tenant_group,
                ).where(
                    MaintenanceMacList.maintenance_id == maintenance_id,
                    MaintenanceMacList.ip_address.is_not(None),
                )
            )
        ).all()

    groups: dict[TenantGroup, set[str]] = {}
    for ip, tenant_group in rows:
        if ip and ip.strip():
            groups.setdefault(tenant_group or TenantGroup.F18, set()).add(ip)

    answered = 0
    for tenant_group, ips in groups.items():
        # Client 對單一封包遺失比較敏感（省電、Wi-Fi），維持原本的 1 次
        results = await ping_addresses(tenant_group, sorted(ips), count=1)
        if not results:
            continue
        answered += len(results)
        async with get_session_context() as session:
            await get_typed_repo("nms_ping", session).save_batch(
                switch_hostname=f"__CLIENT_PING_{tenant_group.value}__",
                raw_data=None,
                parsed_items=[
                    PingResultData(target=ip, is_reachable=ok)
                    for ip, ok in sorted(results.items())
                ],
                maintenance_id=maintenance_id,
            )
        logger.debug(
            "client_ping %s/%s: %d of %d answered",
            maintenance_id, tenant_group.value, len(results), len(ips),
        )
    return answered
