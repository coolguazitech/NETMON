"""Unit tests for device discovery (app.services.discovery).

The run tests use a real (file-backed SQLite) database and fake network
actions, so they exercise the actual SQL and the identity resolver.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings
from app.core.enums import DeviceType, TenantGroup
from app.db.base import Base
from app.db.models import (
    CollectionRun,
    Device,
    DeviceIdentity,
    MaintenanceConfig,
)
from app.parsers.protocols import DeviceIdentityData
from app.services import discovery
from app.services.discovery import (
    DeviceSnapshot,
    DiscoveryError,
    DiscoveryService,
    latest_run,
    mark_interrupted_runs,
    probe_device,
)

pytest.importorskip("aiosqlite")

MID = "MAINT-001"
FAB = TenantGroup.F12


def ident(
    serial: str | None = "SN-A",
    hostname: str | None = "SW-01",
    vendor: DeviceType | None = DeviceType.HPE,
    model: str | None = "FF 5710",
) -> DeviceIdentityData:
    return DeviceIdentityData(
        serial_number=serial, hostname=hostname, vendor=vendor, model=model,
    )


class Net:
    """Fake network: what ping / SNMP / API answer per IP, plus a call log."""

    def __init__(self) -> None:
        self.ping: dict[str, bool] = {}
        self.snmp: dict[str, DeviceIdentityData] = {}
        self.api: dict[str, DeviceIdentityData] = {}
        self.calls: list[tuple[str, str]] = []
        self.api_hints: dict[str, DeviceType | None] = {}
        self.in_flight = 0
        self.max_in_flight = 0
        self.gate: asyncio.Event | None = None

    async def do_ping(self, fab: TenantGroup, ips: list[str]) -> dict[str, bool]:
        assert fab == FAB
        self.calls.append(("ping", ",".join(ips)))
        return {ip: self.ping[ip] for ip in ips if ip in self.ping}

    async def do_snmp(self, ip: str) -> DeviceIdentityData:
        self.calls.append(("snmp", ip))
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.gate is not None:
                await self.gate.wait()
            await asyncio.sleep(0)
            if ip not in self.snmp:
                raise TimeoutError(f"no SNMP on {ip}")
            return self.snmp[ip]
        finally:
            self.in_flight -= 1

    async def do_api(
        self, ip: str, fab: TenantGroup, hint: DeviceType | None, mid: str,
    ) -> DeviceIdentityData | None:
        self.calls.append(("api", ip))
        self.api_hints[ip] = hint
        return self.api.get(ip)

    def methods(self, ip: str) -> list[str]:
        """Identity probes sent to an IP, in order (ping not included)."""
        return [m for m, target in self.calls if target == ip and m != "ping"]


# ── probe_device (no DB) ─────────────────────────────────────────


async def _probe(net: Net, preferred: str | None = None, **kw) -> discovery.ProbeOutcome:
    return await probe_device(
        DeviceSnapshot(id=1, ip="10.0.0.1", preferred_source=preferred, vendor_hint=None),
        tenant_group=FAB, maintenance_id=MID,
        snmp_probe=net.do_snmp, api_probe=net.do_api, **kw,
    )


async def test_snmp_with_serial_does_not_touch_the_api() -> None:
    net = Net()
    net.snmp["10.0.0.1"] = ident()
    net.api["10.0.0.1"] = ident(serial="SN-OTHER")

    outcome = await _probe(net)

    assert outcome.source == "snmp"
    assert outcome.observed is not None and outcome.observed.serial_number == "SN-A"
    assert net.methods("10.0.0.1") == ["snmp"]


async def test_snmp_down_is_not_rescued_by_the_api() -> None:
    """身分只走 SNMP：SNMP 拿不到就是拿不到，不改問 API。"""
    net = Net()
    net.api["10.0.0.1"] = ident(serial="SN-API")

    outcome = await _probe(net)

    assert outcome.observed is None
    assert outcome.error is not None and "SNMP" in outcome.error
    assert net.methods("10.0.0.1") == ["snmp"]


async def test_missing_serial_is_not_filled_in_from_the_api() -> None:
    net = Net()
    net.snmp["10.0.0.1"] = ident(serial=None, hostname="SW-SNMP", model=None)
    net.api["10.0.0.1"] = ident(serial="SN-API", hostname=None, model="FF 5710")

    outcome = await _probe(net)

    assert outcome.source == "snmp"
    assert outcome.observed is not None and outcome.observed.serial_number is None
    assert net.methods("10.0.0.1") == ["snmp"]


async def test_snmp_without_serial_is_kept_when_the_api_has_nothing() -> None:
    net = Net()
    net.snmp["10.0.0.1"] = ident(serial=None)

    outcome = await _probe(net)

    assert outcome.source == "snmp"
    assert outcome.observed is not None and outcome.observed.serial_number is None


async def test_last_times_method_does_not_change_the_order() -> None:
    net = Net()
    net.snmp["10.0.0.1"] = ident()
    net.api["10.0.0.1"] = ident(serial="SN-OTHER")

    await _probe(net, preferred="api")
    assert net.methods("10.0.0.1") == ["snmp"]


async def test_nothing_answers() -> None:
    net = Net()
    outcome = await _probe(net)

    assert outcome.observed is None
    assert outcome.error is not None
    assert "SNMP" in outcome.error and "API" not in outcome.error
    assert net.methods("10.0.0.1") == ["snmp"]


# ── full runs (real DB) ──────────────────────────────────────────


@pytest.fixture
async def factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[
                MaintenanceConfig.__table__, Device.__table__,
                DeviceIdentity.__table__, CollectionRun.__table__,
            ],
        )
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def _context(factory: async_sessionmaker[AsyncSession]):
    @asynccontextmanager
    async def ctx() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise
    return ctx


async def _seed(
    factory: async_sessionmaker[AsyncSession],
    ips: list[str],
    fab: TenantGroup | None = FAB,
) -> None:
    async with factory() as session:
        session.add(MaintenanceConfig(maintenance_id=MID, tenant_group=fab))
        for ip in ips:
            session.add(Device(
                maintenance_id=MID, ip_address=ip, tenant_group=fab or FAB,
            ))
        await session.commit()


async def _devices(factory: async_sessionmaker[AsyncSession]) -> dict[str, Device]:
    async with factory() as session:
        rows = (await session.execute(select(Device))).scalars().all()
        return {d.ip_address: d for d in rows}


async def _run(
    factory: async_sessionmaker[AsyncSession], net: Net, **kw,
) -> CollectionRun:
    service = DiscoveryService(
        session_factory=_context(factory), ping=net.do_ping,
        snmp_probe=net.do_snmp, api_probe=net.do_api, concurrency=kw.pop("concurrency", 5),
    )
    run_id, started = await service.start(MID, **kw)
    assert started
    await service.wait(MID)
    async with factory() as session:
        run = await session.get(CollectionRun, run_id)
        assert run is not None
        return run


async def test_run_classifies_every_device(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4", "10.0.0.5"])
    net = Net()
    net.ping = {f"10.0.0.{i}": True for i in range(1, 6)} | {"10.0.0.2": False}
    net.snmp["10.0.0.1"] = ident(serial="SN-1", hostname="SW-1")
    net.snmp["10.0.0.3"] = ident(serial="SN-3", hostname="SW-3")
    net.api["10.0.0.5"] = ident(serial="SN-5")   # API 有答案也不會去問
    net.snmp["10.0.0.4"] = ident(serial=None, hostname="SW-4")
    # 10.0.0.5: ping 通但 SNMP 沒回應

    run = await _run(factory, net)

    assert run.status == "done" and run.stage == "done"
    assert (run.total_devices, run.processed_devices) == (5, 5)
    assert run.summary == {
        "ok": 2, "unreachable": 1, "no_serial": 1, "no_access": 1,
    }
    assert run.finished_at is not None

    d = await _devices(factory)
    assert (d["10.0.0.1"].probe_status, d["10.0.0.1"].current_serial) == ("ok", "SN-1")
    assert d["10.0.0.1"].identity_source == "snmp"
    assert d["10.0.0.1"].hostname == "SW-1"
    assert d["10.0.0.1"].is_reachable is True

    assert d["10.0.0.2"].probe_status == "unreachable"
    assert d["10.0.0.2"].is_reachable is False

    assert (d["10.0.0.3"].probe_status, d["10.0.0.3"].identity_source) == ("ok", "snmp")
    assert d["10.0.0.4"].probe_status == "no_serial"
    assert d["10.0.0.4"].hostname == "SW-4"
    assert d["10.0.0.5"].probe_status == "no_access"
    assert d["10.0.0.5"].probe_error


async def test_unreachable_devices_are_never_probed(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1", "10.0.0.2"])
    net = Net()
    net.ping = {"10.0.0.1": True, "10.0.0.2": False}
    net.snmp["10.0.0.1"] = ident()

    await _run(factory, net)

    assert net.methods("10.0.0.2") == []
    assert net.methods("10.0.0.1") == ["snmp"]
    assert net.calls[0][0] == "ping"
    # 不通的會再確認一次，而且只再問不通的那幾台
    assert [c for c in net.calls if c[0] == "ping"] == [
        ("ping", "10.0.0.1,10.0.0.2"), ("ping", "10.0.0.2"),
    ]


async def test_a_single_lost_ping_does_not_skip_the_device(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.snmp["10.0.0.1"] = ident()
    answers = iter([{"10.0.0.1": False}, {"10.0.0.1": True}])

    async def flaky(fab: TenantGroup, ips: list[str]) -> dict[str, bool]:
        return next(answers)

    service = DiscoveryService(
        session_factory=_context(factory), ping=flaky,
        snmp_probe=net.do_snmp, api_probe=net.do_api, concurrency=5,
    )
    await service.start(MID)
    await service.wait(MID)

    assert net.methods("10.0.0.1") == ["snmp"]
    async with factory() as session:
        device = (await session.execute(select(Device))).scalars().one()
    assert device.is_reachable is True and device.probe_status == "ok"


async def test_a_full_collection_asked_for_during_a_smaller_one_runs_right_after(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """自動撈取（只撈客戶端項目）正在跑時按「撈取」：不是不理，是排在後面。"""
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()
    net.gate = asyncio.Event()
    scopes: list[str] = []

    async def collect(mid, fab, scope, progress):
        scopes.append(scope)
        return {}

    async def assemble(mid):
        return None

    service = DiscoveryService(
        session_factory=_context(factory), ping=net.do_ping,
        snmp_probe=net.do_snmp, api_probe=net.do_api, concurrency=5,
        collect=collect, assemble=assemble,
    )
    first, started = await service.start(MID, trigger="hourly", scope="client")
    assert started and not service.full_queued(MID)

    again, started = await service.start(MID, trigger="manual", triggered_by="amy", scope="full")
    assert (again, started) == (first, False) and service.full_queued(MID)
    # 同樣範圍再按一次不用排隊
    await service.start(MID, trigger="hourly", scope="client")

    net.gate.set()
    await service.wait(MID)       # 第一次結束 …
    assert not service.full_queued(MID)
    await service.wait(MID)       # … 排隊的那次接著跑完
    assert scopes == ["client", "full"]
    async with factory() as session:
        runs = (
            await session.execute(select(CollectionRun).order_by(CollectionRun.id))
        ).scalars().all()
    assert [(r.scope, r.trigger, r.triggered_by, r.status) for r in runs] == [
        ("client", "hourly", None, "done"), ("full", "manual", "amy", "done"),
    ]


async def test_a_running_collection_can_be_stopped_along_with_what_was_queued(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """刪除施工時用：正在跑的停掉，排隊的那次也不會再跑。"""
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()
    net.gate = asyncio.Event()  # 永遠不放行：這一次會卡著
    scopes: list[str] = []

    async def collect(mid, fab, scope, progress):
        scopes.append(scope)
        return {}

    async def assemble(mid):
        return None

    service = DiscoveryService(
        session_factory=_context(factory), ping=net.do_ping,
        snmp_probe=net.do_snmp, api_probe=net.do_api, concurrency=5,
        collect=collect, assemble=assemble,
    )
    await service.start(MID, trigger="hourly", scope="client")
    await service.start(MID, trigger="manual", scope="full")
    await asyncio.sleep(0)

    await service.cancel(MID)
    await service.cancel(MID)  # 沒有在跑時再叫一次也沒事

    assert not service.full_queued(MID) and scopes == []
    async with factory() as session:
        runs = (await session.execute(select(CollectionRun))).scalars().all()
    assert [r.status for r in runs] == ["interrupted"]


async def test_ping_service_silent_means_probe_anyway(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """Ping 服務沒回答 ≠ 設備不通：仍要探測，且不可把設備標成不可達。"""
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.snmp["10.0.0.1"] = ident()

    await _run(factory, net)

    device = (await _devices(factory))["10.0.0.1"]
    assert device.probe_status == "ok"
    assert device.is_reachable is None
    assert device.last_ping_at is None


async def test_probe_unpingable_setting(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "discovery_probe_unpingable", True)
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": False}
    net.snmp["10.0.0.1"] = ident()

    await _run(factory, net)

    device = (await _devices(factory))["10.0.0.1"]
    assert device.probe_status == "ok"
    assert device.is_reachable is False


async def test_devices_left_out_of_acceptance_are_still_probed(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1", "10.0.0.2"])
    async with factory() as session:
        device = (
            await session.execute(
                select(Device).where(Device.ip_address == "10.0.0.2")
            )
        ).scalars().one()
        device.in_acceptance = False
        await session.commit()
    net = Net()
    net.ping = {"10.0.0.1": True, "10.0.0.2": True}
    net.snmp = {"10.0.0.1": ident(serial="SN-1"), "10.0.0.2": ident(serial="SN-2")}

    run = await _run(factory, net)

    assert run.total_devices == 2
    assert (await _devices(factory))["10.0.0.2"].probe_status == "ok"


async def test_second_run_detects_a_replacement_and_keeps_the_old_identity(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident(serial="SN-OLD")
    await _run(factory, net)

    net.snmp["10.0.0.1"] = ident(serial="SN-NEW")
    run = await _run(factory, net)

    assert run.summary == {"ok": 1, "replaced": 1}
    assert (await _devices(factory))["10.0.0.1"].current_serial == "SN-NEW"
    async with factory() as session:
        identities = (await session.execute(select(DeviceIdentity))).scalars().all()
    assert {(i.serial_number, i.is_current) for i in identities} == {
        ("SN-OLD", False), ("SN-NEW", True),
    }


async def test_known_device_answering_without_serial_is_unconfirmed(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident(serial="SN-A", hostname="SW-OLD")
    await _run(factory, net)

    net.snmp["10.0.0.1"] = ident(serial=None, hostname="SW-SOMETHING-ELSE")
    run = await _run(factory, net)

    assert run.summary == {"unconfirmed": 1}
    device = (await _devices(factory))["10.0.0.1"]
    assert device.probe_status == "unconfirmed"
    assert (device.current_serial, device.hostname) == ("SN-A", "SW-OLD")


async def test_every_run_asks_over_snmp_only(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()
    net.api["10.0.0.1"] = ident(serial="SN-OTHER")
    await _run(factory, net)
    assert net.methods("10.0.0.1") == ["snmp"]

    net.calls.clear()
    await _run(factory, net)
    assert net.methods("10.0.0.1") == ["snmp"]


async def test_concurrency_is_bounded_and_saved_in_batches(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(discovery, "SAVE_BATCH", 4)
    ips = [f"10.0.0.{i}" for i in range(1, 11)]
    await _seed(factory, ips)
    net = Net()
    net.ping = dict.fromkeys(ips, True)
    net.snmp = {ip: ident(serial=f"SN-{ip}") for ip in ips}

    run = await _run(factory, net, concurrency=3)

    assert net.max_in_flight == 3
    assert run.summary == {"ok": 10}
    assert run.processed_devices == 10


async def test_only_one_run_at_a_time(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()
    net.gate = asyncio.Event()
    service = DiscoveryService(
        session_factory=_context(factory), ping=net.do_ping,
        snmp_probe=net.do_snmp, api_probe=net.do_api,
    )

    first, started_first = await service.start(MID)
    second, started_second = await service.start(MID)

    assert (started_first, started_second) == (True, False)
    assert second == first

    net.gate.set()
    await service.wait(MID)
    third, started_third = await service.start(MID)
    await service.wait(MID)
    assert started_third and third != first


async def test_start_requires_a_fab(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"], fab=None)
    service = DiscoveryService(session_factory=_context(factory))
    with pytest.raises(DiscoveryError):
        await service.start(MID)
    with pytest.raises(DiscoveryError):
        await service.start("NOPE")


async def test_a_crash_is_recorded_on_the_run(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net = Net()

    async def broken_ping(fab: TenantGroup, ips: list[str]) -> dict[str, bool]:
        raise RuntimeError("boom")

    service = DiscoveryService(
        session_factory=_context(factory), ping=broken_ping,
        snmp_probe=net.do_snmp, api_probe=net.do_api,
    )
    run_id, _ = await service.start(MID)
    await service.wait(MID)

    async with factory() as session:
        run = await session.get(CollectionRun, run_id)
    assert run is not None
    assert run.status == "failed"
    assert run.error and "boom" in run.error
    # 失敗後可以再啟動
    _, started = await service.start(MID)
    assert started
    await service.wait(MID)


async def test_stale_running_row_from_a_dead_process_does_not_block(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    async with factory() as session:
        session.add(CollectionRun(
            maintenance_id=MID, status="running", stage="identify",
            started_at=discovery._naive_now() - timedelta(hours=1),
        ))
        await session.commit()
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()

    run = await _run(factory, net)

    assert run.status == "done"
    async with factory() as session:
        statuses = (
            await session.execute(
                select(CollectionRun.status).order_by(CollectionRun.id)
            )
        ).scalars().all()
    assert statuses == ["interrupted", "done"]


async def test_mark_interrupted_runs_and_latest_run(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, [])
    async with factory() as session:
        session.add(CollectionRun(
            maintenance_id=MID, status="done", started_at=discovery._naive_now(),
        ))
        session.add(CollectionRun(
            maintenance_id=MID, status="running", started_at=discovery._naive_now(),
        ))
        await session.commit()

    assert await mark_interrupted_runs(_context(factory)) == 1

    async with factory() as session:
        run = await latest_run(session, MID)
    assert run is not None and run.status == "interrupted"


# ── default SNMP probe, wired to the mock engine ─────────────────


@pytest.fixture
def mock_snmp(monkeypatch: pytest.MonkeyPatch):
    from app.snmp import collection_service, mock_data
    from app.snmp.session_cache import SnmpSessionCache

    monkeypatch.setattr(settings, "snmp_mock", True)
    monkeypatch.setattr(settings, "snmp_communities", "testro")
    collection_service.reset_snmp_collection_service()
    SnmpSessionCache.clear_all()
    yield mock_data
    mock_data.set_mock_serial("10.9.9.1", None)
    collection_service.reset_snmp_collection_service()
    SnmpSessionCache.clear_all()


async def test_default_snmp_probe_reads_identity_from_the_engine(mock_snmp) -> None:
    found = await discovery._default_snmp_probe("10.9.9.1")

    assert found.serial_number == mock_snmp.mock_serial("10.9.9.1")
    assert found.hostname == mock_snmp.mock_hostname("10.9.9.1")
    assert found.vendor is not None


async def test_default_snmp_probe_ignores_a_stale_unreachable_mark(mock_snmp) -> None:
    import time

    from app.snmp.session_cache import SnmpSessionCache

    SnmpSessionCache._negative_cache["10.9.9.1"] = time.monotonic() + 600

    found = await discovery._default_snmp_probe("10.9.9.1")
    assert found.serial_number is not None


async def test_default_snmp_probe_without_any_community(
    mock_snmp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.snmp.engine import SnmpError

    monkeypatch.setattr(settings, "snmp_communities", "")
    with pytest.raises(SnmpError):
        await discovery._default_snmp_probe("10.9.9.1")


# ── collect + assemble stages ────────────────────────────────────


class Stages:
    def __init__(self) -> None:
        self.collected: list[tuple[str, TenantGroup, str]] = []
        self.assembled: list[str] = []
        self.assemble_error: Exception | None = None
        self.collect_error: Exception | None = None

    async def collect(self, mid, fab, scope, progress) -> dict[str, int]:
        self.collected.append((mid, fab, scope))
        if self.collect_error:
            raise self.collect_error
        await progress(0, 2)
        await progress(2, 2)
        return {"collected_ok": 2}

    async def assemble(self, mid: str) -> None:
        self.assembled.append(mid)
        if self.assemble_error:
            raise self.assemble_error


async def _run_with_stages(
    factory: async_sessionmaker[AsyncSession], net: Net, stages: Stages, **kw,
) -> CollectionRun:
    service = DiscoveryService(
        session_factory=_context(factory), ping=net.do_ping,
        snmp_probe=net.do_snmp, api_probe=net.do_api,
        collect=stages.collect, assemble=stages.assemble,
    )
    run_id, _ = await service.start(MID, **kw)
    await service.wait(MID)
    async with factory() as session:
        run = await session.get(CollectionRun, run_id)
        assert run is not None
        return run


async def test_discover_only_does_not_collect(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net, stages = Net(), Stages()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()

    run = await _run_with_stages(factory, net, stages)

    assert run.scope is None
    assert (stages.collected, stages.assembled) == ([], [])


async def test_scope_runs_collect_then_assemble_after_identify(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net, stages = Net(), Stages()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()

    run = await _run_with_stages(factory, net, stages, scope="full", trigger="activation")

    assert stages.collected == [(MID, FAB, "full")]
    assert stages.assembled == [MID]
    assert (run.status, run.stage, run.scope, run.trigger) == (
        "done", "done", "full", "activation",
    )
    assert run.summary == {"ok": 1, "collected_ok": 2}
    assert (run.processed_devices, run.total_devices) == (2, 2)


async def test_assembly_failure_does_not_fail_the_run(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net, stages = Net(), Stages()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident()
    stages.assemble_error = RuntimeError("deadlock")

    run = await _run_with_stages(factory, net, stages, scope="client")

    assert run.status == "done"
    assert run.summary == {"ok": 1, "collected_ok": 2, "assemble_failed": 1}
    assert run.error == "客戶端拼裝失敗：資料庫正忙，這次沒存成功；下一次撈取會再試"


async def test_collect_crash_fails_the_run_but_keeps_identities(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net, stages = Net(), Stages()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident(serial="SN-KEPT")
    stages.collect_error = RuntimeError("boom")

    run = await _run_with_stages(factory, net, stages, scope="full")

    assert run.status == "failed"
    assert stages.assembled == []
    assert (await _devices(factory))["10.0.0.1"].current_serial == "SN-KEPT"


async def test_saving_is_tried_again_when_another_job_is_writing(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(factory, ["10.0.0.1", "10.0.0.2"])
    net = Net()
    net.ping = {"10.0.0.1": True, "10.0.0.2": True}
    net.snmp["10.0.0.1"] = ident(serial="SN-1", hostname="SW-1")
    net.snmp["10.0.0.2"] = ident(serial="SN-2", hostname="SW-2")
    monkeypatch.setattr(discovery, "SAVE_RETRY_WAIT", 0)
    real = DiscoveryService._save_outcome
    busy = {"left": 2}

    async def sometimes_locked(self, session, outcome, counts):
        if busy["left"]:
            busy["left"] -= 1
            raise RuntimeError("(sqlite3.OperationalError) database is locked")
        await real(self, session, outcome, counts)

    monkeypatch.setattr(DiscoveryService, "_save_outcome", sometimes_locked)
    run = await _run(factory, net)

    # 撞到兩次、整批重來，最後兩台都存進去，而且不會重複算
    assert run.status == "done" and run.error is None
    assert run.summary["ok"] == 2 and "save_failed" not in run.summary
    assert {d.hostname for d in (await _devices(factory)).values()} == {"SW-1", "SW-2"}


async def test_a_database_that_stays_busy_fails_the_run_with_a_plain_reason(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(factory, ["10.0.0.1"])
    net = Net()
    net.ping = {"10.0.0.1": True}
    net.snmp["10.0.0.1"] = ident(serial="SN-1", hostname="SW-1")
    monkeypatch.setattr(discovery, "SAVE_RETRY_WAIT", 0)
    tries = []

    async def always_locked(self, session, outcome, counts):
        tries.append(outcome.device_id)
        raise RuntimeError("Deadlock found when trying to get lock; try restarting transaction")

    monkeypatch.setattr(DiscoveryService, "_save_outcome", always_locked)
    run = await _run(factory, net)

    assert len(tries) == discovery.SAVE_ATTEMPTS
    assert run.status == "failed"
    assert run.error == "資料庫正忙，這次沒存成功；下一次撈取會再試"
