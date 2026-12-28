"""
Client 拼裝：用「已經撈回來存在資料庫的資料」重新組出每個 Client 的狀態，
並同步案件。不對外發任何請求。

兩個地方會呼叫：
- 每次採集結束後（資料剛更新）
- 定時工作（讓 Client Ping 的最新結果反映到案件上）
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy.exc import OperationalError

logger = logging.getLogger(__name__)

# 同一個專案同時只拼裝一次，避免兩邊搶同一批資料列造成死結
_locks: dict[str, asyncio.Lock] = {}


def lock_for(maintenance_id: str) -> asyncio.Lock:
    """這個專案的拼裝鎖：會動到客戶端清單的操作（移除）也要拿。"""
    return _locks.setdefault(maintenance_id, asyncio.Lock())


async def assemble_clients(
    maintenance_id: str, snapshot: bool = False,
) -> dict[str, int]:
    """重新拼裝一個專案的 Client 紀錄並同步案件。

    snapshot=True：一次撈取剛結束，每個 Client 都留下一筆快照。
    """
    from app.db.base import get_session_context
    from app.services.case_service import CaseService
    from app.services.client_collection_service import (
        get_client_collection_service,
    )

    lock = lock_for(maintenance_id)
    async with lock:
        result = await get_client_collection_service().collect_client_data(
            maintenance_id=maintenance_id, snapshot=snapshot,
        )

        max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                async with get_session_context() as session:
                    cases = CaseService()
                    await cases.sync_cases(maintenance_id, session)
                    await cases.update_ping_status(maintenance_id, session)
                    await cases.record_first_pings(maintenance_id, session)
                    await cases.update_change_flags(
                        maintenance_id, session, full=snapshot,
                    )
                break
            except OperationalError as e:
                if "1213" in str(e) and attempt < max_retries:
                    logger.warning(
                        "Client assembly %s: deadlock on attempt %d/%d, retrying",
                        maintenance_id, attempt, max_retries,
                    )
                    await asyncio.sleep(0.3 * attempt)
                else:
                    raise

    return {
        "switches_ok": result.get("success", 0),
        "switches_total": result.get("total", 0),
        "client_records": result.get("client_records_count", 0),
    }
