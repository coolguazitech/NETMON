"""Client 快照比對：什麼算變化、什麼只是沒採集到。"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.services.case_service import (
    VERDICT_FAIL,
    VERDICT_MOVED,
    VERDICT_OK,
    VERDICT_PENDING,
    change_verdict,
    fail_reasons,
)
from app.services.client_timeline import (
    FILTERS,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_ORDER,
    STATUS_PENDING,
    Analysis,
    analyze,
    cells,
    status_of,
)


def stored(result: Analysis, ever_ok: bool = True) -> dict[str, Any]:
    """存進 Case 的旗標：比對結果，加上「以前有沒有 Ping 通過」。"""
    return {**result.flags(), "_ever_ok": ever_ok}


def status(result: Analysis, ping: bool | None = True, ever_ok: bool = True) -> str:
    """和清單同一套判定：存下來的旗標加上現在的 Ping。"""
    return status_of(stored(result, ever_ok), ping)


def snap(location: str = "located", **values: Any) -> SimpleNamespace:
    base = {
        "switch_hostname": "SW-A", "interface_name": "GE1/0/1", "vlan_id": 100,
        "link_status": "up", "speed": "1G", "duplex": "full",
        "acl_rules_applied": "3001", "ping_reachable": True,
        "parsed_data": {"location": location},
    }
    return SimpleNamespace(**(base | values))


def gone() -> SimpleNamespace:
    return snap(
        "missing", switch_hostname=None, interface_name=None, vlan_id=None,
        link_status=None, speed=None, duplex=None, acl_rules_applied=None,
    )


def test_identical_snapshots_are_fine() -> None:
    result = analyze([snap(), snap(), snap()], ping=True)
    assert status(result) == STATUS_OK
    assert change_verdict(result.flags(), True) == "ok"


def test_ping_failure_outranks_everything() -> None:
    """以前 Ping 得到、現在不通：不通過，指標變不變都一樣。"""
    result = analyze([snap(), snap(speed="100M")], ping=False)
    assert status(result, False) == STATUS_FAIL
    assert change_verdict(stored(result), False) == "fail"
    assert fail_reasons(stored(result), False) == {"ping", "speed"}


def test_no_ping_result_fails_only_a_client_that_answered_before() -> None:
    """通過要「現在 Ping 得到」：沒有結果時，以前通過的不通過，沒通過的待確認。"""
    result = analyze([snap(), snap()], ping=None)
    assert status(result, None) == STATUS_FAIL
    assert status(result, None, ever_ok=False) == STATUS_PENDING
    assert fail_reasons(result.flags(), None) == {"ping"}


def test_a_gap_in_the_middle_is_not_a_change() -> None:
    """中間一次沒採集到：不算變化，只是那一格沒有資料。"""
    history = [snap(), snap(speed=None, duplex=None), snap()]
    result = analyze(history, ping=True)
    assert status(result) == STATUS_OK
    assert [c["state"] for c in cells(history, "speed")] == ["value", "none", "value"]


def test_values_are_compared_across_a_gap() -> None:
    history = [snap(), snap(speed=None), snap(speed="100M")]
    result = analyze(history, ping=True)
    assert status(result) == STATUS_FAIL
    assert result.changed == ["speed"]
    assert fail_reasons(result.flags(), True) == {"speed"}
    assert [c["state"] for c in cells(history, "speed")] == ["value", "none", "changed"]


def test_changing_and_changing_back_passes_but_stays_visible() -> None:
    """比的是「第一次」和「現在」：中途變過又恢復的通過，時間軸上仍看得到。"""
    history = [snap(), snap(vlan_id=200), snap()]
    result = analyze(history, ping=True)
    assert result.changed == [] and result.flapped
    assert status(result) == STATUS_OK
    assert change_verdict(result.flags(), True) == "ok"
    assert [c["state"] for c in cells(history, "vlan_id")] == [
        "value", "changed", "changed",
    ]


def test_the_same_speed_written_differently_is_not_a_change() -> None:
    assert status(analyze([snap(speed="1G"), snap(speed="1000M")], ping=True)) == STATUS_OK


def test_data_that_was_there_and_is_gone_in_the_latest_snapshot_counts() -> None:
    history = [snap(), snap(), snap(acl_rules_applied=None)]
    result = analyze(history, ping=True)
    assert status(result) == STATUS_FAIL
    assert result.lost == ["acl_rules_applied"]
    assert change_verdict(result.flags(), True) == "fail"
    assert fail_reasons(result.flags(), True) == {"acl_rules_applied"}
    assert [c["state"] for c in cells(history, "acl_rules_applied")] == [
        "value", "value", "lost",
    ]


def test_something_never_collected_is_not_lost() -> None:
    history = [snap(acl_rules_applied=None), snap(acl_rules_applied=None)]
    assert status(analyze(history, ping=True)) == STATUS_OK
    assert [c["state"] for c in cells(history, "acl_rules_applied")] == ["none", "none"]


def test_first_value_after_nothing_is_not_a_change_but_needs_a_new_baseline() -> None:
    """基準那一張沒有、後來有了：不是壞事也不是變化，待確認，等人重選基準。"""
    history = [snap(acl_rules_applied=None), snap()]
    result = analyze(history, ping=True)
    assert result.gained == ["acl_rules_applied"] and result.differs == [] and result.lost == []
    assert "acl_rules_applied" not in result.learned
    assert fail_reasons(result.flags(), True) == {"gained"}
    assert status(result) == STATUS_PENDING
    # 選了有值的那一張當基準（基準裡有 ACL）：一樣，通過
    chosen = analyze([history[1]], ping=True, baseline=analyze([history[1]], ping=True).learned)
    assert chosen.gained == [] and status(chosen) == STATUS_OK
    # 位置不算：基準那張沒有位置、後來有了，不用重選
    placed = analyze([snap(switch_hostname=None, interface_name=None), snap()], ping=True)
    assert placed.gained == [] and status(placed) == STATUS_OK


def test_the_system_baseline_is_the_first_snapshot_whose_place_is_sure() -> None:
    """只在 Port-Channel 上看得到的那幾張不當基準：變正常的那一張才是。"""
    doubtful = snap(vlan_id=999)
    doubtful.parsed_data = {**(doubtful.parsed_data or {}), "location": "suspect"}
    result = analyze([doubtful, snap(), snap()], ping=True)
    assert result.learned["vlan_id"] == {"value": 100, "vlans": ["100"]}
    assert result.differs == [] and result.gained == []
    assert status(result) == STATUS_OK


def test_a_client_that_disappeared_is_reported_once_not_per_indicator() -> None:
    result = analyze([snap(), gone(), gone()], ping=None)
    assert result.missing and result.lost == []
    assert result.flags()["missing"] is True
    # 消失是位置的事，只標出來：通不通過只看 Ping
    assert fail_reasons(result.flags(), True) == set()
    assert status(result, True) == STATUS_OK
    assert status(result, None) == STATUS_FAIL
    assert status(result, None, ever_ok=False) == STATUS_PENDING
    assert fail_reasons(result.flags(), None) == {"ping"}


def test_missing_from_one_collection_only_is_not_called_gone() -> None:
    """只有最新一次沒看到：還不算消失（下一次還是沒有才算），也不影響判定。"""
    result = analyze([snap(), snap(), gone()], ping=None)
    assert result.unseen and not result.missing and result.lost == []
    assert result.flags()["_unseen"] is True
    assert status(result, True) == STATUS_OK
    assert fail_reasons(result.flags(), True) == set()
    assert status(result, None) == STATUS_FAIL
    assert fail_reasons(result.flags(), None) == {"ping"}

    back = analyze([snap(), gone(), snap()], ping=True)
    assert status(back) == STATUS_OK and not back.unseen


def test_a_client_that_never_answered_ping_is_pending_not_failed() -> None:
    """第一次就不通的，現在不通：不是這次造成的，待確認。"""
    result = analyze([snap(), snap()], ping=False, first_ping=False)
    assert result.ping_was_down and not result.ping_fail
    assert status(result, False, ever_ok=False) == STATUS_PENDING
    assert change_verdict(stored(result, False), False) == "pending"
    assert fail_reasons(stored(result, False), False) == {"ping"}

    broke = analyze([snap(), snap()], ping=False, first_ping=True)
    assert broke.ping_fail and not broke.ping_was_down
    assert status(broke, False) == STATUS_FAIL
    assert change_verdict(stored(broke), False) == "fail"

    # 還沒有記下第一次的結果：沒看過它通，一樣待確認
    unknown = analyze([snap(), snap()], ping=False, first_ping=None)
    assert status(unknown, False, ever_ok=False) == STATUS_PENDING


def test_a_client_that_showed_up_later_is_marked_new_without_failing() -> None:
    result = analyze([snap(), snap()], ping=True, new=True)
    assert result.new and status(result) == STATUS_OK
    assert result.flags()["_new"] is True
    assert change_verdict(result.flags(), True) == "ok"


def test_only_moving_passes_as_moved() -> None:
    result = analyze(
        [snap(), snap(switch_hostname="SW-B", interface_name="GE1/0/9")], ping=True,
    )
    # 設備常常整台換掉：換了位置不算問題，清單上是正常，只在明細看得到換過
    assert status(result) == STATUS_OK and result.changed
    assert change_verdict(result.flags(), True) == "moved"


def test_uncertain_location_is_only_shown() -> None:
    unsure = snap(
        "uncertain", switch_hostname=None, interface_name=None, vlan_id=None,
        link_status=None, speed=None, duplex=None, acl_rules_applied=None,
    )
    result = analyze([snap(), unsure], ping=True)
    # 接在哪認不出來是位置的事：只標出來，底下沒有值的指標也不算沒了
    assert result.uncertain and result.flags()["_uncertain"] is True
    assert result.lost == [] and result.differs == []
    assert status(result) == STATUS_OK
    assert change_verdict(result.flags(), True) == "ok"
    assert fail_reasons(result.flags(), True) == set()
    assert status(result, False) == STATUS_FAIL
    assert status(result, False, ever_ok=False) == STATUS_PENDING


def test_a_client_outside_these_devices_is_only_shown() -> None:
    away = snap(
        "outside", link_status=None, speed=None, duplex=None, acl_rules_applied=None,
    )
    result = analyze([snap(), away], ping=True)
    assert result.outside and result.flags()["outside"] is True
    assert result.lost == []
    assert status(result) == STATUS_OK
    assert fail_reasons(result.flags(), True) == set()
    assert status(result, False) == STATUS_FAIL
    assert status(result, False, ever_ok=False) == STATUS_PENDING


def _latest(not_collected: list[str], **values: Any) -> SimpleNamespace:
    record = snap(**values)
    record.parsed_data = {"location": "located", "not_collected": not_collected}
    return record


def test_an_item_that_was_not_collected_this_round_is_not_lost() -> None:
    blank = _latest(["interface"], link_status=None, speed=None, duplex=None)
    result = analyze([snap(), blank], ping=True)
    assert result.lost == [] and result.differs == []
    assert result.not_collected == ["link_status", "speed", "duplex"]
    assert not any(result.flags()[a] for a in ("link_status", "speed", "duplex"))


def test_an_item_that_was_not_collected_this_round_is_pending() -> None:
    """系統知道介面狀態 / ACL 這次沒撈到：沒得比，Ping 得到也只能待確認。"""
    blank = _latest(["interface"], link_status=None, speed=None, duplex=None)
    result = analyze([snap(), blank], ping=True)
    # 原因是「這次沒撈到」，不是那幾個指標變了
    assert fail_reasons(result.flags(), True) == {"not_collected"}
    assert change_verdict(result.flags(), True) == "pending"
    assert status(result) == STATUS_PENDING
    # 基準本來就沒有 ACL、這次 ACL 又沒撈到：不能當成「它就是沒有」，一樣待確認
    never = analyze([snap(acl_rules_applied=None), _latest(["acl"], acl_rules_applied=None)], ping=True)
    assert never.not_collected == ["acl_rules_applied"] and never.blank == []
    assert status(never) == STATUS_PENDING
    # 基準沒有、現在撈到了也沒有：和基準一樣，通過；但標出來讓人看得到
    quiet = analyze([snap(acl_rules_applied=None), snap(acl_rules_applied=None)], ping=True)
    assert quiet.blank == ["acl_rules_applied"] and quiet.flags()["_blank"] == ["acl_rules_applied"]
    assert status(quiet) == STATUS_OK
    # 看不到它接在哪裡、基準和現在什麼指標都沒有：一樣要標出來（全部缺）
    nowhere = analyze([gone(), gone()], ping=True)
    assert set(nowhere.blank) == {"vlan_id", "link_status", "speed", "duplex", "acl_rules_applied"}
    # 同一輪裡真的變了的，原因裡也有那個指標：和基準不一樣就是不通過
    changed = _latest(["acl"], acl_rules_applied=None, vlan_id=200)
    flags = analyze([snap(), changed], ping=True).flags()
    assert change_verdict(flags, True) == "fail"
    assert fail_reasons(flags, True) == {"not_collected", "vlan_id"}


def test_a_client_is_not_gone_while_some_mac_table_was_not_collected() -> None:
    hidden = gone()
    hidden.parsed_data = {"location": "missing", "not_collected": ["mac"]}
    result = analyze([snap(), gone(), hidden], ping=True)
    assert not result.missing and result.unseen
    # MAC 表沒撈到是位置的事：不算
    assert result.not_collected == []
    assert change_verdict(result.flags(), True) == "ok"
    assert fail_reasons(result.flags(), True) == set()


def test_a_value_the_device_does_not_report_is_not_a_change() -> None:
    # 換到不回報雙工的介面：介面讀到了，只是沒有這個值
    for value in ("unknown", None):
        result = analyze([snap(), snap(duplex=value)], ping=True)
        assert status(result) == STATUS_OK, value
    # 整個介面都沒資料才算突然沒資料
    result = analyze(
        [snap(), snap(link_status=None, speed=None, duplex=None)], ping=True,
    )
    assert status(result) == STATUS_FAIL
    assert result.lost == ["link_status", "speed", "duplex"]
    assert fail_reasons(result.flags(), True) == {"link_status", "speed", "duplex"}


def test_a_mac_learned_in_two_vlans_is_not_a_vlan_change() -> None:
    both = snap(vlan_id=10)
    both.parsed_data = {"location": "located", "vlans": [10, 20]}
    voice = snap(vlan_id=20)
    voice.parsed_data = {"location": "located", "vlans": [20]}
    assert status(analyze([both, voice], ping=True)) == STATUS_OK
    assert status(analyze([both, snap(vlan_id=30)], ping=True)) == STATUS_FAIL


def test_snapshots_before_the_client_existed_are_marked_absent() -> None:
    assert [c["state"] for c in cells([None, snap(), snap()], "speed")] == [
        "absent", "value", "value",
    ]


def test_stored_flags_give_the_same_status_with_the_current_ping() -> None:
    flags = analyze([snap(), snap(speed="100M")], ping=True).flags()
    # 指標和基準不一樣：Ping 得到就是不通過
    assert status_of(flags, True) == STATUS_FAIL
    assert status_of(flags, False) == STATUS_PENDING
    assert status_of({**flags, "_ever_ok": True}, True) == STATUS_FAIL
    assert status_of({**flags, "_ever_ok": True}, False) == STATUS_FAIL
    # 沒有任何旗標：沒看過它通，現在通就通過，不通就待確認
    assert status_of({}, True) == STATUS_OK
    assert status_of(None, True) == STATUS_OK
    assert status_of({}, None) == STATUS_PENDING
    assert status_of(None, False) == STATUS_PENDING


def test_a_dead_mac_table_only_holds_the_verdict_for_a_few_rounds() -> None:
    def hidden() -> SimpleNamespace:
        record = gone()
        record.parsed_data = {"location": "missing", "not_collected": ["mac"]}
        return record

    waiting = analyze([snap(), hidden(), hidden()], ping=True)
    assert waiting.unseen and not waiting.missing
    given_up = analyze([snap(), hidden(), hidden(), hidden()], ping=True)
    assert given_up.missing and given_up.flags()["missing"] is True
    # 算成消失了，但消失只標出來
    assert change_verdict(given_up.flags(), True) == "ok"
    assert fail_reasons(given_up.flags(), True) == set()


def test_losing_the_ping_result_of_a_client_that_answered_is_a_failure() -> None:
    result = analyze([snap(), snap()], ping=None, first_ping=True)
    assert result.ping_unknown
    assert change_verdict(stored(result), None) == "fail"
    assert status(result, None) == STATUS_FAIL
    # 本來就沒有 Ping 結果的（例如沒有 IP）：沒看過它通，待確認
    never = analyze([snap(), snap()], ping=None, first_ping=None)
    assert not never.ping_unknown
    assert status(never, None, ever_ok=False) == STATUS_PENDING


def test_a_changed_indicator_still_counts_when_the_client_is_not_seen_once() -> None:
    result = analyze([snap(), snap(vlan_id=200), gone()], ping=True)
    assert result.unseen
    assert change_verdict(result.flags(), True) == "fail"
    assert status_of(result.flags(), True) == STATUS_FAIL
    assert fail_reasons(result.flags(), True) == {"vlan_id"}


def test_the_baseline_is_remembered_once_and_then_used() -> None:
    first = analyze([snap(), snap()], ping=True)
    assert first.learned["acl_rules_applied"] == {"value": "3001"}
    assert first.learned["vlan_id"] == {"value": 100, "vlans": ["100"]}
    assert "learned" not in first.flags() and "_learned" not in first.flags()

    # 舊快照已經清掉，手上只剩改過之後的：有記下基準才看得出變了
    later = [snap(acl_rules_applied="3999"), snap(acl_rules_applied="3999")]
    assert analyze(later, ping=True).differs == []
    kept = analyze(later, ping=True, baseline=first.learned)
    assert kept.differs == ["acl_rules_applied"]
    assert kept.learned == {}
    assert change_verdict(kept.flags(), True) == "fail"


# ── 通過 / 待確認 / 不通過 ────────────────────────────────────────


def test_there_are_three_statuses_and_four_filters() -> None:
    assert (STATUS_FAIL, STATUS_PENDING, STATUS_OK) == ("fail", "pending", "ok")
    assert STATUS_ORDER == ("fail", "pending", "ok")
    assert FILTERS == ("fail", "pending", "ok", "ignored")


@pytest.mark.parametrize(
    ("ping", "history", "ever_ok", "verdict", "shown"),
    [
        # Ping 得到 + 指標和基準一樣 → 通過
        (True, "same", True, VERDICT_OK, STATUS_OK),
        (True, "same", False, VERDICT_OK, STATUS_OK),
        # Ping 得到 + 指標和基準不一樣 → 不通過
        (True, "changed", True, VERDICT_FAIL, STATUS_FAIL),
        (True, "changed", False, VERDICT_FAIL, STATUS_FAIL),
        # Ping 不到 + 以前通過 → 不通過
        (False, "same", True, VERDICT_FAIL, STATUS_FAIL),
        (False, "changed", True, VERDICT_FAIL, STATUS_FAIL),
        (None, "same", True, VERDICT_FAIL, STATUS_FAIL),
        # Ping 不到 + 從來沒通過 → 待確認
        (False, "same", False, VERDICT_PENDING, STATUS_PENDING),
        (False, "changed", False, VERDICT_PENDING, STATUS_PENDING),
        (None, "same", False, VERDICT_PENDING, STATUS_PENDING),
    ],
)
def test_the_four_way_rule(ping, history, ever_ok, verdict, shown) -> None:
    snapshots = [snap(), snap()] if history == "same" else [snap(), snap(vlan_id=200)]
    flags = stored(analyze(snapshots, ping=ping, first_ping=ever_ok), ever_ok)
    assert change_verdict(flags, ping) == verdict
    assert status_of(flags, ping) == shown


def _nowhere(location: str) -> SimpleNamespace:
    return snap(
        location, switch_hostname=None, interface_name=None, vlan_id=None,
        link_status=None, speed=None, duplex=None, acl_rules_applied=None,
    )


@pytest.mark.parametrize(
    ("history", "flag"),
    [
        ([snap(), gone(), gone()], "missing"),
        ([snap(), snap(), gone()], "_unseen"),
        ([snap(), _nowhere("uncertain")], "_uncertain"),
        ([snap(), _nowhere("outside")], "outside"),
    ],
)
def test_location_problems_are_shown_but_never_change_the_verdict(history, flag) -> None:
    """消失、這次沒看到、位置不確定、不在這批設備底下：和沒事的判定一模一樣。"""
    plain = [snap(), snap()]
    for ping, ever_ok in (
        (True, True), (True, False), (False, True), (False, False), (None, True), (None, False),
    ):
        flags = stored(analyze(history, ping=ping, first_ping=ever_ok), ever_ok)
        assert flags[flag] is True
        expected = stored(analyze(plain, ping=ping, first_ping=ever_ok), ever_ok)
        assert change_verdict(flags, ping) == change_verdict(expected, ping), (ping, ever_ok)
        assert fail_reasons(flags, ping) == fail_reasons(expected, ping)
    assert change_verdict(stored(analyze(history, ping=True)), True) == VERDICT_OK


def test_passing_needs_a_live_ping_and_no_reason_left() -> None:
    clean = analyze([snap(), snap()], ping=True).flags()
    assert fail_reasons(clean, True) == set()
    assert change_verdict(clean, True) == VERDICT_OK
    # Ping 不通、沒有結果都是原因；沒給 Ping 就當成沒有結果
    assert fail_reasons(clean, False) == {"ping"}
    assert fail_reasons(clean, None) == {"ping"}
    assert fail_reasons(None, None) == {"ping"}
    assert change_verdict(clean, None) == VERDICT_PENDING
    assert change_verdict(clean) == VERDICT_PENDING
    assert change_verdict({**clean, "_ever_ok": True}, None) == VERDICT_FAIL
    assert change_verdict({**clean, "_ever_ok": True}) == VERDICT_FAIL


def test_the_stored_ping_flag_is_ignored_in_favour_of_the_live_ping() -> None:
    """存下來的 ping_reachable 是上一次撈取時的：之後 Ping 通了就不算。"""
    stale = stored(analyze([snap(), snap()], ping=False, first_ping=True))
    assert stale["ping_reachable"] is True
    assert fail_reasons(stale, True) == set()
    assert change_verdict(stale, True) == VERDICT_OK


def test_a_location_only_change_is_moved_and_never_a_reason() -> None:
    moved = analyze(
        [snap(), snap(switch_hostname="SW-B", interface_name="GE1/0/9")], ping=True,
    ).flags()
    assert moved["switch_hostname"] and moved["interface_name"]
    assert fail_reasons(moved, True) == set()
    assert change_verdict(moved, True) == VERDICT_MOVED
    # 換了位置又 Ping 不通：原因只有 Ping，結果看以前通不通過
    assert fail_reasons(moved, False) == {"ping"}
    assert change_verdict({**moved, "_ever_ok": True}, False) == VERDICT_FAIL
    assert change_verdict(moved, False) == VERDICT_PENDING


def test_the_verdict_is_always_one_of_the_four() -> None:
    histories = [
        [snap(), snap()],
        [snap(), snap(vlan_id=200)],
        [snap(), snap(), gone()],
        [snap(), gone(), gone()],
        [snap(), _latest(["interface"], link_status=None, speed=None, duplex=None)],
    ]
    for history in histories:
        for ping in (True, False, None):
            for first in (True, False, None):
                flags = stored(analyze(history, ping=ping, first_ping=first), first is True)
                assert change_verdict(flags, ping) in (
                    VERDICT_OK, VERDICT_MOVED, VERDICT_PENDING, VERDICT_FAIL,
                )
                assert status_of(flags, ping) in STATUS_ORDER
                # 現在 Ping 得到的不通過，一定是有指標和基準不一樣
                if ping is True and status_of(flags, ping) == STATUS_FAIL:
                    assert fail_reasons(flags, ping) - {"ping", "not_collected", "suspect", "gained"}


def test_reasons_the_owner_accepted_no_longer_count() -> None:
    flags = stored(analyze([snap(), snap(vlan_id=200), gone()], ping=False))
    assert fail_reasons(flags, False) == {"ping", "vlan_id"}
    assert status_of(flags, False) == STATUS_FAIL
    # 只接受了其中一個：剩下的那個仍然要看
    flags["_accepted"] = {"by": "owner", "at": None, "allow": ["ping"]}
    assert fail_reasons(flags, False) == {"vlan_id"}
    assert status_of(flags, False) == STATUS_FAIL
    flags["_accepted"] = {"by": "owner", "at": None, "allow": ["ping", "vlan_id"]}
    assert fail_reasons(flags, False) == set()
    assert status_of(flags, False) == STATUS_OK
    # 接受之後才冒出來的原因照樣算
    flags["speed"] = True
    assert fail_reasons(flags, False) == {"speed"}
    assert status_of(flags, False) == STATUS_FAIL
    # 格式不對的當作沒有接受過
    flags["_accepted"] = "yes"
    assert fail_reasons(flags, False) == {"ping", "vlan_id", "speed"}
    assert status_of(flags, False) == STATUS_FAIL


def test_accepting_a_pending_client_passes_it() -> None:
    # 從來沒通過、現在也不通：待確認；接受了 Ping 就通過
    never = stored(analyze([snap(), snap()], ping=False, first_ping=False), False)
    assert status_of(never, False) == STATUS_PENDING
    never["_accepted"] = {"by": "owner", "at": None, "allow": ["ping"]}
    assert status_of(never, False) == STATUS_OK
    # 這次沒撈到介面狀態：待確認；（舊版）接受了就通過
    unread = {"_not_collected": ["interface"], "_ever_ok": True}
    assert status_of(unread, True) == STATUS_PENDING
    unread["_accepted"] = {"by": "owner", "at": None, "allow": ["not_collected"]}
    assert status_of(unread, True) == STATUS_OK


def test_accepting_with_a_changed_location_still_reads_as_moved() -> None:
    flags = {"switch_hostname": True, "_accepted": {"allow": ["ping"]}}
    assert change_verdict(flags, False) == VERDICT_MOVED


# ── 位置可疑的快照不當基準 ───────────────────────────────────────


def on_channel(**values: Any) -> SimpleNamespace:
    return snap("suspect", interface_name="BAGG1", speed="40G", vlan_id=1, **values)


def test_a_first_snapshot_on_a_port_channel_is_not_the_baseline() -> None:
    result = analyze([on_channel(), snap(), snap()], ping=True, first_ping=True)
    # 之後正確位置的快照不會被拿去跟 Port-Channel 那一次比
    assert result.differs == [] and result.suspect is False
    assert result.learned["speed"] == {"value": "1G"}
    assert result.learned["interface_name"] == {"value": "GE1/0/1"}
    assert status(result) == STATUS_OK


def test_a_client_still_only_on_a_port_channel_waits_for_someone() -> None:
    result = analyze([on_channel(), on_channel()], ping=True, first_ping=True)
    assert result.suspect is True and result.learned == {}
    assert status(result) == STATUS_PENDING
    assert fail_reasons(stored(result), True) == {"suspect"}
    # 負責人按過通過：這個原因不再算
    accepted = {**stored(result), "_accepted": {"allow": ["suspect"]}}
    assert status_of(accepted, True) == STATUS_OK


def test_a_baseline_recorded_on_a_port_channel_is_dropped_but_an_accepted_one_is_kept() -> None:
    from app.services import client_accept

    bad = {"interface_name": {"value": "Bridge-Aggregation1"}, "speed": {"value": "40G"}}
    assert client_accept.tainted(bad) is True
    assert client_accept.tainted({"interface_name": {"value": "GE1/0/1"}}) is False
    assert client_accept.effective_baseline(bad, None) is None
    kept = client_accept.effective_baseline(bad, {"values": {"speed": {"value": "20G"}}, "allow": []})
    assert kept == {"speed": {"value": "20G"}}


# ── 各欄位的篩選 ─────────────────────────────────────────────────


def _row(**values: Any) -> dict[str, Any]:
    return {
        "mac_address": "AA:BB:CC:00:00:01", "ip_address": "10.1.2.3",
        "switch_hostname": "F1-B2-C3-D4-E5-TOR-01", "interface_name": "GE1/0/7",
        "ping": "ok", "changed": [], "lost": [], "moved": False, "uncertain": False,
        "suspect": False, "outside": False, "missing": False,
        "blank": [], "not_collected": [], "gained": [], **values,
    }


def test_each_column_can_be_filtered_by_what_it_contains() -> None:
    from app.services.client_timeline import _matches, clean_filters

    row = _row()
    assert _matches(row, clean_filters({"switch": "tor", "interface": "ge1/0", "mac": "cc:00"}))
    assert not _matches(row, clean_filters({"switch": "agg"}))
    # 沒有 IP 的另外挑得出來
    assert _matches(_row(ip_address=None), clean_filters({"has_ip": "no"}))
    assert not _matches(row, clean_filters({"has_ip": "no"}))
    assert not _matches(_row(ip_address=None), clean_filters({"ip": "10."}))
    assert _matches(_row(ping="fail"), clean_filters({"ping": "fail"}))
    assert _matches(_row(changed=["VLAN"]), clean_filters({"changed": "vlan"}))
    assert _matches(_row(lost=["ACL"]), clean_filters({"changed": "any"}))
    assert not _matches(row, clean_filters({"changed": "any"}))
    assert _matches(_row(moved=True), clean_filters({"place": "moved"}))
    # 沒填的條件不算；認不得的值擋下來
    assert clean_filters({"switch": "  ", "ping": ""}) == {}
    with pytest.raises(ValueError):
        clean_filters({"ping": "maybe"})


def test_the_search_box_looks_in_every_column_shown() -> None:
    from app.services.client_timeline import _haystack

    row = _row(
        description="印表機", status="pending", ignored=True, ignored_by="system",
        accepted=None, changed=["VLAN"], flapped=["速率"], ip_address=None,
        blank=["ACL"], not_collected=["雙工"],
    )
    text = _haystack(row)
    for word in (
        "cc:00", "tor-01", "ge1/0/7", "印表機", "待確認", "ping 通", "vlan", "速率",
        "沒有 ip", "自動略過", "缺指標", "撈取失敗",
    ):
        assert word in text, word
    assert "人工通過" not in text


def test_clients_that_pass_with_an_indicator_that_was_never_there_can_be_picked_out() -> None:
    """一直沒有某個指標的（例如 ACL）和基準一樣所以通過，但要找得到。"""
    from app.services.client_timeline import FACETS, _matches, clean_filters

    assert "blank:any" in FACETS
    assert _matches(_row(blank=["ACL"]), clean_filters({"blank": "any"}))
    assert not _matches(_row(), clean_filters({"blank": "any"}))


def test_conditions_cover_discussion_and_who_skipped() -> None:
    from app.services.client_timeline import FACETS, _matches, clean_filters

    row = _row(watchers=2, note_count=0, ignored_by="system")
    assert _matches(row, clean_filters({"talk": "watched", "skipped_by": "system"}))
    assert not _matches(row, clean_filters({"talk": "noted"}))
    assert not _matches(row, clean_filters({"skipped_by": "user"}))
    # 畫面上每一顆條件藥丸都是認得的條件
    for name in FACETS:
        key, value = name.split(":")
        assert clean_filters({key: value}) == {key: value}
