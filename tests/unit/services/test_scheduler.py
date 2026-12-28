"""Unit tests for the scheduler (app.services.scheduler)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.enums import TenantGroup
from app.db import base as db_base
from app.db.models import MaintenanceConfig
from app.services import scheduler as scheduler_module
from app.services.scheduler import (
    SchedulerService,
    get_active_maintenance_ids,
)

from ._db import make_database, session_context

pytest.importorskip("aiosqlite")


@pytest.fixture
async def factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine, maker = await make_database(tmp_path)
    monkeypatch.setattr(db_base, "get_session_context", session_context(maker))

    async def no_log(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(scheduler_module, "_log", no_log)
    yield maker
    await engine.dispose()


async def _maintenance(
    factory: async_sessionmaker[AsyncSession], mid: str, *, active: bool = True,
    accumulated: int = 0, activated_hours_ago: float | None = 1,
) -> None:
    async with factory() as session:
        session.add(MaintenanceConfig(
            maintenance_id=mid, is_active=active, tenant_group=TenantGroup.F12,
            active_seconds_accumulated=accumulated,
            last_activated_at=(
                datetime.now(UTC).replace(tzinfo=None)
                - timedelta(hours=activated_hours_ago)
                if activated_hours_ago is not None else None
            ),
        ))
        await session.commit()


def test_no_continuous_loop_and_expected_jobs() -> None:
    service = SchedulerService()
    assert not hasattr(service, "start_collection_loop")

    service.add_device_ping_job(30)
    service.add_client_ping_job(15)
    service.add_client_assembly_job(60)
    service.add_auto_collect_job(3600)
    service.add_retention_job(30)

    intervals = {
        job.id: job.trigger.interval.total_seconds()
        for job in service.scheduler.get_jobs()
    }
    assert intervals == {
        "device_ping": 30, "client_ping": 15, "client_assembly": 60,
        "auto_collect": 3600, "retention_cleanup": 1800,
    }


async def test_listing_active_maintenances_has_no_side_effects(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    over_limit = settings.max_collection_days * 86400 + 10
    await _maintenance(factory, "A")
    await _maintenance(factory, "B", active=False)
    await _maintenance(factory, "OVERDUE", accumulated=over_limit)

    assert await get_active_maintenance_ids() == ["A", "OVERDUE"]
    assert await get_active_maintenance_ids() == ["A", "OVERDUE"]


async def test_a_maintenance_is_never_stopped_or_emptied_by_the_clock(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """啟用再久也不會自動停止；暫停再久資料也不會被清。"""
    from app.services.retention import RetentionService

    service = SchedulerService()
    assert not hasattr(service, "add_expiry_job")
    assert not hasattr(RetentionService, "cleanup_deactivated")

    await _maintenance(factory, "LONG", accumulated=400 * 86400)
    await service._run_retention()
    assert await get_active_maintenance_ids() == ["LONG"]


async def test_one_failing_maintenance_does_not_stop_the_others(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _maintenance(factory, "A")
    await _maintenance(factory, "B")
    await _maintenance(factory, "C")
    seen: list[str] = []

    async def action(mid: str) -> None:
        seen.append(mid)
        if mid == "B":
            raise RuntimeError("boom")

    await SchedulerService()._for_each_active("job", "測試", action)

    assert seen == ["A", "B", "C"]


async def test_auto_collect_uses_client_scope_and_waits(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import discovery

    await _maintenance(factory, "A")
    await _maintenance(factory, "NOFAB")
    events: list[tuple] = []

    class FakeDiscovery:
        async def start(self, mid: str, **kw: object) -> tuple[int, bool]:
            if mid == "NOFAB":
                raise discovery.DiscoveryError("尚未設定廠區")
            events.append(("start", mid, kw))
            return 1, True

        async def wait(self, mid: str) -> None:
            events.append(("wait", mid))

    monkeypatch.setattr(discovery, "get_discovery_service", FakeDiscovery)

    # 還沒做過第一次快照：系統不會自己先撈
    await SchedulerService()._run_auto_collect()
    assert events == []

    from datetime import datetime, timedelta, timezone

    from app.db.models import CollectionRun as Run

    async with factory() as session:
        session.add(Run(
            maintenance_id="A", trigger="manual", status="done", stage="done", scope="client",
            started_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1),
        ))
        await session.commit()
    await SchedulerService()._run_auto_collect()

    # 從沒完整撈過：這一次連其他項目一起撈
    assert events == [
        ("start", "A", {"trigger": "hourly", "scope": "full"}),
        ("wait", "A"),
    ]

    # 一小時內完整撈過：只撈客戶端項目（把自動撈取設成每 5 分鐘讓它到時間）
    from app.db.models import CollectionRun

    async with factory() as session:
        config = (await session.execute(
            select(MaintenanceConfig).where(MaintenanceConfig.maintenance_id == "A")
        )).scalars().one()
        config.config_data = {"auto_collect_minutes": 5}
        session.add(CollectionRun(
            maintenance_id="A", trigger="manual", status="done", stage="done", scope="full",
            started_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=10),
        ))
        await session.commit()
    events.clear()
    await SchedulerService()._run_auto_collect()
    assert events == [
        ("start", "A", {"trigger": "hourly", "scope": "client"}),
        ("wait", "A"),
    ]


async def test_the_scheduler_cannot_be_switched_off_and_reports_its_last_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import Settings
    from app.services import scheduler as module

    # 舊部署檔留下來的開關不再有作用
    monkeypatch.setenv("ENABLE_SCHEDULER", "false")
    assert not hasattr(Settings(), "enable_scheduler")

    service = SchedulerService()
    assert service.idle_seconds() is None

    async def nothing() -> list[str]:
        return []

    monkeypatch.setattr(module, "get_active_maintenance_ids", nothing)
    await service._run_client_ping()
    assert service.idle_seconds() == 0
