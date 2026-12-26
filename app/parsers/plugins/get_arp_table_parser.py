"""Parser for 'get_arp_table' — the ARP table of a gateway device.

=== ParsedData Model (DO NOT REMOVE) ===
class ArpData(ParsedData):
    ip_address: str                          # IPv4
    mac_address: str                         # auto-normalized → AA:BB:CC:DD:EE:FF
    interface_name: str | None               # 學到這筆的介面（有就填）
=== End ParsedData Model ===

=== Real CLI Command ===
HPE:   display arp
IOS:   show ip arp
NX-OS: show ip arp
=== End Real CLI Command ===

三個廠牌的輸出都是「一行一筆，裡面有一個 IP 和一個 MAC」，所以共用同一套讀法：

    HPE    10.1.1.5   000c-29aa-bb01  100   GE1/0/1    1200  D
    IOS    Internet  10.1.1.5   5   000c.29aa.bb01  ARPA   Vlan100
    NX-OS  10.1.1.5   00:05:12  000c.29aa.bb01  Vlan100

格式真的變到讀不出來時，會交給 AI 備援解析。
"""
from __future__ import annotations

import re

from app.core.enums import DeviceType
from app.parsers.protocols import ArpData, BaseParser
from app.parsers.registry import parser_registry

_IP = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
_MAC = re.compile(
    r"(?<![0-9A-Fa-f:.-])("
    r"[0-9A-Fa-f]{4}[-.][0-9A-Fa-f]{4}[-.][0-9A-Fa-f]{4}"
    r"|[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}"
    r")(?![0-9A-Fa-f:.-])"
)
_INTERFACE = re.compile(r"^[A-Za-z][A-Za-z-]*\d[\w/.:-]*$")
_UNUSABLE = {"0000.0000.0000", "0000-0000-0000", "ffff.ffff.ffff", "ffff-ffff-ffff"}


def parse_arp(raw_output: str) -> list[ArpData]:
    results: list[ArpData] = []
    seen: set[tuple[str, str]] = set()
    for line in (raw_output or "").splitlines():
        ip = _IP.search(line)
        mac = _MAC.search(line)
        if not ip or not mac or mac.group(1).lower() in _UNUSABLE:
            continue
        interface = next(
            (t for t in line[mac.end():].split() if _INTERFACE.match(t)), None,
        )
        try:
            item = ArpData(
                ip_address=ip.group(1), mac_address=mac.group(1),
                interface_name=interface,
            )
        except ValueError:
            continue
        key = (item.ip_address, item.mac_address)
        if key not in seen:
            seen.add(key)
            results.append(item)
    return results


class _ArpParser(BaseParser[ArpData]):
    command = "get_arp_table"

    def parse(self, raw_output: str) -> list[ArpData]:
        return parse_arp(raw_output)


class GetArpTableHpeParser(_ArpParser):
    device_type = DeviceType.HPE


class GetArpTableIosParser(_ArpParser):
    device_type = DeviceType.CISCO_IOS


class GetArpTableNxosParser(_ArpParser):
    device_type = DeviceType.CISCO_NXOS


for _parser in (GetArpTableHpeParser(), GetArpTableIosParser(), GetArpTableNxosParser()):
    parser_registry.register(_parser)
