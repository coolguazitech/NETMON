"""通訊錄的規則，跑在真的（SQLite）資料庫上。"""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints import contacts as contacts_api
from app.api.endpoints.auth import get_current_user
from app.db.base import get_async_session
from app.db.models import MaintenanceConfig

from ..services._db import make_database

pytest.importorskip("aiosqlite")

A, B = "M-1", "M-2"
HEADER = "分類,子分類,姓名,角色,部門,公司,電話,手機,分機,備註"


class Env:
    def __init__(self, http: AsyncClient, app: FastAPI) -> None:
        self.http, self.app = http, app
        self.logs: list[str] = []

    def login(self, role: str = "ROOT", maintenance_id: str | None = None) -> None:
        self.app.dependency_overrides[get_current_user] = lambda: {
            "user_id": 1, "username": "someone", "role": role, "maintenance_id": maintenance_id,
        }

    def guest(self) -> None:
        """不帶憑證：走真正的 get_current_user，被當成訪客。"""
        self.app.dependency_overrides.pop(get_current_user, None)

    async def book(self, mid: str = A) -> dict[str, Any]:
        return (await self.http.get(f"/contacts/{mid}")).json()

    async def people(self, mid: str = A) -> dict[str, dict[str, Any]]:
        return {c["name"]: c for c in (await self.book(mid))["contacts"]}

    async def category(self, name: str, mid: str = A, parent_id: int | None = None) -> int:
        r = await self.http.post(f"/contacts/{mid}/categories", json={"name": name, "parent_id": parent_id})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    async def person(self, name: str, mid: str = A, **values: Any) -> int:
        r = await self.http.post(f"/contacts/{mid}", json={"name": name, **values})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    async def upload(self, text: str | bytes, mid: str = A):
        content = text if isinstance(text, bytes) else text.encode("utf-8-sig")
        return await self.http.post(
            f"/contacts/{mid}/import-csv", files={"file": ("contacts.csv", content, "text/csv")},
        )


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    engine, factory = await make_database(tmp_path)

    async def session_dep() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(contacts_api.router)
    app.dependency_overrides[get_async_session] = session_dep
    async with factory() as s:
        s.add(MaintenanceConfig(maintenance_id=A))
        s.add(MaintenanceConfig(maintenance_id=B))
        await s.commit()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        env = Env(http, app)

        async def log(**kwargs: Any) -> None:
            env.logs.append(kwargs["summary"])

        monkeypatch.setattr(contacts_api, "write_log", log)
        env.login()
        yield env
    await engine.dispose()


async def test_guests_only_look_owners_change_their_own_project_and_root_changes_any(env: Env) -> None:
    async def add(mid: str):
        return await env.http.post(f"/contacts/{mid}", json={"name": f"新來的 {len(env.logs)}"})

    env.guest()
    for mid in (A, B):
        assert (await env.http.get(f"/contacts/{mid}")).status_code == 200
        refused = await add(mid)
        assert (refused.status_code, refused.json()["detail"]) == (403, "訪客只能查看，要修改請先登入")

    env.login("PM", A)
    assert (await env.http.get(f"/contacts/{B}")).status_code == 200
    assert (await add(A)).status_code == 200
    refused = await add(B)
    assert (refused.status_code, refused.json()["detail"]) == (403, "您只能修改自己的專案")

    env.login("ROOT")
    assert [(await add(mid)).status_code for mid in (A, B)] == [200, 200]
    assert (len(await env.people(A)), len(await env.people(B))) == (2, 1)


async def test_everyone_sees_every_project_but_an_owner_changes_only_their_own(env: Env) -> None:
    category = await env.category("廠商", B)
    person = await env.person("王小明", B, mobile="0911-111-111")

    env.login("PM", A)
    assert "王小明" in await env.people(B)  # 別人的專案看得到
    assert (await env.http.post(f"/contacts/{A}", json={"name": "自己這場"})).status_code == 200
    for method, path, body in (
        ("POST", f"/contacts/{B}", {"name": "x"}),
        ("PUT", f"/contacts/{B}/{person}", {"name": "x"}),
        ("DELETE", f"/contacts/{B}/{person}", None),
        ("PUT", f"/contacts/{B}/categories/{category}", {"name": "x"}),
        ("DELETE", f"/contacts/{B}/categories/{category}", None),
        ("POST", f"/contacts/{B}/bulk-delete", {"ids": [person]}),
        ("POST", f"/contacts/{B}/bulk-move", {"ids": [person]}),
        ("GET", f"/contacts/{A}/copy-sources", None),
        ("POST", f"/contacts/{A}/copy-from/{B}", None),
    ):
        assert (await env.http.request(method, path, json=body)).status_code == 403, path
    assert (await env.upload(f"{HEADER}\n,,x", B)).status_code == 403

    # 用自己這場的網址去碰別場的東西也不行
    assert (await env.http.put(f"/contacts/{A}/{person}", json={"name": "x"})).status_code == 404
    assert (await env.http.delete(f"/contacts/{A}/categories/{category}")).status_code == 404
    assert (await env.http.post(f"/contacts/{A}", json={"name": "x", "category_id": category})).status_code == 404
    assert (await env.http.post(f"/contacts/{A}/bulk-delete", json={"ids": [person]})).json() == {"deleted": 0}

    env.login()
    assert list(await env.people(B)) == ["王小明"]
    assert (await env.http.get("/contacts/NOPE")).status_code == 404


