"""Clients are found by the system: every MAC the devices see, IP from the gateway's ARP."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from app.core.enums import TenantGroup
from app.db.models import (
    ArpRecord,
    Case,
    ClientRecord,
    CollectionBatch,
    Device,
    InterfaceStatusRecord,
    LatestCollectionBatch,
    MacTableRecord,
    MaintenanceConfig,
    MaintenanceMacList,
    StaticAclRecord,
)
from app.services import acceptance, client_collection_service
from app.services.case_service import CaseService, change_verdict
from app.services.client_collection_service import ClientCollectionService

from ._db import make_database, session_context

pytest.importorskip("aiosqlite")

MID = "M1"
T0 = datetime(2026, 12, 19, 8, 0)

A = "00:0C:29:00:00:0A"       # 接在實體 port 的 Client
B = "00:0C:29:00:00:0B"
SERVER = "00:0C:29:00:00:0C"  # 雙上聯、用 Port-Channel 接的伺服器
CORE_MAC = "00:E0:FC:00:00:01"
OUTSIDE = "00:0C:29:00:00:EE"  # 只在往上層的 Port-Channel 看到


@pytest.fixture
async def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine, factory = await make_database(tmp_path)
    monkeypatch.setattr(
        client_collection_service, "get_session_context", session_context(factory),
    )
    async with factory() as s:
        s.add(MaintenanceConfig(maintenance_id=MID, tenant_group=TenantGroup.F18))
        await s.commit()
    yield factory
    await engine.dispose()


async def device(s, name: str, ip: str, **extra: Any) -> Device:
    d = Device(
        maintenance_id=MID, ip_address=ip, tenant_group=TenantGroup.F18,
        hostname=name, vendor="HPE", is_reachable=True, **extra,
    )
    s.add(d)
    await s.flush()
    return d


async def put(s, d: Device, api_name: str, records: list[Any], when: datetime) -> None:
    """One collection of an item for a device; it becomes that device's latest."""
    batch = CollectionBatch(
        collection_type=api_name, switch_hostname=d.hostname, maintenance_id=MID,
        device_id=d.id, item_count=len(records), collected_at=when,
    )
    s.add(batch)
    await s.flush()
    for r in records:
        r.batch_id, r.switch_hostname = batch.id, d.hostname
        r.maintenance_id, r.collected_at = MID, when
        s.add(r)
    latest = (
        await s.execute(
            select(LatestCollectionBatch).where(
                LatestCollectionBatch.device_id == d.id,
                LatestCollectionBatch.collection_type == api_name,
            )
        )
    ).scalar_one_or_none()
    if latest:
        latest.batch_id, latest.collected_at, latest.last_checked_at = batch.id, when, when
    else:
        s.add(LatestCollectionBatch(
            maintenance_id=MID, collection_type=api_name, switch_hostname=d.hostname,
            device_id=d.id, batch_id=batch.id, data_hash="x",
            collected_at=when, last_checked_at=when,
        ))
    await s.flush()


def mac(address: str, interface: str, vlan: int = 100) -> MacTableRecord:
    return MacTableRecord(mac_address=address, interface_name=interface, vlan_id=vlan)


def port(interface: str, speed: str = "1000M", duplex: str = "full") -> InterfaceStatusRecord:
    return InterfaceStatusRecord(
        interface_name=interface, link_status="up", speed=speed, duplex=duplex,
    )


async def before_maintenance(s) -> dict[str, Device]:
    """核心（閘道）＋ 一台舊的接入交換器。"""
    core = await device(s, "CORE", "10.0.0.1", is_gateway=True)
    old = await device(s, "OLD-ACC", "10.0.0.11", in_acceptance=False)
    await put(s, core, "get_mac_table", [
        mac(A, "BAGG201"), mac(B, "BAGG201"), mac(SERVER, "BAGG201"),
    ], T0)
    await put(s, core, "get_arp_table", [
        ArpRecord(ip_address="10.1.100.10", mac_address=A),
        ArpRecord(ip_address="10.1.100.30", mac_address=SERVER),
        ArpRecord(ip_address="10.1.100.31", mac_address=SERVER),
        ArpRecord(ip_address="10.0.0.11", mac_address="00:E0:FC:00:00:11"),
    ], T0)
    await put(s, old, "get_mac_table", [
        mac(A, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "BAGG120"),
        mac(CORE_MAC, "BAGG1"), mac(OUTSIDE, "BAGG1"),
        mac("00:E0:FC:00:00:11", "GE1/0/9"),       # 設備自己的 MAC（ARP 對到設備 IP）
        mac("01:00:5E:00:00:01", "GE1/0/3"),       # 群播
    ], T0)
    await put(s, old, "get_interface_status", [
        port("GE1/0/1"), port("GE1/0/2"), port("BAGG120", "20G"),
    ], T0)
    await put(s, old, "get_static_acl", [
        StaticAclRecord(interface_name="GE1/0/1", acl_number="3001"),
    ], T0)
    return {"core": core, "old": old}


async def assemble(snapshot: bool = True) -> None:
    """預設當成「一次撈取剛結束」：留下一份快照。"""
    await ClientCollectionService().collect_client_data(MID, snapshot=snapshot)


async def judge(factory) -> dict[str, str]:
    """MAC → 驗收結果。"""
    async with factory() as s:
        cases = CaseService()
        await cases.sync_cases(MID, s)
        await cases.update_change_flags(MID, s)
        rows = (await s.execute(select(Case.mac_address, Case.change_flags))).all()
    return {m: change_verdict(flags) for m, flags in rows}


