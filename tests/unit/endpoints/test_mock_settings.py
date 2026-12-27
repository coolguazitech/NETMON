"""模擬資料的「維修前 / 維修後」切換：只在模擬模式、只有管理員。"""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints import mock_settings as api
from app.api.endpoints.auth import get_current_user
from app.db.base import get_async_session
from app.snmp import mock_data

from ..services._db import make_database

pytest.importorskip("aiosqlite")


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine, factory = await make_database(tmp_path)

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    logs: list[str] = []

    async def fake_audit(user, summary, **_):
        logs.append(summary)

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_async_session] = session_dep
    monkeypatch.setattr(api, "audit", fake_audit)
    monkeypatch.setattr(api.settings, "snmp_mock", True)

    def login(role: str = "ROOT") -> None:
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": 1, "username": "someone", "role": role, "maintenance_id": None,
        }

    login()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http, login, factory, logs
    mock_data.set_mock_phase("before")
    await engine.dispose()


async def test_switching_changes_the_data_and_survives_a_restart(env) -> None:
    http, _login, factory, logs = env
    assert (await http.get("/settings/mock")).json() == {"enabled": True, "phase": "before", "can_switch": True}

    r = await http.put("/settings/mock", json={"phase": "after"})
    assert r.status_code == 200 and r.json()["phase"] == "after"
    assert mock_data.mock_phase() == "after" and logs == ["模擬資料切到「維修後」"]

    mock_data.set_mock_phase("before")  # 重新啟動
    async with factory() as session:
        await api.load(session)
    assert mock_data.mock_phase() == "after"

    assert (await http.put("/settings/mock", json={"phase": "tomorrow"})).status_code == 400


async def test_others_can_see_the_phase_but_not_switch(env) -> None:
    http, login, _factory, _logs = env
    login("PM")
    assert (await http.get("/settings/mock")).json() == {"enabled": True, "phase": "before", "can_switch": False}
    assert (await http.put("/settings/mock", json={"phase": "after"})).status_code == 403
    assert mock_data.mock_phase() == "before"


async def test_outside_mock_mode_there_is_nothing_to_switch(env, monkeypatch: pytest.MonkeyPatch) -> None:
    http, _login, _factory, _logs = env
    monkeypatch.setattr(api.settings, "snmp_mock", False)
    assert (await http.get("/settings/mock")).json() == {"enabled": False, "phase": None, "can_switch": False}
    assert (await http.put("/settings/mock", json={"phase": "after"})).status_code == 400
    assert mock_data.mock_phase() == "before"