async def test_categories_are_two_levels_with_unique_names_per_level(env: Env) -> None:
    vendor = await env.category("廠商")
    network = await env.category("網路組", parent_id=vendor)
    internal = await env.category("內部")
    await env.category("網路組", parent_id=internal)  # 不同分類底下可以同名

    async def refused(body: dict[str, Any], path: str = f"/contacts/{A}/categories", method: str = "POST") -> str:
        r = await env.http.request(method, path, json=body)
        assert r.status_code == 400, r.text
        return r.json()["detail"]

    assert "已經有" in await refused({"name": "廠商"})
    assert "已經有" in await refused({"name": " 網路組 ", "parent_id": vendor})
    assert "最多兩層" in await refused({"name": "更細", "parent_id": network})
    assert "不能空白" in await refused({"name": "  "})
    assert "保留" in await refused({"name": "未分類"})
    assert "太長" in await refused({"name": "長" * 101})
    assert "已經有" in await refused({"name": "內部"}, f"/contacts/{A}/categories/{vendor}", "PUT")

    r = await env.http.put(f"/contacts/{A}/categories/{vendor}", json={"name": "廠商", "color": "#ef4444"})
    assert r.status_code == 200 and r.json()["color"] == "#ef4444"  # 只改顏色不算重名

    tree = (await env.book())["categories"]
    assert [(c["name"], [k["name"] for k in c["children"]]) for c in tree] == [
        ("廠商", ["網路組"]), ("內部", ["網路組"]),
    ]


async def test_deleting_a_category_keeps_its_people(env: Env) -> None:
    vendor = await env.category("廠商")
    network = await env.category("網路組", parent_id=vendor)
    await env.person("直屬", category_id=vendor)
    await env.person("子分類的人", category_id=network)
    await env.person("別的", category_id=await env.category("內部"))

    r = await env.http.delete(f"/contacts/{A}/categories/{vendor}")
    assert r.json() == {"moved": 2, "subcategories": 1}
    book = await env.book()
    assert [c["name"] for c in book["categories"]] == ["內部"]
    people = {c["name"]: c["category_id"] for c in book["contacts"]}
    assert people["直屬"] is None and people["子分類的人"] is None and people["別的"] is not None


async def test_contact_fields_are_checked_and_can_be_cleared(env: Env) -> None:
    async def refused(body: dict[str, Any]) -> str:
        r = await env.http.post(f"/contacts/{A}", json=body)
        assert r.status_code == 400, r.text
        return r.json()["detail"]

    assert await refused({"name": "   "}) == "姓名不能空白"
    assert await refused({"name": "名" * 101}) == "姓名太長（最多 100 個字）"
    assert await refused({"name": "王", "extension": "9" * 21}) == "分機太長（最多 20 個字）"

    person = await env.person(" 王小明 ", mobile="0911", notes="夜班")
    r = await env.http.put(f"/contacts/{A}/{person}", json={"name": "王小明", "phone": "02-1234"})
    assert r.status_code == 200
    saved = (await env.people())["王小明"]
    assert (saved["phone"], saved["mobile"], saved["notes"]) == ("02-1234", None, None)
    assert (await env.http.put(f"/contacts/{A}/{person}", json={"name": ""})).status_code == 400


async def test_bulk_move_and_delete_take_one_request_and_one_log_line(env: Env) -> None:
    vendor = await env.category("廠商")
    ids = [await env.person(f"人{i}") for i in range(5)]
    env.logs.clear()

    r = await env.http.post(f"/contacts/{A}/bulk-move", json={"ids": ids[:3], "category_id": vendor})
    assert r.json() == {"moved": 3}
    assert sum(1 for c in (await env.book())["contacts"] if c["category_id"] == vendor) == 3
    r = await env.http.post(f"/contacts/{A}/bulk-move", json={"ids": ids[:1], "category_id": None})
    assert r.json() == {"moved": 1}

    r = await env.http.post(f"/contacts/{A}/bulk-delete", json={"ids": ids[1:]})
    assert r.json() == {"deleted": 4}
    assert list(await env.people()) == ["人0"]
    assert env.logs == ["把 3 位聯絡人移到「廠商」", "把 1 位聯絡人移到「未分類」", "刪除 4 位聯絡人"]


