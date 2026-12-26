"""Unit tests for the device inventory (app.services.inventory)."""
from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.enums import TenantGroup
from app.db.base import Base
from app.db.models import Device, MaintenanceConfig
from app.services import inventory

pytest.importorskip("aiosqlite")

MID = "MAINT-001"


# ── parse_ip_list (pure) ─────────────────────────────────────────


def test_parse_accepts_any_common_separator() -> None:
    parsed = inventory.parse_ip_list("10.0.0.1\n10.0.0.2, 10.0.0.3;10.0.0.4\t10.0.0.5、10.0.0.6")
    assert parsed.valid == [f"10.0.0.{i}" for i in range(1, 7)]
    assert parsed.invalid == []


def test_parse_accepts_a_list() -> None:
    assert inventory.parse_ip_list(["10.0.0.1", " 10.0.0.2 "]).valid == [
        "10.0.0.1", "10.0.0.2",
    ]


def test_parse_reports_duplicates_once_and_keeps_first() -> None:
    parsed = inventory.parse_ip_list("10.0.0.1 10.0.0.2 10.0.0.1 10.0.0.1")
    assert parsed.valid == ["10.0.0.1", "10.0.0.2"]
    assert parsed.duplicates == ["10.0.0.1"]


@pytest.mark.parametrize(
    "token",
    ["10.0.0.0/24", "10.0.0.256", "SW-CORE-01", "10.0.0", "fe80::1", "10.0.0.1-5"],
)
def test_parse_rejects_anything_but_a_single_ipv4(token: str) -> None:
    parsed = inventory.parse_ip_list(f"10.0.0.1 {token}")
    assert parsed.valid == ["10.0.0.1"]
    assert parsed.invalid == [token]


def test_parse_empty_input() -> None:
    parsed = inventory.parse_ip_list("  \n ")
    assert (parsed.valid, parsed.invalid, parsed.duplicates) == ([], [], [])


# ── add_devices / set_fab (real DB) ──────────────────────────────


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[MaintenanceConfig.__table__, Device.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


async def _maintenance(session: AsyncSession, fab: TenantGroup | None) -> None:
    session.add(MaintenanceConfig(maintenance_id=MID, tenant_group=fab))
    await session.flush()


async def _ips(session: AsyncSession) -> list[str]:
    rows = await session.execute(select(Device.ip_address).order_by(Device.id))
    return list(rows.scalars())


async def test_add_devices_uses_the_maintenance_fab(session: AsyncSession) -> None:
    await _maintenance(session, TenantGroup.F12)
    result = await inventory.add_devices(session, MID, ["10.0.0.1", "10.0.0.2"])

    assert result.added == ["10.0.0.1", "10.0.0.2"]
    devices = (await session.execute(select(Device))).scalars().all()
    assert {d.tenant_group for d in devices} == {TenantGroup.F12}
    assert {d.probe_status for d in devices} == {"pending"}


async def test_add_devices_skips_ips_already_in_the_inventory(
    session: AsyncSession,
) -> None:
    await _maintenance(session, TenantGroup.F12)
    await inventory.add_devices(session, MID, ["10.0.0.1"])
    result = await inventory.add_devices(session, MID, ["10.0.0.1", "10.0.0.2"])

    assert result.added == ["10.0.0.2"]
    assert result.already_present == ["10.0.0.1"]
    assert await _ips(session) == ["10.0.0.1", "10.0.0.2"]


async def test_add_devices_requires_a_fab(session: AsyncSession) -> None:
    await _maintenance(session, None)
    with pytest.raises(inventory.FabNotSetError):
        await inventory.add_devices(session, MID, ["10.0.0.1"])


async def test_add_devices_to_unknown_maintenance(session: AsyncSession) -> None:
    with pytest.raises(inventory.FabNotSetError):
        await inventory.add_devices(session, "NOPE", ["10.0.0.1"])


async def test_set_fab_updates_existing_devices(session: AsyncSession) -> None:
    await _maintenance(session, TenantGroup.F12)
    await inventory.add_devices(session, MID, ["10.0.0.1"])

    await inventory.set_fab(session, MID, TenantGroup.F18)
    session.expire_all()

    maintenance = await inventory.get_maintenance(session, MID)
    assert maintenance is not None
    assert maintenance.tenant_group == TenantGroup.F18
    device = (await session.execute(select(Device))).scalars().one()
    assert device.tenant_group == TenantGroup.F18
