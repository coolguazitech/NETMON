"""Client 快照比對：什麼算變化、什麼只是沒採集到。"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.services.case_service import change_verdict
from app.services.client_timeline import (
    STATUS_CHANGED,
    STATUS_LOST,
    STATUS_OK,
    STATUS_PING_FAIL,
    STATUS_UNSEEN,
    analyze,
    cells,
    status_of,
)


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
    assert result.status == STATUS_OK
    assert change_verdict(result.flags()) == "ok"


def test_ping_failure_outranks_everything() -> None:
    result = analyze([snap(), snap(speed="100M")], ping=False)
    assert result.status == STATUS_PING_FAIL
    assert change_verdict(result.flags()) == "fail"


def test_no_ping_result_is_not_a_failure() -> None:
    assert analyze([snap(), snap()], ping=None).status == STATUS_OK


def test_a_gap_in_the_middle_is_not_a_change() -> None:
    """中間一次沒採集到：不算變化，只是那一格沒有資料。"""
    history = [snap(), snap(speed=None, duplex=None), snap()]
    result = analyze(history, ping=True)
    assert result.status == STATUS_OK
    assert [c["state"] for c in cells(history, "speed")] == ["value", "none", "value"]


def test_values_are_compared_across_a_gap() -> None:
    history = [snap(), snap(speed=None), snap(speed="100M")]
    result = analyze(history, ping=True)
    assert result.status == STATUS_CHANGED
    assert result.changed == ["speed"]
    assert [c["state"] for c in cells(history, "speed")] == ["value", "none", "changed"]


def test_changing_and_changing_back_passes_but_stays_visible() -> None:
    """比的是「第一次」和「現在」：中途變過又恢復的通過，時間軸上仍看得到。"""
    history = [snap(), snap(vlan_id=200), snap()]
    result = analyze(history, ping=True)
    assert result.changed == [] and result.flapped
    assert result.status == STATUS_OK
    assert change_verdict(result.flags()) == "ok"
    assert [c["state"] for c in cells(history, "vlan_id")] == [
        "value", "changed", "changed",
    ]


def test_the_same_speed_written_differently_is_not_a_change() -> None:
    assert analyze([snap(speed="1G"), snap(speed="1000M")], ping=True).status == STATUS_OK


def test_data_that_was_there_and_is_gone_in_the_latest_snapshot_counts() -> None:
    history = [snap(), snap(), snap(acl_rules_applied=None)]
    result = analyze(history, ping=True)
    assert result.status == STATUS_LOST
    assert result.lost == ["acl_rules_applied"]
    assert change_verdict(result.flags()) == "fail"
    assert [c["state"] for c in cells(history, "acl_rules_applied")] == [
        "value", "value", "lost",
    ]


def test_something_never_collected_is_not_lost() -> None:
    history = [snap(acl_rules_applied=None), snap(acl_rules_applied=None)]
    assert analyze(history, ping=True).status == STATUS_OK
    assert [c["state"] for c in cells(history, "acl_rules_applied")] == ["none", "none"]


def test_first_value_after_nothing_is_not_a_change() -> None:
    history = [snap(acl_rules_applied=None), snap()]
    assert analyze(history, ping=True).status == STATUS_OK


def test_a_client_that_disappeared_is_reported_once_not_per_indicator() -> None:
    result = analyze([snap(), gone(), gone()], ping=None)
    assert result.missing and result.lost == []
    assert result.status == STATUS_LOST
    assert change_verdict(result.flags()) == "fail"


def test_missing_from_one_collection_only_waits_for_the_next_one() -> None:
    """只有最新一次沒看到：先不判不通過，下一次還是沒有才算消失。"""
    result = analyze([snap(), snap(), gone()], ping=None)
    assert result.unseen and not result.missing and result.lost == []
    assert result.status == STATUS_UNSEEN
    assert change_verdict(result.flags()) == "pending"
    assert status_of(result.flags(), None) == STATUS_UNSEEN

    back = analyze([snap(), gone(), snap()], ping=None)
    assert back.status == STATUS_OK and not back.unseen


def test_a_client_that_never_answered_ping_does_not_fail_for_it() -> None:
    """第一次就不通的，現在不通不算歲修造成的。"""
    result = analyze([snap(), snap()], ping=False, first_ping=False)
    assert result.status == STATUS_OK and result.ping_was_down
    assert change_verdict(result.flags()) == "ok"
    assert status_of(result.flags(), False) == STATUS_OK

    broke = analyze([snap(), snap()], ping=False, first_ping=True)
    assert broke.status == STATUS_PING_FAIL
    assert change_verdict(broke.flags()) == "fail"

    unknown = analyze([snap(), snap()], ping=False, first_ping=None)
    assert unknown.status == STATUS_PING_FAIL


def test_a_client_that_showed_up_later_is_marked_new_without_failing() -> None:
    result = analyze([snap(), snap()], ping=True, new=True)
    assert result.new and result.status == STATUS_OK
    assert result.flags()["_new"] is True
    assert change_verdict(result.flags()) == "ok"


def test_only_moving_passes_as_moved() -> None:
    result = analyze(
        [snap(), snap(switch_hostname="SW-B", interface_name="GE1/0/9")], ping=True,
    )
    # 設備常常整台換掉：換了位置不算問題，清單上是正常，只在明細看得到換過
    assert result.status == STATUS_OK and result.changed
    assert change_verdict(result.flags()) == "moved"


def test_uncertain_location_is_pending_not_a_pass_and_not_a_failure() -> None:
    unsure = snap(
        "uncertain", switch_hostname=None, interface_name=None, vlan_id=None,
        link_status=None, speed=None, duplex=None, acl_rules_applied=None,
    )
    result = analyze([snap(), unsure], ping=True)
    # 清單和驗收說的要一樣：接在哪都認不出來，指標沒得核對，先不判
    assert result.status == STATUS_UNSEEN and result.uncertain
    assert result.lost == []
    assert change_verdict(result.flags()) == "pending"


def _latest(not_collected: list[str], **values: Any) -> SimpleNamespace:
    record = snap(**values)
    record.parsed_data = {"location": "located", "not_collected": not_collected}
    return record


def test_an_item_that_was_not_collected_this_round_is_not_a_failure() -> None:
    blank = _latest(["interface"], link_status=None, speed=None, duplex=None)
    result = analyze([snap(), blank], ping=True)
    assert result.lost == []
    assert result.not_collected == ["link_status", "speed", "duplex"]
    assert result.status == STATUS_UNSEEN
    assert change_verdict(result.flags()) == "pending"
    # 同一輪裡真的變了的仍然算不通過
    changed = _latest(["acl"], acl_rules_applied=None, vlan_id=200)
    assert change_verdict(analyze([snap(), changed], ping=True).flags()) == "fail"


def test_a_client_is_not_gone_while_some_mac_table_was_not_collected() -> None:
    hidden = gone()
    hidden.parsed_data = {"location": "missing", "not_collected": ["mac"]}
    result = analyze([snap(), gone(), hidden], ping=True)
    assert not result.missing and result.unseen
    assert change_verdict(result.flags()) == "pending"


def test_a_value_the_device_does_not_report_is_not_a_change() -> None:
    # 換到不回報雙工的介面：介面讀到了，只是沒有這個值
    for value in ("unknown", None):
        result = analyze([snap(), snap(duplex=value)], ping=True)
        assert result.status == STATUS_OK, value
    # 整個介面都沒資料才算突然沒資料
    result = analyze(
        [snap(), snap(link_status=None, speed=None, duplex=None)], ping=True,
    )
    assert result.status == STATUS_LOST


def test_a_mac_learned_in_two_vlans_is_not_a_vlan_change() -> None:
    both = snap(vlan_id=10)
    both.parsed_data = {"location": "located", "vlans": [10, 20]}
    voice = snap(vlan_id=20)
    voice.parsed_data = {"location": "located", "vlans": [20]}
    assert analyze([both, voice], ping=True).status == STATUS_OK
    assert analyze([both, snap(vlan_id=30)], ping=True).status == STATUS_CHANGED


def test_snapshots_before_the_client_existed_are_marked_absent() -> None:
    assert [c["state"] for c in cells([None, snap(), snap()], "speed")] == [
        "absent", "value", "value",
    ]


def test_stored_flags_give_the_same_status_with_the_current_ping() -> None:
    flags = analyze([snap(), snap(speed="100M")], ping=True).flags()
    assert status_of(flags, True) == STATUS_CHANGED
    assert status_of(flags, False) == STATUS_PING_FAIL
    assert status_of({}, None) == STATUS_OK
    assert status_of(None, None) == STATUS_OK


def test_a_dead_mac_table_only_holds_the_verdict_for_a_few_rounds() -> None:
    def hidden() -> SimpleNamespace:
        record = gone()
        record.parsed_data = {"location": "missing", "not_collected": ["mac"]}
        return record

    waiting = analyze([snap(), hidden(), hidden()], ping=True)
    assert waiting.unseen and not waiting.missing
    given_up = analyze([snap(), hidden(), hidden(), hidden()], ping=True)
    assert given_up.missing
    assert change_verdict(given_up.flags()) == "fail"


def test_losing_the_ping_result_of_a_client_that_answered_is_pending() -> None:
    result = analyze([snap(), snap()], ping=None, first_ping=True)
    assert result.status == STATUS_UNSEEN
    assert change_verdict(result.flags()) == "pending"
    assert status_of(result.flags(), None) == STATUS_UNSEEN
    # 本來就沒有 Ping 結果的不受影響
    assert analyze([snap(), snap()], ping=None, first_ping=None).status == STATUS_OK


def test_a_changed_indicator_still_fails_when_the_client_is_not_seen_once() -> None:
    result = analyze([snap(), snap(vlan_id=200), gone()], ping=True)
    assert change_verdict(result.flags()) == "fail"
    assert result.status == STATUS_CHANGED
    assert status_of(result.flags(), True) == STATUS_CHANGED


def test_the_baseline_is_remembered_once_and_then_used() -> None:
    first = analyze([snap(acl_rules_applied=None), snap()], ping=True)
    assert first.learned["acl_rules_applied"] == {"value": "3001"}
    assert first.learned["vlan_id"] == {"value": 100, "vlans": ["100"]}
    assert "learned" not in first.flags() and "_learned" not in first.flags()

    # 舊快照已經清掉，手上只剩改過之後的：有記下基準才看得出變了
    later = [snap(acl_rules_applied="3999"), snap(acl_rules_applied="3999")]
    assert analyze(later, ping=True).differs == []
    kept = analyze(later, ping=True, baseline=first.learned)
    assert kept.differs == ["acl_rules_applied"]
    assert kept.learned == {}
    assert change_verdict(kept.flags()) == "fail"
