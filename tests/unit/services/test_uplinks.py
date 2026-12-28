"""Uplinks: listed per device as collected, confirmed by hand, re-asked when they change."""
from __future__ import annotations

from typing import Any

import pytest

from app.core import roles
from app.db.models import CollectionError, MacTableRecord, PortChannelRecord
from app.services import acceptance, inventory, links

from .test_acceptance import MID, add_device, db, neighbor, put, state_of  # noqa: F401

pytest.importorskip("aiosqlite")

RT1 = "S1-L1_A-M1-0-1-RT-X"
RT2 = "S1-L1_A-M1-0-2-RT-X"
AGG1 = "S1-L1_B-M2-0-11-AGG-X"
AGG2 = "S1-L1_B-M2-0-12-AGG-X"
EDGE = "S1-L1_C-M3-0-21-EDGE-Y"
TOR = "S1-L1_C-M3-0-22-TOR-Y"


def channel(name: str, *members: str, down: tuple[str, ...] = ()) -> PortChannelRecord:
    return PortChannelRecord(
        interface_name=name, status="up", members=list(members),
        member_status={m: ("down" if m in down else "up") for m in members},
    )


def entry(view: dict[str, Any], device: str) -> dict[str, Any]:
    return next(d for d in view["devices"] if d["device"] == device)


def listed(view: dict[str, Any]) -> set[str]:
    return {d["device"] for d in view["devices"]}


def members(found: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (g["port_channel"], m["local"], m["peer"], m["remote"], m["uplink"])
        for g in found["groups"] for m in g["members"]
    ]


# ── 角色 ─────────────────────────────────────────────────────────


def test_role_is_read_from_a_well_formed_name_only() -> None:
    assert roles.role_of(RT1) == "RT"
    assert roles.role_of(AGG1.lower() + ".example.com") == "AGG"
    assert roles.role_of(TOR) == "TOR" and roles.is_access(EDGE)
    for name in (None, "", "core-1", "S1-L1-M1-0-1-RT", "S1-L1-M1-0-1-CORE-X", "S1--M1-0-1-RT-X"):
        assert roles.role_of(name) is None, name
    assert roles.rank_of(RT1) < roles.rank_of(AGG1) < roles.rank_of(EDGE) == roles.rank_of(TOR)


async def named_tree(s) -> dict[str, Any]:
    """RT 一對 ─ AGG 一對（MLAG）─ EDGE；沒有任何設備被標成 Gateway。"""
    d = {
        name: await add_device(s, name, f"10.0.3.{index}")
        for index, name in enumerate((RT1, RT2, AGG1, AGG2, EDGE), start=1)
    }
    for agg in (AGG1, AGG2):
        await put(s, d[agg], "get_uplink_lldp", [
            neighbor("Te1/0/49", RT1, "Te1/0/1"), neighbor("Te1/0/50", RT2, "Te1/0/1"),
            neighbor("Te1/0/47", AGG2 if agg == AGG1 else AGG1, "Te1/0/47"),
            neighbor("Te1/0/1", EDGE, "Te1/0/49" if agg == AGG1 else "Te1/0/50"),
        ])
        await put(s, d[agg], "get_channel_group", [
            channel("Po1", "Te1/0/49", "Te1/0/50"), channel("Po100", "Te1/0/47"),
            channel("Po131", "Te1/0/1"),
        ])
    await put(s, d[EDGE], "get_uplink_lldp", [
        neighbor("Te1/0/49", AGG1, "Te1/0/1"), neighbor("Te1/0/50", AGG2, "Te1/0/1"),
        neighbor("Gi1/0/9", "ap-1"),
    ])
    await put(s, d[EDGE], "get_channel_group", [channel("Po1", "Te1/0/49", "Te1/0/50")])
    for rt in (RT1, RT2):
        await put(s, d[rt], "get_uplink_lldp", [
            neighbor("Te1/0/1", AGG1, "Te1/0/49"), neighbor("Te1/0/2", AGG2, "Te1/0/49"),
        ])
    return d


async def test_roles_decide_who_is_upstream_without_any_gateway_marked(db):
    async with db() as s:
        await named_tree(s)
        await s.commit()
        view = await links.uplink_overview(s, MID)

    # 最上層不列；其他每台一張，以 Port-Channel 為單位
    assert listed(view) == {AGG1, AGG2, EDGE} and view["gateways"] == 2
    assert members(entry(view, AGG1)) == [
        ("Po1", "Te1/0/49", RT1, "Te1/0/1", True),
        ("Po1", "Te1/0/50", RT2, "Te1/0/1", True),
    ]
    edge = entry(view, EDGE)
    assert members(edge) == [
        ("Po1", "Te1/0/49", AGG1, "Te1/0/1", True),
        ("Po1", "Te1/0/50", AGG2, "Te1/0/1", True),
    ]
    assert (edge["role"], edge["uplink_count"], edge["state"], edge["reason"]) == (
        "EDGE", 2, "pass", "",   # 系統看不出問題的自動通過
    )
    assert edge["confirmable"] is True and edge["confirmed"] is None and edge["auto"] is True


async def test_an_upstream_outside_the_inventory_is_still_recognised_by_its_name(db):
    async with db() as s:
        tor = await add_device(s, TOR, "10.0.3.9")
        await put(s, tor, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1 + ".example.com", "Te1/0/7"), neighbor("Gi1/0/3", "server-9"),
        ])
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert members(entry(view, TOR)) == [(None, "Te1/0/49", AGG1 + ".example.com", "Te1/0/7", True)]


