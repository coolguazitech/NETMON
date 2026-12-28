"""
Scheduler Service — 只決定「什麼時候做」，不管「怎麼做」。

沒有連續採集迴圈。設備資料只在三種時候撈：

- 使用者按下撈取（API 觸發，不經過這裡）
- 專案啟動時（API 觸發，不經過這裡）
- 定時（預設每 20 分鐘）自動撈一次 Client 相關項目（這裡的 auto_collect）

定時工作：

| 工作               | 預設間隔 | 做什麼                                      |
|--------------------|----------|---------------------------------------------|
| device_ping        | 30 秒    | Ping 清冊設備，只在狀態改變時寫入           |
| client_ping        | 15 秒    | Ping MAC 清單裡的 Client                    |
| client_assembly    | 60 秒    | 用已存的資料重組 Client 狀態、同步案件      |
| auto_collect       | 1 小時   | 探索 + 撈 Client 相關項目                   |
| expire_maintenances| 60 秒    | 停用超過天數上限的專案                      |
| retention_cleanup  | 30 分鐘  | 清理舊資料                                  |
| acceptance_history | 10 分鐘  | 記下當時的驗收統計（趨勢圖用）              |
"""
from __future__ import annotations

import logging
import time as _time
from collections.abc import Awaitable, Callable
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)


async def get_active_maintenance_ids() -> list[str]:
    """所有進行中的專案 ID。純讀取，沒有副作用。"""
    from sqlalchemy import select

    from app.db.base import get_session_context
    from app.db.models import MaintenanceConfig

    async with get_session_context() as session:
        result = await session.execute(
            select(MaintenanceConfig.maintenance_id)
            .where(MaintenanceConfig.is_active.is_(True))
            .order_by(MaintenanceConfig.id)
        )
        return list(result.scalars())


async def _log(
    level: str,
    summary: str,
    *,
    module: str,
    maintenance_id: str | None = None,
    exc: Exception | None = None,
) -> None:
    """寫系統紀錄；寫不進去也不可以讓排程工作中斷。"""
    try:
        from app.services.system_log import format_error_detail, write_log

        detail = None
        if exc is not None:
            detail = format_error_detail(
                exc=exc,
                context={"專案": maintenance_id} if maintenance_id else {},
            )
        await write_log(
            level=level,
            source="scheduler",
            summary=summary,
            detail=detail,
            module=module,
            maintenance_id=maintenance_id,
        )
    except Exception:
        logger.error("Failed to write system log: %s", summary)


