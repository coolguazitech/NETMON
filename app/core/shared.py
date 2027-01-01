"""同一份計算大家共用。

好幾個人同時看同一個專案的同一頁時，每個請求都從資料庫把整個專案重算一次，
算的時候又佔著唯一的一條事件迴圈，人一多整個系統就跟著慢。

- 同一時間只算一次：第二個人來的時候第一個人的還沒算完，就等那一份。
- 算好的結果留幾秒（PAGE_SHARE_SECONDS），這幾秒內來的人直接拿。
- 有人改了東西（任何不是讀取的請求）就全部作廢，改完馬上看到新的。
- 背景工作更新了某個專案的資料（Ping、拼裝、撈完一輪）就作廢那個專案的。

key 是 (哪一種計算, 專案, 其他條件…)。

拿到的結果是大家共用的同一份，不能改它的內容。
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Hashable
from typing import Any, TypeVar

T = TypeVar("T")

_all = 0
_scoped: dict[Hashable, int] = {}
_results: dict[Hashable, tuple[float, Any]] = {}
_flights: dict[tuple[Hashable, tuple[int, int]], asyncio.Future[Any]] = {}
_MAX_KEPT = 500


class _OwnerGone(Exception):
    """正在算的那個人失敗或離開了：等的人自己重算。"""


def _scope(key: Hashable) -> Hashable:
    return key[1] if isinstance(key, tuple) and len(key) > 1 else None


def _generation(key: Hashable) -> tuple[int, int]:
    return _all, _scoped.get(_scope(key), 0)


def forget(scope: Hashable = None) -> None:
    """資料被改了：算好的作廢，正在算的也不再給後面的人用。scope 有給就只作廢那個專案的。"""
    global _all
    if scope is None:
        _all += 1
        _scoped.clear()
        _results.clear()
        return
    _scoped[scope] = _scoped.get(scope, 0) + 1
    for key in [k for k in _results if _scope(k) == scope]:
        del _results[key]


async def shared(key: Hashable, seconds: float, compute: Callable[[], Awaitable[T]]) -> T:
    """回傳 compute() 的結果；幾秒內算過、或別人正在算，就用那一份。"""
    while True:
        generation = _generation(key)
        kept = _results.get(key)
        if kept is not None and kept[0] > time.monotonic():
            return kept[1]  # type: ignore[no-any-return]
        flight = _flights.get((key, generation))
        if flight is None:
            break
        try:
            return await asyncio.shield(flight)  # type: ignore[no-any-return]
        except _OwnerGone:
            continue

    mine: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    _flights[(key, generation)] = mine
    try:
        value = await compute()
    except BaseException:
        mine.set_exception(_OwnerGone())
        mine.exception()      # 沒有人在等的時候不要留下「例外沒人接」的警告
        raise
    finally:
        _flights.pop((key, generation), None)
    if seconds > 0 and generation == _generation(key):
        if len(_results) >= _MAX_KEPT:
            now = time.monotonic()
            for old in [k for k, (until, _) in _results.items() if until <= now]:
                del _results[old]
            if len(_results) >= _MAX_KEPT:
                _results.clear()
        _results[key] = (time.monotonic() + seconds, value)
    mine.set_result(value)
    return value


class ForgetOnWrite:
    """任何會改資料的請求結束後，把共用的結果作廢。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        try:
            await self.app(scope, receive, send)
        finally:
            forget()
