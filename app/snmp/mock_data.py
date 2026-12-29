"""
Mock SNMP data generators.

根據設備 IP + vendor type 產生模擬的 SNMP OID/value pairs，
供 MockSnmpEngine 回傳給 collector。

設計原則：
  (HPE: GE1/0/x, XGE1/0/1, BAGG1; IOS: Gi1/0/x, Te1/1/1, Po1;
   NXOS: Eth1/x, Eth1/49, Po1)
- 使用 deterministic hash（基於 IP）確保同一設備每次回傳一致
- 每次採集週期有 ~5% 機率觸發硬體故障（風扇、電源），模擬真實環境
- Client 與 Uplink 相關的資料（MAC 表、ARP、埠的狀態 / 速率 / 雙工、鄰居、
  Port-Channel 成員）不隨機變動，只隨「維修前 / 維修後」切換而變
- 第三台非 Router 的設備故意接錯：第二條成員接到旁邊那台，不是 Router
- 標了 Router 之後，其他每台設備各有一組兩條成員的 Port-Channel 往上接到 Router；
  Router 對每台下游設備各有一組 Port-Channel，綁在真的接過去的埠上
"""
from __future__ import annotations

import hashlib
import logging
import random as _random
import time
from typing import Any

from app.snmp.oid_maps import (
    CISCO_CDP_CACHE_DEVICE_ID,
    CISCO_CDP_CACHE_DEVICE_PORT,
    CISCO_ENV_FAN_DESCR,
    CISCO_ENV_FAN_STATE,
    CISCO_ENV_SUPPLY_DESCR,
    CISCO_ENV_SUPPLY_STATE,
    CISCO_FRU_FAN_STATE,
    CISCO_FRU_SUPPLY_STATE,
    CISCO_VTP_VLAN_STATE,
    DOT1D_BASE_PORT_IF_INDEX,
    DOT1D_TP_FDB_PORT,
    IP_NET_TO_MEDIA_PHYS_ADDRESS,
    DOT1Q_TP_FDB_PORT,
    DOT3AD_AGG_PORT_ACTOR_OPER_STATE,
    DOT3AD_AGG_PORT_ATTACHED_AGG_ID,
    DOT3_STATS_DUPLEX,
    ENT_PHYSICAL_CLASS,
    ENT_PHYSICAL_MODEL_NAME,
    ENT_PHYSICAL_NAME,
    ENT_PHYSICAL_SERIAL_NUM,
    HH3C_ENTITY_EXT_ERROR_STATUS,
    HH3C_TRANSCEIVER_CHANNEL_RX_POWER,
    HH3C_TRANSCEIVER_CHANNEL_TX_POWER,
    HH3C_TRANSCEIVER_RX_POWER,
    HH3C_TRANSCEIVER_TEMPERATURE,
    HH3C_TRANSCEIVER_TX_POWER,
    HH3C_TRANSCEIVER_VOLTAGE,
    IF_HIGH_SPEED,
    IF_IN_ERRORS,
    IF_NAME,
    IF_OPER_STATUS,
    IF_OUT_ERRORS,
    LLDP_LOC_PORT_DESC,
    LLDP_LOC_PORT_ID,
    LLDP_REM_PORT_DESC,
    LLDP_REM_PORT_ID,
    LLDP_REM_SYS_NAME,
    SYS_DESCR,
    SYS_NAME,
    SYS_OBJECT_ID,
)


# ── Device profile definitions ───────────────────────────────────

# HPE Comware interfaces
_HPE_INTERFACES: list[tuple[str, int, int]] = [
    # (ifName, ifIndex, speed_mbps)
    ("GE1/0/1", 1, 1000),
    ("GE1/0/2", 2, 1000),
    ("GE1/0/3", 3, 1000),
    ("GE1/0/4", 4, 1000),
    ("GE1/0/5", 5, 1000),
    ("GE1/0/6", 6, 1000),
    ("GE1/0/7", 7, 1000),
    ("GE1/0/8", 8, 1000),
    ("GE1/0/9", 9, 1000),
    ("GE1/0/10", 10, 1000),
    ("GE1/0/11", 11, 1000),
    ("GE1/0/12", 12, 1000),
    ("GE1/0/13", 13, 1000),
    ("GE1/0/14", 14, 1000),
    ("GE1/0/15", 15, 1000),
    ("GE1/0/16", 16, 1000),
    ("GE1/0/17", 17, 1000),
    ("GE1/0/18", 18, 1000),
    ("XGE1/0/1", 19, 10000),
    ("BAGG1", 20, 10000),
]

_IOS_INTERFACES: list[tuple[str, int, int]] = [
    ("Gi1/0/1", 1, 1000),
    ("Gi1/0/2", 2, 1000),
    ("Gi1/0/3", 3, 1000),
    ("Gi1/0/4", 4, 1000),
    ("Gi1/0/5", 5, 1000),
    ("Gi1/0/6", 6, 1000),
    ("Gi1/0/7", 7, 1000),
    ("Gi1/0/8", 8, 1000),
    ("Gi1/0/9", 9, 1000),
    ("Gi1/0/10", 10, 1000),
    ("Gi1/0/11", 11, 1000),
    ("Gi1/0/12", 12, 1000),
    ("Gi1/0/13", 13, 1000),
    ("Gi1/0/14", 14, 1000),
    ("Gi1/0/15", 15, 1000),
    ("Gi1/0/16", 16, 1000),
    ("Gi1/0/17", 17, 1000),
    ("Gi1/0/18", 18, 1000),
    ("Te1/1/1", 19, 10000),
    ("Po1", 20, 10000),
]

_NXOS_INTERFACES: list[tuple[str, int, int]] = [
    ("Eth1/1", 1, 1000),
    ("Eth1/2", 2, 1000),
    ("Eth1/3", 3, 1000),
    ("Eth1/4", 4, 1000),
    ("Eth1/5", 5, 1000),
    ("Eth1/6", 6, 1000),
    ("Eth1/7", 7, 1000),
    ("Eth1/8", 8, 1000),
    ("Eth1/9", 9, 1000),
    ("Eth1/10", 10, 1000),
    ("Eth1/11", 11, 1000),
    ("Eth1/12", 12, 1000),
    ("Eth1/13", 13, 1000),
    ("Eth1/14", 14, 1000),
    ("Eth1/15", 15, 1000),
    ("Eth1/16", 16, 1000),
    ("Eth1/17", 17, 1000),
    ("Eth1/18", 18, 1000),
    ("Eth1/49", 19, 10000),
    ("Po1", 20, 10000),
]

