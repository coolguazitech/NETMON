"""AI 的連線設定 — 介面上存的值優先，沒存過就用 .env。

存在資料庫的只有連線相關的幾項（網址、金鑰、模型、節流、打包大小）；
其餘（逾時、重問次數…）一律照 .env。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AiConfig, settings
from app.db.models import SystemSetting

NAME = "ai"
FIELDS = (
    "base_url", "api_key", "model",
    "max_concurrency", "min_interval_seconds",
    "parse_batch_size", "parse_batch_chars",
)
LIMITS: dict[str, tuple[float, float]] = {
    "max_concurrency": (1, 10),
    "min_interval_seconds": (0, 600),
    "parse_batch_size": (1, 50),
    "parse_batch_chars": (1000, 200000),
}

_saved: dict[str, Any] | None = None


def effective() -> AiConfig:
    if not _saved:
        return settings.ai
    return settings.ai.model_copy(update=_saved)


def from_ui() -> bool:
    return bool(_saved)


def problem(values: dict[str, Any]) -> str | None:
    """設定有問題時回傳說明，沒問題回 None。"""
    url = str(values.get("base_url") or "").strip()
    if url:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return "網址要以 http:// 或 https:// 開頭"
        if len(url) > 500:
            return "網址太長"
    if len(str(values.get("model") or "")) > 100:
        return "模型名稱太長"
    if len(str(values.get("api_key") or "")) > 500:
        return "金鑰太長"
    for field, (low, high) in LIMITS.items():
        value = values.get(field)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not low <= value <= high:
            return f"{field} 要在 {low:g} 到 {high:g} 之間"
    return None


def merged(changes: dict[str, Any]) -> dict[str, Any]:
    """目前生效的值套上這次要改的；沒給（None）的維持原樣。"""
    current = effective()
    values = {f: getattr(current, f) for f in FIELDS}
    for field in FIELDS:
        if changes.get(field) is not None:
            values[field] = changes[field]
    values["base_url"] = str(values["base_url"]).strip()
    values["api_key"] = str(values["api_key"]).strip()
    values["model"] = str(values["model"]).strip() or "default"
    for field in ("max_concurrency", "parse_batch_size", "parse_batch_chars"):
        if isinstance(values[field], float) and values[field].is_integer():
            values[field] = int(values[field])
    return values


def _apply(values: dict[str, Any] | None) -> None:
    global _saved
    from app.services.ai_client import reset_ai_client

    _saved = {f: values[f] for f in FIELDS if f in values} if values else None
    reset_ai_client()


async def load(session: AsyncSession) -> None:
    row = await session.get(SystemSetting, NAME)
    _apply(row.value if row is not None else None)


async def save(session: AsyncSession, values: dict[str, Any], username: str | None) -> None:
    row = await session.get(SystemSetting, NAME)
    stored = {f: values[f] for f in FIELDS}
    if row is None:
        session.add(SystemSetting(name=NAME, value=stored, updated_by=username))
    else:
        row.value, row.updated_by = stored, username
    await session.flush()
    _apply(stored)


async def clear(session: AsyncSession) -> None:
    """丟掉介面上存的值，回到 .env。"""
    row = await session.get(SystemSetting, NAME)
    if row is not None:
        await session.delete(row)
        await session.flush()
    _apply(None)