async def latest_records(factory) -> dict[str, ClientRecord]:
    async with factory() as s:
        rows = (
            await s.execute(
                select(ClientRecord)
                .where(ClientRecord.client_id.is_not(None))
                .order_by(ClientRecord.id)
            )
        ).scalars().all()
    return {r.mac_address: r for r in rows}


async def test_clients_are_discovered_with_ip_and_location(db) -> None:
    async with db() as s:
        await before_maintenance(s)
        await s.commit()

    await assemble()

    async with db() as s:
        clients = {
            c.mac_address: c.ip_address
            for c in (await s.execute(select(MaintenanceMacList))).scalars()
        }
    # 群播、設備自己的 MAC、只在上行看到的都不算 Client
    assert clients == {A: "10.1.100.10", B: "", SERVER: "10.1.100.30"}

    records = await latest_records(db)
    assert (records[A].switch_hostname, records[A].interface_name) == ("OLD-ACC", "GE1/0/1")
    assert (records[A].speed, records[A].acl_rules_applied) == ("1000M", "3001")
    assert records[A].ip_address == "10.1.100.10"
    # 沒有 IP 的照樣追蹤位置
    assert (records[B].interface_name, records[B].ip_address) == ("GE1/0/2", None)
    # 用 Port-Channel 接的：選 MAC 最少的那個，不是編號最大的
    assert (records[SERVER].switch_hostname, records[SERVER].interface_name) == (
        "OLD-ACC", "BAGG120",
    )


async def test_running_again_adds_nothing_and_fills_in_an_ip_later(db) -> None:
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    await assemble(snapshot=False)   # 兩次撈取之間的例行拼裝

    async def record_count() -> int:
        async with db() as s:
            return len((await s.execute(
                select(ClientRecord).where(ClientRecord.client_id.is_not(None))
            )).scalars().all())

    assert await record_count() == 3  # 例行拼裝：沒變化不重複寫
    await assemble()
    assert await record_count() == 6  # 又一次撈取：沒變化也留一份快照

    async with db() as s:
        assert len((await s.execute(select(MaintenanceMacList))).scalars().all()) == 3
        await put(s, devices["core"], "get_arp_table", [
            ArpRecord(ip_address="10.1.100.10", mac_address=A),
            ArpRecord(ip_address="10.1.100.20", mac_address=B),
        ], T0 + timedelta(minutes=5))
        await s.commit()
    await assemble()

    async with db() as s:
        ips = {
            c.mac_address: c.ip_address
            for c in (await s.execute(select(MaintenanceMacList))).scalars()
        }
    assert ips[B] == "10.1.100.20"
    assert ips[SERVER] == "10.1.100.30"  # 已經有的不會被改掉


async def test_swap_to_a_new_switch_passes_as_moved_and_a_change_fails(db) -> None:
    """舊設備換成新設備：只換位置算通過；速率變了、整個消失都不通過。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    later = T0 + timedelta(hours=3)
    async with db() as s:
        core = await s.get(Device, devices["core"].id)
        old = await s.get(Device, devices["old"].id)
        old.is_reachable = False  # 舊設備關機了；它最後一次的 MAC 表還留著
        new = await device(s, "NEW-ACC", "10.0.0.21")
        await put(s, core, "get_mac_table", [mac(A, "BAGG202"), mac(B, "BAGG202")], later)
        await put(s, new, "get_mac_table", [mac(A, "GE1/0/5"), mac(B, "GE1/0/6")], later)
        await put(s, new, "get_interface_status", [
            port("GE1/0/5"), port("GE1/0/6", "100M"),
        ], later)
        await put(s, new, "get_static_acl", [
            StaticAclRecord(interface_name="GE1/0/5", acl_number="3001"),
        ], later)
        await s.commit()
    await assemble()

    records = await latest_records(db)
    assert (records[A].switch_hostname, records[A].interface_name) == ("NEW-ACC", "GE1/0/5")
    assert records[SERVER].parsed_data["location"] == "missing"
    # 只有這一次沒看到：先等下一次，還不算不通過
    assert await judge(db) == {A: "moved", B: "fail", SERVER: "pending"}

    async with db() as s:
        summary = await acceptance.client_acceptance(s, MID)
    assert (summary["total"], summary["ok"], summary["moved"], summary["fail"]) == (3, 0, 1, 1)
    assert (summary["pending"], summary["missing"]) == (1, 0)

    await assemble()  # 下一次撈取還是沒有：這才算消失
    assert await judge(db) == {A: "moved", B: "fail", SERVER: "fail"}

    async with db() as s:
        summary = await acceptance.client_acceptance(s, MID)
    assert (summary["total"], summary["ok"], summary["moved"], summary["fail"]) == (3, 0, 1, 2)
    assert (summary["pending"], summary["missing"]) == (0, 1)
    assert (summary["no_ip"], summary["uncertain"]) == (1, 0)
    assert summary["pass_rate"] == 33


async def test_stale_table_of_a_device_that_stopped_answering_is_not_trusted(db) -> None:
    """沒有 Ping 結果時，靠「MAC 表多久沒更新」判斷設備已經不在。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    later = T0 + timedelta(hours=5)
    async with db() as s:
        core = await s.get(Device, devices["core"].id)
        new = await device(s, "NEW-ACC", "10.0.0.21")
        await put(s, core, "get_mac_table", [mac(A, "BAGG202")], later)
        await put(s, new, "get_mac_table", [mac(A, "GE1/0/5")], later)
        await s.commit()
    await assemble()

    record = (await latest_records(db))[A]
    assert (record.switch_hostname, record.interface_name) == ("NEW-ACC", "GE1/0/5")


