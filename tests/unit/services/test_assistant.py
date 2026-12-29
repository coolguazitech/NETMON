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
    # Router 只填一台也算第一步還沒做完
    assert assistant.build_steps(report())[0]["todos"][0]["key"] == "gateway-pair"
    empty = assistant.build_steps(report(devices={"in_scope": 0, "not_in_scope": 0}))
    assert [(s["done"], s["current"], len(s["todos"])) for s in empty] == [
        (False, True, 1), (False, False, 0), (False, False, 0),
    ]


class FakeAi:
    enabled = True

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.sent: list[list[dict[str, str]]] = []

    async def chat(self, messages: list[dict[str, str]]) -> str:
        self.sent.append(messages)
        return self.reply


class ClosingSession:
    closed = False

    async def close(self) -> None:
        self.closed = True


async def test_ask_sends_the_guide_the_alerts_and_the_current_facts(monkeypatch):
    async def fake_overview(session: Any, maintenance_id: str) -> dict[str, Any]:
        return {"alerts": [{"level": "bad", "title": "風扇 1 台不通過"}]}

    seen: list[str] = []

    async def fake_facts(session: Any, maintenance_id: str, text: str) -> str:
        seen.append(text)
        return "- EDGE-SW-01（10.1.1.5）風扇 不通過（Fan 2 故障）"

    monkeypatch.setattr(assistant, "overview", fake_overview)
    monkeypatch.setattr(assistant.assistant_facts, "gather", fake_facts)
    ai = FakeAi("先處理 EDGE-SW-01 的風扇。")
    session = ClosingSession()
    answer = await assistant.ask(
        session, "M1", ai, "那它怎麼辦？",
        [{"role": "user", "text": "10.1.1.5 是哪台"}, {"role": "assistant", "text": "是 EDGE-SW-01"}],
    )
    assert answer == "先處理 EDGE-SW-01 的風扇。"
    system = ai.sent[0][0]["content"]
    assert "怎麼用" in system and "風扇 1 台不通過" in system and "Fan 2 故障" in system
    # 名稱照實送出去，回覆也不用再換回來
    assert ai.sent[0][1]["content"] == "10.1.1.5 是哪台"
    assert [m["role"] for m in ai.sent[0]] == ["system", "user", "assistant", "user"]
    # 前幾句提到的設備也拿去找：接著問「那它呢」才知道在講哪一台
    assert "10.1.1.5" in seen[0] and "EDGE-SW-01" in seen[0] and "那它怎麼辦" in seen[0]
    assert session.closed  # 等 AI 的時候不佔著資料庫連線


async def test_ask_still_answers_when_the_facts_cannot_be_gathered(monkeypatch):
    async def fake_overview(session: Any, maintenance_id: str) -> dict[str, Any]:
        return {"alerts": []}

    async def broken(session: Any, maintenance_id: str, text: str) -> str:
        raise RuntimeError("db gone")

    monkeypatch.setattr(assistant, "overview", fake_overview)
    monkeypatch.setattr(assistant.assistant_facts, "gather", broken)
    ai = FakeAi("到「設備」頁按「加入 IP」。")
    assert await assistant.ask(ClosingSession(), "M1", ai, "怎麼加設備") == "到「設備」頁按「加入 IP」。"
    assert "沒有整理出來" in ai.sent[0][0]["content"]


def fact_item(device_id: int, state: str, reason: str = "", ignored: bool = False) -> dict[str, Any]:
    return {
        "device_id": device_id, "device": f"EDGE-SW-{device_id:02d}", "ip": f"10.1.1.{device_id}",
        "state": state, "reason": reason, "ignored": ignored,
    }


def fact_check(title: str, units: list[dict[str, Any]]) -> dict[str, Any]:
    """和驗收結果同一個形狀：通過的在 passed，其餘在 items。"""
    live = [u for u in units if not u["ignored"]]
    return {
        "title": title,
        "items": [u for u in units if u["state"] != "pass"],
        "passed": [u for u in units if u["state"] == "pass"],
        "pass_count": sum(1 for u in units if u["state"] == "pass" or u["ignored"]),
        "fail_count": sum(1 for u in live if u["state"] == "fail"),
        "pending_count": sum(1 for u in live if u["state"] == "pending"),
    }