async def test_every_member_of_an_uplink_port_channel_is_shown_as_it_is(db):
    async with db() as s:
        d = await named_tree(s)
        # 第三個成員沒有鄰居、第四個接到一台不是上游的設備
        await put(s, d[EDGE], "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Te1/0/1"), neighbor("Te1/0/50", AGG2, "Te1/0/1"),
            neighbor("Te1/0/52", TOR, "Te1/0/52"),
        ])
        await put(s, d[EDGE], "get_channel_group", [
            channel("Po1", "Te1/0/49", "Te1/0/50", "Te1/0/51", "Te1/0/52", down=("Te1/0/51",)),
        ])
        await s.commit()
        edge = entry(await links.uplink_overview(s, MID), EDGE)

    assert members(edge)[2:] == [
        ("Po1", "TE1/0/51", None, "", False), ("Po1", "Te1/0/52", TOR, "Te1/0/52", False),
    ]
    assert [m["up"] for m in edge["groups"][0]["members"]] == [True, True, False, True]
    assert edge["uplink_count"] == 2


# ── 名稱看不出角色：從 Gateway 往外推 ────────────────────────────


async def chain(s) -> dict[str, Any]:
    d = {
        "core": await add_device(s, "core", "10.0.2.1", is_gateway=True),
        "dist": await add_device(s, "dist", "10.0.2.2"),
        "edge": await add_device(s, "edge", "10.0.2.3"),
    }
    await put(s, d["core"], "get_uplink_lldp", [neighbor("Te1/1/1", "dist")])
    await put(s, d["dist"], "get_uplink_lldp", [
        neighbor("Te1/1/1", "core", "Te1/1/1"), neighbor("Te1/1/2", "edge", "Te1/1/1"),
    ])
    await put(s, d["edge"], "get_uplink_lldp", [
        neighbor("Te1/1/1", "dist", "Te1/1/2"), neighbor("Gi1/0/9", "ap-1"),
    ])
    return d


async def test_unnamed_devices_use_the_distance_from_the_gateway(db):
    async with db() as s:
        await chain(s)
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert listed(view) == {"dist", "edge"}
    assert members(entry(view, "dist")) == [(None, "Te1/1/1", "core", "Te1/1/1", True)]
    assert members(entry(view, "edge")) == [(None, "Te1/1/1", "dist", "Te1/1/2", True)]


async def test_mlag_peers_are_one_layer_and_the_peer_link_is_not_an_uplink(db):
    async with db() as s:
        d = {
            name: await add_device(s, name, f"10.0.1.{index}", is_gateway=name == "c1")
            for index, name in enumerate(("a1", "a2", "c1", "c2"), start=1)
        }
        for name, peers in (("a1", ("c1", "c2")), ("a2", ("c1", "c2")),
                            ("c1", ("a1", "a2")), ("c2", ("a1", "a2"))):
            other = {"a1": "a2", "a2": "a1", "c1": "c2", "c2": "c1"}[name]
            await put(s, d[name], "get_uplink_lldp", [
                neighbor("Te1/1/1", peers[0]), neighbor("Te1/1/2", peers[1]),
                neighbor("Te1/1/3", other),
            ])
            await put(s, d[name], "get_channel_group", [
                channel("Po10", "Te1/1/1", "Te1/1/2"), channel("Po100", "Te1/1/3"),
            ])
        await s.commit()
        view = await links.uplink_overview(s, MID)

    # c2 只是沒被標成 Gateway：它和 c1 是一對，不會被當成 c1 的下游
    assert listed(view) == {"a1", "a2"} and view["unmarked_gateways"] == ["c2"]
    assert [m[2] for m in members(entry(view, "a1"))] == ["c1", "c2"]


async def test_an_outside_peer_on_the_busiest_mac_port_is_taken_as_the_uplink(db):
    async with db() as s:
        edge = await add_device(s, "edge", "10.0.4.1")
        await put(s, edge, "get_uplink_lldp", [
            neighbor("Te1/1/1", "outside-core"), neighbor("Gi1/0/5", "phone-1"),
        ])
        await put(s, edge, "get_mac_table", [
            MacTableRecord(mac_address=f"00:00:00:00:00:0{n}", interface_name="Te1/1/1", vlan_id=1)
            for n in range(1, 6)
        ] + [MacTableRecord(mac_address="00:00:00:00:00:99", interface_name="Gi1/0/5", vlan_id=1)])
        await s.commit()
        found = entry(await links.uplink_overview(s, MID), "edge")

    assert [m[2] for m in members(found)] == ["outside-core"]


async def test_devices_with_no_uplink_say_so_and_cannot_be_confirmed(db):
    async with db() as s:
        d = await chain(s)
        lonely = await add_device(s, "lonely", "10.0.2.9")
        await put(s, lonely, "get_uplink_lldp", [neighbor("Gi1/0/1", "phone-7")])
        await s.commit()
        view = await links.uplink_overview(s, MID)
        updated = await links.confirm_uplinks(s, MID, [lonely.id], True, "pm")

        d["core"].is_gateway = False
        await s.commit()
        none = await links.uplink_overview(s, MID)

    found = entry(view, "lonely")
    assert (found["state"], found["confirmable"], updated) == ("pending", False, 0)
    assert "沒有看到任何 UPLINK" in found["reason"]
    assert links.counts(view["devices"])["no_upstream"] == 1
    assert entry(none, "edge")["reason"] == "還沒指定閘道，無法判斷它的上游"


# ── 核對、通過、變了退回 ─────────────────────────────────────────


