"""The assistant: what it tells the user to look at, and what it lets out to the AI."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.services import assistant


def report(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "devices": {"in_scope": 3, "not_in_scope": 0},
        "clients": {"total": 10, "ok": 10, "moved": 0, "fail": 0, "pending": 0, "missing": 0},
        "checks": {
            "fan": {"title": "風扇", "items": []},
            "version": {"title": "版本", "items": []},
        },
        "setup": {
            "gateways": 1,
            "version": {"models_without_standard": []},
            "links": {"unmarked_gateways": []},
            "replaced": [],
            "ai": {"enabled": False},
            "last_full_collect": "2026-12-18T08:30:00Z",
        },
    }
    base.update(changes)
    return base


def unit(device_id: int, state: str, ignored: bool = False) -> dict[str, Any]:
    return {"device_id": device_id, "device": f"sw-{device_id}", "state": state, "ignored": ignored}


NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)


def alerts(data: dict[str, Any], **extra: Any) -> list[dict[str, Any]]:
    return assistant.build_alerts(data, now=NOW, **extra)


def test_nothing_to_say_when_everything_passes():
    assert alerts(report()) == []


def test_speaks_up_when_data_stops_coming_in():
    setup = report()["setup"]
    setup["last_full_collect"] = "2026-12-18T04:00:00Z"
    assert [a["key"] for a in alerts(report(setup=setup))] == ["collect:stale"]
    setup["last_full_collect"] = None
    assert [a["key"] for a in alerts(report(setup=setup))] == ["collect:never"]
    # 暫停中的專案本來就不撈：只講「暫停中」
    assert [a["key"] for a in alerts(report(setup=setup), paused=True)] == ["state:paused"]


def test_uplinks_that_changed_after_confirmation_and_stuck_ai_jobs_are_called_out():
    setup = report()["setup"]
    setup["links"] = {"unmarked_gateways": [], "changed": 2}
    setup["ai"] = {"enabled": False, "waiting_parse": 3, "waiting_version": 1}
    found = {a["key"]: a for a in alerts(report(setup=setup))}
    assert found["uplink:changed"]["level"] == "bad"
    assert "4 筆" in found["ai:off"]["title"]


def test_an_unreachable_device_is_announced_once_not_once_per_check():
    found = alerts(report(checks={
        "ping": {"title": "設備 Ping", "items": [unit(1, "fail")]},
        "fan": {"title": "風扇", "items": [unit(1, "pending"), unit(2, "pending")]},
        "version": {"title": "版本", "items": [unit(1, "pending")]},
    }))
    assert [a["key"] for a in found] == ["check:ping:fail", "check:fan:pending"]
    assert found[1]["title"] == "風扇 1 台待確認"


def test_a_different_set_of_failing_clients_is_new_even_with_the_same_count():
    def sig(fail_sig: str) -> str:
        clients = {"total": 10, "ok": 7, "moved": 0, "fail": 3, "pending": 0, "missing": 0, "fail_sig": fail_sig}
        return alerts(report(clients=clients))[0]["sig"]

    assert sig("aaa") == sig("aaa") and sig("aaa") != sig("bbb")


def test_failures_come_first_and_skipped_ones_are_left_out():
    found = alerts(report(
        clients={"total": 10, "ok": 7, "moved": 0, "fail": 3, "pending": 0, "missing": 2},
        checks={
            "fan": {"title": "風扇", "items": [unit(1, "fail"), unit(2, "fail", ignored=True)]},
            "version": {"title": "版本", "items": [unit(3, "pending")]},
        },
    ))
    # 客戶端沒有待確認：只有不通過這一則
    assert [a["key"] for a in found] == [
        "clients:fail", "check:fan:fail", "check:version:pending",
    ]
    assert [a["level"] for a in found] == ["bad", "bad", "warn"]
    assert found[0]["title"] == "客戶端 3 個不通過（以前 Ping 得到，現在不通）"
    assert found[0]["to"] == "/clients?show=fail"
    assert found[1]["title"] == "風扇 1 台不通過" and found[1]["to"] == "/?check=fan&show=fail"
    assert found[2]["to"] == "/?check=version&show=pending"


def test_skipped_clients_are_not_brought_up():
    def found(open_fail: int, open_pending: int) -> list[str]:
        clients = {
            "total": 10, "ok": 5, "moved": 0, "fail": 3, "pending": 2, "missing": 0,
            "open": {"fail": open_fail, "pending": open_pending},
        }
        return [a["title"] for a in alerts(report(clients=clients))]

    # 有問題的全都略過了：一則都不提
    assert found(0, 0) == []
    # 只提還沒略過的那幾個，數字也是
    assert found(1, 0) == ["客戶端 1 個不通過（以前 Ping 得到，現在不通）"]
    assert found(0, 2) == ["客戶端 2 個待確認"]


def test_clients_to_confirm_get_their_own_alert_after_the_failing_ones():
    def found(fail: int, pending: int) -> list[dict[str, Any]]:
        clients = {
            "total": 10, "ok": 10 - fail - pending, "moved": 0,
            "fail": fail, "pending": pending, "missing": 0,
        }
        return alerts(report(clients=clients))

    both = found(3, 2)
    assert [a["key"] for a in both] == ["clients:fail", "clients:pending"]
    assert [a["level"] for a in both] == ["bad", "warn"]
    assert both[0]["title"] == "客戶端 3 個不通過（以前 Ping 得到，現在不通）"
    assert both[1]["title"] == "客戶端 2 個待確認"
    assert (both[0]["to"], both[1]["to"]) == ("/clients?show=fail", "/clients?show=pending")
    # 待確認的數量變了就算新的一則
    assert found(3, 2)[1]["sig"] == both[1]["sig"] != found(3, 5)[1]["sig"]
    # 只有其中一種時只講那一種；舊的「曾通過 / 從未通」分類不再出現
    assert [a["key"] for a in found(0, 4)] == ["clients:pending"]
    assert [a["key"] for a in found(1, 0)] == ["clients:fail"]
    assert found(0, 0) == []
    for alert in (*both, *found(0, 4), *found(1, 0)):
        assert "曾通過" not in alert["title"] and "從未通" not in alert["title"]


def test_an_alert_counts_as_new_only_when_its_members_change():
    def sig(items: list[dict[str, Any]]) -> str:
        checks = {"fan": {"title": "風扇", "items": items}}
        return alerts(report(checks=checks))[0]["sig"]

    assert sig([unit(1, "fail"), unit(2, "fail")]) == sig([unit(2, "fail"), unit(1, "fail")])
    # 一樣是兩台，但換了一台：要再提醒一次
    assert sig([unit(1, "fail"), unit(2, "fail")]) != sig([unit(1, "fail"), unit(3, "fail")])


def test_setup_gaps_are_mentioned():
    setup = report()["setup"]
    setup.update(gateways=0, version={"models_without_standard": ["C9300"]})
    keys = {a["key"] for a in alerts(report(setup=setup))}
    assert {"setup:gateway", "setup:version"} <= keys


def test_a_gateway_whose_role_is_not_rt_is_called_out():
    setup = {**report()["setup"], "gateways": 2, "gateways_wrong_role": ["S1-L1_B-M2-0-11-AGG-X"]}
    found = {a["key"]: a for a in alerts(report(setup=setup))}
    assert found["setup:gateway_role"]["level"] == "bad"
    assert "details" not in found["setup:gateway_role"]


def test_an_alert_carries_only_its_title_not_the_devices_behind_it():
    units = [
        {**unit(n, assistant.acceptance.FAIL), "reason": f"Fan {n} 故障"} for n in range(1, 9)
    ]
    found = alerts(report(checks={"fan": {"title": "風扇", "items": units}}))[0]
    assert "details" not in found and "more" not in found
    assert "sw-1" not in assistant._lines([found]) and "故障" not in assistant._lines([found])


def test_steps_run_in_order_and_the_first_unfinished_one_is_next():
    paired = {**report()["setup"], "gateways": 2}
    done = assistant.build_steps(report(setup=paired))
    assert [(s["key"], s["done"], s["current"]) for s in done] == [
        ("devices", True, False), ("version", True, False),
        ("uplink", True, False),
    ]
    assert done[0]["summary"] == "3 台列入驗收"

    setup = dict(paired)
    setup["version"] = {"models_without_standard": []}
    setup["version"]["models_without_standard"] = ["X"]
    setup["links"] = {"unmarked_gateways": [], "to_confirm": 2, "suspect": 1, "changed": 1}
    steps = assistant.build_steps(report(
        setup=setup,
        clients={"total": 10, "ok": 8, "moved": 0, "fail": 2, "pending": 0, "missing": 0},
        checks={
            "fan": {"title": "風扇", "items": [unit(1, assistant.acceptance.FAIL), unit(2, "pending")]},
            "uplink": {"title": "UPLINK", "items": [unit(3, assistant.acceptance.FAIL)]},
        },
    ))
    by = {s["key"]: s for s in steps}
    assert [s["key"] for s in steps if s["current"]] == ["version"]
    assert by["version"]["todos"][0]["to"] == "/?check=version"
    # 步驟只管準備：核對後又變了、不通過的項目是一般問題，列在「要注意的事」，不算在步驟裡
    assert [t["text"] for t in by["uplink"]["todos"]] == ["2 台等你核對（其中 1 台可疑）"]
    assert "results" not in by
    judged = dict(paired)
    judged["links"] = {"unmarked_gateways": [], "rejected": 1, "changed": 1}
    assert all(s["done"] for s in assistant.build_steps(report(
        setup=judged,
        checks={"uplink": {"title": "UPLINK", "items": [unit(3, assistant.acceptance.FAIL)]}},
    )))

    # 還沒有設備：第一步是下一步，後面的都還不能做
    # 閘道只填一台也算第一步還沒做完
    assert assistant.build_steps(report())[0]["todos"][0]["key"] == "gateway-pair"
    empty = assistant.build_steps(report(devices={"in_scope": 0, "not_in_scope": 0}))
    assert [(s["done"], s["current"], len(s["todos"])) for s in empty] == [
        (False, True, 1), (False, False, 0), (False, False, 0),
    ]


def test_device_names_and_addresses_never_reach_the_ai_and_come_back_in_the_reply():
    scrub = assistant.Scrubber(["EDGE-SW-01"])
    sent = scrub.hide("edge-sw-01 的風扇壞了，10.1.1.5 和 192.168.9.9 也怪怪的")
    assert "edge-sw-01" not in sent.lower() and "10.1.1.5" not in sent and "192.168.9.9" not in sent
    assert sent == "⟦設備1⟧ 的風扇壞了，⟦位址1⟧ 和 ⟦位址2⟧ 也怪怪的"
    assert scrub.restore("先看 ⟦設備1⟧，再看 ⟦位址2⟧。") == "先看 edge-sw-01，再看 192.168.9.9。"


def test_scrubbing_holds_for_the_awkward_cases():
    scrub = assistant.Scrubber(["EDGE-SW-01", "core", "x1.corp.example", "ab (10.0.0.1)"])
    cases = {
        "看 10.1.2.3.": ["10.1.2.3"],                                  # 句點結尾的 IP
        "aa:bb:cc:dd:ee:ff aabb.ccdd.eeff fe80::1": ["aa:bb", "aabb.ccdd", "fe80"],
        "edge-sw-01.corp.example 壞了": ["edge-sw-01", "corp.example"],  # 帶網域：網域也不能出去
        "X1 呢": ["X1"],                                               # 清單存全名、使用者打短名
        "A-B-C-9 不在清單": ["A-B-C-9"],                               # 清單以外、長得像設備名稱
    }
    for text, secrets in cases.items():
        sent = scrub.hide(text)
        assert not [s for s in secrets if s.lower() in sent.lower()], (text, sent)
        assert scrub.restore(sent) == text
    # 一般的字不受影響；使用者自己寫的「設備1」不是代號
    assert scrub.hide("score 很高，設備1 是什麼意思") == "score 很高，設備1 是什麼意思"
    assert scrub.restore("設備1 是第一台") == "設備1 是第一台"
    # 名稱跨在截斷點上也不會漏出一半
    long_turn = "x" * 990 + " EDGE-SW-01 的問題"
    assert "EDGE" not in scrub.hide(long_turn)[:1000]


class FakeAi:
    enabled = True

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.sent: list[list[dict[str, str]]] = []

    async def chat(self, messages: list[dict[str, str]]) -> str:
        self.sent.append(messages)
        return self.reply


async def test_ask_sends_the_guide_and_alerts_but_not_names(monkeypatch):
    async def fake_overview(session: Any, maintenance_id: str) -> dict[str, Any]:
        return {"alerts": [{"level": "bad", "title": "風扇 1 台不通過"}]}

    class Rows:
        def all(self) -> list[tuple[str]]:
            return [("EDGE-SW-01",)]

    class Session:
        closed = False

        async def execute(self, _query: Any) -> Rows:
            return Rows()

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(assistant, "overview", fake_overview)
    ai = FakeAi("先處理 ⟦設備1⟧ 的風扇。")
    session = Session()
    answer = await assistant.ask(
        session, "M1", ai, "EDGE-SW-01 怎麼辦？",
        [{"role": "user", "text": "10.1.1.5 是哪台"}, {"role": "assistant", "text": "是 EDGE-SW-01"}],
    )
    assert answer == "先處理 EDGE-SW-01 的風扇。"
    everything = "\n".join(m["content"] for m in ai.sent[0])
    assert "EDGE-SW-01" not in everything and "10.1.1.5" not in everything
    assert "風扇 1 台不通過" in ai.sent[0][0]["content"] and "怎麼用" in ai.sent[0][0]["content"]
    assert [m["role"] for m in ai.sent[0]] == ["system", "user", "assistant", "user"]
    assert session.closed  # 等 AI 的時候不佔著資料庫連線


async def test_brief_does_not_call_the_ai_when_there_is_nothing(monkeypatch):
    async def nothing(session: Any, maintenance_id: str) -> dict[str, Any]:
        return {"alerts": []}

    monkeypatch.setattr(assistant, "overview", nothing)
    ai = FakeAi("x")
    assert "沒有" in await assistant.brief(None, "M1", ai)
    assert ai.sent == []


def test_scrubbing_covers_domains_bare_macs_and_other_spellings():
    scrub = assistant.Scrubber(["rt-core-01.corp.example.test", "Acme IP Phone 8845", "ap"])
    for text, secret in [
        ("host9.corp.example.test 連不上", "corp.example"),
        ("寄給 admin@corp.example.test", "corp.example"),
        ("看 https://nms.corp.example.test/x 這頁", "corp.example"),
        ("aabbccddeeff", "aabbccddeeff"),
        ("aabbcc-ddeeff", "ddeeff"),
        ("AA BB CC DD EE FF", "CC DD"),
        ("::ffff:10.1.2.3", "1.2.3"),
        ("ap-aabb.ccdd.eeff", "ccdd"),
        ("rt‑core‑01 怎麼了", "core"),
        ("ｒｔ-core-01 怎麼了", "core"),
        ("sw-01 壞了", "sw-01"),
    ]:
        assert secret not in scrub.hide(text), text
    # 鄰居回報的描述文字不能把問題裡的普通字遮掉
    plain = "怎麼加入 IP，ap 是什麼 switch，版本 1.2.3"
    assert scrub.hide(plain) == plain


def test_codes_come_back_even_when_the_ai_rewrites_the_brackets():
    scrub = assistant.Scrubber(["edge-sw-01"])
    assert scrub.hide("edge-sw-01 怎麼了") == "⟦設備1⟧ 怎麼了"
    for reply in ("[設備1] 要看", "【設備 1】 要看", "〚設備1〛 要看", "⟦ 設備1 ⟧ 要看"):
        assert scrub.restore(reply) == "edge-sw-01 要看", reply


def test_stale_alert_follows_the_collect_interval():
    from datetime import datetime, timedelta, timezone

    now = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)

    def keys(hours, interval):
        data = report()
        data["setup"]["last_full_collect"] = (now - timedelta(hours=hours)).isoformat()
        return {
            a["key"] for a in assistant.build_alerts(data, now=now, interval_minutes=interval)
        }

    assert "collect:stale" in keys(4, 60)
    assert "collect:stale" not in keys(4, 0)       # 使用者關掉自動撈取
    assert "collect:stale" not in keys(4, 240)     # 間隔本來就是四小時
    assert "collect:stale" in keys(9, 240)


def test_models_left_blank_on_purpose_do_not_hold_up_the_next_step():
    """標準留空 = 不檢查：設過一個型號之後，其他留空的不再算「還沒設定」。"""
    paired = {**report()["setup"], "gateways": 2}
    none_set = {**paired, "version": {"models": 2, "models_without_standard": ["A", "B"]}}
    steps = {s["key"]: s for s in assistant.build_steps(report(setup=none_set))}
    assert not steps["version"]["done"] and steps["version"]["todos"][0]["key"] == "version"
    assert "setup:version" in {a["key"] for a in alerts(report(setup=none_set))}

    one_set = {**paired, "version": {"models": 2, "models_without_standard": ["B"]}}
    steps = {s["key"]: s for s in assistant.build_steps(report(setup=one_set))}
    assert steps["version"]["done"] and steps["version"]["summary"] == "1 個型號留空，不檢查版本"
    assert "setup:version" not in {a["key"] for a in alerts(report(setup=one_set))}
