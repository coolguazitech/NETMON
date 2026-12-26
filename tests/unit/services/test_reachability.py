"""Unit tests for device reachability refresh (app.services.reachability)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.enums import TenantGroup
from app.db.models import Device, MaintenanceConfig
from app.services.reachability import refresh_reachability

from ._db import make_database, session_context

pytest.importorskip("aiosqlite")

MID = "MAINT-001"
FAB = TenantGroup.F12


class Db:
    def __init__(self, engine: AsyncEngine, factory: async_sessionmaker[AsyncSession]) -> None:
        self.engine = engine
        self.factory = factory
        self.writes: list[str] = []
        event.listen(engine.sync_engine, "before_cursor_execute", self._record)

    def _record(self, conn, cursor, statement, *args) -> None:
        if statement.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE")):
            self.writes.append(statement)

    async def add(self, ip: str, reachable: bool | None = None, in_acceptance: bool = True) -> None:
        async with self.factory() as session:
            session.add(Device(
                maintenance_id=MID, ip_address=ip, tenant_group=FAB,
                is_reachable=reachable, in_acceptance=in_acceptance,
            ))
            await session.commit()

    async def states(self) -> dict[str, bool | None]:
        async with self.factory() as session:
            rows = (await session.execute(select(Device))).scalars().all()
            return {d.ip_address: d.is_reachable for d in rows}

    async def refresh(self, answers: dict[str, bool]) -> dict[str, int]:
        self.pinged: list[str] = []

        async def ping(fab: TenantGroup, ips: list[str]) -> dict[str, bool]:
            assert fab == FAB
            self.pinged = ips
            return {ip: answers[ip] for ip in ips if ip in answers}

        self.writes.clear()
        return await refresh_reachability(
            MID, session_factory=session_context(self.factory), ping=ping,
        )


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Db]:
    engine, factory = await make_database(tmp_path)
    async with factory() as session:
        session.add(MaintenanceConfig(maintenance_id=MID, tenant_group=FAB))
        await session.commit()
    yield Db(engine, factory)
    await engine.dispose()


async def test_first_answers_are_written(db: Db) -> None:
    await db.add("10.0.0.1")
    await db.add("10.0.0.2")

    stats = await db.refresh({"10.0.0.1": True, "10.0.0.2": False})

    assert stats == {"pinged": 2, "answered": 2, "changed": 2}
    assert await db.states() == {"10.0.0.1": True, "10.0.0.2": False}


async def test_stable_state_writes_nothing(db: Db) -> None:
    await db.add("10.0.0.1", reachable=True)
    await db.add("10.0.0.2", reachable=False)

    stats = await db.refresh({"10.0.0.1": True, "10.0.0.2": False})

    assert stats["changed"] == 0
    assert db.writes == []


async def test_only_the_changed_device_is_written(db: Db) -> None:
    await db.add("10.0.0.1", reachable=True)
    await db.add("10.0.0.2", reachable=True)

    stats = await db.refresh({"10.0.0.1": True, "10.0.0.2": False})

    assert stats["changed"] == 1
    assert len(db.writes) == 1
    assert await db.states() == {"10.0.0.1": True, "10.0.0.2": False}
    async with db.factory() as session:
        rows = (await session.execute(select(Device))).scalars().all()
    stamped = {d.ip_address for d in rows if d.last_ping_at is not None}
    assert stamped == {"10.0.0.2"}


async def test_no_answer_keeps_the_previous_state(db: Db) -> None:
    """Ping 服務掛掉或沒回這個 IP：不知道 ≠ 不通。"""
    await db.add("10.0.0.1", reachable=True)

    stats = await db.refresh({})

    assert stats == {"pinged": 1, "answered": 0, "changed": 0}
    assert await db.states() == {"10.0.0.1": True}


async def test_devices_left_out_of_acceptance_are_still_pinged(db: Db) -> None:
    """不列入驗收只影響驗收：照常 Ping，使用者才看得到它確實不通了。"""
    await db.add("10.0.0.1")
    await db.add("10.0.0.2", in_acceptance=False)

    await db.refresh({"10.0.0.1": True, "10.0.0.2": False})

    assert sorted(db.pinged) == ["10.0.0.1", "10.0.0.2"]
    assert (await db.states())["10.0.0.2"] is False


async def test_maintenance_without_fab_or_devices_is_a_no_op(db: Db) -> None:
    assert await db.refresh({}) == {"pinged": 0, "answered": 0, "changed": 0}

    async def never(fab, ips):  # pragma: no cover
        raise AssertionError("must not ping")

    stats = await refresh_reachability(
        "UNKNOWN", session_factory=session_context(db.factory), ping=never,
    )
    assert stats["pinged"] == 0
