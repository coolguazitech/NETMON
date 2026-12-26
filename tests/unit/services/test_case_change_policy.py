"""Acceptance policy for one MAC: which changes during a maintenance are fine.

Only a move (another interface / another switch) passes — and is still shown.
"""
from __future__ import annotations


import pytest

from app.services.case_service import ALLOWED_CHANGES, change_verdict

# 驗收會看的屬性（Ping + 每次快照逐欄比對的指標）
TRACKED_ATTRIBUTES = [
    "ping_reachable", "vlan_id", "acl_rules_applied",
    "link_status", "speed", "duplex", "interface_name", "switch_hostname",
]


def test_only_moves_are_allowed():
    assert ALLOWED_CHANGES == {"interface_name", "switch_hostname"}
    assert set(TRACKED_ATTRIBUTES) - ALLOWED_CHANGES == {
        "ping_reachable", "vlan_id", "acl_rules_applied",
        "link_status", "speed", "duplex",
    }


def test_no_change_is_ok():
    assert change_verdict({}) == "ok"
    assert change_verdict(None) == "ok"
    assert change_verdict(dict.fromkeys(TRACKED_ATTRIBUTES, False)) == "ok"


@pytest.mark.parametrize(
    "flags",
    [
        {"interface_name": True},
        {"switch_hostname": True},
        {"interface_name": True, "switch_hostname": True, "vlan_id": False},
    ],
)
def test_a_move_alone_passes_but_is_reported(flags):
    assert change_verdict(flags) == "moved"


@pytest.mark.parametrize(
    "attr",
    ["ping_reachable", "vlan_id", "acl_rules_applied", "link_status", "speed", "duplex"],
)
def test_any_other_change_fails_even_together_with_a_move(attr):
    assert change_verdict({attr: True}) == "fail"
    assert change_verdict({attr: True, "interface_name": True}) == "fail"


def test_supplementary_keys_do_not_take_part_in_the_verdict():
    """底線開頭的是補充資訊（哪些指標最新一次沒資料）。"""
    assert change_verdict({"_lost": [], "_flapped": ["speed"]}) == "ok"
    assert change_verdict({"_flapped": ["speed"], "interface_name": True}) == "moved"
    # 位置不確定：速率、雙工、ACL 都沒核對到，不能算通過，也還不算不通過
    assert change_verdict({"_lost": [], "_uncertain": True}) == "pending"
    assert change_verdict({"_lost": ["speed"], "speed": True}) == "fail"
