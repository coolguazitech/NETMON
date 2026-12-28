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
    state = {"down": set(), "status": 200, "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        state["requests"].append(body)
        if state["status"] != 200:
            return httpx.Response(state["status"], text="rejected")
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
    # 送出去的請求和設備 Ping 的一樣
    assert service["requests"][0]["count"] == 2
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
