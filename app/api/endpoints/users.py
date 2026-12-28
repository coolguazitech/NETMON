"""
User Management API endpoints.

提供使用者 CRUD 及角色管理功能（僅 root 可操作）。
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from app.api.endpoints.auth import get_current_user, require_root
from app.core.enums import UserRole
from app.db.base import get_async_session
from datetime import timedelta

from app.core.config import settings
from app.core.timezone import now_utc
from app.db.models import GuestName, User, MaintenanceConfig
from app.services.auth_service import AuthService, password_problem, username_problem
from app.services.system_log import write_log
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/users", tags=["Users"])


# ══════════════════════════════════════════════════════════════════
# Request/Response Models
# ══════════════════════════════════════════════════════════════════


class CreateUserRequest(BaseModel):
    """建立使用者請求。"""

    username: str
    password: str
    display_name: str = Field(max_length=100)
    email: str | None = Field(default=None, max_length=200)
    role: str = UserRole.PM.value
    maintenance_id: str | None = None  # 專案負責人 必填


class UpdateUserRequest(BaseModel):
    """更新使用者請求。"""

    display_name: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None
    role: str | None = None  # root, pm, guest
    maintenance_id: str | None = None


class ResetPasswordRequest(BaseModel):
    """重設密碼請求。"""

    new_password: str


class UserListResponse(BaseModel):
    """使用者列表項目。"""

    id: int
    username: str
    display_name: str
    email: str | None
    role: str
    maintenance_id: str | None
    is_active: bool
    last_login_at: str | None


class RoleItem(BaseModel):
    """角色項目。"""

    value: str
    label: str
    description: str


# ══════════════════════════════════════════════════════════════════
# 共用的檢查
# ══════════════════════════════════════════════════════════════════


def _bad(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


async def _require_maintenance(session: AsyncSession, maintenance_id: str | None) -> None:
    """專案負責人一定要指派到一場存在的專案。"""
    if not maintenance_id:
        raise _bad("專案負責人 必須指定專案")
    found = (
        await session.execute(
            select(MaintenanceConfig.id).where(
                MaintenanceConfig.maintenance_id == maintenance_id
            )
        )
    ).first()
    if not found:
        raise _bad(f"專案「{maintenance_id}」不存在")


async def _refuse_guest_name(session: AsyncSession, *names: str) -> None:
    """訪客正在用的名字不能拿來當帳號：備註上會分不出是誰。"""
    keys = {n.casefold() for n in names if n}
    if not keys:
        return
    fresh = now_utc().replace(tzinfo=None) - timedelta(days=settings.guest_name_days)
    held = (
        await session.execute(
            select(GuestName.name).where(
                GuestName.name_key.in_(keys), GuestName.last_seen >= fresh
            )
        )
    ).scalars().first()
    if held:
        raise _bad(f"「{held}」有訪客正在用，換一個名字")


async def _other_active_roots(session: AsyncSession, user_id: int) -> int:
    return int(await session.scalar(
        select(func.count()).select_from(User).where(
            User.role == UserRole.ROOT,
            User.is_active == True,  # noqa: E712
            User.id != user_id,
        )
    ) or 0)


# ══════════════════════════════════════════════════════════════════
# API Endpoints
# ══════════════════════════════════════════════════════════════════


@router.get("/roles/available")
async def get_available_roles(
    _: Annotated[dict[str, Any], Depends(get_current_user)],
) -> list[RoleItem]:
    """
    取得所有可用角色列表。

    供前端顯示角色選項。
    """
    role_info = {
        UserRole.ROOT: ("root", "可以建立專案和專案負責人，所有專案都能改"),
        UserRole.PM: ("專案負責人", "只能改自己那個專案"),
    }

    return [
        RoleItem(
            value=role.value,
            label=role_info[role][0],
            description=role_info[role][1],
        )
        for role in role_info
    ]


@router.get("")
async def list_users(
    _: Annotated[dict[str, Any], Depends(require_root)],
    maintenance_id: str | None = Query(None, description="篩選特定專案的使用者"),
    include_inactive: bool = Query(True, description="是否包含未啟用帳號"),
    session: AsyncSession = Depends(get_async_session),
) -> list[UserListResponse]:
    """
    列出所有使用者（僅 root 可用）。
    """
    stmt = select(User).order_by(User.id)

    if maintenance_id:
        stmt = stmt.where(User.maintenance_id == maintenance_id)

    if not include_inactive:
        stmt = stmt.where(User.is_active == True)  # noqa: E712

    result = await session.execute(stmt)
    users = result.scalars().all()

    return [
        UserListResponse(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            email=user.email,
            role=user.role.value,
            maintenance_id=user.maintenance_id,
            is_active=user.is_active,
            last_login_at=user.last_login_at.isoformat() if user.last_login_at else None,
        )
        for user in users
    ]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(
    data: CreateUserRequest,
    current_user: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
) -> UserListResponse:
    """
    建立新使用者（僅 root 可用）。
    """
    data.username = (data.username or "").strip()
    data.display_name = (data.display_name or "").strip()
    if not data.display_name:
        raise _bad("顯示名稱為必填欄位")
    problem = username_problem(data.username) or password_problem(data.password)
    if problem:
        raise _bad(problem)

    # 檢查使用者名稱是否已存在
    stmt = select(User).where(User.username == data.username)
    result = await session.execute(stmt)
    existing = result.scalar_one_or_none()

    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"使用者名稱 '{data.username}' 已存在",
        )

    # 檢查顯示名稱是否已存在
    stmt = select(User).where(User.display_name == data.display_name.strip())
    result = await session.execute(stmt)
    existing_display = result.scalar_one_or_none()

    if existing_display:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"顯示名稱 '{data.display_name}' 已被使用",
        )

    await _refuse_guest_name(session, data.username, data.display_name)

    # 驗證角色
    try:
        role = UserRole(data.role)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"無效的角色: {data.role}",
        )
    if role == UserRole.GUEST:
        raise _bad("訪客不需要帳號")

    if role != UserRole.ROOT:
        await _require_maintenance(session, data.maintenance_id)

    # 建立使用者
    user = User(
        username=data.username,
        password_hash=AuthService.hash_password(data.password),
        display_name=data.display_name,
        email=data.email,
        role=role,
        maintenance_id=data.maintenance_id if role != UserRole.ROOT else None,
        is_active=True,  # 管理員建立的帳號直接啟用
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)

    await write_log(
        level="INFO",
        source="user", username=current_user.get("username"), user_id=current_user.get("user_id"),
        summary=f"新增使用者「{user.display_name}」(角色: {role.value})",
        module="users",
        maintenance_id=user.maintenance_id,
    )

    return UserListResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=user.role.value,
        maintenance_id=user.maintenance_id,
        is_active=user.is_active,
        last_login_at=None,
    )


@router.get("/{user_id}")
async def get_user(
    user_id: int,
    _: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
) -> UserListResponse:
    """
    取得單一使用者資訊（僅 root 可用）。
    """
    stmt = select(User).where(User.id == user_id)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="使用者不存在",
        )

    return UserListResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=user.role.value,
        maintenance_id=user.maintenance_id,
        is_active=user.is_active,
        last_login_at=user.last_login_at.isoformat() if user.last_login_at else None,
    )


@router.put("/{user_id}")
async def update_user(
    user_id: int,
    data: UpdateUserRequest,
    current_user: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
) -> UserListResponse:
    """
    更新使用者資訊（僅 root 可用）。

    不可停用自己或改自己的角色；系統至少要留一位啟用中的管理員。
    改成管理員會清掉專案指派；專案負責人一定要有專案。
    """
    stmt = select(User).where(User.id == user_id)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="使用者不存在",
        )

    is_self = user.id == current_user["user_id"]
    if data.is_active is False and is_self:
        raise _bad("不可停用自己的帳號")
    if data.role is not None and is_self and data.role != user.role.value:
        raise _bad("不可更改自己的角色")

    if data.display_name is not None:
        name = data.display_name.strip()
        if not name:
            raise _bad("顯示名稱不可為空")
        taken = (
            await session.execute(
                select(User.id).where(User.display_name == name, User.id != user_id)
            )
        ).first()
        if taken:
            raise _bad(f"顯示名稱「{name}」已被使用")
        if name.casefold() != (user.display_name or "").casefold():
            await _refuse_guest_name(session, name)
        user.display_name = name
    if data.email is not None:
        user.email = data.email.strip() or None

    new_role = user.role
    if data.role is not None:
        try:
            new_role = UserRole(data.role)
        except ValueError:
            raise _bad(f"無效的角色: {data.role}") from None
        if new_role == UserRole.GUEST and user.role != UserRole.GUEST:
            raise _bad("訪客不需要帳號")
        # 專案負責人建立後身分就定了：不能升成管理員
        if user.role == UserRole.PM and new_role != UserRole.PM:
            raise _bad("專案負責人不能改成管理員")
    new_active = user.is_active if data.is_active is None else data.is_active
    new_maintenance = (
        user.maintenance_id if data.maintenance_id is None else (data.maintenance_id or None)
    )

    # 系統至少要留一位啟用中的管理員
    was_active_root = user.role == UserRole.ROOT and user.is_active
    stays_active_root = new_role == UserRole.ROOT and new_active
    if was_active_root and not stays_active_root:
        if not await _other_active_roots(session, user.id):
            raise _bad("系統至少要有一位啟用中的管理員")

    if new_role == UserRole.ROOT:
        new_maintenance = None  # 管理員看得到所有專案，不指派
    else:
        # 專案負責人的專案在建立時就定了：之後不能換到別的專案
        if user.role == new_role and user.maintenance_id and new_maintenance != user.maintenance_id:
            raise _bad("專案負責人建立後不能換專案")
        await _require_maintenance(session, new_maintenance)

    user.role = new_role
    user.is_active = new_active
    user.maintenance_id = new_maintenance

    await session.commit()
    await session.refresh(user)

    await write_log(
        level="INFO",
        source="user", username=current_user.get("username"), user_id=current_user.get("user_id"),
        summary=f"更新使用者「{user.display_name}」",
        module="users",
        maintenance_id=user.maintenance_id,
    )

    return UserListResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=user.role.value,
        maintenance_id=user.maintenance_id,
        is_active=user.is_active,
        last_login_at=user.last_login_at.isoformat() if user.last_login_at else None,
    )


@router.post("/{user_id}/activate")
async def activate_user(
    user_id: int,
    current_user: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
) -> UserListResponse:
    """
    啟用使用者帳號（僅 root 可用）。

    把停用的帳號重新啟用。
    """
    stmt = select(User).where(User.id == user_id)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="使用者不存在",
        )

    if user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="帳號已經是啟用狀態",
        )

    user.is_active = True
    await session.commit()
    await session.refresh(user)

    await write_log(
        level="INFO",
        source="user", username=current_user.get("username"), user_id=current_user.get("user_id"),
        summary=f"啟用使用者「{user.display_name}」",
        module="users",
        maintenance_id=user.maintenance_id,
    )

    return UserListResponse(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        role=user.role.value,
        maintenance_id=user.maintenance_id,
        is_active=user.is_active,
        last_login_at=user.last_login_at.isoformat() if user.last_login_at else None,
    )


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    current_user: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
) -> None:
    """
    刪除使用者（僅 root 可用）。

    不可刪除自己；管理員可以被其他管理員刪除，但至少要留一位啟用中的。
    """
    stmt = select(User).where(User.id == user_id)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="使用者不存在",
        )

    if user.id == current_user["user_id"]:
        raise _bad("不可刪除自己的帳號")
    if user.role == UserRole.ROOT and user.is_active:
        if not await _other_active_roots(session, user.id):
            raise _bad("系統至少要有一位啟用中的管理員")

    # 保存資訊供日誌使用
    deleted_name = user.display_name
    deleted_mid = user.maintenance_id

    # 這個人認領的關注一起拿掉，否則客戶端上會一直掛著一個不存在的人
    from app.db.models import CaseWatch

    await session.execute(delete(CaseWatch).where(CaseWatch.watcher_key == f"u:{user.id}"))
    # 刪除使用者
    await session.delete(user)
    await session.commit()

    await write_log(
        level="WARNING",
        source="user", username=current_user.get("username"), user_id=current_user.get("user_id"),
        summary=f"刪除使用者「{deleted_name}」",
        module="users",
        maintenance_id=deleted_mid,
    )


@router.post("/{user_id}/reset-password")
async def reset_user_password(
    user_id: int,
    data: ResetPasswordRequest,
    current_user: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, str]:
    """
    重設使用者密碼（僅 root 可用）。
    """
    stmt = select(User).where(User.id == user_id)
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="使用者不存在",
        )

    problem = password_problem(data.new_password)
    if problem:
        raise _bad(problem)
    # 密碼一換，這個人原本的登入憑證就失效
    user.password_hash = AuthService.hash_password(data.new_password)
    await session.commit()

    await write_log(
        level="WARNING",
        source="user", username=current_user.get("username"), user_id=current_user.get("user_id"),
        summary=f"重設使用者「{user.display_name}」的密碼",
        module="users",
        maintenance_id=user.maintenance_id,
    )

    return {"message": f"使用者 {user.username} 的密碼已重設"}
