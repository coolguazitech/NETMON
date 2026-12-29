"""Acceptance policy for one MAC: ok / pending / fail.

Compared with the baseline snapshot (where the client is plugged in never
counts): same ping and same indicators → ok (moved if only the place changed);
an indicator that differs, or a ping that answered at the baseline and does not
now → fail. Pending is only for what cannot be compared: no baseline ping yet,
down at the baseline and up now, an indicator not collected this round, or a
client only seen on a Port-Channel.
"""
from __future__ import annotations


import pytest

from app.services.case_service import (
    ALLOWED_CHANGES,
    VERDICT_FAIL,
    VERDICT_MOVED,
    VERDICT_OK,
    VERDICT_PENDING,
    change_verdict,
    fail_reasons,
)

# 驗收會看的屬性（Ping + 每次快照逐欄比對的指標）
TRACKED_ATTRIBUTES = [
    "ping_reachable", "vlan_id", "acl_rules_applied",
    "link_status", "speed", "duplex", "interface_name", "switch_hostname",
]
INDICATORS = ["vlan_id", "acl_rules_applied", "link_status", "speed", "duplex"]


def test_only_moves_are_allowed():
    assert ALLOWED_CHANGES == {"interface_name", "switch_hostname"}
    assert set(TRACKED_ATTRIBUTES) - ALLOWED_CHANGES == {
        "ping_reachable", *INDICATORS,
    }


def test_the_verdict_names():
    assert (VERDICT_OK, VERDICT_MOVED, VERDICT_PENDING, VERDICT_FAIL) == (
        "ok", "moved", "pending", "fail",
    )


def test_no_change_is_ok():
    assert change_verdict({}, True) == "ok"
    assert change_verdict(None, True) == "ok"
    assert change_verdict(dict.fromkeys(TRACKED_ATTRIBUTES, False), True) == "ok"


@pytest.mark.parametrize(
    ("ping", "changed", "ever_ok", "verdict"),
    [
        # Ping 得到：指標一樣 → 通過；和基準不一樣 → 不通過（以前通不通過都一樣）
        (True, False, True, "ok"),
        (True, False, False, "ok"),
        (True, True, True, "fail"),
        (True, True, False, "fail"),
        # Ping 不到：以前通過 → 不通過；從來沒通過 → 待確認（指標變不變都一樣）
        (False, False, True, "fail"),
        (False, True, True, "fail"),
        (None, False, True, "fail"),
        (None, True, True, "fail"),
        (False, False, False, "pending"),
        (False, True, False, "pending"),
        (None, False, False, "pending"),
        (None, True, False, "pending"),
    ],
)
def test_the_rule_table(ping, changed, ever_ok, verdict):
    flags = {"vlan_id": changed, "_ever_ok": ever_ok}
    assert change_verdict(flags, ping) == verdict


@pytest.mark.parametrize("ping", [False, None])
def test_without_a_live_ping_it_depends_on_whether_it_ever_answered(ping):
    """現在 Ping 不到（不通或沒有結果）：以前通過才是不通過，否則待確認。"""
    assert change_verdict({}, ping) == "pending"
    assert change_verdict(None, ping) == "pending"
    assert change_verdict({"_ever_ok": False}, ping) == "pending"
    assert change_verdict({"_ever_ok": True}, ping) == "fail"
    # 換了位置也一樣，不會變成 moved
    assert change_verdict({"interface_name": True}, ping) == "pending"
    assert change_verdict({"interface_name": True, "_ever_ok": True}, ping) == "fail"
    assert fail_reasons({}, ping) == {"ping"}
    assert fail_reasons({"_ever_ok": True}, ping) == {"ping"}


def test_no_ping_given_counts_as_no_result():
    assert change_verdict({"_ever_ok": True}) == "fail"
    assert change_verdict({}) == "pending"


@pytest.mark.parametrize(
    "flags",
    [
        {"interface_name": True},
        {"switch_hostname": True},
        {"interface_name": True, "switch_hostname": True, "vlan_id": False},
    ],
)
def test_a_move_alone_passes_but_is_reported(flags):
    assert change_verdict(flags, True) == "moved"
    assert fail_reasons(flags, True) == set()


@pytest.mark.parametrize("attr", INDICATORS)
def test_any_other_change_fails_even_together_with_a_move(attr):
    assert change_verdict({attr: True}, True) == "fail"
    assert change_verdict({attr: True, "_ever_ok": True}, True) == "fail"
    assert change_verdict({attr: True, "interface_name": True}, True) == "fail"
    assert fail_reasons({attr: True, "interface_name": True}, True) == {attr}


def test_ping_is_judged_by_the_live_result_not_the_stored_flag():
    """存下來的 ping_reachable 旗標是上一次撈取時的：只看現在的 Ping。"""
    assert change_verdict({"ping_reachable": True}, True) == "ok"
    assert change_verdict({"ping_reachable": True, "_ever_ok": True}, True) == "ok"
    assert change_verdict({"ping_reachable": False, "_ever_ok": True}, False) == "fail"
    assert change_verdict({"ping_reachable": True, "interface_name": True}, True) == "moved"
    assert fail_reasons({"ping_reachable": True}, True) == set()


def test_supplementary_keys_do_not_take_part_in_the_verdict():
    """底線開頭的是補充資訊（哪些指標最新一次沒資料）。"""
    assert change_verdict({"_lost": [], "_flapped": ["speed"]}, True) == "ok"
    assert change_verdict({"_flapped": ["speed"], "interface_name": True}, True) == "moved"
    assert change_verdict({"_ping_was_down": True, "_new": True, "_ever_ok": False}, True) == "ok"
    assert change_verdict({"_ip_changed": True, "_ip_taken_by": "AA:BB:CC:00:00:09"}, True) == "ok"
    # 沒了值的指標：旗標本身是 True，才算
    assert change_verdict({"_lost": ["speed"], "speed": True}, True) == "fail"
    assert fail_reasons({"_lost": ["speed"], "speed": True}, True) == {"speed"}


