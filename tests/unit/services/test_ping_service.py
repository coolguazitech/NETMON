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
    monkeypatch.setattr(ping_service, "CHUNK_SIZE", 2)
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

    assert calls == 3
    assert set(result) == {"10.0.0.1", "10.0.0.2", "10.0.0.5"}
