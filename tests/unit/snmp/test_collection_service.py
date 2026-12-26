"""Tests for the SNMP collector map."""
from __future__ import annotations

import sys
from types import ModuleType
from unittest.mock import MagicMock

# ---------------------------------------------------------------------------
# Stub out pysnmp before importing any app.snmp modules, because the real
# pysnmp-lextudio may not be installed in the test environment.
# (Same approach as test_session_cache.py)
# ---------------------------------------------------------------------------
_pysnmp_stub = ModuleType("pysnmp")
_hlapi_stub = ModuleType("pysnmp.hlapi")
_asyncio_stub = ModuleType("pysnmp.hlapi.asyncio")

for _attr in (
    "CommunityData",
    "ContextData",
    "ObjectIdentity",
    "ObjectType",
    "UdpTransportTarget",
    "bulkCmd",
    "getCmd",
):
    setattr(_asyncio_stub, _attr, MagicMock())
_asyncio_stub.SnmpEngine = MagicMock()  # aliased as PySnmpEngine

for _mod_name, _mod in (
    ("pysnmp", _pysnmp_stub),
    ("pysnmp.hlapi", _hlapi_stub),
    ("pysnmp.hlapi.asyncio", _asyncio_stub),
):
    sys.modules.setdefault(_mod_name, _mod)

from app.snmp.collection_service import _build_collector_map  # noqa: E402


# =========================================================================
# 7. _build_collector_map has exactly the 10 expected API names
# =========================================================================


def test_collector_map_has_all_11_apis():
    """_build_collector_map() must return exactly 11 known SNMP API collectors."""
    collector_map = _build_collector_map()

    expected_keys = {
        "get_fan",
        "get_power",
        "get_version",
        "get_gbic_details",
        "get_error_count",
        "get_channel_group",
        "get_uplink_lldp",
        "get_uplink_cdp",
        "get_mac_table",
        "get_arp_table",
        "get_interface_status",
    }

    assert set(collector_map.keys()) == expected_keys
    assert len(collector_map) == 11


def test_cisco_version_from_sysdescr_has_no_trailing_punctuation():
    """sysDescr 寫作 "Version 15.2(7)E2, RELEASE SOFTWARE" — 逗號不是版本的一部分。

    版本現在會在 API 失敗時改用 SNMP 取得，帶著逗號會讓同版本的設備
    在總覽頁上看起來不一樣。
    """
    from app.core.enums import DeviceType
    from app.snmp.collectors.version import _parse_version

    ios = "Cisco IOS Software, C3750E Software, Version 15.2(7)E2, RELEASE SOFTWARE (fc3)"
    nxos = "Cisco NX-OS(tm) nxos.9.3.8.bin, Software (nxos), Version 9.3(8), RELEASE SOFTWARE"
    assert _parse_version(ios, DeviceType.CISCO_IOS) == "15.2(7)E2"
    assert _parse_version(nxos, DeviceType.CISCO_NXOS) == "9.3(8)"
