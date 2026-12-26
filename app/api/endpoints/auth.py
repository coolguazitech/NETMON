"""登入、變更密碼、訪客註冊，以及其他端點共用的權限檢查。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.enums import UserRole
from app.db.base import get_async_session
from app.db.models import MaintenanceConfig
from app.services.auth_service import (
    DEFAULT_ROOT_PASSWORD,
    LOCK_SECONDS,
    AuthService,
    login_guard,
)
from app.services.system_log import write_log

router = APIRouter(prefix="/auth", tags=["Auth"])
security = HTTPBearer()


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    token: str
    user: dict[str, Any]


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class GuestRegisterRequest(BaseModel):
    username: str
    password: str
    maintenance_id: str
    display_name: str | None = None
    email: str | None = None


class UserResponse(BaseModel):
    id: int
    username: str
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


# ── 其他端點共用的檢查 ───────────────────────────────────────────


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(security)],
) -> dict[str, Any]:
    """登入的使用者。角色和歲修是資料庫裡現在的值，不是登入當時的。

    帳號被停用、刪除或改了密碼，舊憑證馬上不能用。
    """
    user = await AuthService.current_user(credentials.credentials)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登入已失效，請重新登入",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def require_write():
    """管理員和執秘可以寫入，訪客不行。"""
    async def check_write(
        user: Annotated[dict[str, Any], Depends(get_current_user)],
    ):
        if user.get("role") not in (UserRole.ROOT.value, UserRole.PM.value):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="您沒有寫入權限",
            )
        return user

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
    """管理員可以看所有歲修；其他人只能看被指派的那一場。"""
    if user.get("role") == UserRole.ROOT.value:
        return
    if user.get("maintenance_id") != maintenance_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="您沒有權限訪問此歲修",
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


@router.get("/me", response_model=UserResponse)
async def get_me(
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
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


@router.post("/register-guest")
async def register_guest(data: GuestRegisterRequest) -> dict[str, Any]:
    """訪客自行註冊。註冊後要等管理員啟用。"""
    user, error = await AuthService.register_guest(
        username=data.username,
        password=data.password,
        maintenance_id=data.maintenance_id,
        display_name=data.display_name,
        email=data.email,
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=error or "註冊失敗",
        )
    await write_log(
        level="INFO", source="user", username=user.username, user_id=user.id, module="auth",
        summary=f"訪客「{user.display_name or user.username}」自行註冊（等管理員啟用）",
        maintenance_id=user.maintenance_id,
    )
    return {
        "message": "註冊成功，請聯繫管理員啟用帳號",
        "username": user.username,
        "maintenance_id": user.maintenance_id,
    }


@router.get("/maintenances-public")
async def list_maintenances_public(
    session: AsyncSession = Depends(get_async_session),
) -> list[dict[str, Any]]:
    """不用登入：訪客註冊時可以選的歲修 — 只有啟用中的。"""
    configs = (
        await session.execute(
            select(MaintenanceConfig)
            .where(MaintenanceConfig.is_active.is_(True))
            .order_by(MaintenanceConfig.created_at.desc())
        )
    ).scalars().all()
    return [{"id": c.maintenance_id, "name": c.name or c.maintenance_id} for c in configs]