async def test_two_candidate_ports_are_reported_as_uncertain_not_guessed(db) -> None:
    async with db() as s:
        devices = await before_maintenance(s)
        other = await device(s, "ACC-2", "10.0.0.12")
        await put(s, other, "get_mac_table", [mac(A, "XGE1/0/49")], T0)  # 沒綁的互連
        await s.commit()
    await assemble()

    record = (await latest_records(db))[A]
    assert record.switch_hostname is None
    assert record.parsed_data == {
        "snapshot": True,
        "not_collected": [],
        "vlans": [],
        "location": "uncertain",
        "ai": [],
        "candidates": ["ACC-2 XGE1/0/49", "OLD-ACC GE1/0/1"],
        "ip_taken_by": None,
    }
    async with db() as s:
        await CaseService().sync_cases(MID, s)
        assert (await acceptance.client_acceptance(s, MID))["uncertain"] == 1
    assert devices["old"].id


async def test_a_client_that_was_never_seen_is_not_called_missing(db) -> None:
    """手動加進清單、但從來沒出現過的 Client：沒有基準，不算消失。"""
    from app.core.enums import ClientDetectionStatus

    async with db() as s:
        await before_maintenance(s)
        s.add(MaintenanceMacList(
            maintenance_id=MID, mac_address="00:0C:29:FF:FF:FF", ip_address="10.9.9.9",
            tenant_group=TenantGroup.F18,
            detection_status=ClientDetectionStatus.NOT_CHECKED,
        ))
        await s.commit()
    await assemble()

    assert (await judge(db))["00:0C:29:FF:FF:FF"] == "ok"


async def test_values_that_came_from_the_ai_are_marked_on_the_client(db) -> None:
    """ACL 或 ARP 是 AI 從設備輸出解析出來的：Client 上要標示，讓使用者知道。"""
    from app.db.models import AiParseJob

    async with db() as s:
        devices = await before_maintenance(s)
        for d, api_name in ((devices["old"], "get_static_acl"), (devices["core"], "get_arp_table")):
            batch_id = await s.scalar(
                select(LatestCollectionBatch.batch_id).where(
                    LatestCollectionBatch.device_id == d.id,
                    LatestCollectionBatch.collection_type == api_name,
                )
            )
            s.add(AiParseJob(
                maintenance_id=MID, device_id=d.id, identity_id=1, storage_name=d.hostname,
                api_name=api_name, vendor="HPE", raw_hash="h", raw="raw", reason="empty",
                status="done", saved_batch_id=batch_id, created_at=T0,
            ))
        await s.commit()
    await assemble()

    records = await latest_records(db)
    assert records[A].parsed_data["ai"] == ["acl", "ip"]   # 有 ACL、有 IP
    assert records[B].parsed_data["ai"] == []              # 沒有 ACL、沒有 IP
    assert records[SERVER].parsed_data["ai"] == ["ip"]

    async with db() as s:
        await CaseService().sync_cases(MID, s)
        assert (await acceptance.client_acceptance(s, MID))["ai"] == 2


async def _swap_without_touching_the_old_switch(db, *, old_pings: bool | None) -> ClientRecord:
    """新設備上線、舊設備這一輪沒有回 MAC 表（它最後一次的資料還留著）。"""
    async with db() as s:
        devices = await before_maintenance(s)
        (await s.get(Device, devices["old"].id)).is_reachable = old_pings
        await s.commit()
    await assemble()

    later = T0 + timedelta(minutes=30)
    async with db() as s:
        core = await s.get(Device, devices["core"].id)
        new = await device(s, "NEW-ACC", "10.0.0.21")
        await put(s, core, "get_mac_table", [mac(A, "BAGG202")], later)
        await put(s, new, "get_mac_table", [mac(A, "GE1/0/5")], later)
        await s.commit()
    await assemble()
    return (await latest_records(db))[A]


async def test_only_the_latest_round_of_mac_tables_decides_the_location(db) -> None:
    """舊設備沒跟上最新一輪：不用等、也不用人工標下線，直接以最新的為準。"""
    record = await _swap_without_touching_the_old_switch(db, old_pings=None)
    assert (record.switch_hostname, record.interface_name) == ("NEW-ACC", "GE1/0/5")
    assert record.parsed_data["location"] == "located"


async def test_a_device_that_still_pings_keeps_its_last_table_for_a_while(db) -> None:
    """Ping 得到、只是這輪撈取失敗：沿用上一次的資料，它底下的 Client 不會突然全部消失。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    later = T0 + timedelta(minutes=30)
    async with db() as s:
        core = await s.get(Device, devices["core"].id)
        await put(s, core, "get_mac_table", [
            mac(A, "BAGG201"), mac(B, "BAGG201"), mac(SERVER, "BAGG201"),
        ], later)  # 只有核心這一輪有撈到；OLD-ACC 撈取失敗但 Ping 得到
        await s.commit()
    await assemble()

    record = (await latest_records(db))[A]
    assert (record.switch_hostname, record.interface_name) == ("OLD-ACC", "GE1/0/1")
    assert (await judge(db))[A] == "ok"


async def test_the_client_list_loads_and_puts_failures_first(db) -> None:
    """案件頁的清單：消失和不通過的排最前面，只換位置的其次。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    async with db() as s:
        (await s.get(Device, devices["old"].id)).is_reachable = False
        new = await device(s, "NEW-ACC", "10.0.0.21")
        later = T0 + timedelta(hours=3)
        await put(s, await s.get(Device, devices["core"].id), "get_mac_table", [
            mac(A, "BAGG202"), mac(B, "BAGG202"),
        ], later)
        await put(s, new, "get_mac_table", [mac(A, "GE1/0/5"), mac(B, "GE1/0/6")], later)
        await put(s, new, "get_interface_status", [port("GE1/0/5"), port("GE1/0/6", "100M")], later)
        await put(s, new, "get_static_acl", [
            StaticAclRecord(interface_name="GE1/0/5", acl_number="3001"),
        ], later)
        await s.commit()
    await assemble()
    await judge(db)

    from app.services import client_timeline

    async with db() as s:
        result = await client_timeline.list_clients(s, MID)
    listed = [(c["mac_address"], c["status"]) for c in result["items"]]
    # 只有一次沒看到：排在「有變化」前面，但還不叫消失
    assert listed[0] == (SERVER, "unseen")
    assert result["items"][0]["missing"] is False and result["items"][0]["unseen"] is True

    await assemble()
    await judge(db)
    async with db() as s:
        result = await client_timeline.list_clients(s, MID)
    listed = [(c["mac_address"], c["status"]) for c in result["items"]]
    # 消失的排在「有變化」前面；只換位置的不算有變化
    assert listed[0] == (SERVER, "lost")
    assert sorted(status for _, status in listed[1:]) == ["changed", "ok"]
    assert result["items"][0]["missing"] is True


