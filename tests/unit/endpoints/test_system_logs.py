"""日誌：操作紀錄和系統訊息，跑在真的（SQLite）資料庫上。"""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.endpoints import system_logs as logs_api
from app.api.endpoints.auth import get_current_user
from app.db.base import get_async_session
from app.db.models import CollectionError, Device, DeviceIdentity, SystemLog
from app.core.enums import DeviceType, TenantGroup
from app.services import device_collection, system_log
from app.services.device_collection import (
    CollectTarget,
    DeviceCollectionService,
    DeviceCollectResult,
    ItemResult,
)
from app.services.retention import RetentionService

from ..services._db import make_database, session_context

pytest.importorskip("aiosqlite")

ROOT = {"user_id": 1, "username": "root", "role": "ROOT", "maintenance_id": None}
PM = {"user_id": 2, "username": "amy", "role": "PM", "maintenance_id": "M-1"}


class Env:
    def __init__(self, http: AsyncClient, app: FastAPI, factory: async_sessionmaker[AsyncSession]) -> None:
        self.http, self.app, self.factory = http, app, factory

    def login(self, user: dict[str, Any]) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: user

    async def add(self, summary: str, *, source: str = "user", level: str = "INFO", days_ago: float = 0, **values: Any) -> None:
        async with self.factory() as s:
            s.add(SystemLog(
                level=level, source=source, summary=summary,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days_ago),
                **values,
            ))
            await s.commit()

    async def get(self, **params: Any) -> dict[str, Any]:
        r = await self.http.get("/system-logs", params=params)
        assert r.status_code == 200, r.text
        return r.json()

    async def summaries(self, **params: Any) -> list[str]:
        return [i["summary"] for i in (await self.get(**params))["items"]]

    async def all(self) -> list[SystemLog]:
        async with self.factory() as s:
            return list((await s.execute(select(SystemLog).order_by(SystemLog.id))).scalars())


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine, factory = await make_database(tmp_path)

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    monkeypatch.setattr(system_log, "get_session_context", session_context(factory))
    monkeypatch.setattr("app.services.retention.get_session_context", session_context(factory))
    logs_api._recent_reports.clear()
    app = FastAPI()
    app.include_router(logs_api.router)
    app.dependency_overrides[get_async_session] = session_dep
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(http, app, factory)
        env.login(ROOT)
        yield env
    await engine.dispose()


async def test_operations_and_system_messages_are_kept_apart(env: Env) -> None:
    await env.add("加入 3 台設備", username="amy", maintenance_id="M-1", days_ago=2)
    await env.add("刪除專案「M-9」和它所有的資料", username="root", level="WARNING", days_ago=1)
    await env.add("登入", username="root")
    await env.add("程式錯誤（ValueError）：GET /x", source="api", level="ERROR", detail="Traceback…")
    await env.add("sw-1 開始撈不到：風扇", source="service", level="WARNING", maintenance_id="M-1")
    await env.add("登入失敗（來源 10.0.0.9）", source="auth", level="WARNING")
    await env.add("管理員帳號已建立", source="system")

    operations = await env.get()  # 預設就是操作紀錄，新的在前
    assert [i["summary"] for i in operations["items"]] == ["登入", "刪除專案「M-9」和它所有的資料", "加入 3 台設備"]
    assert [i["username"] for i in operations["items"]] == ["root", "root", "amy"]
    assert operations["users"] == ["amy", "root"]
    assert operations["total"] == 3
    # 成功的登入可以不列；登入失敗屬於系統訊息，不受影響
    quiet = await env.get(hide_logins=True)
    assert [i["summary"] for i in quiet["items"]] == ["刪除專案「M-9」和它所有的資料", "加入 3 台設備"]
    assert quiet["total"] == 2
    assert "登入失敗（來源 10.0.0.9）" in await env.summaries(kind="system", hide_logins=True)
    assert (operations["kept_days"], (await env.get(kind="system"))["kept_days"]) == (180, 14)

    system = await env.get(kind="system")
    assert len(system["items"]) == 4 and "users" not in system
    assert system["counts"] == {"ERROR": 1, "WARNING": 2, "INFO": 1}

    assert await env.summaries(username="amy") == ["加入 3 台設備"]
    assert await env.summaries(maintenance_id="M-1") == ["加入 3 台設備"]
    assert await env.summaries(search="專案") == ["刪除專案「M-9」和它所有的資料"]
    assert await env.summaries(search="amy") == ["加入 3 台設備"]  # 搜尋也找得到人
    assert await env.summaries(days=1) == ["登入"]
    assert await env.summaries(kind="system", search="Traceback") == ["程式錯誤（ValueError）：GET /x"]
    assert (await env.http.get("/system-logs", params={"kind": "other"})).status_code == 400
    # 給開發者的建議可以單獨列出來
    await env.add("給開發者的建議：圖例看不懂", username="amy", module="feedback")
    assert await env.summaries(feedback_only=True) == ["給開發者的建議：圖例看不懂"]
    assert "給開發者的建議：圖例看不懂" not in await env.summaries(kind="system", feedback_only=True)


