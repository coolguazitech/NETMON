"""User management rules, against a real (SQLite) database."""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.endpoints import users as users_api
from app.api.endpoints.auth import get_current_user
from app.core.enums import UserRole
from app.db.base import get_async_session
from app.db.models import MaintenanceConfig, User
from app.services.auth_service import AuthService

from ..services._db import make_database

pytest.importorskip("aiosqlite")

MID = "M-1"
PASSWORD = "correct-horse"


class Env:
    def __init__(self, http: AsyncClient, app: FastAPI, factory: async_sessionmaker[AsyncSession]) -> None:
        self.http, self.app, self.factory = http, app, factory

    def login(self, user_id: int, role: str = "ROOT", maintenance_id: str | None = None) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "user_id": user_id, "username": f"user{user_id}", "role": role,
            "maintenance_id": maintenance_id,
        }

    async def create(self, username: str, role: str = "PM", **values: Any):
        body = {
            "username": username, "password": PASSWORD, "display_name": username.title(),
            "role": role, "maintenance_id": None if role == "ROOT" else MID, **values,
        }
        return await self.http.post("/users", json=body)

    async def get(self, user_id: int) -> User:
        async with self.factory() as s:
            return await s.get(User, user_id)


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine, factory = await make_database(tmp_path)

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def no_log(**kwargs: Any) -> None:
        return None

    monkeypatch.setattr(users_api, "write_log", no_log)
    monkeypatch.setattr(AuthService, "hash_password", staticmethod(lambda password: f"hash:{password}"))
    app = FastAPI()
    app.include_router(users_api.router)
    app.dependency_overrides[get_async_session] = session_dep
    async with factory() as s:
        s.add(MaintenanceConfig(maintenance_id=MID))
        s.add(MaintenanceConfig(maintenance_id="M-2"))
        s.add(User(
            id=1, username="root", display_name="Root", role=UserRole.ROOT,
            password_hash="hash", is_active=True,
        ))
        await s.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(http, app, factory)
        env.login(1)
        yield env
    await engine.dispose()


async def test_only_root_manages_users(env: Env) -> None:
    assert (await env.create("amy", "PM")).status_code == 201
    listed = (await env.http.get("/users")).json()
    assert [(u["username"], u["role"], u["is_active"]) for u in listed] == [
        ("root", "ROOT", True), ("amy", "PM", True),
    ]
    env.login(2, "PM", MID)
    assert (await env.http.get("/users")).status_code == 403
    assert (await env.create("bob")).status_code == 403
    assert (await env.http.delete("/users/1")).status_code == 403
    # 以前任何登入的人都能列出所有人的名字
    assert (await env.http.get("/users/display-names")).status_code in (403, 404, 405, 422)


async def test_new_accounts_need_a_usable_name_password_and_maintenance(env: Env) -> None:
    async def detail(*args: Any, **kwargs: Any) -> str:
        response = await env.create(*args, **kwargs)
        assert response.status_code == 400, response.text
        return response.json()["detail"]

    assert await detail("amy", password="short") == "密碼至少要 8 個字元"
    assert "帳號要 3 到 50 個字" in await detail("a/b")
    assert await detail("amy", display_name="  ") == "顯示名稱為必填欄位"
    assert await detail("amy", maintenance_id=None) == "專案負責人 必須指定專案"
    assert await detail("amy", maintenance_id="NOPE") == "專案「NOPE」不存在"
    assert "無效的角色" in await detail("amy", role="guest")
    assert await detail("amy", role="GUEST") == "訪客不需要帳號"

    assert (await env.create("amy")).status_code == 201
    assert "已存在" in await detail("amy", display_name="Other")
    assert "已被使用" in await detail("amy2", display_name="Amy")
    # 管理員不指派專案
    boss = (await env.create("boss", "ROOT", maintenance_id=MID)).json()
    assert boss["maintenance_id"] is None
    # 沒說角色就是專案負責人
    plain = await env.http.post("/users", json={
        "username": "carol", "password": PASSWORD, "display_name": "Carol", "maintenance_id": MID,
    })
    assert (plain.status_code, plain.json()["role"]) == (201, "PM")


async def test_a_maintenance_can_have_more_than_one_pm(env: Env) -> None:
    assert (await env.create("amy", "PM")).status_code == 201
    assert (await env.create("bob", "PM")).status_code == 201
    carol = (await env.create("carol", "ROOT")).json()["id"]
    moved = await env.http.put(f"/users/{carol}", json={"role": "PM", "maintenance_id": MID})
    assert (moved.status_code, moved.json()["role"], moved.json()["maintenance_id"]) == (200, "PM", MID)


async def test_a_pm_cannot_be_moved_to_another_maintenance(env: Env) -> None:
    amy = (await env.create("amy", "PM")).json()["id"]

    for change in ({"maintenance_id": "M-2"}, {"role": "PM", "maintenance_id": "M-2"}):
        moved = await env.http.put(f"/users/{amy}", json=change)
        assert (moved.status_code, moved.json()["detail"]) == (400, "專案負責人建立後不能換專案")
    assert (await env.get(amy)).maintenance_id == MID

    # 其他欄位照樣能改；專案原樣送回來也可以
    same = await env.http.put(f"/users/{amy}", json={"display_name": "Amy 2", "maintenance_id": MID})
    assert (same.status_code, same.json()["maintenance_id"]) == (200, MID)


