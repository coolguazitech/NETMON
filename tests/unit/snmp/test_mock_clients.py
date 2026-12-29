"""模擬模式自己產生 Client：MAC 表、Router 的 ARP、Ping 的結果彼此對得起來。"""
from __future__ import annotations

import pytest

from app.core.enums import DeviceType, TenantGroup
from app.services import ping_service
from app.snmp import mock_data
from app.snmp.collectors.arp_table import ArpTableCollector
from app.snmp.engine import SnmpTarget
from app.snmp.mock_engine import MockSnmpEngine
from app.snmp.oid_maps import DOT1D_TP_FDB_PORT, DOT1Q_TP_FDB_PORT

A, B = "10.1.1.1", "10.1.1.2"


@pytest.fixture(autouse=True)
def steady(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mock_data, "_should_fail_this_cycle", lambda ip, fail_rate=0.05: False)
    monkeypatch.setattr(mock_data, "_devices_alongside", lambda ip: [A, B])


def macs_in(rows: list[tuple[str, str]]) -> set[str]:
    return {
        ":".join(f"{int(part):02X}" for part in oid.split(".")[-6:]) for oid, _ in rows
    }


def test_every_device_has_its_own_clients_and_they_do_not_change() -> None:
    a, b = mock_data.mock_client_macs(A), mock_data.mock_client_macs(B)
    assert 4 <= len(a) <= 8 and a == mock_data.mock_client_macs(A)
    assert not set(a) & set(b)
    # 不是群播位址，否則系統不會把它當 Client
    assert all(int(mac[:2], 16) & 1 == 0 for mac in a + b)


def test_the_mac_table_shows_them_on_access_ports() -> None:
    rows = mock_data.mock_walk(A, DOT1Q_TP_FDB_PORT)
    assert macs_in(rows) == set(mock_data.mock_client_macs(A))
    assert all(1 <= int(port) <= 16 for _, port in rows)

    # 逐 VLAN 撈（Cisco IOS）：各 VLAN 合起來是同一批
    per_vlan = [
        row
        for vlan in mock_data._VALID_VLANS
        for row in mock_data.mock_walk(A, DOT1D_TP_FDB_PORT, community=f"c@{vlan}")
    ]
    assert macs_in(per_vlan) == set(mock_data.mock_client_macs(A))
    assert len(per_vlan) == len(rows)


async def test_a_gateway_knows_the_ip_of_every_client_in_the_maintenance() -> None:
    class Cache:
        async def get_ifindex_map(self, ip: str) -> dict[int, str]:
            return {}

    _, entries = await ArpTableCollector().collect(
        SnmpTarget(ip=A, community="c"), DeviceType.HPE, Cache(), MockSnmpEngine(latency=0),
    )
    everyone = mock_data.mock_client_macs(A) + mock_data.mock_client_macs(B)
    assert {e.mac_address for e in entries} == set(everyone)
    assert {e.ip_address for e in entries} == {mock_data.mock_client_ip(m) for m in everyone}
    assert all(mock_data.is_mock_client_ip(e.ip_address) for e in entries)


async def test_ping_is_answered_by_the_mock_only_in_mock_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    clients = [mock_data.mock_client_ip(m) for ip in (A, B) for m in mock_data.mock_client_macs(ip)]
    many = [f"172.16.{n}.{n + 1}" for n in range(200)]

    monkeypatch.setattr(ping_service.settings, "snmp_mock", True)
    result = await ping_service.ping_addresses(TenantGroup.F18, [A, B, *clients, *many])
    assert result[A] and result[B] and set(clients) <= set(result)
    down = [a for a in many if not result[a]]
    assert 5 <= len(down) <= 40  # 大約十分之一的 Client 不通
    assert result == await ping_service.ping_addresses(TenantGroup.F18, [A, B, *clients, *many])

    # 不是模擬模式：照常問 Ping 服務（這裡沒設定網址，所以沒有答案）
    monkeypatch.setattr(ping_service.settings, "snmp_mock", False)
    monkeypatch.setattr(ping_service, "ping_url", lambda tenant_group: None)
    assert await ping_service.ping_addresses(TenantGroup.F18, [A]) == {}


# ── 維修後：消失、搬到別台、換埠 ─────────────────────────────────


@pytest.fixture
def after(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mock_data, "_devices_alongside", lambda ip: [A, B, "10.1.1.3"])
    mock_data.set_mock_phase("after")
    yield
    mock_data.set_mock_phase("before")


def by_number(ip: str) -> dict[int, str]:
    return {int(mac[-2:], 16): mac for mac in mock_data.mock_client_macs(ip)}