# ── 快照時間軸 ───────────────────────────────────────────────────


async def test_every_collection_leaves_a_snapshot_column(db) -> None:
    """每次撈取一欄；兩次撈取之間的例行拼裝不會多出一欄。"""
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await assemble(snapshot=False)
    await assemble()
    await judge_after_snapshot(db)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
    assert listing["snapshot_count"] == 2 and len(listing["times"]) == 2
    assert listing["counts"] == {
        "ping_fail": 0, "lost": 0, "unseen": 0, "changed": 0, "ok": 3,
        "new": 0, "ignored": 0, "was_down": 0,
    }
    row = next(r for r in listing["items"] if r["mac_address"] == A)
    assert row["pings"] == ["none", "none"]  # 沒有 Ping 結果，不是不通
    assert (row["switch_hostname"], row["interface_name"]) == ("OLD-ACC", "GE1/0/1")

    async with db() as s:
        detail = await client_timeline.client_detail(s, MID, row["client_id"])
        assert await client_timeline.client_detail(s, MID, 999999) is None
    assert len(detail["columns"]) == 2
    speed = next(r for r in detail["rows"] if r["attribute"] == "speed")
    assert [c["state"] for c in speed["cells"]] == ["value", "value"]

    # 撈取之後才測到的 Ping：最新一格跟著現在走，舊的格子不動
    from sqlalchemy import update

    from app.db.models import Case
    async with db() as s:
        await s.execute(update(Case).where(Case.id == row["case_id"]).values(last_ping_reachable=True))
        await s.commit()
    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        row = next(r for r in listing["items"] if r["mac_address"] == A)
        detail = await client_timeline.client_detail(s, MID, row["client_id"])
    assert row["ping"] == "ok" and row["pings"] == ["none", "ok"]
    assert [c["ping"] for c in detail["columns"]] == ["none", "ok"]


def test_the_latest_ping_cell_follows_the_current_ping() -> None:
    from app.services.client_timeline import CELL_ABSENT, _latest_ping

    assert _latest_ping("fail", "ok") == "ok"
    assert _latest_ping("ok", "fail") == "fail"
    assert _latest_ping("fail", "none") == "fail"      # 現在不知道就留著當時的
    assert _latest_ping(CELL_ABSENT, "ok") == CELL_ABSENT  # 那次根本沒看到它


async def judge_after_snapshot(factory) -> None:
    async with factory() as s:
        cases = CaseService()
        await cases.sync_cases(MID, s)
        await cases.update_ping_status(MID, s)
        await cases.update_change_flags(MID, s, full=True)


async def test_a_failed_collection_leaves_a_gap_and_the_latest_gap_is_flagged(db) -> None:
    """這次沒撈到的項目不沿用上一次的舊值：留空，並記下「沒採集到」。"""
    from app.db.models import CollectionError
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()

    async with db() as s:
        s.add(CollectionError(
            maintenance_id=MID, collection_type="get_interface_status",
            switch_hostname="OLD-ACC", error_message="SNMP: timeout",
        ))
        await s.commit()
    await assemble()
    await judge_after_snapshot(db)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        row = next(r for r in listing["items"] if r["mac_address"] == A)
        detail = await client_timeline.client_detail(s, MID, row["client_id"])
    # 這次沒撈到不是它沒有：先不判，等下一次，不算不通過
    assert row["status"] == "unseen" and row["lost"] == []
    assert "速率" in row["not_collected"] and row["verdict"] == "pending"
    speed = next(r for r in detail["rows"] if r["attribute"] == "speed")
    assert [c["state"] for c in speed["cells"]] == ["value", "none"]
    assert detail["columns"][1]["not_collected"] == ["interface"]
    # ACL 有撈到，照常
    acl = next(r for r in detail["rows"] if r["attribute"] == "acl_rules_applied")
    assert [c["value"] for c in acl["cells"]] == ["3001", "3001"]

    # 下一次撈到了、值也一樣：中間那一格只是空白，不算變化
    async with db() as s:
        for error in (await s.execute(select(CollectionError))).scalars():
            await s.delete(error)
        await s.commit()
    await assemble()
    await judge_after_snapshot(db)
    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        detail = await client_timeline.client_detail(s, MID, row["client_id"])
    assert listing["counts"]["ok"] == 3
    speed = next(r for r in detail["rows"] if r["attribute"] == "speed")
    assert [c["state"] for c in speed["cells"]] == ["value", "none", "value"]