# Vendor sysDescr templates
_SYS_DESCR_HPE = (
    "HPE Comware Platform Software, Software Version 7.1.070, "
    "Release 6728P06\n"
    "HPE FF 5130-24G-4SFP+ EI Switch"
)
_SYS_DESCR_IOS = (
    "Cisco IOS Software, C3750E Software (C3750E-UNIVERSALK9-M), "
    "Version 15.2(7)E2, RELEASE SOFTWARE (fc3)"
)
_SYS_DESCR_NXOS = (
    "Cisco NX-OS(tm) n9000, Software (n9000-dk9), "
    "Version 9.3(8), RELEASE SOFTWARE"
)

_sync_engine: Any = None

# LLDP neighbors of a device when no gateway is marked
_DEFAULT_NEIGHBORS: list[tuple[str, str, str]] = [
    ("GigabitEthernet1/0/49", "SW-DEFAULT-CORE-01", "HGE1/0/1"),
    ("GigabitEthernet1/0/50", "SW-DEFAULT-CORE-02", "HGE1/0/1"),
]

# Valid VLANs
_VALID_VLANS = [10, 20, 100, 200]

logger = logging.getLogger(__name__)

# ── Helpers ───────────────────────────────────────────────────────

def _det_hash(ip: str, salt: str = "") -> int:
    """Deterministic hash from IP + salt."""
    return int(hashlib.md5(f"{ip}:{salt}".encode()).hexdigest(), 16)


def _det_float(ip: str, salt: str = "") -> float:
    """Deterministic float in [0, 1)."""
    return (_det_hash(ip, salt) % 10000) / 10000.0


def _should_fail_this_cycle(ip: str, fail_rate: float = 0.05) -> bool:
    """Per-cycle random failure: ~5% chance each collection round.

    Uses a time-bucket (60s granularity) + IP as seed so the result
    is stable within one collection cycle but changes across cycles.
    """
    bucket = int(time.time()) // 60  # changes every minute
    seed = _det_hash(ip, f"cycle_{bucket}")
    return (seed % 10000) / 10000.0 < fail_rate


# ── Uplink neighbors ──────────────────────────────────────────────


_topology_cache: dict[str, tuple[float, tuple[list[str], list[str]]]] = {}
_TOPOLOGY_TTL = 5.0


def _mock_topology(ip: str) -> tuple[list[str], list[str]]:
    """(gateways, other devices) of the maintenance this device is in."""
    global _sync_engine  # noqa: PLW0603
    cached = _topology_cache.get(ip)
    if cached and time.monotonic() - cached[0] < _TOPOLOGY_TTL:
        return cached[1]
    try:
        from sqlalchemy import create_engine, text

        from app.core.config import settings

        if _sync_engine is None:
            _sync_engine = create_engine(settings.database_url, pool_pre_ping=True)
        with _sync_engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT ip_address, is_gateway FROM devices WHERE maintenance_id = "
                    "(SELECT maintenance_id FROM devices WHERE ip_address = :ip "
                    "ORDER BY id DESC LIMIT 1)"
                ),
                {"ip": ip},
            ).fetchall()
        result = (
            sorted({r[0] for r in rows if r[0] and r[1]}),
            sorted({r[0] for r in rows if r[0] and not r[1]}),
        )
    except Exception:
        logger.debug("Mock topology: could not list devices for %s", ip)
        result = ([], [])
    if len(_topology_cache) > 2000:
        _topology_cache.clear()
    _topology_cache[ip] = (time.monotonic(), result)
    return result


def _uplink_broken(position: int, member: int) -> bool:
    """After the maintenance, the first device has lost its second uplink."""
    return _phase == "after" and position == 0 and member == 1


_MISWIRED_POSITION = 2


def _errors_growing(ip: str) -> bool:
    """The second device that is not a gateway has a port collecting errors."""
    _, others = _mock_topology(ip)
    return len(others) > 1 and others[1] == ip


def _uplink_members(device_ip: str) -> list[str]:
    ports = _get_interfaces(_get_vendor(device_ip))
    return [ports[-3][0], ports[-2][0]]


def _mock_links(gateways: list[str], others: list[str]) -> list[dict[str, Any]]:
    """Every cable between a device and a gateway.

    Each device that is not a gateway has a two-member Port-Channel going up:
    one member to each gateway of a pair, or both to the only gateway.

    The third device is wired wrongly on purpose: its second member goes to
    the device next to it instead of a gateway, so that there is something
    for the uplink review to point at.
    """
    links = []
    for position, other in enumerate(others):
        for n, member in enumerate(_uplink_members(other)):
            if position == _MISWIRED_POSITION and n == 1:
                links.append({
                    "position": position, "member": n,
                    "device": other, "device_port": member,
                    "gateway": others[position - 1],
                    "gateway_port": "GigabitEthernet1/0/24",
                    "broken": False,
                })
                continue
            slot = position if len(gateways) > 1 else position * 2 + n
            links.append({
                "position": position, "member": n,
                "device": other, "device_port": member,
                "gateway": gateways[n % len(gateways)],
                "gateway_port": f"GigabitEthernet1/0/{25 + slot % 24}",
                "broken": _uplink_broken(position, n),
            })
    return links


def _get_uplink_neighbors(ip: str) -> list[tuple[str, str, str]]:
    """[(local_interface, neighbor_hostname, neighbor_interface), ...]

    With no gateway marked there is no topology to draw, and every device
    reports the same two unknown neighbors.
    """
    gateways, others = _mock_topology(ip)
    if not gateways or (ip not in gateways and ip not in others):
        return _DEFAULT_NEIGHBORS
    neighbors = []
    for link in _mock_links(gateways, others):
        if link["broken"]:
            continue
        if link["device"] == ip:
            neighbors.append((link["device_port"], mock_hostname(link["gateway"]), link["gateway_port"]))
        elif link["gateway"] == ip:
            neighbors.append((link["gateway_port"], mock_hostname(link["device"]), link["device_port"]))
    return neighbors


_EXTRA_AGG_IFINDEX = 2000