def test_after_the_maintenance_one_client_is_gone_one_moved_one_repatched(after) -> None:
    mine, previous = by_number(B), by_number(A)
    mock_data.set_mock_phase("before")
    before = {mac: port for mac, port, _ in mock_data.mock_clients_on(B)}
    mock_data.set_mock_phase("after")
    now = {mac: port for mac, port, _ in mock_data.mock_clients_on(B)}

    assert mine[0] not in now                       # 消失
    assert mine[1] not in now                       # 搬走了…
    assert mine[1] in {m for m, _, _ in mock_data.mock_clients_on("10.1.1.3")}  # …到下一台
    assert previous[1] in now                       # 上一台的搬過來
    assert now[mine[2]] != before[mine[2]]          # 同一台換了埠
    assert all(now[mine[n]] == before[mine[n]] for n in mine if n > 2)
    assert all(1 <= port <= 16 for port in now.values())


def test_a_client_is_never_in_two_places_and_only_the_gone_ones_vanish(after) -> None:
    devices = [A, B, "10.1.1.3"]
    seen = [mac for ip in devices for mac, _, _ in mock_data.mock_clients_on(ip)]
    everyone = [mac for ip in devices for mac in mock_data.mock_client_macs(ip)]
    assert len(seen) == len(set(seen))
    assert set(everyone) - set(seen) == {by_number(ip)[0] for ip in devices}


def test_with_a_single_device_nobody_can_move(after, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mock_data, "_devices_alongside", lambda ip: [A])
    now = {mac for mac, _, _ in mock_data.mock_clients_on(A)}
    assert by_number(A)[1] in now and by_number(A)[0] not in now


def test_gone_clients_leave_the_arp_table_and_stop_answering_ping(after) -> None:
    from app.snmp.oid_maps import IP_NET_TO_MEDIA_PHYS_ADDRESS

    gone, moved = by_number(A)[0], by_number(A)[1]
    arp_ips = {oid.split(".", 11)[-1] for oid, _ in mock_data.mock_walk(A, IP_NET_TO_MEDIA_PHYS_ADDRESS)}
    assert mock_data.mock_client_ip(gone) not in arp_ips
    assert mock_data.mock_client_ip(moved) in arp_ips

    answers = mock_data.mock_ping([mock_data.mock_client_ip(gone), A])
    assert answers == {mock_data.mock_client_ip(gone): False, A: True}
    mock_data.set_mock_phase("before")
    healthy = [
        mock_data.mock_client_ip(mac)
        for mac in by_number(A).values()
        if mock_data._det_hash(mock_data.mock_client_ip(mac), "ping") % 10 != 0
    ]
    assert all(mock_data.mock_ping(healthy).values())


