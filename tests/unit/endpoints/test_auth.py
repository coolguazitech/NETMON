"""Login, tokens, passwords and guest registration, against a real (SQLite) database."""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.endpoints import auth as auth_api
from app.api.endpoints import users as users_api
from app.api.endpoints.auth import check_maintenance_access
from app.core.config import settings
from app.core.enums import UserRole
from app.db.base import get_async_session
from app.db.models import MaintenanceConfig, User
from app.services import auth_service
from app.services.auth_service import AuthService, login_guard

from ..services._db import make_database, session_context

pytest.importorskip("aiosqlite")

MID = "M-1"
PASSWORD = "correct-horse"


class Env:
    def __init__(self, http: AsyncClient, factory: async_sessionmaker[AsyncSession]) -> None:
        self.http, self.factory = http, factory
        self.logs: list[str] = []

    async def user(
        self, username: str, role: UserRole = UserRole.GUEST, *, password: str = PASSWORD,
        active: bool = True, maintenance_id: str | None = MID,
    ) -> int:
        async with self.factory() as s:
            user = User(
                username=username, display_name=username.title(), role=role,
                password_hash=AuthService.hash_password(password), is_active=active,
                maintenance_id=None if role == UserRole.ROOT else maintenance_id,
            )
            s.add(user)
            await s.commit()
            return user.id

    async def login(self, username: str, password: str = PASSWORD) -> dict[str, str]:
        response = await self.http.post(
            "/auth/login", json={"username": username, "password": password},
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['token']}"}

    async def change(self, user_id: int, **values: Any) -> None:
        async with self.factory() as s:
            user = await s.get(User, user_id)
            for key, value in values.items():
                setattr(user, key, value)
            await s.commit()


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine, factory = await make_database(tmp_path)
    monkeypatch.setattr(auth_service, "get_session_context", session_context(factory))
    monkeypatch.setattr(settings, "jwt_secret", "x" * 40)
    login_guard.clear()

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(auth_api.router)
    app.include_router(users_api.router)
    app.dependency_overrides[get_async_session] = session_dep
    async with factory() as s:
        s.add(MaintenanceConfig(maintenance_id=MID, name="年度歲修", is_active=True))
        s.add(MaintenanceConfig(maintenance_id="PAUSED", is_active=False))
        await s.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(http, factory)

        async def log(**kwargs: Any) -> None:
            env.logs.append(kwargs["summary"])

        for module in (auth_api, users_api, auth_service):
            monkeypatch.setattr(module, "write_log", log)
        yield env
    login_guard.clear()
    await engine.dispose()


# ── 登入 ─────────────────────────────────────────────────────────