async def test_level_numbers_follow_the_other_filters_but_not_the_level_itself(env: Env) -> None:
    await env.add("錯誤一", source="api", level="ERROR", maintenance_id="M-1")
    await env.add("錯誤二", source="api", level="ERROR", maintenance_id="M-2")
    await env.add("警告一", source="service", level="WARNING", maintenance_id="M-1")
    await env.add("很久以前的錯誤", source="api", level="ERROR", maintenance_id="M-1", days_ago=10)

    picked = await env.get(kind="system", level="ERROR", maintenance_id="M-1", days=3)
    assert [i["summary"] for i in picked["items"]] == ["錯誤一"]
    assert picked["total"] == 1
    assert picked["counts"] == {"ERROR": 1, "WARNING": 1, "INFO": 0}


async def test_pages(env: Env) -> None:
    for i in range(5):
        await env.add(f"第 {i} 筆", username="root", days_ago=5 - i)
    first = await env.get(page_size=2)
    assert (first["total"], first["total_pages"], first["page"]) == (5, 3, 1)
    assert [i["summary"] for i in first["items"]] == ["第 4 筆", "第 3 筆"]
    last = await env.get(page_size=2, page=3)
    assert [i["summary"] for i in last["items"]] == ["第 0 筆"]
    beyond = await env.get(page_size=2, page=9)  # 超過最後一頁就給最後一頁，不給空白
    assert (beyond["page"], [i["summary"] for i in beyond["items"]]) == (3, ["第 0 筆"])
    assert (await env.get(search="沒有這種東西"))["total_pages"] == 0


async def test_only_root_reads_logs(env: Env) -> None:
    env.login(PM)
    assert (await env.http.get("/system-logs")).status_code == 403
    assert (await env.http.get("/system-logs/diagnostics")).status_code == 403
    assert (await env.http.delete("/system-logs/cleanup")).status_code in (404, 405)  # 手動清理已經拿掉


async def test_audit_puts_the_person_in_the_username_column(env: Env) -> None:
    await system_log.audit(PM, "把 2 台設備移出驗收", maintenance_id="M-1", module="inventory")
    await system_log.audit(None, "不知道是誰", level="WARNING")
    first, second = await env.all()
    assert (first.source, first.username, first.user_id, first.maintenance_id, first.level) == (
        "user", "amy", 2, "M-1", "INFO",
    )
    assert (second.source, second.username, second.level) == ("user", "unknown", "WARNING")


async def test_browser_error_reports_are_capped_in_size_and_number(env: Env) -> None:
    env.login(PM)
    r = await env.http.post("/system-logs/frontend-error", json={
        "summary": "x" * 5000, "detail": "y" * 50000, "module": "z" * 5000,
    })
    assert r.json() == {"status": "ok"}
    (row,) = await env.all()
    assert (len(row.summary), len(row.detail), len(row.module)) == (300, 5000, 100)
    assert (row.source, row.level, row.username, row.maintenance_id) == ("frontend", "ERROR", "amy", "M-1")

    for _ in range(logs_api.FRONTEND_ERRORS_PER_HOUR + 5):
        r = await env.http.post("/system-logs/frontend-error", json={"summary": "又壞了"})
    assert r.json() == {"status": "dropped"}
    assert len(await env.all()) == logs_api.FRONTEND_ERRORS_PER_HOUR

    env.login(ROOT)  # 別人不受影響
    assert (await env.http.post("/system-logs/frontend-error", json={"summary": "a"})).json() == {"status": "ok"}
    # 一小時後又可以回報
    assert logs_api._allow_report(PM["user_id"], now=__import__("time").monotonic() + 3601) is True

    # 沒登入的訪客也能回報，只是不知道是誰
    env.app.dependency_overrides.pop(get_current_user)
    before = len(await env.all())
    assert (await env.http.post("/system-logs/frontend-error", json={"summary": "a"})).json() == {"status": "ok"}
    row = (await env.all())[-1]
    assert len(await env.all()) == before + 1 and (row.user_id, row.maintenance_id) == (None, None)