def _mock_lags(ip: str) -> list[tuple[str, int, list[tuple[str, int, bool]]]]:
    """[(Port-Channel 名稱, ifIndex, [(成員名稱, ifIndex, 是否同步)])]

    A gateway has one Port-Channel per device below it, on the ports that
    actually go down to it; every other device has one going up.
    """
    interfaces = _get_interfaces(_get_vendor(ip))
    agg_name, agg_index, _ = interfaces[-1]
    gateways, others = _mock_topology(ip)
    if not gateways or ip not in gateways:
        broken = ip in others and _uplink_broken(others.index(ip), 1)
        return [(agg_name, agg_index, [
            (interfaces[-3][0], interfaces[-3][1], True),
            (interfaces[-2][0], interfaces[-2][1], not broken),
        ])]
    prefix = agg_name.rstrip("0123456789")
    lags: dict[int, list[tuple[str, int, bool]]] = {}
    for link in _mock_links(gateways, others):
        if link["gateway"] == ip:
            port = link["gateway_port"]
            lags.setdefault(link["position"], []).append(
                (port, _resolve_local_port_idx(port, interfaces), not link["broken"]),
            )
    return [
        (
            f"{prefix}{position + 1}",
            agg_index if position == 0 else _EXTRA_AGG_IFINDEX + position,
            members,
        )
        for position, members in sorted(lags.items())
    ]


def _get_vendor(ip: str) -> str:
    """Deterministic vendor assignment based on IP.

    ~50% HPE, ~25% IOS, ~25% NXOS
    """
    v = _det_hash(ip, "vendor") % 4
    if v <= 1:
        return "hpe"
    elif v == 2:
        return "ios"
    else:
        return "nxos"


def _get_interfaces(vendor: str) -> list[tuple[str, int, int]]:
    if vendor == "hpe":
        return _HPE_INTERFACES
    elif vendor == "ios":
        return _IOS_INTERFACES
    else:
        return _NXOS_INTERFACES


# ── Scalar OID generators ────────────────────────────────────────

# ── Device identity (serial / hostname / model) ──────────────────

# entPhysicalIndex of the chassis entity. Kept clear of the fan / PSU /
# module indices (1-8) and the Cisco sensor indices (1000+).
_CHASSIS_ENTITY_INDEX = 100

_MOCK_MODELS = {
    "hpe": "FF 5130-24G-4SFP+ EI",
    "ios": "WS-C3750X-48PF-L",
    "nxos": "N9K-C93180YC-FX",
}
_MOCK_SERIAL_PREFIX = {"hpe": "CN", "ios": "FDO", "nxos": "FDO"}

# ip -> serial. Lets tests and demos simulate a device swap: the same IP
# starts answering with a different serial number.
_serial_overrides: dict[str, str] = {}


def set_mock_serial(ip: str, serial: str | None) -> None:
    """Override (or with None, restore) the serial a mock device reports."""
    if serial is None:
        _serial_overrides.pop(ip, None)
    else:
        _serial_overrides[ip] = serial


def mock_serial(ip: str) -> str:
    """Serial number the mock device at this IP reports (stable per IP)."""
    if ip in _serial_overrides:
        return _serial_overrides[ip]
    vendor = _get_vendor(ip)
    return f"{_MOCK_SERIAL_PREFIX[vendor]}{_det_hash(ip, 'serial') % 10**8:08d}"


def mock_hostname(ip: str) -> str:
    """sysName the mock device at this IP reports (stable per IP)."""
    vendor = _get_vendor(ip)
    return f"SW-{vendor.upper()}-{ip.replace('.', '-')}"


def mock_get(ip: str, oid: str) -> dict[str, Any]:
    """Generate mock response for SNMP GET (scalar OIDs)."""
    vendor = _get_vendor(ip)
    result: dict[str, Any] = {}

    if oid == SYS_OBJECT_ID:
        if vendor == "hpe":
            result[SYS_OBJECT_ID] = "1.3.6.1.4.1.25506.11.1.136"
        else:
            result[SYS_OBJECT_ID] = "1.3.6.1.4.1.9.1.2066"

    elif oid == SYS_DESCR:
        if vendor == "hpe":
            result[SYS_DESCR] = _SYS_DESCR_HPE
        elif vendor == "ios":
            result[SYS_DESCR] = _SYS_DESCR_IOS
        else:
            result[SYS_DESCR] = _SYS_DESCR_NXOS

    elif oid == SYS_NAME:
        result[SYS_NAME] = mock_hostname(ip)

    return result


# ── Table walk generators ────────────────────────────────────────

