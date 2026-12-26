"""模擬模式（SNMP_MOCK=true）的情境切換：歲修前 / 歲修後。

只在模擬模式有作用；正式環境這裡永遠回「沒有啟用」，也不能切換。
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import get_current_user, require_root
from app.core.config import settings
from app.core.enums import UserRole
from app.db.base import get_async_session
from app.db.models import SystemSetting
from app.services.system_log import audit
from app.snmp import mock_data

router = APIRouter(prefix="/settings/mock", tags=["Settings"])

NAME = "mock"
LABELS = {"before": "歲修前", "after": "歲修後"}


class PhaseIn(BaseModel):
    phase: str


def _view(user: dict[str, Any]) -> dict[str, Any]:
    enabled = bool(settings.snmp_mock)
    return {
        "enabled": enabled,
        "phase": mock_data.mock_phase() if enabled else None,
        "can_switch": enabled and user.get("role") == UserRole.ROOT.value,
    }


async def load(session: AsyncSession) -> None:
    row = await session.get(SystemSetting, NAME)
    phase = (row.value or {}).get("phase") if row is not None else None
    if phase in mock_data.PHASES:
        mock_data.set_mock_phase(phase)


@router.get("")
async def get_mock_phase(
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, Any]:
    return _view(user)


@router.put("")
async def set_mock_phase(
    data: PhaseIn,
    user: Annotated[dict[str, Any], Depends(require_root)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, Any]:
    if not settings.snmp_mock:
        raise HTTPException(status_code=400, detail="現在不是模擬模式，沒有情境可以切換")
    if data.phase not in mock_data.PHASES:
        raise HTTPException(status_code=400, detail="只能切到歲修前或歲修後")
    row = await session.get(SystemSetting, NAME)
    if row is None:
        session.add(SystemSetting(name=NAME, value={"phase": data.phase}, updated_by=user.get("username")))
    else:
        row.value, row.updated_by = {"phase": data.phase}, user.get("username")
    await session.commit()
    mock_data.set_mock_phase(data.phase)
    await audit(user, f"模擬資料切到「{LABELS[data.phase]}」", module="settings")
    return _view(user)
