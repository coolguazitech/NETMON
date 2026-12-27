"""登入、變更密碼，以及其他端點共用的權限檢查。

三種身分：root（什麼都能做）、專案負責人（只能改自己那個專案）、
訪客（不用帳號密碼，所有專案都能看，什麼都不能改）。
"""
from __future__ import annotations

from typing import Annotated, Any

import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.enums import UserRole
from app.db.base import get_async_session
from app.core.timezone import now_utc
from app.db.models import GuestName, MaintenanceConfig, User
from app.services.auth_service import (
    DEFAULT_ROOT_PASSWORD,
    LOCK_SECONDS,
    AuthService,
    login_guard,
)
from app.services.system_log import write_log

router = APIRouter(prefix="/auth", tags=["Auth"])
security = HTTPBearer(auto_error=False)

# 沒帶登入憑證的人
GUEST: dict[str, Any] = {
    "user_id": None,
    "username": None,
    "display_name": "訪客",
    "role": UserRole.GUEST.value,
    "maintenance_id": None,
    "is_root": False,
}


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    token: str
    user: dict[str, Any]


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class UserResponse(BaseModel):
    id: int | None
    username: str | None
    display_name: str | None
    email: str | None
    role: str
    maintenance_id: str | None
    is_root: bool
    must_change_password: bool = False


# {密碼雜湊: 是不是出廠密碼} — 雜湊比對很慢，同一組密碼只算一次
_factory_password: dict[str, bool] = {}


def _must_change_password(user: Any) -> bool:
    """還在用出廠密碼的管理員：畫面會要求先改掉（可用設定關閉）。"""
    if not settings.force_default_password_change or user.role != UserRole.ROOT:
        return False
    known = _factory_password.get(user.password_hash)
    if known is None:
        if len(_factory_password) > 100:
            _factory_password.clear()
        known = AuthService.verify_password(DEFAULT_ROOT_PASSWORD, user.password_hash)
        _factory_password[user.password_hash] = known
    return known


GUEST_NAME_MAX = 20


def clean_guest_name(raw: str | None) -> str:
    return " ".join("".join(ch for ch in (raw or "") if ch.isprintable()).split())[:GUEST_NAME_MAX]


def guest_named(raw: str | None) -> dict[str, Any]:
    """訪客自己取的名字（寫備註、關注時才知道是誰）。"""
    name = clean_guest_name(raw)
    guest = dict(GUEST)
    if name:
        guest["guest_name"] = name
        guest["display_name"] = f"{name}（訪客）"
    return guest


# ── 其他端點共用的檢查 ───────────────────────────────────────────


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
) -> dict[str, Any]:
    """登入的使用者。角色和專案是資料庫裡現在的值，不是登入當時的。

    帳號被停用、刪除或改了密碼，舊憑證馬上不能用。
    """
    if credentials is None:
        return dict(GUEST)  # 沒登入、也沒取名字的訪客：只能看
    payload = AuthService.decode_token(credentials.credentials)
    if payload and payload.get("guest"):
        return guest_named(payload["guest"])  # 取了名字的訪客（名字是伺服器發的，改不了）
    user = await AuthService.current_user(credentials.credentials)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入已失效，請重新登入",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_write():
    """root 和專案負責人 可以寫入，訪客不行。

    回傳的使用者帶著「正在寫入」的記號：之後 check_maintenance_access
    會用它擋掉負責人去改別人的專案。
    """
    async def check_write(
        user: Annotated[dict[str, Any], Depends(get_current_user)],
    ):
        if user.get("role") not in (UserRole.ROOT.value, UserRole.PM.value):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="訪客只能查看，要修改請先登入",
            )
        return {**user, "_writing": True}

    return check_write


async def require_root(
    user: Annotated[dict[str, Any], Depends(get_current_user)],
):
    if user.get("role") != UserRole.ROOT.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="此操作需要管理員權限",
        )
    return user


def check_maintenance_access(user: dict[str, Any], maintenance_id: str) -> None:
    """看：誰都可以。改：root 都可以，專案負責人 只能改自己的專案。"""
    if user.get("role") == UserRole.ROOT.value:
        return
    if not user.get("_writing"):
        return  # 看：誰都可以
    if user.get("maintenance_id") != maintenance_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="您只能修改自己的專案",
        )


# ── 端點 ─────────────────────────────────────────────────────────


@router.post("/login", response_model=LoginResponse)
async def login(data: LoginRequest, request: Request) -> dict[str, Any]:
    address = request.client.host if request.client else ""
    locked = login_guard.locked_seconds(data.username, address)
    if locked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"登入失敗太多次，請 {max(1, (locked + 59) // 60)} 分鐘後再試",
        )

    user, token, error = await AuthService.authenticate(data.username, data.password)
    if not user or not token:
        login_guard.failed(data.username, address)
        # 輸入的帳號不寫進日誌：常有人把密碼打在帳號欄
        await write_log(
            level="WARNING", source="auth", module="auth",
            summary=f"登入失敗（來源 {address or '未知'}）",
        )
        if login_guard.locked_seconds(data.username, address):
            error = f"登入失敗太多次，請 {LOCK_SECONDS // 60} 分鐘後再試"
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=error or "帳號或密碼錯誤",
        )

    login_guard.succeeded(data.username, address)
    await write_log(
        level="INFO", source="user", username=user.username, user_id=user.id, module="auth",
        summary="登入",
        maintenance_id=user.maintenance_id,
    )
    return {
        "token": token,
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": user.display_name or user.username,
            "email": user.email,
            "role": user.role.value,
            "maintenance_id": user.maintenance_id,
            "is_root": user.role == UserRole.ROOT,
            # 還在用出廠密碼的管理員：畫面會要求先改掉
            "must_change_password": _must_change_password(user),
        },
    }