def mock_walk(
    ip: str,
    oid_prefix: str,
    *,
    community: str = "",
) -> list[tuple[str, str]]:
    """Generate mock response for SNMP WALK (table OIDs).

    NOTE: Vendor-specific OID sections are NOT gated by vendor.
    The collector decides which OIDs to walk based on DB vendor,
    so we must return data for ANY recognised OID prefix regardless
    of what ``_get_vendor(ip)`` returns.

    community: The SNMP community string. For Cisco IOS per-VLAN
    walks, this will be "community@vlanID" — used to extract the
    VLAN context for BRIDGE-MIB MAC table responses.

    Failures: ~5% chance per device per collection cycle (60s bucket).
    """
    vendor = _get_vendor(ip)
    interfaces = _get_interfaces(vendor)

    # Per-cycle randomness: seed changes every 60s so data varies
    bucket = int(time.time()) // 60
    rng = _random.Random(_det_hash(ip, f"{oid_prefix}_{bucket}"))
    fails = _should_fail_this_cycle(ip)
    # 每個埠固定的特性（一直是 down / 100M / 半雙工的那幾個埠）：不隨時間變，
    # 否則 Client 的前後比對會被雜訊蓋掉
    steady = _random.Random(_det_hash(ip, oid_prefix))

    # ── IF-MIB ────────────────────────────────────────────────
    if oid_prefix == IF_NAME:
        results = [(f"{IF_NAME}.{idx}", name) for name, idx, _ in interfaces]
        # 為 uplink neighbor 的 local_interface 補充動態 ifName 映射
        neighbors = _get_uplink_neighbors(ip)
        seen_idx = {idx for _, idx, _ in interfaces}
        for local_intf, _, _ in neighbors:
            port_idx = _resolve_local_port_idx(local_intf, interfaces)
            if port_idx not in seen_idx:
                results.append((f"{IF_NAME}.{port_idx}", local_intf))
                seen_idx.add(port_idx)
        # Port-Channel 與它的成員（Router 的在固定清單之外）
        for agg_name, agg_idx, members in _mock_lags(ip):
            for name, idx in [(agg_name, agg_idx), *[(m, i) for m, i, _ in members]]:
                if idx not in seen_idx:
                    results.append((f"{IF_NAME}.{idx}", name))
                    seen_idx.add(idx)
        return results

    if oid_prefix == IF_OPER_STATUS:
        results = []
        lags = {agg_idx: members for _, agg_idx, members in _mock_lags(ip)}
        for agg_idx, members in lags.items():
            up = any(synced for _, _, synced in members)
            results.append((f"{IF_OPER_STATUS}.{agg_idx}", "1" if up else "2"))
        for name, idx, _ in interfaces:
            if idx in lags:
                continue
            if idx <= 18 and steady.random() < 0.02:
                status = "2"  # ~2% of ports are always down
            else:
                status = "1"  # up
            results.append((f"{IF_OPER_STATUS}.{idx}", status))
        return results

    if oid_prefix == IF_HIGH_SPEED:
        results = []
        for _, idx, speed in interfaces:
            if idx <= 18 and speed == 1000 and steady.random() < 0.03:
                speed = 100  # ~3% of ports always negotiate down
            results.append((f"{IF_HIGH_SPEED}.{idx}", str(speed)))
        return results

    if oid_prefix == IF_IN_ERRORS:
        results = []
        # 計數器只會往上：大多數設備停在固定的值，只有一台的一個埠一直在長
        growing = _errors_growing(ip)
        for position, (_, idx, _) in enumerate(interfaces):
            errors = steady.randint(1, 5) if steady.random() < 0.15 else 0
            if growing and position == 0:
                errors += int(time.time() // 60) % 100000
            results.append((f"{IF_IN_ERRORS}.{idx}", str(errors)))
        return results

    if oid_prefix == IF_OUT_ERRORS:
        results = []
        for _, idx, _ in interfaces:
            errors = steady.randint(1, 3) if steady.random() < 0.10 else 0
            results.append((f"{IF_OUT_ERRORS}.{idx}", str(errors)))
        return results

    # ── EtherLike-MIB ─────────────────────────────────────────
    if oid_prefix == DOT3_STATS_DUPLEX:
        results = []
        for _, idx, _ in interfaces:
            if idx <= 18 and steady.random() < 0.03:
                duplex = "2"  # ~3% of ports are always half duplex
            else:
                duplex = "3"  # full duplex
            results.append((f"{DOT3_STATS_DUPLEX}.{idx}", duplex))
        return results

    # ── Q-BRIDGE-MIB (MAC table) ─────────────────────────────
    if oid_prefix == DOT1Q_TP_FDB_PORT:
        return _mock_mac_table(ip, vendor, interfaces, rng, False)

    # ── BRIDGE-MIB (bridge port → ifIndex) ────────────────────
    if oid_prefix == DOT1D_BASE_PORT_IF_INDEX:
        # bridge port N → ifIndex N (1:1 mapping for simplicity)
        return [
            (f"{DOT1D_BASE_PORT_IF_INDEX}.{idx}", str(idx))
            for _, idx, _ in interfaces
            if idx <= 18  # only physical ports, not uplink/LAG
        ]

    # ── CISCO-VTP-MIB (VLAN list) ─────────────────────────────
    if oid_prefix == CISCO_VTP_VLAN_STATE:
        # vtpVlanState.{domain=1}.{vlanID} = 1 (operational)
        return [
            (f"{CISCO_VTP_VLAN_STATE}.1.{v}", "1")
            for v in _VALID_VLANS
        ]

    # ── IP-MIB ARP table ──────────────────────────────────────
    if oid_prefix == IP_NET_TO_MEDIA_PHYS_ADDRESS:
        return _mock_arp_table(ip, False)

    # ── BRIDGE-MIB per-VLAN MAC table (Cisco IOS) ──────────────
    if oid_prefix == DOT1D_TP_FDB_PORT:
        vlan_id = _extract_vlan_from_community(community)
        return _mock_bridge_mac_table(
            ip, vendor, interfaces, rng, False, vlan_id,
        )

    # ── LLDP-MIB ──────────────────────────────────────────────
    if oid_prefix == LLDP_REM_SYS_NAME:
        neighbors = _get_uplink_neighbors(ip)
        return _mock_lldp_rem_sys_name(interfaces, neighbors)
    if oid_prefix == LLDP_REM_PORT_ID:
        neighbors = _get_uplink_neighbors(ip)
        return _mock_lldp_rem_port_id(interfaces, neighbors)
    if oid_prefix == LLDP_REM_PORT_DESC:
        neighbors = _get_uplink_neighbors(ip)
        return _mock_lldp_rem_port_desc(interfaces, neighbors)
    if oid_prefix == LLDP_LOC_PORT_ID:
        neighbors = _get_uplink_neighbors(ip)
        return _mock_lldp_loc_port_id(interfaces, neighbors)
    if oid_prefix == LLDP_LOC_PORT_DESC:
        neighbors = _get_uplink_neighbors(ip)
        return _mock_lldp_loc_port_desc(interfaces, neighbors)

    # ── IEEE8023-LAG-MIB ──────────────────────────────────────
    if oid_prefix == DOT3AD_AGG_PORT_ATTACHED_AGG_ID:
        return [
            (f"{DOT3AD_AGG_PORT_ATTACHED_AGG_ID}.{member_idx}", str(agg_idx))
            for _, agg_idx, members in _mock_lags(ip)
            for _, member_idx, _ in members
        ]
    if oid_prefix == DOT3AD_AGG_PORT_ACTOR_OPER_STATE:
        # 0x3D (61) = 同步；0x37 (55) = 沒同步
        return [
            (f"{DOT3AD_AGG_PORT_ACTOR_OPER_STATE}.{member_idx}", "61" if synced else "55")
            for _, _, members in _mock_lags(ip)
            for _, member_idx, synced in members
        ]

    # ── HPE/H3C MIBs (no vendor guard — collector decides) ────
    if oid_prefix == HH3C_ENTITY_EXT_ERROR_STATUS:
        return _mock_hpe_entity_error_status(fails)
    if oid_prefix == HH3C_TRANSCEIVER_TEMPERATURE:
        return _mock_hpe_transceiver_temp(interfaces, rng)
    if oid_prefix == HH3C_TRANSCEIVER_VOLTAGE:
        return _mock_hpe_transceiver_voltage(interfaces, rng)
    if oid_prefix == HH3C_TRANSCEIVER_TX_POWER:
        return _mock_hpe_transceiver_tx(interfaces, rng)
    if oid_prefix == HH3C_TRANSCEIVER_RX_POWER:
        return _mock_hpe_transceiver_rx(interfaces, rng)
    if oid_prefix == HH3C_TRANSCEIVER_CHANNEL_TX_POWER:
        return _mock_hpe_transceiver_channel_tx(interfaces, rng)
    if oid_prefix == HH3C_TRANSCEIVER_CHANNEL_RX_POWER:
        return _mock_hpe_transceiver_channel_rx(interfaces, rng)

    # ── Cisco MIBs (no vendor guard — collector decides) ──────
    if oid_prefix == CISCO_ENV_FAN_STATE:
        return _mock_cisco_fan_state(fails)
    if oid_prefix == CISCO_ENV_FAN_DESCR:
        return _mock_cisco_fan_descr()
    if oid_prefix == CISCO_ENV_SUPPLY_STATE:
        return _mock_cisco_supply_state(fails)
    if oid_prefix == CISCO_ENV_SUPPLY_DESCR:
        return _mock_cisco_supply_descr()
    if oid_prefix == CISCO_FRU_FAN_STATE:
        return _mock_nxos_fru_fan_state(fails)
    if oid_prefix == CISCO_FRU_SUPPLY_STATE:
        return _mock_nxos_fru_supply_state(fails)
    if oid_prefix == CISCO_CDP_CACHE_DEVICE_ID:
        neighbors = _get_uplink_neighbors(ip)
        return _mock_cdp_device_id(interfaces, neighbors)
    if oid_prefix == CISCO_CDP_CACHE_DEVICE_PORT:
        neighbors = _get_uplink_neighbors(ip)
        return _mock_cdp_device_port(interfaces, neighbors)
    # Cisco entity sensor / transceiver MIBs
    if oid_prefix in (
        "1.3.6.1.4.1.9.9.91.1.1.1.1.4",  # CISCO_ENT_SENSOR_VALUE
        "1.3.6.1.4.1.9.9.91.1.1.1.1.1",  # TYPE
        "1.3.6.1.4.1.9.9.91.1.1.1.1.2",  # SCALE
        "1.3.6.1.4.1.9.9.91.1.1.1.1.3",  # PRECISION
    ):
        return _mock_cisco_sensor(oid_prefix, interfaces, rng)
    if oid_prefix == "1.3.6.1.2.1.47.1.1.1.1.4":  # entPhysicalContainedIn
        return _mock_cisco_contained_in(interfaces)

    # ── ENTITY-MIB (shared, used by both HPE and Cisco) ───────
    if oid_prefix == ENT_PHYSICAL_NAME:
        # Return both HPE-style and Cisco-style entity names
        return _mock_hpe_entity_name() + _mock_cisco_entity_name(interfaces)
    if oid_prefix == ENT_PHYSICAL_CLASS:
        return _mock_hpe_entity_class()
    if oid_prefix == ENT_PHYSICAL_SERIAL_NUM:
        # Only the chassis carries a serial; fans / PSUs report empty,
        # as real devices commonly do.
        return [
            (f"{ENT_PHYSICAL_SERIAL_NUM}.1", ""),
            (f"{ENT_PHYSICAL_SERIAL_NUM}.{_CHASSIS_ENTITY_INDEX}", mock_serial(ip)),
        ]
    if oid_prefix == ENT_PHYSICAL_MODEL_NAME:
        return [
            (f"{ENT_PHYSICAL_MODEL_NAME}.{_CHASSIS_ENTITY_INDEX}", _MOCK_MODELS[vendor]),
        ]

    # Default: empty walk
    return []


# ── Helpers (VLAN context) ────────────────────────────────────────

def _extract_vlan_from_community(community: str) -> int | None:
    """Extract VLAN ID from 'community@vlanID' format.

    Returns None if community doesn't contain '@' (not per-VLAN context).
    """
    if "@" not in community:
        return None
    try:
        return int(community.rsplit("@", 1)[1])
    except (ValueError, IndexError):
        return None


# ── Clients: every mock device has a handful attached ─────────────
#
# Two phases, switched from the UI: "before" and "after" the maintenance.
# After it, on every device: client #0 is gone, client #1 has moved to the
# next device of the same maintenance, client #2 sits on a different port;
# and the first non-gateway device has lost its second uplink.

_CLIENT_PORTS = 16  # access ports 1-16; the rest are uplinks / LAG members
PHASES = ("before", "after")
_GONE, _MOVED, _REPATCHED = 0, 1, 2

_phase = "before"


def mock_phase() -> str:
    return _phase


def set_mock_phase(phase: str) -> None:
    global _phase  # noqa: PLW0603
    if phase not in PHASES:
        raise ValueError(phase)
    _phase = phase


def mock_client_macs(ip: str) -> list[str]:
    """The clients that started out on this device — the same ones every time.

    The last octet is the client's number on the device.
    """
    count = 4 + _det_hash(ip, "client-count") % 5
    macs = []
    for n in range(count):
        digest = hashlib.sha256(f"{ip}/client/{n}".encode()).hexdigest().upper()
        macs.append(f"02:4E:{digest[0:2]}:{digest[2:4]}:{digest[4:6]}:{n:02X}")
    return macs


def _client_number(mac: str) -> int:
    return int(mac[-2:], 16)


def mock_client_ip(mac: str) -> str:
    """172.16-31.x.y — y carries the client's number so ping can tell who is gone."""
    h = _det_hash(mac, "client-ip")
    return (
        f"172.{16 + h % 16}.{(h // 16) % 256}."
        f"{(h // 4096) % 25 * 10 + _client_number(mac) + 1}"
    )


def is_mock_client_ip(address: str) -> bool:
    parts = address.split(".")
    return len(parts) == 4 and parts[0] == "172" and parts[1].isdigit() and 16 <= int(parts[1]) <= 31


def mock_ping(addresses: list[str]) -> dict[str, bool]:
    """Devices answer; about one client in ten never did; gone clients stop answering."""
    results = {}
    for a in addresses:
        ok = True
        if is_mock_client_ip(a):
            number = (int(a.rsplit(".", 1)[1]) - 1) % 10
            ok = _det_hash(a, "ping") % 10 != 0 and not (_phase == "after" and number == _GONE)
        results[a] = ok
    return results


def _client_port_and_vlan(mac: str) -> tuple[int, int]:
    h = _det_hash(mac, "port")
    return h % _CLIENT_PORTS + 1, _VALID_VLANS[h % len(_VALID_VLANS)]


def mock_clients_on(ip: str) -> list[tuple[str, int, int]]:
    """[(mac, bridge_port, vlan)] this device sees right now."""
    own = [(mac, *_client_port_and_vlan(mac)) for mac in mock_client_macs(ip)]
    if _phase != "after":
        return own

    siblings = _devices_alongside(ip)
    can_move = len(siblings) > 1 and ip in siblings
    seen: list[tuple[str, int, int]] = []
    for mac, port, vlan in own:
        number = _client_number(mac)
        if number == _GONE or (number == _MOVED and can_move):
            continue
        if number == _REPATCHED:
            port = port % _CLIENT_PORTS + 1
        seen.append((mac, port, vlan))
    if can_move:
        previous = siblings[siblings.index(ip) - 1]
        for mac in mock_client_macs(previous):
            if _client_number(mac) == _MOVED:
                seen.append((mac, *_client_port_and_vlan(mac)))
    return seen


def _mac_index(mac: str) -> str:
    return ".".join(str(int(o, 16)) for o in mac.split(":"))


def _mock_bridge_mac_table(
    ip: str,
    vendor: str,
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
    fails: bool,
    vlan_id: int | None,
) -> list[tuple[str, str]]:
    """BRIDGE-MIB dot1dTpFdbPort for one VLAN (community@vlanID context).

    Index: {o1}.{o2}.{o3}.{o4}.{o5}.{o6} = bridge_port
    """
    if fails or vlan_id is None:
        return []
    return [
        (f"{DOT1D_TP_FDB_PORT}.{_mac_index(mac)}", str(bridge_port))
        for mac, bridge_port, vlan in mock_clients_on(ip) if vlan == vlan_id
    ]


def _mock_mac_table(
    ip: str,
    vendor: str,
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
    fails: bool,
) -> list[tuple[str, str]]:
    """Q-BRIDGE dot1qTpFdbPort: {vlan}.{mac} = bridge_port."""
    if fails:
        return []
    return [
        (f"{DOT1Q_TP_FDB_PORT}.{vlan}.{_mac_index(mac)}", str(bridge_port))
        for mac, bridge_port, vlan in mock_clients_on(ip)
    ]


# ── ARP: a gateway knows the clients of every device in its maintenance ──

_ARP_IFINDEX = 1000


def _devices_alongside(ip: str) -> list[str]:
    """The devices in the same maintenance(s) as this one."""
    global _sync_engine  # noqa: PLW0603
    try:
        from sqlalchemy import create_engine, text

        from app.core.config import settings

        if _sync_engine is None:
            _sync_engine = create_engine(settings.database_url, pool_pre_ping=True)
        with _sync_engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT DISTINCT ip_address FROM devices WHERE maintenance_id IN "
                    "(SELECT maintenance_id FROM devices WHERE ip_address = :ip)"
                ),
                {"ip": ip},
            ).fetchall()
        return sorted({r[0] for r in rows if r[0]} | {ip})
    except Exception:
        logger.debug("Mock ARP: could not list devices, using only %s", ip)
        return [ip]


