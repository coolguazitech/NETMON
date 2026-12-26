"""Unit tests for SNMP device identity probing (app.snmp.identity)."""
from __future__ import annotations

from typing import Any

import pytest

from app.core.enums import DeviceType
from app.core.identity import detect_device_type, normalize_serial
from app.snmp import mock_data
from app.snmp.engine import SnmpError, SnmpTarget, SnmpTimeoutError
from app.snmp.identity import pick_primary_entity, probe_identity
from app.snmp.mock_engine import MockSnmpEngine
from app.snmp.oid_maps import (
    ENT_PHYSICAL_CLASS,
    ENT_PHYSICAL_MODEL_NAME,
    ENT_PHYSICAL_SERIAL_NUM,
    SYS_DESCR,
    SYS_NAME,
    SYS_OBJECT_ID,
)

TARGET = SnmpTarget(ip="10.0.0.1", community="public")


class FakeEngine:
    """Minimal engine: canned GET values and per-prefix WALK rows."""

    def __init__(
        self,
        system: dict[str, str] | Exception,
        walks: dict[str, list[tuple[str, str]] | Exception] | None = None,
    ) -> None:
        self._system = system
        self._walks = walks or {}
        self.walked: list[str] = []

    async def get(self, target: Any, *oids: str) -> dict[str, str]:
        if isinstance(self._system, Exception):
            raise self._system
        return {oid: self._system[oid] for oid in oids if oid in self._system}

    async def walk(self, target: Any, prefix: str, **_: Any) -> list[tuple[str, str]]:
        self.walked.append(prefix)
        rows = self._walks.get(prefix, [])
        if isinstance(rows, Exception):
            raise rows
        return rows


HPE_SYSTEM = {
    SYS_NAME: "SW-EDGE-01",
    SYS_DESCR: "HPE Comware Platform Software, Software Version 7.1.070",
    SYS_OBJECT_ID: "1.3.6.1.4.1.25506.11.1.136",
}


# ── normalize_serial ─────────────────────────────────────────────


@pytest.mark.parametrize("raw, expected", [
    ("FDO1234A5BC", "FDO1234A5BC"),
    ('  "cn12345678" ', "CN12345678"),
    ("", None),
    ("   ", None),
    ("N/A", None),
    ("unknown", None),
    ("0", None),
    (None, None),
])
def test_normalize_serial(raw: Any, expected: str | None) -> None:
    assert normalize_serial(raw) == expected


# ── detect_device_type ───────────────────────────────────────────


@pytest.mark.parametrize("descr, oid, expected", [
    ("HPE Comware Platform Software", "1.3.6.1.4.1.25506.11.1.136", DeviceType.HPE),
    ("Cisco IOS Software, C3750E Software", "1.3.6.1.4.1.9.1.2066", DeviceType.CISCO_IOS),
    ("Cisco IOS XE Software, Version 17.09.04a", "", DeviceType.CISCO_IOS),
    ("Cisco NX-OS(tm) n9000, Software", "1.3.6.1.4.1.9.12.3.1.3.1", DeviceType.CISCO_NXOS),
    ("Cisco Nexus Operating System (NX-OS) Software", None, DeviceType.CISCO_NXOS),
    # sysDescr 沒有線索 → 靠企業 OID
    ("Switch", "1.3.6.1.4.1.25506.1.2", DeviceType.HPE),
    ("Switch", ".1.3.6.1.4.1.9.1.1", DeviceType.CISCO_IOS),
    # 企業編號 90 不可被當成 Cisco 的 9
    ("Switch", "1.3.6.1.4.1.90.1.1", None),
    ("", "", None),
    (None, None, None),
])
def test_detect_device_type(
    descr: str | None, oid: str | None, expected: DeviceType | None,
) -> None:
    assert detect_device_type(descr, oid) == expected


def test_nxos_wins_over_cisco_enterprise_oid() -> None:
    """IOS 與 NX-OS 共用企業編號 9，必須由 sysDescr 分辨。"""
    assert detect_device_type(
        "Cisco NX-OS(tm) n9000", "1.3.6.1.4.1.9.1.2066",
    ) == DeviceType.CISCO_NXOS


# ── pick_primary_entity ──────────────────────────────────────────


def test_pick_prefers_chassis_over_lower_index_module() -> None:
    serial, model = pick_primary_entity(
        classes={1: "9", 5: "3"},
        serials={1: "MODULE1", 5: "CHASSIS5"},
        models={1: "mod", 5: "chassis-model"},
    )
    assert (serial, model) == ("CHASSIS5", "chassis-model")


def test_pick_lowest_index_chassis_for_stack() -> None:
    """堆疊有多個機箱序號：固定取 index 最小者，結果才穩定。"""
    serial, _ = pick_primary_entity(
        classes={20: "3", 10: "3", 30: "3"},
        serials={20: "MEMBER2", 10: "MEMBER1", 30: "MEMBER3"},
        models={},
    )
    assert serial == "MEMBER1"


def test_pick_skips_chassis_with_placeholder_serial() -> None:
    serial, _ = pick_primary_entity(
        classes={1: "3", 2: "9"},
        serials={1: "N/A", 2: "MOD2"},
        models={},
    )
    assert serial == "MOD2"