async def test_confirming_passes_and_any_change_asks_again(db):
    async with db() as s:
        d = await named_tree(s)
        await s.commit()
        assert await links.confirm_uplinks(s, MID, [d[EDGE].id, d[AGG1].id], True, "pm") == 2
        confirmed = await links.uplink_overview(s, MID)

        # 少了一條；另一條換到別的埠
        await put(s, d[EDGE], "get_uplink_lldp", [neighbor("Te1/0/49", AGG1, "Te1/0/5")])
        await s.commit()
        changed = await links.uplink_overview(s, MID)
        report = await acceptance.evaluate(s, MID)

        await links.confirm_uplinks(s, MID, [d[EDGE].id], True, "pm")
        again = await links.uplink_overview(s, MID)
        await links.confirm_uplinks(s, MID, [d[EDGE].id], False, "pm")
        cancelled = await links.uplink_overview(s, MID)

    assert (entry(confirmed, EDGE)["state"], entry(confirmed, EDGE)["confirmed"]["by"]) == ("pass", "pm")
    edge = entry(changed, EDGE)
    assert edge["state"] == "pending" and edge["reason"].startswith("跟確認時不一樣：")
    assert edge["changes"] == [
        f"少了 Te1/0/49 → {AGG1} Te1/0/1（Po1）",
        f"少了 Te1/0/50 → {AGG2} Te1/0/1（Po1）",
        f"多了 Te1/0/49 → {AGG1} Te1/0/5（Po1）",
        "多了 TE1/0/50 → 沒有鄰居（Po1）",
    ]
    assert entry(changed, AGG1)["state"] == "pass"   # 別台不受影響
    # 畫面要標在表格上的：少掉的兩條、現在多出來的兩條
    assert [(m["local"], m["remote"]) for m in edge["removed"]] == [
        ("Te1/0/49", "Te1/0/1"), ("Te1/0/50", "Te1/0/1"),
    ]
    assert [m["added"] for g in edge["groups"] for m in g["members"]] == [True, True]
    assert links.counts(changed["devices"]) == {
        "confirmed": 1, "to_confirm": 1, "changed": 1, "no_upstream": 0,
        "rejected": 0, "suspect": 0,
    }
    assert state_of(report, "uplink", EDGE)[0] == "pending"
    assert state_of(report, "uplink", AGG1) is None or state_of(report, "uplink", AGG1)[0] == "pass"
    assert "port_channel" not in report["checks"]
    assert entry(again, EDGE)["state"] == "pass" and entry(again, EDGE)["changes"] == []
    assert entry(cancelled, EDGE)["confirmed"] is None


async def test_a_different_spelling_of_the_same_link_is_not_a_change(db):
    async with db() as s:
        d = await named_tree(s)
        await s.commit()
        await links.confirm_uplinks(s, MID, [d[EDGE].id], True, "pm")
        await put(s, d[EDGE], "get_uplink_lldp", [
            neighbor("TenGigabitEthernet1/0/49", AGG1.lower() + ".example.com", "TenGigabitEthernet1/0/1"),
            neighbor("Te1/0/50", AGG2, "Te1/0/1"),
        ])
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert entry(view, EDGE)["state"] == "pass"


async def test_old_data_is_neither_compared_nor_confirmable(db):
    async with db() as s:
        d = await named_tree(s)
        await s.commit()
        await links.confirm_uplinks(s, MID, [d[EDGE].id], True, "pm")

        d[EDGE].is_reachable = False
        s.add(CollectionError(
            maintenance_id=MID, collection_type="get_uplink_lldp",
            switch_hostname=AGG1, error_message="timeout",
        ))
        await s.commit()
        view = await links.uplink_overview(s, MID)
        updated = await links.confirm_uplinks(s, MID, [d[EDGE].id, d[AGG1].id], True, "pm")

    assert (entry(view, EDGE)["state"], entry(view, EDGE)["reason"]) == ("pending", "設備連不到，無法判定")
    assert entry(view, AGG1)["reason"] == "這次沒撈到鄰居資料，無法判定"
    assert entry(view, AGG1)["groups"] == [] and updated == 0


async def test_devices_leaving_are_not_listed(db):
    async with db() as s:
        d = await named_tree(s)
        d[EDGE].in_acceptance = False
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert listed(view) == {AGG1, AGG2}


async def test_a_device_the_user_skipped_is_no_longer_counted_as_waiting(db):
    async with db() as s:
        d = await chain(s)
        lonely = await add_device(s, "lonely", "10.0.2.9")
        await put(s, lonely, "get_uplink_lldp", [neighbor("Gi1/0/1", "phone-7")])
        lonely.ignored_checks = ["uplink"]
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert entry(view, "lonely")["ignored"] is True and entry(view, "edge")["ignored"] is False
    assert links.counts(view["devices"]) == {
        "confirmed": 0, "to_confirm": 2, "changed": 0, "no_upstream": 0,
        "rejected": 0, "suspect": 0,
    }
    assert len(d) == 3


async def test_ports_that_face_another_switch_are_known_with_their_direction(db):
    async with db() as s:
        d = await named_tree(s)
        await s.commit()
        ports = await links.switch_ports(s, MID)

    def of(name: str) -> dict[str, str]:
        return ports[d[name].id]

    n = links._norm
    # 往上層、MLAG 互連是 up；往下層的交換器是 down；Port-Channel 跟著成員走
    assert of(AGG1) == {
        n("Te1/0/49"): "up", n("Te1/0/50"): "up", n("Po1"): "up",
        n("Te1/0/47"): "up", n("Po100"): "up",
        n("Te1/0/1"): "down", n("Po131"): "down",
    }
    # 接 AP 的埠不算：那是客戶端的埠
    assert of(EDGE) == {n("Te1/0/49"): "up", n("Te1/0/50"): "up", n("Po1"): "up"}
    assert of(RT1) == {n("Te1/0/1"): "down", n("Te1/0/2"): "down"}


