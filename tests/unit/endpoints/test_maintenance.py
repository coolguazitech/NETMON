"""Creating, activating, pausing and deleting a maintenance."""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.api.endpoints import maintenance as maintenance_api
from app.api.endpoints.auth import get_current_user
from app.core.enums import ClientDetectionStatus, TenantGroup, UserRole
from app.db.base import Base, get_async_session
from app.db.models import (
    AiParseJob,
    Contact,
    ContactCategory,
    Device,
    Judgement,
    MaintenanceConfig,
    MaintenanceMacList,
    User,
    VersionStandard,
)
from app.services import discovery

pytest.importorskip("aiosqlite")

ROOT = {"user_id": 1, "username": "root", "role": "ROOT", "maintenance_id": None}
PM = {"user_id": 2, "username": "pm", "role": "PM", "maintenance_id": "M-1"}


class FakeDiscovery:
    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.cancelled: list[str] = []

    async def start(self, maintenance_id: str, *, trigger: str, scope: str) -> None:
        self.started.append((maintenance_id, scope))

    async def cancel(self, maintenance_id: str) -> None:
        self.cancelled.append(maintenance_id)


class Env:
    def __init__(self, http: AsyncClient, app: FastAPI, factory, runs: FakeDiscovery) -> None:
        self.http, self.app, self.factory, self.runs = http, app, factory, runs

    def login(self, user: dict[str, Any]) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: user

    async def count(self, model: Any, maintenance_id: str) -> int:
        async with self.factory() as s:
            return int(await s.scalar(
                select(func.count()).select_from(model)
                .where(model.maintenance_id == maintenance_id)
            ))


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def no_log(**kwargs: Any) -> None:
        return None

    runs = FakeDiscovery()
    monkeypatch.setattr(maintenance_api, "write_log", no_log)
    monkeypatch.setattr(discovery, "get_discovery_service", lambda: runs)

    app = FastAPI()
    app.include_router(maintenance_api.router)
    app.dependency_overrides[get_async_session] = session_dep
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(http, app, factory, runs)
        env.login(ROOT)
        yield env
    await engine.dispose()


async def test_a_new_maintenance_is_active_right_away_and_ids_are_kept_url_safe(env: Env) -> None:
    created = await env.http.post("/maintenance", json={"id": "  M-1 ", "name": " 年度專案 "})
    assert created.status_code == 200
    body = created.json()
    assert (body["id"], body["name"], body["is_active"]) == ("M-1", "年度專案", True)
    assert "remaining_seconds" not in body and "max_seconds" not in body

    for bad in ("", "  ", "a/b", "有中文", "a b", "-x", "x" * 51):
        assert (await env.http.post("/maintenance", json={"id": bad})).status_code == 422, bad
    # 大小寫不同也算同一個
    again = await env.http.post("/maintenance", json={"id": "m-1"})
    assert (again.status_code, again.json()["detail"]) == (400, "這個專案 ID 已經有了")


async def test_at_most_three_maintenances_exist_at_once(env: Env) -> None:
    for mid in ("M-1", "M-2", "M-3"):
        assert (await env.http.post("/maintenance", json={"id": mid})).status_code == 200
    full = await env.http.post("/maintenance", json={"id": "M-4"})
    assert (full.status_code, full.json()["detail"]) == (400, "最多同時 3 個專案，請先刪除一個")
    # 沒有暫停這件事了
    assert (await env.http.patch("/maintenance/M-1/toggle-active")).status_code in (404, 405)

    assert (await env.http.delete("/maintenance/M-1")).status_code == 200
    assert (await env.http.post("/maintenance", json={"id": "M-4"})).status_code == 200


async def test_only_root_manages_and_everyone_sees_every_project(env: Env) -> None:
    for mid in ("M-1", "M-2"):
        await env.http.post("/maintenance", json={"id": mid})
    for who in (PM, None):  # None：沒帶憑證的訪客
        if who is None:
            env.app.dependency_overrides.pop(get_current_user)
        else:
            env.login(who)
        listed = await env.http.get("/maintenance")
        assert sorted(m["id"] for m in listed.json()) == ["M-1", "M-2"], who
        assert (await env.http.post("/maintenance", json={"id": "M-3"})).status_code == 403
        assert (await env.http.get("/maintenance/M-1/delete-preview")).status_code == 403
        assert (await env.http.delete("/maintenance/M-1")).status_code == 403


async def test_old_unused_endpoints_are_gone(env: Env) -> None:
    await env.http.post("/maintenance", json={"id": "M-1"})
    assert (await env.http.get("/maintenance/checkpoints/M-1")).status_code == 404
    assert (await env.http.get("/maintenance/config/M-1")).status_code == 404
    assert (await env.http.get("/maintenance/M-1/reference-clients")).status_code == 404
    assert (await env.http.post("/maintenance/M-1/reset-timer")).status_code in (404, 405)


async def test_deleting_says_what_goes_and_leaves_nothing_to_come_back(env: Env) -> None:
    for mid in ("M-1", "M-2"):
        await env.http.post("/maintenance", json={"id": mid, "tenant_group": "F18"})
    async with env.factory() as s:
        for mid in ("M-1", "M-2"):
            s.add(Device(maintenance_id=mid, ip_address="10.0.0.1", tenant_group=TenantGroup.F18))
            s.add(MaintenanceMacList(
                maintenance_id=mid, mac_address="00:00:00:00:00:01", ip_address="",
                tenant_group=TenantGroup.F18,
                detection_status=ClientDetectionStatus.NOT_CHECKED,
            ))
            s.add(VersionStandard(maintenance_id=mid, model="X", standard="1"))
            category = ContactCategory(maintenance_id=mid, name="廠商")
            s.add(category)
            await s.flush()
            s.add(Contact(maintenance_id=mid, name="有分類", category_id=category.id))
            s.add(Contact(maintenance_id=mid, name="未分類"))
            s.add(Judgement(
                maintenance_id=mid, kind="version", input_hash="h", verdict="match",
                source="ai",
            ))
            s.add(AiParseJob(
                maintenance_id=mid, device_id=1, identity_id=1, storage_name="sw", api_name="get_fan", vendor="HPE",
                raw_hash="h", raw="raw", reason="empty", status="done",
            ))
            s.add(User(
                username=f"pm-{mid}", password_hash="x", display_name=f"pm-{mid}",
                role=UserRole.PM, maintenance_id=mid, is_active=True,
            ))
        await s.commit()

    preview = (await env.http.get("/maintenance/M-1/delete-preview")).json()
    assert preview == {"devices": 1, "clients": 1, "users": 1, "contacts": 2}

    assert (await env.http.delete("/maintenance/M-1")).status_code == 200
    assert env.runs.cancelled == ["M-1"]  # 還在跑的撈取先停掉
    for model in (Device, MaintenanceMacList, VersionStandard, Judgement, AiParseJob, User):
        assert await env.count(model, "M-1") == 0, model.__name__
        assert await env.count(model, "M-2") == 1, model.__name__
    # 通訊錄整份跟著刪，沒分類的人也不會留下來
    assert await env.count(Contact, "M-1") == 0
    assert await env.count(ContactCategory, "M-1") == 0
    assert await env.count(Contact, "M-2") == 2
    assert [m["id"] for m in (await env.http.get("/maintenance")).json()] == ["M-2"]
    assert (await env.http.delete("/maintenance/M-1")).status_code == 404