def test_port_state_speed_and_duplex_do_not_flicker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Client 的比對不能被模擬資料自己的雜訊蓋掉：就算遇到故障週期、過了很久，也一樣。"""
    from app.snmp.oid_maps import DOT3_STATS_DUPLEX, IF_HIGH_SPEED, IF_OPER_STATUS

    oids = (IF_OPER_STATUS, IF_HIGH_SPEED, DOT3_STATS_DUPLEX, DOT1Q_TP_FDB_PORT)
    first = [mock_data.mock_walk(A, oid) for oid in oids]
    monkeypatch.setattr(mock_data, "_should_fail_this_cycle", lambda ip, fail_rate=0.05: True)
    monkeypatch.setattr(mock_data.time, "time", lambda: 4_000_000_000.0)
    assert [mock_data.mock_walk(A, oid) for oid in oids] == first
    assert first[3]  # 故障週期也看得到 Client


# ── Uplink：標了 Router 之後，其他設備各有一組 Port-Channel 往上接 ──────


G1, G2, E1, E2 = "10.2.0.1", "10.2.0.2", "10.2.0.11", "10.2.0.12"


@pytest.fixture
def topology(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mock_data, "_mock_topology", lambda ip: ([G1, G2], [E1, E2]))
    yield
    mock_data.set_mock_phase("before")


def test_each_device_goes_up_to_both_gateways_and_both_ends_agree(topology) -> None:
    up = mock_data._get_uplink_neighbors(E2)
    assert [peer for _, peer, _ in up] == [mock_data.mock_hostname(G1), mock_data.mock_hostname(G2)]
    # 兩條都是 Port-Channel 的成員
    ports = mock_data._get_interfaces(mock_data._get_vendor(E2))
    assert [local for local, _, _ in up] == [ports[-3][0], ports[-2][0]]
    # Router 那一端看到的是同一條線
    for local, _, remote in up[:1]:
        assert (remote, mock_data.mock_hostname(E2), local) in mock_data._get_uplink_neighbors(G1)
    assert len(mock_data._get_uplink_neighbors(G1)) == 2  # 兩台各一條


async def test_a_gateway_bundles_the_ports_that_really_go_down(topology) -> None:
    from app.snmp.collectors.channel_group import ChannelGroupCollector
    from app.snmp.oid_maps import IF_NAME

    class Cache:
        async def get_ifindex_map(self, ip: str) -> dict[int, str]:
            return {int(oid.rsplit(".", 1)[1]): name for oid, name in mock_data.mock_walk(ip, IF_NAME)}

    async def channels(ip: str):
        _, found = await ChannelGroupCollector().collect(
            SnmpTarget(ip=ip, community="c"), DeviceType.HPE, Cache(), MockSnmpEngine(latency=0),
        )
        return {c.interface_name: c for c in found}

    down_ports = {local for local, _, _ in mock_data._get_uplink_neighbors(G1)}
    gateway = await channels(G1)
    assert len(gateway) == 2  # 兩台下游設備各一組
    assert {m for c in gateway.values() for m in c.members} == down_ports
    assert all(c.status == "up" for c in gateway.values())

    edge = await channels(E1)
    assert len(edge) == 1 and len(next(iter(edge.values())).members) == 2

    # 維修後第一台掉了往第二台 Router 的那條：那台 Router 的那一組整組 down
    mock_data.set_mock_phase("after")
    statuses = sorted(c.status for c in (await channels(G2)).values())
    assert statuses == ["down", "up"]
    assert all(c.status == "up" for c in (await channels(G1)).values())


def test_a_single_gateway_gets_both_members_on_different_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mock_data, "_mock_topology", lambda ip: ([G1], [E1, E2]))
    up = mock_data._get_uplink_neighbors(E2)
    assert len(up) == 2 and len({remote for _, _, remote in up}) == 2
    assert len({local for local, _, _ in mock_data._get_uplink_neighbors(G1)}) == 4
    assert [len(members) for _, _, members in mock_data._mock_lags(G1)] == [2, 2]


def test_the_third_device_is_wired_wrongly_on_purpose(monkeypatch: pytest.MonkeyPatch) -> None:
    third = "10.9.9.30"
    monkeypatch.setattr(mock_data, "_mock_topology", lambda ip: ([G1, G2], [E1, E2, third]))
    up = mock_data._get_uplink_neighbors(third)
    # 第一條照常接到 Router，第二條接到旁邊那台；那一台也看得到它
    assert [name for _, name, _ in up] == [mock_data.mock_hostname(G1), mock_data.mock_hostname(E2)]
    assert mock_data.mock_hostname(third) in {name for _, name, _ in mock_data._get_uplink_neighbors(E2)}
    # 前兩台不受影響，Router 也不會多一組接到它第二條的 Port-Channel
    assert [name for _, name, _ in mock_data._get_uplink_neighbors(E1)] == [
        mock_data.mock_hostname(G1), mock_data.mock_hostname(G2),
    ]
    assert len(mock_data._mock_lags(G1)) == 3 and len(mock_data._mock_lags(G2)) == 2


def test_without_a_gateway_there_is_no_topology(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mock_data, "_mock_topology", lambda ip: ([], [E1, E2]))
    assert mock_data._get_uplink_neighbors(E1) == mock_data._DEFAULT_NEIGHBORS


def test_after_the_maintenance_the_first_device_has_lost_one_uplink(topology) -> None:
    from app.snmp.oid_maps import DOT3AD_AGG_PORT_ACTOR_OPER_STATE

    before = mock_data.mock_walk(E1, DOT3AD_AGG_PORT_ACTOR_OPER_STATE)
    mock_data.set_mock_phase("after")
    assert len(mock_data._get_uplink_neighbors(E1)) == 1
    assert len(mock_data._get_uplink_neighbors(E2)) == 2
    assert len(mock_data._get_uplink_neighbors(G2)) == 1  # Router 那端也看不到了
    after = mock_data.mock_walk(E1, DOT3AD_AGG_PORT_ACTOR_OPER_STATE)
    assert after != before and after[0] == before[0]  # 第二個成員不同步了


def test_only_one_device_keeps_collecting_interface_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.snmp.oid_maps import IF_IN_ERRORS

    monkeypatch.setattr(mock_data, "_mock_topology", lambda ip: ([G1, G2], [E1, E2]))

    def counters(ip: str, minute: int) -> list[int]:
        monkeypatch.setattr(mock_data.time, "time", lambda: minute * 60.0)
        return [int(v) for _, v in mock_data.mock_walk(ip, IF_IN_ERRORS)]

    # 計數器不會自己亂跳：大多數設備隔多久都一樣
    for ip in (G1, G2, E1):
        assert counters(ip, 1000) == counters(ip, 1090)
    # 第二台非 Router 的第一個埠一直在長，其他埠不動
    before, after = counters(E2, 1000), counters(E2, 1090)
    assert after[0] - before[0] == 90 and after[1:] == before[1:]
