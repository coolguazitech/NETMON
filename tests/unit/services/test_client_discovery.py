"""Clients are found by the system: every MAC the devices see, IP from the gateway's ARP."""
from __future__ import annotations

from collections.abc import Collection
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
from app.services.case_service import CaseService, change_verdict, fail_reasons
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
    """核心（Router）＋ 一台舊的接入交換器。"""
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
        mac(A, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "GE1/0/20"),
        mac(CORE_MAC, "BAGG1"), mac(OUTSIDE, "BAGG1"),
        mac("00:E0:FC:00:00:11", "GE1/0/9"),       # 設備自己的 MAC（ARP 對到設備 IP）
        mac("01:00:5E:00:00:01", "GE1/0/3"),       # 群播
    ], T0)
    await put(s, old, "get_interface_status", [
        port("GE1/0/1"), port("GE1/0/2"), port("GE1/0/20", "20G"),
    ], T0)
    await put(s, old, "get_static_acl", [
        StaticAclRecord(interface_name="GE1/0/1", acl_number="3001"),
    ], T0)
    return {"core": core, "old": old}


async def assemble(snapshot: bool = True) -> None:
    """預設當成「一次撈取剛結束」：留下一份快照。"""
    await ClientCollectionService().collect_client_data(MID, snapshot=snapshot)


async def answer_pings(s, down: Collection[str] = ()) -> None:
    """測試裡沒有 Ping 服務：把結果直接寫在每個 Client 最新的那筆紀錄上（down 以外的都通）。"""
    newest: dict[int, ClientRecord] = {}
    for record in (
        await s.execute(
            select(ClientRecord)
            .where(ClientRecord.client_id.is_not(None))
            .order_by(ClientRecord.id)
        )
    ).scalars():
        newest[record.client_id] = record
    for record in newest.values():
        record.ping_reachable = record.mac_address not in down
    await s.commit()


async def judge(
    factory, down: Collection[str] = (), answer: bool = True,
) -> dict[str, str]:
    """一次撈取結束後的整套判定；回傳 MAC → 驗收結果。

    通過要「現在 Ping 得到」：預設每個 Client 都 Ping 得到，down 裡的不通；
    answer=False 是完全沒有 Ping 結果。
    """
    async with factory() as s:
        cases = CaseService()
        await cases.sync_cases(MID, s)
        if answer:
            await answer_pings(s, down)
        await cases.update_ping_status(MID, s)
        await cases.record_first_pings(MID, s)
        await cases.update_change_flags(MID, s, full=True)
        rows = (
            await s.execute(
                select(Case.mac_address, Case.change_flags, Case.last_ping_reachable)
            )
        ).all()
    return {m: change_verdict(flags, ping) for m, flags, ping in rows}


async def reasons_of(factory, mac_address: str) -> set[str]:
    """這個 MAC 現在不通過的原因（空的就是通過）。"""
    async with factory() as s:
        case = (
            await s.execute(select(Case).where(Case.mac_address == mac_address))
        ).scalar_one()
    return fail_reasons(case.change_flags, case.last_ping_reachable)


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
        "OLD-ACC", "GE1/0/20",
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
    """舊設備換成新設備：只換位置算通過；速率和基準不一樣是不通過；沒看到 / 消失只標出來。"""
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
    # 只有這一次沒看到：還不叫消失，而且位置的事不算 — Ping 得到就通過
    assert await judge(db) == {A: "moved", B: "fail", SERVER: "ok"}
    assert await reasons_of(db, B) == {"speed"}
    assert await reasons_of(db, SERVER) == set()

    async with db() as s:
        summary = await acceptance.client_acceptance(s, MID)
        flags = (
            await s.execute(select(Case.change_flags).where(Case.mac_address == SERVER))
        ).scalar_one()
    assert (flags["_unseen"], flags["missing"]) == (True, False)
    assert (summary["total"], summary["ok"], summary["moved"], summary["fail"]) == (3, 1, 1, 1)
    assert (summary["pending"], summary["missing"]) == (0, 0)
    assert "fail_by" not in summary

    await assemble()  # 下一次撈取還是沒有：這才算消失 — 照樣只標出來
    assert await judge(db) == {A: "moved", B: "fail", SERVER: "ok"}
    assert await reasons_of(db, SERVER) == set()

    async with db() as s:
        summary = await acceptance.client_acceptance(s, MID)
    assert (summary["total"], summary["ok"], summary["moved"], summary["fail"]) == (3, 1, 1, 1)
    assert (summary["pending"], summary["missing"]) == (0, 1)
    assert (summary["no_ip"], summary["uncertain"]) == (1, 0)
    assert (summary["pass_count"], summary["pass_rate"]) == (2, 66)

    # 消失的那個 Ping 也不通了：以前通過，所以不通過
    assert await judge(db, down={SERVER}) == {A: "moved", B: "fail", SERVER: "fail"}
    assert await reasons_of(db, SERVER) == {"ping"}
    async with db() as s:
        summary = await acceptance.client_acceptance(s, MID)
    assert (summary["ok"], summary["moved"], summary["pending"], summary["fail"]) == (0, 1, 0, 2)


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

    # 還沒有 Ping 結果：待確認，原因只有 Ping，不是消失
    assert (await judge(db, answer=False))["00:0C:29:FF:FF:FF"] == "pending"
    assert await reasons_of(db, "00:0C:29:FF:FF:FF") == {"ping"}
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