# ── 上游對、可疑程度、不通過、追蹤 ───────────────────────────────

AGG3 = "S1-L1_B-M2-0-13-AGG-X"
AGG4 = "S1-L1_B-M2-0-14-AGG-X"


def codes(found: dict[str, Any]) -> set[str]:
    return {f["code"] for f in found["findings"]}


async def two_blocks(s, edges: int = 4) -> dict[str, Any]:
    """RT 一對，下面兩對 AGG，每對 AGG 下面各有幾台 EDGE（名稱 E<對>-<n>）。"""
    d = {
        name: await add_device(s, name, f"10.0.4.{index}")
        for index, name in enumerate((RT1, RT2, AGG1, AGG2, AGG3, AGG4), start=1)
    }
    below: dict[str, list[Any]] = {name: [] for name in (AGG1, AGG2, AGG3, AGG4)}
    for block, (left, right) in enumerate(((AGG1, AGG2), (AGG3, AGG4)), start=1):
        for n in range(1, edges + 1):
            name = f"S1-L1_C-M3-{block}-{n}-EDGE-Y"
            d[name] = await add_device(s, name, f"10.0.{4 + block}.{n}")
            await put(s, d[name], "get_uplink_lldp", [
                neighbor("Te1/0/49", left, f"Gi1/0/{n}"), neighbor("Te1/0/50", right, f"Gi1/0/{n}"),
            ])
            await put(s, d[name], "get_channel_group", [channel("Po1", "Te1/0/49", "Te1/0/50")])
            below[left].append(neighbor(f"Gi1/0/{n}", name, "Te1/0/49"))
            below[right].append(neighbor(f"Gi1/0/{n}", name, "Te1/0/50"))
    for agg in (AGG1, AGG2, AGG3, AGG4):
        await put(s, d[agg], "get_uplink_lldp", [
            neighbor("Te1/0/49", RT1, "Te1/0/1"), neighbor("Te1/0/50", RT2, "Te1/0/1"),
            *below[agg],
        ])
        await put(s, d[agg], "get_channel_group", [channel("Po1", "Te1/0/49", "Te1/0/50")])
    return d


def edge_name(block: int, n: int) -> str:
    return f"S1-L1_C-M3-{block}-{n}-EDGE-Y"


async def test_pairs_are_proposed_from_the_wiring_and_confirmed_by_the_user(db):
    async with db() as s:
        d = await two_blocks(s)
        await s.commit()
        before = await links.uplink_overview(s, MID)
        pairs = {tuple(p["device_ids"]): p for p in before["pairs"]}
        first = (d[AGG1].id, d[AGG2].id)

        assert await links.set_upstream_pair(s, MID, list(first), True) == 2
        assert await links.set_upstream_pair(s, MID, list(first), True) == 0
        assert await links.set_upstream_pair(s, MID, [999999], True) == 0
        after = await links.uplink_overview(s, MID)

        # 改成另一種配法：原本那一對整對解散
        assert await links.set_upstream_pair(s, MID, [d[AGG1].id, d[AGG3].id], True) == 2
        moved = {tuple(p["device_ids"]) for p in (await links.uplink_overview(s, MID))["pairs"] if p["confirmed"]}
        assert await links.set_upstream_pair(s, MID, [d[AGG1].id], False) == 2

    # 候選：四台 EDGE 的 Port-Channel 同時接到的兩台是一對；最上層也是一對
    assert not any(p["confirmed"] for p in pairs.values())
    assert (pairs[first]["shared"], pairs[first]["downstream"]) == (4, 4)
    assert (d[AGG3].id, d[AGG4].id) in pairs and (d[RT1].id, d[RT2].id) in pairs
    # 還沒有人確認：系統先照自己推測的那一對來判，接對的就是正常
    edge = entry(before, edge_name(1, 1))
    assert (edge["level"], codes(edge)) == ("ok", set())
    assert entry(before, edge_name(2, 1))["level"] == "ok"
    edge = entry(after, edge_name(1, 1))
    assert (edge["level"], edge["score"], edge["findings"]) == ("ok", 0, [])
    # 另一對沒人確認，一樣照推測的判
    assert entry(after, edge_name(2, 1))["level"] == "ok"
    assert [p["confirmed"] for p in after["pairs"]][0] is True
    assert moved == {(d[AGG1].id, d[AGG3].id)}


async def test_a_device_wired_to_two_different_pairs_is_suspect(db):
    async with db() as s:
        d = await two_blocks(s)
        wrong = d[edge_name(1, 2)]
        # 第二條接到別的那一對去了，而且那邊沒有回報它
        await put(s, wrong, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/2"), neighbor("Te1/0/50", AGG3, "Gi1/0/9"),
        ])
        await links.set_upstream_pair(s, MID, [d[AGG1].id, d[AGG2].id], True)
        await links.set_upstream_pair(s, MID, [d[AGG3].id, d[AGG4].id], True)
        await s.commit()
        view = await links.uplink_overview(s, MID)

    found = entry(view, edge_name(1, 2))
    assert found["level"] == "suspect" and {"split", "unseen_back"} <= codes(found)
    assert "2 個不同的上游對" in next(f["text"] for f in found["findings"] if f["code"] == "split")
    # 畫面要標的那一格：沒被對面回報的是第二條的對端
    back = next(f for f in found["findings"] if f["code"] == "unseen_back")
    assert (back["ports"], back["where"]) == (["Te1/0/50"], "peer")
    split = next(f for f in found["findings"] if f["code"] == "split")
    assert split["where"] == "peer" and set(split["ports"]) == {"Te1/0/49", "Te1/0/50"}
    # 最可疑的排最前面；確認過的不會因為這台接錯而被併成一對
    assert view["devices"][0]["device"] == edge_name(1, 2)
    assert {tuple(p["device_ids"]) for p in view["pairs"] if p["confirmed"]} == {
        (d[AGG1].id, d[AGG2].id), (d[AGG3].id, d[AGG4].id),
    }
    assert links.counts(view["devices"])["suspect"] == 1
    assert entry(view, edge_name(1, 1))["level"] == "ok"