async def test_ping_failure_is_listed_first_and_filterable(db) -> None:
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge_after_snapshot(db)
    async with db() as s:
        case = (
            await s.execute(select(Case).where(Case.mac_address == SERVER))
        ).scalar_one()
        case.last_ping_reachable = False
        await s.commit()
        # 兩次撈取之間只更新 Ping，不重算快照
        await CaseService().update_change_flags(MID, s, full=False)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        only = await client_timeline.list_clients(s, MID, status="ping_fail")
        found = await client_timeline.list_clients(s, MID, search="10.1.100.10")
        summary = await acceptance.client_acceptance(s, MID)
    assert listing["items"][0]["mac_address"] == SERVER
    assert listing["items"][0]["status"] == "ping_fail"
    assert listing["counts"]["ping_fail"] == 1
    assert [r["mac_address"] for r in only["items"]] == [SERVER]
    assert [r["mac_address"] for r in found["items"]] == [A]
    assert summary["fail"] == 1  # Ping 不通就是不通過


async def test_a_round_is_one_collection_run_however_often_it_runs(db) -> None:
    """撈取頻率調得很短時，上一輪（幾分鐘前）的 MAC 表也不能算進這一輪。"""
    from app.db.models import CollectionRun

    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    soon = T0 + timedelta(minutes=5)  # 比固定的時間範圍還短
    async with db() as s:
        s.add(CollectionRun(
            maintenance_id=MID, trigger="hourly", status="running", stage="assemble",
            scope="client", started_at=soon.replace(tzinfo=None),
        ))
        new = await device(s, "NEW-ACC", "10.0.0.21")
        core = await s.get(Device, devices["core"].id)
        # 還 Ping 得到的設備會暫時沿用上一次的表；這台的 Ping 結果未知
        (await s.get(Device, devices["old"].id)).is_reachable = None
        at = soon + timedelta(seconds=20)
        await put(s, core, "get_mac_table", [mac(A, "BAGG202"), mac(B, "BAGG202")], at)
        await put(s, new, "get_mac_table", [mac(A, "GE1/0/5"), mac(B, "GE1/0/6")], at)
        await s.commit()
    await assemble()

    records = await latest_records(db)
    # 舊設備這一輪沒有回應：不採信它五分鐘前的表，A 就不會「同時出現在兩個地方」
    assert records[A].parsed_data["location"] == "located"
    assert (records[A].switch_hostname, records[A].interface_name) == ("NEW-ACC", "GE1/0/5")
    assert records[SERVER].parsed_data["location"] == "missing"


async def test_export_lists_clients_like_the_page_and_every_snapshot_on_request(db) -> None:
    from app.db.models import CaseNote
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await assemble()
    await judge_after_snapshot(db)
    async with db() as s:
        case = (await s.execute(select(Case).where(Case.mac_address == A))).scalar_one()
        s.add(CaseNote(case_id=case.id, author="amy", content="=HYPERLINK(1)"))
        server = (await s.execute(select(Case).where(Case.mac_address == SERVER))).scalar_one()
        server.last_ping_reachable = False
        await s.commit()

    async with db() as s:
        table = await client_timeline.export_table(s, MID)
        only = await client_timeline.export_table(s, MID, status="ping_fail")
        history = await client_timeline.export_table(s, MID, history=True)

    header, *rows = table
    assert header[:6] == ["狀態", "MAC", "IP", "說明", "目前 Ping", "需要注意"]
    assert len(rows) == 3
    assert rows[0][:2] == ["Ping 不通", SERVER]          # 跟畫面一樣：最嚴重的在最前
    assert rows[0][header.index("需要注意")] == "Ping 不通"
    a = next(r for r in rows if r[1] == A)
    assert a[header.index("交換器")] == "OLD-ACC"
    assert a[header.index("ACL")] == "3001"
    assert a[header.index("快照次數")] == "2"
    # 使用者輸入的內容不會被試算表當成公式執行
    assert a[header.index("備註")] == "amy：=HYPERLINK(1)"
    assert [r[1] for r in only[1:]] == [SERVER]

    head, *snaps = history
    assert head[4:7] == ["快照時間", "Ping", "位置"]
    assert len(snaps) == 6                                # 3 個 Client × 2 次快照
    assert all(len(r) == len(head) for r in snaps)


def test_cells_that_would_run_as_formulas_are_neutralised() -> None:
    from app.services.client_timeline import _safe

    assert _safe("=1+1") == "'=1+1"
    assert _safe("@cmd") == "'@cmd"
    assert _safe("-5") == "'-5"
    assert _safe("GE1/0/1") == "GE1/0/1"
    assert _safe(None) == "" and _safe(100) == "100"


async def test_a_client_that_did_not_ping_from_the_start_is_not_failed_for_it(db) -> None:
    """Ping 的基準是第一次的結果：本來就不通的不算，本來通現在不通才算。"""
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge_after_snapshot(db)

    async with db() as s:
        records = (
            await s.execute(select(ClientRecord).where(ClientRecord.client_id.is_not(None)))
        ).scalars().all()
        for record in records:
            record.ping_reachable = record.mac_address != SERVER
        await s.commit()
        cases = CaseService()
        assert await cases.record_first_pings(MID, s) == 3
        for case in (await s.execute(select(Case))).scalars():
            case.last_ping_reachable = case.mac_address == B  # A 壞了、SERVER 一直不通
        await s.commit()
        assert await cases.record_first_pings(MID, s) == 0  # 基準記下來就不再變
        await cases.update_change_flags(MID, s, full=False)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        summary = await acceptance.client_acceptance(s, MID)
    rows = {r["mac_address"]: r for r in listing["items"]}
    assert rows[A]["status"] == "ping_fail"
    assert (rows[SERVER]["status"], rows[SERVER]["ping_was_down"]) == ("ok", True)
    assert listing["counts"]["ping_fail"] == 1
    # 判定上是正常，但清單裡和「正常」分開數、分開篩
    assert rows[SERVER]["was_down"] and not rows[A]["was_down"]
    assert (listing["counts"]["was_down"], listing["counts"]["ok"]) == (1, 1)
    async with db() as s:
        only = await client_timeline.list_clients(s, MID, status="was_down")
        normal = await client_timeline.list_clients(s, MID, status="ok")
    assert [r["mac_address"] for r in only["items"]] == [SERVER]
    assert SERVER not in [r["mac_address"] for r in normal["items"]] and len(normal["items"]) == 1
    assert (summary["fail"], summary["ok"]) == (1, 2)

    # 整份重算（撈取結束時）結果一樣
    async with db() as s:
        await CaseService().update_change_flags(MID, s, full=True)
        summary = await acceptance.client_acceptance(s, MID)
    assert (summary["fail"], summary["ok"]) == (1, 2)


