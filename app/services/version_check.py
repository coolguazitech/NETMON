"""版本檢查：標準版本 + 自動判定，取代逐台填寫的版本期望值。

使用者只為每個型號寫一條標準（含 patch，例如 "R6723P01H02"）。
每台設備撈回來的版本是否符合，依序由三個來源決定：

1. 人工覆寫（這個專案有人按過「算符合 / 算不符合」）
2. 字面完全一樣（只忽略大小寫和空白）：直接算符合，不用問 AI
3. AI：把標準與設備回報的版本交給 AI，完全吻合才算符合 —
   主版本、P、patch（H）任何一段少了、多了、不同都是不符合

寫法不一樣的，系統自己不猜。
AI 的答案以（型號、標準、實際版本）為鍵存起來，同一題只問一次 —
幾百台同型號同版本的設備只會產生一次呼叫。
AI 沒設定或失敗時，結果是「待確認」，不會擋住任何功能。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Device, Judgement, VersionStandard
from app.parsers.protocols import unique_packages
from app.services.ai_client import AiClient, AiError, AiUnavailable

logger = logging.getLogger(__name__)

KIND = "version_match"
# 提示詞有實質修改時加一，舊答案就不會再被使用
PROMPT_VERSION = 3
ANY_MODEL = "*"

MATCH = "match"
MISMATCH = "mismatch"
UNCERTAIN = "uncertain"
PENDING = "pending"  # 等 AI 判定中
VERDICTS = (MATCH, MISMATCH, UNCERTAIN)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

SYSTEM_PROMPT = """你是網路設備韌體版本的比對助手。

使用者會給你：設備型號、「標準版本」（人寫的）、「設備回報的版本」\
（從設備輸出解析出來的字串，可能是版本號，也可能是一或多個套件檔名）。
請判斷設備實際執行的版本是不是「完全等於」標準版本。

判斷原則：
- 完全吻合才算 match。版本號的每一段都要相同：主版本、補丁號（P06）、\
patch / hotfix（H02）、維護版（E2）等，任何一段不同就是 mismatch。
- 設備回報多個套件檔名時，先合起來看它實際執行的版本。例如 HPE 的 \
boot-r6723p01.bin、system-r6723p01.bin 加上 patch 檔 SYSTEM-R6723P01H02.bin，\
實際執行的是 R6723P01H02；裝了多個 patch 檔時以 H 最高的為準。
- 標準有寫 patch（H02）而設備沒有裝 → mismatch。
- 設備裝了 patch 而標準沒有寫 → mismatch。標準寫得比較粗不算符合。
- 只有「同一個版本的不同寫法」可以算 match：大小寫、省略或多了 \
R / Release / Version 字頭、補零（P1 與 P01）、"9.3(8)" 與 "9.3.8" 與檔名 \
"nxos.9.3.8.bin"、HPE 的 "R6728P06" 與 "7.1.070 6728P06"。
- 資訊不足以判斷時回答 uncertain，不要猜。
- 每一題另外回答 sure：你對這個答案有十足把握才是 true。寫法沒見過、\
套件檔名和標準對不太起來、要靠推測才能下結論，都是 false —— 這種題目會交給人判斷。

使用者一次會給多題，每題有編號，各題互相獨立，請逐題判斷，每一題都要回答。

