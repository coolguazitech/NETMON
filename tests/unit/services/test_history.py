"""Acceptance history: one row of counts per tick, read back as a trend."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db.models import AcceptanceHistory
from app.services import history

from .test_acceptance import MID, add_device, db  # noqa: F401

pytest.importorskip("aiosqlite")


async def test_each_tick_stores_the_counts_and_they_come_back_oldest_first(db, monkeypatch):
    @asynccontextmanager
    async def context():
        async with db() as s:
            yield s

    monkeypatch.setattr(history, "get_session_context", context)
    async with db() as s:
        await add_device(s, "sw-1", "10.0.9.1")
        await s.commit()

    start = history._now()
    monkeypatch.setattr(history, "_now", lambda: start - timedelta(hours=3))
    await history.record(MID)
    monkeypatch.setattr(history, "_now", lambda: start)
    await history.record(MID)
    await history.record("OTHER")

    async with db() as s:
        everything = await history.points(s, MID, 0)
        recent = await history.points(s, MID, 1)
        rows = (await s.execute(select(AcceptanceHistory))).scalars().all()

    assert len(rows) == 3 and len(everything) == 2 and len(recent) == 1
    assert everything[0]["at"] < everything[1]["at"] == recent[0]["at"]
    # 沒有客戶端時通過率是「沒有」，不是 0
    assert recent[0]["client_total"] == 0 and recent[0]["client_rate"] is None
    assert recent[0]["device_total"] >= 0


async def test_old_rows_are_dropped_and_long_ranges_are_thinned(db, monkeypatch):
    @asynccontextmanager
    async def context():
        async with db() as s:
            yield s

    monkeypatch.setattr(history, "get_session_context", context)
    now = history._now()
    async with db() as s:
        s.add(AcceptanceHistory(
            maintenance_id=MID, recorded_at=now - timedelta(days=history.KEEP_DAYS + 1),
        ))
        for minute in range(300):
            s.add(AcceptanceHistory(
                maintenance_id=MID, recorded_at=now - timedelta(minutes=300 - minute),
                device_total=10, device_pass=minute % 11,
            ))
        await s.commit()
    await history.record(MID)

    async with db() as s:
        found = await history.points(s, MID, 0)
        total = len((await s.execute(select(AcceptanceHistory))).scalars().all())

    assert total == 301  # 太舊的那一筆清掉了
    assert len(found) == history.MAX_POINTS
    assert found[-1]["at"] >= (now - timedelta(seconds=5)).isoformat(timespec="seconds")
    assert found[5]["device_rate"] is not None