def test_facts_list_every_problem_with_its_reason_and_skip_what_passes_or_is_ignored():
    from app.services import assistant_facts as facts

    data = report(checks={
        "fan": fact_check("風扇", [
            fact_item(1, "pass"), fact_item(2, "fail", "Fan 2 故障"), fact_item(3, "fail", "x", ignored=True),
        ]),
        "version": fact_check("版本", [fact_item(1, "pending", "等 AI 判定")]),
    })
    text = "\n".join(facts.device_lines(data, "現在哪一台有問題"))
    assert "列入驗收 3 台" in text
    assert "風扇 通過2／不通過1／待確認0" in text   # 略過的算通過
    assert "- EDGE-SW-02（10.1.1.2）風扇 不通過（Fan 2 故障）" in text
    assert "- EDGE-SW-01（10.1.1.1）版本 待確認（等 AI 判定）" in text
    assert text.index("EDGE-SW-02") < text.index("版本 待確認")   # 不通過的排前面
    assert "EDGE-SW-03" not in text                                # 略過的不算問題
    assert "問題裡提到的設備" not in text


def test_facts_spell_out_every_check_of_a_device_the_question_names():
    from app.services import assistant_facts as facts

    data = report(checks={
        "fan": fact_check("風扇", [fact_item(1, "pass"), fact_item(2, "fail", "Fan 2 故障")]),
        "version": fact_check("版本", [fact_item(1, "pass"), fact_item(2, "pass")]),
    })
    for question in ("edge-sw-01 現在正常嗎", "10.1.1.1 呢", "SW-01 怎樣"):
        text = "\n".join(facts.device_lines(data, question))
        named = text[text.index("問題裡提到的設備"):]
        assert "- EDGE-SW-01（10.1.1.1）：風扇 通過；版本 通過" in named, question
        assert "EDGE-SW-02" not in named, question


def test_facts_cap_the_list_and_say_how_many_were_left_out():
    from app.services import assistant_facts as facts

    items = [fact_item(n, "fail", "壞了") for n in range(1, facts.MAX_DEVICE_LINES + 6)]
    lines = facts.device_lines(report(checks={"fan": fact_check("風扇", items)}), "")
    assert sum(1 for line in lines if line.startswith("- ")) == facts.MAX_DEVICE_LINES
    assert "還有 5 筆沒列出" in lines[-1]


def test_a_client_line_says_where_it_is_and_what_changed():
    from app.services import assistant_facts as facts

    row = {
        "mac_address": "00:11:22:33:44:55", "ip_address": "10.9.9.9", "status": "pending", "ping": "ok",
        "changes": {"VLAN": {"from": "10", "to": "20"}}, "missing": False, "outside": False, "moved": True,
        "switch_hostname": "EDGE-SW-01", "interface_name": "GE1/0/5", "ignored": False,
        "watchers": 2, "note_count": 1,
    }
    assert facts._client_line(row) == (
        "- 00:11:22:33:44:55（10.9.9.9）待確認：Ping 通；VLAN 10 → 20；換了位置（不影響驗收）；"
        "接在 EDGE-SW-01 GE1/0/5；2 人關注；備註 1 則"
    )
    gone = {**row, "status": "fail", "ping": "fail", "changes": {}, "moved": False, "watchers": 0, "note_count": 0}
    assert facts._client_line(gone) == "- 00:11:22:33:44:55（10.9.9.9）不通過：現在 Ping 不通；接在 EDGE-SW-01 GE1/0/5"


async def test_brief_does_not_call_the_ai_when_there_is_nothing(monkeypatch):
    async def nothing(session: Any, maintenance_id: str) -> dict[str, Any]:
        return {"alerts": []}

    monkeypatch.setattr(assistant, "overview", nothing)
    ai = FakeAi("x")
    assert "沒有" in await assistant.brief(None, "M1", ai)
    assert ai.sent == []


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
