"""
資料保留與清理服務。

只清太舊、而且已經不是最新也不是基準的批次，以及舊的系統日誌。
暫停的歲修不會被清：歲修做完暫停，過一陣子回來還要能看結果、匯出報告。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, func, select

from app.db.base import get_session_context
from app.db.models import (
    MaintenanceConfig,
    CollectionBatch,
    LatestCollectionBatch,
    SystemLog,
)

logger = logging.getLogger(__name__)

# 驗收時要「和第一次撈到時比」的項目：它們的第一筆資料不能被清掉
BASELINE_ITEMS = ("get_error_count", "get_power", "get_fan")


class RetentionService:
    """清理舊批次和舊日誌。"""

    async def cleanup_system_logs(
        self, operations_days: int = 180, system_days: int = 14,
    ) -> int:
        """操作紀錄和系統訊息各留各的天數。回傳刪掉幾筆。"""
        from app.services.system_log import SOURCE_USER

        now = datetime.now(timezone.utc)
        async with get_session_context() as session:
            operations = await session.execute(
                delete(SystemLog).where(
                    SystemLog.source == SOURCE_USER,
                    SystemLog.created_at < now - timedelta(days=operations_days),
                )
            )
            system = await session.execute(
                delete(SystemLog).where(
                    SystemLog.source != SOURCE_USER,
                    SystemLog.created_at < now - timedelta(days=system_days),
                )
            )
            deleted = (operations.rowcount or 0) + (system.rowcount or 0)
            if deleted > 0:
                await session.commit()
                logger.info("System log cleanup: deleted %d old logs", deleted)
            return deleted

    async def cleanup_old_batches(self, retention_days: int = 7) -> dict[str, int]:
        """
        清理活躍歲修中超過 retention_days 的非最新 batch。

        保留 latest_collection_batches 指向的 batch（目前使用中），
        刪除同 maintenance + collection_type 下超齡的舊 batch。
        CASCADE 會自動刪除對應的 typed records（ping_records 等）。

        Returns:
            dict: {batches_deleted}
        """
        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)

        stats = {"batches_deleted": 0}

        async with get_session_context() as session:
            # 取得所有 latest batch_id（這些不能刪）
            latest_ids_subq = (
                select(LatestCollectionBatch.batch_id).subquery()
            )

            # 每台實體設備第一次撈到的那一筆也不能刪：介面錯誤、電源、風扇的驗收
            # 都是「和第一次撈到時比」，刪了基準就會悄悄變成比較新的那一筆
            first_ids_subq = (
                select(func.min(CollectionBatch.id).label("batch_id"))
                .where(
                    CollectionBatch.collection_type.in_(BASELINE_ITEMS),
                    CollectionBatch.identity_id.is_not(None),
                )
                .group_by(CollectionBatch.identity_id, CollectionBatch.collection_type)
                .subquery()
            )

            # 電源、風扇的基準是第一筆「有東西」的（剛開機的空白回覆不算）
            first_filled_subq = (
                select(func.min(CollectionBatch.id).label("batch_id"))
                .where(
                    CollectionBatch.collection_type.in_(("get_power", "get_fan")),
                    CollectionBatch.identity_id.is_not(None),
                    CollectionBatch.item_count > 0,
                )
                .group_by(CollectionBatch.identity_id, CollectionBatch.collection_type)
                .subquery()
            )

            # 被換掉的舊設備已經沒有「目前」的資料：它最後一次撈到的那一筆要留著，
            # 不然過了保留期限就看不到它換掉之前的樣子
            last_ids_subq = (
                select(func.max(CollectionBatch.id).label("batch_id"))
                .where(CollectionBatch.identity_id.is_not(None))
                .group_by(CollectionBatch.identity_id, CollectionBatch.collection_type)
                .subquery()
            )

            # 刪除：collected_at < cutoff 且不是 latest、也不是基準的 batch
            # 暫停中的歲修不動：它不會再有新資料，中間的紀錄刪了就補不回來
            active_ids = select(MaintenanceConfig.maintenance_id).where(
                MaintenanceConfig.is_active.is_(True),
            )
            stmt = delete(CollectionBatch).where(
                and_(
                    CollectionBatch.maintenance_id.in_(active_ids),
                    CollectionBatch.collected_at < cutoff,
                    CollectionBatch.id.notin_(select(latest_ids_subq.c.batch_id)),
                    CollectionBatch.id.notin_(select(first_ids_subq.c.batch_id)),
                    CollectionBatch.id.notin_(select(first_filled_subq.c.batch_id)),
                    CollectionBatch.id.notin_(select(last_ids_subq.c.batch_id)),
                )
            )
            result = await session.execute(stmt)
            stats["batches_deleted"] = result.rowcount

            if stats["batches_deleted"] > 0:
                await session.commit()
                logger.info(
                    "Old batch cleanup: deleted %d batches older than %d days",
                    stats["batches_deleted"], retention_days,
                )

        return stats