async def test_a_skipped_client_is_left_out_of_acceptance_and_can_come_back(db) -> None:
    from fastapi import HTTPException

    from app.api.endpoints import clients as endpoint
    from app.services import client_timeline

    root = {"role": "ROOT", "username": "root"}
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge_after_snapshot(db)

    async with db() as s:
        client_id = (
            await s.execute(select(Case.client_id).where(Case.mac_address == A))
        ).scalar_one()
        body = endpoint.IgnoreIn(ignored=True)
        assert await endpoint.put_ignore(MID, client_id, body, root, s) == {"ignored": True}
        with pytest.raises(HTTPException) as missing:
            await endpoint.put_ignore(MID, 999999, body, root, s)
        assert missing.value.status_code == 404

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        only = await client_timeline.list_clients(s, MID, status="ignored")
        fine = await client_timeline.list_clients(s, MID, status="ok")
        detail = await client_timeline.client_detail(s, MID, client_id)
        summary = await acceptance.client_acceptance(s, MID)
    assert (listing["counts"]["ignored"], listing["counts"]["ok"]) == (1, 2)
    assert listing["items"][-1]["mac_address"] == A and listing["items"][-1]["ignored"]
    assert [r["mac_address"] for r in only["items"]] == [A]
    assert A not in [r["mac_address"] for r in fine["items"]]
    assert detail["ignored"] is True
    assert summary["total"] == 2

    async with db() as s:
        await endpoint.put_ignore(MID, client_id, endpoint.IgnoreIn(ignored=False), root, s)
        summary = await acceptance.client_acceptance(s, MID)
        listing = await client_timeline.list_clients(s, MID)
    assert summary["total"] == 3 and listing["counts"]["ignored"] == 0

    # 取消略過：回到略過前的處理狀態，不是一律變成「已指派」
    from app.core.enums import CaseStatus

    async def status_after(before: CaseStatus) -> CaseStatus:
        async with db() as s:
            case = (await s.execute(select(Case).where(Case.mac_address == A))).scalar_one()
            case.status = before
            await s.commit()
            for ignored in (True, True, False):  # 連按兩次略過也不會忘記原本的
                await endpoint.put_ignore(
                    MID, client_id, endpoint.IgnoreIn(ignored=ignored), root, s,
                )
            await s.refresh(case)
            return case.status

    for before in (CaseStatus.UNASSIGNED, CaseStatus.IN_PROGRESS, CaseStatus.RESOLVED):
        assert await status_after(before) == before

    # 一次略過好幾個：不存在的 id 不算，已經略過的不重複算
    async with db() as s:
        ids = list((await s.execute(select(Case.client_id))).scalars())
        many = endpoint.IgnoreManyIn(client_ids=[*ids, 999999], ignored=True)
        assert await endpoint.put_ignore_many(MID, many, root, s) == {"changed": len(ids)}
        assert await endpoint.put_ignore_many(MID, many, root, s) == {"changed": 0}
        assert (await acceptance.client_acceptance(s, MID))["total"] == 0
        back = endpoint.IgnoreManyIn(client_ids=ids, ignored=False)
        assert await endpoint.put_ignore_many(MID, back, root, s) == {"changed": len(ids)}
        assert (await acceptance.client_acceptance(s, MID))["total"] == len(ids)


async def test_a_client_first_seen_after_the_start_is_marked_new(db) -> None:
    """歲修開始後才出現的：標出來、可以篩，但不影響通過率。"""
    from app.services import client_timeline

    late = "00:0C:29:00:00:0D"
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    later = T0 + timedelta(hours=3)
    async with db() as s:
        old = await s.get(Device, devices["old"].id)
        core = await s.get(Device, devices["core"].id)
        await put(s, core, "get_mac_table", [
            mac(A, "BAGG201"), mac(B, "BAGG201"), mac(SERVER, "BAGG201"), mac(late, "BAGG201"),
        ], later)
        await put(s, old, "get_mac_table", [
            mac(A, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "BAGG120"),
            mac(late, "GE1/0/7"), mac(CORE_MAC, "BAGG1"),
        ], later)
        await s.commit()
    await assemble()
    await judge_after_snapshot(db)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        only = await client_timeline.list_clients(s, MID, status="new")
        summary = await acceptance.client_acceptance(s, MID)
    assert listing["counts"]["new"] == 1
    assert [(r["mac_address"], r["new"], r["status"]) for r in only["items"]] == [
        (late, True, "ok"),
    ]
    assert (summary["total"], summary["fail"], summary["pass_rate"]) == (4, 0, 100)


