"""ARP table: collected from gateways only, by SNMP, by the API parser, or by the AI."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from app.core.enums import DeviceType, TenantGroup
from app.parsers.plugins.get_arp_table_parser import (
    GetArpTableHpeParser,
    GetArpTableIosParser,
    GetArpTableNxosParser,
    parse_arp,
)
from app.services import ai_parse
from app.services.device_collection import (
    CLIENT_ITEMS,
    CollectTarget,
    items_for_target,
    method_order,
)
from app.snmp.collectors.arp_table import ArpTableCollector, mac_from_snmp
from app.snmp.engine import SnmpTarget
from app.snmp.oid_maps import IP_NET_TO_MEDIA_PHYS_ADDRESS as ARP

HPE = """  Type: S-Static   D-Dynamic   O-Openflow   R-Rule   M-Multiport  I-Invalid
IP address      MAC address    VLAN/VSI name Interface                Aging Type
10.1.100.10     000c-2900-000a 100           BAGG201                  1187  D
10.1.100.30     000c-2900-000c 100           GE1/0/3                  12    D
10.1.100.99     Incomplete     100           --                       --    I
"""
IOS = """Protocol  Address          Age (min)  Hardware Addr   Type   Interface
Internet  10.1.100.10             5   000c.2900.000a  ARPA   Vlan100
Internet  10.1.100.1              -   00e0.fc00.0001  ARPA   Vlan100
Internet  10.1.100.99             0   Incomplete      ARPA
"""
NXOS = """IP ARP Table for context default
Total number of entries: 2
Address         Age       MAC Address     Interface       Flags
10.1.100.10     00:05:12  000c.2900.000a  Vlan100
10.1.100.30     00:17:44  000c.2900.000c  Vlan100
"""


def _target(*, gateway: bool) -> CollectTarget:
    return CollectTarget(
        device_id=1, identity_id=1, ip="10.0.0.1", storage_name="CORE", hostname="CORE",
        vendor=DeviceType.HPE, access="snmp", tenant_group=TenantGroup.F18,
        maintenance_id="M1", is_gateway=gateway,
    )


def test_only_gateways_are_asked_for_their_arp_table() -> None:
    assert "get_arp_table" in CLIENT_ITEMS  # 跟 MAC 表一樣每 20 分鐘撈
    assert "get_arp_table" in items_for_target(_target(gateway=True), CLIENT_ITEMS)
    others = items_for_target(_target(gateway=False), CLIENT_ITEMS)
    assert "get_arp_table" not in others
    assert "get_mac_table" in others
    assert method_order("get_arp_table", "snmp") == ["snmp"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (HPE, [("10.1.100.10", "00:0C:29:00:00:0A", "BAGG201"),
               ("10.1.100.30", "00:0C:29:00:00:0C", "GE1/0/3")]),
        (IOS, [("10.1.100.10", "00:0C:29:00:00:0A", "Vlan100"),
               ("10.1.100.1", "00:E0:FC:00:00:01", "Vlan100")]),
        (NXOS, [("10.1.100.10", "00:0C:29:00:00:0A", "Vlan100"),
                ("10.1.100.30", "00:0C:29:00:00:0C", "Vlan100")]),
        ("", []),
        ("% Unrecognized command", []),
    ],
)
def test_one_reading_covers_all_three_vendors(raw: str, expected: list) -> None:
    assert [
        (i.ip_address, i.mac_address, i.interface_name) for i in parse_arp(raw)
    ] == expected


def test_every_vendor_has_a_parser() -> None:
    parsers = {
        p.device_type: p
        for p in (GetArpTableHpeParser(), GetArpTableIosParser(), GetArpTableNxosParser())
    }
    assert set(parsers) == {DeviceType.HPE, DeviceType.CISCO_IOS, DeviceType.CISCO_NXOS}
    for parser in parsers.values():
        assert parser.command == "get_arp_table"  # 採集流程用這個名稱找解析器
        assert len(parser.parse(HPE)) == 2


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("00 0C 29 00 00 0A", "00:0C:29:00:00:0A"),
        ("0x000c2900000a", "00:0C:29:00:00:0A"),
        ("00:0c:29:00:00:0a", "00:0C:29:00:00:0A"),
        ('"abcdef"', "61:62:63:64:65:66"),  # 六個 byte 剛好都是可印字元
        ("00 00 00 00 00 00", None),
        ("", None),
        ("not a mac", None),
    ],
)
def test_mac_values_as_snmp_prints_them(value: str, expected: str | None) -> None:
    assert mac_from_snmp(value) == expected


async def test_snmp_arp_walk_becomes_ip_mac_interface() -> None:
    engine = AsyncMock()
    engine.walk = AsyncMock(return_value=[
        (f"{ARP}.100.10.1.100.10", "00 0C 29 00 00 0A"),
        (f"{ARP}.999.10.1.100.30", "0x000c2900000c"),   # 不認得的 ifIndex
        (f"{ARP}.100.10.1.100.99", ""),                 # 還沒解析完成
        (f"{ARP}.bad", "00 0C 29 00 00 0B"),
    ])
    cache = AsyncMock()
    cache.get_ifindex_map = AsyncMock(return_value={100: "Vlan100"})

    _, items = await ArpTableCollector().collect(
        SnmpTarget(ip="10.0.0.1", community="c", port=161, timeout=1.0, retries=0),
        DeviceType.HPE, cache, engine,
    )
    assert [(i.ip_address, i.mac_address, i.interface_name) for i in items] == [
        ("10.1.100.10", "00:0C:29:00:00:0A", "Vlan100"),
        ("10.1.100.30", "00:0C:29:00:00:0C", None),
    ]


def test_ai_answers_for_arp_must_be_found_in_the_raw_output() -> None:
    """格式變到解析器讀不出來時由 AI 接手；它給的 IP 和 MAC 都要在原文裡。"""
    raw = "arp entry: host=10.1.100.10 hw=000c-2900-000a via=Vlan100\n" * 2
    kept, dropped = ai_parse.validate_answer("get_arp_table", raw, [
        {"ip_address": "10.1.100.10", "mac_address": "000c-2900-000a",
         "interface_name": "Vlan100"},
        {"ip_address": "10.1.100.1", "mac_address": "000c-2900-000a"},      # IP 是原文的一部分而已
        {"ip_address": "10.1.100.10", "mac_address": "000c-2900-00ff"},     # 編出來的 MAC
        {"ip_address": "10.1.100.10", "mac_address": "000c-2900-000a",
         "interface_name": "GE9/9/9"},                                       # 編出來的介面
        {"ip_address": "10.1.100.10", "mac_address": "garbage"},
    ])
    assert [(i.ip_address, i.mac_address) for i in kept] == [
        ("10.1.100.10", "00:0C:29:00:00:0A"),
    ]
    assert dropped == 4
    assert "ARP" in ai_parse.build_prompt("get_arp_table", "HPE", raw)