class GuestIn(BaseModel):
    name: str = Field(max_length=100)


GUEST_ENTRIES_PER_MINUTE = 10
_guest_entries: dict[str, deque[float]] = defaultdict(deque)


def _guest_token(name: str, holder: str) -> str:
    payload = {
        "guest": name, "gid": holder,
        "exp": now_utc() + timedelta(days=settings.guest_name_days),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


@router.post("/guest")
async def enter_as_guest(
    data: GuestIn,
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, str]:
    """訪客取名字進來。一個名字同時只給一個人用：

    - 沒人用過 → 登記給你；
    - 你自己之前取的（帶著當時的憑證）→ 繼續用；
    - 別人正在用 → 請換一個；太久沒回來的名字才會讓出來。

    登記靠資料庫的唯一限制，兩個人同時取同一個名字也只有一個會成功。
    """
    address = request.client.host if request.client else ""
    mine = _guest_entries[address]
    now = time.monotonic()
    while mine and now - mine[0] > 60:
        mine.popleft()
    if len(mine) >= GUEST_ENTRIES_PER_MINUTE:
        raise HTTPException(status_code=429, detail="試太多次了，等一下再試")
    mine.append(now)
    if len(_guest_entries) > 10_000:
        _guest_entries.clear()

    name = clean_guest_name(data.name)
    if not name:
        raise HTTPException(status_code=400, detail="請取個名字")
    key = name.casefold()
    taken = HTTPException(status_code=409, detail=f"「{name}」已經有人用了，換一個名字")
    # 不能跟有帳號的人撞名：備註上會分不出是誰
    clash = await session.scalar(
        select(func.count()).select_from(User).where(
            (func.lower(User.display_name) == key) | (func.lower(User.username) == key)
        )
    )
    if clash:
        raise taken

    previous = AuthService.decode_token(credentials.credentials) if credentials else None
    holder_now = (previous or {}).get("gid") if (previous or {}).get("guest") else None
    today = now_utc().replace(tzinfo=None)
    row = (
        await session.execute(select(GuestName).where(GuestName.name_key == key))
    ).scalar_one_or_none()
    if row is None:
        holder = secrets.token_hex(16)
        session.add(GuestName(name_key=key, name=name, holder=holder, last_seen=today))
        try:
            await session.commit()
        except IntegrityError:  # 另一個人同一瞬間取了同一個名字
            await session.rollback()
            raise taken from None
        return {"token": _guest_token(name, holder), "name": name}

    if holder_now and holder_now == row.holder:
        holder = row.holder  # 同一個人回來
    elif today - row.last_seen > timedelta(days=settings.guest_name_days):
        holder = secrets.token_hex(16)  # 原本的人太久沒來，名字讓出來
    else:
        raise taken
    # 比對和寫入同一句：兩個人同時來接手，只有一個成功
    moved = await session.execute(
        update(GuestName)
        .where(GuestName.id == row.id, GuestName.holder == row.holder, GuestName.last_seen == row.last_seen)
        .values(holder=holder, name=name, last_seen=today)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if not moved.rowcount and holder != row.holder:
        raise taken
    return {"token": _guest_token(name, holder), "name": name}


@router.get("/me", response_model=UserResponse)
async def get_me(
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    if user.get("user_id") is None:
        return {
            "id": None, "username": None, "display_name": user["display_name"], "email": None,
            "role": UserRole.GUEST.value, "maintenance_id": None, "is_root": False,
        }
    db_user = await AuthService.get_user_by_id(user["user_id"])
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="使用者不存在")
    return {
        "id": db_user.id,
        "username": db_user.username,
        "display_name": db_user.display_name or db_user.username,
        "email": db_user.email,
        "role": db_user.role.value,
        "maintenance_id": db_user.maintenance_id,
        "is_root": db_user.role == UserRole.ROOT,
        "must_change_password": _must_change_password(db_user),
    }


@router.put("/change-password")
async def change_password(
    data: ChangePasswordRequest,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, str]:
    """改自己的密碼。舊的登入憑證全部失效，回傳一張新的給這個瀏覽器。"""
    if user.get("user_id") is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="請先登入")
    token, error = await AuthService.change_password(
        user["user_id"], data.old_password, data.new_password,
    )
    if not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=error or "變更失敗",
        )
    await write_log(
        level="INFO", source="user", username=user.get("username"),
        user_id=user.get("user_id"), module="auth",
        summary="變更自己的密碼",
    )
    return {"message": "密碼已變更", "token": token}


@router.get("/maintenances-public")
async def list_maintenances_public(
    session: AsyncSession = Depends(get_async_session),
) -> list[dict[str, Any]]:
    """不用登入就能拿的專案清單。"""
    configs = (
        await session.execute(
            select(MaintenanceConfig)
            .where(MaintenanceConfig.is_active.is_(True))
            .order_by(MaintenanceConfig.created_at.desc())
        )
    ).scalars().all()
    return [{"id": c.maintenance_id, "name": c.name or c.maintenance_id} for c in configs]
