"""餐點狀態：誰可以看、誰可以改。跑在真的（SQLite）資料庫上。"""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.endpoints import meals as meals_api
from app.api.endpoints.auth import get_current_user

from ..services._db import make_database

pytest.importorskip("aiosqlite")

A, B = "M-1", "M-2"


class Env:
    def __init__(self, http: AsyncClient, app: FastAPI) -> None:
        self.http, self.app = http, app

    def login(self, role: str = "ROOT", maintenance_id: str | None = None) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "user_id": 1, "username": "someone", "role": role, "maintenance_id": maintenance_id,
        }

    async def zone(self, code: str = "HSP", mid: str = A) -> dict:
        zones = (await self.http.get(f"/meals/{mid}")).json()["zones"]
        return next(z for z in zones if z["zone_code"] == code)


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine, factory = await make_database(tmp_path)

    async def no_log(**_: object) -> None:
        return None

    monkeypatch.setattr(meals_api, "get_session_context", lambda: factory())
    monkeypatch.setattr(meals_api, "write_log", no_log)
    app = FastAPI()
    app.include_router(meals_api.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(http, app)
        env.login()
        yield env
    await engine.dispose()


async def test_update_and_reset(env: Env) -> None:
    r = await env.http.put(f"/meals/{A}/HSP", json={"status": "arrived", "meal_count": 30})
    assert r.status_code == 200, r.text
    zone = await env.zone()
    assert zone["status"].lower() == "arrived" and zone["meal_count"] == 30
    assert zone["arrived_time"]
    # 別場歲修不受影響
    assert (await env.zone(mid=B))["status"] == "no_meal"

    assert (await env.http.post(f"/meals/{A}/reset")).status_code == 200
    zone = await env.zone()
    assert zone["status"].lower() == "no_meal" and zone["meal_count"] == 0


async def test_guest_can_look_but_not_change(env: Env) -> None:
    env.login("GUEST", A)
    assert (await env.http.get(f"/meals/{A}")).status_code == 200
    assert (await env.http.put(f"/meals/{A}/HSP", json={"status": "arrived"})).status_code == 403
    assert (await env.http.post(f"/meals/{A}/reset")).status_code == 403
    assert (await env.zone())["status"] == "no_meal"


async def test_only_the_assigned_maintenance(env: Env) -> None:
    env.login("PM", A)
    assert (await env.http.put(f"/meals/{A}/HSP", json={"status": "pending"})).status_code == 200
    assert (await env.http.get(f"/meals/{B}")).status_code == 403
    assert (await env.http.put(f"/meals/{B}/HSP", json={"status": "arrived"})).status_code == 403
    assert (await env.http.post(f"/meals/{B}/reset")).status_code == 403


@pytest.mark.parametrize("body", [
    {"status": "eaten"},
    {"status": "pending", "expected_time": "noon"},
    {"status": "pending", "meal_count": -1},
    {"status": "pending", "notes": "x" * 501},
])
async def test_bad_input_is_refused_not_a_crash(env: Env, body: dict) -> None:
    assert (await env.http.put(f"/meals/{A}/HSP", json=body)).status_code == 400
    assert (await env.http.put(f"/meals/{A}/XXX", json={"status": "pending"})).status_code == 400