def _mock_arp_table(ip: str, fails: bool) -> list[tuple[str, str]]:
    """ipNetToMediaPhysAddress.{ifIndex}.{ip} = MAC"""
    if fails:
        return []
    results: list[tuple[str, str]] = []
    seen: set[str] = set()
    for device_ip in _devices_alongside(ip):
        for mac in mock_client_macs(device_ip):
            if _phase == "after" and _client_number(mac) == _GONE:
                continue  # 已經不在網路上，ARP 也老化掉了
            address = mock_client_ip(mac)
            if address in seen:
                continue
            seen.add(address)
            results.append((
                f"{IP_NET_TO_MEDIA_PHYS_ADDRESS}.{_ARP_IFINDEX}.{address}",
                mac.replace(":", " "),
            ))
    return results


def _resolve_local_port_idx(
    local_interface: str,
    interfaces: list[tuple[str, int, int]],
) -> int:
    """將 neighbor 的 local_interface 名稱映射到 ifIndex。

    優先精確匹配 interface 列表中的名稱；
    找不到則動態分配一個 ifIndex（base 100 + hash）。
    """
    from app.core.interfaces import normalize_interface_name
    norm = normalize_interface_name(local_interface)
    for name, idx, _ in interfaces:
        if name == norm or name == local_interface:
            return idx
    # 找不到 → 動態分配穩定的 ifIndex
    return 100 + _det_hash(local_interface, "ifindex") % 900


