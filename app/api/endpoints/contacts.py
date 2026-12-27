"""通訊錄：每個專案一份，分類最多兩層。"""
from __future__ import annotations

import csv
import io
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import (
    check_maintenance_access,
    get_current_user,
    require_root,
    require_write,
)
from app.db.base import get_async_session
from app.db.models import Contact, ContactCategory, MaintenanceConfig
from app.services.system_log import write_log

router = APIRouter(prefix="/contacts", tags=["Contacts"])

# 欄位 → (畫面上的名字, 最長幾個字)
FIELDS: dict[str, tuple[str, int]] = {
    "name": ("姓名", 100),
    "title": ("角色", 100),
    "department": ("部門", 100),
    "company": ("公司", 100),
    "phone": ("電話", 50),
    "mobile": ("手機", 50),
    "extension": ("分機", 20),
    "notes": ("備註", 1000),
}
CATEGORY_NAME_MAX = 100
UNCATEGORIZED = "未分類"
DEFAULT_COLOR = "#22d3ee"
COLORS = ["#22d3ee", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#ec4899", "#6366f1", "#14b8a6"]
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")

MAX_IMPORT_BYTES = 1024 * 1024
MAX_IMPORT_ROWS = 5000
MAX_REPORTED_SKIPS = 20

# CSV 標題：匯出用中文，舊範本用英文，兩種都認
HEADERS: dict[str, str] = {
    "分類": "category", "category_name": "category", "category": "category",
    "子分類": "sub_category", "sub_category_name": "sub_category", "sub_category": "sub_category",
    "姓名": "name", "name": "name",
    "角色": "title", "職稱": "title", "title": "title",
    "部門": "department", "department": "department",
    "公司": "company", "company": "company",
    "電話": "phone", "phone": "phone",
    "手機": "mobile", "mobile": "mobile",
    "分機": "extension", "extension": "extension",
    "備註": "notes", "notes": "notes",
}

User = Annotated[dict[str, Any], Depends(get_current_user)]
Writer = Annotated[dict[str, Any], Depends(require_write())]
Root = Annotated[dict[str, Any], Depends(require_root)]
Session = Annotated[AsyncSession, Depends(get_async_session)]


class CategoryBody(BaseModel):
    name: str
    color: str | None = None
    parent_id: int | None = None


class CategoryUpdateBody(BaseModel):
    name: str
    color: str | None = None


class ContactBody(BaseModel):
    name: str
    category_id: int | None = None
    title: str | None = None
    department: str | None = None
    company: str | None = None
    phone: str | None = None
    mobile: str | None = None
    extension: str | None = None
    notes: str | None = None


class BulkMoveBody(BaseModel):
    ids: list[int]
    category_id: int | None = None


class BulkDeleteBody(BaseModel):
    ids: list[int]


# ── 共用 ─────────────────────────────────────────────────────────


def _bad(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


async def _enter(session: AsyncSession, user: dict[str, Any], maintenance_id: str) -> None:
    check_maintenance_access(user, maintenance_id)
    found = await session.scalar(
        select(MaintenanceConfig.maintenance_id).where(
            MaintenanceConfig.maintenance_id == maintenance_id,
        )
    )
    if found is None:
        raise HTTPException(status_code=404, detail="找不到這個專案")


def _field_problem(values: dict[str, Any]) -> str | None:
    if not values.get("name"):
        return "姓名不能空白"
    for key, (label, limit) in FIELDS.items():
        if values.get(key) and len(values[key]) > limit:
            return f"{label}太長（最多 {limit} 個字）"
    return None


def _clean_fields(source: dict[str, Any]) -> dict[str, str | None]:
    return {key: (str(source.get(key) or "").strip() or None) for key in FIELDS}


def _category_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise _bad("分類名稱不能空白")
    if len(name) > CATEGORY_NAME_MAX:
        raise _bad(f"分類名稱太長（最多 {CATEGORY_NAME_MAX} 個字）")
    if name == UNCATEGORIZED:
        raise _bad(f"「{UNCATEGORIZED}」是保留的名字，請換一個")
    return name


def _color(color: str | None, fallback: str = DEFAULT_COLOR) -> str:
    return color if color and _COLOR.fullmatch(color) else fallback


async def _categories(session: AsyncSession, maintenance_id: str) -> list[ContactCategory]:
    result = await session.execute(
        select(ContactCategory)
        .where(ContactCategory.maintenance_id == maintenance_id)
        .order_by(ContactCategory.sort_order, ContactCategory.id)
    )
    return list(result.scalars().all())


async def _category(session: AsyncSession, maintenance_id: str, category_id: int) -> ContactCategory:
    category = await session.get(ContactCategory, category_id)
    if category is None or category.maintenance_id != maintenance_id:
        raise HTTPException(status_code=404, detail="找不到這個分類")
    return category


async def _contact(session: AsyncSession, maintenance_id: str, contact_id: int) -> Contact:
    contact = await session.get(Contact, contact_id)
    if contact is None or contact.maintenance_id != maintenance_id:
        raise HTTPException(status_code=404, detail="找不到這位聯絡人")
    return contact


def _taken(categories: list[ContactCategory], parent_id: int | None, name: str, except_id: int | None = None) -> bool:
    return any(
        c.parent_id == parent_id and c.name == name and c.id != except_id
        for c in categories
    )


def _category_out(category: ContactCategory) -> dict[str, Any]:
    return {
        "id": category.id, "parent_id": category.parent_id, "name": category.name,
        "color": category.color or DEFAULT_COLOR, "children": [],
    }


def _contact_out(contact: Contact) -> dict[str, Any]:
    return {
        "id": contact.id, "category_id": contact.category_id,
        **{key: getattr(contact, key) for key in FIELDS},
    }


def _digits(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def _identity(name: str | None, mobile: str | None, phone: str | None) -> tuple[str, str]:
    """同一個專案裡，姓名相同、手機（沒有手機就看電話）也相同，就是同一個人。"""
    return ((name or "").strip().casefold(), _digits(mobile) or _digits(phone))


async def _log(user: dict[str, Any], maintenance_id: str, summary: str, level: str = "INFO") -> None:
    await write_log(
        level=level, source="user", username=user.get("username"),
        user_id=user.get("user_id"), summary=summary,
        module="contacts", maintenance_id=maintenance_id,
    )


# ── 合併（匯入與複製共用） ────────────────────────────────────────


async def _merge(
    session: AsyncSession, maintenance_id: str, rows: list[dict[str, Any]],
) -> dict[str, int]:
    """把 rows 併進通訊錄：已經有的人更新、沒有的新增，分類不存在就建立。"""
    categories = await _categories(session, maintenance_id)
    roots = {c.name: c for c in categories if c.parent_id is None}
    subs = {(c.parent_id, c.name): c for c in categories if c.parent_id is not None}
    order = len(categories)
    created = 0

    async def category_for(row: dict[str, Any]) -> int | None:
        nonlocal order, created
        name, sub_name = row.get("category"), row.get("sub_category")
        if not name:
            return None
        root = roots.get(name)
        if root is None:
            root = ContactCategory(
                maintenance_id=maintenance_id, name=name, sort_order=order,
                color=_color(row.get("category_color"), COLORS[order % len(COLORS)]),
            )
            session.add(root)
            await session.flush()
            roots[name] = root
            order += 1
            created += 1
        if not sub_name:
            return root.id
        sub = subs.get((root.id, sub_name))
        if sub is None:
            sub = ContactCategory(
                maintenance_id=maintenance_id, parent_id=root.id, name=sub_name,
                sort_order=order, color=_color(row.get("sub_category_color"), root.color or DEFAULT_COLOR),
            )
            session.add(sub)
            await session.flush()
            subs[(root.id, sub_name)] = sub
            order += 1
            created += 1
        return sub.id

    existing = (await session.execute(
        select(Contact).where(Contact.maintenance_id == maintenance_id)
    )).scalars().all()
    known = {_identity(c.name, c.mobile, c.phone): c for c in existing}

    added = updated = 0
    for row in rows:
        category_id = await category_for(row)
        fields = {key: row.get(key) for key in FIELDS}
        key = _identity(fields["name"], fields["mobile"], fields["phone"])
        contact = known.get(key)
        if contact is None:
            contact = Contact(maintenance_id=maintenance_id, category_id=category_id, **fields)
            session.add(contact)
            known[key] = contact
            added += 1
            continue
        # 有填的才蓋過去，空白的不會把原本的資料洗掉
        for name, value in fields.items():
            if value:
                setattr(contact, name, value)
        if category_id is not None:
            contact.category_id = category_id
        updated += 1

    await session.commit()
    return {"added": added, "updated": updated, "categories_created": created}


# ── 讀取 ─────────────────────────────────────────────────────────


@router.get("/{maintenance_id}")
async def get_contacts(maintenance_id: str, user: User, session: Session) -> dict[str, Any]:
    await _enter(session, user, maintenance_id)
    flat = {c.id: _category_out(c) for c in await _categories(session, maintenance_id)}
    roots = []
    for item in flat.values():
        parent = flat.get(item["parent_id"]) if item["parent_id"] else None
        (parent["children"] if parent else roots).append(item)
    contacts = (await session.execute(
        select(Contact).where(Contact.maintenance_id == maintenance_id)
        .order_by(Contact.name, Contact.id)
    )).scalars().all()
    return {"categories": roots, "contacts": [_contact_out(c) for c in contacts]}


# ── 分類 ─────────────────────────────────────────────────────────


@router.post("/{maintenance_id}/categories")
async def create_category(
    maintenance_id: str, data: CategoryBody, user: Writer, session: Session,
) -> dict[str, Any]:
    await _enter(session, user, maintenance_id)
    name = _category_name(data.name)
    categories = await _categories(session, maintenance_id)
    parent = None
    if data.parent_id is not None:
        parent = await _category(session, maintenance_id, data.parent_id)
        if parent.parent_id is not None:
            raise _bad("分類最多兩層，子分類底下不能再加分類")
    if _taken(categories, data.parent_id, name):
        raise _bad(f"已經有叫「{name}」的{'子' if parent else ''}分類")

    category = ContactCategory(
        maintenance_id=maintenance_id, parent_id=data.parent_id, name=name,
        color=_color(data.color, (parent.color if parent else None) or DEFAULT_COLOR),
        sort_order=len(categories),
    )
    session.add(category)
    await session.commit()
    await _log(user, maintenance_id, f"新增通訊錄分類「{name}」")
    return _category_out(category)


@router.put("/{maintenance_id}/categories/{category_id}")
async def update_category(
    maintenance_id: str, category_id: int, data: CategoryUpdateBody, user: Writer, session: Session,
) -> dict[str, Any]:
    await _enter(session, user, maintenance_id)
    category = await _category(session, maintenance_id, category_id)
    name = _category_name(data.name)
    if _taken(await _categories(session, maintenance_id), category.parent_id, name, category.id):
        raise _bad(f"已經有叫「{name}」的{'子' if category.parent_id else ''}分類")
    category.name = name
    category.color = _color(data.color, category.color or DEFAULT_COLOR)
    await session.commit()
    await _log(user, maintenance_id, f"修改通訊錄分類「{name}」")
    return _category_out(category)


@router.delete("/{maintenance_id}/categories/{category_id}")
async def delete_category(
    maintenance_id: str, category_id: int, user: Writer, session: Session,
) -> dict[str, int]:
    """連同子分類一起刪；裡面的人不刪，改成未分類。"""
    await _enter(session, user, maintenance_id)
    category = await _category(session, maintenance_id, category_id)
    name = category.name
    child_ids = list((await session.execute(
        select(ContactCategory.id).where(ContactCategory.parent_id == category_id)
    )).scalars().all())
    ids = [category_id, *child_ids]
    moved = await session.execute(
        update(Contact).where(Contact.category_id.in_(ids)).values(category_id=None)
    )
    if child_ids:
        await session.execute(delete(ContactCategory).where(ContactCategory.id.in_(child_ids)))
    await session.execute(delete(ContactCategory).where(ContactCategory.id == category_id))
    await session.commit()
    await _log(
        user, maintenance_id,
        f"刪除通訊錄分類「{name}」（{moved.rowcount} 位聯絡人改成未分類）", level="WARNING",
    )
    return {"moved": moved.rowcount, "subcategories": len(child_ids)}


# ── 聯絡人 ───────────────────────────────────────────────────────


async def _contact_values(session: AsyncSession, maintenance_id: str, data: ContactBody) -> dict[str, Any]:
    values: dict[str, Any] = _clean_fields(data.model_dump())
    problem = _field_problem(values)
    if problem:
        raise _bad(problem)
    if data.category_id is not None:
        await _category(session, maintenance_id, data.category_id)
    values["category_id"] = data.category_id
    return values


@router.post("/{maintenance_id}")
async def create_contact(
    maintenance_id: str, data: ContactBody, user: Writer, session: Session,
) -> dict[str, Any]:
    await _enter(session, user, maintenance_id)
    contact = Contact(maintenance_id=maintenance_id, **await _contact_values(session, maintenance_id, data))
    session.add(contact)
    await session.commit()
    await _log(user, maintenance_id, f"新增聯絡人「{contact.name}」")
    return _contact_out(contact)


@router.post("/{maintenance_id}/bulk-move")
async def bulk_move(
    maintenance_id: str, data: BulkMoveBody, user: Writer, session: Session,
) -> dict[str, int]:
    await _enter(session, user, maintenance_id)
    target = UNCATEGORIZED
    if data.category_id is not None:
        target = (await _category(session, maintenance_id, data.category_id)).name
    result = await session.execute(
        update(Contact)
        .where(Contact.maintenance_id == maintenance_id, Contact.id.in_(data.ids))
        .values(category_id=data.category_id)
    )
    await session.commit()
    if result.rowcount:
        await _log(user, maintenance_id, f"把 {result.rowcount} 位聯絡人移到「{target}」")
    return {"moved": result.rowcount}


@router.post("/{maintenance_id}/bulk-delete")
async def bulk_delete(
    maintenance_id: str, data: BulkDeleteBody, user: Writer, session: Session,
) -> dict[str, int]:
    await _enter(session, user, maintenance_id)
    result = await session.execute(
        delete(Contact).where(Contact.maintenance_id == maintenance_id, Contact.id.in_(data.ids))
    )
    await session.commit()
    if result.rowcount:
        await _log(user, maintenance_id, f"刪除 {result.rowcount} 位聯絡人", level="WARNING")
    return {"deleted": result.rowcount}


@router.put("/{maintenance_id}/{contact_id}")
async def update_contact(
    maintenance_id: str, contact_id: int, data: ContactBody, user: Writer, session: Session,
) -> dict[str, Any]:
    await _enter(session, user, maintenance_id)
    contact = await _contact(session, maintenance_id, contact_id)
    for key, value in (await _contact_values(session, maintenance_id, data)).items():
        setattr(contact, key, value)
    await session.commit()
    await _log(user, maintenance_id, f"修改聯絡人「{contact.name}」")
    return _contact_out(contact)


@router.delete("/{maintenance_id}/{contact_id}")
async def delete_contact(
    maintenance_id: str, contact_id: int, user: Writer, session: Session,
) -> dict[str, int]:
    await _enter(session, user, maintenance_id)
    contact = await _contact(session, maintenance_id, contact_id)
    name = contact.name
    await session.delete(contact)
    await session.commit()
    await _log(user, maintenance_id, f"刪除聯絡人「{name}」", level="WARNING")
    return {"deleted": 1}


# ── 匯入 ─────────────────────────────────────────────────────────


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp950"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise _bad("讀不懂這個檔案的文字編碼，請另存成「CSV UTF-8」再匯入")


def _parse_csv(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """回傳（可以匯入的列, 略過的列與原因）。"""
    try:
        lines = list(csv.reader(io.StringIO(text)))
    except csv.Error as e:
        raise _bad("這個 CSV 檔的格式有問題（常見原因：引號沒有成對）") from e
    reader = iter(lines)
    header = next(reader, None)
    if header is None:
        raise _bad("檔案是空的")
    columns = [HEADERS.get(h.strip().lower()) or HEADERS.get(h.strip()) for h in header]
    if "name" not in columns:
        raise _bad("第一列找不到「姓名」欄。請先按「下載範本」，照範本的欄位填")

    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for number, cells in enumerate(reader, start=2):
        if not any(cell.strip() for cell in cells):
            continue
        if len(rows) + len(skipped) >= MAX_IMPORT_ROWS:
            raise _bad(f"一次最多匯入 {MAX_IMPORT_ROWS} 列，請分成幾個檔案")
        raw = {col: cell.strip() for col, cell in zip(columns, cells) if col}
        row: dict[str, Any] = _clean_fields(raw)
        problem = _field_problem(row)
        category = raw.get("category") or None
        sub_category = raw.get("sub_category") or None
        if category == UNCATEGORIZED:
            category = sub_category = None
        if not problem and sub_category and not category:
            problem = "有子分類但沒有分類"
        if not problem and any(len(n) > CATEGORY_NAME_MAX for n in (category, sub_category) if n):
            problem = f"分類名稱太長（最多 {CATEGORY_NAME_MAX} 個字）"
        if problem:
            skipped.append({"row": number, "reason": problem})
            continue
        rows.append({**row, "category": category, "sub_category": sub_category})
    return rows, skipped


@router.post("/{maintenance_id}/import-csv")
async def import_csv(
    maintenance_id: str, user: Writer, session: Session, file: UploadFile = File(...),
) -> dict[str, Any]:
    await _enter(session, user, maintenance_id)
    content = await file.read(MAX_IMPORT_BYTES + 1)
    if len(content) > MAX_IMPORT_BYTES:
        raise _bad("檔案太大（最多 1 MB）")
    rows, skipped = _parse_csv(_decode(content))
    result = await _merge(session, maintenance_id, rows)
    await _log(
        user, maintenance_id,
        f"匯入通訊錄：新增 {result['added']} 位、更新 {result['updated']} 位、略過 {len(skipped)} 列",
    )
    return {**result, "skipped_total": len(skipped), "skipped": skipped[:MAX_REPORTED_SKIPS]}


# ── 從其他專案複製 ───────────────────────────────────────────────


@router.get("/{maintenance_id}/copy-sources")
async def copy_sources(maintenance_id: str, user: Root, session: Session) -> list[dict[str, Any]]:
    """有通訊錄可以複製的其他專案。"""
    await _enter(session, user, maintenance_id)
    result = await session.execute(
        select(MaintenanceConfig.maintenance_id, MaintenanceConfig.name, func.count(Contact.id))
        .join(Contact, Contact.maintenance_id == MaintenanceConfig.maintenance_id)
        .where(MaintenanceConfig.maintenance_id != maintenance_id)
        .group_by(MaintenanceConfig.maintenance_id, MaintenanceConfig.name)
        .order_by(MaintenanceConfig.created_at.desc())
    )
    return [{"id": mid, "name": name, "contacts": count} for mid, name, count in result.all()]


@router.post("/{maintenance_id}/copy-from/{source_id}")
async def copy_from(maintenance_id: str, source_id: str, user: Root, session: Session) -> dict[str, int]:
    await _enter(session, user, maintenance_id)
    if source_id == maintenance_id:
        raise _bad("不能從自己複製")
    await _enter(session, user, source_id)

    categories = {c.id: c for c in await _categories(session, source_id)}
    contacts = (await session.execute(
        select(Contact).where(Contact.maintenance_id == source_id).order_by(Contact.id)
    )).scalars().all()
    rows: list[dict[str, Any]] = []
    for contact in contacts:
        row: dict[str, Any] = {key: getattr(contact, key) for key in FIELDS}
        category = categories.get(contact.category_id) if contact.category_id else None
        parent = categories.get(category.parent_id) if category and category.parent_id else None
        if category and parent:
            row.update(
                category=parent.name, category_color=parent.color,
                sub_category=category.name, sub_category_color=category.color,
            )
        elif category:
            row.update(category=category.name, category_color=category.color)
        rows.append(row)

    result = await _merge(session, maintenance_id, rows)
    await _log(
        user, maintenance_id,
        f"從「{source_id}」複製通訊錄：新增 {result['added']} 位、更新 {result['updated']} 位",
    )
    return result
