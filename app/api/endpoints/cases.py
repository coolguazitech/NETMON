"""
Client 備註 API。

舊的案件頁（指派、結案、變化時間線、匯出）已由 Client 快照頁取代
（app/api/endpoints/clients.py）；這裡只留下每個 Client 的備註。
路徑沿用 /cases/{歲修}/{case_id}/notes。
"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import get_async_session
from app.db.models import (
    Case,
)
from app.api.endpoints.auth import check_maintenance_access, get_current_user
from app.services.case_service import (
    CaseService,
)
from app.services.system_log import write_log


router = APIRouter(prefix="/cases", tags=["Cases"])

_svc = CaseService()


# ── Request / Response Models ──────────────────────────────────


NOTE_MAX = 5000


class CaseNoteCreateRequest(BaseModel):
    content: str = Field(max_length=NOTE_MAX)


class CaseNoteUpdateRequest(BaseModel):
    content: str = Field(max_length=NOTE_MAX)


# ── Endpoints ──────────────────────────────────────────────────


@router.get("/{maintenance_id}/{case_id}/notes")
async def list_notes(
    maintenance_id: str,
    case_id: int,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """列出案件筆記。"""
    check_maintenance_access(user, maintenance_id)
    from app.db.models import CaseNote

    # 驗證案件存在
    case_stmt = select(Case).where(
        Case.id == case_id,
        Case.maintenance_id == maintenance_id,
    )
    case = (await session.execute(case_stmt)).scalar_one_or_none()
    if not case:
        raise HTTPException(status_code=404, detail="找不到指定的案件")

    notes_stmt = (
        select(CaseNote)
        .where(CaseNote.case_id == case_id)
        .order_by(CaseNote.created_at.desc())
    )
    result = await session.execute(notes_stmt)
    notes = [
        {
            "id": n.id,
            "author": n.author,
            "content": n.content,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        }
        for n in result.scalars().all()
    ]

    return {"success": True, "notes": notes}


@router.post("/{maintenance_id}/{case_id}/notes")
async def add_note(
    maintenance_id: str,
    case_id: int,
    data: CaseNoteCreateRequest,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """新增案件筆記（看得到這場歲修的使用者皆可新增，作為討論區）。"""
    check_maintenance_access(user, maintenance_id)
    if not data.content or not data.content.strip():
        raise HTTPException(status_code=400, detail="筆記內容不可為空")

    result = await _svc.add_note(
        case_id=case_id,
        maintenance_id=maintenance_id,
        author=user.get("display_name", ""),
        author_id=user.get("user_id"),
        user_role=user.get("role", ""),
        content=data.content,
        session=session,
    )

    if result is None:
        raise HTTPException(status_code=404, detail="找不到指定的案件")

    if "error" in result:
        raise HTTPException(status_code=403, detail=result["error"])

    await write_log(
        level="INFO",
        source="user", username=user.get("username"), user_id=user.get("user_id"),
        summary=f"新增案件 #{case_id} 筆記",
        module="cases",
        maintenance_id=maintenance_id,
    )

    return {"success": True, "note": result}


@router.put("/{maintenance_id}/{case_id}/notes/{note_id}")
async def update_note(
    maintenance_id: str,
    case_id: int,
    note_id: int,
    data: CaseNoteUpdateRequest,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """修改案件筆記（只有原作者可修改）。"""
    check_maintenance_access(user, maintenance_id)
    if not data.content or not data.content.strip():
        raise HTTPException(status_code=400, detail="筆記內容不可為空")

    result = await _svc.update_note(
        note_id=note_id,
        case_id=case_id,
        user_display_name=user.get("display_name", ""),
        maintenance_id=maintenance_id,
        user_id=user.get("user_id"),
        user_role=user.get("role", ""),
        content=data.content,
        session=session,
    )

    if result is None:
        raise HTTPException(status_code=404, detail="找不到指定的筆記")

    if "error" in result:
        raise HTTPException(status_code=403, detail=result["error"])

    await write_log(
        level="INFO",
        source="user", username=user.get("username"), user_id=user.get("user_id"),
        summary=f"更新案件 #{case_id} 筆記",
        module="cases",
        maintenance_id=maintenance_id,
    )

    return {"success": True, "note": result}


@router.delete("/{maintenance_id}/{case_id}/notes/{note_id}")
async def delete_note(
    maintenance_id: str,
    case_id: int,
    note_id: int,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """刪除案件筆記（只有原作者可刪除）。"""
    check_maintenance_access(user, maintenance_id)
    result = await _svc.delete_note(
        note_id=note_id,
        case_id=case_id,
        user_display_name=user.get("display_name", ""),
        maintenance_id=maintenance_id,
        user_id=user.get("user_id"),
        user_role=user.get("role", ""),
        session=session,
    )

    if result is None:
        raise HTTPException(status_code=404, detail="找不到指定的筆記")

    if "error" in result:
        raise HTTPException(status_code=403, detail=result["error"])

    await write_log(
        level="WARNING",
        source="user", username=user.get("username"), user_id=user.get("user_id"),
        summary=f"刪除案件 #{case_id} 筆記",
        module="cases",
        maintenance_id=maintenance_id,
    )

    return {"success": True}


# ── helpers ──────────────────────────────────────────────────
