"""登入、密碼與登入憑證。

每次請求都以資料庫裡的帳號為準：憑證只用來認出是誰，角色、歲修、
是否啟用都讀現在的值；密碼一改，舊憑證就失效。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import time
from datetime import timedelta
from typing import Any

import bcrypt
import jwt
from sqlalchemy import func, select

from app.core.config import settings
from app.core.enums import UserRole
from app.core.timezone import now_utc
from app.db.base import get_session_context
from app.db.models import MaintenanceConfig, User
from app.services.system_log import write_log

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
JWT_SECRET_PLACEHOLDERS = (
    "CHANGE-THIS-IN-PRODUCTION",
    "your-super-secret-key-change-this-in-production",
)
JWT_SECRET_MIN_LENGTH = 32

MIN_PASSWORD_LENGTH = 8
DEFAULT_ROOT_PASSWORD = "admin123"
MAX_PENDING_PER_MAINTENANCE = 20

MAX_LOGIN_FAILURES = 5
LOCK_SECONDS = 5 * 60

_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{2,49}")


def jwt_secret_problem() -> str | None:
    """簽章密鑰不能用時的原因；可以用就回 None。"""
    secret = settings.jwt_secret or ""
    if secret in JWT_SECRET_PLACEHOLDERS:
        return "JWT_SECRET 還是預設值"
    if len(secret) < JWT_SECRET_MIN_LENGTH:
        return f"JWT_SECRET 太短（至少 {JWT_SECRET_MIN_LENGTH} 個字元）"
    return None


def password_problem(password: str) -> str | None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        return f"密碼至少要 {MIN_PASSWORD_LENGTH} 個字元"
    # bcrypt 算的是位元組：一個中文字佔 3 個
    if len(password.encode("utf-8")) > 72:
        return "密碼太長（最長 72 個英數字；中文字一個算 3 個）"
    return None


def username_problem(username: str) -> str | None:
    if not _USERNAME.fullmatch(username or ""):
        return "帳號要 3 到 50 個字，只能用英文、數字和 - _ .，以英數字開頭"
    return None


class LoginGuard:
    """同一個來源對同一個帳號連續輸錯太多次就暫時鎖住（不管這個帳號存不存在）。

    分來源計：別人故意輸錯，鎖到的是他自己那個來源，帳號的主人照樣登得進來。
    """

    def __init__(self) -> None:
        # (帳號, 來源) → (次數, 鎖到什麼時候)
        self._failures: dict[tuple[str, str], tuple[int, float]] = {}

    @staticmethod
    def _key(username: str, address: str) -> tuple[str, str]:
        return username.lower(), address or ""

    def locked_seconds(self, username: str, address: str = "") -> int:
        _, until = self._failures.get(self._key(username, address), (0, 0.0))
        return max(0, int(until - time.monotonic() + 0.999))

    def failed(self, username: str, address: str = "") -> None:
        key = self._key(username, address)
        if len(self._failures) > 10_000:  # 亂打一堆帳號也不會把記憶體吃光
            now = time.monotonic()
            self._failures = {k: v for k, v in self._failures.items() if v[1] > now}
        count = self._failures.get(key, (0, 0.0))[0] + 1
        until = time.monotonic() + LOCK_SECONDS if count >= MAX_LOGIN_FAILURES else 0.0
        self._failures[key] = (0 if until else count, until)

    def succeeded(self, username: str, address: str = "") -> None:
        self._failures.pop(self._key(username, address), None)

    def clear(self) -> None:
        self._failures.clear()


login_guard = LoginGuard()

_placeholder: list[str] = []


def _placeholder_hash() -> str:
    if not _placeholder:
        _placeholder.append(
            bcrypt.hashpw(secrets.token_bytes(16).hex().encode(), bcrypt.gensalt()).decode()
        )
    return _placeholder[0]


def _as_dict(user: User) -> dict[str, Any]:
    return {
        "user_id": user.id,
        "username": user.username,
        "display_name": user.display_name or user.username,
        "role": user.role.value,
        "maintenance_id": user.maintenance_id,
        "is_root": user.role == UserRole.ROOT,
    }


class AuthService:
    """認證服務。"""

    @staticmethod
    def hash_password(password: str) -> str:
        return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    @staticmethod
    def verify_password(password: str, password_hash: str) -> bool:
        try:
            return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
        except ValueError:
            return False

    @staticmethod
    def password_version(password_hash: str) -> str:
        """密碼一改就會變的記號，放在憑證裡。"""
        return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def create_token(user: User) -> str:
        payload = {
            "user_id": user.id,
            "username": user.username,
            "pv": AuthService.password_version(user.password_hash),
            "exp": now_utc() + timedelta(hours=settings.jwt_expire_hours),
        }
        return jwt.encode(payload, settings.jwt_secret, algorithm=JWT_ALGORITHM)

    @staticmethod
    def decode_token(token: str) -> dict[str, Any] | None:
        try:
            return jwt.decode(token, settings.jwt_secret, algorithms=[JWT_ALGORITHM])
        except jwt.InvalidTokenError:
            return None

    @staticmethod
    async def current_user(token: str) -> dict[str, Any] | None:
        """憑證對應的使用者（現在的角色和歲修）；不能用就回 None。"""
        payload = AuthService.decode_token(token)
        if not payload or not payload.get("user_id"):
            return None
        user = await AuthService.get_user_by_id(payload["user_id"])
        if user is None or not user.is_active:
            return None
        if payload.get("pv") != AuthService.password_version(user.password_hash):
            return None
        return _as_dict(user)

    @staticmethod
    async def authenticate(
        username: str, password: str,
    ) -> tuple[User | None, str | None, str | None]:
        """回傳 (user, token, None) 或 (None, None, 原因)。不寫日誌，由呼叫的人決定。"""
        async with get_session_context() as session:
            user = None
            # MariaDB 比對時不看尾端空白，「root 」會對到 root，但在鎖定計數裡
            # 卻是另一個帳號：查到之後再確認打的就是這個帳號（大小寫不計）。
            # 不用格式擋：舊帳號不一定符合現在的命名規則
            name = username or ""
            if 0 < len(name) <= 255:
                user = (
                    await session.execute(select(User).where(User.username == name))
                ).scalars().first()
                if user is not None and user.username.lower() != name.lower():
                    user = None
            # 帳號不存在也照樣算一次：回應時間看不出帳號存不存在
            known = user.password_hash if user is not None else _placeholder_hash()
            # 雜湊很慢，放到別的執行緒算，不卡住其他請求
            matched = await asyncio.to_thread(AuthService.verify_password, password, known)
            if user is None or not matched:
                return None, None, "帳號或密碼錯誤"
            if not user.is_active:
                return None, None, "帳號尚未啟用，請聯繫管理員"
            user.last_login_at = now_utc()
            await session.commit()
            return user, AuthService.create_token(user), None

    @staticmethod
    async def get_user_by_id(user_id: int) -> User | None:
        async with get_session_context() as session:
            return (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()

    @staticmethod
    async def change_password(
        user_id: int, old_password: str, new_password: str,
    ) -> tuple[str | None, str | None]:
        """回傳 (新憑證, None) 或 (None, 原因)。舊憑證從此失效。"""
        problem = password_problem(new_password)
        if problem:
            return None, problem
        async with get_session_context() as session:
            user = (
                await session.execute(select(User).where(User.id == user_id))
            ).scalar_one_or_none()
            if user is None or not AuthService.verify_password(old_password, user.password_hash):
                return None, "目前的密碼不對"
            if old_password == new_password:
                return None, "新密碼不能和目前的一樣"
            user.password_hash = AuthService.hash_password(new_password)
            await session.commit()
            return AuthService.create_token(user), None

    @staticmethod
    async def create_root_if_not_exists(
        username: str = "root", password: str = DEFAULT_ROOT_PASSWORD,
    ) -> User | None:
        """第一次啟動時建立預設管理員。"""
        async with get_session_context() as session:
            existing = (
                await session.execute(select(User).where(User.role == UserRole.ROOT))
            ).scalars().first()
            if existing:
                return existing

            logger.info("建立預設管理員帳號 username=%s", username)
            root = User(
                username=username,
                password_hash=AuthService.hash_password(password),
                display_name="系統管理員",
                role=UserRole.ROOT,
                maintenance_id=None,
                is_active=True,
            )
            session.add(root)
            await session.commit()
            await session.refresh(root)
            await write_log(
                level="INFO", source="system", summary="管理員帳號已建立", module="auth",
            )
            return root

    @staticmethod
    async def register_guest(
        username: str,
        password: str,
        maintenance_id: str,
        display_name: str | None = None,
        email: str | None = None,
    ) -> tuple[User | None, str | None]:
        """訪客自行註冊：建好是未啟用的，要管理員啟用。回傳 (user, 原因)。"""
        username = (username or "").strip()
        problem = username_problem(username) or password_problem(password)
        if problem:
            return None, problem
        name = (display_name or "").strip()[:100] or username

        async with get_session_context() as session:
            if (await session.execute(select(User.id).where(User.username == username))).first():
                return None, "這個帳號已經有人用了"
            if (await session.execute(select(User.id).where(User.display_name == name))).first():
                return None, f"顯示名稱「{name}」已經有人用了"

            maintenance = (
                await session.execute(
                    select(MaintenanceConfig).where(
                        MaintenanceConfig.maintenance_id == maintenance_id,
                    )
                )
            ).scalar_one_or_none()
            # 沒啟用的歲修不開放註冊（登入頁也不會列出來）
            if maintenance is None or not maintenance.is_active:
                return None, "這場歲修目前不開放註冊"

            pending = await session.scalar(
                select(func.count()).select_from(User).where(
                    User.maintenance_id == maintenance_id,
                    User.is_active == False,  # noqa: E712
                )
            )
            if (pending or 0) >= MAX_PENDING_PER_MAINTENANCE:
                return None, "這場歲修等待啟用的帳號太多了，請先聯繫管理員"

            guest = User(
                username=username,
                password_hash=AuthService.hash_password(password),
                display_name=name,
                email=(email or "").strip()[:200] or None,
                role=UserRole.GUEST,
                maintenance_id=maintenance_id,
                is_active=False,
            )
            session.add(guest)
            await session.commit()
            await session.refresh(guest)
            return guest, None