def test_pick_falls_back_to_any_valid_serial() -> None:
    serial, _ = pick_primary_entity(
        classes={7: "7"}, serials={7: "FAN7"}, models={},
    )
    assert serial == "FAN7"


def test_pick_returns_none_when_no_valid_serial() -> None:
    assert pick_primary_entity({1: "3"}, {1: ""}, {1: "x"}) == (None, None)
    assert pick_primary_entity({}, {}, {}) == (None, None)


# ── probe_identity ───────────────────────────────────────────────


async def test_probe_returns_full_identity() -> None:
    engine = FakeEngine(HPE_SYSTEM, {
        ENT_PHYSICAL_SERIAL_NUM: [
            (f"{ENT_PHYSICAL_SERIAL_NUM}.1", ""),
            (f"{ENT_PHYSICAL_SERIAL_NUM}.2", "cn12345678"),
        ],
        ENT_PHYSICAL_CLASS: [
            (f"{ENT_PHYSICAL_CLASS}.1", "7"),
            (f"{ENT_PHYSICAL_CLASS}.2", "3"),
        ],
        ENT_PHYSICAL_MODEL_NAME: [
            (f"{ENT_PHYSICAL_MODEL_NAME}.2", "FF 5710"),
        ],
    })

    identity = await probe_identity(TARGET, engine)

    assert identity.serial_number == "CN12345678"
    assert identity.hostname == "SW-EDGE-01"
    assert identity.vendor == DeviceType.HPE
    assert identity.model == "FF 5710"


async def test_probe_unreachable_device_raises() -> None:
    """system 群組都沒回應 → 視為不可達，交給呼叫端改走 API。"""
    engine = FakeEngine(SnmpTimeoutError("no response"))
    with pytest.raises(SnmpTimeoutError):
        await probe_identity(TARGET, engine)


@pytest.mark.parametrize("error", [
    SnmpTimeoutError("walk timeout"),
    SnmpError("noSuchName"),
])
async def test_probe_tolerates_entity_mib_failure(error: Exception) -> None:
    """ENTITY-MIB 取不到不算失敗：仍回傳 hostname 與廠牌，序號為 None。"""
    engine = FakeEngine(HPE_SYSTEM, {ENT_PHYSICAL_SERIAL_NUM: error})

    identity = await probe_identity(TARGET, engine)

    assert identity.serial_number is None
    assert identity.hostname == "SW-EDGE-01"
    assert identity.vendor == DeviceType.HPE


async def test_probe_skips_extra_walks_when_no_serial_rows() -> None:
    """序號表是空的就不必再走另外兩張表。"""
    engine = FakeEngine(HPE_SYSTEM, {ENT_PHYSICAL_SERIAL_NUM: []})

    identity = await probe_identity(TARGET, engine)

    assert identity.serial_number is None
    assert engine.walked == [ENT_PHYSICAL_SERIAL_NUM]


async def test_probe_blank_sysname_becomes_none() -> None:
    engine = FakeEngine({**HPE_SYSTEM, SYS_NAME: "   "})
    identity = await probe_identity(TARGET, engine)
    assert identity.hostname is None


# ── against the mock engine ──────────────────────────────────────


@pytest.fixture
def mock_engine() -> MockSnmpEngine:
    return MockSnmpEngine(latency=0)


@pytest.fixture(autouse=True)
def _reset_serial_overrides() -> Any:
    yield
    mock_data._serial_overrides.clear()


async def test_mock_device_identity_is_stable(mock_engine: MockSnmpEngine) -> None:
    first = await probe_identity(TARGET, mock_engine)
    second = await probe_identity(TARGET, mock_engine)

    assert first.serial_number
    assert first.hostname
    assert first.vendor is not None
    assert first.model
    assert first == second


async def test_mock_devices_have_distinct_serials(mock_engine: MockSnmpEngine) -> None:
    serials = set()
    for i in range(1, 21):
        target = SnmpTarget(ip=f"10.0.0.{i}", community="public")
        serials.add((await probe_identity(target, mock_engine)).serial_number)
    assert len(serials) == 20


async def test_mock_serial_override_simulates_replacement(
    mock_engine: MockSnmpEngine,
) -> None:
    before = await probe_identity(TARGET, mock_engine)

    mock_data.set_mock_serial(TARGET.ip, "NEWSERIAL01")
    after = await probe_identity(TARGET, mock_engine)
    assert after.serial_number == "NEWSERIAL01"
    assert after.hostname == before.hostname  # 一換一：只有序號變

    mock_data.set_mock_serial(TARGET.ip, None)
    restored = await probe_identity(TARGET, mock_engine)
    assert restored.serial_number == before.serial_number


async def test_mock_vendor_matches_collector_vendor(mock_engine: MockSnmpEngine) -> None:
    """探測到的廠牌要跟 mock 對同一個 IP 產生資料時用的廠牌一致。"""
    expected = {
        "hpe": DeviceType.HPE,
        "ios": DeviceType.CISCO_IOS,
        "nxos": DeviceType.CISCO_NXOS,
    }
    for i in range(1, 21):
        ip = f"10.0.0.{i}"
        identity = await probe_identity(
            SnmpTarget(ip=ip, community="public"), mock_engine,
        )
        assert identity.vendor == expected[mock_data._get_vendor(ip)]
