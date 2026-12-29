"""Which port a client is attached to, decided from every switch that sees its MAC."""
from __future__ import annotations

from app.services.client_location import (
    LOCATED,
    DOWN,
    MISSING,
    OUTSIDE,
    UNCERTAIN,
    UP,
    Seen,
    channel_number,
    locate,
)


def test_the_only_non_port_channel_sighting_is_where_the_client_is() -> None:
    result = locate(
        [Seen("core", "BAGG201", 10), Seen("acc", "GE1/0/1", 10), Seen("acc2", "BAGG1", 10)],
        {},
    )
    assert result.state == LOCATED
    assert result.seen == Seen("acc", "GE1/0/1", 10)


def test_two_physical_ports_are_not_guessed_and_both_are_reported() -> None:
    """交換器互連沒綁 Port-Channel 時會這樣：不猜，讓使用者看到是哪兩個。"""
    result = locate([Seen("a", "GE1/0/1", 10), Seen("b", "XGE1/0/49", 10), Seen("c", "BAGG1")], {})
    assert result.state == UNCERTAIN
    assert result.seen is None
    assert [str(s) for s in result.candidates] == ["a GE1/0/1", "b XGE1/0/49"]


def test_no_sighting_means_missing() -> None:
    assert locate([], {}).state == MISSING


def test_client_on_a_port_channel_picks_the_one_with_fewest_macs() -> None:
    """伺服器雙上聯：核心往下的 BAGG 編號比較大，但上面有一堆 MAC。"""
    result = locate(
        [Seen("core", "BAGG201", 10), Seen("acc", "BAGG120", 10), Seen("acc", "BAGG1", 10)],
        {("core", "BAGG201"): 40, ("acc", "BAGG120"): 1, ("acc", "BAGG1"): 300},
    )
    assert result.seen == Seen("acc", "BAGG120", 10)


def test_uplink_port_channels_never_win_even_with_fewest_macs() -> None:
    result = locate(
        [Seen("acc", "BAGG1", 10), Seen("core", "BAGG150", 10)],
        {("acc", "BAGG1"): 1, ("core", "BAGG150"): 50},
    )
    assert result.seen == Seen("core", "BAGG150", 10)


def test_same_mac_count_prefers_the_larger_channel_number() -> None:
    result = locate(
        [Seen("x", "BAGG110", 10), Seen("y", "BAGG130", 10)],
        {("x", "BAGG110"): 2, ("y", "BAGG130"): 2},
    )
    assert result.seen == Seen("y", "BAGG130", 10)


def test_mlag_pair_with_the_same_channel_picks_one_and_always_the_same() -> None:
    sightings = [Seen("leaf-b", "BAGG120", 10), Seen("leaf-a", "BAGG120", 10)]
    count = {("leaf-a", "BAGG120"): 1, ("leaf-b", "BAGG120"): 1}
    assert locate(sightings, count).seen == Seen("leaf-a", "BAGG120", 10)
    assert locate(sightings[::-1], count).seen == Seen("leaf-a", "BAGG120", 10)


def test_seen_only_on_uplinks_is_not_under_these_devices() -> None:
    result = locate([Seen("acc", "BAGG1", 10), Seen("acc2", "BAGG2", 10)], {})
    assert result.state == OUTSIDE
    assert result.seen is None


def test_the_uplink_threshold_is_configurable() -> None:
    sightings = [Seen("acc", "BAGG5", 10)]
    assert locate(sightings, {}, uplink_below=100).state == OUTSIDE
    assert locate(sightings, {}, uplink_below=2).seen == Seen("acc", "BAGG5", 10)


def test_same_port_in_two_vlans_is_one_candidate() -> None:
    result = locate([Seen("acc", "GE1/0/1", 20), Seen("acc", "GE1/0/1", 10)], {})
    assert result.state == LOCATED
    assert result.seen == Seen("acc", "GE1/0/1", 10)


def test_cisco_port_channels_follow_the_same_rules() -> None:
    result = locate(
        [Seen("n9k", "Po1", 10), Seen("n9k", "Po120", 10)],
        {("n9k", "Po120"): 1},
    )
    assert result.seen == Seen("n9k", "Po120", 10)
    assert channel_number("Po120") == 120
    assert channel_number("BAGG101") == 101
    assert channel_number("GE1/0/1") == 1


# ── 分不出來時，接入層的設備優先 ────────────────────────────────

ACCESS = "S1-L1_C-M3-0-21-EDGE-Y"
UPPER = "S1-L1_B-M2-0-11-AGG-X"


def test_two_physical_ports_prefer_the_access_switch() -> None:
    found = locate([Seen(UPPER, "Gi1/0/1"), Seen(ACCESS, "Gi1/0/7")], {})
    assert (found.state, str(found.seen)) == (LOCATED, f"{ACCESS} Gi1/0/7")
    # 兩台都是接入層：還是不猜
    other = ACCESS.replace("-21-", "-22-")
    assert locate([Seen(other, "Gi1/0/1"), Seen(ACCESS, "Gi1/0/7")], {}).state == UNCERTAIN


