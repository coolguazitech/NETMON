"""Version check: one standard per model, judged by rule, AI, or a human."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.enums import TenantGroup
from app.db.models import (
    CollectionBatch,
    Device,
    Judgement,
    LatestCollectionBatch,
    VersionRecord,
)
from app.services import version_check as vc
from app.services.ai_client import AiError

from ._db import make_database, session_context

pytest.importorskip("aiosqlite")

MID = "M1"
NOW = datetime(2026, 12, 17, 8, 0, 0)


class FakeAi:
    """Answers by looking the reported version up; records every question."""

    enabled = True
    model = "fake"

    def __init__(self, answers: dict[str, str] | None = None, fail: bool = False) -> None:
        self.answers = answers or {}
        self.fail = fail
        self.questions: list[str] = []
        self.requests = 0
        self.skip: set[str] = set()
        self.unsure: set[str] = set()   # 這幾題 AI 自己說沒把握

    async def ask(self, system: str, user: str, schema):
        self.requests += 1
        asked = user.split("\n\n")
        self.questions.extend(asked)
        if self.fail:
            raise AiError("down")
        answers = []
        for n, one in enumerate(asked, 1):
            reported = one.rsplit("設備回報的版本：", 1)[-1]
            if any(skip in reported for skip in self.skip):
                continue
            verdict = next((v for k, v in self.answers.items() if k in reported), "uncertain")
            answers.append({
                "id": n, "verdict": verdict, "reason": f"AI 說 {verdict}",
                "sure": not any(u in reported for u in self.unsure),
            })
        return schema(answers=answers)


@pytest.fixture
async def db(tmp_path: Path):
    engine, factory = await make_database(tmp_path)
    yield factory
    await engine.dispose()


@pytest.fixture(autouse=True)
def clear_cooldown():
    vc._cooldown.clear()
    yield
    vc._cooldown.clear()


async def add_device(factory, ip: str, model: str, version: str | None) -> int:
    async with factory() as s:
        device = Device(
            maintenance_id=MID, ip_address=ip, tenant_group=TenantGroup.F18,
            hostname=f"sw-{ip}", model=model,
        )
        s.add(device)
        await s.flush()
        if version is not None:
            batch = CollectionBatch(
                collection_type="get_version", switch_hostname=device.hostname,
                maintenance_id=MID, device_id=device.id, item_count=1, collected_at=NOW,
            )
            s.add(batch)
            await s.flush()
            s.add(VersionRecord(
                batch_id=batch.id, switch_hostname=device.hostname,
                maintenance_id=MID, collected_at=NOW, packages=[version],
            ))
            s.add(LatestCollectionBatch(
                maintenance_id=MID, collection_type="get_version",
                switch_hostname=device.hostname, device_id=device.id,
                batch_id=batch.id, data_hash="h", collected_at=NOW, last_checked_at=NOW,
            ))
        await s.commit()
        return device.id


async def check(factory, *, ai_enabled: bool = True) -> dict:
    async with factory() as s:
        versions = await vc._latest_versions(s, MID)
        ids = (await s.execute(select(Device.id))).scalars().all()
        return await vc.check_versions(
            s, MID, {i: versions.get(i) for i in ids}, ai_enabled=ai_enabled,
        )


async def standards(factory, values: dict[str, str]) -> None:
    async with factory() as s:
        await vc.set_standards(s, MID, values)
        await s.commit()


# ── 純函式 ─────────────────────────────────────────────────────────


def test_standard_for_prefers_the_model_over_the_wildcard():
    table = {"5130": "A", "*": "B"}
    assert vc.standard_for(table, "5130") == "A"
    assert vc.standard_for(table, "C9300") == "B"
    assert vc.standard_for({"5130": "A"}, "C9300") is None
    assert vc.standard_for(table, None) == "B"


def test_model_overview_lists_the_most_common_version_first():
    overview = vc.model_overview(
        {1: "5130", 2: "5130", 3: "5130", 4: "C9300", 5: None},
        {1: "P06", 2: "P06", 3: "P05", 4: None},
    )
    assert overview == [
        {"model": "5130", "devices": 3, "versions": [
            {"version": "P06", "devices": 2}, {"version": "P05", "devices": 1},
        ]},
        {"model": "C9300", "devices": 1, "versions": []},
    ]


# ── 判定 ───────────────────────────────────────────────────────────


async def test_no_standard_means_no_check(db):
    device = await add_device(db, "10.0.0.1", "5130", "P06")
    assert (await check(db))[device] is None


async def test_not_collected_yet_means_no_check(db):
    device = await add_device(db, "10.0.0.1", "5130", None)
    await standards(db, {"5130": "P06"})
    assert (await check(db))[device] is None


async def test_a_literal_match_is_decided_without_asking_the_ai(db):
    device = await add_device(db, "10.0.0.1", "5130", "R6723P01H02")
    await standards(db, {"5130": "r6723p01h02"})
    result = (await check(db))[device]
    assert (result["verdict"], result["source"]) == ("match", "exact")

    ai = FakeAi({})
    stats = await vc.judge_pending(session_context(db), MID, ai)
    assert stats["asked"] == 0


async def test_different_spelling_waits_for_ai_then_uses_its_answer(db):
    device = await add_device(db, "10.0.0.1", "5130", "7.1.070 6728P06")
    await standards(db, {"5130": "R6728P06"})
    assert (await check(db))[device]["verdict"] == "pending"

    ai = FakeAi({"7.1.070 6728P06": "match"})
    await vc.judge_pending(session_context(db), MID, ai)

    result = (await check(db))[device]
    assert (result["verdict"], result["source"]) == ("match", "ai")
    assert result["reason"] == "AI 說 match"
    assert "5130" in ai.questions[0] and "R6728P06" in ai.questions[0]


async def test_same_question_is_asked_once_for_many_devices_and_never_again(db):
    for n in range(1, 6):
        await add_device(db, f"10.0.0.{n}", "5130", "7.1.070 6728P06")
    await add_device(db, "10.0.0.9", "5130", "7.1.070 6728P05")
    await standards(db, {"5130": "R6728P06"})
    ai = FakeAi({"6728P06": "match", "6728P05": "mismatch"})

    first = await vc.judge_pending(session_context(db), MID, ai)
    second = await vc.judge_pending(session_context(db), MID, ai)

    assert first["asked"] == 2  # 6 台設備、2 種版本
    assert second["asked"] == 0
    verdicts = sorted(c["verdict"] for c in (await check(db)).values())
    assert verdicts == ["match"] * 5 + ["mismatch"]


async def test_ai_answer_is_shared_across_maintenances(db):
    await add_device(db, "10.0.0.1", "5130", "7.1.070 6728P06")
    await standards(db, {"5130": "R6728P06"})
    await vc.judge_pending(session_context(db), MID, FakeAi({"6728P06": "match"}))

    async with db() as s:
        row = (await s.execute(select(Judgement))).scalar_one()
    assert (row.maintenance_id, row.source, row.model) == ("", "ai", "fake")


async def test_an_answer_the_ai_is_not_sure_of_goes_to_a_human(db):
    device = await add_device(db, "10.0.0.1", "5130", "7.1.070 6728P06")
    await standards(db, {"5130": "R6728P06"})
    ai = FakeAi({"6728P06": "match"})
    ai.unsure.add("6728P06")
    await vc.judge_pending(session_context(db), MID, ai)

    result = (await check(db))[device]

    assert result["verdict"] == "uncertain"
    assert result["reason"] == "AI 沒有把握，傾向符合：AI 說 match"


async def test_without_ai_a_different_spelling_needs_a_human(db):
    device = await add_device(db, "10.0.0.1", "5130", "7.1.070 6728P06")
    await standards(db, {"5130": "R6728P06"})

    result = (await check(db, ai_enabled=False))[device]

    assert result["verdict"] == "uncertain"
    assert "人工" in result["reason"]


async def test_ai_failure_keeps_pending_and_is_not_retried_during_cooldown(db):
    device = await add_device(db, "10.0.0.1", "5130", "7.1.070 6728P06")
    await standards(db, {"5130": "R6728P06"})
    ai = FakeAi(fail=True)

    first = await vc.judge_pending(session_context(db), MID, ai)
    second = await vc.judge_pending(session_context(db), MID, ai)

    assert first == {"asked": 1, "answered": 0, "failed": 1, "requests": 1}
    assert second["asked"] == 0
    assert (await check(db))[device]["verdict"] == "pending"
    async with db() as s:
        assert (await s.execute(select(Judgement))).first() is None


async def test_human_override_wins_over_ai_and_can_be_cleared(db):
    device = await add_device(db, "10.0.0.1", "5130", "7.1.070 6728P06")
    await standards(db, {"5130": "R6728P06"})
    await vc.judge_pending(session_context(db), MID, FakeAi({"6728P06": "match"}))

    async def override(verdict: str | None) -> None:
        async with db() as s:
            await vc.set_override(
                s, MID, model="5130", standard="R6728P06", actual="7.1.070 6728P06",
                verdict=verdict, note="現場確認", user="pm",
            )
            await s.commit()

    await override("mismatch")
    result = (await check(db))[device]
    assert (result["verdict"], result["source"], result["reason"]) == (
        "mismatch", "human", "現場確認",
    )

    await override(None)
    result = (await check(db))[device]
    assert (result["verdict"], result["source"]) == ("match", "ai")


async def test_changing_the_standard_asks_a_new_question(db):
    device = await add_device(db, "10.0.0.1", "5130", "7.1.070 6728P06")
    await standards(db, {"5130": "R6728P06"})
    await vc.judge_pending(session_context(db), MID, FakeAi({"6728P06": "match"}))

    await standards(db, {"5130": "R6728P07"})

    assert (await check(db))[device]["verdict"] == "pending"


async def test_wildcard_standard_applies_to_models_without_their_own(db):
    a = await add_device(db, "10.0.0.1", "5130", "P06")
    b = await add_device(db, "10.0.0.2", "C9300", "17.9.4a")
    await standards(db, {"5130": "P06", "*": "17.9.4a", "  ": "x", "empty": " "})

    result = await check(db)
    assert result[a]["standard"] == "P06"
    assert result[b]["standard"] == "17.9.4a"
    async with db() as s:
        assert await vc.get_standards(s, MID) == {"5130": "P06", "*": "17.9.4a"}


# ── patch（H）也要完全吻合 ────────────────────────────────────────

BASE = "flash:/5710-cmw710-boot-r6723p01.bin, flash:/5710-cmw710-system-r6723p01.bin"
PATCHED = BASE + ", flash:/5710-CMW710-SYSTEM-R6723P01H02.bin"


async def test_ai_sees_every_package_and_decides_the_patch_level(db):
    missing = await add_device(db, "10.0.0.1", "5710", BASE)
    patched = await add_device(db, "10.0.0.2", "5710", PATCHED)
    await standards(db, {"5710": "R6723P01H02"})
    # 系統自己不比字面：標準的字面出現在套件檔名裡也照樣問 AI
    ai = FakeAi({"H02": "match", "r6723p01.bin": "mismatch"})

    await vc.judge_pending(session_context(db), MID, ai)

    got = await check(db)
    assert (got[missing]["verdict"], got[missing]["source"]) == ("mismatch", "ai")
    assert (got[patched]["verdict"], got[patched]["source"]) == ("match", "ai")
    assert any("SYSTEM-R6723P01H02.bin" in q for q in ai.questions)


def test_prompt_demands_a_complete_match_including_patch():
    assert "完全吻合才算 match" in vc.SYSTEM_PROMPT
    assert "標準有寫 patch" in vc.SYSTEM_PROMPT
    assert "標準寫得比較粗不算符合" in vc.SYSTEM_PROMPT


# ── 多題合成一次請求 ──────────────────────────────────────────────


async def many_versions(db, count: int) -> list[int]:
    devices = [
        await add_device(db, f"10.0.1.{n}", "5130", f"7.1.070 67{n:02d}P06")
        for n in range(1, count + 1)
    ]
    await standards(db, {"5130": "R6705P06"})
    return devices


async def test_many_questions_go_out_in_one_request(db):
    devices = await many_versions(db, 12)
    ai = FakeAi({"6705P06": "match"})

    stats = await vc.judge_pending(session_context(db), MID, ai)

    assert stats == {"asked": 12, "answered": 12, "failed": 0, "requests": 1}
    got = await check(db)
    assert got[devices[4]]["verdict"] == "match"
    assert [got[d]["verdict"] for d in devices].count("uncertain") == 11


async def test_questions_are_split_by_batch_size(db, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings.ai, "version_batch_size", 5)
    await many_versions(db, 12)
    ai = FakeAi()

    stats = await vc.judge_pending(session_context(db), MID, ai)

    assert (stats["answered"], stats["requests"]) == (12, 3)


async def test_a_question_the_ai_skipped_is_asked_again_on_its_own(db):
    devices = await many_versions(db, 4)
    ai = FakeAi({"6703P06": "mismatch"})
    ai.skip = {"6703P06"}

    stats = await vc.judge_pending(session_context(db), MID, ai)
    assert (stats["answered"], stats["failed"], stats["requests"]) == (3, 1, 2)
    assert (await check(db))[devices[2]]["verdict"] == "pending"

    # 冷卻期內不重問；其他題目的答案不受影響
    again = await vc.judge_pending(session_context(db), MID, ai)
    assert again["asked"] == 0
    assert (await check(db))[devices[0]]["verdict"] == "uncertain"


async def test_a_failed_batch_falls_back_to_single_questions(db):
    devices = await many_versions(db, 3)

    class FlakyAi(FakeAi):
        async def ask(self, system, user, schema):
            if "第 2 題" in user:
                self.requests += 1
                raise AiError("too long")
            return await super().ask(system, user, schema)

    ai = FlakyAi({"6705P06": "match"})
    stats = await vc.judge_pending(session_context(db), MID, ai)

    assert stats == {"asked": 3, "answered": 3, "failed": 0, "requests": 4}
    assert all(c["verdict"] != "pending" for c in (await check(db)).values())
    assert len(devices) == 3


async def test_an_answer_with_an_unknown_verdict_or_id_is_ignored(db):
    await many_versions(db, 2)

    class OddAi(FakeAi):
        async def ask(self, system, user, schema):
            self.requests += 1
            return schema(answers=[
                {"id": 1, "verdict": "maybe", "reason": ""},
                {"id": 7, "verdict": "match", "reason": ""},
            ])

    stats = await vc.judge_pending(session_context(db), MID, OddAi())

    assert (stats["answered"], stats["failed"]) == (0, 2)
    async with db() as s:
        assert (await s.execute(select(Judgement))).first() is None