async def test_long_maintenances_compare_the_first_snapshot_with_the_recent_ones(db) -> None:
    """快照很多時只讀「第一份 + 最近幾份」，但第一份的基準不能丟。"""
    from app.services import client_timeline

    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    later = T0 + timedelta(hours=1)
    async with db() as s:
        old = await s.get(Device, devices["old"].id)
        await put(s, old, "get_interface_status", [
            port("GE1/0/1"), port("GE1/0/2", "100M"), port("BAGG120", "20G"),
        ], later)
        await s.commit()
    for _ in range(client_timeline.ANALYSIS_RECENT + 4):
        await assemble()

    async with db() as s:
        times = await client_timeline.snapshot_times(s, MID)
        analyses = await client_timeline.analyze_all(s, MID, {})
        ids = dict((await s.execute(
            select(MaintenanceMacList.mac_address, MaintenanceMacList.id)
        )).all())
    assert len(times) == client_timeline.ANALYSIS_RECENT + 5
    # B 的速率在第二份就變了，早就不在「最近幾份」裡；和第一份比仍然看得出來
    assert analyses[ids[B]].changed == ["speed"]
    assert analyses[ids[A]].changed == [] and not analyses[ids[A]].new
    assert (await judge(db))[B] == "fail"


# ── 位置判定與發現 ───────────────────────────────────────────────


async def test_a_client_seen_only_towards_the_upper_layer_is_outside_and_fails(db) -> None:
    from app.services import client_timeline

    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge(db)

    later = T0 + timedelta(hours=1)
    async with db() as s:
        core = await s.get(Device, devices["core"].id)
        old = await s.get(Device, devices["old"].id)
        # A 被搬到不在清單裡的交換器：只剩往上層的 Port-Channel 看得到它
        await put(s, core, "get_mac_table", [mac(B, "BAGG201"), mac(SERVER, "BAGG201")], later)
        await put(s, old, "get_mac_table", [
            mac(A, "BAGG1"), mac(B, "GE1/0/2"), mac(SERVER, "BAGG120"),
        ], later)
        await s.commit()
    await assemble()

    record = (await latest_records(db))[A]
    assert record.switch_hostname is None
    assert record.parsed_data["location"] == "outside"
    assert record.parsed_data["candidates"] == ["OLD-ACC BAGG1"]
    assert (await judge(db))[A] == "fail"

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        summary = await acceptance.client_acceptance(s, MID)
    row = next(r for r in listing["items"] if r["mac_address"] == A)
    assert (row["status"], row["outside"], row["uncertain"]) == ("lost", True, False)
    assert (summary["outside"], summary["uncertain"], summary["fail"]) == (1, 0, 1)
    # 匯出的狀態欄直接寫是哪一種，不是籠統的「最新無資料」
    async with db() as s:
        table = await client_timeline.export_table(s, MID)
    assert next(r[0] for r in table if r[1] == A) == "不在這批設備底下"


async def test_neighbor_data_tells_a_loose_switch_link_from_a_client_port(db) -> None:
    from app.db.models import NeighborRecord

    async with db() as s:
        await before_maintenance(s)
        other = await device(s, "ACC-2", "10.0.0.12")
        await put(s, other, "get_mac_table", [mac(A, "XGE1/0/49")], T0)  # 沒綁的互連
        await put(s, other, "get_uplink_lldp", [NeighborRecord(
            local_interface="XGE1/0/49", remote_hostname="OLD-ACC",
            remote_interface="XGE1/0/50",
        )], T0)
        await s.commit()
    await assemble()

    record = (await latest_records(db))[A]
    assert record.parsed_data["location"] == "located"
    assert (record.switch_hostname, record.interface_name) == ("OLD-ACC", "GE1/0/1")


async def test_the_ip_follows_the_arp_table_and_is_only_a_note(db) -> None:
    from app.services import client_timeline

    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge(db)

    later = T0 + timedelta(hours=1)
    async with db() as s:
        core = await s.get(Device, devices["core"].id)
        await put(s, core, "get_arp_table", [
            ArpRecord(ip_address="10.1.100.99", mac_address=A),
            ArpRecord(ip_address="10.1.100.30", mac_address=SERVER),
        ], later)
        await s.commit()
    await assemble()

    async with db() as s:
        address = await s.scalar(
            select(MaintenanceMacList.ip_address).where(MaintenanceMacList.mac_address == A)
        )
    assert address == "10.1.100.99"
    assert (await latest_records(db))[A].ip_address == "10.1.100.99"
    assert (await judge(db))[A] == "ok"

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
    rows = {r["mac_address"]: r for r in listing["items"]}
    assert (rows[A]["ip_changed"], rows[A]["status"]) == (True, "ok")
    assert rows[SERVER]["ip_changed"] is False
    assert "IP 變了" in client_timeline._attention(rows[A])