def _mock_lldp_rem_sys_name(
    interfaces: list[tuple[str, int, int]],
    neighbors: list[tuple[str, str, str]],
) -> list[tuple[str, str]]:
    """LLDP remote sys name. Index: timemark.localPortNum.remIndex"""
    results = []
    for i, (local_intf, neighbor_host, _) in enumerate(neighbors):
        port_idx = _resolve_local_port_idx(local_intf, interfaces)
        oid = f"{LLDP_REM_SYS_NAME}.0.{port_idx}.{i + 1}"
        results.append((oid, neighbor_host))
    return results


def _mock_lldp_rem_port_id(
    interfaces: list[tuple[str, int, int]],
    neighbors: list[tuple[str, str, str]],
) -> list[tuple[str, str]]:
    results = []
    for i, (local_intf, _, remote_intf) in enumerate(neighbors):
        port_idx = _resolve_local_port_idx(local_intf, interfaces)
        oid = f"{LLDP_REM_PORT_ID}.0.{port_idx}.{i + 1}"
        results.append((oid, remote_intf))
    return results


def _mock_lldp_rem_port_desc(
    interfaces: list[tuple[str, int, int]],
    neighbors: list[tuple[str, str, str]],
) -> list[tuple[str, str]]:
    results = []
    for i, (local_intf, _, remote_intf) in enumerate(neighbors):
        port_idx = _resolve_local_port_idx(local_intf, interfaces)
        oid = f"{LLDP_REM_PORT_DESC}.0.{port_idx}.{i + 1}"
        results.append((oid, remote_intf))
    return results


def _mock_lldp_loc_port_id(
    interfaces: list[tuple[str, int, int]],
    neighbors: list[tuple[str, str, str]] | None = None,
) -> list[tuple[str, str]]:
    """LLDP local port ID. Index: localPortNum

    除了固定的 interface 列表外，也為 neighbor 的 local_interface
    產生動態 port 映射，確保 collector 能反查出正確的 interface 名稱。
    """
    results = [
        (f"{LLDP_LOC_PORT_ID}.{idx}", name)
        for name, idx, _ in interfaces
    ]
    if neighbors:
        seen_idx = {idx for _, idx, _ in interfaces}
        for local_intf, _, _ in neighbors:
            port_idx = _resolve_local_port_idx(local_intf, interfaces)
            if port_idx not in seen_idx:
                results.append((f"{LLDP_LOC_PORT_ID}.{port_idx}", local_intf))
                seen_idx.add(port_idx)
    return results


def _mock_lldp_loc_port_desc(
    interfaces: list[tuple[str, int, int]],
    neighbors: list[tuple[str, str, str]] | None = None,
) -> list[tuple[str, str]]:
    """LLDP local port description. Index: localPortNum"""
    results = [
        (f"{LLDP_LOC_PORT_DESC}.{idx}", name)
        for name, idx, _ in interfaces
    ]
    if neighbors:
        seen_idx = {idx for _, idx, _ in interfaces}
        for local_intf, _, _ in neighbors:
            port_idx = _resolve_local_port_idx(local_intf, interfaces)
            if port_idx not in seen_idx:
                results.append((f"{LLDP_LOC_PORT_DESC}.{port_idx}", local_intf))
                seen_idx.add(port_idx)
    return results