async def test_operations_are_kept_much_longer_than_system_messages(env: Env) -> None:
    await env.add("操作：10 天前", username="root", days_ago=10)
    await env.add("操作：179 天前", username="root", days_ago=179)
    await env.add("操作：181 天前", username="root", days_ago=181)
    await env.add("系統：13 天前", source="service", level="WARNING", days_ago=13)
    await env.add("系統：15 天前", source="api", level="ERROR", days_ago=15)

    deleted = await RetentionService().cleanup_system_logs(operations_days=180, system_days=14)
    assert deleted == 2
    assert [row.summary for row in await env.all()] == ["操作：10 天前", "操作：179 天前", "系統：13 天前"]
    assert await RetentionService().cleanup_system_logs(operations_days=180, system_days=14) == 0


async def test_a_device_that_keeps_failing_is_logged_once_and_again_when_it_recovers(env: Env) -> None:
    async with env.factory() as s:
        device = Device(
            maintenance_id="M-1", ip_address="10.0.0.1", tenant_group=TenantGroup.F18,
            hostname="sw-1", vendor="HPE",
        )
        s.add(device)
        await s.flush()
        identity = DeviceIdentity(
            device_id=device.id, serial_number="SN-1", is_current=True,
            first_seen_at=datetime(2026, 12, 18), last_seen_at=datetime(2026, 12, 18),
        )
        s.add(identity)
        await s.commit()
    target = CollectTarget(
        device_id=device.id, identity_id=identity.id, ip="10.0.0.1",
        storage_name="sw-1", hostname="sw-1", vendor=DeviceType.HPE, access="snmp",
        tenant_group=TenantGroup.F18, maintenance_id="M-1",
    )
    service = DeviceCollectionService(session_factory=session_context(env.factory))

    def failed(name: str) -> ItemResult:
        return ItemResult(api_name=name, status="failed", error="SNMP 沒有回應")

    async def round_(*items: ItemResult) -> None:
        await service._save(DeviceCollectResult(target=target, items=list(items)))

    ok = ItemResult(api_name="get_channel_group", status="ok", items=[])
    for _ in range(3):  # 連續三輪都撈不到
        await round_(failed("get_fan"), failed("get_power"), ok)
    rows = await env.all()
    assert [(r.level, r.source, r.summary) for r in rows] == [
        ("WARNING", "service", "sw-1 開始撈不到：風扇、電源"),
    ]
    assert rows[0].detail == "風扇：SNMP 沒有回應\n電源：SNMP 沒有回應"
    assert rows[0].maintenance_id == "M-1"

    # 電源還是壞的、另一項也開始壞：只記新壞的那一項
    await round_(failed("get_fan"), failed("get_power"), failed("get_channel_group"))
    assert [r.summary for r in await env.all()][1:] == ["sw-1 開始撈不到：Port-Channel"]

    async with env.factory() as s:  # 風扇那一筆錯誤被清掉 = 上一輪成功過
        await s.execute(CollectionError.__table__.delete().where(CollectionError.collection_type == "get_power"))
        await s.commit()
    await round_(ItemResult(api_name="get_channel_group", status="ok", items=[]))
    last = (await env.all())[-1]
    assert (last.level, last.summary) == ("INFO", "sw-1 恢復，又撈得到了：Port-Channel")
    assert device_collection.ITEM_LABELS["get_fan"] == "風扇"


def test_health_check_does_not_fail_just_because_the_version_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib.metadata import PackageNotFoundError

    from app import main

    def missing(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.delenv("APP_VERSION", raising=False)
    monkeypatch.setattr(main, "pkg_version", missing)
    # 沒裝成套件時看專案檔寫的版本
    assert main.app_version() not in ("", "unknown")
    # 連專案檔都讀不到也不可以丟例外
    monkeypatch.setattr(main.Path, "read_text", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert main.app_version() == "unknown"
    monkeypatch.undo()
    monkeypatch.setattr(main, "pkg_version", missing)
    monkeypatch.setenv("APP_VERSION", "v9")
    assert main.app_version() == "v9"
