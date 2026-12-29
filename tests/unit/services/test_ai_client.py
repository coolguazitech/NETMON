"""AI client: OpenAI-compatible chat completions, JSON out of free text."""
from __future__ import annotations

import json
import time

import httpx
import pytest
from pydantic import BaseModel

from app.core.config import AiConfig
from app.services.ai_client import AiClient, AiError, chat_url, extract_json


class Answer(BaseModel):
    verdict: str
    reason: str = ""


def reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def client(handler, **cfg) -> tuple[AiClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    config = AiConfig(
        base_url="http://ai.test/v1", model="m1",
        **{"min_interval_seconds": 0, **cfg},
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(wrapped))
    return AiClient(config, http=http), seen


def test_chat_url_accepts_base_or_full_endpoint():
    assert chat_url("http://ai.test/v1") == "http://ai.test/v1/chat/completions"
    assert chat_url("http://ai.test/v1/") == "http://ai.test/v1/chat/completions"
    assert chat_url("http://ai.test/x/chat/completions") == "http://ai.test/x/chat/completions"


@pytest.mark.parametrize(
    "text",
    [
        '{"verdict": "match"}',
        '```json\n{"verdict": "match"}\n```',
        '好的，以下是結果：\n{"verdict": "match"}\n希望有幫助 {不是 json}',
        '先說明 {這不是 json} 然後 {"verdict": "match"}',
    ],
)
def test_extract_json_from_chatty_replies(text: str):
    assert extract_json(text) == {"verdict": "match"}


def test_extract_json_rejects_text_without_json():
    with pytest.raises(ValueError):
        extract_json("我不確定")


async def test_disabled_without_base_url():
    ai = AiClient(AiConfig())
    assert not ai.enabled
    with pytest.raises(AiError):
        await ai.chat([{"role": "user", "content": "hi"}])


async def test_ask_sends_openai_format_and_parses_answer():
    ai, seen = client(lambda r: reply('```json\n{"verdict":"match","reason":"同版本"}\n```'),
                      api_key="k")
    answer = await ai.ask("sys", "question", Answer)

    assert answer == Answer(verdict="match", reason="同版本")
    request = seen[0]
    assert str(request.url) == "http://ai.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer k"
    body = json.loads(request.content)
    assert body["model"] == "m1"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    # JSON 模式不是每個相容服務都有，不能依賴它
    assert "response_format" not in body


async def test_no_authorization_header_without_key():
    ai, seen = client(lambda r: reply('{"verdict":"match"}'))
    await ai.ask("s", "u", Answer)
    assert "authorization" not in seen[0].headers


async def test_bad_reply_is_retried_once_with_the_error():
    replies = iter(["我覺得是符合的", '{"verdict":"match"}'])
    ai, seen = client(lambda r: reply(next(replies)))

    answer = await ai.ask("s", "u", Answer)

    assert answer.verdict == "match"
    assert len(seen) == 2
    second = json.loads(seen[1].content)["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user"]
    assert "JSON" in second[-1]["content"]


async def test_gives_up_after_retries():
    ai, seen = client(lambda r: reply("不是 json"))
    with pytest.raises(AiError):
        await ai.ask("s", "u", Answer)
    assert len(seen) == 2  # 1 + max_retries


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(503),
        lambda r: httpx.Response(200, json={"unexpected": True}),
        lambda r: httpx.Response(200, text="<html>"),
        lambda r: reply(""),
    ],
)
async def test_service_problems_become_ai_error(handler):
    ai, _ = client(handler)
    with pytest.raises(AiError):
        await ai.ask("s", "u", Answer)


async def test_connection_failure_becomes_ai_error():
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    ai, _ = client(boom)
    with pytest.raises(AiError):
        await ai.chat([{"role": "user", "content": "hi"}])