async def test_role_changes_keep_the_maintenance_assignment_consistent(env: Env) -> None:
    # 專案負責人不能升成管理員
    pm = (await env.create("pat", "PM")).json()["id"]
    up = await env.http.put(f"/users/{pm}", json={"role": "ROOT"})
    assert (up.status_code, up.json()["detail"]) == (400, "專案負責人不能改成管理員")
    assert (await env.get(pm)).role == UserRole.PM

    # 管理員可以降成專案負責人
    amy = (await env.create("amy", "ROOT")).json()["id"]

    # 改回專案負責人一定要一起給專案；也不能把專案改成空的或不存在的
    back = await env.http.put(f"/users/{amy}", json={"role": "PM"})
    assert (back.status_code, back.json()["detail"]) == (400, "專案負責人 必須指定專案")
    assert (await env.get(amy)).role == UserRole.ROOT
    ok = await env.http.put(f"/users/{amy}", json={"role": "PM", "maintenance_id": "M-2"})
    assert (ok.json()["role"], ok.json()["maintenance_id"]) == ("PM", "M-2")
    for bad in ("", "NOPE"):
        assert (await env.http.put(f"/users/{amy}", json={"maintenance_id": bad})).status_code == 400
    assert (await env.get(amy)).maintenance_id == "M-2"

    # 訪客不是一種帳號：不能把人改成訪客
    guest = await env.http.put(f"/users/{amy}", json={"role": "GUEST"})
    assert (guest.status_code, guest.json()["detail"]) == (400, "訪客不需要帳號")
    assert (await env.get(amy)).role == UserRole.PM


async def test_there_is_always_an_active_root_and_nobody_removes_themselves(env: Env) -> None:
    # 唯一的管理員：別人不能停用、降級、刪除他；他自己也不行
    boss = (await env.create("boss", "ROOT")).json()["id"]
    await env.http.put(f"/users/{boss}", json={"is_active": False})  # 現在只剩 root 是啟用的
    env.login(boss)  # 假設 boss 的憑證還在
    for change in ({"is_active": False}, {"role": "PM", "maintenance_id": MID}):
        refused = await env.http.put("/users/1", json=change)
        assert (refused.status_code, refused.json()["detail"]) == (400, "系統至少要有一位啟用中的管理員")
    assert (await env.http.delete("/users/1")).json()["detail"] == "系統至少要有一位啟用中的管理員"

    env.login(1)
    assert (await env.http.put("/users/1", json={"is_active": False})).json()["detail"] == "不可停用自己的帳號"
    assert (await env.http.put("/users/1", json={"role": "PM"})).json()["detail"] == "不可更改自己的角色"
    assert (await env.http.delete("/users/1")).json()["detail"] == "不可刪除自己的帳號"

    # 有第二位啟用中的管理員之後，多的那位可以被停用、刪除
    assert (await env.http.put(f"/users/{boss}", json={"is_active": True})).status_code == 200
    assert (await env.http.put(f"/users/{boss}", json={"is_active": False})).status_code == 200
    assert (await env.http.delete(f"/users/{boss}")).status_code == 204
    assert await env.get(boss) is None


async def test_activating_and_deleting_ordinary_accounts(env: Env) -> None:
    async with env.factory() as s:
        s.add(User(
            id=7, username="amy", display_name="Amy", role=UserRole.PM,
            password_hash="hash", is_active=False, maintenance_id=MID,
        ))
        await s.commit()
    assert (await env.http.post("/users/7/activate")).json()["is_active"] is True
    assert (await env.http.post("/users/7/activate")).status_code == 400
    assert (await env.http.delete("/users/7")).status_code == 204
    assert (await env.http.delete("/users/7")).status_code == 404
    assert (await env.http.post("/users/99/reset-password", json={"new_password": PASSWORD})).status_code == 404


async def test_an_account_cannot_take_a_name_a_guest_is_using(env: Env) -> None:
    from datetime import timedelta

    from app.core.config import settings
    from app.core.timezone import now_utc
    from app.db.models import GuestName

    today = now_utc().replace(tzinfo=None)
    long_ago = today - timedelta(days=settings.guest_name_days + 1)
    async with env.factory() as s:
        s.add(GuestName(name_key="小明", name="小明", holder="a", last_seen=today))
        s.add(GuestName(name_key="amy", name="Amy", holder="b", last_seen=today))
        s.add(GuestName(name_key="老王", name="老王", holder="c", last_seen=long_ago))
        await s.commit()

    taken = await env.create("bob", display_name="小明")
    assert (taken.status_code, taken.json()["detail"]) == (400, "「小明」有訪客正在用，換一個名字")
    assert (await env.create("AMY", display_name="Someone")).status_code == 400  # 帳號也算，不分大小寫
    assert (await env.create("wang", display_name="老王")).status_code == 201    # 太久沒來的名字已經讓出來

    bob = (await env.create("bob")).json()["id"]
    renamed = await env.http.put(f"/users/{bob}", json={"display_name": "小明"})
    assert (renamed.status_code, renamed.json()["detail"]) == (400, "「小明」有訪客正在用，換一個名字")
    assert (await env.http.put(f"/users/{bob}", json={"display_name": "Bob"})).status_code == 200
