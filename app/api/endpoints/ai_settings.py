"""AI 連線設定（只有管理員）。

金鑰只進不出：讀取時只回「有沒有設定」，不回內容。
"""
from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import require_root
from app.db.base import get_async_session
from app.services import ai_parse, ai_settings
from app.services.ai_client import AiClient, AiError
from app.services.system_log import audit

router = APIRouter(prefix="/settings/ai", tags=["Settings"])

TEST_QUESTION = '這是連線測試。請只回這個 JSON，不要加其他文字：{"ok": true}'
FORMATS = {
    "chat": "標準格式（chat completions）",
    "json": "JSON 包著文字",
    "text": "純文字",
}


class AiSettingsIn(BaseModel):
    """沒給的欄位維持原樣；api_key 給空字串表示清掉。"""

    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    max_concurrency: int | None = None
    min_interval_seconds: float | None = None
    parse_batch_size: int | None = None
    parse_batch_chars: int | None = None


def _view() -> dict[str, Any]:
    cfg = ai_settings.effective()
    return {
        "base_url": cfg.base_url,
        "has_api_key": bool(cfg.api_key),
        "model": cfg.model,
        "max_concurrency": cfg.max_concurrency,
        "min_interval_seconds": cfg.min_interval_seconds,
        "parse_batch_size": cfg.parse_batch_size,
        "parse_batch_chars": cfg.parse_batch_chars,
        "enabled": cfg.enabled,
        # ui = 介面上存的；env = 還沒存過，用的是 .env
        "source": "ui" if ai_settings.from_ui() else "env",
        "limits": ai_settings.LIMITS,
    }


def _checked(data: AiSettingsIn) -> dict[str, Any]:
    values = ai_settings.merged(data.model_dump())
    problem = ai_settings.problem(values)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    return values


@router.get("")
async def get_ai_settings(
    _user: Annotated[dict[str, Any], Depends(require_root)],
) -> dict[str, Any]:
    return _view()


@router.put("")
async def save_ai_settings(
    data: AiSettingsIn,
    user: Annotated[dict[str, Any], Depends(require_root)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, Any]:
    values = _checked(data)
    await ai_settings.save(session, values, user.get("username"))
    await session.commit()
    # 網址與金鑰不寫進紀錄
    state = "已啟用" if values["base_url"] else "已停用"
    await audit(user, f"更新 AI 連線設定（{state}，模型 {values['model']}）", module="settings")
    ai_parse.ensure_running()
    return _view()


@router.delete("")
async def reset_ai_settings(
    user: Annotated[dict[str, Any], Depends(require_root)],
    session: Annotated[AsyncSession, Depends(get_async_session)],
) -> dict[str, Any]:
    """丟掉介面上存的設定，回到 .env。"""
    await ai_settings.clear(session)
    await session.commit()
    await audit(user, "AI 連線設定改回 .env 的預設", module="settings")
    return _view()


@router.post("/test")
async def test_ai_settings(
    data: AiSettingsIn,
    _user: Annotated[dict[str, Any], Depends(require_root)],
) -> dict[str, Any]:
    """用畫面上填的值（還沒存也可以）實際問 AI 一句話。不會改動任何設定。"""
    values = _checked(data)
    if not values["base_url"]:
        raise HTTPException(status_code=400, detail="請先填網址")
    current = ai_settings.effective()
    if not (data.api_key or "").strip() and values["base_url"] != current.base_url.strip():
        # 換了網址又沒重新填金鑰：存著的金鑰不送到新的網址（否則等於可以把它讀出來）
        values["api_key"] = ""
    cfg = current.model_copy(
        update={**values, "min_interval_seconds": 0, "timeout": 30.0},
    )
    ai = AiClient(cfg)
    started = time.monotonic()
    try:
        reply = await ai.chat([{"role": "user", "content": TEST_QUESTION}])
    except AiError as e:
        return {"ok": False, "seconds": round(time.monotonic() - started, 1), "error": str(e)}
    return {
        "ok": True,
        "seconds": round(time.monotonic() - started, 1),
        "format": FORMATS.get(ai.last_format, ai.last_format),
        "reply": reply.strip()[:200],
    }
