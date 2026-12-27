"""日誌：操作紀錄（誰做了什麼）和系統訊息（錯誤、警告）。只有管理員能看。"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import get_current_user, require_root
from app.core.config import settings
from app.db.base import get_async_session
from app.db.models import SystemLog
from app.services.system_log import SOURCE_USER, write_log

router = APIRouter(prefix="/system-logs", tags=["System Logs"])

KIND_OPERATIONS = "operations"
KIND_SYSTEM = "system"
LEVELS = ("ERROR", "WARNING", "INFO")
MAX_USERS_LISTED = 200

# 前端錯誤回報：每個人每小時最多幾筆、每筆多長
FRONTEND_ERRORS_PER_HOUR = 30
FRONTEND_SUMMARY_MAX = 300
FRONTEND_DETAIL_MAX = 5000
FRONTEND_MODULE_MAX = 100
_recent_reports: dict[int | str, deque[float]] = defaultdict(deque)


class FrontendErrorRequest(BaseModel):
    summary: str
    detail: str | None = None
    module: str | None = None


def _allow_report(who: int | str, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    recent = _recent_reports[who]
    while recent and now - recent[0] > 3600:
        recent.popleft()
    if len(recent) >= FRONTEND_ERRORS_PER_HOUR:
        return False
    recent.append(now)
    return True


@router.post("/frontend-error")
async def report_frontend_error(
    data: FrontendErrorRequest,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, str]:
    """瀏覽器裡的程式錯誤自動回報。超過上限的直接丟掉，不報錯。"""
    if not _allow_report(user.get("user_id") or user.get("username") or user.get("guest_name") or "?"):
        return {"status": "dropped"}
    await write_log(
        level="ERROR",
        source="frontend",
        summary=(data.summary or "前端錯誤")[:FRONTEND_SUMMARY_MAX],
        detail=data.detail[:FRONTEND_DETAIL_MAX] if data.detail else None,
        module=data.module[:FRONTEND_MODULE_MAX] if data.module else None,
        user_id=user.get("user_id"),
        username=user.get("username"),
        maintenance_id=user.get("maintenance_id"),
    )
    return {"status": "ok"}


@router.get("/diagnostics")
async def get_diagnostics(
    user: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
    hours: int = Query(72, ge=1, le=336, description="往回看幾小時"),
    maintenance_id: str | None = Query(None, description="只看這個專案；不給 = 最近三個"),
) -> dict[str, Any]:
    """一段可以直接複製的純文字：現況、最近的撈取、合併後的錯誤，已去識別化。"""
    from app.services import diagnostics

    return await diagnostics.build_report(session, hours, maintenance_id)


def _item(log: SystemLog) -> dict[str, Any]:
    return {
        "id": log.id,
        "level": log.level,
        "source": log.source,
        "module": log.module,
        "summary": log.summary,
        "detail": log.detail,
        "username": log.username,
        "maintenance_id": log.maintenance_id,
        "request_path": log.request_path,
        "request_method": log.request_method,
        "status_code": log.status_code,
        "created_at": log.created_at.isoformat() if log.created_at else None,
    }


LOGIN_SUMMARY = "登入"
# 小助手「給開發者建議」寫進來的那幾筆
FEEDBACK_MODULE = "feedback"


@router.get("")
async def get_system_logs(
    user: Annotated[dict[str, Any], Depends(require_root)],
    session: AsyncSession = Depends(get_async_session),
    kind: str = Query(KIND_OPERATIONS),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    level: str | None = Query(None),
    username: str | None = Query(None),
    maintenance_id: str | None = Query(None),
    search: str | None = Query(None),
    days: int | None = Query(None, ge=1, le=366, description="只看最近幾天；不給 = 全部"),
    hide_logins: bool = Query(False, description="操作紀錄不列出成功的登入"),
    feedback_only: bool = Query(False, description="操作紀錄只列出給開發者的建議"),
) -> dict[str, Any]:
    """一頁日誌，加上「照同樣的條件」各等級有幾筆。"""
    if kind not in (KIND_OPERATIONS, KIND_SYSTEM):
        raise HTTPException(status_code=400, detail="kind 只能是 operations 或 system")
    of_kind = SystemLog.source == SOURCE_USER if kind == KIND_OPERATIONS else SystemLog.source != SOURCE_USER

    where = [of_kind]
    if kind == KIND_OPERATIONS and username:
        where.append(SystemLog.username == username)
    if maintenance_id:
        where.append(SystemLog.maintenance_id == maintenance_id)
    if kind == KIND_OPERATIONS and feedback_only:
        where.append(SystemLog.module == FEEDBACK_MODULE)
    if kind == KIND_OPERATIONS and hide_logins:
        where.append(SystemLog.summary != LOGIN_SUMMARY)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        where.append(or_(
            SystemLog.summary.like(pattern),
            SystemLog.detail.like(pattern),
            SystemLog.username.like(pattern),
        ))
    if days:
        where.append(SystemLog.created_at >= datetime.now(timezone.utc) - timedelta(days=days))

    # 等級的數字不受「等級」篩選影響，其他條件都算進去
    counted = await session.execute(
        select(SystemLog.level, func.count()).where(*where).group_by(SystemLog.level)
    )
    counts = {name: 0 for name in LEVELS}
    for name, count in counted.all():
        counts[name] = counts.get(name, 0) + count

    if kind == KIND_SYSTEM and level:
        where.append(SystemLog.level == level.upper())
    total = int(await session.scalar(select(func.count()).select_from(SystemLog).where(*where)) or 0)
    total_pages = (total + page_size - 1) // page_size
    page = min(page, max(total_pages, 1))
    rows = (await session.execute(
        select(SystemLog).where(*where)
        .order_by(SystemLog.created_at.desc(), SystemLog.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )).scalars().all()

    result: dict[str, Any] = {
        "kind": kind, "total": total, "page": page, "page_size": page_size,
        "total_pages": total_pages, "counts": counts, "items": [_item(row) for row in rows],
        "kept_days": (
            settings.log_retention_days_operations if kind == KIND_OPERATIONS
            else settings.log_retention_days_system
        ),
    }
    if kind == KIND_OPERATIONS:
        names = await session.execute(
            select(SystemLog.username).where(of_kind, SystemLog.username.is_not(None))
            .distinct().order_by(SystemLog.username).limit(MAX_USERS_LISTED)
        )
        result["users"] = list(names.scalars())
    return result
