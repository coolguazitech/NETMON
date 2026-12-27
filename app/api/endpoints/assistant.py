"""小助手：要注意的事項、AI 重點整理、問答。"""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import check_maintenance_access, get_current_user
from app.db.base import get_async_session
from app.services import assistant
from app.services.ai_client import AiError, get_ai_client
from app.services.system_log import write_log

router = APIRouter(prefix="/assistant")

# 問 AI 很慢也要錢：每個人每分鐘最多問這麼多次
ASKS_PER_MINUTE = 10
_asked: dict[str, deque[float]] = defaultdict(deque)


def _throttle(user: dict[str, Any]) -> None:
    now = time.monotonic()
    mine = _asked[str(user.get("username") or "")]
    while mine and now - mine[0] > 60:
        mine.popleft()
    if len(mine) >= ASKS_PER_MINUTE:
        raise HTTPException(status_code=429, detail="問得太快了，等一下再問。")
    mine.append(now)


FEEDBACK_MAX = 1000
FEEDBACK_PER_MINUTE = 3
_suggested: dict[str, deque[float]] = defaultdict(deque)


class FeedbackIn(BaseModel):
    text: str = Field(min_length=1, max_length=FEEDBACK_MAX)
    maintenance_id: str | None = Field(default=None, max_length=100)
    page: str | None = Field(default=None, max_length=100)


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(max_length=2000)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=assistant.MAX_QUESTION)
    history: list[Turn] = Field(default_factory=list, max_length=20)


@router.post("/feedback")
async def post_feedback(
    body: FeedbackIn,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
) -> dict[str, str]:
    """使用者給開發者的建議：誰都可以寫（訪客也是），root 在「日誌」看。"""
    text = body.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="建議不能是空的")
    who = str(user.get("username") or user.get("display_name") or "訪客")
    now = time.monotonic()
    mine = _suggested[who]
    while mine and now - mine[0] > 60:
        mine.popleft()
    if len(mine) >= FEEDBACK_PER_MINUTE:
        raise HTTPException(status_code=429, detail="寫得太快了，等一下再送。")
    mine.append(now)
    first = text.splitlines()[0][:80]
    await write_log(
        level="INFO", source="user", module="feedback",
        summary=f"給開發者的建議：{first}",
        detail=text + (f"\n\n（頁面 {body.page}）" if body.page else ""),
        username=who, user_id=user.get("user_id"),
        maintenance_id=body.maintenance_id,
    )
    return {"status": "ok"}


@router.get("/{maintenance_id}")
async def get_alerts(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
    fresh: bool = False,
) -> dict[str, Any]:
    """目前要人注意的事項（規則算的，不靠 AI）。"""
    check_maintenance_access(user, maintenance_id)
    return await assistant.overview(session, maintenance_id, fresh=fresh)


@router.post("/{maintenance_id}/brief")
async def post_brief(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, str]:
    """請 AI 把要注意的事項濃縮成兩三句。"""
    check_maintenance_access(user, maintenance_id)
    _throttle(user)
    try:
        return {"text": await assistant.brief(session, maintenance_id, get_ai_client())}
    except AiError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@router.post("/{maintenance_id}/ask")
async def post_ask(
    maintenance_id: str,
    body: AskIn,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, str]:
    """問小助手：系統怎麼用、現在該先看什麼。"""
    check_maintenance_access(user, maintenance_id)
    _throttle(user)
    try:
        text = await assistant.ask(
            session, maintenance_id, get_ai_client(),
            body.question, [t.model_dump() for t in body.history],
        )
    except AiError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return {"text": text}
