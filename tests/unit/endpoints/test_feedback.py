"""給開發者的建議、訪客的名字。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.endpoints import assistant as endpoint
from app.api.endpoints.auth import _guest_token, guest_named
from app.core.config import settings


@pytest.fixture
async def http(monkeypatch):
    logs: list[dict] = []

    async def record(**values):
        logs.append(values)

    monkeypatch.setattr(endpoint, "write_log", record)
    monkeypatch.setattr(settings, "jwt_secret", "x" * 40)
    endpoint._suggested.clear()
    app = FastAPI()
    app.include_router(endpoint.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.logs = logs
        yield client


async def test_anyone_can_leave_a_suggestion_and_it_lands_in_the_log(http):
    sent = await http.post(
        "/assistant/feedback",
        json={"text": "表格想要可以排序\n還有匯出", "maintenance_id": "M-1", "page": "/clients"},
        headers={"Authorization": f"Bearer {_guest_token('小明', 'h1')}"},
    )
    assert sent.status_code == 200
    (log,) = http.logs
    assert log["summary"] == "給開發者的建議：表格想要可以排序"
    assert "還有匯出" in log["detail"] and "/clients" in log["detail"]
    assert (log["username"], log["maintenance_id"], log["module"]) == ("小明（訪客）", "M-1", "feedback")

    assert (await http.post("/assistant/feedback", json={"text": "   "})).status_code == 400
    assert (await http.post("/assistant/feedback", json={"text": "x" * 1001})).status_code == 422


async def test_suggestions_cannot_be_used_to_flood_the_log(http):
    codes = [(await http.post("/assistant/feedback", json={"text": "再一則"})).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_a_visitor_is_known_by_the_name_they_gave():
    assert guest_named(None)["display_name"] == "訪客"
    named = guest_named("小明")
    assert (named["display_name"], named["user_id"], named["role"]) == ("小明（訪客）", None, "GUEST")
    assert guest_named("  \x07a" + "b" * 40)["guest_name"] == "a" + "b" * 19
