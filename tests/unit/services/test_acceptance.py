"""Acceptance: what the dashboard and the report show, computed from collected data."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from app.core.enums import CaseStatus, ClientDetectionStatus, TenantGroup
from app.db.models import (
    Case,
    CollectionBatch,
    Device,
    DeviceIdentity,
    FanRecord,
    InterfaceErrorRecord,
    LatestCollectionBatch,
    MaintenanceMacList,
    NeighborRecord,
    PowerRecord,
    TransceiverRecord,
    VersionRecord,
)
from app.services import acceptance, links, version_check

from ._db import make_database

pytest.importorskip("aiosqlite")

MID = "M1"
NOW = datetime(2026, 12, 18, 9, 0)


@pytest.fixture
async def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(version_check, "ensure_judging", lambda mid: None)
    engine, factory = await make_database(tmp_path)
    yield factory
    await engine.dispose()


async def add_device(s, name: str, ip: str, *, model: str = "C9300", **extra: Any) -> Device:
    device = Device(
        maintenance_id=MID, ip_address=ip, tenant_group=TenantGroup.F18,
        hostname=name, vendor="Cisco-IOS", model=model, is_reachable=True, **extra,
    )
    s.add(device)
    await s.flush()
    identity = DeviceIdentity(
        device_id=device.id, serial_number=f"SN-{ip}", is_current=True,
        first_seen_at=NOW, last_seen_at=NOW,
    )
    s.add(identity)
    await s.flush()
    device.identity_id = identity.id  # 測試用，方便下面寫資料
    return device


async def put(s, device: Device, api_name: str, records: list[Any]) -> int:
    """Store one collection of an item for a device and make it the latest."""
    batch = CollectionBatch(
        collection_type=api_name, switch_hostname=device.hostname, maintenance_id=MID,
        device_id=device.id, identity_id=device.identity_id, item_count=len(records),
        collected_at=NOW,
    )
    s.add(batch)
    await s.flush()
    for record in records:
        record.batch_id = batch.id
        record.switch_hostname = device.hostname
        record.maintenance_id = MID
        record.collected_at = NOW
        s.add(record)
    latest = (
        await s.execute(
            LatestCollectionBatch.__table__.select().where(
                LatestCollectionBatch.device_id == device.id,
                LatestCollectionBatch.collection_type == api_name,
            )
        )
    ).first()
    if latest:
        await s.execute(
            LatestCollectionBatch.__table__.update()
            .where(LatestCollectionBatch.id == latest.id)
            .values(batch_id=batch.id, identity_id=device.identity_id)
        )
    else:
        s.add(
            LatestCollectionBatch(
                maintenance_id=MID, collection_type=api_name,
                switch_hostname=device.hostname, device_id=device.id,
                identity_id=device.identity_id, batch_id=batch.id, data_hash="x",
                collected_at=NOW, last_checked_at=NOW,
            )
        )
    await s.flush()
    return batch.id


def neighbor(local: str, remote: str, remote_if: str = "Gi1/0/1") -> NeighborRecord:
    return NeighborRecord(
        local_interface=local, remote_hostname=remote, remote_interface=remote_if,
    )


def errors(interface: str, crc: int = 0, inp: int = 0) -> InterfaceErrorRecord:
    return InterfaceErrorRecord(
        interface_name=interface, crc_errors=crc, input_errors=inp, output_errors=0,
        collisions=0, giants=0, runts=0,
    )


async def healthy(s, device: Device) -> None:
    await put(s, device, "get_fan", [FanRecord(fan_id="1", status="ok")])
    await put(s, device, "get_power", [PowerRecord(ps_id="1", status="ok")])
    await put(s, device, "get_version", [VersionRecord(packages=["17.9.4"])])
    await put(s, device, "get_error_count", [errors("Gi1/0/1")])
    await put(s, device, "get_gbic_details", [])


def state_of(report: dict, check: str, device: str) -> tuple[str, str] | None:
    """這台設備在這個項目的結果（細項收成一台一個）；通過回 None。"""
    for item in acceptance.by_device(report["checks"][check]).values():
        if item["device"] == device and (item["state"] != "pass" or item["ignored"]):
            return item["state"], item["reason"]
    return None


def parts_of(report: dict, check: str, device: str) -> dict[str, str]:
    """這台設備在這個項目的每個細項：{細項: 狀態}。"""
    check_ = report["checks"][check]
    return {
        u["part"]: u["state"] for u in (*check_["items"], *check_["passed"])
        if u["device"] == device
    }


# ── 範圍 ─────────────────────────────────────────────────────────


async def test_only_devices_that_remain_after_the_maintenance_are_judged(db):
    async with db() as s:
        await healthy(s, await add_device(s, "new-1", "10.0.0.1", is_gateway=True))
        old = await add_device(s, "old-1", "10.0.0.2", in_acceptance=False)
        old.is_reachable = False
        await add_device(s, "gone", "10.0.0.3", in_acceptance=False)
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert report["devices"] == {"in_scope": 1, "not_in_scope": 2}
    for key in ("ping", "power", "fan", "error_count", "transceiver"):
        check = report["checks"][key]
        assert (check["total_count"], check["pass_count"], check["fail_count"]) == (1, 1, 0), key
    assert report["overall"]["status"] == "success"


async def test_missing_data_is_pending_not_passed_and_not_failed(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.0.1")
        device.is_reachable = None
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    fan = report["checks"]["fan"]
    assert (fan["pass_count"], fan["fail_count"], fan["pending_count"]) == (0, 0, 1)
    assert fan["status"] == "pending"
    assert fan["pass_rate"] == 0
    assert state_of(report, "ping", "sw-1") == ("pending", "還沒 Ping 過")


# ── 各項目 ───────────────────────────────────────────────────────


async def test_fan_power_and_ping_failures(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.0.1")
        dead = await add_device(s, "sw-dead", "10.0.0.2")
        dead.is_reachable = False
        for d in (device, dead):
            await put(s, d, "get_fan", [
                FanRecord(fan_id="1", status="ok"), FanRecord(fan_id="2", status="failed"),
            ])
            await put(s, d, "get_power", [PowerRecord(ps_id="1", status="ok")])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    # 一顆風扇一個單位：壞的那一顆不通過，好的那一顆照樣通過
    assert state_of(report, "fan", "sw-1") == ("fail", "2：狀態 failed")
    assert parts_of(report, "fan", "sw-1") == {"1": "pass", "2": "fail"}
    assert report["checks"]["power"]["pass_count"] == 1
    assert state_of(report, "ping", "sw-dead") == ("fail", "Ping 不到")
    # 連不到的設備留著的是舊資料：不拿來判定，其他項目一律待判定
    assert state_of(report, "fan", "sw-dead") == ("pending", "設備連不到，無法判定")
    assert state_of(report, "power", "sw-dead") == ("pending", "設備連不到，無法判定")


async def test_old_data_is_not_judged_when_this_collection_failed(db):
    from app.db.models import CollectionError

    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.0.1")
        await healthy(s, device)
        await version_check.set_standards(s, MID, {"C9300": "17.9.4"})
        await ai_says(s, device, "17.9.4", version_check.MATCH, "相同")
        await s.commit()
        fine = await acceptance.evaluate(s, MID)

        for item in ("get_gbic_details", "get_power", "get_fan", "get_error_count", "get_version"):
            s.add(CollectionError(
                maintenance_id=MID, collection_type=item,
                switch_hostname="sw-1", error_message="timeout",
            ))
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    for key in ("version", "transceiver", "power", "fan", "error_count"):
        assert fine["checks"][key]["pass_count"] == 1, key
        assert state_of(report, key, "sw-1") == ("pending", "這次撈取失敗，無法判定"), key


async def test_modules_that_cannot_be_judged_keep_the_device_pending(db):
    """一顆有門檻而且正常，另外兩顆沒有門檻：不能當成全部正常。"""
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.0.1")
        await put(s, device, "get_gbic_details", [
            TransceiverRecord(
                interface_name="Te1/1/1", tx_power=-2.0, rx_power=-3.0,
                rx_power_low=-14.0, rx_power_high=0.5,
            ),
            TransceiverRecord(interface_name="Te1/1/2", tx_power=-2.0, rx_power=-30.0),
            TransceiverRecord(interface_name="Te1/1/3", tx_power=-2.0, rx_power=-30.0),
        ])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert parts_of(report, "transceiver", "sw-1") == {
        "Te1/1/1": "pass", "Te1/1/2": "pending", "Te1/1/3": "pending",
    }
    assert state_of(report, "transceiver", "sw-1") == (
        "pending",
        "Te1/1/2：沒有門檻或告警資訊，無法判定；Te1/1/3：沒有門檻或告警資訊，無法判定",
    )
    assert report["checks"]["transceiver"]["total_count"] == 3


async def test_optical_power_is_not_judged_on_interfaces_that_are_not_up(db):
    from app.db.models import InterfaceStatusRecord

    def module(interface: str, rx: float, **extra: Any) -> TransceiverRecord:
        return TransceiverRecord(
            interface_name=interface, tx_power=-2.0, rx_power=rx,
            rx_power_low=-14.0, rx_power_high=0.5, **extra,
        )

    async with db() as s:
        spare = await add_device(s, "spare", "10.0.0.1")
        hot = await add_device(s, "hot", "10.0.0.2")
        live = await add_device(s, "live", "10.0.0.3")
        for device in (spare, hot, live):
            await put(s, device, "get_interface_status", [
                InterfaceStatusRecord(interface_name="TenGigabitEthernet1/1/1", link_status="up"),
                InterfaceStatusRecord(interface_name="TenGigabitEthernet1/1/2", link_status="down"),
            ])
        # 備用埠插著模組沒接光纖：收光很低，不算異常
        await put(s, spare, "get_gbic_details", [
            module("Te1/1/1", -3.0), module("Te1/1/2", -40.0, device_alarm="RX power low"),
        ])
        # 介面沒 up，但溫度超標：仍然要抓
        await put(s, hot, "get_gbic_details", [
            module("Te1/1/1", -3.0),
            module("Te1/1/2", -40.0, temperature=90.0, temperature_high=75.0),
        ])
        # 介面是 up 的，收光過低：不通過
        await put(s, live, "get_gbic_details", [module("Te1/1/1", -20.0)])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert state_of(report, "transceiver", "spare") is None
    state, reason = state_of(report, "transceiver", "hot")
    assert state == "fail" and "溫度 過高" in reason and "Rx" not in reason
    state, reason = state_of(report, "transceiver", "live")
    assert state == "fail" and "Rx 過低" in reason


async def ai_says(s, device, actual: str, verdict: str, reason: str) -> None:
    """替 AI 存下這台設備版本的判定。"""
    from app.db.models import Judgement

    checks = await version_check.check_versions(
        s, MID, {device.id: actual}, ai_enabled=True,
    )
    h = checks[device.id]["hash"]
    exists = await s.scalar(select(Judgement.id).where(Judgement.input_hash == h))
    if exists is None:
        s.add(Judgement(
            maintenance_id="", kind=version_check.KIND, input_hash=h,
            verdict=verdict, reason=reason, source="ai", model="m",
        ))
        await s.flush()


async def test_version_uses_the_standard_of_the_model(db):
    async with db() as s:
        good = await add_device(s, "good", "10.0.0.1")
        bad = await add_device(s, "bad", "10.0.0.2")
        other = await add_device(s, "other-model", "10.0.0.3", model="N9K")
        await put(s, good, "get_version", [VersionRecord(packages=["17.9.4"])])
        await put(s, bad, "get_version", [VersionRecord(packages=["17.6.5"])])
        await put(s, other, "get_version", [VersionRecord(packages=["10.3"])])
        await version_check.set_standards(s, MID, {"C9300": "17.9.4"})
        await s.commit()
        waiting = await acceptance.evaluate(s, MID)
        await ai_says(s, good, "17.9.4", version_check.MATCH, "相同")
        await ai_says(s, bad, "17.6.5", version_check.MISMATCH, "版本不同")
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    # 字面和標準一樣的不用等 AI；寫法不同的在 AI 回答前待判定
    assert waiting["checks"]["version"]["pass_count"] == 1
    assert state_of(waiting, "version", "bad")[0] == "pending"

    version = report["checks"]["version"]
    # 沒設標準的型號不列入驗收，但會出現在「還沒設定」裡
    assert (version["total_count"], version["pass_count"]) == (2, 1)
    assert report["setup"]["version"]["models_without_standard"] == ["N9K"]
    state, reason = state_of(report, "version", "bad")
    assert state == "fail"
    assert "17.6.5" in reason and "17.9.4" in reason


async def test_transceiver_out_of_its_own_range_fails_and_no_thresholds_is_pending(db):
    def module(interface: str, rx: float, **extra: Any) -> TransceiverRecord:
        return TransceiverRecord(interface_name=interface, rx_power=rx, tx_power=-2.0, **extra)

    async with db() as s:
        bad = await add_device(s, "bad", "10.0.0.1")
        unknown = await add_device(s, "unknown", "10.0.0.2")
        good = await add_device(s, "good", "10.0.0.3")
        await put(s, bad, "get_gbic_details", [
            module("Te1/1/1", -17.2, rx_power_low=-14.4, rx_power_high=0.5),
        ])
        await put(s, unknown, "get_gbic_details", [module("Te1/1/1", -3.0)])
        await put(s, good, "get_gbic_details", [
            module("Te1/1/1", -3.0, rx_power_low=-14.4, rx_power_high=0.5),
        ])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    state, reason = state_of(report, "transceiver", "bad")
    assert state == "fail" and "Te1/1/1" in reason and "-17.2" in reason
    assert state_of(report, "transceiver", "unknown")[0] == "pending"
    assert state_of(report, "transceiver", "good") is None  # 通過的不列在清單裡


async def test_error_counters_are_compared_with_the_first_collection(db):
    async with db() as s:
        grew = await add_device(s, "grew", "10.0.0.1")
        quiet = await add_device(s, "quiet", "10.0.0.2")
        # 維修前就有 CRC 的介面不算，之後增加才算
        await put(s, grew, "get_error_count", [errors("Gi1/0/1", crc=10), errors("Gi1/0/2")])
        await put(s, grew, "get_error_count", [errors("Gi1/0/1", crc=25), errors("Gi1/0/2")])
        # 中間漲過、最後一次沒再漲：還是和第一次比
        await put(s, grew, "get_error_count", [errors("Gi1/0/1", crc=25), errors("Gi1/0/2", inp=0)])
        await put(s, quiet, "get_error_count", [errors("Gi1/0/1", crc=10)])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    state, reason = state_of(report, "error_count", "grew")
    assert state == "fail" and reason == "Gi1/0/1：比第一次撈到時增加：錯誤數 +15"
    assert state_of(report, "error_count", "quiet") is None


# ── 忽略、Client、舊格式 ─────────────────────────────────────────


async def test_an_ignored_failure_counts_as_passed_but_stays_listed(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.0.1")
        await put(s, device, "get_fan", [FanRecord(fan_id="1", status="failed")])
        assert await acceptance.toggle_ignore(s, device, "fan") is True
        await s.commit()
        report = await acceptance.evaluate(s, MID)
        with pytest.raises(ValueError):
            await acceptance.toggle_ignore(s, device, "nonsense")

    fan = report["checks"]["fan"]
    assert (fan["pass_count"], fan["fail_count"], fan["ignored_count"]) == (1, 0, 1)
    assert fan["items"][0]["ignored"] is True


async def test_clients_have_their_own_pass_rate(db):
    async with db() as s:
        flags = [
            # 前四個現在都 Ping 得到
            ({}, True),                                             # 沒變
            ({"interface_name": True, "switch_hostname": True}, True),  # 只換位置：通過
            ({"vlan_id": True}, True),                              # 指標和基準不一樣：不通過
            ({"speed": True, "interface_name": True}, True),        # 不通過
            ({"_ever_ok": True}, False),                            # 以前通、現在不通：不通過
            ({"_ever_ok": False}, False),                           # 從來沒通過：待確認
        ]
        for index, (change, ping) in enumerate(flags):
            client = MaintenanceMacList(
                maintenance_id=MID, mac_address=f"00:00:00:00:00:{index:02x}",
                ip_address=f"10.1.0.{index}", tenant_group=TenantGroup.F18,
                detection_status=ClientDetectionStatus.DETECTED,
            )
            s.add(client)
            await s.flush()
            s.add(Case(
                maintenance_id=MID, client_id=client.id, mac_address=client.mac_address,
                status=CaseStatus.ASSIGNED, change_flags=change,
                last_ping_reachable=ping,
            ))
        await s.commit()
        clients = await acceptance.client_acceptance(s, MID)

    assert len(clients.pop("fail_sig")) == 12
    assert clients == {
        "total": 6, "ignored": 0, "ok": 1, "moved": 1, "fail": 3, "pending": 1,
        "pass_count": 2, "pass_rate": 33,
        "missing": 0, "uncertain": 0, "no_ip": 0, "ai": 0, "outside": 0, "blank": 0,
        "open": {"fail": 3, "pending": 1},
    }


async def test_dashboard_summary_carries_every_check(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.0.1")
        await put(s, device, "get_fan", [FanRecord(fan_id="1", status="failed")])
        await s.commit()
        summary = await acceptance.dashboard_summary(s, MID)

    assert list(summary["indicators"]) == [key for key, _ in acceptance.CHECKS]
    fan = summary["indicators"]["fan"]
    assert (fan["total_count"], fan["fail_count"], fan["status"]) == (1, 1, "error")
    assert {"clients", "setup", "devices", "overall"} <= set(summary)
    assert fan["summary"] == "0/1 通過，1 不通過"


async def test_results_that_used_the_ai_say_so(db):
    """使用者要看得出哪些結果有 AI 介入：版本由 AI 判定、光模組由 AI 解析。"""
    from app.db.models import AiParseJob, Judgement

    async with db() as s:
        plain = await add_device(s, "plain", "10.0.0.1")
        judged = await add_device(s, "judged", "10.0.0.2")
        parsed = await add_device(s, "parsed", "10.0.0.3")
        await put(s, plain, "get_version", [VersionRecord(packages=["17.9.4"])])
        await put(s, judged, "get_version", [VersionRecord(packages=["17.09.04a"])])
        await put(s, parsed, "get_version", [VersionRecord(packages=["17.9.4"])])
        batch_id = await put(s, parsed, "get_gbic_details", [TransceiverRecord(
            interface_name="Te1/1/1", tx_power=-2.0, rx_power=-3.0,
            rx_power_low=-14.0, rx_power_high=0.5,
        )])
        await put(s, plain, "get_gbic_details", [])
        await version_check.set_standards(s, MID, {"C9300": "17.9.4"})
        await s.commit()

        # 字面和標準一樣的是系統自己判的；寫法不同的才帶 AI 標記
        await ai_says(s, plain, "17.9.4", version_check.MATCH, "相同")
        await ai_says(s, judged, "17.09.04a", version_check.MATCH, "同一版")
        s.add(AiParseJob(
            maintenance_id=MID, device_id=parsed.id, identity_id=parsed.identity_id,
            storage_name="parsed", api_name="get_gbic_details", vendor="Cisco-IOS",
            raw_hash="h", raw="raw", reason="empty", status="done",
            saved_batch_id=batch_id, created_at=NOW,
        ))
        await s.commit()
        report = await acceptance.evaluate(s, MID)
        summary = await acceptance.dashboard_summary(s, MID)

    version, optics = report["checks"]["version"], report["checks"]["transceiver"]
    assert (version["pass_count"], version["ai_count"]) == (3, 1)
    assert optics["ai_count"] == 1
    assert report["checks"]["fan"]["ai_count"] == 0
    # 首頁卡片拿得到這個數字
    assert summary["indicators"]["version"]["ai_count"] == 1


# ── 看起來被換掉的舊設備 ─────────────────────────────────────────


async def _snapshot(s, when: datetime, where: dict[int, str | None]) -> None:
    """一次快照：client_id → 當時所在的交換器（None = 沒看到）。"""
    from app.db.models import ClientRecord
    from app.services.client_timeline import SNAPSHOT_MARK

    s.add(ClientRecord(maintenance_id=MID, collected_at=when, mac_address=SNAPSHOT_MARK))
    for client_id, switch in where.items():
        s.add(ClientRecord(
            maintenance_id=MID, collected_at=when, client_id=client_id,
            mac_address=f"00:00:00:00:00:{client_id:02X}", switch_hostname=switch,
            interface_name="GE1/0/1" if switch else None,
        ))


async def test_a_dead_switch_whose_clients_moved_is_suggested_for_removal(db):
    async with db() as s:
        old = await add_device(s, "old-1", "10.0.0.2")
        new = await add_device(s, "new-1", "10.0.0.3")
        broken = await add_device(s, "broken-1", "10.0.0.4")
        for d in (old, new, broken):
            d.current_serial = f"SN-{d.hostname}"
        old.is_reachable = False
        broken.is_reachable = False
        await _snapshot(s, datetime(2026, 1, 1, 8), {
            1: "old-1", 2: "old-1", 3: "old-1", 4: "broken-1", 5: "broken-1",
        })
        await _snapshot(s, datetime(2026, 1, 1, 9), {
            1: "new-1", 2: "new-1", 3: None,      # old-1 的 3 個 Client 有 2 個到了新設備
            4: None, 5: None,                      # broken-1 的 Client 全都不見了：是故障
        })
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert report["setup"]["replaced"] == [{
        "device_id": old.id, "hostname": "old-1", "ip": "10.0.0.2",
        "clients": 3, "moved": 2,
        "reason": "3 個客戶端中 2 個已在別台設備",
    }]
    # 只是提示：使用者確認之前照樣算不通過
    assert report["checks"]["ping"]["fail_count"] == 2


async def test_nothing_is_suggested_once_the_device_is_out_of_scope_or_back(db):
    async with db() as s:
        old = await add_device(s, "old-1", "10.0.0.2", in_acceptance=False)
        back = await add_device(s, "back-1", "10.0.0.5")
        for d in (old, back):
            d.current_serial = "SN"
        old.is_reachable = False
        back.is_reachable = True
        await _snapshot(s, datetime(2026, 1, 1, 8), {1: "old-1", 2: "back-1"})
        await _snapshot(s, datetime(2026, 1, 1, 9), {1: "new-1", 2: "new-1"})
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert report["setup"]["replaced"] == []


# ── 誰是 UPLINK：從 Gateway 推方向 ───────────────────────────────


async def chain(s) -> dict[str, Device]:
    """core（Gateway）─ dist ─ edge，edge 另外接一台 AP。"""
    d = {
        "core": await add_device(s, "core", "10.0.2.1", is_gateway=True),
        "dist": await add_device(s, "dist", "10.0.2.2"),
        "edge": await add_device(s, "edge", "10.0.2.3"),
    }
    await put(s, d["core"], "get_uplink_lldp", [neighbor("Te1/1/1", "dist")])
    await put(s, d["dist"], "get_uplink_lldp", [
        neighbor("Te1/1/1", "core"), neighbor("Te1/1/2", "edge"),
    ])
    await put(s, d["edge"], "get_uplink_lldp", [
        neighbor("Te1/1/1", "dist"), neighbor("Gi1/0/9", "ap-1"),
    ])
    return d


async def test_devices_with_no_way_to_a_gateway_are_listed_until_the_upstream_is_added(db):
    async with db() as s:
        d = await chain(s)
        d["core"].is_gateway = False
        await s.commit()
        none = await acceptance.evaluate(s, MID)

        d["core"].is_gateway = True
        lonely = await add_device(s, "lonely", "10.0.2.9")
        await put(s, lonely, "get_uplink_lldp", [neighbor("Gi1/0/1", "phone-7")])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    # 沒有 Gateway：每一台都不知道上游是誰
    assert none["setup"]["links"]["no_upstream"] == 3
    assert state_of(none, "uplink", "edge") == ("pending", "還沒指定 Router，無法判斷它的上游")
    # 有 Gateway：只剩連不到的那台
    assert report["setup"]["links"]["no_upstream"] == 1
    state, reason = state_of(report, "uplink", "lonely")
    assert state == "pending" and "上游設備加進設備清單" in reason


async def gateway_swap(s, *, moved: bool) -> dict[str, Device]:
    """兩台舊 Gateway 下線；edge-1、edge-2 原本接它們，維修後改接新的兩台。"""
    d = {
        "old-gw-1": await add_device(s, "old-gw-1", "10.0.6.1", is_gateway=True),
        "old-gw-2": await add_device(s, "old-gw-2", "10.0.6.2", is_gateway=True),
        "new-gw-1": await add_device(s, "new-gw-1", "10.0.6.11", is_gateway=True),
        "new-gw-2": await add_device(s, "new-gw-2", "10.0.6.12", is_gateway=True),
        "edge-1": await add_device(s, "edge-1", "10.0.6.51"),
        "edge-2": await add_device(s, "edge-2", "10.0.6.52"),
    }
    # 舊 Gateway 下線前最後一次回報的鄰居還留著
    for name in ("old-gw-1", "old-gw-2"):
        await put(s, d[name], "get_uplink_lldp", [
            neighbor("Te1/1/1", "edge-1"), neighbor("Te1/1/2", "edge-2"),
        ])
        d[name].is_reachable = False
    await put(s, d["edge-1"], "get_uplink_lldp", [
        neighbor("Te1/1/1", "new-gw-1"), neighbor("Te1/1/2", "new-gw-2"),
    ])
    await put(s, d["edge-2"], "get_uplink_lldp", (
        [neighbor("Te1/1/1", "new-gw-1"), neighbor("Te1/1/2", "new-gw-2")] if moved else []
    ))
    return d


async def test_a_dead_gateway_whose_neighbours_moved_to_another_gateway_is_suggested(db):
    async with db() as s:
        await gateway_swap(s, moved=True)
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    replaced = report["setup"]["replaced"]
    assert [r["hostname"] for r in replaced] == ["old-gw-1", "old-gw-2"]
    assert replaced[0]["reason"] == "原本接它的 2 台設備都改接到別台 Router"


async def test_a_dead_gateway_is_not_suggested_while_a_neighbour_has_not_moved(db):
    """edge-2 沒有接到任何 Gateway：比較像故障，不提示。"""
    async with db() as s:
        await gateway_swap(s, moved=False)
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert report["setup"]["replaced"] == []


async def test_a_dead_gateway_with_no_other_gateway_alive_is_not_suggested(db):
    async with db() as s:
        d = await gateway_swap(s, moved=True)
        for name in ("new-gw-1", "new-gw-2"):
            d[name].is_gateway = False
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert report["setup"]["replaced"] == []


# ── 電源 / 風扇 ──────────────────────────────────────────────────


async def test_empty_slots_are_not_counted_and_nothing_reported_is_pending(db):
    async with db() as s:
        single = await add_device(s, "single-psu", "10.0.7.1")
        silent = await add_device(s, "silent", "10.0.7.2")
        # 只插一顆電源：空槽、不提供狀態的零件都不算異常
        await put(s, single, "get_power", [
            PowerRecord(ps_id="1", status="normal"),
            PowerRecord(ps_id="2", status="absent"),
            PowerRecord(ps_id="3", status="unsupported"),
        ])
        await put(s, silent, "get_power", [PowerRecord(ps_id="1", status="absent")])
        await put(s, silent, "get_fan", [])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert state_of(report, "power", "single-psu") is None
    assert report["checks"]["power"]["pass_count"] == 1
    assert state_of(report, "power", "silent") == ("pending", "設備沒有回報任何電源")
    assert state_of(report, "fan", "silent") == ("pending", "設備沒有回報任何風扇")


async def test_a_power_supply_that_was_pulled_out_fails_against_the_first_collection(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.7.1")
        await put(s, device, "get_power", [
            PowerRecord(ps_id="1", status="normal"), PowerRecord(ps_id="2", status="normal"),
        ])
        await s.commit()
        first = await acceptance.evaluate(s, MID)

        # 第二顆被拔掉：變成空槽，剩下的那顆是正常的
        await put(s, device, "get_power", [
            PowerRecord(ps_id="1", status="normal"), PowerRecord(ps_id="2", status="absent"),
        ])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert first["checks"]["power"]["pass_count"] == 2
    assert state_of(report, "power", "sw-1") == (
        "fail", "數量：正常的電源第一次撈到時有 2 個，目前 1 個",
    )
    assert parts_of(report, "power", "sw-1") == {"1": "pass", "數量": "fail"}


async def test_a_replaced_device_starts_from_its_own_first_collection(db):
    """換成新設備（新序號）：以新的那台第一次撈到的數量為準。"""
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.7.1")
        await put(s, device, "get_fan", [
            FanRecord(fan_id="1", status="ok"), FanRecord(fan_id="2", status="ok"),
            FanRecord(fan_id="3", status="ok"),
        ])
        replacement = DeviceIdentity(
            device_id=device.id, serial_number="SN-NEW", is_current=True,
            first_seen_at=NOW, last_seen_at=NOW,
        )
        s.add(replacement)
        await s.flush()
        device.identity_id = replacement.id
        await put(s, device, "get_fan", [
            FanRecord(fan_id="1", status="ok"), FanRecord(fan_id="2", status="ok"),
        ])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert state_of(report, "fan", "sw-1") is None
    assert report["checks"]["fan"]["pass_count"] == 2


# ── 介面錯誤 ─────────────────────────────────────────────────────


async def test_a_clean_interface_that_starts_to_error_fails(db):
    """撈取時計數是 0 的介面不會存下來：基準裡找不到的介面要當成 0。"""
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.8.1")
        await put(s, device, "get_error_count", [])
        await put(s, device, "get_error_count", [errors("Gi1/0/1", crc=500)])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert state_of(report, "error_count", "sw-1") == (
        "fail", "Gi1/0/1：比第一次撈到時增加：錯誤數 +500",
    )


async def test_errors_after_a_reboot_reset_the_counters_still_fail(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.8.1")
        await put(s, device, "get_error_count", [errors("Gi1/0/1", crc=900)])
        await put(s, device, "get_error_count", [errors("Gi1/0/1", crc=300)])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    # 300 比基準 900 小：計數歸零過，歸零後累積的 300 都是新增
    assert state_of(report, "error_count", "sw-1") == (
        "fail", "Gi1/0/1：比第一次撈到時增加：錯誤數 +300",
    )


async def test_starting_over_makes_the_current_counters_the_new_baseline(db):
    async with db() as s:
        worked = await add_device(s, "worked-on", "10.0.8.1")
        other = await add_device(s, "other", "10.0.8.2")
        for device in (worked, other):
            await put(s, device, "get_error_count", [])
            await put(s, device, "get_error_count", [errors("Gi1/0/1", crc=40)])
        await s.commit()

        # 只對施工過的那台重新起算
        assert await acceptance.reset_error_baseline(s, MID, [worked.id], "pm") == 1
        await s.commit()
        after_reset = await acceptance.evaluate(s, MID)

        # 之後又增加了
        await put(s, worked, "get_error_count", [errors("Gi1/0/1", crc=47)])
        await s.commit()
        later = await acceptance.evaluate(s, MID)

        # 全部重新起算
        assert await acceptance.reset_error_baseline(s, MID, None, "pm") == 2
        await s.commit()
        cleared = await acceptance.evaluate(s, MID)

    assert state_of(after_reset, "error_count", "worked-on") is None
    assert state_of(after_reset, "error_count", "other")[0] == "fail"
    state, reason = state_of(later, "error_count", "worked-on")
    assert state == "fail"
    assert reason.startswith("Gi1/0/1：比重新起算時（") and reason.endswith("增加：錯誤數 +7")
    assert cleared["checks"]["error_count"]["pass_count"] == 2


async def test_a_replaced_device_ignores_the_old_devices_restart_point(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.8.1")
        await put(s, device, "get_error_count", [errors("Gi1/0/1", crc=1000)])
        await acceptance.reset_error_baseline(s, MID, None, "pm")
        # 換成新設備：舊設備的基準（1000）不能拿來比
        replacement = DeviceIdentity(
            device_id=device.id, serial_number="SN-NEW", is_current=True,
            first_seen_at=NOW, last_seen_at=NOW,
        )
        s.add(replacement)
        await s.flush()
        device.identity_id = replacement.id
        await put(s, device, "get_error_count", [])
        await put(s, device, "get_error_count", [errors("Gi1/0/1", crc=5)])
        await s.commit()
        report = await acceptance.evaluate(s, MID)

    assert state_of(report, "error_count", "sw-1") == (
        "fail", "Gi1/0/1：比第一次撈到時增加：錯誤數 +5",
    )


async def test_clients_are_judged_by_the_ping_result_of_this_moment(db):
    cases = [
        ({"_ever_ok": True}, False),                  # 撈完之後才不通：不通過
        ({"ping_reachable": True}, True),             # 撈的時候不通，現在通了：通過
        ({"_ping_was_down": True}, False),            # 一開始就不通：待確認
        ({"missing": True, "_ever_ok": True}, False),  # 不通又消失：不通過，只算一個
        ({}, None),                                   # 沒有 Ping 結果、沒通過過：待確認
        ({"_ever_ok": True}, None),                   # 以前通、現在沒有結果：不通過
        ({"vlan_id": True, "_ever_ok": True}, True),  # 現在通、指標和基準不一樣：不通過
    ]
    async with db() as s:
        for index, (flags, ping) in enumerate(cases):
            client = MaintenanceMacList(
                maintenance_id=MID, mac_address=f"00:00:00:00:01:{index:02x}",
                ip_address=f"10.1.1.{index}", tenant_group=TenantGroup.F18,
                detection_status=ClientDetectionStatus.DETECTED,
            )
            s.add(client)
            await s.flush()
            s.add(Case(
                maintenance_id=MID, client_id=client.id, mac_address=client.mac_address,
                status=CaseStatus.ASSIGNED, change_flags=flags, last_ping_reachable=ping,
            ))
        await s.commit()
        clients = await acceptance.client_acceptance(s, MID)

    assert (clients["fail"], clients["ok"], clients["pending"]) == (4, 1, 2)
    assert "fail_by" not in clients
    assert clients["missing"] == 1


async def test_location_problems_are_counted_for_show_but_do_not_fail_a_client(db):
    """消失、不在這批設備底下、這次沒看到、位置不確定：Ping 得到就通過，數字照樣報。"""
    cases = [
        {"missing": True},
        {"outside": True},
        {"_unseen": True},
        {"_uncertain": True},
        {"_not_collected": ["mac"]},
        {"missing": True, "switch_hostname": True},   # 又換了位置：通過（已換位置）
    ]
    async with db() as s:
        for index, flags in enumerate(cases):
            client = MaintenanceMacList(
                maintenance_id=MID, mac_address=f"00:00:00:00:03:{index:02x}",
                ip_address=f"10.1.3.{index}", tenant_group=TenantGroup.F18,
                detection_status=ClientDetectionStatus.DETECTED,
            )
            s.add(client)
            await s.flush()
            s.add(Case(
                maintenance_id=MID, client_id=client.id, mac_address=client.mac_address,
                status=CaseStatus.ASSIGNED, change_flags={**flags, "_ever_ok": True},
                last_ping_reachable=True,
            ))
        await s.commit()
        clients = await acceptance.client_acceptance(s, MID)

    assert (clients["ok"], clients["moved"], clients["pending"], clients["fail"]) == (5, 1, 0, 0)
    assert (clients["missing"], clients["outside"]) == (2, 1)
    assert (clients["pass_rate"], clients["fail_sig"]) == (100, "")


async def test_skipped_clients_are_left_out_of_client_acceptance(db):
    """略過的不算在客戶端驗收裡：通過率只看沒略過的。"""
    cases = [
        ({}, True, CaseStatus.ASSIGNED),
        ({}, True, CaseStatus.IGNORED),                      # 略過、通過
        ({"interface_name": True}, True, CaseStatus.IGNORED),  # 略過、只換位置
        ({"vlan_id": True}, True, CaseStatus.IGNORED),       # 略過、不通過（指標和基準不一樣）
        ({}, False, CaseStatus.IGNORED),                     # 略過、待確認（從未通）
        ({"_ever_ok": True}, False, CaseStatus.IGNORED),     # 略過、不通過
    ]
    async with db() as s:
        for index, (flags, ping, status) in enumerate(cases):
            client = MaintenanceMacList(
                maintenance_id=MID, mac_address=f"00:00:00:00:02:{index:02x}",
                ip_address=f"10.1.2.{index}", tenant_group=TenantGroup.F18,
                detection_status=ClientDetectionStatus.DETECTED,
            )
            s.add(client)
            await s.flush()
            s.add(Case(
                maintenance_id=MID, client_id=client.id, mac_address=client.mac_address,
                status=status, change_flags=flags, last_ping_reachable=ping,
            ))
        await s.commit()
        clients = await acceptance.client_acceptance(s, MID)
        # 有問題的全都略過了：只剩一個通過的
        assert (clients["open"], clients["fail_sig"]) == ({"fail": 0, "pending": 0}, "")
        assert (clients["total"], clients["ignored"], clients["ok"]) == (1, 5, 1)
        assert (clients["fail"], clients["pending"], clients["pass_rate"]) == (0, 0, 100)

        # 取消略過：全部算回來
        for case in (await s.execute(select(Case))).scalars():
            case.status = CaseStatus.ASSIGNED
        await s.commit()
        again = await acceptance.client_acceptance(s, MID)
        everyone = again["fail_sig"]
        assert again["open"] == {"fail": 2, "pending": 1}

    assert (again["total"], again["ignored"], again["ok"], again["moved"]) == (6, 0, 2, 1)
    assert "fail_by" not in again
    assert (again["pass_count"], again["pass_rate"], again["fail"], again["pending"]) == (3, 50, 2, 1)
    assert len(everyone) == 12


async def test_a_passing_version_says_what_was_compared_and_whether_a_person_decided(db):
    async with db() as s:
        device = await add_device(s, "sw-1", "10.0.0.1")
        await healthy(s, device)
        await version_check.set_standards(s, MID, {"C9300": "17.9.4"})
        await ai_says(s, device, "17.9.4", version_check.MATCH, "相同")
        await s.commit()
        by_system = (await acceptance.evaluate(s, MID))["checks"]["version"]["passed"][0]

        await version_check.set_override(
            s, MID, model=device.model, standard="17.9.4", actual="17.9.4",
            verdict=version_check.MISMATCH, note=None, user="pm",
        )
        await s.commit()
        by_person = (await acceptance.evaluate(s, MID))["checks"]["version"]["items"][0]

    assert (by_system["detail"], by_system["manual"]) == ("目前 17.9.4，標準 17.9.4", False)
    assert (by_person["state"], by_person["manual"]) == ("fail", True)


# ── 細項：略過一個介面，不影響同一台的其他介面 ──────────────────


async def _two_bad_modules(s) -> Device:
    device = await add_device(s, "sw-1", "10.0.0.1")
    await put(s, device, "get_gbic_details", [
        TransceiverRecord(interface_name=name, tx_power=-2.0, rx_power=rx,
                          rx_power_low=-14.0, rx_power_high=0.5)
        for name, rx in (("Te1/1/1", -20.0), ("Te1/1/2", -21.0), ("Te1/1/3", -3.0))
    ])
    await s.commit()
    return device


async def _ignore(s, report: dict, wanted: list[tuple[int, str]], ignored: bool) -> int:
    check = report["checks"]["transceiver"]
    everything = [*check["items"], *check["passed"]]
    targets = [u for u in everything if (u["device_id"], u["part"]) in wanted]
    changed = await acceptance.set_ignored(s, MID, "transceiver", targets, ignored, everything)
    await s.commit()
    return changed


async def test_one_port_can_be_skipped_without_skipping_the_whole_device(db):
    async with db() as s:
        device = await _two_bad_modules(s)
        report = await acceptance.evaluate(s, MID)
        assert await _ignore(s, report, [(device.id, "Te1/1/1")], True) == 1
        # 再按一次不會重複
        assert await _ignore(s, report, [(device.id, "Te1/1/1")], True) == 0
        skipped = await acceptance.evaluate(s, MID)
        assert await _ignore(s, skipped, [(device.id, "Te1/1/1")], False) == 1
        back = await acceptance.evaluate(s, MID)

    check = skipped["checks"]["transceiver"]
    assert (check["total_count"], check["fail_count"], check["ignored_count"]) == (3, 1, 1)
    assert {u["part"]: u["ignored"] for u in check["items"]} == {"Te1/1/1": True, "Te1/1/2": False}
    # 另一個介面照樣不通過
    assert state_of(skipped, "transceiver", "sw-1") == ("fail", "Te1/1/2：Rx 過低（-21，下限 -14）")
    assert back["checks"]["transceiver"]["fail_count"] == 2


async def test_taking_one_port_back_from_a_whole_device_skip_keeps_the_others_skipped(db):
    """以前只能整台略過：取消其中一個介面時，其他介面維持略過。"""
    async with db() as s:
        device = await _two_bad_modules(s)
        device.ignored_checks = ["transceiver"]
        await s.commit()
        whole = await acceptance.evaluate(s, MID)
        assert await _ignore(s, whole, [(device.id, "Te1/1/2")], False) == 1
        report = await acceptance.evaluate(s, MID)
        await s.refresh(device)

    assert whole["checks"]["transceiver"]["ignored_count"] == 2
    assert {u["part"]: u["ignored"] for u in report["checks"]["transceiver"]["items"]} == {
        "Te1/1/1": True, "Te1/1/2": False,
    }
    assert device.ignored_checks == ["transceiver:Te1/1/1"]


async def test_details_can_be_searched_by_port_or_reason(db):
    async with db() as s:
        await _two_bad_modules(s)
        report = await acceptance.evaluate(s, MID)

    check = report["checks"]["transceiver"]
    tab, counts, units = acceptance.select_units(check)
    assert (tab, counts) == ("fail", {"fail": 2, "pending": 0, "passed": 1, "skipped": 0, "all": 3})
    assert [u["part"] for u in units] == ["Te1/1/1", "Te1/1/2"]
    assert [u["part"] for u in acceptance.select_units(check, "all", "1/1/3")[2]] == ["Te1/1/3"]
    assert acceptance.select_units(check, "all", "rx 過低")[1]["all"] == 2


# ── 細項：關注的固定排在最上面 ──────────────────────────────────


async def test_a_tracked_port_is_pinned_to_the_top_without_changing_any_verdict(db):
    async with db() as s:
        device = await _two_bad_modules(s)
        before = await acceptance.evaluate(s, MID)
        last = [{"device_id": device.id, "part": "Te1/1/3"}, {"device_id": device.id, "part": "Te1/1/2"}]
        assert await acceptance.set_tracked(s, MID, "transceiver", last, True) == 2
        assert await acceptance.set_tracked(s, MID, "transceiver", last, True) == 0
        await s.commit()
        pinned = await acceptance.evaluate(s, MID)
        assert await acceptance.set_tracked(s, MID, "transceiver", last, False) == 2
        await s.commit()
        back = await acceptance.evaluate(s, MID)

    order = lambda r, tab: [  # noqa: E731
        (u["part"], u["tracked"])
        for u in acceptance.select_units(r["checks"]["transceiver"], tab)[2]
    ]
    assert order(before, "all") == [("Te1/1/1", False), ("Te1/1/2", False), ("Te1/1/3", False)]
    # 關注的在最上面：不通過的、通過的都一樣
    assert order(pinned, "all") == [("Te1/1/2", True), ("Te1/1/3", True), ("Te1/1/1", False)]
    assert order(pinned, "fail") == [("Te1/1/2", True), ("Te1/1/1", False)]
    assert order(back, "all") == order(before, "all")
    # 判定和數字都不變
    same = lambda r: {  # noqa: E731
        k: v for k, v in r["checks"]["transceiver"].items() if k.endswith("_count")
    }
    assert same(pinned) == same(before)
    with pytest.raises(ValueError):
        await acceptance.set_tracked(None, MID, "nothing", last, True)