async def test_the_arp_table_of_a_gateway_that_went_offline_does_not_hold_the_ip_back(db) -> None:
    """閘道汰換：舊閘道留著歲修前的 ARP 表，不能讓它蓋過新閘道看到的。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    later = T0 + timedelta(hours=1)
    async with db() as s:
        (await s.get(Device, devices["core"].id)).is_reachable = False
        old = await s.get(Device, devices["old"].id)
        new_core = await device(s, "CORE-NEW", "10.0.0.2", is_gateway=True)
        await put(s, new_core, "get_mac_table", [
            mac(A, "BAGG201"), mac(B, "BAGG201"), mac(SERVER, "BAGG201"),
        ], later)
        await put(s, new_core, "get_arp_table", [
            ArpRecord(ip_address="10.1.100.99", mac_address=A),
        ], later)
        await put(s, old, "get_mac_table", [
            mac(A, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "BAGG120"),
        ], later)
        await s.commit()
    await assemble()

    async with db() as s:
        addresses = dict((await s.execute(
            select(MaintenanceMacList.mac_address, MaintenanceMacList.ip_address)
        )).all())
    assert addresses[A] == "10.1.100.99"
    # 新閘道的表裡還沒有的，沿用舊表的 IP，不會變成沒有 IP
    assert addresses[SERVER] == "10.1.100.30"


async def test_an_ip_now_answered_by_another_mac_is_pointed_out_on_the_old_one(db) -> None:
    """機台換網卡：舊 MAC 消失（照樣不通過），但提示它的 IP 現在是誰。"""
    from app.services import client_timeline

    new_card = "00:0C:29:00:00:AA"
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge(db)

    for hours in (1, 2):  # 連續兩次沒看到才算消失
        later = T0 + timedelta(hours=hours)
        async with db() as s:
            core = await s.get(Device, devices["core"].id)
            old = await s.get(Device, devices["old"].id)
            await put(s, core, "get_mac_table", [
                mac(new_card, "BAGG201"), mac(B, "BAGG201"), mac(SERVER, "BAGG201"),
            ], later)
            await put(s, old, "get_mac_table", [
                mac(new_card, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "BAGG120"),
            ], later)
            await put(s, core, "get_arp_table", [
                ArpRecord(ip_address="10.1.100.10", mac_address=new_card),
                ArpRecord(ip_address="10.1.100.30", mac_address=SERVER),
            ], later)
            await s.commit()
        await assemble()

    record = (await latest_records(db))[A]
    assert record.parsed_data["location"] == "missing"
    assert record.parsed_data["ip_taken_by"] == new_card
    assert record.ip_address == "10.1.100.10"  # 舊的那筆不會被改掉
    assert (await judge(db))[A] == "fail"

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
    rows = {r["mac_address"]: r for r in listing["items"]}
    assert rows[A]["ip_taken_by"] == new_card
    assert f"這個 IP 現在是 {new_card}（可能換了網卡）" in client_timeline._attention(rows[A])
    assert rows[new_card]["ip_taken_by"] is None and rows[new_card]["new"] is True


async def test_adding_devices_without_collecting_does_not_start_a_new_round(db) -> None:
    from app.db.models import CollectionRun

    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()

    soon = T0 + timedelta(minutes=5)
    async with db() as s:
        s.add(CollectionRun(
            maintenance_id=MID, trigger="hourly", status="success", stage="done",
            scope="client", started_at=soon.replace(tzinfo=None),
        ))
        new = await device(s, "NEW-ACC", "10.0.0.21")
        new.is_reachable = None
        core = await s.get(Device, devices["core"].id)
        (await s.get(Device, devices["old"].id)).is_reachable = None
        at = soon + timedelta(seconds=20)
        await put(s, core, "get_mac_table", [mac(A, "BAGG201")], at)
        await put(s, new, "get_mac_table", [mac(A, "GE1/0/5")], at)
        # 之後只做了探索（加入設備時），沒有撈資料
        s.add(CollectionRun(
            maintenance_id=MID, trigger="manual", status="success", stage="done",
            scope=None, started_at=(soon + timedelta(minutes=1)).replace(tzinfo=None),
        ))
        await s.commit()
    await assemble()

    record = (await latest_records(db))[A]
    assert (record.switch_hostname, record.interface_name) == ("NEW-ACC", "GE1/0/5")


async def test_the_first_snapshot_of_every_client_survives_the_cleanup(db) -> None:
    from sqlalchemy import update

    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()

    async def age_latest_snapshot(days: int) -> datetime:
        async with db() as s:
            newest = await s.scalar(
                select(ClientRecord.collected_at).order_by(ClientRecord.collected_at.desc())
            )
            aged = newest - timedelta(days=days)
            await s.execute(
                update(ClientRecord).where(ClientRecord.collected_at == newest)
                .values(collected_at=aged)
            )
            await s.commit()
        return aged

    await assemble()
    first = await age_latest_snapshot(40)
    await assemble()
    second = await age_latest_snapshot(20)
    await assemble()  # 每次拼裝結束都會清一次超過保留期限的

    async with db() as s:
        kept = {
            t for (t,) in (await s.execute(select(ClientRecord.collected_at).distinct())).all()
        }
        times = await client_timeline.snapshot_times(s, MID)
        again = await ClientCollectionService()._cleanup_old_records(s, MID, retention_days=7)
    assert first in kept and second not in kept
    assert len(kept) == 2 and len(times) == 2  # 第一份仍然是一次看得到的快照
    assert again == 0


def test_a_client_that_appeared_already_down_is_not_called_down_before_the_maintenance() -> None:
    from app.services.client_timeline import _status_text

    row = {"status": "ok", "missing": False, "outside": False, "uncertain": False, "was_down": True}
    assert _status_text({**row, "new": False}) == "歲修前就不通"
    assert _status_text({**row, "new": True}) == "出現時就不通"


async def test_a_dynamic_acl_belongs_to_the_session_not_to_everyone_on_the_port(db) -> None:
    from app.db.models import DynamicAclRecord

    async with db() as s:
        devices = await before_maintenance(s)
        await put(s, devices["old"], "get_dynamic_acl", [
            DynamicAclRecord(
                interface_name="GE1/0/2", acl_number="3999",
                mac_address="00:0C:29:00:00:FF",
            ),
            DynamicAclRecord(interface_name="GE1/0/2", acl_number="3240", mac_address=B),
            DynamicAclRecord(
                interface_name="GE1/0/1", acl_number="3999",
                mac_address="00:0C:29:00:00:FE",
            ),
        ], T0)
        await s.commit()
    await assemble()

    records = await latest_records(db)
    assert records[B].acl_rules_applied == "3240"
    assert records[A].acl_rules_applied == "3001"