async def test_a_miswired_device_is_suspect_before_anyone_confirms_a_pair(db):
    async with db() as s:
        d = await two_blocks(s)
        await put(s, d[edge_name(1, 2)], "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/2"), neighbor("Te1/0/50", AGG3, "Gi1/0/9"),
        ])
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert not any(p["confirmed"] for p in view["pairs"])
    found = entry(view, edge_name(1, 2))
    assert found["level"] == "suspect" and "split" in codes(found)
    assert entry(view, edge_name(1, 1))["level"] == "ok"
    # 接錯的那一台不會把兩對拆散重配
    assert {(d[AGG1].id, d[AGG2].id), (d[AGG3].id, d[AGG4].id)} <= {
        tuple(p["device_ids"]) for p in view["pairs"]
    }


async def test_two_upstreams_without_a_shared_port_channel_are_still_proposed_as_a_pair(db):
    async with db() as s:
        d = {
            name: await add_device(s, name, f"10.0.5.{index}")
            for index, name in enumerate((RT1, AGG1, AGG2, EDGE, TOR), start=1)
        }
        for agg in (AGG1, AGG2):
            await put(s, d[agg], "get_uplink_lldp", [
                neighbor("Te1/0/49", RT1, "Te1/0/1"),
                neighbor("Te1/0/1", EDGE, "Te1/0/49"), neighbor("Te1/0/2", TOR, "Te1/0/49"),
            ])
        for leaf in (EDGE, TOR):
            # 兩條各自獨立，沒有綁成一組
            await put(s, d[leaf], "get_uplink_lldp", [
                neighbor("Te1/0/49", AGG1, "Te1/0/1"), neighbor("Te1/0/50", AGG2, "Te1/0/1"),
            ])
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert (d[AGG1].id, d[AGG2].id) in {tuple(p["device_ids"]) for p in view["pairs"]}
    assert "split" not in codes(entry(view, EDGE))


async def test_a_rejected_uplink_remembers_which_neighbour_it_should_have(db):
    async with db() as s:
        d = await two_blocks(s, edges=1)
        edge = d[edge_name(1, 1)]
        channel_name = entry(await links.uplink_overview(s, MID), edge.hostname)["groups"][0]["port_channel"]
        wanted = [{"port_channel": channel_name, "peer": AGG3}]
        assert await links.confirm_uplinks(s, MID, [edge.id], True, "pm", "fail", wanted) == 1
        rejected = await links.uplink_overview(s, MID)

        # 之後那一台出現在這一組裡
        await put(s, edge, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/1"), neighbor("Te1/0/50", AGG3, "Gi1/0/1"),
        ])
        await s.commit()
        arrived = await links.uplink_overview(s, MID)

        # 「目前都沒看到正確的鄰居」也記得住；通過時不留
        nothing = [{"port_channel": channel_name, "peer": None}]
        await links.confirm_uplinks(s, MID, [edge.id], True, "pm", "fail", nothing)
        unseen = await links.uplink_overview(s, MID)
        await links.confirm_uplinks(s, MID, [edge.id], True, "pm")
        passed = await links.uplink_overview(s, MID)

    found = entry(rejected, edge.hostname)
    assert found["state"] == "fail" and found["expected"] == wanted
    assert AGG1 in found["neighbors"] and AGG3 in rejected["inventory"]
    found = entry(arrived, edge.hostname)
    assert found["state"] == "pending" and found["reason"] == f"你指定的鄰居 {AGG3} 出現了，請重新核對"
    assert entry(unseen, edge.hostname)["expected"] == nothing
    assert entry(passed, edge.hostname)["expected"] == []


async def test_things_worth_a_look_are_named(db):
    async with db() as s:
        d = await two_blocks(s)
        single, down, outside = d[edge_name(1, 1)], d[edge_name(1, 2)], d[edge_name(1, 3)]
        await put(s, single, "get_uplink_lldp", [neighbor("Te1/0/49", AGG1, "Gi1/0/1")])
        await put(s, single, "get_channel_group", [channel("Po1", "Te1/0/49")])
        await put(s, down, "get_channel_group", [
            channel("Po1", "Te1/0/49", "Te1/0/50", down=("Te1/0/50",)),
        ])
        await put(s, outside, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/3"), neighbor("Te1/0/50", "S9-L1_B-M2-0-99-AGG-X", "Gi1/0/3"),
        ])
        await links.set_upstream_pair(s, MID, [d[AGG1].id, d[AGG2].id], True)
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert codes(entry(view, edge_name(1, 1))) == {"single", "unlike_peers"}
    assert codes(entry(view, edge_name(1, 2))) == {"member_down"}
    assert codes(entry(view, edge_name(1, 3))) == {"outside"}
    assert all(entry(view, edge_name(1, n))["level"] == "watch" for n in (1, 2, 3))
    assert entry(view, edge_name(1, 4))["level"] == "ok"