只回一個 JSON，不要加任何其他文字：
{"answers": [{"id": 題號, "verdict": "match" 或 "mismatch" 或 "uncertain", \
"sure": true 或 false, "reason": "一句繁體中文的理由"}]}"""


class VersionAnswer(BaseModel):
    id: int
    verdict: str = ""
    reason: str = ""
    sure: bool = True


class VersionAnswers(BaseModel):
    answers: list[VersionAnswer]


def batch_prompt(questions: list[dict[str, Any]]) -> str:
    return "\n\n".join(
        f"第 {n} 題\n"
        f"設備型號：{q['model'] or '未知'}\n"
        f"標準版本：{q['standard']}\n"
        f"設備回報的版本：{q['actual']}"
        for n, q in enumerate(questions, 1)
    )


# ── 純函式 ─────────────────────────────────────────────────────────


def _settled(answer: VersionAnswer) -> str:
    """AI 自己沒把握的答案不採用：交給人判斷。"""
    return answer.verdict if answer.sure else UNCERTAIN


def _reason(answer: VersionAnswer) -> str:
    if answer.sure or answer.verdict == UNCERTAIN:
        return answer.reason
    lean = "符合" if answer.verdict == MATCH else "不符合"
    return f"AI 沒有把握，傾向{lean}：{answer.reason}"


def question(model: str | None, standard: str, actual: str) -> dict[str, Any]:
    return {
        "v": PROMPT_VERSION,
        "model": (model or "").strip(),
        "standard": standard.strip(),
        "actual": actual.strip(),
    }


def question_hash(q: dict[str, Any]) -> str:
    canonical = json.dumps(q, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def standard_for(standards: dict[str, str], model: str | None) -> str | None:
    """這個型號適用的標準：專屬的優先，其次是 "*"。"""
    if model and model in standards:
        return standards[model]
    return standards.get(ANY_MODEL)


# ── 標準的讀寫 ─────────────────────────────────────────────────────


async def get_standards(session: AsyncSession, maintenance_id: str) -> dict[str, str]:
    rows = await session.execute(
        select(VersionStandard.model, VersionStandard.standard).where(
            VersionStandard.maintenance_id == maintenance_id,
        )
    )
    return {model: standard for model, standard in rows.all()}  # noqa: C416


async def set_standards(
    session: AsyncSession, maintenance_id: str, standards: dict[str, str],
) -> dict[str, str]:
    """整份取代。空白的標準視為刪除。"""
    cleaned = {
        model.strip(): standard.strip()
        for model, standard in standards.items()
        if model.strip() and standard.strip()
    }
    await session.execute(
        delete(VersionStandard).where(VersionStandard.maintenance_id == maintenance_id)
    )
    for model, standard in cleaned.items():
        session.add(
            VersionStandard(maintenance_id=maintenance_id, model=model, standard=standard)
        )
    await session.flush()
    return cleaned


def model_overview(
    models: dict[int, str | None], versions: dict[int, str | None],
) -> list[dict[str, Any]]:
    """每個型號有幾台、目前各跑哪些版本 — 給設定畫面當建議。

    最多台的版本排第一，使用者通常直接採用它當標準。
    """
    by_model: dict[str, Counter[str]] = {}
    counts: Counter[str] = Counter()
    for device_id, model in models.items():
        if not model:
            continue
        counts[model] += 1
        version = versions.get(device_id)
        if version:
            by_model.setdefault(model, Counter())[version] += 1
    return [
        {
            "model": model,
            "devices": counts[model],
            "versions": [
                {"version": version, "devices": n}
                for version, n in by_model.get(model, Counter()).most_common()
            ],
        }
        for model in sorted(counts)
    ]


# ── 判定 ───────────────────────────────────────────────────────────

# 問 AI 失敗的題目在冷卻期內不重問：{input_hash: 可以重問的時間}
_cooldown: dict[str, float] = {}


async def _load_judgements(
    session: AsyncSession, maintenance_id: str, hashes: set[str],
) -> dict[str, Judgement]:
    """每題一個答案，這個專案的人工覆寫優先於 AI 的共用答案。"""
    if not hashes:
        return {}
    rows = (
        await session.execute(
            select(Judgement).where(
                Judgement.kind == KIND,
                Judgement.input_hash.in_(hashes),
                Judgement.maintenance_id.in_(["", maintenance_id]),
            )
        )
    ).scalars().all()
    found: dict[str, Judgement] = {}
    for row in rows:
        current = found.get(row.input_hash)
        if current is None or row.maintenance_id == maintenance_id:
            found[row.input_hash] = row
    return found


def _literal(text: str) -> str:
    return "".join(text.split()).lower()


def same_text(standard: str, actual: str) -> bool:
    """標準和設備回報的版本字面上一樣（只忽略大小寫和空白）。"""
    return bool(_literal(standard)) and _literal(standard) == _literal(actual)


async def check_versions(
    session: AsyncSession,
    maintenance_id: str,
    versions: dict[int, str | None],
    *,
    ai_enabled: bool,
) -> dict[int, dict[str, Any] | None]:
    """每台設備的版本檢查結果。

    Returns:
        {device_id: None}                      — 沒有適用的標準，或還沒撈到版本
        {device_id: {"standard", "verdict", "reason", "source", "hash"}}
        verdict: match / mismatch / uncertain / pending
        source:  ai / human / exact（字面一樣）/ None（pending 或 AI 不可用）
    """
    standards = await get_standards(session, maintenance_id)
    result: dict[int, dict[str, Any] | None] = dict.fromkeys(versions)
    if not standards:
        return result

    models = dict(
        (
            await session.execute(
                select(Device.id, Device.model).where(
                    Device.maintenance_id == maintenance_id,
                )
            )
        ).all()
    )

    questions: dict[int, tuple[str, str]] = {}  # device_id -> (hash, standard)
    literal: set[int] = set()
    for device_id, actual in versions.items():
        standard = standard_for(standards, models.get(device_id))
        if not standard or not actual:
            continue
        q = question(models.get(device_id), standard, actual)
        questions[device_id] = (question_hash(q), standard)
        if same_text(standard, actual):
            literal.add(device_id)

    judgements = await _load_judgements(
        session, maintenance_id, {h for h, _ in questions.values()},
    )

    for device_id, (h, standard) in questions.items():
        entry: dict[str, Any] = {"standard": standard, "hash": h}
        judged = judgements.get(h)
        if device_id in literal and (judged is None or judged.source != "human"):
            entry.update(verdict=MATCH, reason="和標準完全一樣", source="exact")
        elif judged is not None:
            # 人工覆寫已在 _load_judgements 排在 AI 的答案之前
            entry.update(verdict=judged.verdict, reason=judged.reason, source=judged.source)
        elif ai_enabled:
            entry.update(verdict=PENDING, reason="等待 AI 判定", source=None)
        else:
            entry.update(verdict=UNCERTAIN, reason="AI 未設定，請人工確認", source=None)
        result[device_id] = entry
    return result


async def set_override(
    session: AsyncSession,
    maintenance_id: str,
    *,
    model: str | None,
    standard: str,
    actual: str,
    verdict: str | None,
    note: str | None,
    user: str | None,
) -> None:
    """人工覆寫這一題在這個專案的答案；verdict=None 表示取消覆寫。"""
    q = question(model, standard, actual)
    h = question_hash(q)
    await session.execute(
        delete(Judgement).where(
            Judgement.maintenance_id == maintenance_id,
            Judgement.kind == KIND,
            Judgement.input_hash == h,
        )
    )
    if verdict is not None:
        session.add(
            Judgement(
                maintenance_id=maintenance_id, kind=KIND, input_hash=h, input=q,
                verdict=verdict, reason=note or "人工判定", source="human",
                decided_by=user,
            )
        )
    await session.flush()


async def _latest_versions(session: AsyncSession, maintenance_id: str) -> dict[int, str | None]:
    from app.db.models import LatestCollectionBatch, VersionRecord

    rows = (
        await session.execute(
            select(LatestCollectionBatch.device_id, VersionRecord.packages)
            .join(VersionRecord, VersionRecord.batch_id == LatestCollectionBatch.batch_id)
            .where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.collection_type == "get_version",
                LatestCollectionBatch.device_id.is_not(None),
            )
        )
    ).all()
    return {device_id: ", ".join(unique_packages(packages)) or None for device_id, packages in rows}


async def judge_pending(
    session_factory: SessionFactory, maintenance_id: str, ai: AiClient,
) -> dict[str, int]:
    """把還沒有答案的題目拿去問 AI，存下答案。

    同一題只問一次，多題合成一次請求；失敗的題目進入冷卻期，不會每次重新整理都重問。
    """
    from app.core.config import settings

    async with session_factory() as session:
        versions = await _latest_versions(session, maintenance_id)
        checks = await check_versions(
            session, maintenance_id, versions, ai_enabled=True,
        )
        models = dict(
            (
                await session.execute(
                    select(Device.id, Device.model).where(
                        Device.maintenance_id == maintenance_id,
                    )
                )
            ).all()
        )

    now = time.monotonic()
    todo: dict[str, dict[str, Any]] = {}
    for device_id, check in checks.items():
        if check is None or check["verdict"] != PENDING:
            continue
        if _cooldown.get(check["hash"], 0) > now:
            continue
        todo[check["hash"]] = question(
            models.get(device_id), check["standard"], versions[device_id] or "",
        )

    stats = {"asked": len(todo), "answered": 0, "failed": 0, "requests": 0}

    async def ask(batch: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
        """問一批，存下有答案的；回傳這一批裡沒拿到合格答案的題目。"""
        stats["requests"] += 1
        try:
            reply = await ai.ask(
                SYSTEM_PROMPT, batch_prompt([q for _, q in batch]), VersionAnswers,
            )
        except AiError as e:
            logger.warning("version judgement failed: %s", e)
            if isinstance(e, AiUnavailable):
                stats["down"] = 1  # 服務本身有問題：一題一題重問也沒用
            return batch
        answers = {
            a.id: a for a in reply.answers
            if a.verdict in VERDICTS and 1 <= a.id <= len(batch)
        }
        try:
            await store(batch, answers)
        except IntegrityError:
            # 另一個專案同時存了同一題的答案：答案已經在了
            logger.info("version answers were stored by another run")
        stats["answered"] += len(answers)
        return [item for n, item in enumerate(batch, 1) if n not in answers]

    async def store(batch: list[tuple[str, dict[str, Any]]], answers: dict[int, Any]) -> None:
        async with session_factory() as session:
            hashes = [h for n, (h, _) in enumerate(batch, 1) if n in answers]
            known = set(
                (
                    await session.execute(
                        select(Judgement.input_hash).where(
                            Judgement.maintenance_id == "",
                            Judgement.kind == KIND,
                            Judgement.input_hash.in_(hashes),
                        )
                    )
                ).scalars()
            )
            for n, (h, q) in enumerate(batch, 1):
                answer = answers.get(n)
                if answer is None or h in known:
                    continue
                session.add(
                    Judgement(
                        maintenance_id="", kind=KIND, input_hash=h, input=q,
                        verdict=_settled(answer), reason=_reason(answer)[:1000],
                        source="ai", model=ai.model,
                    )
                )

    items = list(todo.items())
    size = max(1, settings.ai.version_batch_size)
    batches = [items[i:i + size] for i in range(0, len(items), size)]
    left = await asyncio.gather(*(ask(b) for b in batches))
    missed = [item for b, rest in zip(batches, left, strict=True) if len(b) == 1 for item in rest]
    # 整批失敗或漏答的題目，各自再問一次；還是沒有答案才進冷卻期
    again = [item for b, rest in zip(batches, left, strict=True) if len(b) > 1 for item in rest]
    if stats.pop("down", 0):
        missed.extend(again)
    else:
        for rest in await asyncio.gather(*(ask([item]) for item in again)):
            missed.extend(rest)
    for h, _ in missed:
        stats["failed"] += 1
        _cooldown[h] = time.monotonic() + settings.ai.failure_cooldown_seconds
    return stats


# ── 背景執行 ───────────────────────────────────────────────────────

_running: dict[str, asyncio.Task[Any]] = {}


def ensure_judging(maintenance_id: str) -> bool:
    """有待判定的題目時在背景問 AI；同一個專案同時只跑一個。"""
    from app.db.base import get_session_context
    from app.services.ai_client import get_ai_client

    ai = get_ai_client()
    if not ai.enabled:
        return False
    task = _running.get(maintenance_id)
    if task is not None and not task.done():
        return False

    async def run() -> None:
        try:
            await judge_pending(get_session_context, maintenance_id, ai)
        except Exception:
            logger.exception("version judging crashed for %s", maintenance_id)

    _running[maintenance_id] = asyncio.create_task(run())
    return True
