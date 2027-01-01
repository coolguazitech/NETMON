"""同一份計算大家共用：同時只算一次、幾秒內直接給、有人改了就作廢。"""
from __future__ import annotations

import asyncio

import pytest

from app.core import shared as module
from app.core.shared import forget, shared


@pytest.fixture(autouse=True)
def clean():
    forget()
    yield
    forget()


def counter(delay: float = 0.0, fail: int = 0):
    calls = []

    async def compute() -> int:
        calls.append(1)
        nth = len(calls)
        if delay:
            await asyncio.sleep(delay)
        if nth <= fail:
            raise RuntimeError("壞了")
        return nth

    return calls, compute


async def test_people_asking_at_the_same_time_share_one_computation():
    calls, compute = counter(delay=0.05)

    results = await asyncio.gather(*(shared("k", 0, compute) for _ in range(20)))

    assert results == [1] * 20 and len(calls) == 1


async def test_a_result_is_reused_for_a_few_seconds_then_computed_again(monkeypatch):
    calls, compute = counter()
    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])

    assert await shared("k", 5, compute) == 1
    now[0] += 4
    assert await shared("k", 5, compute) == 1
    now[0] += 2
    assert await shared("k", 5, compute) == 2


async def test_zero_seconds_keeps_nothing():
    calls, compute = counter()

    assert [await shared("k", 0, compute), await shared("k", 0, compute)] == [1, 2]


async def test_different_keys_do_not_share():
    calls, compute = counter()

    assert [await shared("a", 5, compute), await shared("b", 5, compute)] == [1, 2]


async def test_a_change_throws_away_what_was_computed():
    calls, compute = counter()

    assert await shared("k", 60, compute) == 1
    forget()
    assert await shared("k", 60, compute) == 2


async def test_a_change_in_one_project_leaves_the_others_alone():
    calls, compute = counter()

    assert await shared(("page", "A"), 60, compute) == 1
    assert await shared(("page", "B"), 60, compute) == 2
    forget("A")
    assert await shared(("page", "A"), 60, compute) == 3
    assert await shared(("page", "B"), 60, compute) == 2
    forget()
    assert await shared(("page", "B"), 60, compute) == 4


async def test_a_result_computed_across_a_change_is_not_kept_or_handed_to_later_askers():
    calls, compute = counter(delay=0.05)

    first = asyncio.create_task(shared("k", 60, compute))
    await asyncio.sleep(0.01)
    forget()                                   # 有人改了資料
    second = await shared("k", 60, compute)    # 改完之後才來的人：不能拿改之前算的

    assert (await first, second) == (1, 2)
    assert await shared("k", 60, compute) == 2


async def test_a_failure_is_not_shared_and_the_waiters_compute_their_own():
    calls, compute = counter(delay=0.02, fail=1)

    results = await asyncio.gather(*(shared("k", 5, compute) for _ in range(3)), return_exceptions=True)

    assert isinstance(results[0], RuntimeError)
    assert results[1:] == [2, 2] and len(calls) == 2


async def test_the_first_asker_leaving_does_not_strand_the_others():
    calls, compute = counter(delay=0.05)

    first = asyncio.create_task(shared("k", 5, compute))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(shared("k", 5, compute))
    await asyncio.sleep(0.01)
    first.cancel()

    assert await second == 2


async def test_a_write_request_forgets_and_a_read_does_not():
    calls, compute = counter()
    done = []

    async def app(scope, receive, send):
        done.append(scope["method"])

    wrapped = module.ForgetOnWrite(app)
    assert await shared("k", 60, compute) == 1
    await wrapped({"type": "http", "method": "GET"}, None, None)
    assert await shared("k", 60, compute) == 1
    await wrapped({"type": "http", "method": "PUT"}, None, None)
    assert await shared("k", 60, compute) == 2
    assert done == ["GET", "PUT"]