async def test_rejecting_fails_the_check_until_the_wiring_changes(db):
    async with db() as s:
        d = await two_blocks(s, edges=1)
        edge = d[edge_name(1, 1)]
        assert await links.confirm_uplinks(s, MID, [edge.id], True, "pm", "fail") == 1
        rejected = await links.uplink_overview(s, MID)
        report = await acceptance.evaluate(s, MID)

        await put(s, edge, "get_uplink_lldp", [neighbor("Te1/0/49", AGG1, "Gi1/0/1")])
        await s.commit()
        rewired = await links.uplink_overview(s, MID)
        assert await links.confirm_uplinks(s, MID, [edge.id], False, "pm") == 1
        cleared = await links.uplink_overview(s, MID)

    found = entry(rejected, edge.hostname)
    assert (found["state"], found["reason"]) == ("fail", "你判定不通過")
    assert links.counts(rejected["devices"])["rejected"] == 1
    assert state_of(report, "uplink", edge.hostname)[0] == "fail"
    assert report["checks"]["uplink"]["fail_count"] == 1
    # 沒指定正確的鄰居、直接判不通過的：接線變了但系統還看得出問題，就還是不通過
    assert (entry(rewired, edge.hostname)["state"], entry(rewired, edge.hostname)["reason"]) == (
        "fail", "你判定不通過")
    assert entry(rewired, edge.hostname)["changes"]
    assert entry(cleared, edge.hostname)["confirmed"] is None


async def test_a_plain_rejection_passes_by_itself_once_nothing_looks_wrong(db):
    """例如埠 down：不用選正確的設備，直接不通過；之後修好、系統看不出問題就自己通過。"""
    async with db() as s:
        d = await two_blocks(s)
        edge = d[edge_name(1, 1)]
        both = [neighbor("Te1/0/49", AGG1, "Gi1/0/1"), neighbor("Te1/0/50", AGG2, "Gi1/0/1")]
        await put(s, edge, "get_uplink_lldp", both[:1])   # 一條沒起來
        await s.commit()
        broken = await links.uplink_overview(s, MID)
        assert await links.confirm_uplinks(s, MID, [edge.id], True, "pm", "fail", []) == 1
        rejected = await links.uplink_overview(s, MID)

        await put(s, edge, "get_uplink_lldp", both[1:])   # 換成另一條沒起來：還是有問題
        await s.commit()
        still = await links.uplink_overview(s, MID)

        await put(s, edge, "get_uplink_lldp", both)       # 修好了
        await s.commit()
        fixed = await links.uplink_overview(s, MID)
        report = await acceptance.evaluate(s, MID)

    assert entry(broken, edge.hostname)["state"] == "pending"
    assert (entry(rejected, edge.hostname)["state"], entry(rejected, edge.hostname)["expected"]) == ("fail", [])
    assert (entry(still, edge.hostname)["state"], entry(still, edge.hostname)["reason"]) == (
        "fail", "你判定不通過")
    found = entry(fixed, edge.hostname)
    assert (found["state"], found["auto"], found["reason"]) == ("pass", True, "")
    assert "_recheck" not in found
    assert report["checks"]["uplink"]["fail_count"] == 0


async def test_tracked_devices_stay_on_top(db):
    async with db() as s:
        d = await two_blocks(s)
        last = d[edge_name(2, 4)]
        assert await links.track_uplinks(s, MID, [last.id, 999999], True) == 1
        assert await links.track_uplinks(s, MID, [last.id], True) == 0
        await links.confirm_uplinks(s, MID, [last.id], True, "pm")
        view = await links.uplink_overview(s, MID)
        assert await links.track_uplinks(s, MID, [last.id], False) == 1
        after = await links.uplink_overview(s, MID)

    # 通過了還是置頂，直到取消追蹤
    assert (view["devices"][0]["device"], view["devices"][0]["tracked"]) == (last.hostname, True)
    assert after["devices"][-1]["device"] == last.hostname and not after["devices"][-1]["tracked"]


class FakeAi:
    def __init__(self, reply: str = "") -> None:
        self.reply = reply
        self.asked: list[list[dict[str, str]]] = []

    async def chat(self, messages: list[dict[str, str]]) -> str:
        self.asked.append(messages)
        return self.reply


async def test_ai_explains_suspect_devices_without_seeing_any_name(db):
    async with db() as s:
        d = await two_blocks(s)
        wrong = d[edge_name(1, 2)]
        await put(s, wrong, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/2"), neighbor("Te1/0/50", AGG3, "Gi1/0/9"),
        ])
        await links.set_upstream_pair(s, MID, [d[AGG1].id, d[AGG2].id], True)
        await links.set_upstream_pair(s, MID, [d[AGG3].id, d[AGG4].id], True)
        await s.commit()

        ai = FakeAi("D1: 第二條可能接錯櫃，先到 U2 確認對應的埠。\n廢話一行\nD9: 沒這台")
        result = await links.explain(s, MID, ai)
        view = await links.uplink_overview(s, MID)
        again = await links.explain(s, MID, ai)

        # 接線變了，舊的說明就不再顯示
        await put(s, wrong, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/2"), neighbor("Te1/0/50", AGG4, "Gi1/0/9"),
        ])
        await s.commit()
        changed = await links.uplink_overview(s, MID)

    assert result == {"asked": 1, "explained": 1, "left": 0}
    assert again == {"asked": 0, "explained": 0, "left": 0} and len(ai.asked) == 1
    sent = ai.asked[0][1]["content"]
    for name in (AGG1, AGG2, AGG3, AGG4, wrong.hostname, "S1-", "10.0."):
        assert name not in sent, name
    assert "【D1】角色 EDGE" in sent and "Te1/0/50 → U2 Gi1/0/9" in sent
    # 回來的代號換回名稱；AI 的說明不改變等級
    found = entry(view, wrong.hostname)
    assert found["ai"] == f"第二條可能接錯櫃，先到 {AGG3} 確認對應的埠。"
    assert found["level"] == "suspect" and found["state"] == "pending"
    assert entry(changed, wrong.hostname)["ai"] is None


