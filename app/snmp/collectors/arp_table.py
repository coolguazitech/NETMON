"""
SNMP Collector — ARP table (IP-MIB::ipNetToMediaPhysAddress).

只對 Router 設備撈：ARP 表在做三層轉送的那台才有 Client 的資料。

Index: ipNetToMediaPhysAddress.{ifIndex}.{a}.{b}.{c}.{d} = MAC（6 bytes）

Output: ArpData(ip_address, mac_address, interface_name)
"""
from __future__ import annotations

import logging
import re

from app.core.enums import DeviceType
from app.parsers.protocols import ArpData, ParsedData
from app.snmp.collector_base import BaseSnmpCollector
from app.snmp.engine import AsyncSnmpEngine, SnmpTarget
from app.snmp.oid_maps import IP_NET_TO_MEDIA_PHYS_ADDRESS
from app.snmp.session_cache import SnmpSessionCache

logger = logging.getLogger(__name__)

_HEX_MAC = re.compile(r"^(?:0x)?([0-9A-Fa-f]{2}(?:[\s:.-]?[0-9A-Fa-f]{2}){5})$")


def mac_from_snmp(value: str) -> str | None:
    """SNMP 回的 MAC 可能是 "00 0C 29 AA BB 01"、"0x000c29aabb01"，
    或六個 byte 剛好都可印出時的一段文字。"""
    text = value.strip().strip('"')
    m = _HEX_MAC.match(text.strip())
    if m:
        digits = re.sub(r"[^0-9A-Fa-f]", "", m.group(1)).upper()
    elif len(value) == 6 or len(text) == 6:
        # 六個 byte 剛好都可印出：頭尾是空白或引號的也算，不能先去掉
        raw = value if len(value) == 6 else text
        digits = raw.encode("latin-1", errors="replace").hex().upper()
    else:
        return None
    if digits in ("000000000000", "FFFFFFFFFFFF"):
        return None
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


class ArpTableCollector(BaseSnmpCollector):
    """Collect the ARP table of a gateway device."""

    api_name = "get_arp_table"

    async def collect(
        self,
        target: SnmpTarget,
        device_type: DeviceType,
        session_cache: SnmpSessionCache,
        engine: AsyncSnmpEngine,
    ) -> tuple[str, list[ParsedData]]:
        varbinds = await engine.walk(target, IP_NET_TO_MEDIA_PHYS_ADDRESS)
        ifindex_map = await session_cache.get_ifindex_map(target.ip) if varbinds else {}

        results: list[ParsedData] = []
        for oid_str, val_str in varbinds:
            parts = self.extract_index(oid_str, IP_NET_TO_MEDIA_PHYS_ADDRESS).split(".")
            if len(parts) != 5:
                continue
            mac = mac_from_snmp(val_str)
            if mac is None:
                continue
            results.append(
                ArpData(
                    ip_address=".".join(parts[1:]),
                    mac_address=mac,
                    interface_name=ifindex_map.get(self.safe_int(parts[0], -1)),
                )
            )

        raw_text = self.format_raw(self.api_name, target.ip, device_type, varbinds)
        return raw_text, results
