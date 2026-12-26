"""
User Management API endpoints.

提供使用者 CRUD 及角色管理功能（僅 root 可操作）。
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.endpoints.auth import get_current_user, require_root
from app.core.enums import UserRole
from app.db.base import get_async_session
from app.db.models import User, MaintenanceConfig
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
    role: str = UserRole.GUEST.value
    maintenance_id: str | None = None  # 執秘、訪客必填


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
    """執秘和訪客一定要指派到一場存在的歲修。"""
    if not maintenance_id:
        raise _bad("執秘和訪客必須指定歲修")
    found = (
        await session.execute(
            select(MaintenanceConfig.id).where(
                MaintenanceConfig.maintenance_id == maintenance_id
            )
        )
    ).first()
    if not found:
        raise _bad(f"歲修「{maintenance_id}」不存在")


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
        UserRole.ROOT: ("管理員", "可管理歲修和使用者，擁有所有權限"),
        UserRole.PM: ("執秘", "有歲修內的所有寫入權限"),
        UserRole.GUEST: ("訪客", "只有讀取權限，無法進行任何寫入操作"),
    }

    return [
        RoleItem(
            value=role.value,
            label=role_info[role][0],
            description=role_info[role][1],
        )
        for role in UserRole
    ]


@router.get("")
async def list_users(
    _: Annotated[dict[str, Any], Depends(require_root)],
    maintenance_id: str | None = Query(None, description="篩選特定歲修的使用者"),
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

    # 驗證角色
    try:
        role = UserRole(data.role)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"無效的角色: {data.role}",
        )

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
    改成管理員會清掉歲修指派；執秘和訪客一定要有歲修。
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
        user.display_name = name
    if data.email is not None:
        user.email = data.email.strip() or None

    new_role = user.role
    if data.role is not None:
        try:
            new_role = UserRole(data.role)
        except ValueError:
            raise _bad(f"無效的角色: {data.role}") from None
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
        new_maintenance = None  # 管理員看得到所有歲修，不指派
    else:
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

    用於啟用 Guest 自行註冊的帳號。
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
