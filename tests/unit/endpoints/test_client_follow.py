"""認領關注：自己認領，不用一個一個指派。"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.endpoints import clients as api
from app.api.endpoints.auth import _guest_token, get_current_user
from app.core.config import settings
from app.core.enums import CaseStatus, ClientDetectionStatus, TenantGroup
from app.db.base import get_async_session
from app.db.models import Case, CaseNote, MaintenanceMacList
from app.services import system_log

from ..services._db import make_database

pytest.importorskip("aiosqlite")

MID = "M-1"
SECRET = "x" * 40
settings.jwt_secret = SECRET  # 下面的訪客憑證在匯入時就簽好了
ROOT = {"user_id": 1, "username": "root", "display_name": "Root", "role": "ROOT", "maintenance_id": None}
AMY = {"user_id": 2, "username": "amy", "display_name": "Amy", "role": "PM", "maintenance_id": MID}
BOB = {"user_id": 3, "username": "bob", "display_name": "Bob", "role": "PM", "maintenance_id": MID}
EVE = {"user_id": 4, "username": "eve", "display_name": "Eve", "role": "PM", "maintenance_id": "OTHER"}
GUEST = {"Authorization": f"Bearer {_guest_token('小明', 'h1')}"}


class Env:
    def __init__(self, app: FastAPI, http: AsyncClient, factory) -> None:
        self.app, self.http, self.factory = app, http, factory
        self.logs: list[str] = []

    def be(self, user: dict[str, Any] | None) -> None:
        """None = 不登入（訪客），走真正的身分判斷。"""
        self.app.dependency_overrides.pop(get_current_user, None)
        if user is not None:
            self.app.dependency_overrides[get_current_user] = lambda: dict(user)

    async def put(self, user: dict[str, Any] | None, path: str, body: dict, headers=None):
        self.be(user)
        return await self.http.put(f"/clients/{MID}/{path}", json=body, headers=headers)

    async def rows(self, user: dict[str, Any] | None = None, headers=None) -> list[dict]:
        self.be(user)
        return (await self.http.get(f"/clients/{MID}", headers=headers)).json()["items"]


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine, factory = await make_database(tmp_path)
    monkeypatch.setattr(settings, "jwt_secret", SECRET)

    async def session_dep():
        async with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_async_session] = session_dep
    async with factory() as s:
        for index in (1, 2, 3):
            s.add(MaintenanceMacList(
                id=index, maintenance_id=MID, mac_address=f"AA:00:00:00:00:0{index}",
                ip_address=f"10.0.0.{index}", tenant_group=list(TenantGroup)[0],
                detection_status=list(ClientDetectionStatus)[0],
            ))
            # 三個都是 Ping 不通、從來沒通過（待確認）：排序只看討論度
            s.add(Case(
                id=index, maintenance_id=MID, client_id=index, mac_address=f"AA:00:00:00:00:0{index}",
                status=CaseStatus.ASSIGNED, last_ping_reachable=False,
            ))
        await s.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(app, http, factory)

        async def log(**kwargs: Any) -> None:
            env.logs.append(kwargs["summary"])

        monkeypatch.setattr(system_log, "write_log", log)
        yield env
    await engine.dispose()


async def test_anyone_claims_a_client_by_watching_and_everyone_sees_who(env: Env) -> None:
    # 訪客要先取名字
    nameless = await env.put(None, "2/watch", {"watching": True})
    assert (nameless.status_code, nameless.json()["detail"]) == (400, "訪客請先取個名字再關注")

    assert (await env.put(None, "2/watch", {"watching": True}, GUEST)).json()["watchers"] == ["小明（訪客）"]
    # 按兩次不會變兩個人
    again = (await env.put(None, "2/watch", {"watching": True}, GUEST)).json()
    assert (again["watchers"], again["watching"]) == (["小明（訪客）"], True)
    # 別的專案的負責人 在這裡也只是來看的人：可以關注
    both = (await env.put(EVE, "2/watch", {"watching": True})).json()
    assert both["watchers"] == ["小明（訪客）", "Eve"]

    row = next(r for r in await env.rows(AMY) if r["client_id"] == 2)
    assert (row["watchers"], row["watching"]) == (2, False)
    mine = next(r for r in await env.rows(None, GUEST) if r["client_id"] == 2)
    assert mine["watching"] is True

    left = (await env.put(None, "2/watch", {"watching": False}, GUEST)).json()
    assert (left["watchers"], left["watching"]) == (["Eve"], False)


async def test_the_most_discussed_clients_come_first_and_undiscussed_passing_ones_sink(env: Env) -> None:
    assert [r["client_id"] for r in await env.rows(AMY)] == [1, 2, 3]
    await env.put(AMY, "3/watch", {"watching": True})
    await env.put(BOB, "3/watch", {"watching": True})
    async with env.factory() as s:
        s.add(CaseNote(case_id=2, author="Amy", author_id=2, content="已通知"))
        await s.commit()
    rows = await env.rows(AMY)
    assert [(r["client_id"], r["watchers"], r["note_count"]) for r in rows] == [(3, 2, 0), (2, 0, 1), (1, 0, 0)]

    # 有人關注的永遠在最前面：通過了（Ping 通了）也一樣
    async with env.factory() as s:
        (await s.get(Case, 3)).last_ping_reachable = True
        await s.commit()
    rows = await env.rows(AMY)
    assert [(r["client_id"], r["status"]) for r in rows] == [(3, "ok"), (2, "pending"), (1, "pending")]
    # 沒人關注了，通過的自己就掉到後面，不用誰去標「已解決」
    await env.put(AMY, "3/watch", {"watching": False})
    await env.put(BOB, "3/watch", {"watching": False})
    assert [r["client_id"] for r in await env.rows(AMY)] == [2, 1, 3]


async def test_the_list_puts_skipped_last_then_sorts_by_watchers_notes_status_and_mac(
    env: Env,
) -> None:
    """略過的永遠在最後；其餘有人關注的 → 有備註的 → 不通過 → 待確認 → 通過、最後照 MAC。"""
    extra = {
        4: (True, None, CaseStatus.ASSIGNED),                 # 通過
        5: (False, {"_ever_ok": True}, CaseStatus.ASSIGNED),  # 以前通、現在不通：不通過
        6: (False, None, CaseStatus.IGNORED),                 # 略過、待確認（從來沒通過）
        7: (True, None, CaseStatus.IGNORED),                  # 略過、通過
        8: (True, {"vlan_id": True}, CaseStatus.ASSIGNED),    # Ping 得到但 VLAN 和基準不一樣：不通過
        9: (False, {"_ever_ok": True}, CaseStatus.IGNORED),   # 略過、不通過
    }
    async with env.factory() as s:
        for index, (ping, flags, status) in extra.items():
            s.add(MaintenanceMacList(
                id=index, maintenance_id=MID, mac_address=f"AA:00:00:00:00:0{index}",
                ip_address=f"10.0.0.{index}", tenant_group=list(TenantGroup)[0],
                detection_status=list(ClientDetectionStatus)[0],
            ))
            s.add(Case(
                id=index, maintenance_id=MID, client_id=index,
                mac_address=f"AA:00:00:00:00:0{index}", status=status,
                last_ping_reachable=ping, change_flags=flags,
            ))
        await s.commit()

    def brief(rows: list[dict]) -> list[tuple[int, str, bool]]:
        return [(r["client_id"], r["status"], r["ignored"]) for r in rows]

    # 沒有人討論：不通過（照 MAC）→ 待確認 → 通過 → 略過的（一樣的順序）
    rows = await env.rows(AMY)
    assert brief(rows) == [
        (5, "fail", False), (8, "fail", False),
        (1, "pending", False), (2, "pending", False), (3, "pending", False),
        (4, "ok", False),
        (9, "fail", True), (6, "pending", True), (7, "ok", True),
    ]
    assert all("kind" not in r for r in rows)

    # 關注的人越多越前面，再來是備註越多越前面；略過的就算有兩個人關注也在最後
    for user, client_id in ((AMY, 7), (BOB, 7), (AMY, 4), (AMY, 1)):
        await env.put(user, f"{client_id}/watch", {"watching": True})
    async with env.factory() as s:
        for case_id, count in ((3, 2), (2, 1), (1, 1)):
            for number in range(count):
                s.add(CaseNote(case_id=case_id, author="Amy", author_id=2, content=f"備註 {number}"))
        await s.commit()
    rows = await env.rows(AMY)
    assert [(r["client_id"], r["watchers"], r["note_count"]) for r in rows] == [
        (1, 1, 1), (4, 1, 0),  # 一個人關注：有備註的在前
        (3, 0, 2), (2, 0, 1),  # 沒人關注、有備註：越多越前
        (5, 0, 0), (8, 0, 0),  # 其餘照原本的順序
        (7, 2, 0), (9, 0, 0), (6, 0, 0),  # 略過的：置底，裡面一樣的排法
    ]


async def test_only_someone_who_may_write_can_choose_a_baseline_snapshot(env: Env) -> None:
    """選基準快照 / 改回系統抓的：這個專案的負責人和 root 才能按。"""
    from datetime import datetime

    from app.db.models import ClientRecord
    from app.services.client_timeline import SNAPSHOT_MARK

    taken = datetime(2026, 1, 1, 8, 0, 0)
    async with env.factory() as s:
        s.add(ClientRecord(maintenance_id=MID, mac_address=SNAPSHOT_MARK, collected_at=taken))
        for index in (1, 2):
            s.add(ClientRecord(
                maintenance_id=MID, client_id=index, mac_address=f"AA:00:00:00:00:0{index}",
                collected_at=taken, switch_hostname="SW-A", interface_name="GE1/0/1",
                vlan_id=100, ping_reachable=False, parsed_data={"location": "located"},
            ))
        await s.commit()

    body = {"client_ids": [1, 2, 2, 3]}
    for outsider, headers in ((EVE, None), (None, GUEST), (None, None)):
        assert (await env.put(outsider, "baseline", body, headers)).status_code in (401, 403)
    # 三個都從來沒 Ping 通過：待確認
    assert all(r["status"] == "pending" for r in await env.rows(AMY))

    # 以最新的快照為基準：那時就不通、現在也不通，和基準一樣 → 通過。
    # 3 不在那張快照裡：沒得選
    assert (await env.put(AMY, "baseline", body)).json() == {"changed": 2, "skipped": 1}
    rows = {r["client_id"]: r for r in await env.rows(AMY)}
    assert [rows[i]["status"] for i in (1, 2, 3)] == ["ok", "ok", "pending"]
    assert rows[1]["accepted"]["by"] == "amy" and rows[3]["accepted"] is None
    assert rows[1]["accepted"]["snapshot"] == taken.isoformat()
    assert "把 2 個客戶端的基準改成最新的快照（1 個不在那張快照裡，沒改）" in env.logs[-1]
    # 沒有這一張快照
    missing = await env.put(AMY, "baseline", {"client_ids": [1], "at": "2020-01-01T00:00:00"})
    assert missing.status_code == 400

    # 改回系統抓的由 root 來按也可以；略過是另一回事，不會跟著取消
    await env.put(AMY, "2/ignore", {"ignored": True})
    undo = await env.put(ROOT, "baseline", {"client_ids": [2], "auto": True})
    assert undo.json() == {"changed": 1, "skipped": 0}
    row = next(r for r in await env.rows(AMY) if r["client_id"] == 2)
    assert (row["status"], row["accepted"], row["ignored"]) == ("pending", None, True)
    assert "1 個客戶端的基準改回系統自己抓的" in env.logs[-1]
    await env.put(ROOT, "2/ignore", {"ignored": False})
    row = next(r for r in await env.rows(AMY) if r["client_id"] == 2)
    assert (row["ignored"], row["ignored_by"]) == (False, None)
    # 內容不對的不收
    assert (await env.put(AMY, "baseline", {"client_ids": []})).status_code == 422


async def test_pressing_watch_many_times_at_once_counts_once(env: Env) -> None:
    env.be(AMY)
    answers = await asyncio.gather(*[
        env.http.put(f"/clients/{MID}/2/watch", json={"watching": True}) for _ in range(5)
    ])
    assert {a.status_code for a in answers} == {200}
    assert (await env.put(AMY, "2/watch", {"watching": True})).json()["watchers"] == ["Amy"]
