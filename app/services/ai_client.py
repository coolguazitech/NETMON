"""AI 服務的連線層 — OpenAI 相容的 chat completions。

回應可以是標準的 chat completions JSON，也可以直接是一段純文字（有些閘道只回文字）。

這一層只負責三件事，上層功能（版本判定、解析備援…）都靠它：

1. 送出請求並節流：同時最多 N 個、兩個請求之間至少隔一段時間；
   服務說「太頻繁」（HTTP 429）時等一下再送。
2. 把回覆變成結構化資料：不依賴服務端的 JSON 模式，從文字裡取出 JSON，
   用 Pydantic 驗證，不合格就帶著錯誤訊息再問一次。
3. 失敗時丟出 AiError，讓呼叫端退回規則判定 — AI 掛掉系統照常運作。

連線設定來自介面上存的值，沒存過就用 .env（見 app/services/ai_settings.py）。
沒有網址時 `enabled` 為 False，呼叫端應該先檢查。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import AiConfig

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

CONNECT_TIMEOUT = 5.0
# 服務說太頻繁時：最多再送幾次、沒說要等多久時各等幾秒、最久願意等多久
BUSY_RETRIES = 2
BUSY_WAITS = (5.0, 15.0)
BUSY_MAX_WAIT = 60.0
# 回應不是標準格式時，從這些欄位找文字
TEXT_KEYS = ("content", "text", "response", "answer", "output")


class AiError(Exception):
    """AI 沒有給出可用的答案（未設定、連不上、回覆不合格）。"""


class AiUnavailable(AiError):
    """服務本身有問題（未設定、連不上、HTTP 錯誤）— 換個問法再問也沒用。"""


def reply_text(response: httpx.Response) -> tuple[str, str]:
    """從回應取出模型的文字，回傳（文字, 格式）。

    格式："chat" = 標準 chat completions；"json" = 其他 JSON 包著文字；"text" = 純文字。
    """
    body = response.text
    try:
        data = response.json()
    except ValueError:
        data = None
    else:
        if isinstance(data, dict):
            try:
                content = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                content = None
            if isinstance(content, str):
                return content, "chat"
            for key in TEXT_KEYS:
                value = data.get(key)
                if isinstance(value, dict):
                    value = value.get("content")
                if isinstance(value, str) and value.strip():
                    return value, "json"
            # 回應本身就是答案（模型的 JSON 沒有被包起來）
            if "choices" not in data and "error" not in data:
                return body, "text"
            raise ValueError("unknown shape")
        if isinstance(data, str):
            return data, "text"
        if isinstance(data, list):
            return body, "text"
    stripped = body.lstrip()
    if stripped[:1] == "<":  # 閘道的錯誤頁，不是模型的回覆
        raise ValueError("html")
    return body, "text"


def _busy_wait(response: httpx.Response, attempt: int) -> float:
    try:
        asked = float(response.headers.get("retry-after", ""))
    except ValueError:
        asked = BUSY_WAITS[min(attempt, len(BUSY_WAITS) - 1)]
    return max(0.0, min(asked, BUSY_MAX_WAIT))


def chat_url(base_url: str) -> str:
    """base_url 可以是 `.../v1`，也可以已經是完整的 `.../chat/completions`。"""
    url = base_url.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def extract_json(text: str) -> Any:
    """從模型的回覆裡取出 JSON。

    模型常把 JSON 包在 ```json 區塊裡，或在前後加說明文字，
    所以取第一個 `{` 或 `[` 到與它配對的結尾。
    """
    decoder = json.JSONDecoder()
    for start, ch in enumerate(text):
        if ch in "{[":
            try:
                value, _ = decoder.raw_decode(text, start)
            except json.JSONDecodeError:
                continue
            return value
    raise ValueError("回覆裡找不到 JSON")


class AiClient:
    def __init__(self, cfg: AiConfig, http: httpx.AsyncClient | None = None) -> None:
        self._cfg = cfg
        self._http = http
        self._slots = asyncio.Semaphore(max(1, cfg.max_concurrency))
        self._pace = asyncio.Lock()
        self._last_request = 0.0
        # 最近一次成功的回應是哪種格式（測試連線時顯示）
        self.last_format = ""
        # 有些閘道不收 temperature：被拒絕過一次之後就不再帶
        self._send_temperature = True

    @property
    def enabled(self) -> bool:
        return self._cfg.enabled

    @property
    def config(self) -> AiConfig:
        return self._cfg

    @property
    def model(self) -> str:
        return self._cfg.model

    async def _wait_turn(self) -> None:
        """兩個請求的送出時間至少隔 min_interval_seconds。"""
        async with self._pace:
            wait = self._last_request + self._cfg.min_interval_seconds - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request = time.monotonic()

    async def chat(self, messages: list[dict[str, str]]) -> str:
        """送出一次對話，回傳模型的文字回覆。"""
        if not self.enabled:
            raise AiUnavailable("AI 服務未設定")

        headers = {"Content-Type": "application/json"}
        if self._cfg.api_key:
            headers["Authorization"] = f"Bearer {self._cfg.api_key}"
        payload: dict[str, Any] = {"model": self._cfg.model, "stream": False, "messages": messages}
        if self._send_temperature:
            payload["temperature"] = 0

        async with self._slots:
            for attempt in range(BUSY_RETRIES + 1):
                await self._wait_turn()
                try:
                    response = await self._post(payload, headers)
                except (httpx.HTTPError, httpx.InvalidURL) as e:
                    raise AiUnavailable(f"連不上 AI 服務：{type(e).__name__}") from e
                if response.status_code in (400, 422) and "temperature" in payload:
                    del payload["temperature"]
                    await self._wait_turn()
                    try:
                        response = await self._post(payload, headers)
                    except (httpx.HTTPError, httpx.InvalidURL) as e:
                        raise AiUnavailable(f"連不上 AI 服務：{type(e).__name__}") from e
                    if response.status_code < 400:
                        self._send_temperature = False
                if response.status_code == 429 and attempt < BUSY_RETRIES:
                    wait = _busy_wait(response, attempt)
                    logger.warning("AI service is busy (429); waiting %.0fs", wait)
                    await asyncio.sleep(wait)
                    continue
                break
            if response.status_code == 429:
                raise AiUnavailable("AI 服務說請求太頻繁（HTTP 429），等過之後還是一樣")
            if response.status_code >= 400:
                raise AiUnavailable(f"AI 服務回應 HTTP {response.status_code}")
            try:
                content, self.last_format = reply_text(response)
            except ValueError as e:
                raise AiError("看不懂 AI 服務的回應（不是 chat completions，也不是純文字）") from e

        if not content.strip():
            raise AiError("AI 服務回了空的內容")
        return content

    async def _post(self, payload: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
        url = chat_url(self._cfg.base_url)
        if self._http is not None:
            return await self._http.post(url, json=payload, headers=headers)
        timeout = httpx.Timeout(self._cfg.timeout, connect=CONNECT_TIMEOUT)
        async with httpx.AsyncClient(timeout=timeout, verify=self._cfg.verify_tls) as http:
            return await http.post(url, json=payload, headers=headers)

    async def ask(self, system: str, user: str, schema: type[T]) -> T:
        """問一題，拿回符合 schema 的答案。

        回覆不是合格 JSON、或欄位不符時，把錯誤告訴模型再問一次
        （最多 max_retries 次）。
        """
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        last_error = ""
        for _attempt in range(self._cfg.max_retries + 1):
            reply = await self.chat(messages)
            try:
                return schema.model_validate(extract_json(reply))
            except (ValueError, ValidationError) as e:
                last_error = str(e)
                logger.warning("AI reply rejected: %s", last_error[:200])
                messages = [
                    *messages[:2],
                    {"role": "assistant", "content": reply},
                    {
                        "role": "user",
                        "content": (
                            "你的回覆無法使用：" + last_error[:500]
                            + "\n請只回一個符合要求的 JSON，不要加任何其他文字。"
                        ),
                    },
                ]
        raise AiError(f"AI 的回覆不符合格式：{last_error[:200]}")


_client: AiClient | None = None


def get_ai_client() -> AiClient:
    global _client
    if _client is None:
        from app.services import ai_settings

        _client = AiClient(ai_settings.effective())
    return _client


def reset_ai_client() -> None:
    """連線設定改了：下一次取用時照新的設定建立。"""
    global _client
    _client = None