async def test_login_gives_a_token_that_works_and_is_logged_once(env: Env) -> None:
    await env.user("amy", UserRole.PM)
    response = await env.http.post("/auth/login", json={"username": "amy", "password": PASSWORD})
    body = response.json()
    assert (body["user"]["role"], body["user"]["maintenance_id"]) == ("PM", MID)
    assert body["user"]["must_change_password"] is False

    me = await env.http.get("/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.json()["username"] == "amy"
    assert env.logs == ["登入"]  # 是誰登入寫在帳號欄


async def test_wrong_logins_say_the_same_thing_and_do_not_log_what_was_typed(env: Env) -> None:
    await env.user("amy")
    await env.user("sleepy", active=False)
    wrong = await env.http.post("/auth/login", json={"username": "amy", "password": "nope"})
    nobody = await env.http.post("/auth/login", json={"username": "MySecretPw!", "password": "x"})
    inactive = await env.http.post("/auth/login", json={"username": "sleepy", "password": PASSWORD})

    assert (wrong.status_code, wrong.json()["detail"]) == (401, "帳號或密碼錯誤")
    assert (nobody.status_code, nobody.json()["detail"]) == (401, "帳號或密碼錯誤")
    assert (inactive.status_code, inactive.json()["detail"]) == (401, "帳號尚未啟用，請聯繫管理員")
    assert len(env.logs) == 3 and all(line.startswith("登入失敗（來源") for line in env.logs)
    assert not any("MySecretPw!" in line or "amy" in line for line in env.logs)


async def test_five_wrong_passwords_lock_the_account_for_a_while(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await env.user("amy")
    clock = {"now": 1000.0}
    monkeypatch.setattr(auth_service.time, "monotonic", lambda: clock["now"])

    for attempt in range(5):
        response = await env.http.post("/auth/login", json={"username": "amy", "password": "nope"})
        assert response.status_code == 401, attempt
    assert "登入失敗太多次" in response.json()["detail"]

    # 鎖住期間連正確的密碼也不行，大小寫換一下也一樣
    for name in ("amy", "AMY"):
        locked = await env.http.post("/auth/login", json={"username": name, "password": PASSWORD})
        assert (locked.status_code, locked.json()["detail"]) == (429, "登入失敗太多次，請 5 分鐘後再試")

    clock["now"] += auth_service.LOCK_SECONDS + 1
    await env.login("amy")
    # 成功後重新計算
    for _ in range(4):
        await env.http.post("/auth/login", json={"username": "amy", "password": "nope"})
    await env.login("amy")


async def test_the_factory_root_password_must_be_changed(env: Env) -> None:
    await AuthService.create_root_if_not_exists()
    response = await env.http.post("/auth/login", json={"username": "root", "password": "admin123"})
    assert response.json()["user"]["must_change_password"] is True
    assert (await env.http.post("/auth/init-root")).status_code in (404, 405)


async def test_the_forced_change_can_be_turned_off(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    await AuthService.create_root_if_not_exists()
    monkeypatch.setattr(settings, "force_default_password_change", False)
    response = await env.http.post("/auth/login", json={"username": "root", "password": "admin123"})
    assert response.status_code == 200 and response.json()["user"]["must_change_password"] is False


async def test_a_page_reload_gets_the_current_answer_not_the_one_from_login(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings

    await AuthService.create_root_if_not_exists()
    login = await env.http.post("/auth/login", json={"username": "root", "password": "admin123"})
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    assert (await env.http.get("/auth/me", headers=headers)).json()["must_change_password"] is True
    # 已經登入的人：設定關掉後，重新整理就不再被要求
    monkeypatch.setattr(settings, "force_default_password_change", False)
    assert (await env.http.get("/auth/me", headers=headers)).json()["must_change_password"] is False


# ── 憑證以資料庫為準 ─────────────────────────────────────────────


async def test_a_disabled_or_deleted_account_is_out_at_once(env: Env) -> None:
    amy = await env.user("amy", UserRole.PM)
    headers = await env.login("amy")
    assert (await env.http.get("/auth/me", headers=headers)).status_code == 200

    await env.change(amy, is_active=False)
    out = await env.http.get("/auth/me", headers=headers)
    assert (out.status_code, out.json()["detail"]) == (401, "登入已失效，請重新登入")

    await env.change(amy, is_active=True)
    assert (await env.http.get("/auth/me", headers=headers)).status_code == 200
    async with env.factory() as s:
        await s.delete(await s.get(User, amy))
        await s.commit()
    assert (await env.http.get("/auth/me", headers=headers)).status_code == 401


async def test_role_and_maintenance_changes_apply_to_tokens_already_handed_out(env: Env) -> None:
    amy = await env.user("amy", UserRole.ROOT)
    headers = await env.login("amy")
    assert (await env.http.get("/users", headers=headers)).status_code == 200

    await env.change(amy, role=UserRole.GUEST, maintenance_id="OTHER")
    assert (await env.http.get("/users", headers=headers)).status_code == 403
    user = await AuthService.current_user(headers["Authorization"].split()[1])
    assert (user["role"], user["maintenance_id"], user["is_root"]) == ("GUEST", "OTHER", False)
    with pytest.raises(HTTPException):
        check_maintenance_access(user, MID)
    check_maintenance_access(user, "OTHER")


async def test_garbage_and_foreign_tokens_are_refused(env: Env, monkeypatch) -> None:
    await env.user("amy")
    headers = await env.login("amy")
    assert (await env.http.get("/auth/me")).status_code in (401, 403)
    bad = await env.http.get("/auth/me", headers={"Authorization": "Bearer nonsense"})
    assert bad.status_code == 401
    monkeypatch.setattr(settings, "jwt_secret", "y" * 40)  # 用別的密鑰簽的
    assert (await env.http.get("/auth/me", headers=headers)).status_code == 401


# ── 密碼 ─────────────────────────────────────────────────────────


async def test_anyone_can_change_their_own_password_and_old_tokens_stop_working(env: Env) -> None:
    await env.user("amy")
    phone = await env.login("amy")
    laptop = await env.login("amy")

    async def change(old: str, new: str):
        return await env.http.put(
            "/auth/change-password", headers=laptop,
            json={"old_password": old, "new_password": new},
        )

    assert (await change("wrong", "brand-new-pw")).json()["detail"] == "目前的密碼不對"
    assert (await change(PASSWORD, "short")).json()["detail"] == "密碼至少要 8 個字元"
    assert (await change(PASSWORD, PASSWORD)).json()["detail"] == "新密碼不能和目前的一樣"

    done = await change(PASSWORD, "brand-new-pw")
    assert done.status_code == 200
    fresh = {"Authorization": f"Bearer {done.json()['token']}"}
    assert (await env.http.get("/auth/me", headers=fresh)).status_code == 200
    # 另一台裝置和這台原本的憑證都失效
    assert (await env.http.get("/auth/me", headers=phone)).status_code == 401
    assert (await env.http.get("/auth/me", headers=laptop)).status_code == 401
    await env.login("amy", "brand-new-pw")


async def test_a_password_reset_by_root_logs_the_person_out(env: Env) -> None:
    await env.user("boss", UserRole.ROOT)
    amy = await env.user("amy")
    root, headers = await env.login("boss"), await env.login("amy")

    short = await env.http.post(f"/users/{amy}/reset-password", headers=root, json={"new_password": "abc"})
    assert (short.status_code, short.json()["detail"]) == (400, "密碼至少要 8 個字元")
    ok = await env.http.post(f"/users/{amy}/reset-password", headers=root, json={"new_password": "reset-by-root"})
    assert ok.status_code == 200
    assert (await env.http.get("/auth/me", headers=headers)).status_code == 401
    await env.login("amy", "reset-by-root")


# ── 訪客註冊 ─────────────────────────────────────────────────────


async def test_only_active_maintenances_are_shown_to_people_who_are_not_logged_in(env: Env) -> None:
    listed = (await env.http.get("/auth/maintenances-public")).json()
    assert listed == [{"id": MID, "name": "年度歲修"}]


async def test_a_guest_registers_and_waits_to_be_activated(env: Env) -> None:
    async def register(**values: Any):
        body = {"username": "guest1", "password": PASSWORD, "maintenance_id": MID, **values}
        return await env.http.post("/auth/register-guest", json=body)

    assert (await register(password="short")).json()["detail"] == "密碼至少要 8 個字元"
    assert "帳號要 3 到 50 個字" in (await register(username="a b")).json()["detail"]
    for closed in ("PAUSED", "NOPE"):
        assert (await register(maintenance_id=closed)).json()["detail"] == "這場歲修目前不開放註冊"

    assert (await register(display_name="小明")).status_code == 200
    assert (await register()).json()["detail"] == "這個帳號已經有人用了"
    assert (await register(username="guest2", display_name="小明")).json()["detail"] == "顯示名稱「小明」已經有人用了"

    waiting = await env.http.post("/auth/login", json={"username": "guest1", "password": PASSWORD})
    assert waiting.json()["detail"] == "帳號尚未啟用，請聯繫管理員"
    async with env.factory() as s:
        guest = (await s.execute(select(User).where(User.username == "guest1"))).scalars().one()
    assert (guest.role, guest.is_active, guest.maintenance_id) == (UserRole.GUEST, False, MID)


async def test_registration_cannot_be_used_to_flood_a_maintenance(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(auth_service, "MAX_PENDING_PER_MAINTENANCE", 2)
    monkeypatch.setattr(AuthService, "hash_password", staticmethod(lambda password: "hash"))
    results = [
        (await env.http.post("/auth/register-guest", json={
            "username": f"guest{index}", "password": PASSWORD, "maintenance_id": MID,
        })).status_code
        for index in range(3)
    ]
    assert results == [200, 200, 400]


# ── 啟動檢查 ─────────────────────────────────────────────────────


def test_production_refuses_to_start_without_a_real_signing_secret(monkeypatch) -> None:
    from app import main

    monkeypatch.setattr(settings, "app_env", "production")
    for bad in ("CHANGE-THIS-IN-PRODUCTION", "short", ""):
        monkeypatch.setattr(settings, "jwt_secret", bad)
        with pytest.raises(RuntimeError, match="JWT_SECRET"):
            main.check_jwt_secret()
    monkeypatch.setattr(settings, "jwt_secret", "k" * 32)
    main.check_jwt_secret()

    # 開發環境只警告
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "jwt_secret", "short")
    main.check_jwt_secret()


def test_other_sites_cannot_call_the_api_unless_listed(monkeypatch) -> None:
    from fastapi.middleware.cors import CORSMiddleware

    from app import main

    def has_cors() -> bool:
        return any(m.cls is CORSMiddleware for m in main.create_app().user_middleware)

    monkeypatch.setattr(settings, "cors_origins", "")
    assert not has_cors()
    monkeypatch.setattr(settings, "cors_origins", "http://localhost:5173")
    assert has_cors()