async def test_the_client_list_loads_and_puts_what_needs_a_look_first(db) -> None:
    """客戶端頁的清單：不通過的排在通過的前面，只換位置、這次沒看到的算通過。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge(db)
    await judge(db)  # 沒有變化的一輪：基準這時候記下來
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
    # 速率和基準不一樣的不通過；只換位置的、只有一次沒看到的（還不叫消失）都通過
    assert listed == [(B, "fail"), (A, "ok"), (SERVER, "ok")]
    assert all("kind" not in c for c in result["items"])
    assert [c["verdict"] for c in result["items"]] == ["fail", "moved", "ok"]
    assert result["items"][2]["missing"] is False and result["items"][2]["unseen"] is True
    assert result["items"][0]["changed"] == ["速率"]
    # 變了的指標寫出「原本 → 現在」；位置和沒變的不在裡面
    assert result["items"][0]["changes"] == {"速率": {"from": "1000M", "to": "100M"}}
    assert result["items"][1]["moved"] is True and result["items"][1]["changes"] == {}
    assert result["items"][2]["changes"] == {}

    await assemble()
    await judge(db)
    async with db() as s:
        result = await client_timeline.list_clients(s, MID)
    listed = [(c["mac_address"], c["status"]) for c in result["items"]]
    # 連續兩次沒看到：這才叫消失。只標出來，狀態不變
    assert listed == [(B, "fail"), (A, "ok"), (SERVER, "ok")]
    assert result["items"][2]["missing"] is True and result["items"][2]["unseen"] is False
    assert result["counts"] == {"fail": 1, "pending": 0, "ok": 2, "ignored": 0}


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
    await judge_after_snapshot(db, answer=False)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
    assert listing["snapshot_count"] == 2 and len(listing["times"]) == 2
    # 沒有 Ping 結果、也從來沒通過：沒辦法說它通過，都是待確認；沒有 IP 的那個系統自己略過
    assert listing["counts"] == {"fail": 0, "pending": 2, "ok": 0, "ignored": 1}
    row = next(r for r in listing["items"] if r["mac_address"] == A)
    assert row["pings"] == ["none", "none"]  # 燈號照實顯示：沒有 Ping 結果，不是不通
    assert (row["status"], row["verdict"], row["ping"]) == ("pending", "pending", "none")
    assert "kind" not in row
    assert (row["switch_hostname"], row["interface_name"]) == ("OLD-ACC", "GE1/0/1")

    async with db() as s:
        detail = await client_timeline.client_detail(s, MID, row["client_id"])
        assert await client_timeline.client_detail(s, MID, 999999) is None
    assert len(detail["columns"]) == 2
    speed = next(r for r in detail["rows"] if r["attribute"] == "speed")
    assert [c["state"] for c in speed["cells"]] == ["value", "value"]

    # 有了第一次的 Ping 結果（通）：最新一格跟著現在走，舊的格子不動
    from sqlalchemy import update

    from app.db.models import Case
    async with db() as s:
        await s.execute(
            update(Case).where(Case.id == row["case_id"])
            .values(last_ping_reachable=True, first_ping_reachable=True)
        )
        await s.commit()
        await CaseService().update_change_flags(MID, s, full=False)
    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        row = next(r for r in listing["items"] if r["mac_address"] == A)
        detail = await client_timeline.client_detail(s, MID, row["client_id"])
    assert row["ping"] == "ok" and row["pings"] == ["none", "ok"]
    assert [c["ping"] for c in detail["columns"]] == ["none", "ok"]
    # Ping 和基準一樣是通、指標也沒變：通過
    assert (row["status"], row["verdict"]) == ("ok", "ok")
    assert (detail["status"], detail["reasons"]) == ("ok", [])
    assert listing["counts"]["ok"] == 1


def test_the_latest_ping_cell_follows_the_current_ping() -> None:
    from app.services.client_timeline import CELL_ABSENT, _latest_ping

    assert _latest_ping("fail", "ok") == "ok"
    assert _latest_ping("ok", "fail") == "fail"
    assert _latest_ping("fail", "none") == "fail"      # 現在不知道就留著當時的
    assert _latest_ping(CELL_ABSENT, "ok") == CELL_ABSENT  # 那次根本沒看到它


async def judge_after_snapshot(
    factory, down: Collection[str] = (), answer: bool = True,
) -> None:
    await judge(factory, down, answer)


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
    # 這次沒撈到不是它沒有：不算「最新無資料」，也不算變了
    assert row["lost"] == [] and row["changed"] == [] and row["changes"] == {}
    assert row["not_collected"] == ["連線狀態", "速率", "雙工"]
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


async def test_an_interface_that_could_not_be_read_makes_its_clients_pending(db) -> None:
    """介面狀態這次沒撈到：指標沒得比，Ping 得到也只能待確認；撈到了就回到通過。"""
    from app.db.models import CollectionError
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    assert (await judge(db))[A] == "ok"

    async with db() as s:
        s.add(CollectionError(
            maintenance_id=MID, collection_type="get_interface_status",
            switch_hostname="OLD-ACC", error_message="SNMP: timeout",
        ))
        await s.commit()
    await assemble()
    assert (await judge(db))[A] == "pending"
    assert await reasons_of(db, A) == {"not_collected"}

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        row = next(r for r in listing["items"] if r["mac_address"] == A)
        detail = await client_timeline.client_detail(s, MID, row["client_id"])
        summary = await acceptance.client_acceptance(s, MID)
    assert (row["status"], row["verdict"]) == ("pending", "pending")
    assert (detail["status"], detail["reasons"]) == ("pending", ["not_collected"])
    assert (summary["pending"], summary["ok"], summary["fail"]) == (3, 0, 0)

    async with db() as s:
        for error in (await s.execute(select(CollectionError))).scalars():
            await s.delete(error)
        await s.commit()
    await assemble()
    assert (await judge(db))[A] == "ok"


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
        only = await client_timeline.list_clients(s, MID, status="fail")
        pending = await client_timeline.list_clients(s, MID, status="pending")
        found = await client_timeline.list_clients(s, MID, search="10.1.100.10")
        summary = await acceptance.client_acceptance(s, MID)
    assert listing["items"][0]["mac_address"] == SERVER
    # 之前 Ping 得到、現在不通：不通過
    assert (listing["items"][0]["status"], listing["items"][0]["verdict"]) == ("fail", "fail")
    assert listing["counts"] == {"fail": 1, "pending": 0, "ok": 2, "ignored": 0}
    assert [r["mac_address"] for r in only["items"]] == [SERVER]
    assert pending["items"] == [] and pending["counts"] == listing["counts"]
    assert [r["mac_address"] for r in found["items"]] == [A]
    assert (summary["fail"], summary["pending"], summary["ok"]) == (1, 0, 2)
    assert "fail_by" not in summary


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
        only = await client_timeline.export_table(s, MID, status="fail")
        history = await client_timeline.export_table(s, MID, history=True)

    header, *rows = table
    assert header[:6] == ["狀態", "MAC", "IP", "說明", "目前 Ping", "需要注意"]
    assert len(rows) == 3
    # 跟畫面一樣：有備註的在最前，再來是不通過的
    assert [r[:2] for r in rows] == [["通過", A], ["不通過", SERVER], ["通過", B]]
    assert rows[1][header.index("需要注意")] == "Ping 不通"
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


async def test_a_client_down_from_the_start_matches_its_baseline_and_one_that_stopped_fails(db) -> None:
    """現在不通：基準時 Ping 得到的是不通過；基準時就不通的和基準一樣，通過。"""
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge_after_snapshot(db, answer=False)

    async with db() as s:
        records = (
            await s.execute(select(ClientRecord).where(ClientRecord.client_id.is_not(None)))
        ).scalars().all()
        for record in records:
            record.ping_reachable = record.mac_address != SERVER
        for case in (await s.execute(select(Case))).scalars():
            case.last_ping_reachable = case.mac_address == B  # A 壞了、SERVER 一直不通
        await s.commit()
        cases = CaseService()
        assert await cases.record_first_pings(MID, s) == 3
        assert await cases.record_first_pings(MID, s) == 0  # 基準記下來就不再變
        await cases.update_change_flags(MID, s, full=False)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        summary = await acceptance.client_acceptance(s, MID)
    rows = {r["mac_address"]: r for r in listing["items"]}
    assert (rows[A]["status"], rows[A]["verdict"]) == ("fail", "fail")
    assert (rows[SERVER]["status"], rows[SERVER]["verdict"]) == ("ok", "ok")
    assert (rows[B]["status"], rows[B]["verdict"]) == ("ok", "ok")
    # 舊的分類欄位都不在了
    assert not {"new", "was_down", "ping_was_down", "kind"} & set(rows[SERVER])
    assert listing["counts"] == {"fail": 1, "pending": 0, "ok": 2, "ignored": 0}
    # 不通過 → 通過（照 MAC）
    assert [r["mac_address"] for r in listing["items"]] == [A, B, SERVER]
    async with db() as s:
        only = await client_timeline.list_clients(s, MID, status="pending")
        broke = await client_timeline.list_clients(s, MID, status="fail")
        normal = await client_timeline.list_clients(s, MID, status="ok")
        # 舊的分類不再是篩選條件：一個也對不到
        old = await client_timeline.list_clients(s, MID, status="never")
    assert only["items"] == []
    assert [r["mac_address"] for r in broke["items"]] == [A]
    assert [r["mac_address"] for r in normal["items"]] == [B, SERVER]
    assert old["items"] == [] and old["counts"] == listing["counts"]
    assert (summary["fail"], summary["ok"], summary["pending"]) == (1, 2, 0)
    assert "fail_by" not in summary

    # 整份重算（撈取結束時）結果一樣
    async with db() as s:
        await CaseService().update_change_flags(MID, s, full=True)
        summary = await acceptance.client_acceptance(s, MID)
    assert (summary["fail"], summary["ok"], summary["pending"]) == (1, 2, 0)


async def test_a_client_down_at_the_baseline_that_comes_up_waits_for_a_new_baseline(db) -> None:
    """基準時就不通、現在通了：和基準不一樣但不是壞掉，待確認（要人重選基準）。"""
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    assert (await judge(db, down={SERVER}))[SERVER] == "ok"
    assert (await _case_of(db, SERVER)).first_ping_reachable is False

    await assemble()
    assert (await judge(db))[SERVER] == "pending"
    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
    row = next(r for r in listing["items"] if r["mac_address"] == SERVER)
    assert (row["status"], row["verdict"], row["ping"]) == ("pending", "pending", "ok")


async def test_a_client_without_an_ip_is_skipped_by_the_system_and_cannot_be_compared(db) -> None:
    """沒有 IP 就沒有 Ping 結果：從來沒通過，待確認（不是不通過），系統自己先略過。"""
    from app.services import client_accept, client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    async with db() as s:
        cases = CaseService()
        await cases.sync_cases(MID, s)
        # B 沒有 IP：Ping 服務不會回它的結果
        for record in (
            await s.execute(select(ClientRecord).where(ClientRecord.client_id.is_not(None)))
        ).scalars():
            record.ping_reachable = None if record.mac_address == B else True
        await s.commit()
        await cases.update_ping_status(MID, s)
        await cases.record_first_pings(MID, s)
        await cases.update_change_flags(MID, s, full=True)

    case = await _case_of(db, B)
    assert (case.last_ping_reachable, case.first_ping_reachable) == (None, None)
    assert case.change_flags["_ever_ok"] is False
    assert await reasons_of(db, B) == {"ping"}
    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        summary = await acceptance.client_acceptance(s, MID)
    rows = {r["mac_address"]: r for r in listing["items"]}
    assert (rows[B]["ip_address"], rows[B]["ping"]) == (None, "none")
    assert (rows[B]["status"], rows[B]["verdict"]) == ("pending", "pending")
    # 系統自己略過：排最後，不算在通過率裡
    assert (rows[B]["ignored"], rows[B]["ignored_by"]) == (True, "system")
    assert listing["counts"] == {"fail": 0, "pending": 0, "ok": 2, "ignored": 1}
    assert listing["items"][-1]["mac_address"] == B
    assert (summary["pending"], summary["ok"], summary["no_ip"], summary["ignored"]) == (0, 2, 0, 1)
    assert summary["pass_rate"] == 100

    # 有人選了基準：那張快照裡沒有 Ping 結果、現在也沒有，和基準一樣，通過。
    # 有人替它選過基準，系統就不再自己略過它
    async with db() as s:
        assert await client_accept.choose(s, MID, [case.client_id], "owner") == (1, 0)
        summary = await acceptance.client_acceptance(s, MID)
    row = await _row(db, B)
    assert (row["status"], row["accepted"]["by"], row["ignored"]) == ("ok", "owner", False)
    assert (summary["pending"], summary["ok"], summary["ignored"]) == (0, 3, 0)


async def test_a_skipped_client_is_not_counted_sinks_to_the_end_and_can_come_back(db) -> None:
    """略過的照常監控，但不算在通過 / 不通過和驗收裡。"""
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
    # 略過的不在「通過」裡：只在「略過」和「全部」的最後面
    assert [r["mac_address"] for r in fine["items"]] == [B, SERVER]
    assert detail["ignored"] is True
    assert (summary["total"], summary["ok"], summary["ignored"]) == (2, 2, 1)
    assert summary["pass_rate"] == 100

    async with db() as s:
        await endpoint.put_ignore(MID, client_id, endpoint.IgnoreIn(ignored=False), root, s)
        summary = await acceptance.client_acceptance(s, MID)
        listing = await client_timeline.list_clients(s, MID)
    assert (summary["total"], summary["ignored"]) == (3, 0) and listing["counts"]["ignored"] == 0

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
        # 全部略過：驗收裡一個也不算
        skipped = await acceptance.client_acceptance(s, MID)
        assert (skipped["total"], skipped["ignored"]) == (0, len(ids))
        back = endpoint.IgnoreManyIn(client_ids=ids, ignored=False)
        assert await endpoint.put_ignore_many(MID, back, root, s) == {"changed": len(ids)}
        assert (await acceptance.client_acceptance(s, MID))["total"] == len(ids)


async def test_a_client_first_seen_after_the_start_is_judged_like_any_other(db) -> None:
    """專案開始後才出現的：沒有自己的分類，和其他的一樣只看通過 / 不通過。"""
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
            mac(A, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "GE1/0/20"),
            mac(late, "GE1/0/7"), mac(CORE_MAC, "BAGG1"),
        ], later)
        await s.commit()
    await assemble()
    await judge_after_snapshot(db)

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        summary = await acceptance.client_acceptance(s, MID)
    assert "new" not in listing["counts"] and "new" not in client_timeline.FILTERS
    row = next(r for r in listing["items"] if r["mac_address"] == late)
    assert "new" not in row and (row["status"], row["verdict"]) == ("ok", "ok")
    assert listing["counts"]["ok"] == 4
    assert (summary["total"], summary["fail"], summary["pass_rate"]) == (4, 0, 100)

    # 之後它不通了就是不通過：它之前 Ping 得到
    await assemble()
    await judge_after_snapshot(db, down={late})
    async with db() as s:
        listing = await client_timeline.list_clients(s, MID, status="fail")
    assert [(r["mac_address"], r["status"]) for r in listing["items"]] == [(late, "fail")]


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
            port("GE1/0/1"), port("GE1/0/2", "100M"), port("GE1/0/20", "20G"),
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


async def test_a_client_seen_only_towards_the_upper_layer_is_outside_but_not_failed(db) -> None:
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
            mac(A, "BAGG1"), mac(B, "GE1/0/2"), mac(SERVER, "GE1/0/20"),
        ], later)
        await s.commit()
    await assemble()

    record = (await latest_records(db))[A]
    assert record.switch_hostname is None
    assert record.parsed_data["location"] == "outside"
    assert record.parsed_data["candidates"] == ["OLD-ACC BAGG1"]
    # 不在這批設備底下是位置的事：只標出來，Ping 得到就通過
    assert (await judge(db))[A] == "ok"

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
        summary = await acceptance.client_acceptance(s, MID)
    row = next(r for r in listing["items"] if r["mac_address"] == A)
    assert (row["status"], row["outside"], row["uncertain"]) == ("ok", True, False)
    assert row["lost"] == [] and row["changes"] == {}
    assert await reasons_of(db, A) == set()
    assert (summary["outside"], summary["uncertain"]) == (1, 0)
    assert (summary["fail"], summary["pending"], summary["ok"]) == (0, 0, 3)
    # 匯出的狀態欄只寫通過 / 待確認 / 不通過；是哪一種問題寫在「需要注意」
    async with db() as s:
        table = await client_timeline.export_table(s, MID)
    exported = next(r for r in table if r[1] == A)
    assert exported[0] == "通過"
    assert exported[table[0].index("需要注意")] == "不在這批設備底下"

    # 它也 Ping 不到了：以前通過，所以不通過 — 原因是 Ping，不是位置
    assert (await judge(db, down={A}))[A] == "fail"
    assert await reasons_of(db, A) == {"ping"}
    async with db() as s:
        table = await client_timeline.export_table(s, MID)
    exported = next(r for r in table if r[1] == A)
    assert exported[0] == "不通過"
    assert exported[table[0].index("需要注意")] == "Ping 不通；不在這批設備底下"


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
    """Router 汰換：舊 Router 留著維修前的 ARP 表，不能讓它蓋過新 Router 看到的。"""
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
            mac(A, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "GE1/0/20"),
        ], later)
        await s.commit()
    await assemble()

    async with db() as s:
        addresses = dict((await s.execute(
            select(MaintenanceMacList.mac_address, MaintenanceMacList.ip_address)
        )).all())
    assert addresses[A] == "10.1.100.99"
    # 新 Router 的表裡還沒有的，沿用舊表的 IP，不會變成沒有 IP
    assert addresses[SERVER] == "10.1.100.30"


async def test_an_ip_now_answered_by_another_mac_is_pointed_out_on_the_old_one(db) -> None:
    """機台換網卡：舊 MAC 消失、Ping 不到（不通過），並提示它的 IP 現在是誰。"""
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
                mac(new_card, "GE1/0/1"), mac(B, "GE1/0/2"), mac(SERVER, "GE1/0/20"),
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
    # 舊網卡不在了，Ping 不到；之前通過，所以不通過（原因是 Ping，消失只標出來）
    assert (await judge(db, down={A}))[A] == "fail"
    assert await reasons_of(db, A) == {"ping"}

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
    rows = {r["mac_address"]: r for r in listing["items"]}
    assert rows[A]["ip_taken_by"] == new_card
    assert f"這個 IP 現在是 {new_card}（可能換了網卡）" in client_timeline._attention(rows[A])
    assert rows[new_card]["ip_taken_by"] is None and "new" not in rows[new_card]
    # 新網卡是另一個 MAC：自己 Ping 得到、沒有變化，通過
    assert (rows[new_card]["status"], rows[A]["status"]) == ("ok", "fail")
    assert rows[A]["missing"] is True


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


def test_the_exported_status_is_just_pass_pending_or_fail() -> None:
    from app.services.client_timeline import STATUS_LABELS, _attention, _status_text

    assert _status_text({"status": "ok"}) == "通過"
    assert _status_text({"status": "pending"}) == "待確認"
    assert _status_text({"status": "fail"}) == "不通過"
    assert STATUS_LABELS == {"fail": "不通過", "pending": "待確認", "ok": "通過"}

    # 從未通、這次又沒看到的：「需要注意」只寫現況，不再猜是不是維修造成的
    row = {
        "ignored": False, "accepted": None, "ping": "fail", "missing": False,
        "unseen": True, "outside": False, "ip_taken_by": None, "ip_changed": False,
        "lost": [], "changed": [], "not_collected": [], "flapped": [],
        "uncertain": False, "moved": False,
    }
    assert _attention(row) == "Ping 不通；這次沒看到"
    assert _attention({**row, "accepted": {"by": "owner", "at": None}}).startswith(
        "自選基準（owner）；"
    )
    for old in ("第一次就不通", "等下一次撈取確認", "專案開始後才出現"):
        assert old not in _attention({**row, "uncertain": True, "moved": True})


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


# ── 還沒通過的基準跟著走、人工通過 ───────────────────────────────


async def _set_speed_of_a(db, devices: dict[str, Device], speed: str, hours: int) -> None:
    """A 接的那個介面換了速率，再撈一次。"""
    async with db() as s:
        old = await s.get(Device, devices["old"].id)
        await put(s, old, "get_interface_status", [
            port("GE1/0/1", speed), port("GE1/0/2"), port("GE1/0/20", "20G"),
        ], T0 + timedelta(hours=hours))
        await s.commit()
    await assemble()


async def _case_of(db, mac_address: str) -> Case:
    async with db() as s:
        return (
            await s.execute(select(Case).where(Case.mac_address == mac_address))
        ).scalar_one()


async def test_the_baseline_follows_the_latest_values_until_the_first_ping_result(db) -> None:
    """還沒有 Ping 結果的：指標變了不算，基準跟著最新的值走；第一次有結果時才定下來。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    assert (await judge(db, answer=False))[A] == "pending"
    assert (await _case_of(db, A)).baseline["speed"] == {"value": "1000M"}

    await _set_speed_of_a(db, devices, "100M", 1)
    assert (await judge(db, answer=False))[A] == "pending"
    case = await _case_of(db, A)
    assert case.first_ping_reachable is None
    assert case.change_flags["speed"] is False and case.change_flags["_ever_ok"] is False
    assert case.change_flags["_base_ping"] is None
    assert await reasons_of(db, A) == {"ping"}
    assert case.baseline["speed"] == {"value": "100M"}

    # 有 Ping 結果了（通）：通過，基準就是這一刻的值
    assert (await judge(db))[A] == "ok"
    case = await _case_of(db, A)
    assert case.first_ping_reachable is True and case.change_flags["_ever_ok"] is True
    assert case.change_flags["_base_ping"] is True

    # 之後再變就是不通過，基準不再跟著走
    await _set_speed_of_a(db, devices, "10M", 2)
    assert (await judge(db))[A] == "fail"
    assert await reasons_of(db, A) == {"speed"}
    assert (await _case_of(db, A)).baseline["speed"] == {"value": "100M"}
    assert (await _row(db, A))["changes"] == {"速率": {"from": "100M", "to": "10M"}}
    # 又不通了：基準時通，所以是不通過；基準不會回頭改
    assert (await judge(db, down={A}))[A] == "fail"
    assert await reasons_of(db, A) == {"ping", "speed"}
    assert (await _case_of(db, A)).baseline["speed"] == {"value": "100M"}


