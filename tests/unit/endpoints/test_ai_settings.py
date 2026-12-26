"""AI 連線設定：在介面上存、只有管理員、金鑰不外流。跑在真的（SQLite）資料庫上。"""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints import ai_settings as api
from app.api.endpoints.auth import get_current_user
from app.core.config import settings
from app.db.base import get_async_session
from app.services import ai_client, ai_settings

from ..services._db import make_database

pytest.importorskip("aiosqlite")

URL = "http://ai.test/v1"


class Env:
    def __init__(self, http: AsyncClient, app: FastAPI, factory) -> None:
        self.http, self.app, self.factory = http, app, factory
        self.logs: list[str] = []

    def login(self, role: str = "ROOT") -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "user_id": 1, "username": "someone", "role": role, "maintenance_id": None,
        }


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine, factory = await make_database(tmp_path)

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_async_session] = session_dep
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(http, app, factory)

        async def fake_audit(user, summary, **_):
            env.logs.append(summary)

        monkeypatch.setattr(api, "audit", fake_audit)
        monkeypatch.setattr(api.ai_parse, "ensure_running", lambda: False)
        monkeypatch.setattr(settings.ai, "base_url", "")
        monkeypatch.setattr(settings.ai, "api_key", "")
        ai_settings._apply(None)
        env.login()
        yield env
    ai_settings._apply(None)
    await engine.dispose()


async def test_starts_from_env_then_the_saved_values_win(env: Env) -> None:
    before = (await env.http.get("/settings/ai")).json()
    assert before["source"] == "env" and before["enabled"] is False and before["base_url"] == ""

    r = await env.http.put("/settings/ai", json={
        "base_url": f"  {URL}  ", "api_key": "secret-key", "model": "m-1",
        "min_interval_seconds": 3, "parse_batch_chars": 12000,
    })
    assert r.status_code == 200, r.text
    after = r.json()
    assert (after["source"], after["enabled"], after["base_url"], after["model"]) == ("ui", True, URL, "m-1")
    assert after["min_interval_seconds"] == 3 and after["parse_batch_chars"] == 12000
    # 正在用的連線也跟著換
    assert ai_client.get_ai_client().enabled and ai_client.get_ai_client().model == "m-1"

    # 重新啟動（從資料庫載回來）還在
    ai_settings._apply(None)
    assert not ai_client.get_ai_client().enabled
    async with env.factory() as session:
        await ai_settings.load(session)
    assert ai_settings.effective().base_url == URL and ai_settings.effective().api_key == "secret-key"


async def test_the_key_never_comes_back_and_never_reaches_the_log(env: Env) -> None:
    r = await env.http.put("/settings/ai", json={"base_url": URL, "api_key": "secret-key"})
    assert "secret-key" not in r.text and r.json()["has_api_key"] is True
    assert "secret-key" not in (await env.http.get("/settings/ai")).text
    assert env.logs and all("secret-key" not in line and "ai.test" not in line for line in env.logs)

    # 沒給金鑰 = 維持原樣；給空字串 = 清掉
    await env.http.put("/settings/ai", json={"model": "m-2"})
    assert ai_settings.effective().api_key == "secret-key"
    r = await env.http.put("/settings/ai", json={"api_key": ""})
    assert r.json()["has_api_key"] is False


async def test_only_the_administrator(env: Env) -> None:
    for role in ("PM", "GUEST"):
        env.login(role)
        assert (await env.http.get("/settings/ai")).status_code == 403
        assert (await env.http.put("/settings/ai", json={"base_url": URL})).status_code == 403
        assert (await env.http.post("/settings/ai/test", json={"base_url": URL})).status_code == 403
        assert (await env.http.delete("/settings/ai")).status_code == 403
    assert ai_settings.effective().base_url == ""


@pytest.mark.parametrize("body", [
    {"base_url": "ai.test/v1"},
    {"base_url": "ftp://ai.test"},
    {"base_url": URL, "max_concurrency": 0},
    {"base_url": URL, "min_interval_seconds": -1},
    {"base_url": URL, "parse_batch_chars": 10},
    {"base_url": URL, "parse_batch_size": 999},
])
async def test_bad_values_are_refused(env: Env, body: dict) -> None:
    assert (await env.http.put("/settings/ai", json=body)).status_code == 400
    assert ai_settings.effective().base_url == ""


async def test_clearing_the_url_turns_ai_off_and_reset_goes_back_to_env(env: Env) -> None:
    await env.http.put("/settings/ai", json={"base_url": URL})
    r = await env.http.put("/settings/ai", json={"base_url": ""})
    assert r.json()["enabled"] is False and r.json()["source"] == "ui"
    r = await env.http.delete("/settings/ai")
    assert r.json()["source"] == "env"


async def test_connection_test_uses_the_typed_values_and_saves_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "bad" in str(request.url):
            return httpx.Response(401)
        return httpx.Response(200, text='{"ok": true}')

    real = api.AiClient
    monkeypatch.setattr(
        api, "AiClient",
        lambda cfg: real(cfg, http=httpx.AsyncClient(transport=httpx.MockTransport(handler))),
    )

    r = await env.http.post("/settings/ai/test", json={"base_url": URL, "api_key": "k", "model": "m-9"})
    body = r.json()
    assert body["ok"] is True and body["format"] == "純文字" and body["reply"] == '{"ok": true}'
    assert seen[0].headers["authorization"] == "Bearer k" and b'"m-9"' in seen[0].content
    assert str(seen[0].url) == f"{URL}/chat/completions"

    body = (await env.http.post("/settings/ai/test", json={"base_url": "http://bad.test/v1"})).json()
    assert body["ok"] is False and "401" in body["error"] and "bad.test" not in body["error"]

    assert (await env.http.post("/settings/ai/test", json={})).status_code == 400
    # 測試不會存任何東西
    assert ai_settings.effective().base_url == "" and not env.logs
