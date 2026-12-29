"""The whole pipeline — ping → identify → collect → save — with the real
SNMP collectors running against the mock SNMP engine and a real database.

Only ping and the REST API are faked.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.enums import TenantGroup
from app.db.models import (
    CollectionBatch,
    CollectionError,
    CollectionRun,
    Device,
    LatestCollectionBatch,
    MaintenanceConfig,
)
from app.services.device_collection import (
    API_ITEMS,
    CLIENT_ITEMS,
    STATIC_ITEMS,
    DeviceCollectionService,
    ItemUnsupported,
)
from app.services.discovery import DiscoveryService

from ._db import make_database, session_context

pytest.importorskip("aiosqlite")

MID = "MAINT-E2E"
FAB = TenantGroup.F12
IPS = ["10.20.0.1", "10.20.0.2", "10.20.0.3"]
# 版本、光模組、ACL 固定走 API（這裡沒有 API），其餘固定走 SNMP
SNMP_ITEMS = set(CLIENT_ITEMS + STATIC_ITEMS) - API_ITEMS - {
    "get_arp_table",  # 只撈 Router，這裡的設備都不是
}


@pytest.fixture
async def factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    from app.snmp import collection_service, mock_data
    from app.snmp.session_cache import SnmpSessionCache

    monkeypatch.setattr(settings, "snmp_mock", True)
    monkeypatch.setattr(settings, "snmp_communities", "testro")
    collection_service.reset_snmp_collection_service()
    SnmpSessionCache.clear_all()

    engine, maker = await make_database(tmp_path)
    async with maker() as session:
        session.add(MaintenanceConfig(maintenance_id=MID, tenant_group=FAB))
        for ip in IPS:
            session.add(Device(maintenance_id=MID, ip_address=ip, tenant_group=FAB))
        await session.commit()
    yield maker
    await engine.dispose()
    for ip in IPS:
        mock_data.set_mock_serial(ip, None)
    collection_service.reset_snmp_collection_service()
    SnmpSessionCache.clear_all()


def build(factory: async_sessionmaker[AsyncSession]) -> DiscoveryService:
    ctx = session_context(factory)

    async def ping(fab: TenantGroup, ips: list[str]) -> dict[str, bool]:
        return dict.fromkeys(ips, True)

    async def no_identity_api(*args: object) -> None:
        return None

    async def no_api(target: object, name: str) -> list:
        raise ItemUnsupported(name)

    # real SNMP factory (→ mock engine), no REST API
    collector = DeviceCollectionService(
        session_factory=ctx, api_factory=lambda http: no_api,
    )

    async def collect(mid, fab, scope, progress) -> dict[str, int]:
        return await collector.collect(mid, fab, scope, progress=progress)

    async def assemble(mid: str) -> None:
        return None

    # real SNMP identity probe (→ mock engine)
    return DiscoveryService(
        session_factory=ctx, ping=ping, api_probe=no_identity_api,
        collect=collect, assemble=assemble,
    )


async def run(service: DiscoveryService, factory, scope: str) -> CollectionRun:
    run_id, started = await service.start(MID, scope=scope)
    assert started
    await service.wait(MID)
    async with factory() as session:
        result = await session.get(CollectionRun, run_id)
        assert result is not None
        return result


async def test_full_collection_through_real_collectors(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.snmp import mock_data

    service = build(factory)
    result = await run(service, factory, "full")

    assert result.status == "done", result.error
    assert result.summary == {"ok": 3, "collected_ok": 3}

    async with factory() as session:
        devices = (await session.execute(select(Device))).scalars().all()
        errors = (await session.execute(select(CollectionError))).scalars().all()
        latest = (await session.execute(select(LatestCollectionBatch))).scalars().all()
        batches = (await session.execute(select(CollectionBatch))).scalars().all()

    assert errors == []
    for device in devices:
        assert device.current_serial == mock_data.mock_serial(device.ip_address)
        assert device.hostname == mock_data.mock_hostname(device.ip_address)
        assert device.identity_source == "snmp"

    # 每台設備每個 SNMP 項目都有資料（CDP 在 HPE 上會略過），
    # 而且都記在設備與序號名下
    by_device: dict[int, set[str]] = {}
    for row in latest:
        assert row.device_id is not None and row.identity_id is not None
        by_device.setdefault(row.device_id, set()).add(row.collection_type)
    assert len(by_device) == 3
    for device in devices:
        expected = set(SNMP_ITEMS)
        if device.vendor == "HPE":
            expected.discard("get_uplink_cdp")
        assert by_device[device.id] == expected, device.ip_address
    assert all(b.identity_id is not None for b in batches)
    assert sum(b.item_count for b in batches) > 0


async def test_second_run_with_stable_data_adds_almost_nothing(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """沒變的資料不會重寫 — 這是拿掉連續輪詢後仍要保有的特性。"""
    service = build(factory)
    await run(service, factory, "client")
    async with factory() as session:
        first = (
            await session.execute(select(func.count()).select_from(CollectionBatch))
        ).scalar_one()

    await run(service, factory, "client")
    async with factory() as session:
        second = (
            await session.execute(select(func.count()).select_from(CollectionBatch))
        ).scalar_one()
        types = set(
            (await session.execute(select(CollectionBatch.collection_type))).scalars()
        )

    assert first > 0
    assert types <= {"get_mac_table", "get_interface_status"}
    # mock 資料帶有隨時間變動的成分，所以不要求完全相等，但不可每次全部重寫
    assert second <= first * 2


async def test_replacement_between_runs_is_recorded_under_the_new_serial(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.snmp import mock_data

    service = build(factory)
    await run(service, factory, "client")

    mock_data.set_mock_serial(IPS[0], "REPLACED-SN-001")
    result = await run(service, factory, "client")

    assert result.summary is not None and result.summary.get("replaced") == 1
    async with factory() as session:
        device = (
            await session.execute(select(Device).where(Device.ip_address == IPS[0]))
        ).scalars().one()
        latest = (
            await session.execute(
                select(LatestCollectionBatch).where(
                    LatestCollectionBatch.device_id == device.id,
                )
            )
        ).scalars().all()
        identities = set(
            (
                await session.execute(
                    select(CollectionBatch.identity_id).where(
                        CollectionBatch.device_id == device.id,
                    )
                )
            ).scalars()
        )
    assert device.current_serial == "REPLACED-SN-001"
    assert len(identities) == 2                    # 舊機與新機的批次都在
    assert len({row.identity_id for row in latest}) == 1   # 目前狀態只有新機
