"""Client ping, the whole way: request to the ping service → stored → shown on the case."""
from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.models import Case
from app.services import client_ping, ping_service
from app.services.case_service import CaseService

from ._db import session_context
from .test_client_discovery import A, B, MID, assemble, before_maintenance, db  # noqa: F401

pytest.importorskip("aiosqlite")


@pytest.fixture
def service(db, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """A ping service that answers like the real one; `down` is what does not answer."""
    state = {"down": set(), "silent": set(), "status": 200, "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        state["requests"].append(body)
        if state["status"] != 200 or set(body["addresses"]) & state["silent"]:
            return httpx.Response(state["status"] if state["status"] != 200 else 504, text="rejected")
        return httpx.Response(200, json={"result": {
            ip: {"is_alive": ip not in state["down"]} for ip in body["addresses"]
        }})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        ping_service.httpx, "AsyncClient",
        lambda **_: real(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(settings, "snmp_mock", False)
    monkeypatch.setattr(settings.nmsping, "base_urls", {"F18": "http://ping.test"})
    monkeypatch.setattr("app.db.base.get_session_context", session_context(db))
    logged: list[str] = []

    async def write_log(**entry) -> None:
        logged.append(entry["summary"])

    monkeypatch.setattr("app.services.system_log.write_log", write_log)
    client_ping._last_outcome.clear()
    client_ping._unanswered.clear()
    ping_service._failure_logged.clear()
    state["logged"] = logged
    return state


async def shown(factory) -> dict[str, bool | None]:
    """What the case of each client says after the routine assembly."""
    await assemble(snapshot=False)
    async with factory() as s:
        cases = CaseService()
        await cases.sync_cases(MID, s)
        await cases.update_ping_status(MID, s)
        await cases.record_first_pings(MID, s)
        return dict((await s.execute(
            select(Case.mac_address, Case.last_ping_reachable).where(Case.maintenance_id == MID)
        )).all())


async def test_a_client_that_answers_shows_as_reachable(db, service) -> None:  # noqa: F811
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()

    assert await client_ping.ping_clients(MID) == 2
    result = await shown(db)

    assert result[A] is True
    assert result[B] is None  # 沒有 IP 的不會被 Ping
    # 先快速問一次；通的再打 3 個封包確認
    assert [r["count"] for r in service["requests"]] == [2, 3]
    assert service["requests"][1]["timeout"] == 1.0
    assert service["logged"] == ["客戶端 Ping：送出 2 個 IP，Ping 服務回答 2 個，2 個通"]


async def test_reachability_follows_later_rounds(db, service) -> None:  # noqa: F811
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()

    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is True
    service["down"] = {"10.1.100.10"}
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is False
    service["down"] = set()
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is True


async def test_a_service_that_rejects_the_request_is_reported(db, service) -> None:  # noqa: F811
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    service["status"] = 422

    assert await client_ping.ping_clients(MID) == 0
    assert (await shown(db))[A] is None
    assert "客戶端 Ping：送出 2 個 IP，Ping 服務沒有回答任何一個" in service["logged"]
    assert any("HTTP 422：rejected" in line for line in service["logged"])
    # 同一種情況不會每一輪都寫
    count = len(service["logged"])
    await client_ping.ping_clients(MID)
    assert len(service["logged"]) == count


async def _ignore(factory, mac: str) -> None:
    from app.services import client_timeline

    async with factory() as s:
        case = (await s.execute(
            select(Case).where(Case.maintenance_id == MID, Case.mac_address == mac)
        )).scalar_one()
        assert client_timeline.set_ignored(case, True)
        await s.commit()


async def _ignored(factory) -> dict[str, bool]:
    from app.db.models import CaseStatus

    async with factory() as s:
        await CaseService().update_change_flags(MID, s)
    async with factory() as s:
        return {
            mac: status == CaseStatus.IGNORED
            for mac, status in (await s.execute(
                select(Case.mac_address, Case.status).where(Case.maintenance_id == MID)
            )).all()
        }


async def test_an_ignore_made_by_a_person_is_never_lifted_by_the_system(
    db, service,  # noqa: F811
) -> None:
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    service["down"] = {"10.1.100.10"}
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is False
    await _ignore(db, A)
    assert (await _ignored(db))[A] is True

    # 它自己好了：人略過的系統不動，只有人能取消
    service["down"] = set()
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is True

    assert (await _ignored(db))[A] is True
    assert not any("自動取消略過" in line for line in service["logged"])


async def test_an_ignore_made_while_passing_stays(db, service) -> None:  # noqa: F811
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is True
    await _ignored(db)
    await _ignore(db, A)

    assert (await _ignored(db))[A] is True


async def _by_system(factory) -> dict[str, bool]:
    from app.services import client_timeline

    async with factory() as s:
        await CaseService().update_change_flags(MID, s)
    async with factory() as s:
        return {
            case.mac_address: client_timeline.ignored_by_system(case)
            for case in (await s.execute(select(Case).where(Case.maintenance_id == MID))).scalars()
        }


async def test_a_client_without_an_ip_is_skipped_by_the_system_until_it_gets_one(
    db, service,  # noqa: F811
) -> None:
    from app.db.models import MaintenanceMacList

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await client_ping.ping_clients(MID)
    await shown(db)

    # B 沒有 IP、從來沒 Ping 通過：系統自己略過；A Ping 得到，不動
    skipped = await _by_system(db)
    assert (skipped[A], skipped[B]) == (False, True)
    assert any("自動略過" in line for line in service["logged"])

    # 拿到 IP 了：原因不在了，自動取消略過（就算還沒 Ping 通）
    async with db() as s:
        client = (await s.execute(
            select(MaintenanceMacList).where(MaintenanceMacList.mac_address == B)
        )).scalar_one()
        client.ip_address = "10.1.100.99"
        await s.commit()
    assert (await _ignored(db))[B] is False


async def test_the_system_does_not_skip_again_what_someone_brought_back(
    db, service,  # noqa: F811
) -> None:
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await client_ping.ping_clients(MID)
    await shown(db)
    assert (await _by_system(db))[B] is True

    async with db() as s:
        case = (await s.execute(
            select(Case).where(Case.maintenance_id == MID, Case.mac_address == B)
        )).scalar_one()
        assert client_timeline.set_ignored(case, False)
        await s.commit()

    assert (await _ignored(db))[B] is False
    assert (await _ignored(db))[B] is False


async def test_one_search_box_finds_by_any_column_and_counts_each_condition(
    db, service,  # noqa: F811
) -> None:
    from app.services import client_timeline

    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await client_ping.ping_clients(MID)
    await shown(db)
    await _by_system(db)

    async with db() as s:
        everything = await client_timeline.list_clients(s, MID)
        no_ip = await client_timeline.list_clients(s, MID, search="沒有 IP")
        # 空白隔開的每個字都要有：不同欄位的字可以一起搜
        both = await client_timeline.list_clients(s, MID, search=f"{A[-5:]} 通過")
        neither = await client_timeline.list_clients(s, MID, search=f"{A[-5:]} 不存在的字")
        picked = await client_timeline.list_clients(
            s, MID, filters=client_timeline.clean_filters({"skipped_by": "system"}),
        )

    assert [r["mac_address"] for r in no_ip["items"]] == [B]
    assert [r["mac_address"] for r in both["items"]] == [A]
    assert neither["items"] == []
    assert [r["mac_address"] for r in picked["items"]] == [B]
    assert everything["facets"]["has_ip:no"] == 1
    assert everything["facets"]["skipped_by:system"] == 1
    assert "ping:fail" not in everything["facets"]
    # 藥丸上的數字只看搜尋的字，不看勾了哪些條件
    assert picked["facets"] == everything["facets"]


def test_enough_packets_must_come_back_for_a_ping_to_count() -> None:
    """抖一下、掉幾個封包不算通：收到的比例要到門檻。沒有封包數時只看 is_alive。"""
    raw = json.dumps({"result": {
        "10.0.0.1": {"is_alive": True, "packets_sent": 20, "packets_received": 19},
        "10.0.0.2": {"is_alive": True, "packets_sent": 20, "packets_received": 18},
        "10.0.0.3": {"is_alive": True, "packet_loss": 0.05},
        "10.0.0.4": {"is_alive": True, "packet_loss": 0.2},
        "10.0.0.5": {"is_alive": True},
        "10.0.0.6": {"is_alive": False, "packets_sent": 20, "packets_received": 0},
    }})

    def alive(min_ratio):
        return {
            item.target[-1]: item.is_reachable
            for item in ping_service.parse_ping_response(raw, min_ratio)
        }

    assert alive(0.95) == {
        "1": True, "2": False, "3": True, "4": False, "5": True, "6": False,
    }
    # 不要求比例（設備 Ping）：有回就算通
    assert alive(None) == {"1": True, "2": True, "3": True, "4": True, "5": True, "6": False}


async def test_only_clients_that_answer_get_the_long_ping(db, service) -> None:  # noqa: F811
    """不通的 IP 不打很多封包：那種請求要等很久，Ping 服務會逾時。"""
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    asked = lambda: [(r["count"], r["addresses"]) for r in service["requests"]]  # noqa: E731

    await client_ping.ping_clients(MID)
    first = asked()
    everyone = first[0][1]
    assert first == [(2, everyone), (client_ping.PACKETS, everyone)]

    service["requests"].clear()
    service["down"] = {everyone[0]}
    await client_ping.ping_clients(MID)
    assert asked() == [(2, everyone), (client_ping.PACKETS, everyone[1:])]


async def test_a_long_ping_that_fails_falls_back_to_the_quick_answer(
    db, service, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    real = ping_service.ping_addresses

    async def flaky(group, addresses, **kw):
        return {} if kw.get("count") else await real(group, addresses, **kw)

    monkeypatch.setattr(ping_service, "ping_addresses", flaky)

    assert await client_ping.ping_clients(MID) == 2
    assert (await shown(db))[A] is True


async def test_no_answer_from_the_ping_service_keeps_the_last_answer_for_a_few_rounds(
    db, service, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """請求逾時、這一輪沒有答案的 IP 不是不通：沿用上一輪的，連續太多輪才變成沒有結果。"""
    monkeypatch.setattr(settings.nmsping, "chunk_size", 1)     # 一個 IP 一個請求
    async with db() as s:
        await before_maintenance(s)
        await s.commit()
    await assemble()
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is True
    everyone = sorted({r["addresses"][0] for r in service["requests"]})

    service["silent"] = {everyone[0]}          # A 的 IP 這幾輪 Ping 服務都答不出來
    for _ in range(client_ping.CARRY_ROUNDS):
        await client_ping.ping_clients(MID)
        assert (await shown(db))[A] is True
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is None

    service["silent"] = set()                  # 服務恢復：照實際的答案
    service["down"] = {everyone[0]}
    await client_ping.ping_clients(MID)
    assert (await shown(db))[A] is False
