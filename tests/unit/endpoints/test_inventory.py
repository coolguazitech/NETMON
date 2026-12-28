"""Inventory API, end to end against a real (SQLite) database.

Only the network is faked: what ping / SNMP answer per IP.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.api.endpoints import inventory as inventory_api
from app.api.endpoints.auth import get_current_user
from app.core.enums import DeviceType, TenantGroup
from app.db.base import Base, get_async_session
from app.db.models import MaintenanceConfig
from app.parsers.protocols import (
    DeviceIdentityData,
    FanStatusData,
    MacTableData,
    NeighborData,
)
from app.services.device_collection import (
    DeviceCollectionService,
    ItemUnsupported,
)
from app.services.discovery import DiscoveryService

pytest.importorskip("aiosqlite")

MID = "MAINT-001"
ROOT = {"user_id": 1, "username": "root", "role": "ROOT", "maintenance_id": None}
# 沒帶憑證的人會被當成這樣
GUEST = {"user_id": None, "username": None, "role": "GUEST", "maintenance_id": None}
OTHER_PM = {"user_id": 4, "username": "pm2", "role": "PM", "maintenance_id": "OTHER"}


class Env:
    def __init__(self, client: AsyncClient, service: DiscoveryService, app: FastAPI) -> None:
        self.client = client
        self.service = service
        self.app = app
        self.ping: dict[str, bool] = {}
        self.snmp: dict[str, str] = {}  # ip -> serial
        self.names: dict[str, str] = {}  # ip -> hostname（沒給就是 SW-<ip>）
        # (ip, item) -> rows collected over SNMP
        self.data: dict[tuple[str, str], list] = {}

    def login(self, user: dict) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: user


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(MaintenanceConfig(maintenance_id=MID))
        await session.commit()

    @asynccontextmanager
    async def ctx() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with ctx() as session:
            yield session

    app = FastAPI()
    app.include_router(inventory_api.router, prefix="/inventory")
    app.dependency_overrides[get_async_session] = session_dep

    holder: dict[str, Env] = {}

    async def ping(fab: TenantGroup, ips: list[str]) -> dict[str, bool]:
        return {ip: holder["env"].ping[ip] for ip in ips if ip in holder["env"].ping}

    async def snmp(ip: str) -> DeviceIdentityData:
        serial = holder["env"].snmp.get(ip)
        if serial is None:
            raise TimeoutError(ip)
        return DeviceIdentityData(
            serial_number=serial, hostname=holder["env"].names.get(ip, f"SW-{ip}"),
            vendor=DeviceType.HPE,
        )

    async def api(*args: object) -> None:
        return None

    async def collect_snmp(target, name: str) -> list:
        if (target.ip, name) not in holder["env"].data:
            raise ItemUnsupported(name)
        return holder["env"].data[(target.ip, name)]

    async def collect_api(target, name: str) -> list:
        raise ItemUnsupported(name)

    collector = DeviceCollectionService(
        session_factory=ctx,
        snmp_factory=lambda: collect_snmp,
        api_factory=lambda http: collect_api,
    )

    async def collect_stage(mid, fab, scope, progress) -> dict[str, int]:
        return await collector.collect(mid, fab, scope, progress=progress)

    async def assemble_stage(mid: str) -> None:
        return None

    service = DiscoveryService(
        session_factory=ctx, ping=ping, snmp_probe=snmp, api_probe=api,
        collect=collect_stage, assemble=assemble_stage,
    )
    monkeypatch.setattr(inventory_api, "get_discovery_service", lambda: service)
    # 日誌寫進同一個測試資料庫
    monkeypatch.setattr("app.services.system_log.get_session_context", ctx)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        e = Env(client, service, app)
        e.factory = factory
        holder["env"] = e
        e.login(ROOT)
        yield e
    await engine.dispose()


async def test_fab_plus_ip_list_is_all_it_takes(env: Env) -> None:
    env.ping = {"10.0.0.1": True, "10.0.0.2": False}
    env.snmp = {"10.0.0.1": "SN-1"}

    resp = await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12",
        "ips": "10.0.0.2\n10.0.0.1, 10.0.0.1  not-an-ip",
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["added"] == ["10.0.0.2", "10.0.0.1"]
    assert body["duplicates"] == ["10.0.0.1"]
    assert body["invalid"] == ["not-an-ip"]
    assert body["run_id"] is not None

    await env.service.wait(MID)

    inv = (await env.client.get(f"/inventory/{MID}")).json()
    assert inv["tenant_group"] == "F12"
    assert inv["run"]["status"] == "done"
    # 加入設備只辨識身分；資料等使用者調整完清單再撈
    assert inv["run"]["summary"] == {"ok": 1, "unreachable": 1}
    assert [d["ip_address"] for d in inv["devices"]] == ["10.0.0.1", "10.0.0.2"]
    first, second = inv["devices"]
    assert first["serial_number"] == "SN-1"
    assert first["hostname"] == "SW-10.0.0.1"
    assert first["vendor"] == "HPE"
    assert first["access_method"] == "snmp"
    assert first["probe_status"] == "ok"
    assert second["probe_status"] == "unreachable"
    assert second["is_reachable"] is False


async def test_devices_are_sorted_numerically_by_ip(env: Env) -> None:
    await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "discover": False,
        "ips": ["10.0.0.10", "10.0.0.9", "10.0.0.100"],
    })
    inv = (await env.client.get(f"/inventory/{MID}")).json()
    assert [d["ip_address"] for d in inv["devices"]] == [
        "10.0.0.9", "10.0.0.10", "10.0.0.100",
    ]
    assert inv["run"] is None


async def test_adding_without_a_fab_is_rejected(env: Env) -> None:
    resp = await env.client.post(
        f"/inventory/{MID}/devices", json={"ips": "10.0.0.1"},
    )
    assert resp.status_code == 400
    assert (await env.client.get(f"/inventory/{MID}")).json()["devices"] == []


async def test_no_valid_ip_is_rejected(env: Env) -> None:
    resp = await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "hello 10.0.0.0/24",
    })
    assert resp.status_code == 400


async def test_set_fab_then_add_again_skips_existing(env: Env) -> None:
    assert (
        await env.client.put(f"/inventory/{MID}/fab", json={"tenant_group": "F18"})
    ).status_code == 200
    await env.client.post(
        f"/inventory/{MID}/devices", json={"ips": "10.0.0.1", "discover": False},
    )
    resp = await env.client.post(
        f"/inventory/{MID}/devices",
        json={"ips": "10.0.0.1 10.0.0.2", "discover": False},
    )
    assert resp.json()["added"] == ["10.0.0.2"]
    assert resp.json()["already_present"] == ["10.0.0.1"]


async def test_rediscover_detects_replacement(env: Env) -> None:
    env.ping = {"10.0.0.1": True}
    env.snmp = {"10.0.0.1": "SN-OLD"}
    await env.client.post(
        f"/inventory/{MID}/devices", json={"tenant_group": "F12", "ips": "10.0.0.1"},
    )
    await env.service.wait(MID)

    env.snmp = {"10.0.0.1": "SN-NEW"}
    resp = await env.client.post(f"/inventory/{MID}/discover")
    assert resp.status_code == 200 and resp.json()["started"] is True
    await env.service.wait(MID)

    inv = (await env.client.get(f"/inventory/{MID}")).json()
    assert inv["devices"][0]["serial_number"] == "SN-NEW"
    assert inv["run"]["summary"] == {"ok": 1, "replaced": 1}


async def test_retire_and_delete(env: Env) -> None:
    env.ping = {"10.0.0.1": True}
    env.snmp = {"10.0.0.1": "SN-1"}
    await env.client.post(
        f"/inventory/{MID}/devices", json={"tenant_group": "F12", "ips": "10.0.0.1"},
    )
    await env.service.wait(MID)
    device_id = (await env.client.get(f"/inventory/{MID}")).json()["devices"][0]["id"]

    resp = await env.client.patch(
        f"/inventory/{MID}/devices/{device_id}",
        json={"in_acceptance": False, "description": "sunset"},
    )
    assert resp.json()["in_acceptance"] is False
    assert "is_retired" not in resp.json()  # 「已下線」已併入「不列入驗收」
    assert resp.json()["description"] == "sunset"

    assert (
        await env.client.delete(f"/inventory/{MID}/devices/{device_id}")
    ).status_code == 200
    assert (await env.client.get(f"/inventory/{MID}")).json()["devices"] == []
    assert (
        await env.client.delete(f"/inventory/{MID}/devices/{device_id}")
    ).status_code == 404


async def test_removing_a_device_takes_everything_it_left_behind(env: Env) -> None:
    from datetime import datetime

    from sqlalchemy import func, select

    from app.db.models import (
        AiParseJob, ClientRecord, CollectionBatch, CollectionError, Device,
        LatestCollectionBatch, MacTableRecord,
    )

    env.ping = {"10.0.0.1": True, "10.0.0.2": True}
    env.snmp = {"10.0.0.1": "SN-1", "10.0.0.2": "SN-2"}
    await env.client.post(
        f"/inventory/{MID}/devices", json={"tenant_group": "F12", "ips": "10.0.0.1 10.0.0.2"},
    )
    await env.service.wait(MID)
    listed = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    gone, kept = (d["id"] for d in sorted(listed, key=lambda d: d["ip_address"]))
    now = datetime(2026, 12, 20, 3, 0)
    session_dep = env.app.dependency_overrides[get_async_session]

    async for session in session_dep():
        for device_id, name in ((gone, "SW-10.0.0.1"), (kept, "SW-10.0.0.2")):
            batch = CollectionBatch(
                collection_type="get_mac_table", maintenance_id=MID,
                switch_hostname=name, device_id=device_id, collected_at=now,
            )
            session.add(batch)
            await session.flush()
            session.add_all([
                MacTableRecord(
                    batch_id=batch.id, switch_hostname=name, maintenance_id=MID,
                    collected_at=now, mac_address="02:00:00:00:00:01",
                    interface_name="Gi1/0/1", vlan_id=10,
                ),
                LatestCollectionBatch(
                    maintenance_id=MID, collection_type="get_mac_table",
                    switch_hostname=name, device_id=device_id, batch_id=batch.id,
                    data_hash="x", collected_at=now, last_checked_at=now,
                ),
                CollectionError(
                    maintenance_id=MID, collection_type="get_fan", switch_hostname=name,
                    device_id=device_id, error_message="timeout",
                ),
                AiParseJob(
                    maintenance_id=MID, device_id=device_id, identity_id=device_id,
                    storage_name=name, api_name="get_fan", vendor="hpe", raw_hash="h",
                    raw="raw", reason="empty", status="pending",
                ),
            ])
        session.add(ClientRecord(
            maintenance_id=MID, client_id=1, mac_address="02:00:00:00:00:01",
            switch_hostname="SW-10.0.0.1", collected_at=now,
        ))
        for device in (await session.execute(select(Device))).scalars():
            device.upstream_group = min(gone, kept)

    impact = (await env.client.get(f"/inventory/{MID}/devices/{gone}/removal-impact")).json()
    assert impact["clients"] == 1
    assert impact["pair_with"] == ["SW-10.0.0.2"]
    assert impact["is_gateway"] is False

    assert (await env.client.delete(f"/inventory/{MID}/devices/{gone}")).status_code == 200
    await env.service.wait(MID)
    # 接在它底下的客戶端一起移除
    async for session in session_dep():
        assert await session.scalar(select(func.count()).select_from(ClientRecord)) == 0

    async for session in session_dep():
        for model in (CollectionBatch, LatestCollectionBatch, CollectionError, AiParseJob):
            left = (await session.execute(select(model.device_id))).scalars().all()
            assert gone not in left, model.__name__
        # 別台撈到的不動
        assert (await session.execute(select(CollectionBatch.device_id))).scalars().all() == [kept]
        assert await session.scalar(select(func.count()).select_from(MacTableRecord)) == 1
        other = await session.get(Device, kept)
        assert other.upstream_group is None   # 剩一台不成對


async def test_discover_without_fab_or_unknown_maintenance(env: Env) -> None:
    assert (await env.client.post(f"/inventory/{MID}/discover")).status_code == 400
    assert (await env.client.get("/inventory/NOPE")).status_code == 404
    assert (await env.client.post("/inventory/NOPE/discover")).status_code == 400


async def test_permissions(env: Env) -> None:
    env.login(GUEST)
    assert (await env.client.get(f"/inventory/{MID}")).status_code == 200
    assert (
        await env.client.post(f"/inventory/{MID}/devices", json={"ips": "10.0.0.1"})
    ).status_code == 403
    assert (await env.client.post(f"/inventory/{MID}/discover")).status_code == 403

    # 別的專案的負責人：看得到，改不了
    env.login(OTHER_PM)
    assert (await env.client.get(f"/inventory/{MID}")).status_code == 200
    refused = await env.client.put(f"/inventory/{MID}/fab", json={"tenant_group": "F18"})
    assert (refused.status_code, refused.json()["detail"]) == (403, "您只能修改自己的專案")


# ── collect + per-device data ────────────────────────────────────


async def _setup_two_switches(env: Env) -> dict[str, int]:
    env.ping = {"10.0.0.1": True, "10.0.0.2": True}
    env.snmp = {"10.0.0.1": "SN-1", "10.0.0.2": "SN-2"}
    await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "10.0.0.1 10.0.0.2", "discover": False,
    })
    inv = (await env.client.get(f"/inventory/{MID}")).json()
    return {d["ip_address"]: d["id"] for d in inv["devices"]}


async def test_collect_then_read_everything_about_one_device(env: Env) -> None:
    ids = await _setup_two_switches(env)
    env.data = {
        ("10.0.0.1", "get_fan"): [FanStatusData(fan_id="1", status="ok")],
        ("10.0.0.1", "get_mac_table"): [MacTableData(
            mac_address="aa:bb:cc:00:00:01", interface_name="GE1/0/1", vlan_id=10,
        )],
        ("10.0.0.1", "get_uplink_lldp"): [
            NeighborData(local_interface="XGE1/0/49",
                         remote_hostname="sw-10.0.0.2.fab.example",
                         remote_interface="XGE1/0/1"),
            NeighborData(local_interface="XGE1/0/50", remote_hostname="CORE-99",
                         remote_interface="Eth1/1"),
        ],
    }

    resp = await env.client.post(f"/inventory/{MID}/collect")
    assert resp.status_code == 200 and resp.json()["started"] is True
    await env.service.wait(MID)

    run = (await env.client.get(f"/inventory/{MID}")).json()["run"]
    assert (run["status"], run["scope"]) == ("done", "full")
    assert run["summary"] == {"ok": 2, "collected_ok": 2}

    body = (
        await env.client.get(f"/inventory/{MID}/devices/{ids['10.0.0.1']}/data")
    ).json()
    assert body["device"]["serial_number"] == "SN-1"
    assert [i["serial_number"] for i in body["identities"]] == ["SN-1"]
    data = body["data"]
    assert set(data) == {"get_fan", "get_mac_table", "get_uplink_lldp"}
    assert data["get_fan"]["rows"] == [{"fan_id": "1", "status": "ok"}]
    assert data["get_fan"]["collected_at"] is not None
    assert data["get_mac_table"]["rows"][0]["mac_address"] == "AA:BB:CC:00:00:01"
    # 鄰居對回清冊：名稱帶網域、大小寫不同也對得到；清冊外的鄰居為 None
    neighbors = {
        r["remote_hostname"]: r["remote_device_id"]
        for r in data["get_uplink_lldp"]["rows"]
    }
    assert neighbors == {
        "sw-10.0.0.2.fab.example": ids["10.0.0.2"], "CORE-99": None,
    }

    # 沒撈到任何東西的那台
    other = (
        await env.client.get(f"/inventory/{MID}/devices/{ids['10.0.0.2']}/data")
    ).json()
    assert other["data"] == {}


async def test_before_and_after_a_replacement(env: Env) -> None:
    ids = await _setup_two_switches(env)
    device_id = ids["10.0.0.1"]
    env.data = {("10.0.0.1", "get_fan"): [FanStatusData(fan_id="1", status="ok")]}
    await env.client.post(f"/inventory/{MID}/collect")
    await env.service.wait(MID)

    # 換機：同 IP，新序號，新機有兩顆風扇
    env.snmp["10.0.0.1"] = "SN-1-NEW"
    env.data = {("10.0.0.1", "get_fan"): [
        FanStatusData(fan_id="1", status="ok"), FanStatusData(fan_id="2", status="ok"),
    ]}
    await env.client.post(f"/inventory/{MID}/collect")
    await env.service.wait(MID)

    now = (await env.client.get(f"/inventory/{MID}/devices/{device_id}/data")).json()
    assert [(i["serial_number"], i["is_current"]) for i in now["identities"]] == [
        ("SN-1-NEW", True), ("SN-1", False),
    ]
    assert len(now["data"]["get_fan"]["rows"]) == 2

    old_id = now["identities"][1]["id"]
    before = (
        await env.client.get(
            f"/inventory/{MID}/devices/{device_id}/data",
            params={"identity_id": old_id},
        )
    ).json()
    assert before["identity_id"] == old_id
    assert len(before["data"]["get_fan"]["rows"]) == 1

    assert (
        await env.client.get(
            f"/inventory/{MID}/devices/{device_id}/data", params={"identity_id": 99999},
        )
    ).status_code == 404


async def test_failed_item_shows_its_error_next_to_the_last_good_data(env: Env) -> None:
    ids = await _setup_two_switches(env)
    env.data = {("10.0.0.1", "get_fan"): [FanStatusData(fan_id="1", status="ok")]}
    await env.client.post(f"/inventory/{MID}/collect")
    await env.service.wait(MID)

    async def failing(target, name):
        raise TimeoutError("walk timed out")

    env.data = {}
    from app.services.device_collection import DeviceCollectionService as Svc

    collector = Svc(
        session_factory=env.service._session_factory,
        snmp_factory=lambda: failing, api_factory=lambda http: failing,
    )

    async def stage(mid, fab, scope, progress):
        return await collector.collect(mid, fab, scope, progress=progress)

    env.service._collect = stage
    await env.client.post(f"/inventory/{MID}/collect", json={"scope": "full"})
    await env.service.wait(MID)

    fan_entry = (
        await env.client.get(f"/inventory/{MID}/devices/{ids['10.0.0.1']}/data")
    ).json()["data"]["get_fan"]
    assert fan_entry["rows"] == [{"fan_id": "1", "status": "ok"}]
    assert "timed out" in fan_entry["error"]


async def test_collect_scope_validation_and_permissions(env: Env) -> None:
    await _setup_two_switches(env)
    assert (
        await env.client.post(f"/inventory/{MID}/collect", json={"scope": "nope"})
    ).status_code == 422

    resp = await env.client.post(f"/inventory/{MID}/collect", json={"scope": "client"})
    assert resp.status_code == 200
    await env.service.wait(MID)
    assert (await env.client.get(f"/inventory/{MID}")).json()["run"]["scope"] == "client"

    env.login(GUEST)
    assert (await env.client.post(f"/inventory/{MID}/collect")).status_code == 403


async def test_summary_gives_one_comparable_line_per_device(env: Env) -> None:
    from app.parsers.protocols import InterfaceStatusData, VersionData

    ids = await _setup_two_switches(env)
    env.data = {
        ("10.0.0.1", "get_fan"): [
            FanStatusData(fan_id="1", status="ok"),
            FanStatusData(fan_id="2", status="fail"),
        ],
        ("10.0.0.1", "get_mac_table"): [
            MacTableData(mac_address=f"aa:bb:cc:00:00:0{i}",
                         interface_name="GE1/0/1", vlan_id=10)
            for i in range(1, 4)
        ],
        ("10.0.0.1", "get_interface_status"): [
            InterfaceStatusData(interface_name="GE1/0/1", link_status="up"),
            InterfaceStatusData(interface_name="GE1/0/2", link_status="down"),
        ],
        ("10.0.0.1", "get_version"): [VersionData(packages=["flash:/a.bin", "b.bin"])],
        ("10.0.0.1", "get_uplink_lldp"): [NeighborData(
            local_interface="XGE1/0/49", remote_hostname="CORE", remote_interface="E1",
        )],
        # 撈到「0 筆」與「沒撈過」要分得出來
        ("10.0.0.1", "get_gbic_details"): [],
        ("10.0.0.2", "get_power"): TimeoutError("no answer"),
    }

    # 每種資料只走一種方式（SNMP 或 API），兩邊給同一份答案即可
    async def answer_for(target, name):
        answer = env.data.get((target.ip, name))
        if answer is None:
            raise ItemUnsupported(name)
        if isinstance(answer, Exception):
            raise answer
        return answer

    collector = DeviceCollectionService(
        session_factory=env.service._session_factory,
        snmp_factory=lambda: answer_for, api_factory=lambda http: answer_for,
    )

    async def stage(mid, fab, scope, progress):
        return await collector.collect(mid, fab, scope, progress=progress)

    env.service._collect = stage
    await env.client.post(f"/inventory/{MID}/collect")
    await env.service.wait(MID)

    summary = (await env.client.get(f"/inventory/{MID}/summary")).json()
    first = summary[str(ids["10.0.0.1"])]
    assert first["fan"] == {"ok": 1, "total": 2}
    assert first["interfaces"] == {"ok": 1, "total": 2}
    assert first["mac_count"] == 3
    assert first["neighbors"] == 1
    assert first["version"] == "flash:/a.bin, b.bin"
    assert first["transceivers"] == 0
    assert first["power"] is None and first["port_channel"] is None
    assert first["last_collected_at"] is not None
    assert first["failed_items"] == []

    # 每個驗收項目的結果也跟著來，而且和「總覽」用的是同一份判定
    assert first["accept"]["fan"] == "fail"
    assert set(first["accept"]) >= {"uplink", "fan", "power"}
    report = None
    async with env.service._session_factory() as session:
        from app.services import acceptance

        report = await acceptance.evaluate(session, MID)
    states = {u["device_id"]: u["state"] for u in report["checks"]["fan"]["items"]}
    assert {int(k): v["accept"]["fan"] for k, v in summary.items()} == states

    second = summary[str(ids["10.0.0.2"])]
    assert second["failed_items"] == ["get_power"]
    assert second["fan"] is None and second["mac_count"] is None
    assert second["last_collected_at"] is None

    for anyone in (OTHER_PM, GUEST):  # 看：誰都可以
        env.login(anyone)
        assert (await env.client.get(f"/inventory/{MID}/summary")).status_code == 200


# ── 版本標準 ───────────────────────────────────────────────────────


async def test_version_standards_round_trip_and_summary_carries_the_check(env: Env):
    env.login(ROOT)
    await env.client.put(f"/inventory/{MID}/fab", json={"tenant_group": "F18"})
    env.ping["10.0.0.1"] = True
    env.snmp["10.0.0.1"] = "SN1"
    await env.client.post(
        f"/inventory/{MID}/devices", json={"ips": "10.0.0.1", "discover": False},
    )

    saved = await env.client.put(
        f"/inventory/{MID}/version-standards",
        json={"standards": {"*": "R6728P06", "": "ignored"}},
    )
    assert saved.status_code == 200
    assert saved.json() == {"*": "R6728P06"}

    listed = (await env.client.get(f"/inventory/{MID}/version-standards")).json()
    assert listed["standards"] == {"*": "R6728P06"}
    assert listed["ai_enabled"] is False

    summary = (await env.client.get(f"/inventory/{MID}/summary")).json()
    # 還沒撈到版本 → 沒有可檢查的東西
    assert [entry["version_check"] for entry in summary.values()] == [None]


async def test_guest_cannot_change_version_standards(env: Env):
    env.login(GUEST)
    response = await env.client.put(
        f"/inventory/{MID}/version-standards", json={"standards": {"*": "x"}},
    )
    assert response.status_code == 403


# ── 驗收範圍 + 連線確認 ───────────────────────────────────────────


async def test_mark_devices_as_leaving_and_see_uplinks(env: Env) -> None:
    ids = await _setup_two_switches(env)
    a, b = ids["10.0.0.1"], ids["10.0.0.2"]

    body = (await env.client.get(f"/inventory/{MID}/uplinks")).json()
    assert {d["device_id"] for d in body["devices"]} == {a, b}
    assert body["counts"]["confirmed"] == 0
    # 還沒撈過鄰居：沒有東西可以核對
    response = await env.client.put(
        f"/inventory/{MID}/uplinks/confirm", json={"device_ids": [a, b]},
    )
    assert (response.status_code, response.json()["updated"]) == (200, 0)

    # 其中一台是維修後會汰換的舊設備：不再驗收
    response = await env.client.put(f"/inventory/{MID}/acceptance-scope", json={
        "device_ids": [b], "in_acceptance": False,
    })
    assert response.json() == {"updated": 1}
    inv = (await env.client.get(f"/inventory/{MID}")).json()
    assert {d["ip_address"]: d["in_acceptance"] for d in inv["devices"]} == {
        "10.0.0.1": True, "10.0.0.2": False,
    }
    body = (await env.client.get(f"/inventory/{MID}/uplinks")).json()
    assert [d["device_id"] for d in body["devices"]] == [a]


async def test_uplinks_and_scope_reject_bad_input_and_read_only_users(env: Env) -> None:
    ids = await _setup_two_switches(env)
    a = ids["10.0.0.1"]

    response = await env.client.put(f"/inventory/{MID}/uplinks/confirm", json={"device_ids": []})
    assert response.status_code == 422

    env.login(GUEST)
    assert (await env.client.get(f"/inventory/{MID}/uplinks")).status_code == 200
    assert (await env.client.put(
        f"/inventory/{MID}/uplinks/confirm", json={"device_ids": [a]},
    )).status_code == 403
    assert (await env.client.put(f"/inventory/{MID}/acceptance-scope", json={
        "device_ids": [a], "in_acceptance": False,
    })).status_code == 403
    assert (await env.client.put(
        f"/inventory/{MID}/error-baseline", json={"device_ids": None},
    )).status_code == 403


async def test_interface_errors_can_be_started_over_from_the_api(env: Env) -> None:
    ids = await _setup_two_switches(env)

    # 還沒撈到錯誤計數的設備沒有東西可以當基準
    response = await env.client.put(f"/inventory/{MID}/error-baseline", json={})
    assert (response.status_code, response.json()) == (200, {"updated": 0})
    response = await env.client.put(
        f"/inventory/{MID}/error-baseline", json={"device_ids": [ids["10.0.0.1"]]},
    )
    assert response.json() == {"updated": 0}


async def test_gateways_come_as_their_own_list_and_can_be_changed_later(env: Env) -> None:
    """閘道是另外一份清單：一樣進清冊，只是多一個標記。"""
    env.ping = {"10.0.0.1": True, "10.0.0.2": True, "10.0.0.3": True}
    env.snmp = {"10.0.0.1": "SN-1", "10.0.0.2": "SN-2", "10.0.0.3": "SN-3"}

    resp = await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12",
        "ips": "10.0.0.1 10.0.0.2",
        "gateway_ips": "10.0.0.2\n10.0.0.3 bad-ip",   # .2 兩份清單都有：不算重複
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["added"] == ["10.0.0.1", "10.0.0.2", "10.0.0.3"]
    assert body["duplicates"] == []
    assert body["invalid"] == ["bad-ip"]
    await env.service.wait(MID)

    devices = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    assert {d["ip_address"]: d["is_gateway"] for d in devices} == {
        "10.0.0.1": False, "10.0.0.2": True, "10.0.0.3": True,
    }
    ids = {d["ip_address"]: d["id"] for d in devices}

    # 只給閘道清單也可以；已在清冊裡的設備直接補上標記
    resp = await env.client.post(f"/inventory/{MID}/devices", json={
        "gateway_ips": ["10.0.0.1"], "discover": False,
    })
    assert resp.json()["already_present"] == ["10.0.0.1"]

    resp = await env.client.put(f"/inventory/{MID}/gateways", json={
        "device_ids": [ids["10.0.0.2"], ids["10.0.0.3"]], "is_gateway": False,
    })
    assert resp.json() == {"updated": 2}
    devices = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    assert [d["ip_address"] for d in devices if d["is_gateway"]] == ["10.0.0.1"]

    env.login(GUEST)
    assert (await env.client.put(f"/inventory/{MID}/gateways", json={
        "device_ids": [ids["10.0.0.1"]], "is_gateway": False,
    })).status_code == 403


async def test_changing_the_device_list_does_not_collect_until_the_user_asks(env: Env) -> None:
    """清單有異動（加入、移除、改閘道）不馬上重撈：只記下來提醒使用者，按了才撈。"""
    env.ping = {"10.0.0.1": True, "10.0.0.2": True}
    env.snmp = {"10.0.0.1": "SN-1", "10.0.0.2": "SN-2"}
    await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "10.0.0.1 10.0.0.2",
    })

    async def inventory() -> dict:
        await env.service.wait(MID)
        return (await env.client.get(f"/inventory/{MID}")).json()

    # 加入只認識新設備（Ping + 辨識），不撈資料
    first = await inventory()
    assert (first["run"]["scope"], first["run"]["status"]) == (None, "done")
    # 還沒做過第一次快照：提醒的是那一件，不是「清單改過」
    assert first["list_changed"] is False
    ids = {d["ip_address"]: d["id"] for d in first["devices"]}

    await env.client.post(f"/inventory/{MID}/collect", json={"scope": "full"})
    collected = await inventory()
    assert (collected["run"]["scope"], collected["list_changed"]) == ("full", False)

    # 跟清單無關的修改不算
    await env.client.patch(
        f"/inventory/{MID}/devices/{ids['10.0.0.1']}", json={"in_acceptance": False},
    )
    assert (await inventory())["list_changed"] is False

    await env.client.put(f"/inventory/{MID}/gateways", json={
        "device_ids": [ids["10.0.0.1"]], "is_gateway": True,
    })
    await env.client.patch(
        f"/inventory/{MID}/devices/{ids['10.0.0.1']}", json={"is_gateway": False},
    )
    resp = await env.client.delete(f"/inventory/{MID}/devices/{ids['10.0.0.2']}")
    assert resp.json() == {"deleted": True}
    changed = await inventory()
    assert changed["run"]["id"] == collected["run"]["id"]   # 三次異動都沒有觸發撈取
    assert changed["list_changed"] is True

    await env.client.post(f"/inventory/{MID}/collect", json={"scope": "full"})
    again = await inventory()
    assert again["run"]["summary"] == {"ok": 1, "collected_ok": 1}
    assert again["list_changed"] is False


async def test_users_choose_how_often_client_data_is_collected(env: Env) -> None:
    from datetime import datetime, timedelta

    from app.db.models import CollectionRun
    from app.services import auto_collect

    inv = (await env.client.get(f"/inventory/{MID}")).json()
    assert inv["auto_collect_minutes"] == auto_collect.default_minutes() == 20

    resp = await env.client.put(f"/inventory/{MID}/auto-collect", json={"minutes": 10})
    assert resp.json() == {"auto_collect_minutes": 10}
    assert (await env.client.get(f"/inventory/{MID}")).json()["auto_collect_minutes"] == 10

    for bad in (1, 4, -5, 100000):
        resp = await env.client.put(f"/inventory/{MID}/auto-collect", json={"minutes": bad})
        assert resp.status_code == 400, bad
    assert (await env.client.put(
        "/inventory/NOPE/auto-collect", json={"minutes": 10},
    )).status_code == 404

    # 到時間才撈；手動撈過也會重新起算
    now = datetime(2026, 1, 1, 12, 0, 0)
    async with env.service._session_factory() as s:
        # 從沒撈過：第一次快照要使用者自己按，系統不會先撈
        assert not await auto_collect.is_due(s, MID, now)
        # 只探索、沒撈資料的那次（加入設備時）不算一次撈取
        s.add(CollectionRun(
            maintenance_id=MID, trigger="manual", status="done", stage="done",
            started_at=now - timedelta(minutes=1),
        ))
    async with env.service._session_factory() as s:
        assert not await auto_collect.is_due(s, MID, now)
        assert await auto_collect.full_is_due(s, MID, now)  # 從沒完整撈過
        s.add(CollectionRun(
            maintenance_id=MID, trigger="manual", status="done", stage="done",
            scope="full", started_at=now - timedelta(minutes=6),
        ))
    async with env.service._session_factory() as s:
        assert not await auto_collect.is_due(s, MID, now)
        assert await auto_collect.is_due(s, MID, now + timedelta(minutes=4))
        # 完整撈取每小時一次，中間的自動撈取只撈客戶端項目
        assert not await auto_collect.full_is_due(s, MID, now + timedelta(minutes=30))
        assert await auto_collect.full_is_due(s, MID, now + timedelta(minutes=54))
        assert (await auto_collect.last_full_collect(s, MID)) == now - timedelta(minutes=6)
        # 上一次失敗：不用等滿 10 分鐘，5 分鐘後就再試（也不會每分鐘重試）
        s.add(CollectionRun(
            maintenance_id=MID, trigger="hourly", status="failed", stage="collect",
            scope="client", started_at=now,
        ))
    async with env.service._session_factory() as s:
        assert not await auto_collect.is_due(s, MID, now + timedelta(minutes=2))
        assert await auto_collect.is_due(s, MID, now + timedelta(minutes=5))
        now = now + timedelta(minutes=5)
        s.add(CollectionRun(
            maintenance_id=MID, trigger="hourly", status="done", stage="done",
            scope="client", started_at=now,
        ))
    async with env.service._session_factory() as s:
        assert not await auto_collect.is_due(s, MID, now + timedelta(minutes=6))

    # 0 = 不自動撈
    await env.client.put(f"/inventory/{MID}/auto-collect", json={"minutes": 0})
    async with env.service._session_factory() as s:
        assert not await auto_collect.is_due(s, MID, now + timedelta(days=1))

    env.login(GUEST)
    assert (await env.client.put(
        f"/inventory/{MID}/auto-collect", json={"minutes": 30},
    )).status_code == 403


async def test_what_people_do_to_the_device_list_is_on_record(env: Env) -> None:
    """誰做了什麼：每個動作一筆，操作者寫在帳號欄。"""
    from sqlalchemy import select

    from app.db.models import SystemLog

    async def records() -> list[tuple[str, str, str]]:
        async with env.factory() as s:
            rows = (await s.execute(
                select(SystemLog).where(SystemLog.source == "user").order_by(SystemLog.id)
            )).scalars().all()
            assert all(r.maintenance_id == MID and r.module == "inventory" for r in rows)
            return [(r.username, r.level, r.summary) for r in rows]

    env.ping = {"10.0.0.1": True, "10.0.0.2": True}
    env.snmp = {"10.0.0.1": "SN-1", "10.0.0.2": "SN-2"}
    await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "10.0.0.1 10.0.0.2", "gateway_ips": "10.0.0.2",
    })
    await env.service.wait(MID)
    devices = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    ids = {d["ip_address"]: d["id"] for d in devices}
    a, b = ids["10.0.0.1"], ids["10.0.0.2"]

    put = env.client.put
    await put(f"/inventory/{MID}/gateways", json={"device_ids": [a], "is_gateway": True})
    await env.service.wait(MID)
    await put(f"/inventory/{MID}/acceptance-scope", json={"device_ids": [a, b], "in_acceptance": False})
    await put(f"/inventory/{MID}/acceptance-scope", json={"device_ids": [99999], "in_acceptance": False})
    await put(f"/inventory/{MID}/version-standards", json={"standards": {"*": "R1"}})
    await put(f"/inventory/{MID}/auto-collect", json={"minutes": 0})
    await put(f"/inventory/{MID}/error-baseline", json={})
    await env.client.post(f"/inventory/{MID}/collect", json={"scope": "client"})
    await env.service.wait(MID)
    await env.client.patch(f"/inventory/{MID}/devices/{b}", json={"in_acceptance": True, "description": "x"})
    await env.client.delete(f"/inventory/{MID}/devices/{a}")
    await env.service.wait(MID)

    env.login(GUEST)  # 被擋下來的動作不會留紀錄
    await put(f"/inventory/{MID}/gateways", json={"device_ids": [b], "is_gateway": False})

    assert await records() == [
        ("root", "INFO", "加入 2 台設備；1 台標成閘道"),
        ("root", "INFO", "把 1 台設備標成閘道"),
        ("root", "INFO", "把 2 台設備移出驗收"),
        ("root", "INFO", "設定版本標準：* → R1"),
        ("root", "INFO", "關掉自動撈取"),
        ("root", "INFO", "按下撈取（只撈客戶端相關項目）"),
        ("root", "INFO", "設備 SW-10.0.0.2：列入驗收、改備註"),
        ("root", "WARNING", "從清單移除設備 SW-10.0.0.1"),
    ]


async def test_uplink_pairs_tracking_verdicts_and_explanations(env: Env) -> None:
    ids = await _setup_two_switches(env)
    a, b = ids["10.0.0.1"], ids["10.0.0.2"]
    base = f"/inventory/{MID}/uplinks"

    body = (await env.client.get(base)).json()
    assert body["pairs"] == [] and body["ai_enabled"] is False
    assert {"rejected", "suspect"} <= set(body["counts"])

    paired = (await env.client.put(f"{base}/pairs", json={"device_ids": [a, b]})).json()
    assert paired["updated"] == 2
    assert [(p["device_ids"], p["confirmed"]) for p in paired["pairs"]] == [([a, b], True)]
    undone = await env.client.put(f"{base}/pairs", json={"device_ids": [a], "confirmed": False})
    assert (undone.json()["updated"], undone.json()["pairs"]) == (2, [])
    assert (await env.client.put(f"{base}/pairs", json={"device_ids": [a, a]})).status_code == 400
    assert (await env.client.put(f"{base}/pairs", json={"device_ids": [a, b, 3]})).status_code == 422

    tracked = (await env.client.put(f"{base}/track", json={"device_ids": [b]})).json()
    assert tracked["updated"] == 1
    assert (tracked["devices"][0]["device_id"], tracked["devices"][0]["tracked"]) == (b, True)

    # 還沒撈到鄰居：沒有東西可以判
    response = await env.client.put(
        f"{base}/confirm", json={"device_ids": [a], "verdict": "fail"},
    )
    assert (response.status_code, response.json()["updated"]) == (200, 0)
    assert (await env.client.put(
        f"{base}/confirm", json={"device_ids": [a], "verdict": "maybe"},
    )).status_code == 422

    # 沒有可疑的設備時不會去問 AI
    explained = await env.client.post(f"{base}/explain")
    assert (explained.status_code, explained.json()["asked"]) == (200, 0)

    env.login(GUEST)
    assert (await env.client.put(f"{base}/pairs", json={"device_ids": [a]})).status_code == 403
    assert (await env.client.put(f"{base}/track", json={"device_ids": [a]})).status_code == 403
    assert (await env.client.post(f"{base}/explain")).status_code == 403


async def test_only_a_device_whose_role_is_rt_can_be_a_gateway(env: Env) -> None:
    """閘道的角色一定要是 RT：已經知道名稱的直接擋，還不知道的辨識後標出來。"""
    env.ping = {"10.0.0.1": True, "10.0.0.2": True}
    env.snmp = {"10.0.0.1": "SN-1", "10.0.0.2": "SN-2"}
    env.names = {"10.0.0.1": "S1-L1_A-M1-0-1-RT-X", "10.0.0.2": "S1-L1_B-M2-0-11-AGG-X"}

    # 加入時還不知道名稱：先收下，辨識出不是 RT 之後標出來
    resp = await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "10.0.0.1", "gateway_ips": "10.0.0.2",
    })
    assert resp.status_code == 200, resp.text
    await env.service.wait(MID)
    devices = {d["ip_address"]: d for d in (await env.client.get(f"/inventory/{MID}")).json()["devices"]}
    assert devices["10.0.0.1"]["is_gateway"] is True and devices["10.0.0.1"]["gateway_role_wrong"] is False
    assert devices["10.0.0.2"]["is_gateway"] is True and devices["10.0.0.2"]["gateway_role_wrong"] is True

    # 取消之後，就不能再把它標回閘道（三個入口都擋）
    agg = devices["10.0.0.2"]["id"]
    resp = await env.client.patch(f"/inventory/{MID}/devices/{agg}", json={"is_gateway": False})
    assert resp.status_code == 200, resp.text
    resp = await env.client.patch(f"/inventory/{MID}/devices/{agg}", json={"is_gateway": True})
    assert resp.status_code == 400 and "RT" in resp.json()["detail"]
    resp = await env.client.put(f"/inventory/{MID}/gateways", json={"device_ids": [agg], "is_gateway": True})
    assert resp.status_code == 400
    resp = await env.client.post(f"/inventory/{MID}/devices", json={"ips": "10.0.0.1", "gateway_ips": "10.0.0.2"})
    assert resp.status_code == 400
    devices = {d["ip_address"]: d for d in (await env.client.get(f"/inventory/{MID}")).json()["devices"]}
    assert devices["10.0.0.2"]["is_gateway"] is False


async def test_devices_that_need_four_uplinks_come_as_their_own_list(env: Env) -> None:
    env.ping = {"10.0.0.1": True, "10.0.0.2": True, "10.0.0.3": True}
    env.snmp = {"10.0.0.1": "SN-1", "10.0.0.2": "SN-2", "10.0.0.3": "SN-3"}

    # 同一個 IP 填在兩格：整批擋下來，一台都不加
    resp = await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "10.0.0.1 10.0.0.2", "four_uplink_ips": "10.0.0.2 10.0.0.3",
    })
    assert resp.status_code == 400 and "10.0.0.2" in resp.json()["detail"]
    assert (await env.client.get(f"/inventory/{MID}")).json()["devices"] == []

    # 閘道那一格可以和四條的重複
    resp = await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "10.0.0.1",
        "four_uplink_ips": "10.0.0.2 10.0.0.3", "gateway_ips": "10.0.0.3",
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["added"] == ["10.0.0.1", "10.0.0.2", "10.0.0.3"]
    assert resp.json()["duplicates"] == []
    await env.service.wait(MID)
    devices = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    assert {d["ip_address"]: d["four_uplinks"] for d in devices} == {
        "10.0.0.1": False, "10.0.0.2": True, "10.0.0.3": True,
    }

    ids = {d["ip_address"]: d["id"] for d in devices}
    resp = await env.client.put(f"/inventory/{MID}/four-uplinks", json={
        "device_ids": [ids["10.0.0.1"], ids["10.0.0.2"]], "four_uplinks": False,
    })
    assert resp.json() == {"updated": 2}
    devices = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    assert [d["ip_address"] for d in devices if d["four_uplinks"]] == ["10.0.0.3"]


async def test_several_devices_are_removed_at_once_with_the_clients_below_them(env: Env) -> None:
    from app.db.models import Case, MaintenanceMacList

    env.ping = {f"10.0.0.{n}": True for n in (1, 2, 3)}
    env.snmp = {f"10.0.0.{n}": f"SN-{n}" for n in (1, 2, 3)}
    await env.client.post(f"/inventory/{MID}/devices", json={
        "tenant_group": "F12", "ips": "10.0.0.1 10.0.0.2 10.0.0.3",
    })
    await env.service.wait(MID)
    devices = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    ids = {d["ip_address"]: d["id"] for d in devices}
    names = {d["ip_address"]: d["hostname"] for d in devices}
    from datetime import datetime
    from sqlalchemy import func, select
    from app.core.enums import ClientDetectionStatus
    from app.db.models import ClientRecord

    session_dep = env.app.dependency_overrides[get_async_session]
    now = datetime(2026, 12, 20, 3, 0)
    async for session in session_dep():
        for index, ip in enumerate(("10.0.0.1", "10.0.0.2", "10.0.0.3"), start=1):
            mac = f"02:00:00:00:00:0{index}"
            client = MaintenanceMacList(
                maintenance_id=MID, mac_address=mac, ip_address=f"10.9.0.{index}",
                tenant_group="F12", detection_status=ClientDetectionStatus.NOT_CHECKED,
            )
            session.add(client)
            await session.flush()
            session.add_all([
                Case(maintenance_id=MID, client_id=client.id, mac_address=mac),
                ClientRecord(
                    maintenance_id=MID, client_id=client.id, mac_address=mac,
                    switch_hostname=names[ip], collected_at=now,
                ),
            ])
        await session.commit()

    resp = await env.client.post(f"/inventory/{MID}/devices/remove", json={
        "device_ids": [ids["10.0.0.1"], ids["10.0.0.2"], 999999],
    })
    assert resp.json() == {"removed": 2, "clients": 2}
    left = (await env.client.get(f"/inventory/{MID}")).json()["devices"]
    assert [d["ip_address"] for d in left] == ["10.0.0.3"]
    async for session in session_dep():
        macs = (await session.execute(select(MaintenanceMacList.mac_address))).scalars().all()
        assert macs == ["02:00:00:00:00:03"]
        assert (await session.execute(select(Case.mac_address))).scalars().all() == macs

    # 客戶端也可以自己挑幾個移除
    async for session in session_dep():
        last = await session.scalar(select(MaintenanceMacList.id))
    from app.services import inventory

    async for session in session_dep():
        assert await inventory.remove_clients(session, MID, [last, 424242]) == 1
        await session.commit()
    async for session in session_dep():
        for model in (MaintenanceMacList, Case, ClientRecord):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