@pytest.mark.parametrize(
    "flags",
    [
        {"missing": True},
        {"outside": True},
        {"_unseen": True},
        {"_uncertain": True},
        {"_not_collected": ["mac"]},
        {"missing": True, "outside": True, "_unseen": True, "_uncertain": True},
    ],
)
def test_where_the_client_is_never_counts(flags):
    """消失、不在這批設備底下、這次沒看到、位置不確定、MAC 表沒撈到：只標出來。"""
    assert fail_reasons(flags, True) == set()
    assert change_verdict(flags, True) == "ok"
    assert change_verdict({**flags, "switch_hostname": True}, True) == "moved"
    # Ping 不到時，結果也只看以前通不通過
    assert fail_reasons(flags, False) == {"ping"}
    assert change_verdict({**flags, "_ever_ok": True}, False) == "fail"
    assert change_verdict({**flags, "_ever_ok": False}, False) == "pending"


@pytest.mark.parametrize("item", ["interface", "acl"])
def test_an_indicator_that_could_not_be_read_this_round_is_pending(item):
    """系統知道介面狀態 / ACL 這次沒撈到：沒得比，待確認。"""
    flags = {"_lost": [], "_not_collected": [item]}
    assert fail_reasons(flags, True) == {"not_collected"}
    assert change_verdict(flags, True) == "pending"
    # 接受了這個原因就通過
    accepted = {**flags, "_accepted": {"allow": ["not_collected"]}}
    assert fail_reasons(accepted, True) == set()
    assert change_verdict(accepted, True) == "ok"


def test_accepted_reasons_no_longer_count():
    flags = {"vlan_id": True, "speed": True, "_ever_ok": True}
    assert change_verdict(flags, False) == "fail"
    # 接受了 Ping：剩下的指標還是要看
    flags["_accepted"] = {"allow": ["ping"]}
    assert fail_reasons(flags, False) == {"vlan_id", "speed"}
    assert change_verdict(flags, False) == "fail"
    flags["_accepted"] = {"allow": ["ping", "vlan_id", "speed"]}
    assert fail_reasons(flags, False) == set()
    assert change_verdict(flags, False) == "ok"
    # 只接受了指標、Ping 沒接受：以前通過所以還是不通過
    flags["_accepted"] = {"allow": ["vlan_id", "speed"]}
    assert change_verdict(flags, False) == "fail"
    # 格式不對的當作沒有接受過
    flags["_accepted"] = "yes"
    assert fail_reasons(flags, False) == {"ping", "vlan_id", "speed"}


def test_accepting_a_client_that_never_answered_passes_it():
    flags = {"_ever_ok": False, "_accepted": {"allow": ["ping"]}}
    assert change_verdict(flags, False) == "ok"
    assert change_verdict(flags, None) == "ok"
    assert change_verdict({**flags, "switch_hostname": True}, False) == "moved"


# ── 和基準的 Ping 比（flags 裡有 _base_ping）────────────────────────


def _based(base, **flags):
    return {"_base_ping": base, "_ever_ok": base is True, **flags}


def test_down_at_the_baseline_and_still_down_passes_but_coming_up_is_pending():
    """基準時就不通：現在也不通和基準一樣，通過；現在通了要人重選基準。"""
    assert fail_reasons(_based(False), False) == set()
    assert change_verdict(_based(False), False) == "ok"
    assert change_verdict(_based(False, interface_name=True), False) == "moved"
    assert fail_reasons(_based(False), True) == {"ping"}
    assert change_verdict(_based(False), True) == "pending"
    # 沒有結果沒得比
    assert change_verdict(_based(False), None) == "pending"
    # 指標和基準不一樣還是不通過
    assert change_verdict(_based(False, vlan_id=True), False) == "fail"


def test_up_at_the_baseline_fails_when_it_stops_answering():
    assert change_verdict(_based(True), True) == "ok"
    assert change_verdict(_based(True), False) == "fail"
    assert change_verdict(_based(True), None) == "fail"
    assert change_verdict(_based(True, speed=True), True) == "fail"


def test_without_a_baseline_ping_nothing_can_be_compared():
    """還沒有基準的 Ping（例如沒有 IP）：待確認。"""
    assert change_verdict(_based(None), None) == "pending"
    assert change_verdict(_based(None), True) == "pending"
    assert change_verdict(_based(None), False) == "pending"


def test_going_from_nothing_to_something_is_pending_and_getting_worse_fails():
    """從沒有到有不是壞事：待確認（重選基準）。變了、沒了才是不通過。"""
    assert change_verdict(_based(True, suspect=True), True) == "pending"
    assert change_verdict(_based(True, _gained=["acl_rules_applied"]), True) == "pending"
    assert fail_reasons(_based(True, _gained=["acl_rules_applied"]), True) == {"gained"}
    assert change_verdict(_based(True, _gained=[]), True) == "ok"
    # 系統知道這次沒撈到：沒得比，待確認
    assert change_verdict(_based(True, _not_collected=["acl"]), True) == "pending"
    # 撈到了、但值沒了：不通過
    assert change_verdict(_based(True, acl_rules_applied=True, _lost=["acl_rules_applied"]), True) == "fail"
    assert change_verdict(_based(True, _gained=["acl_rules_applied"], vlan_id=True), True) == "fail"
    # 同時有指標不一樣：不通過
    assert change_verdict(_based(True, suspect=True, vlan_id=True), True) == "fail"