async def test_the_baseline_is_fixed_by_the_first_ping_result_even_a_failed_one(db) -> None:
    """第一次的 Ping 就不通：基準一樣定下來（那時不通、那時的指標），之後照它比。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    # 基準時不通、現在也不通：和基準一樣，通過
    assert (await judge(db, down={A}))[A] == "ok"
    case = await _case_of(db, A)
    assert (case.first_ping_reachable, case.change_flags["_base_ping"]) == (False, False)
    assert case.baseline["speed"] == {"value": "1000M"}

    # 還是不通，但指標和基準不一樣了：不通過，基準不跟著走
    await _set_speed_of_a(db, devices, "100M", 1)
    assert (await judge(db, down={A}))[A] == "fail"
    assert await reasons_of(db, A) == {"speed"}
    case = await _case_of(db, A)
    assert case.change_flags["speed"] is True and case.change_flags["_ever_ok"] is False
    assert case.baseline["speed"] == {"value": "1000M"}


async def test_a_change_right_after_the_first_good_ping_still_says_what_it_was(db) -> None:
    """第一輪就 Ping 得到、第二輪指標就變了：清單上的「原本 → 現在」要有原本的值。"""
    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    assert (await judge(db))[A] == "ok"
    await _set_speed_of_a(db, devices, "100M", 1)
    assert (await judge(db))[A] == "fail"
    assert (await _row(db, A))["changes"] == {"速率": {"from": "1000M", "to": "100M"}}


async def _row(db, mac_address: str) -> dict[str, Any]:
    from app.services import client_timeline

    async with db() as s:
        listing = await client_timeline.list_clients(s, MID)
    return next(r for r in listing["items"] if r["mac_address"] == mac_address)


async def test_choosing_the_latest_snapshot_as_baseline_passes_until_it_changes_again(db) -> None:
    """選基準快照：選最新的那張就是「現在這個樣子是對的」；之後再變一樣不通過；
    可以改選舊的那張，也可以改回系統自己抓的。"""
    from app.db.models import Judgement
    from app.services import client_accept, client_timeline

    async with db() as s:
        devices = await before_maintenance(s)
        await s.commit()
    await assemble()
    assert (await judge(db))[A] == "ok"
    await assemble()  # 沒有變化的一輪：基準這時候記下來
    assert (await judge(db))[A] == "ok"
    assert (await _case_of(db, A)).baseline["speed"] == {"value": "1000M"}
    await _set_speed_of_a(db, devices, "100M", 1)
    assert (await judge(db))[A] == "fail"
    assert await reasons_of(db, A) == {"speed"}
    client_id = (await _case_of(db, A)).client_id
    row = await _row(db, A)
    assert (row["status"], row["verdict"]) == ("fail", "fail")
    assert row["changes"] == {"速率": {"from": "1000M", "to": "100M"}}

    async with db() as s:
        times = await client_timeline.snapshot_times(s, MID)
        # 不存在的客戶端沒得選
        assert await client_accept.choose(s, MID, [client_id, 999999], "owner") == (1, 1)
        stored = (await s.execute(select(Judgement))).scalars().all()
        summary = await acceptance.client_acceptance(s, MID)
    assert [(j.kind, j.input_hash, j.verdict, j.decided_by) for j in stored] == [
        ("client_accept", str(client_id), "pass", "owner"),
    ]
    # 那張快照的值和 Ping 成為新的基準，不是「速率這一項不看了」
    assert stored[0].input["allow"] == []
    assert stored[0].input["values"]["speed"] == {"value": "100M"}
    assert (stored[0].input["ping"], stored[0].input["snapshot"]) == (True, times[-1].isoformat())
    row = await _row(db, A)
    assert (row["status"], row["verdict"], row["changes"]) == ("ok", "ok", {})
    assert row["accepted"]["by"] == "owner" and row["accepted"]["at"]
    assert row["accepted"]["snapshot"] == times[-1].isoformat()
    assert (summary["fail"], summary["pending"], summary["ok"]) == (0, 0, 3)
    assert (await _case_of(db, A)).baseline["speed"] == {"value": "100M"}

    # 再選一次（換一個人）：結果一樣，記的是最後選的人
    async with db() as s:
        assert await client_accept.choose(s, MID, [client_id], "someone-else") == (1, 0)
        assert len((await s.execute(select(Judgement))).scalars().all()) == 1
    row = await _row(db, A)
    assert (row["status"], row["accepted"]["by"]) == ("ok", "someone-else")
    # 下一次撈取沒變：維持通過
    await assemble()
    assert (await judge(db))[A] == "ok"

    # 選過基準之後指標又變了：不通過，「原本」是選的那張的值，不是最初的
    await _set_speed_of_a(db, devices, "10M", 2)
    assert (await judge(db))[A] == "fail"
    assert await reasons_of(db, A) == {"speed"}
    row = await _row(db, A)
    assert (row["status"], row["verdict"]) == ("fail", "fail")
    assert row["accepted"]["by"] == "someone-else"
    assert row["changes"] == {"速率": {"from": "100M", "to": "10M"}}

    # 改選最舊的那張（at）：照那張的值比
    async with db() as s:
        times = await client_timeline.snapshot_times(s, MID)
        assert await client_accept.choose(s, MID, [client_id], "owner", times[0]) == (1, 0)
        detail = await client_timeline.client_detail(s, MID, client_id)
        with pytest.raises(ValueError):
            await client_accept.choose(s, MID, [client_id], "owner", T0 - timedelta(days=30))
    row = await _row(db, A)
    assert (row["status"], row["accepted"]["snapshot"]) == ("fail", times[0].isoformat())
    assert row["changes"] == {"速率": {"from": "1000M", "to": "10M"}}
    # 明細標得出哪一張是基準、基準時的 Ping
    assert [c["baseline"] for c in detail["columns"]] == [True] + [False] * (len(times) - 1)
    assert detail["base_ping"] == "ok"

    # 改回系統自己抓的（和手上最早的值比）
    async with db() as s:
        assert await client_accept.restore(s, MID, [client_id]) == 1
        assert await client_accept.restore(s, MID, [client_id]) == 0
        assert (await s.execute(select(Judgement))).scalars().all() == []
    row = await _row(db, A)
    assert (row["status"], row["accepted"]) == ("fail", None)
    assert row["changes"] == {"速率": {"from": "1000M", "to": "10M"}}
    assert await reasons_of(db, A) == {"speed"}
    # 值回到最初的樣子就通過：證明比的是原本的基準
    await _set_speed_of_a(db, devices, "1000M", 3)
    assert (await judge(db))[A] == "ok"


async def test_choosing_a_snapshot_where_it_did_not_answer_passes_while_it_stays_down(db) -> None:
    """以前 Ping 得到、現在不通（不通過）：選現在這張當基準，那時就不通 → 和基準一樣，通過。"""
    from app.services import client_accept

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    assert (await judge(db))[SERVER] == "ok"
    await assemble()
    assert (await judge(db, down={SERVER}))[SERVER] == "fail"
    client_id = (await _case_of(db, SERVER)).client_id

    async with db() as s:
        assert await client_accept.choose(s, MID, [client_id], "owner") == (1, 0)
        accepted = await client_accept.load(s, MID)
        summary = await acceptance.client_acceptance(s, MID)
    assert (accepted[client_id]["allow"], accepted[client_id]["ping"]) == ([], False)
    assert accepted[client_id]["by"] == "owner"
    row = await _row(db, SERVER)
    assert (row["status"], row["verdict"], row["ping"]) == ("ok", "ok", "fail")
    assert (summary["fail"], summary["ok"]) == (0, 3)
    # 下一次撈取還是不通：照樣通過
    await assemble()
    assert (await judge(db, down={SERVER}))[SERVER] == "ok"
    # 兩次撈取之間只更新 Ping：選的基準不會被洗掉
    async with db() as s:
        await CaseService().update_change_flags(MID, s, full=False)
    assert (await _row(db, SERVER))["status"] == "ok"

    # 通了：和基準不一樣但不是壞掉，待確認（要重選基準）；再斷又和基準一樣
    await assemble()
    assert (await judge(db))[SERVER] == "pending"
    await assemble()
    assert (await judge(db, down={SERVER}))[SERVER] == "ok"

    # 改回系統抓的：系統的基準是通，現在不通 → 不通過
    async with db() as s:
        assert await client_accept.restore(s, MID, [client_id]) == 1
        summary = await acceptance.client_acceptance(s, MID)
    row = await _row(db, SERVER)
    assert (row["status"], row["verdict"], row["accepted"]) == ("fail", "fail", None)
    assert (summary["fail"], summary["ok"]) == (1, 2)


async def test_the_baseline_endpoint_chooses_and_resets_and_leaves_the_skip_alone(db) -> None:
    from fastapi import HTTPException

    from app.api.endpoints import clients as endpoint

    root = {"role": "ROOT", "username": "root"}
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await judge(db)
    await assemble()
    assert (await judge(db, down={SERVER}))[SERVER] == "fail"
    client_id = (await _case_of(db, SERVER)).client_id
    other_id = (await _case_of(db, A)).client_id

    async with db() as s:
        body = endpoint.BaselineIn(client_ids=[client_id, client_id, other_id])
        # 重複的 id 只算一次；本來就通過的也照樣換成那張快照
        assert await endpoint.put_baseline(MID, body, root, s) == {"changed": 2, "skipped": 0}
        await endpoint.put_ignore(MID, client_id, endpoint.IgnoreIn(ignored=True), root, s)
        with pytest.raises(HTTPException) as unknown:
            await endpoint.put_baseline(
                MID, endpoint.BaselineIn(client_ids=[client_id], at=T0 - timedelta(days=30)),
                root, s,
            )
    assert unknown.value.status_code == 400
    row = await _row(db, SERVER)
    assert (row["status"], row["ignored"], row["accepted"]["by"]) == ("ok", True, "root")

    async with db() as s:
        reset = endpoint.BaselineIn(client_ids=[client_id], auto=True)
        # 只改回系統抓的基準；略過要自己按「取消略過」
        assert await endpoint.put_baseline(MID, reset, root, s) == {"changed": 1, "skipped": 0}
        assert await endpoint.put_baseline(MID, reset, root, s) == {"changed": 0, "skipped": 0}
    row = await _row(db, SERVER)
    assert (row["status"], row["ignored"], row["accepted"]) == ("fail", True, None)
    async with db() as s:
        await endpoint.put_ignore(MID, client_id, endpoint.IgnoreIn(ignored=False), root, s)
    row = await _row(db, SERVER)
    assert (row["status"], row["ignored"]) == ("fail", False)