async def test_import_reports_what_happened_and_never_duplicates(env: Env) -> None:
    text = "\n".join([
        HEADER,
        "廠商,網路組,王小明,工程師,網路部,甲公司,02-1111,0911-111-111,123,夜班",
        "廠商,,李大華,,,,02-2222,,,",
        "未分類,,陳三,,,,,0933 333 333,,",
        ",,,,,,,0944,,",                     # 沒有姓名
        f",,{'名' * 101},,,,,,,",            # 太長
        ",有子沒有主,林四,,,,,,,",
        ",,,,,,,,,",                          # 空白列不算
    ])
    result = (await env.upload(text)).json()
    assert (result["added"], result["updated"], result["categories_created"]) == (3, 0, 2)
    assert result["skipped_total"] == 3
    assert result["skipped"] == [
        {"row": 5, "reason": "姓名不能空白"},
        {"row": 6, "reason": "姓名太長（最多 100 個字）"},
        {"row": 7, "reason": "有子分類但沒有分類"},
    ]
    book = await env.book()
    assert [(c["name"], [k["name"] for k in c["children"]]) for c in book["categories"]] == [("廠商", ["網路組"])]
    people = await env.people()
    assert people["陳三"]["category_id"] is None
    assert people["王小明"]["extension"] == "123"

    # 同一個檔再匯一次：沒有人變兩筆
    again = (await env.upload(text)).json()
    assert (again["added"], again["updated"], again["categories_created"]) == (0, 3, 0)
    assert len((await env.book())["contacts"]) == 3

    # 同一個人（手機寫法不同也認得）更新資料；空白欄位不會把原本的洗掉
    update = "\n".join([HEADER, ",,王小明,組長,,,,0911111111,,", ",,王小明,,,,,0955-555-555,,"])
    result = (await env.upload(update)).json()
    assert (result["added"], result["updated"]) == (1, 1)
    same_name = [c for c in (await env.book())["contacts"] if c["name"] == "王小明"]
    assert len(same_name) == 2  # 同名但手機不同是兩個人
    first = next(c for c in same_name if c["mobile"] == "0911111111")
    assert (first["title"], first["company"], first["notes"]) == ("組長", "甲公司", "夜班")
    assert first["category_id"] is not None  # 沒寫分類就留在原本的分類


async def test_import_reads_old_english_headers_and_excel_big5(env: Env) -> None:
    english = "category_name,sub_category_name,name,title,department,company,phone,mobile,extension,notes\n技術,,張三,PM,,,,0912,,"
    assert (await env.upload(english)).json()["added"] == 1

    big5 = f"{HEADER}\n,,李四,,,,,0922,,".encode("cp950")
    assert (await env.upload(big5)).json()["added"] == 1
    assert set(await env.people()) == {"張三", "李四"}

    r = await env.upload("電話,手機\n02,09")
    assert r.status_code == 400 and "姓名" in r.json()["detail"]
    assert (await env.upload(b"")).status_code == 400
    assert (await env.upload(b"\xff\xfe\x00\x81\xff")).status_code == 400
    r = await env.upload(b"x" * (contacts_api.MAX_IMPORT_BYTES + 1))
    assert r.status_code == 400 and "太大" in r.json()["detail"]


async def test_copy_brings_people_and_categories_from_another_maintenance(env: Env) -> None:
    vendor = await env.category("廠商", B)
    await env.http.put(f"/contacts/{B}/categories/{vendor}", json={"name": "廠商", "color": "#ef4444"})
    network = await env.category("網路組", B, parent_id=vendor)
    await env.person("王小明", B, category_id=network, mobile="0911", notes="夜班")
    await env.person("李大華", B, category_id=vendor, phone="02-2222")
    await env.person("陳三", B)
    await env.person("王小明", A, mobile="0911", title="舊職稱")  # 這場已經有他

    assert (await env.http.get(f"/contacts/{A}/copy-sources")).json() == [
        {"id": B, "name": None, "contacts": 3},
    ]
    assert (await env.http.post(f"/contacts/{A}/copy-from/{A}")).status_code == 400
    assert (await env.http.post(f"/contacts/{A}/copy-from/NOPE")).status_code == 404

    result = (await env.http.post(f"/contacts/{A}/copy-from/{B}")).json()
    assert result == {"added": 2, "updated": 1, "categories_created": 2}

    book = await env.book()
    (root,) = book["categories"]
    assert (root["name"], root["color"], [k["name"] for k in root["children"]]) == ("廠商", "#ef4444", ["網路組"])
    people = {c["name"]: c for c in book["contacts"]}
    assert len(people) == 3
    assert people["王小明"]["category_id"] == root["children"][0]["id"]
    assert (people["王小明"]["title"], people["王小明"]["notes"]) == ("舊職稱", "夜班")
    assert people["陳三"]["category_id"] is None
    assert len((await env.book(B))["contacts"]) == 3  # 來源不受影響

    again = (await env.http.post(f"/contacts/{A}/copy-from/{B}")).json()
    assert again == {"added": 0, "updated": 3, "categories_created": 0}