async def test_requests_are_spaced_out():
    import asyncio

    stamps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        stamps.append(time.monotonic())
        return reply('{"verdict":"match"}')

    ai, _ = client(handler, min_interval_seconds=0.05, max_concurrency=5)
    await asyncio.gather(*(ai.ask("s", "u", Answer) for _ in range(4)))

    gaps = [b - a for a, b in zip(stamps, stamps[1:], strict=False)]
    assert all(gap >= 0.045 for gap in gaps), gaps


# ── Router 只回文字、或說太頻繁 ─────────────────────────────────────


@pytest.mark.parametrize(
    ("response", "fmt"),
    [
        (lambda: httpx.Response(200, text='好的：{"verdict": "match"}'), "text"),
        (lambda: httpx.Response(200, text='```json\n{"verdict": "match"}\n```'), "text"),
        # 模型的 JSON 沒被包起來，直接就是回應
        (lambda: httpx.Response(200, json={"verdict": "match"}), "text"),
        (lambda: httpx.Response(200, json='{"verdict": "match"}'), "text"),
        (lambda: httpx.Response(200, json={"response": '{"verdict": "match"}'}), "json"),
        (lambda: reply('{"verdict": "match"}'), "chat"),
    ],
)
async def test_plain_text_replies_are_understood(response, fmt):
    ai, _ = client(lambda r: response())
    assert (await ai.ask("s", "u", Answer)).verdict == "match"
    assert ai.last_format == fmt


async def test_an_error_page_or_error_body_is_not_an_answer():
    from app.services.ai_client import AiUnavailable

    ai, _ = client(lambda r: httpx.Response(200, text="<html><body>login</body></html>"))
    with pytest.raises(AiError):
        await ai.chat([{"role": "user", "content": "hi"}])
    ai, _ = client(lambda r: httpx.Response(200, json={"error": {"message": "nope"}}))
    with pytest.raises(AiError):
        await ai.chat([{"role": "user", "content": "hi"}])
    ai, _ = client(lambda r: httpx.Response(401))
    with pytest.raises(AiUnavailable):
        await ai.chat([{"role": "user", "content": "hi"}])


async def test_too_many_requests_waits_and_tries_again(monkeypatch):
    from app.services import ai_client
    from app.services.ai_client import AiUnavailable

    waits: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(ai_client.asyncio, "sleep", fake_sleep)
    answers = iter([
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(429),
        reply('{"verdict": "match"}'),
    ])
    ai, seen = client(lambda r: next(answers))
    assert (await ai.ask("s", "u", Answer)).verdict == "match"
    assert len(seen) == 3 and waits == [7.0, 15.0]

    # 一直太頻繁：放棄，而且不會無限重送
    ai, seen = client(lambda r: httpx.Response(429, headers={"Retry-After": "9999"}))
    waits.clear()
    with pytest.raises(AiUnavailable):
        await ai.chat([{"role": "user", "content": "hi"}])
    assert len(seen) == 3 and waits == [60.0, 60.0]


async def test_request_says_not_to_stream():
    ai, seen = client(lambda r: reply("ok"))
    await ai.chat([{"role": "user", "content": "Hello"}])
    assert json.loads(seen[0].content)["stream"] is False


async def test_a_service_that_refuses_temperature_is_asked_again_without_it():
    def handler(request: httpx.Request) -> httpx.Response:
        if "temperature" in json.loads(request.content):
            return httpx.Response(400, json={"error": "temperature is not supported"})
        return reply("ok")

    ai, seen = client(handler)
    assert await ai.chat([{"role": "user", "content": "a"}]) == "ok"
    assert await ai.chat([{"role": "user", "content": "b"}]) == "ok"
    # 第一題問了兩次，之後就不再帶
    assert ["temperature" in json.loads(r.content) for r in seen] == [True, False, False]


async def test_a_rejected_request_keeps_temperature_for_next_time():
    ai, seen = client(lambda r: httpx.Response(400, json={"error": "too long"}))
    for _ in range(2):
        with pytest.raises(AiError):
            await ai.chat([{"role": "user", "content": "a"}])
    assert ["temperature" in json.loads(r.content) for r in seen] == [True, False, True, False]