def test_port_channel_candidates_prefer_the_access_switch() -> None:
    sightings = [Seen(UPPER, "Po131"), Seen(ACCESS, "Po150")]
    counts = {(UPPER, "Po131"): 1, (ACCESS, "Po150"): 9}
    assert str(locate(sightings, counts).seen) == f"{ACCESS} Po150"


def test_a_client_only_seen_on_an_upper_switch_stays_there() -> None:
    found = locate([Seen(UPPER, "Gi1/0/3"), Seen(UPPER, "Po1")], {})
    assert (found.state, str(found.seen)) == (LOCATED, f"{UPPER} Gi1/0/3")


# ── 有鄰居資料時 ─────────────────────────────────────────────────


def kinds(table: dict[tuple[str, str], str]):
    return lambda seen: table.get(seen.port)


def test_a_loose_link_between_switches_is_not_a_candidate_when_neighbors_say_so() -> None:
    """互連沒綁 Port-Channel：以前會變成「位置不確定」，知道對面是交換器就不會。"""
    sightings = [Seen("a", "GE1/0/1", 10), Seen("b", "XGE1/0/49", 10)]
    assert locate(sightings, {}).state == UNCERTAIN
    result = locate(sightings, {}, kind_of=kinds({("b", "XGE1/0/49"): DOWN}))
    assert result.state == LOCATED
    assert result.seen == Seen("a", "GE1/0/1", 10)


def test_a_port_channel_that_faces_no_switch_is_the_clients_own() -> None:
    """Port-Channel 編號沒照慣例、上面的 MAC 又比較多，也不會被接交換器的那個搶走。"""
    sightings = [Seen("core", "BAGG201", 10), Seen("acc", "BAGG20", 10)]
    count = {("core", "BAGG201"): 1, ("acc", "BAGG20"): 5}
    known = kinds({("core", "BAGG201"): DOWN})
    assert locate(sightings, count, uplink_below=10, kind_of=known).seen == Seen("acc", "BAGG20", 10)


def test_neighbors_can_mark_any_port_as_the_way_up() -> None:
    sightings = [Seen("acc", "XGE1/0/49", 10), Seen("acc", "BAGG150", 10)]
    known = kinds({("acc", "XGE1/0/49"): UP, ("acc", "BAGG150"): UP})
    result = locate(sightings, {}, kind_of=known)
    assert result.state == OUTSIDE
    assert [str(s) for s in result.candidates] == ["acc BAGG150", "acc XGE1/0/49"]


def test_without_neighbor_data_for_a_port_the_number_rule_still_applies() -> None:
    sightings = [Seen("acc", "BAGG1", 10), Seen("acc", "GE1/0/7", 10)]
    result = locate(sightings, {}, kind_of=kinds({}))
    assert result.seen == Seen("acc", "GE1/0/7", 10)


def test_a_client_seen_only_on_port_channels_is_a_guess_someone_has_to_confirm() -> None:
    from app.services.client_location import SUSPECT

    found = locate(
        [Seen("core", "BAGG201", 10), Seen("acc", "Bridge-Aggregation120", 10)],
        {("core", "BAGG201"): 40, ("acc", "Bridge-Aggregation120"): 1},
    )
    assert (found.state, str(found.seen)) == (SUSPECT, "acc Bridge-Aggregation120")
    assert locate([Seen("acc", "BAGG120", 10)], {}).state == SUSPECT
    # 有任何一個不是 Port-Channel 的埠就以它為準
    found = locate([Seen("core", "BAGG201", 10), Seen("acc", "GE1/0/7", 10)], {})
    assert (found.state, str(found.seen)) == (LOCATED, "acc GE1/0/7")


def test_among_plain_ports_the_lowest_layer_wins() -> None:
    top = "S1-L1_A-M1-0-1-RT-X"
    found = locate([Seen(top, "Gi1/0/1"), Seen(UPPER, "Gi1/0/2")], {})
    assert (found.state, str(found.seen)) == (LOCATED, f"{UPPER} Gi1/0/2")
    # 看不出角色的排在最上面
    found = locate([Seen("core", "Gi1/0/1"), Seen(UPPER, "Gi1/0/2")], {})
    assert str(found.seen) == f"{UPPER} Gi1/0/2"


def test_a_small_numbered_channel_is_the_clients_own_once_the_uplink_is_known():
    """接入層的伺服器自己綁的 Port-Channel 編號很小：上行已經認出來時不當成上行。"""
    from app.services.client_location import NOT_SWITCH

    sightings = [Seen("agg", "BAGG120", 10), Seen("tor", "BAGG5", 10), Seen("tor", "BAGG1", 10)]
    count = {("agg", "BAGG120"): 30, ("tor", "BAGG5"): 1, ("tor", "BAGG1"): 200}

    def known(seen):
        return {("agg", "BAGG120"): DOWN, ("tor", "BAGG1"): UP}.get(seen.port, NOT_SWITCH)

    assert locate(sightings, count, kind_of=known).seen == Seen("tor", "BAGG5", 10)
    # 沒有鄰居資料時還是照編號的慣例
    assert locate(sightings, count).seen == Seen("agg", "BAGG120", 10)