class SchedulerService:
    """定時工作。每個工作對所有進行中的專案各做一次。"""

    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler(
            job_defaults={
                "max_instances": 1,   # 上一次還沒跑完就不疊第二個
                "coalesce": True,
                "misfire_grace_time": 30,
            },
        )
        # 定時工作上一次動起來的時間：畫面靠它知道背景工作有沒有在跑
        self._last_tick: float | None = None

    # ── 工作註冊 ─────────────────────────────────────────────────

    def _add(
        self, job_id: str, func: Callable[[], Awaitable[None]], seconds: int,
    ) -> str:
        self.scheduler.add_job(
            func,
            trigger=IntervalTrigger(seconds=seconds),
            id=job_id,
            replace_existing=True,
        )
        logger.info("Added job '%s' every %ds", job_id, seconds)
        return job_id

    def add_device_ping_job(self, interval_seconds: int = 30) -> str:
        return self._add("device_ping", self._run_device_ping, interval_seconds)

    def add_client_ping_job(self, interval_seconds: int = 15) -> str:
        return self._add("client_ping", self._run_client_ping, interval_seconds)

    def add_client_assembly_job(self, interval_seconds: int = 60) -> str:
        return self._add(
            "client_assembly", self._run_client_assembly, interval_seconds,
        )

    def add_auto_collect_job(self, interval_seconds: int = 3600) -> str:
        return self._add("auto_collect", self._run_auto_collect, interval_seconds)

    def add_history_job(self, interval_seconds: int = 600) -> str:
        return self._add("acceptance_history", self._run_history, interval_seconds)

    def add_retention_job(self, interval_minutes: int = 30) -> str:
        return self._add(
            "retention_cleanup", self._run_retention, interval_minutes * 60,
        )

    def get_jobs(self) -> list[dict[str, Any]]:
        return [
            {
                "id": job.id,
                "name": job.name,
                "next_run": str(job.next_run_time),
                "trigger": str(job.trigger),
            }
            for job in self.scheduler.get_jobs()
        ]

    # ── 工作本體 ─────────────────────────────────────────────────

    async def _for_each_active(
        self,
        job: str,
        label: str,
        action: Callable[[str], Awaitable[Any]],
    ) -> None:
        """對每個進行中的專案執行 action；一個失敗不影響其他專案。"""
        self._last_tick = _time.monotonic()
        try:
            maintenance_ids = await get_active_maintenance_ids()
        except Exception as e:
            logger.error("%s: could not list active maintenances: %s", job, e)
            return
        if not maintenance_ids:
            return

        t0 = _time.monotonic()
        for maintenance_id in maintenance_ids:
            try:
                await action(maintenance_id)
            except Exception as e:
                logger.error("%s failed for %s: %s", job, maintenance_id, e)
                await _log(
                    "ERROR",
                    f"{label}失敗 ({type(e).__name__}): {maintenance_id}",
                    module=job,
                    maintenance_id=maintenance_id,
                    exc=e,
                )
        logger.debug(
            "%s cycle done: %d maintenances, %.2fs",
            job, len(maintenance_ids), _time.monotonic() - t0,
        )

    async def _run_device_ping(self) -> None:
        from app.services.reachability import refresh_reachability

        await self._for_each_active("device_ping", "設備 Ping", refresh_reachability)

    async def _run_client_ping(self) -> None:
        from app.services.client_ping import ping_clients

        await self._for_each_active("client_ping", "Client Ping", ping_clients)

    async def _run_history(self) -> None:
        from app.services.history import record

        await self._for_each_active("acceptance_history", "驗收統計紀錄", record)

    async def _run_client_assembly(self) -> None:
        from app.services.client_assembly import assemble_clients

        await self._for_each_active(
            "client_assembly", "客戶端拼裝", assemble_clients,
        )

    async def _run_auto_collect(self) -> None:
        """定時：探索 + 撈 Client 相關項目。專案一個接一個跑，
        避免兩個專案涵蓋同一批設備時同時查同一台。"""
        from app.services.device_collection import SCOPE_CLIENT, SCOPE_FULL
        from app.services.discovery import DiscoveryError, get_discovery_service

        from app.db.base import get_session_context
        from app.services import auto_collect

        service = get_discovery_service()

        async def collect(maintenance_id: str) -> None:
            # 每個專案有自己的頻率；還沒到時間（或設成不自動撈）就跳過
            async with get_session_context() as session:
                if not await auto_collect.is_due(session, maintenance_id):
                    return
                # 平常只撈客戶端相關項目；每小時一次連其他項目一起撈
                full = await auto_collect.full_is_due(session, maintenance_id)
            try:
                await service.start(
                    maintenance_id, trigger="hourly",
                    scope=SCOPE_FULL if full else SCOPE_CLIENT,
                )
            except DiscoveryError as e:
                # 還沒設定廠區 → 沒有東西可以撈，不算錯誤
                logger.info("auto_collect skipped for %s: %s", maintenance_id, e)
                return
            # 已有一次在執行（例如使用者剛按了撈取）就等它結束，不另外啟動
            await service.wait(maintenance_id)

        await self._for_each_active("auto_collect", "自動撈取", collect)

    async def _run_retention(self) -> None:
        """清掉太舊的批次和系統日誌。暫停的專案不會被清：資料只在刪除施工時才刪。"""
        from app.services.retention import RetentionService

        try:
            svc = RetentionService()
            from app.core.config import settings
            old_stats = await svc.cleanup_old_batches(
                retention_days=settings.max_collection_days,
            )
            if old_stats["batches_deleted"] > 0:
                logger.info("Old batch cleanup: %s", old_stats)

            log_deleted = await svc.cleanup_system_logs(
                operations_days=settings.log_retention_days_operations,
                system_days=settings.log_retention_days_system,
            )
            if log_deleted > 0:
                logger.info("System log cleanup: %d logs deleted", log_deleted)
        except Exception as e:
            logger.error("Retention cleanup failed: %s", e)

    @staticmethod
    def _parse_ping_response(raw_output: str) -> list:
        """Parse a ping service response (kept for callers of the old name)."""
        from app.services.ping_service import parse_ping_response

        return parse_ping_response(raw_output)

    # ── Lifecycle ────────────────────────────────────────────────

    def start(self) -> None:
        if not self.scheduler.running:
            self.scheduler.start()
            logger.info("Scheduler started")

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            logger.info("Scheduler stopped")

    def is_running(self) -> bool:
        return self.scheduler.running

    def idle_seconds(self) -> int | None:
        """定時工作上一次動起來是幾秒前；還沒動過回 None。"""
        if self._last_tick is None:
            return None
        return int(_time.monotonic() - self._last_tick)


# ── Singleton ────────────────────────────────────────────────────

_scheduler_service: SchedulerService | None = None


def get_scheduler_service() -> SchedulerService:
    global _scheduler_service
    if _scheduler_service is None:
        _scheduler_service = SchedulerService()
    return _scheduler_service


async def setup_scheduled_jobs(job_configs: list[dict[str, Any]] | None = None) -> None:
    """註冊所有定時工作並啟動排程器。

    job_configs 來自 config/scheduler.yaml；這裡只用其中 nms_ping 的
    interval 當作 Client Ping 的間隔，其餘間隔來自 settings。
    """
    from app.core.config import settings

    client_ping_interval = 15
    for config in job_configs or []:
        if config.get("name") == "nms_ping":
            client_ping_interval = int(config.get("interval") or 15)

    scheduler = get_scheduler_service()
    scheduler.add_device_ping_job(settings.device_ping_interval_seconds)
    scheduler.add_client_ping_job(client_ping_interval)
    scheduler.add_client_assembly_job(settings.client_assembly_interval_seconds)
    # 每分鐘看一次哪些專案到時間了；實際多久撈一次由各專案自己設定
    # （預設 AUTO_COLLECT_INTERVAL_SECONDS，使用者可在設備頁調整）
    from app.services.auto_collect import TICK_SECONDS

    scheduler.add_auto_collect_job(TICK_SECONDS)
    scheduler.add_retention_job(interval_minutes=30)
    from app.services.history import RECORD_SECONDS

    scheduler.add_history_job(RECORD_SECONDS)
    scheduler.start()