# ── LAG mock ──────────────────────────────────────────────────────

# ── HPE fan/power/transceiver mock ───────────────────────────────

def _mock_hpe_entity_class() -> list[tuple[str, str]]:
    """ENTITY-MIB entPhysicalClass for HPE.

    Entity indices 1-4: fans (class 7)
    Entity indices 5-6: power supplies (class 6)
    Entity indices 7-10: modules (class 9)
    """
    return [
        (f"{ENT_PHYSICAL_CLASS}.1", "7"),  # fan
        (f"{ENT_PHYSICAL_CLASS}.2", "7"),
        (f"{ENT_PHYSICAL_CLASS}.3", "7"),
        (f"{ENT_PHYSICAL_CLASS}.4", "7"),
        (f"{ENT_PHYSICAL_CLASS}.5", "6"),  # power supply
        (f"{ENT_PHYSICAL_CLASS}.6", "6"),
        (f"{ENT_PHYSICAL_CLASS}.7", "9"),  # module
        (f"{ENT_PHYSICAL_CLASS}.8", "9"),
        (f"{ENT_PHYSICAL_CLASS}.{_CHASSIS_ENTITY_INDEX}", "3"),  # chassis
    ]


def _mock_hpe_entity_name() -> list[tuple[str, str]]:
    return [
        (f"{ENT_PHYSICAL_NAME}.1", "Fan 1"),
        (f"{ENT_PHYSICAL_NAME}.2", "Fan 2"),
        (f"{ENT_PHYSICAL_NAME}.3", "Fan 3"),
        (f"{ENT_PHYSICAL_NAME}.4", "Fan 4"),
        (f"{ENT_PHYSICAL_NAME}.5", "PSU 1"),
        (f"{ENT_PHYSICAL_NAME}.6", "PSU 2"),
        (f"{ENT_PHYSICAL_NAME}.7", "Slot 1"),
        (f"{ENT_PHYSICAL_NAME}.8", "Slot 2"),
    ]


def _mock_hpe_entity_error_status(fails: bool) -> list[tuple[str, str]]:
    """HH3C-ENTITY-EXT error status.

    2=normal, 41=fanError, 51=psuError
    """
    fan_status = "2"    # normal
    fan3_status = "41" if fails else "2"  # fan 3 fails
    psu_status = "2"

    return [
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.1", fan_status),
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.2", fan_status),
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.3", fan3_status),
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.4", fan_status),
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.5", psu_status),
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.6", psu_status),
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.7", "2"),
        (f"{HH3C_ENTITY_EXT_ERROR_STATUS}.8", "2"),
    ]


def _mock_hpe_transceiver_temp(
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
) -> list[tuple[str, str]]:
    """HH3C transceiver temperature (1°C units). Only SFP+ ports."""
    # Only the uplink interface has a transceiver
    uplink = interfaces[-2]  # XGE1/0/1
    temp = 35 + rng.randint(0, 15)
    return [(f"{HH3C_TRANSCEIVER_TEMPERATURE}.{uplink[1]}", str(temp))]


def _mock_hpe_transceiver_voltage(
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
) -> list[tuple[str, str]]:
    """HH3C transceiver voltage (hundredths of V, i.e. 330 = 3.30V)."""
    uplink = interfaces[-2]
    voltage_hundredths = 320 + rng.randint(0, 20)  # 3.20-3.40V
    return [(f"{HH3C_TRANSCEIVER_VOLTAGE}.{uplink[1]}", str(voltage_hundredths))]


def _mock_hpe_transceiver_tx(
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
) -> list[tuple[str, str]]:
    """HH3C transceiver TX power (0.01 dBm units)."""
    uplink = interfaces[-2]
    tx = -300 + rng.randint(-100, 100)  # -3.0 ± 1.0 dBm
    return [(f"{HH3C_TRANSCEIVER_TX_POWER}.{uplink[1]}", str(tx))]


def _mock_hpe_transceiver_rx(
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
) -> list[tuple[str, str]]:
    """HH3C transceiver RX power (0.01 dBm units)."""
    uplink = interfaces[-2]
    rx = -800 + rng.randint(-200, 200)  # -8.0 ± 2.0 dBm
    return [(f"{HH3C_TRANSCEIVER_RX_POWER}.{uplink[1]}", str(rx))]


def _mock_hpe_transceiver_channel_tx(
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
) -> list[tuple[str, str]]:
    """HH3C QSFP per-channel TX power (0.01 dBm units). 4 lanes."""
    uplink = interfaces[-2]
    ifidx = uplink[1]
    results: list[tuple[str, str]] = []
    for ch in range(1, 5):
        tx = -300 + rng.randint(-100, 100)
        results.append((f"{HH3C_TRANSCEIVER_CHANNEL_TX_POWER}.{ifidx}.{ch}", str(tx)))
    return results


def _mock_hpe_transceiver_channel_rx(
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
) -> list[tuple[str, str]]:
    """HH3C QSFP per-channel RX power (0.01 dBm units). 4 lanes."""
    uplink = interfaces[-2]
    ifidx = uplink[1]
    results: list[tuple[str, str]] = []
    for ch in range(1, 5):
        rx = -800 + rng.randint(-200, 200)
        results.append((f"{HH3C_TRANSCEIVER_CHANNEL_RX_POWER}.{ifidx}.{ch}", str(rx)))
    return results


# ── Cisco fan/power mock ─────────────────────────────────────────

def _mock_cisco_fan_state(fails: bool) -> list[tuple[str, str]]:
    """CISCO-ENVMON fan state. 1=normal, 3=critical, 5=notPresent."""
    fan3 = "5" if fails else "1"
    return [
        (f"{CISCO_ENV_FAN_STATE}.1", "1"),
        (f"{CISCO_ENV_FAN_STATE}.2", "1"),
        (f"{CISCO_ENV_FAN_STATE}.3", fan3),
        (f"{CISCO_ENV_FAN_STATE}.4", "1"),
    ]


def _mock_cisco_fan_descr() -> list[tuple[str, str]]:
    return [
        (f"{CISCO_ENV_FAN_DESCR}.1", "Fan1(Sys_Fan1)"),
        (f"{CISCO_ENV_FAN_DESCR}.2", "Fan2(Sys_Fan2)"),
        (f"{CISCO_ENV_FAN_DESCR}.3", "Fan3(Sys_Fan3)"),
        (f"{CISCO_ENV_FAN_DESCR}.4", "Fan4(Sys_Fan4)"),
    ]


