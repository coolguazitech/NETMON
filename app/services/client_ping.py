"""
Client Ping：每次快照時 Ping 專案 MAC 清單裡有 IP 的 Client，結果存入 ping 紀錄。

不是一直在跑：一次快照 Ping 一輪，每個 IP 打好幾個封包，收到的比例夠高才算通
（偶爾掉封包、網路抖一下不會被當成通，紅燈才有意義）。案件上的 Ping 狀態由
Client 拼裝統一更新。要盯著某一個客戶端看，用明細裡的即時 Ping。
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from app.core.enums import TenantGroup
from app.parsers.protocols import PingResultData

logger = logging.getLogger(__name__)

# 一次快照每個 IP 打幾個封包、每個等多久、收到幾成才算通
PACKETS = 20
PACKET_TIMEOUT = 1.0
MIN_RATIO = 0.95


# 每個專案上一次的結果是哪一種；變了才寫一筆系統紀錄
_last_outcome: dict[tuple[str, str], str] = {}


async def _note(
    maintenance_id: str, tenant_group: TenantGroup, asked: int, results: dict[str, bool],
) -> None:
    """Client Ping 的結果寫進系統紀錄：沒有網址、沒有回答、全部不通都要看得到。"""
    from app.services.ping_service import ping_url

    alive = sum(1 for ok in results.values() if ok)
    if ping_url(tenant_group) is None:
        outcome, level = "no_url", "WARNING"
        text = f"{tenant_group.value} 沒有設定 Ping 服務網址，{asked} 個客戶端沒有 Ping"
    elif not results:
        outcome, level = "no_answer", "WARNING"
        text = f"送出 {asked} 個 IP，Ping 服務沒有回答任何一個"
    elif not alive:
        outcome, level = "none_alive", "WARNING"
        text = f"送出 {asked} 個 IP，Ping 服務回答 {len(results)} 個，全部不通"
    else:
        outcome, level = "ok", "INFO"
        text = f"送出 {asked} 個 IP，Ping 服務回答 {len(results)} 個，{alive} 個通"
    key = (maintenance_id, tenant_group.value)
    if _last_outcome.get(key) == outcome:
        return
    _last_outcome[key] = outcome
    try:
        from app.services.system_log import write_log

        await write_log(
            level=level, source="scheduler", module="client_ping",
            maintenance_id=maintenance_id, summary=f"客戶端 Ping：{text}",
        )
    except Exception:
        logger.exception("could not write the client ping outcome to the system log")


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
            groups.setdefault(tenant_group or TenantGroup.F18, set()).add(ip.strip())

    answered = 0
    for tenant_group, ips in groups.items():
        results = await ping_addresses(
            tenant_group, sorted(ips),
            count=PACKETS, timeout=PACKET_TIMEOUT, min_ratio=MIN_RATIO,
        )
        await _note(maintenance_id, tenant_group, len(ips), results)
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