async def test_nothing_is_asked_when_nothing_is_suspect(db):
    async with db() as s:
        await two_blocks(s, edges=1)
        await s.commit()
        ai = FakeAi("D1: x")
        assert await links.explain(s, MID, ai) == {"asked": 0, "explained": 0, "left": 0}
    assert ai.asked == []


async def test_one_miswired_device_does_not_glue_its_neighbour_to_the_pair(db):
    """還沒確認上游對時，一台接錯的下游不會讓旁邊那台被當成上層的一對。"""
    async with db() as s:
        d = await two_blocks(s)
        wrong, beside = d[edge_name(1, 2)], d[edge_name(1, 1)]
        await put(s, wrong, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/2"), neighbor("Te1/0/50", beside.hostname, "Gi1/0/24"),
        ])
        await put(s, beside, "get_uplink_lldp", [
            neighbor("Te1/0/49", AGG1, "Gi1/0/1"), neighbor("Te1/0/50", AGG2, "Gi1/0/1"),
            neighbor("Gi1/0/24", wrong.hostname, "Te1/0/50"),
        ])
        await s.commit()
        before = await links.uplink_overview(s, MID)
        await links.set_upstream_pair(s, MID, [d[AGG1].id, d[AGG2].id], True)
        after = await links.uplink_overview(s, MID)

    pairs = {tuple(p["device_ids"]) for p in before["pairs"]}
    assert (d[AGG1].id, d[AGG2].id) in pairs and not any(beside.id in p for p in pairs)
    for view in (before, after):
        found = entry(view, wrong.hostname)
        assert found["level"] == "suspect" and "not_upstream" in codes(found)
        assert view["devices"][0]["device"] == wrong.hostname
    assert entry(after, beside.hostname)["level"] == "ok"


async def test_a_failed_collection_is_not_reported_as_a_wiring_change(db):
    async with db() as s:
        d = await two_blocks(s, edges=1)
        edge = d[edge_name(1, 1)]
        await links.confirm_uplinks(s, MID, [edge.id], True, "pm")
        # Port-Channel 這次撈取失敗：所有 UPLINK 會看起來像「沒綁 Port-Channel」
        s.add(CollectionError(
            maintenance_id=MID, collection_type="get_channel_group",
            switch_hostname=edge.hostname, error_message="timeout",
        ))
        await s.commit()
        view = await links.uplink_overview(s, MID)

    found = entry(view, edge.hostname)
    assert found["changes"] == [] and found["removed"] == []
    assert found["state"] == "pending" and "沒撈齊" in found["reason"]
    assert links.counts(view["devices"])["changed"] == 0


async def test_notes_belong_to_their_maintenance_and_to_whoever_wrote_them(db):
    from app.db.models import Case, CaseNote
    from app.services.case_service import CaseService, wrote as _wrote

    async with db() as s:
        case = Case(maintenance_id=MID, client_id=1, mac_address="AA:00:00:00:00:01")
        s.add(case)
        await s.flush()
        mine = CaseNote(case_id=case.id, author="王小明", author_id=7, content="x")
        old = CaseNote(case_id=case.id, author="王小明", content="舊資料沒有 id")
        s.add_all([mine, old])
        await s.commit()
        svc = CaseService()
        assert await svc._note_in(s, MID, case.id, mine.id) is not None
        # 別個專案的網址碰不到這則備註
        assert await svc._note_in(s, "OTHER", case.id, mine.id) is None
        blocked = await svc.delete_note(
            note_id=mine.id, case_id=case.id, user_display_name="王小明", user_role="GUEST",
            session=s, maintenance_id="OTHER", user_id=7,
        )
        assert blocked is None

    # 同名的另一個帳號不是作者；舊備註沒有 id，才退回用名稱
    assert _wrote(mine, 7, "改過名字") and not _wrote(mine, 8, "王小明")
    assert _wrote(old, 8, "王小明") and not _wrote(old, 8, "")


async def test_a_failed_item_belongs_to_the_device_it_was_recorded_for(db):
    """兩台同名時，錯誤跟著設備走，不是跟著名稱走。"""
    from app.services import device_data

    async with db() as s:
        first = await add_device(s, "twin", "10.0.9.1")
        second = await add_device(s, "twin", "10.0.9.2")
        s.add(CollectionError(
            maintenance_id=MID, collection_type="get_fan", switch_hostname="twin",
            device_id=second.id, error_message="timeout",
        ))
        s.add(CollectionError(  # 還沒記設備的舊紀錄：照舊用名稱對
            maintenance_id=MID, collection_type="get_power",
            switch_hostname="twin (10.0.9.1)", error_message="timeout",
        ))
        await s.commit()
        devices = {d.id: d for d in (first, second)}
        failed = await links._failed_items(s, MID, devices)
        summary = await device_data.inventory_summary(s, MID)

    assert failed == {second.id: {"get_fan"}, first.id: {"get_power"}}
    assert summary[second.id]["failed_items"] == ["get_fan"]
    assert summary[first.id]["failed_items"] == ["get_power"]