def _mock_cisco_supply_state(fails: bool) -> list[tuple[str, str]]:
    """CISCO-ENVMON supply state."""
    return [
        (f"{CISCO_ENV_SUPPLY_STATE}.1", "1"),
        (f"{CISCO_ENV_SUPPLY_STATE}.2", "1"),
    ]


def _mock_cisco_supply_descr() -> list[tuple[str, str]]:
    return [
        (f"{CISCO_ENV_SUPPLY_DESCR}.1", "Power Supply 1"),
        (f"{CISCO_ENV_SUPPLY_DESCR}.2", "Power Supply 2"),
    ]


def _mock_nxos_fru_fan_state(fails: bool) -> list[tuple[str, str]]:
    """CISCO-ENTITY-FRU-CONTROL cefcFanTrayOperStatus. 2=up, 4=warning."""
    fan3 = "4" if fails else "2"
    return [
        (f"{CISCO_FRU_FAN_STATE}.470", "2"),
        (f"{CISCO_FRU_FAN_STATE}.471", "2"),
        (f"{CISCO_FRU_FAN_STATE}.472", fan3),
    ]


def _mock_nxos_fru_supply_state(fails: bool) -> list[tuple[str, str]]:
    """CISCO-ENTITY-FRU-CONTROL cefcFRUPowerOperStatus. 2=on, 5=offEnvPower."""
    psu2 = "5" if fails else "2"
    return [
        (f"{CISCO_FRU_SUPPLY_STATE}.470", "2"),
        (f"{CISCO_FRU_SUPPLY_STATE}.471", psu2),
    ]


# ── Cisco CDP mock ────────────────────────────────────────────────

def _mock_cdp_device_id(
    interfaces: list[tuple[str, int, int]],
    neighbors: list[tuple[str, str, str]],
) -> list[tuple[str, str]]:
    """CISCO-CDP-MIB device ID. Index: ifIndex.deviceIndex"""
    results = []
    for i, (local_intf, neighbor_host, _) in enumerate(neighbors):
        port_idx = _resolve_local_port_idx(local_intf, interfaces)
        oid = f"{CISCO_CDP_CACHE_DEVICE_ID}.{port_idx}.{i + 1}"
        results.append((oid, neighbor_host))
    return results


def _mock_cdp_device_port(
    interfaces: list[tuple[str, int, int]],
    neighbors: list[tuple[str, str, str]],
) -> list[tuple[str, str]]:
    results = []
    for i, (local_intf, _, remote_intf) in enumerate(neighbors):
        port_idx = _resolve_local_port_idx(local_intf, interfaces)
        oid = f"{CISCO_CDP_CACHE_DEVICE_PORT}.{port_idx}.{i + 1}"
        results.append((oid, remote_intf))
    return results


# ── Cisco entity sensor mock (transceiver) ────────────────────────

def _mock_cisco_sensor(
    oid_prefix: str,
    interfaces: list[tuple[str, int, int]],
    rng: _random.Random,
) -> list[tuple[str, str]]:
    """Mock CISCO-ENTITY-SENSOR-MIB for transceiver DOM.

    For simplicity, we create 4 sensors per transceiver port:
    entity 1001=temp, 1002=voltage, 1003=tx_power, 1004=rx_power
    """
    from app.snmp.oid_maps import (
        CISCO_ENT_SENSOR_PRECISION,
        CISCO_ENT_SENSOR_SCALE,
        CISCO_ENT_SENSOR_TYPE,
        CISCO_ENT_SENSOR_VALUE,
    )

    uplink = interfaces[-2]  # Te1/1/1 or Eth1/49
    # Sensor entity indices: 1001=temp, 1002=voltage, 1003=tx, 1004=rx
    sensors = {
        1001: {"type": 8, "scale": 9, "precision": 1,
               "value": 350 + rng.randint(0, 150)},      # 35.0-50.0°C
        1002: {"type": 4, "scale": 9, "precision": 3,
               "value": 3300 + rng.randint(0, 200)},      # 3.300-3.500V
        1003: {"type": 14, "scale": 9, "precision": 1,
               "value": -30 + rng.randint(-10, 10)},      # -3.0±1.0 dBm
        1004: {"type": 14, "scale": 9, "precision": 1,
               "value": -80 + rng.randint(-20, 20)},      # -8.0±2.0 dBm
    }

    results: list[tuple[str, str]] = []
    for entity_idx, s in sensors.items():
        if oid_prefix == CISCO_ENT_SENSOR_VALUE:
            results.append((f"{oid_prefix}.{entity_idx}", str(s["value"])))
        elif oid_prefix == CISCO_ENT_SENSOR_TYPE:
            results.append((f"{oid_prefix}.{entity_idx}", str(s["type"])))
        elif oid_prefix == CISCO_ENT_SENSOR_SCALE:
            results.append((f"{oid_prefix}.{entity_idx}", str(s["scale"])))
        elif oid_prefix == CISCO_ENT_SENSOR_PRECISION:
            results.append((f"{oid_prefix}.{entity_idx}", str(s["precision"])))

    return results


def _mock_cisco_contained_in(
    interfaces: list[tuple[str, int, int]],
) -> list[tuple[str, str]]:
    """entPhysicalContainedIn: sensor → parent (transceiver module)."""
    # All sensors (1001-1004) contained in parent entity 1000
    prefix = "1.3.6.1.2.1.47.1.1.1.1.4"
    return [
        (f"{prefix}.1001", "1000"),
        (f"{prefix}.1002", "1000"),
        (f"{prefix}.1003", "1000"),
        (f"{prefix}.1004", "1000"),
        (f"{prefix}.1000", "0"),  # root
    ]


def _mock_cisco_entity_name(
    interfaces: list[tuple[str, int, int]],
) -> list[tuple[str, str]]:
    """entPhysicalName for Cisco entities."""
    uplink = interfaces[-2]
    results = [
        (f"{ENT_PHYSICAL_NAME}.1000", uplink[0]),
        (f"{ENT_PHYSICAL_NAME}.1001", f"{uplink[0]} Temperature Sensor"),
        (f"{ENT_PHYSICAL_NAME}.1002", f"{uplink[0]} Voltage Sensor"),
        (f"{ENT_PHYSICAL_NAME}.1003", f"{uplink[0]} Tx Power Sensor"),
        (f"{ENT_PHYSICAL_NAME}.1004", f"{uplink[0]} Rx Power Sensor"),
    ]
    return results
