"""Unit tests for per-device collection (app.services.device_collection).

Database tests use a real SQLite database; only the network is faked.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.enums import DeviceType, TenantGroup
from app.db.models import (
    CollectionBatch,
    CollectionError,
    Device,
    DeviceIdentity,
    FanRecord,
    LatestCollectionBatch,
    MacTableRecord,
    MaintenanceConfig,
)
from app.parsers.protocols import AclData, FanStatusData, MacTableData
from app.services import device_collection as dc
from app.services.device_collection import (
    CLIENT_ITEMS,
    STATIC_ITEMS,
    CollectTarget,
    DeviceCollectionService,
    DeviceCollectResult,
    ItemResult,
    ItemUnsupported,
    collect_device,
    collect_item,
    items_for_scope,
    load_targets,
    method_order,
    save_device_result,
)

from ._db import make_database, session_context

pytest.importorskip("aiosqlite")

MID = "MAINT-001"
FAB = TenantGroup.F12


def target(
    access: str = "snmp",
    vendor: DeviceType = DeviceType.HPE,
    device_id: int = 1,
    identity_id: int = 1,
    name: str = "SW-01",
    ip: str = "10.0.0.1",
) -> CollectTarget:
    return CollectTarget(
        device_id=device_id, identity_id=identity_id, ip=ip, storage_name=name,
        hostname=name, vendor=vendor, access=access, tenant_group=FAB,
        maintenance_id=MID,
    )


def fan(status: str = "ok") -> FanStatusData:
    return FanStatusData(fan_id="1", status=status)


def mac(address: str = "AA:BB:CC:00:00:01") -> MacTableData:
    return MacTableData(mac_address=address, interface_name="GE1/0/1", vlan_id=10)


class Net:
    """Fake SNMP / API. Each maps (ip, item) to rows, an exception, or is absent
    (absent = this method cannot collect the item at all)."""

    def __init__(self) -> None:
        self.snmp: dict[tuple[str, str], list[BaseModel] | Exception] = {}
        self.api: dict[tuple[str, str], list[BaseModel] | Exception] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.in_flight: dict[str, int] = {}
        self.max_in_flight: dict[str, int] = {}
        self.max_api_in_flight = 0
        self._api_in_flight = 0

    async def _answer(
        self, table: dict, method: str, t: CollectTarget, name: str,
    ) -> list[BaseModel]:
        self.calls.append((method, t.ip, name))
        self.in_flight[t.ip] = self.in_flight.get(t.ip, 0) + 1
        self.max_in_flight[t.ip] = max(
            self.max_in_flight.get(t.ip, 0), self.in_flight[t.ip],
        )
        try:
            await asyncio.sleep(0.001)
            if (t.ip, name) not in table:
                raise ItemUnsupported(name)
            answer = table[(t.ip, name)]
            if isinstance(answer, Exception):
                raise answer
            return answer
        finally:
            self.in_flight[t.ip] -= 1

    async def do_snmp(self, t: CollectTarget, name: str) -> list[BaseModel]:
        return await self._answer(self.snmp, "snmp", t, name)

    async def do_api(self, t: CollectTarget, name: str) -> list[BaseModel]:
        self._api_in_flight += 1
        self.max_api_in_flight = max(self.max_api_in_flight, self._api_in_flight)
        try:
            return await self._answer(self.api, "api", t, name)
        finally:
            self._api_in_flight -= 1

    def methods(self, name: str, ip: str = "10.0.0.1") -> list[str]:
        return [m for m, i, n in self.calls if n == name and i == ip]


# ── scopes and method order ──────────────────────────────────────


def test_scopes() -> None:
    assert items_for_scope("client") == CLIENT_ITEMS
    assert items_for_scope("full") == CLIENT_ITEMS + STATIC_ITEMS
    assert "get_fan" not in items_for_scope("client")
    with pytest.raises(ValueError):
        items_for_scope("everything")


def test_item_sources_come_from_the_config_file() -> None:
    sources = dc.item_sources()
    for name in CLIENT_ITEMS + STATIC_ITEMS:
        assert sources.get(name) in ("FAPI", "DAPI"), name


@pytest.mark.parametrize(
    ("item", "access", "expected"),
    [
        ("get_fan", "snmp", ["snmp"]),
        ("get_fan", "api", ["snmp"]),
        ("get_mac_table", "api", ["snmp"]),
        ("get_arp_table", "snmp", ["snmp"]),
        ("get_static_acl", "snmp", ["api"]),
        ("get_dynamic_acl", "api", ["api"]),
        ("get_version", "snmp", ["api"]),
        ("get_gbic_details", "snmp", ["api"]),
    ],
)
def test_method_order(item: str, access: str, expected: list[str]) -> None:
    """每種資料只走一種方式，跟設備上次是怎麼連上的無關。"""
    assert method_order(item, access) == expected


# ── collect_item ─────────────────────────────────────────────────


async def test_snmp_success_does_not_touch_the_api() -> None:
    net = Net()
    net.snmp[("10.0.0.1", "get_fan")] = [fan()]
    net.api[("10.0.0.1", "get_fan")] = [fan("fail")]

    result = await collect_item(target(), "get_fan", snmp=net.do_snmp, api=net.do_api)

    assert (result.status, result.via) == ("ok", "snmp")
    assert net.methods("get_fan") == ["snmp"]


async def test_snmp_failure_is_not_rescued_by_the_api() -> None:
    net = Net()
    net.snmp[("10.0.0.1", "get_fan")] = TimeoutError("walk timed out")
    net.api[("10.0.0.1", "get_fan")] = [fan()]

    result = await collect_item(target(), "get_fan", snmp=net.do_snmp, api=net.do_api)

    assert (result.status, result.via) == ("failed", None)
    assert result.error and "SNMP" in result.error
    assert net.methods("get_fan") == ["snmp"]


async def test_how_the_device_was_reached_does_not_change_the_method() -> None:
    net = Net()
    net.snmp[("10.0.0.1", "get_fan")] = [fan()]
    net.api[("10.0.0.1", "get_fan")] = [fan()]

    result = await collect_item(
        target(access="api"), "get_fan", snmp=net.do_snmp, api=net.do_api,
    )

    assert result.via == "snmp"
    assert net.methods("get_fan") == ["snmp"]


async def test_acl_is_never_attempted_over_snmp() -> None:
    net = Net()
    net.snmp[("10.0.0.1", "get_static_acl")] = [AclData(interface_name="GE1/0/1")]
    net.api[("10.0.0.1", "get_static_acl")] = RuntimeError("503")

    result = await collect_item(
        target(), "get_static_acl", snmp=net.do_snmp, api=net.do_api,
    )

    assert result.status == "failed"
    assert net.methods("get_static_acl") == ["api"]


async def test_failure_reports_only_the_method_that_was_used() -> None:
    net = Net()
    net.snmp[("10.0.0.1", "get_fan")] = TimeoutError("no answer")
    net.api[("10.0.0.1", "get_fan")] = RuntimeError("503")

    result = await collect_item(target(), "get_fan", snmp=net.do_snmp, api=net.do_api)

    assert result.status == "failed"
    assert result.error and "SNMP" in result.error and "API" not in result.error


async def test_item_nobody_can_collect_is_skipped_not_failed() -> None:
    net = Net()
    result = await collect_item(target(), "get_fan", snmp=net.do_snmp, api=net.do_api)
    assert result.status == "skipped"


async def test_snmp_failure_with_no_api_configured_is_a_failure() -> None:
    net = Net()
    net.snmp[("10.0.0.1", "get_fan")] = TimeoutError("no answer")
    result = await collect_item(target(), "get_fan", snmp=net.do_snmp, api=net.do_api)
    assert result.status == "failed"
    assert result.error and "API" not in result.error


async def test_cdp_is_skipped_on_hpe_without_any_request() -> None:
    net = Net()
    net.snmp[("10.0.0.1", "get_uplink_cdp")] = []
    result = await collect_item(
        target(vendor=DeviceType.HPE), "get_uplink_cdp",
        snmp=net.do_snmp, api=net.do_api,
    )
    assert result.status == "skipped"
    assert net.calls == []

    result = await collect_item(
        target(vendor=DeviceType.CISCO_IOS), "get_uplink_cdp",
        snmp=net.do_snmp, api=net.do_api,
    )
    assert result.status == "ok"


async def test_empty_result_is_a_success() -> None:
    """撈到「沒有任何一列」是有效的結果（例如沒有設定 ACL），不是失敗。"""
    net = Net()
    net.api[("10.0.0.1", "get_static_acl")] = []
    result = await collect_item(
        target(), "get_static_acl", snmp=net.do_snmp, api=net.do_api,
    )
    assert (result.status, result.items) == ("ok", [])


# ── collect_device ───────────────────────────────────────────────


async def test_per_device_parallelism_is_bounded() -> None:
    net = Net()
    names = ("get_fan", "get_power", "get_mac_table", "get_interface_status",
             "get_gbic_details", "get_error_count")
    for name in names:
        net.snmp[("10.0.0.1", name)] = []

    result = await collect_device(
        target(), names, snmp=net.do_snmp, api=net.do_api, parallel=2,
    )

    assert net.max_in_flight["10.0.0.1"] == 2
    assert [i.api_name for i in result.items] == list(names)
    assert result.status == "ok"


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (["ok", "ok"], "ok"),
        (["ok", "skipped"], "ok"),
        (["ok", "failed"], "partial"),
        (["failed", "failed", "skipped"], "failed"),
        (["skipped"], "ok"),
    ],
)
def test_device_status(statuses: list[str], expected: str) -> None:
    result = DeviceCollectResult(
        target=target(),
        items=[ItemResult(api_name=f"i{n}", status=s) for n, s in enumerate(statuses)],
    )
    assert result.status == expected


# ── database ─────────────────────────────────────────────────────


@pytest.fixture
async def factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine, maker = await make_database(tmp_path)
    async with maker() as session:
        session.add(MaintenanceConfig(maintenance_id=MID, tenant_group=FAB))
        await session.commit()
    yield maker
    await engine.dispose()


async def add_device(
    factory: async_sessionmaker[AsyncSession],
    ip: str,
    *,
    hostname: str | None = "SW-01",
    serial: str | None = "SN-1",
    status: str = "ok",
    reachable: bool | None = True,
    in_acceptance: bool = True,
    source: str = "snmp",
    vendor: str | None = "HPE",
) -> tuple[int, int]:
    async with factory() as session:
        device = Device(
            maintenance_id=MID, ip_address=ip, tenant_group=FAB, hostname=hostname,
            current_serial=serial, probe_status=status, is_reachable=reachable,
            in_acceptance=in_acceptance, identity_source=source, vendor=vendor,
        )
        session.add(device)
        await session.flush()
        identity = DeviceIdentity(
            device_id=device.id, serial_number=serial, hostname=hostname,
            is_current=True, first_seen_at=datetime(2026, 12, 1, 8, 0, 0),
            last_seen_at=datetime(2026, 12, 1, 8, 0, 0),
        ) if status in ("ok", "no_serial", "unconfirmed") else None
        if identity is not None:
            session.add(identity)
        await session.commit()
        return device.id, (identity.id if identity is not None else 0)


async def test_load_targets_filters_and_names(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await add_device(factory, "10.0.0.1", hostname="SW-01", serial="SN-1")
    await add_device(factory, "10.0.0.2", hostname=None, serial=None, status="no_serial")
    await add_device(factory, "10.0.0.3", hostname="SW-03", reachable=False)
    # 不列入驗收的設備照常撈（它身上的 Client 是維修前的基準）
    await add_device(factory, "10.0.0.4", hostname="SW-04", in_acceptance=False)
    await add_device(factory, "10.0.0.5", hostname="SW-05", status="unconfirmed")
    await add_device(factory, "10.0.0.6", hostname=None, status="no_access")
    await add_device(factory, "10.0.0.7", hostname="SW-07", reachable=None,
                     source="api", vendor="Cisco-NXOS")

    async with factory() as session:
        targets = await load_targets(session, MID, FAB)

    by_ip = {t.ip: t for t in targets}
    assert set(by_ip) == {"10.0.0.1", "10.0.0.2", "10.0.0.4", "10.0.0.7"}
    assert by_ip["10.0.0.1"].storage_name == "SW-01"
    assert by_ip["10.0.0.2"].storage_name == "10.0.0.2"   # 沒有 hostname → 用 IP
    assert by_ip["10.0.0.7"].access == "api"
    assert by_ip["10.0.0.7"].vendor == DeviceType.CISCO_NXOS


async def test_two_devices_with_the_same_hostname_get_distinct_names(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await add_device(factory, "10.0.0.1", hostname="SW-01", serial="SN-1")
    await add_device(factory, "10.0.0.2", hostname="sw-01.fab.example", serial="SN-2")

    async with factory() as session:
        targets = await load_targets(session, MID, FAB)

    assert [t.storage_name for t in targets] == [
        "SW-01 (10.0.0.1)", "sw-01.fab.example (10.0.0.2)",
    ]


async def _save(
    factory: async_sessionmaker[AsyncSession],
    t: CollectTarget,
    *items: ItemResult,
) -> None:
    async with factory() as session:
        await save_device_result(session, DeviceCollectResult(target=t, items=list(items)))
        await session.commit()


def ok(name: str, *rows: BaseModel) -> ItemResult:
    return ItemResult(api_name=name, status="ok", via="snmp", items=list(rows))


async def test_data_is_recorded_under_device_and_serial(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    device_id, identity_id = await add_device(factory, "10.0.0.1")
    t = target(device_id=device_id, identity_id=identity_id)

    await _save(factory, t, ok("get_fan", fan()), ok("get_mac_table", mac()))

    async with factory() as session:
        batches = (await session.execute(select(CollectionBatch))).scalars().all()
        latest = (await session.execute(select(LatestCollectionBatch))).scalars().all()
        fans = (await session.execute(select(FanRecord))).scalars().all()
    assert {(b.collection_type, b.device_id, b.identity_id) for b in batches} == {
        ("get_fan", device_id, identity_id), ("get_mac_table", device_id, identity_id),
    }
    assert {(row.device_id, row.identity_id) for row in latest} == {
        (device_id, identity_id),
    }
    assert [f.switch_hostname for f in fans] == ["SW-01"]


async def test_unchanged_data_creates_no_new_batch(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    device_id, identity_id = await add_device(factory, "10.0.0.1")
    t = target(device_id=device_id, identity_id=identity_id)

    await _save(factory, t, ok("get_fan", fan()))
    await _save(factory, t, ok("get_fan", fan()))
    await _save(factory, t, ok("get_fan", fan("fail")))

    async with factory() as session:
        count = len((await session.execute(select(CollectionBatch))).scalars().all())
    assert count == 2


async def test_failure_keeps_the_last_good_data_and_records_the_error(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    device_id, identity_id = await add_device(factory, "10.0.0.1")
    t = target(device_id=device_id, identity_id=identity_id)
    await _save(factory, t, ok("get_fan", fan()))

    await _save(
        factory, t,
        ItemResult(api_name="get_fan", status="failed", error="SNMP: timeout"),
    )

    async with factory() as session:
        fans = (await session.execute(select(FanRecord))).scalars().all()
        errors = (await session.execute(select(CollectionError))).scalars().all()
    assert len(fans) == 1
    assert [(e.collection_type, e.switch_hostname, e.error_message) for e in errors] == [
        ("get_fan", "SW-01", "SNMP: timeout"),
    ]

    # 下次成功 → 錯誤清掉
    await _save(factory, t, ok("get_fan", fan()))
    async with factory() as session:
        assert (await session.execute(select(CollectionError))).scalars().all() == []


async def test_replacement_starts_fresh_but_keeps_the_old_devices_history(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """同 IP、同 hostname、序號變了：新機的資料不能被當成「跟舊機一樣所以略過」，
    舊機的批次要留著。"""
    device_id, old_identity = await add_device(factory, "10.0.0.1")
    await _save(
        factory, target(device_id=device_id, identity_id=old_identity),
        ok("get_fan", fan()),
    )
    new_identity = old_identity + 100

    # 新機回報的內容和舊機一模一樣
    await _save(
        factory, target(device_id=device_id, identity_id=new_identity),
        ok("get_fan", fan()),
    )

    async with factory() as session:
        batches = (
            await session.execute(select(CollectionBatch).order_by(CollectionBatch.id))
        ).scalars().all()
        latest = (await session.execute(select(LatestCollectionBatch))).scalars().all()
    assert [b.identity_id for b in batches] == [old_identity, new_identity]
    assert [(row.identity_id, row.batch_id) for row in latest] == [
        (new_identity, batches[1].id),
    ]


async def test_rename_moves_current_data_to_the_new_name(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    device_id, identity_id = await add_device(factory, "10.0.0.1")
    await _save(
        factory, target(device_id=device_id, identity_id=identity_id, name="SW-OLD"),
        ok("get_mac_table", mac()),
    )

    await _save(
        factory, target(device_id=device_id, identity_id=identity_id, name="SW-NEW"),
        ok("get_mac_table", mac()),
    )

    async with factory() as session:
        latest = (await session.execute(select(LatestCollectionBatch))).scalars().all()
        rows = (
            await session.execute(
                select(MacTableRecord).where(MacTableRecord.batch_id == latest[0].batch_id)
            )
        ).scalars().all()
    assert [row.switch_hostname for row in latest] == ["SW-NEW"]
    assert [r.switch_hostname for r in rows] == ["SW-NEW"]


async def test_a_name_taken_over_from_another_device_does_not_collide(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    first, first_identity = await add_device(factory, "10.0.0.1")
    second, second_identity = await add_device(factory, "10.0.0.2", serial="SN-2")
    await _save(
        factory, target(device_id=first, identity_id=first_identity, name="SW-01"),
        ok("get_fan", fan()),
    )

    await _save(
        factory,
        target(device_id=second, identity_id=second_identity, name="SW-01", ip="10.0.0.2"),
        ok("get_fan", fan("fail")),
    )

    async with factory() as session:
        latest = (await session.execute(select(LatestCollectionBatch))).scalars().all()
    assert [(row.device_id, row.switch_hostname) for row in latest] == [(second, "SW-01")]


# ── the whole service ────────────────────────────────────────────


def service(
    factory: async_sessionmaker[AsyncSession], net: Net, **kw,
) -> DeviceCollectionService:
    return DeviceCollectionService(
        session_factory=session_context(factory),
        snmp_factory=lambda: net.do_snmp,
        api_factory=lambda http: net.do_api,
        **kw,
    )


async def test_collect_runs_every_eligible_device_and_reports_progress(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await add_device(factory, "10.0.0.1", hostname="SW-01", serial="SN-1")
    await add_device(factory, "10.0.0.2", hostname="SW-02", serial="SN-2")
    await add_device(factory, "10.0.0.3", hostname="SW-03", serial="SN-3")
    await add_device(factory, "10.0.0.9", hostname="SW-09", reachable=False)
    net = Net()
    for ip in ("10.0.0.1", "10.0.0.2", "10.0.0.3"):
        net.snmp[(ip, "get_mac_table")] = [mac()]
        net.snmp[(ip, "get_interface_status")] = []
        net.api[(ip, "get_static_acl")] = []
        net.api[(ip, "get_dynamic_acl")] = []
    net.snmp[("10.0.0.2", "get_mac_table")] = TimeoutError("slow")   # 無 API 後備
    for name in CLIENT_ITEMS:                                        # 全部失敗
        net.snmp[("10.0.0.3", name)] = TimeoutError("dead")
        net.api[("10.0.0.3", name)] = RuntimeError("503")
    seen: list[tuple[int, int]] = []

    async def progress(done: int, total: int) -> None:
        seen.append((done, total))

    summary = await service(factory, net).collect(MID, FAB, "client", progress=progress)

    assert summary == {
        "collected_ok": 1, "collected_partial": 1, "collected_failed": 1,
    }
    assert seen[0] == (0, 3) and seen[-1] == (3, 3)
    assert not any(ip == "10.0.0.9" for _, ip, _ in net.calls)
    assert not any(name == "get_fan" for _, _, name in net.calls)

    async with factory() as session:
        macs = (await session.execute(select(MacTableRecord))).scalars().all()
        errors = (await session.execute(select(CollectionError))).scalars().all()
    assert [m.switch_hostname for m in macs] == ["SW-01"]
    assert {(e.switch_hostname, e.collection_type) for e in errors} == {
        ("SW-02", "get_mac_table"),
        *(("SW-03", name) for name in CLIENT_ITEMS if name != "get_arp_table"),
    }


async def test_collect_with_nothing_to_collect(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    assert await service(factory, Net()).collect(MID, FAB, "full") == {}


async def test_api_requests_are_limited_across_devices(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    net = Net()
    for i in range(1, 9):
        ip = f"10.0.0.{i}"
        await add_device(factory, ip, hostname=f"SW-{i}", serial=f"SN-{i}")
        net.api[(ip, "get_static_acl")] = []
        net.api[(ip, "get_dynamic_acl")] = []

    await service(factory, net, api_concurrency=3, device_concurrency=8).collect(
        MID, FAB, "client",
    )

    assert net.max_api_in_flight == 3


async def test_a_stuck_device_is_cut_off_and_does_not_block_the_others(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await add_device(factory, "10.0.0.1", hostname="SW-01", serial="SN-1")
    await add_device(factory, "10.0.0.2", hostname="SW-02", serial="SN-2")
    net = Net()
    net.snmp[("10.0.0.2", "get_mac_table")] = [mac()]

    async def snmp(t: CollectTarget, name: str) -> list[BaseModel]:
        if t.ip == "10.0.0.1":
            await asyncio.sleep(30)
        return await net.do_snmp(t, name)

    svc = DeviceCollectionService(
        session_factory=session_context(factory),
        snmp_factory=lambda: snmp, api_factory=lambda http: net.do_api,
        device_timeout=0.2,
    )
    summary = await svc.collect(MID, FAB, "client")

    assert summary == {"collected_failed": 1, "collected_ok": 1}
    async with factory() as session:
        errors = (await session.execute(select(CollectionError))).scalars().all()
    assert {e.switch_hostname for e in errors} == {"SW-01"}
    # 只有卡住沒撈完的項目算失敗；同一台已經撈完的（走 API 的 ACL）照常算數
    assert {e.collection_type for e in errors} == {"get_mac_table", "get_interface_status"}
    assert all("秒未完成" in e.error_message for e in errors)


async def test_waiting_in_line_for_the_api_does_not_count_against_the_device(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """API 同時只能幾個請求：排隊是在等別台，不能算成這台設備太慢。"""
    for index in range(1, 5):
        await add_device(
            factory, f"10.0.0.{index}", hostname=f"SW-{index:02d}", serial=f"SN-{index}",
        )

    async def snmp(t: CollectTarget, name: str) -> list[BaseModel]:
        raise ItemUnsupported(name)

    async def api(t: CollectTarget, name: str) -> list[BaseModel]:
        if name != "get_static_acl":
            raise ItemUnsupported(name)
        await asyncio.sleep(0.15)  # 每個請求都比整台的上限（0.2 秒）短
        return []

    svc = DeviceCollectionService(
        session_factory=session_context(factory),
        snmp_factory=lambda: snmp, api_factory=lambda http: api,
        device_timeout=0.2, api_concurrency=1,   # 四台排成一列，最後一台要等 0.45 秒
    )
    await svc.collect(MID, FAB, "client")

    async with factory() as session:
        errors = (await session.execute(select(CollectionError))).scalars().all()
    assert errors == []


async def test_a_device_of_unknown_vendor_says_so_instead_of_failing_to_parse(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    await add_device(factory, "10.0.0.1", hostname="SW-01", serial="SN-1", vendor=None)
    net = Net()
    net.snmp[("10.0.0.1", "get_mac_table")] = [mac()]
    net.api[("10.0.0.1", "get_static_acl")] = []

    svc = DeviceCollectionService(
        session_factory=session_context(factory),
        snmp_factory=lambda: net.do_snmp, api_factory=lambda http: net.do_api,
    )
    await svc.collect(MID, FAB, "client")

    assert not [c for c in net.calls if c[0] == "api"]          # 不猜廠牌去打 API
    assert ("snmp", "10.0.0.1", "get_mac_table") in net.calls   # 不分廠牌的項目照撈
    async with factory() as session:
        errors = (await session.execute(select(CollectionError))).scalars().all()
    assert {e.collection_type for e in errors} == {"get_static_acl", "get_dynamic_acl"}
    assert all("認不出這台設備的廠牌" in e.error_message for e in errors)


async def test_a_rename_keeps_what_this_round_did_not_collect(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """改名（或出現同名的另一台）不可以把這一輪沒撈的項目清掉。"""
    device_id, identity_id = await add_device(factory, "10.0.0.1")
    old = target(device_id=device_id, identity_id=identity_id, name="SW-OLD")
    await _save(factory, old, ok("get_mac_table", mac()), ok("get_fan", fan()))

    new = target(device_id=device_id, identity_id=identity_id, name="SW-NEW")
    await _save(factory, new, ok("get_mac_table", mac()))  # 這一輪只撈 Client 相關

    async with factory() as session:
        latest = (await session.execute(select(LatestCollectionBatch))).scalars().all()
    assert sorted((r.collection_type, r.switch_hostname) for r in latest) == [
        ("get_fan", "SW-NEW"), ("get_mac_table", "SW-NEW"),
    ]



async def test_one_api_timeout_stops_further_api_requests_to_that_device(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    """API 等一台設備等到逾時：這一輪不再對它送請求，別台照常。"""
    await add_device(factory, "10.0.0.1", hostname="SW-01", serial="SN-1")
    await add_device(factory, "10.0.0.2", hostname="SW-02", serial="SN-2")
    asked: list[tuple[str, str]] = []
    in_flight: dict[str, int] = {}
    overlapped: list[str] = []

    async def snmp(t: CollectTarget, name: str) -> list[BaseModel]:
        raise ItemUnsupported(name)

    async def api(t: CollectTarget, name: str) -> list[BaseModel]:
        asked.append((t.ip, name))
        in_flight[t.ip] = in_flight.get(t.ip, 0) + 1
        if in_flight[t.ip] > 1:
            overlapped.append(t.ip)
        try:
            await asyncio.sleep(0.01)
            if t.ip == "10.0.0.1":
                raise dc.ApiUnresponsive("等了 30 秒沒有回應")
            return []
        finally:
            in_flight[t.ip] -= 1

    svc = DeviceCollectionService(
        session_factory=session_context(factory),
        snmp_factory=lambda: snmp, api_factory=lambda http: api,
    )
    await svc.collect(MID, FAB, "full")

    assert len([a for a in asked if a[0] == "10.0.0.1"]) == 1
    assert len([a for a in asked if a[0] == "10.0.0.2"]) == len(dc.API_ITEMS)
    assert overlapped == []
    async with factory() as session:
        errors = (await session.execute(select(CollectionError))).scalars().all()
    assert {e.collection_type for e in errors} == set(dc.API_ITEMS)


async def test_fetcher_does_not_retry_a_request_the_api_is_still_working_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from app.core.config import settings
    from app.fetchers.base import FetchContext
    from app.fetchers.configured import ConfiguredFetcher

    monkeypatch.setattr(settings.fetcher_source.fapi, "base_url", "http://127.0.0.1:1")
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("slow", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await ConfiguredFetcher("get_static_acl", "FAPI").fetch(
            FetchContext(
                switch_ip="10.0.0.1", switch_hostname="SW-01",
                device_type=DeviceType.HPE, tenant_group=FAB, http=http,
                maintenance_id=MID,
            )
        )

    assert calls == 1
    assert (result.success, result.unresponsive) == (False, True)


async def test_saving_never_takes_more_than_a_third_of_the_database_connections(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "db_pool_size", 3)
    monkeypatch.setattr(settings, "db_max_overflow", 3)
    for index in range(1, 13):
        await add_device(
            factory, f"10.0.0.{index}", hostname=f"SW-{index:02d}", serial=f"SN-{index}",
        )

    async def nothing(t: CollectTarget, name: str) -> list[BaseModel]:
        raise ItemUnsupported(name)   # 每一台都馬上撈完，同時湧進存檔

    inner = session_context(factory)
    open_now = 0
    most = 0

    @contextlib.asynccontextmanager
    async def counted():
        nonlocal open_now, most
        async with inner() as session:
            open_now += 1
            most = max(most, open_now)
            try:
                await asyncio.sleep(0.01)
                yield session
            finally:
                open_now -= 1

    svc = DeviceCollectionService(
        session_factory=counted, snmp_factory=lambda: nothing, api_factory=lambda http: nothing,
    )
    summary = await svc.collect(MID, FAB, "client")

    assert sum(summary.values()) == 12
    assert most <= 2


# ── 登入設備下指令：畫面讀不懂 ─────────────────────────────────────


def _direct(monkeypatch: pytest.MonkeyPatch, screen: str, parse) -> dc.CollectFn:  # type: ignore[no-untyped-def]
    """登入設備下指令的撈法：設備回 screen，解析器是 parse。"""
    from app.core.config import settings
    from app.fetchers.base import FetchResult
    from app.fetchers.registry import FetcherRegistry
    from app.parsers import parser_registry

    class Fetcher:
        async def fetch(self, ctx):  # type: ignore[no-untyped-def]
            return FetchResult(raw_output=screen)

    class Parser:
        def parse(self, raw):  # type: ignore[no-untyped-def]
            return parse(raw)

    monkeypatch.setattr(settings.ssh, "enabled", True)
    monkeypatch.setattr(FetcherRegistry, "__contains__", lambda self, name: True)
    monkeypatch.setattr(FetcherRegistry, "get_or_raise", lambda self, name: Fetcher())
    monkeypatch.setattr(parser_registry, "get", lambda **kw: Parser())
    return dc.make_api_collect(None)


async def _unsupported(t: CollectTarget, name: str) -> list[BaseModel]:
    raise ItemUnsupported(name)


async def test_a_screen_the_parser_cannot_read_skips_the_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """登得進設備、指令也下了，回來的畫面讀不懂：跳過這個項目，不算撈取失敗。"""
    def crash(raw: str) -> list[BaseModel]:
        raise ValueError("讀不懂")

    api = _direct(monkeypatch, "一些看不懂的字\n第二行", crash)
    result = await collect_item(target(), "get_static_acl", snmp=_unsupported, api=api)

    assert (result.status, result.error) == ("skipped", None)
    # 畫面留給 AI 試
    assert (result.raw, result.parse_problem) == ("一些看不懂的字\n第二行", "error")


@pytest.mark.parametrize("screen", [
    "                 ^\n % Unrecognized command found at '^' position.",
    "% Invalid input detected at '^' marker.",
    "Syntax error while parsing 'show something'",
])
async def test_a_device_that_rejects_the_command_is_not_saved_as_no_data(
    monkeypatch: pytest.MonkeyPatch, screen: str,
) -> None:
    api = _direct(monkeypatch, screen, lambda raw: [])
    result = await collect_item(target(), "get_static_acl", snmp=_unsupported, api=api)

    assert (result.status, result.raw) == ("skipped", None)


async def test_a_screen_that_is_not_an_answer_to_the_command_is_not_saved_as_no_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """靜態 ACL 的指令一定會列出介面：一行介面都沒有的畫面不是它的答案。"""
    api = _direct(monkeypatch, "some output nobody has seen before\nline two", lambda raw: [])
    result = await collect_item(target(), "get_static_acl", snmp=_unsupported, api=api)

    assert result.status == "skipped"
    assert result.raw and result.parse_problem == "error"      # 留給 AI 試


async def test_a_device_that_really_has_nothing_is_still_saved_as_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = _direct(monkeypatch, "interface GigabitEthernet1/0/1\n#", lambda raw: [])
    result = await collect_item(target(), "get_static_acl", snmp=_unsupported, api=api)

    assert (result.status, result.items) == ("ok", [])