async def test_a_rejection_can_say_which_port_is_wrong(db):
    """指定到埠：只記接錯的那個埠；正確的那台接上「那個埠」才請使用者重新核對。"""
    async with db() as s:
        d = await two_blocks(s, edges=1)
        edge = d[edge_name(1, 1)]
        group = entry(await links.uplink_overview(s, MID), edge.hostname)["groups"][0]
        first, second = group["members"][0], group["members"][1]
        wanted = [
            {"port_channel": group["port_channel"], "local": first["local"], "peer": first["peer"]},
            {"port_channel": group["port_channel"], "local": second["local"], "peer": AGG3},
        ]
        assert await links.confirm_uplinks(s, MID, [edge.id], True, "pm", "fail", wanted) == 1
        rejected = entry(await links.uplink_overview(s, MID), edge.hostname)

        # 正確的那台出現在「另一個」埠：不算
        await put(s, edge, "get_uplink_lldp", [
            neighbor(first["local"], AGG3, "Gi1/0/1"), neighbor(second["local"], second["peer"], "Gi1/0/1"),
        ])
        await s.commit()
        elsewhere = entry(await links.uplink_overview(s, MID), edge.hostname)
        # 接上指定的那個埠：請重新核對
        await put(s, edge, "get_uplink_lldp", [
            neighbor(first["local"], first["peer"], "Gi1/0/1"), neighbor(second["local"], AGG3, "Gi1/0/1"),
        ])
        await s.commit()
        arrived = entry(await links.uplink_overview(s, MID), edge.hostname)

    assert rejected["state"] == "fail" and rejected["expected"] == [wanted[1]]
    assert "出現了" not in elsewhere["reason"]
    assert arrived["state"] == "pending" and arrived["reason"] == f"你指定的鄰居 {AGG3} 出現了，請重新核對"


async def test_removing_an_upstream_leaves_the_wiring_below_it_as_it_was(db):
    async with db() as s:
        d = await named_tree(s)
        await s.commit()
        await links.confirm_uplinks(s, MID, [d[EDGE].id], True, "pm")
        impact = await inventory.removal_impact(s, d[AGG1])
        await inventory.remove_device(s, d[AGG1])
        await s.commit()
        view = await links.uplink_overview(s, MID)

    assert impact["downstream"] == 1
    # 線沒有動：核對過的還是通過，只是標出上游不在清單裡
    edge = entry(view, EDGE)
    assert (edge["state"], edge["level"]) == ("pass", "watch")
    assert members(edge) == [
        ("Po1", "Te1/0/49", AGG1, "Te1/0/1", True), ("Po1", "Te1/0/50", AGG2, "Te1/0/1", True),
    ]
    assert any(AGG1 in str(f) and "不在設備清單" in str(f) for f in edge["findings"])
    assert AGG1 not in listed(view)


async def test_removing_an_upstream_that_only_the_inventory_could_place_asks_again(db):
    async with db() as s:
        d = await chain(s)
        await s.commit()
        await links.confirm_uplinks(s, MID, [d["edge"].id], True, "pm")
        await inventory.remove_device(s, d["dist"])
        await s.commit()
        view = await links.uplink_overview(s, MID)

    edge = entry(view, "edge")
    assert edge["state"] == "pending" and edge["reason"].startswith("跟確認時不一樣：少了")
    assert members(edge) == []


# ── 要兩條還是四條 ───────────────────────────────────────────────


async def spare_members(s, working: int = 2) -> dict[str, Any]:
    """EDGE 的 Po1 綁了四個成員，其中 working 個真的接到上游。"""
    d = await named_tree(s)
    ports = ["Te1/0/49", "Te1/0/50", "Te1/0/51", "Te1/0/52"]
    await put(s, d[EDGE], "get_uplink_lldp", [
        neighbor(port, AGG1 if index % 2 == 0 else AGG2, "Te1/0/1")
        for index, port in enumerate(ports[:working])
    ])
    await put(s, d[EDGE], "get_channel_group", [channel("Po1", *ports, down=tuple(ports[working:]))])
    return d


async def test_spare_members_of_a_port_channel_are_not_a_problem_when_two_links_work(db):
    async with db() as s:
        await spare_members(s)
        await s.commit()
        edge = entry(await links.uplink_overview(s, MID), EDGE)

    assert (edge["required"], edge["uplink_count"]) == (2, 2)
    assert codes(edge) == set() and (edge["state"], edge["auto"]) == ("pass", True)


async def test_a_device_that_needs_four_uplinks_fails_with_fewer(db):
    async with db() as s:
        d = await spare_members(s)
        d[EDGE].four_uplinks = True
        await s.commit()
        edge = entry(await links.uplink_overview(s, MID), EDGE)
        assert (edge["required"], edge["state"], edge["reason"]) == (
            4, "fail", "UPLINK 只有 2 條，要有 4 條",
        )
        assert {"too_few", "member_down"} <= codes(edge) and edge["level"] == "suspect"
        # 不能靠按通過蓋掉
        assert edge["confirmable"] is False
        assert await links.confirm_uplinks(s, MID, [d[EDGE].id], True, "pm") == 0
        report = await acceptance.evaluate(s, MID)

    assert state_of(report, "uplink", EDGE) == ("fail", "UPLINK 只有 2 條，要有 4 條")


async def test_four_working_uplinks_pass_a_device_that_needs_four(db):
    async with db() as s:
        d = await spare_members(s, working=4)
        d[EDGE].four_uplinks = True
        await s.commit()
        edge = entry(await links.uplink_overview(s, MID), EDGE)

    assert (edge["uplink_count"], edge["state"], codes(edge)) == (4, "pass", set())


async def test_an_earlier_pass_does_not_cover_a_device_later_marked_as_needing_four(db):
    async with db() as s:
        d = await spare_members(s)
        await links.confirm_uplinks(s, MID, [d[EDGE].id], True, "pm")
        d[EDGE].four_uplinks = True
        await s.commit()
        assert entry(await links.uplink_overview(s, MID), EDGE)["state"] == "fail"
        d[EDGE].four_uplinks = False
        await s.commit()
        assert entry(await links.uplink_overview(s, MID), EDGE)["state"] == "pass"
