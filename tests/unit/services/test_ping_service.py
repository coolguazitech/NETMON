"""Unit tests for the ping service client (app.services.ping_service)."""
from __future__ import annotations

import json

import httpx
import pytest

from app.core.config import settings
from app.core.enums import TenantGroup
from app.services import ping_service
from app.services.ping_service import parse_ping_response, ping_addresses


@pytest.fixture
def fab_url(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(
        settings.nmsping, "base_urls", {"F12": "http://ping-f12.test/"},
    )
    monkeypatch.setattr(settings.nmsping, "endpoint", "/api/v1/ping")
    return "http://ping-f12.test/api/v1/ping"


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_parse_json() -> None:
    raw = json.dumps({"result": {
        "10.0.0.1": {"is_alive": True}, "10.0.0.2": {"is_alive": False},
        "10.0.0.3": "garbage",
    }})
    assert {r.target: r.is_reachable for r in parse_ping_response(raw)} == {
        "10.0.0.1": True, "10.0.0.2": False, "10.0.0.3": False,
    }


def test_parse_csv() -> None:
    raw = "IP,Reachable,Latency_ms\n10.0.0.1,True,1.2\n10.0.0.2,False,\n\nbad"
    assert {r.target: r.is_reachable for r in parse_ping_response(raw)} == {
        "10.0.0.1": True, "10.0.0.2": False,
    }


def test_parse_empty() -> None:
    assert parse_ping_response("  ") == []


async def test_ping_uses_the_fab_url_and_dedupes(fab_url: str) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        addresses = json.loads(request.content)["addresses"]
        return httpx.Response(200, json={
            "result": {ip: {"is_alive": ip != "10.0.0.2"} for ip in addresses},
        })

    async with _client(handler) as http:
        result = await ping_addresses(
            TenantGroup.F12, ["10.0.0.2", "10.0.0.1", "10.0.0.1"], http=http,
        )

    assert result == {"10.0.0.1": True, "10.0.0.2": False}
    assert len(seen) == 1
    assert str(seen[0].url) == fab_url
    assert json.loads(seen[0].content)["addresses"] == ["10.0.0.1", "10.0.0.2"]


async def test_ping_without_url_for_the_fab_answers_nothing(fab_url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("must not call the service")

    async with _client(handler) as http:
        assert await ping_addresses(TenantGroup.F18, ["10.0.0.1"], http=http) == {}


async def test_failed_request_means_unknown_not_unreachable(fab_url: str) -> None:
    async with _client(lambda r: httpx.Response(503)) as http:
        assert await ping_addresses(TenantGroup.F12, ["10.0.0.1"], http=http) == {}


async def test_ip_missing_from_the_response_is_left_out(fab_url: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {
            "10.0.0.1": {"is_alive": True}, "192.0.2.9": {"is_alive": True},
        }})

    async with _client(handler) as http:
        result = await ping_addresses(
            TenantGroup.F12, ["10.0.0.1", "10.0.0.2"], http=http,
        )
    assert result == {"10.0.0.1": True}


async def test_large_lists_are_chunked_and_one_bad_chunk_is_isolated(
    fab_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.nmsping, "chunk_size", 2)
    ping_service._failure_logged.clear()
    logged: list[str] = []

    async def write_log(**entry) -> None:
        logged.append(entry["summary"])

    monkeypatch.setattr("app.services.system_log.write_log", write_log)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 2:
            return httpx.Response(500)
        addresses = json.loads(request.content)["addresses"]
        return httpx.Response(200, json={
            "result": {ip: {"is_alive": True} for ip in addresses},
        })

    ips = [f"10.0.0.{i}" for i in range(1, 6)]
    async with _client(handler) as http:
        result = await ping_addresses(TenantGroup.F12, ips, http=http)

    # 被退回的那一批拆開再送，裡面的位址還是拿得到結果
    assert calls == 5
    assert set(result) == set(ips)
    # 失敗的原因要讓使用者看得到；同一種原因短時間內只寫一次
    assert logged == ["Ping 服務（F12）3 個請求裡有 1 個失敗：HTTP 500："]
    async with _client(lambda r: httpx.Response(500)) as http:
        assert await ping_addresses(TenantGroup.F12, ips, http=http) == {}
    assert len(logged) == 1


async def test_a_request_carries_at_most_twenty_addresses_by_default(fab_url: str) -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sizes.append(len(body["addresses"]))
        assert body["concurrent_tasks"] <= len(body["addresses"])
        return httpx.Response(200, json={
            "result": {ip: {"is_alive": True} for ip in body["addresses"]},
        })

    ips = [f"10.0.{i // 250}.{i % 250 + 1}" for i in range(45)]
    async with _client(handler) as http:
        result = await ping_addresses(TenantGroup.F12, ips, http=http)

    assert sorted(sizes) == [5, 20, 20] and len(result) == 45


async def test_one_address_the_service_rejects_does_not_take_the_rest_with_it(
    fab_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ping_service._failure_logged.clear()

    async def write_log(**entry) -> None:
        pass

    monkeypatch.setattr("app.services.system_log.write_log", write_log)

    def handler(request: httpx.Request) -> httpx.Response:
        addresses = json.loads(request.content)["addresses"]
        if "10.0.0.7" in addresses:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json={
            "result": {ip: {"is_alive": True} for ip in addresses},
        })

    ips = [f"10.0.0.{i}" for i in range(1, 13)]
    async with _client(handler) as http:
        result = await ping_addresses(TenantGroup.F12, ips, http=http)

    assert set(result) == set(ips) - {"10.0.0.7"}


async def test_a_service_that_rejects_everything_is_not_hammered(
    fab_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ping_service._failure_logged.clear()

    async def write_log(**entry) -> None:
        pass

    monkeypatch.setattr("app.services.system_log.write_log", write_log)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    ips = [f"10.0.{i // 250}.{i % 250 + 1}" for i in range(2000)]
    async with _client(handler) as http:
        assert await ping_addresses(TenantGroup.F12, ips, http=http) == {}

    assert calls <= 100 + 2 * ping_service.SPLIT_BUDGET


async def test_addresses_that_cannot_be_pinged_are_not_sent(fab_url: str) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        addresses = json.loads(request.content)["addresses"]
        sent.extend(addresses)
        return httpx.Response(200, json={
            "result": {ip: {"is_alive": True} for ip in addresses},
        })

    async with _client(handler) as http:
        result = await ping_addresses(
            TenantGroup.F12,
            ["10.0.0.1 ", "", "0.0.0.0", "not-an-ip", "fe80::1", "224.0.0.5", "169.254.1.1"],
            http=http,
        )

    assert sent == ["10.0.0.1"]
    assert result == {"10.0.0.1": True}


async def test_a_busy_service_is_not_sent_more_requests(
    fab_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """504 是 Ping 服務忙不過來：拆開再送只會讓它更忙。"""
    ping_service._failure_logged.clear()

    async def write_log(**entry) -> None:
        pass

    monkeypatch.setattr("app.services.system_log.write_log", write_log)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(504)

    ips = [f"10.0.0.{i + 1}" for i in range(200)]
    async with _client(handler) as http:
        assert await ping_addresses(TenantGroup.F12, ips, http=http) == {}

    assert 0 < calls <= -(-200 // settings.nmsping.chunk_size)     # 沒有拆開多送


@pytest.mark.asyncio
async def test_a_service_that_keeps_failing_is_not_sent_the_rest(
    fab_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服務答不出來時，剩下的幾百個請求不再一個一個等到逾時。"""
    monkeypatch.setattr(settings.nmsping, "chunk_size", 1)
    ping_service._failure_logged.clear()

    async def write_log(**entry) -> None:
        pass

    monkeypatch.setattr("app.services.system_log.write_log", write_log)
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(504, text="Gateway Time-out")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await ping_addresses(
            TenantGroup.F12, [f"10.0.{n // 250}.{n % 250 + 1}" for n in range(400)], http=http,
        )

    assert result == {}
    assert 0 < len(asked) <= ping_service.GIVE_UP_AFTER + settings.nmsping.chunk_concurrency


@pytest.mark.asyncio
async def test_a_few_failures_do_not_stop_the_rest(
    fab_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings.nmsping, "chunk_size", 1)
    ping_service._failure_logged.clear()

    async def write_log(**entry) -> None:
        pass

    monkeypatch.setattr("app.services.system_log.write_log", write_log)
    seen = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json

        seen[0] += 1
        if seen[0] % 4 == 0:
            return httpx.Response(504, text="Gateway Time-out")
        ip = _json.loads(request.content)["addresses"][0]
        return httpx.Response(200, json={"result": {ip: {"is_alive": True}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        result = await ping_addresses(
            TenantGroup.F12, [f"10.0.0.{n + 1}" for n in range(200)], http=http,
        )

    assert seen[0] == 200 and len(result) == 150
