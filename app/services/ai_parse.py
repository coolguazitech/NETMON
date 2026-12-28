"""AI 備援解析：一般解析器讀不出來的設備輸出，交給 AI 轉成結構化資料。

為什麼需要：每個「項目 × 廠牌」各有一支用正規表示式寫的解析器，
韌體輸出格式一變就解出 0 筆，而且沒有任何錯誤訊息。

流程：
1. 撈取時照常先跑解析器。解出資料就用它，完全不碰 AI。
2. 解析器沒解出資料（或出錯）而設備確實有回應 → 存檔時：
   - AI 以前解過一模一樣的輸出 → 直接用那次的結果，不再問。
   - 否則排進佇列（ai_parse_jobs），撈取本身不等 AI。
3. 背景工作處理佇列：同一種輸出打包成一次請求問 AI → 各自驗證 → 存到該設備名下。

驗證（防止 AI 編造）：
- 回覆必須符合該項目的資料結構。
- 每一筆的介面名稱、ACL、數值都必須在原始輸出裡找得到，找不到的整筆丟棄。

沒有設定 AI 時這個模組什麼都不做，行為和以前完全一樣。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AiParseJob, DeviceIdentity, LatestCollectionBatch
from app.parsers.protocols import AclData, ArpData, TransceiverData, unique_items
from app.services.ai_client import AiClient, AiError, AiUnavailable

logger = logging.getLogger(__name__)

# 提示詞或驗證規則有實質修改時加一，舊結果就不會再被重用
PROMPT_VERSION = 1
# 比這個短的輸出不可能有資料（空白、單行錯誤訊息），不值得問
MIN_INPUT_CHARS = 40
# 等到 AI 回覆時，如果這台設備這個項目已經有更新的資料，就不覆蓋
STALE_TOLERANCE = timedelta(seconds=60)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass(frozen=True)
class ParseSpec:
    schema: type[BaseModel]
    what: str        # 這個項目是什麼
    fields: str      # 每一筆要有哪些欄位
    rules: str = ""  # 這個項目特有的注意事項
    # 這個項目自己的「原文裡找得到」檢查；沒有就用通用的
    grounded: Callable[[BaseModel, str], bool] | None = None


def _arp_grounded(item: BaseModel, raw: str) -> bool:
    """MAC 存檔時會改寫成統一格式，所以比對時兩邊都只看 16 進位數字。"""
    digits = re.sub(r"[^0-9a-f]", "", raw.lower())
    mac = re.sub(r"[^0-9a-f]", "", item.mac_address.lower())  # type: ignore[attr-defined]
    ip = re.escape(item.ip_address)  # type: ignore[attr-defined]
    interface = (item.interface_name or "").lower()  # type: ignore[attr-defined]
    return (
        len(mac) == 12
        and mac in digits
        and re.search(rf"(?<![\d.]){ip}(?![\d.])", raw) is not None
        and interface in raw.lower()
    )


SPECS: dict[str, ParseSpec] = {
    "get_static_acl": ParseSpec(
        schema=AclData,
        what="每個介面上靜態綁定的 ACL（packet-filter / access-group）",
        fields=(
            '{"interface_name": "介面名稱，照原文", '
            '"acl_number": "ACL 編號或名稱（字串）；該介面沒有綁 ACL 則為 null"}'
        ),
    ),
    "get_dynamic_acl": ParseSpec(
        schema=AclData,
        what="認證（MAC 認證 / 802.1X）後動態下發到每個介面的 ACL",
        fields=(
            '{"interface_name": "使用者接入的介面名稱，照原文", '
            '"acl_number": "授權下發的 ACL 編號或名稱（字串）；沒有下發則為 null", '
            '"mac_address": "這條連線的使用者 MAC，照原文；沒有列出則為 null"}'
        ),
        rules="同一個介面有多個連線時，每個連線一筆。",
    ),
    "get_gbic_details": ParseSpec(
        schema=TransceiverData,
        what="每個介面上光模組的診斷數值（DOM）",
        fields=(
            '{"interface_name": "介面名稱，照原文", '
            '"temperature": 溫度°C, "voltage": 電壓V, '
            '"channels": [{"channel": 通道編號1到4, "tx_power": 發射功率dBm, '
            '"rx_power": 接收功率dBm}], '
            '"temperature_low": 溫度告警下限, "temperature_high": 溫度告警上限, '
            '"voltage_low": …, "voltage_high": …, "tx_power_low": …, '
            '"tx_power_high": …, "rx_power_low": …, "rx_power_high": …}'
        ),
        rules=(
            "單通道模組（SFP）只有 channel 1；多通道模組（QSFP）每個 lane 一個 channel。\n"
            "門檻取告警（alarm）等級的上下限，不是警告（warning）；輸出裡沒有門檻就填 null。\n"
            "沒有插模組、或模組不支援診斷的介面不要輸出。"
        ),
    ),
}

SPECS["get_arp_table"] = ParseSpec(
    schema=ArpData,
    what="ARP 表：每個 IP 對應的 MAC",
    fields=(
        '{"ip_address": "IPv4 位址", "mac_address": "MAC，照原文", '
        '"interface_name": "學到這筆的實體介面或 VLAN 介面，照原文；沒有則為 null"}'
    ),
    rules="還沒解析完成（Incomplete）或沒有 MAC 的不要輸出。",
    grounded=_arp_grounded,
)

SYSTEM_PROMPT = """你是網路設備 CLI 輸出的解析器。把使用者給的原始輸出轉成結構化資料。

嚴格規則：
- 只能使用原始輸出裡真的出現的內容。介面名稱、編號、數值都要照原文，不可以推測或補值。
- 原文沒有的欄位填 null。
- 輸出裡沒有任何符合的資料時，回 {"items": []}。
- 只回一個 JSON，不要加任何其他文字：{"items": [ ... ]}"""


SYSTEM_BATCH_PROMPT = """你是網路設備 CLI 輸出的解析器。使用者一次給你好幾份原始輸出，每一份有自己的編號，
來自不同的設備。把每一份各自轉成結構化資料。

嚴格規則：
- 每一份只能使用它自己那份原始輸出裡真的出現的內容，不可以把別份的內容混進來。
- 介面名稱、編號、數值都要照原文，不可以推測或補值。原文沒有的欄位填 null。
- 每一份都要回，一份都不能少；那一份沒有任何符合的資料時，它的 items 是 []。
- 只回一個 JSON，不要加任何其他文字：
  {"answers": [{"id": 編號, "items": [ ... ]}, ...]}"""


class _Answer(BaseModel):
    items: list[dict[str, Any]]


class _NumberedAnswer(BaseModel):
    id: int
    items: list[dict[str, Any]]


class _BatchAnswer(BaseModel):
    answers: list[_NumberedAnswer]


def worth_asking(raw: str, max_chars: int) -> bool:
    return MIN_INPUT_CHARS <= len(raw.strip()) <= max_chars


def raw_hash(api_name: str, vendor: str, raw: str) -> str:
    key = f"{PROMPT_VERSION}\n{api_name}\n{vendor}\n{raw}"
    return hashlib.sha256(key.encode()).hexdigest()


def build_prompt(api_name: str, vendor: str, raw: str) -> str:
    spec = SPECS[api_name]
    parts = [
        f"設備廠牌 / 系統：{vendor}",
        f"要取出的資料：{spec.what}",
        f"items 裡每一筆的格式：{spec.fields}",
    ]
    if spec.rules:
        parts.append(f"注意：\n{spec.rules}")
    parts.append(f"原始輸出：\n<<<\n{raw}\n>>>")
    return "\n\n".join(parts)


def build_batch_prompt(api_name: str, vendor: str, raws: list[str]) -> str:
    spec = SPECS[api_name]
    parts = [
        f"設備廠牌 / 系統：{vendor}",
        f"要取出的資料：{spec.what}",
        f"items 裡每一筆的格式：{spec.fields}",
    ]
    if spec.rules:
        parts.append(f"注意：\n{spec.rules}")
    parts.append(f"以下共 {len(raws)} 份原始輸出，編號 1 到 {len(raws)}。")
    for number, raw in enumerate(raws, 1):
        parts.append(f"【第 {number} 份】\n<<<\n{raw}\n>>>")
    return "\n\n".join(parts)


# ── 驗證：AI 給的每個值都要在原文裡找得到 ─────────────────────────

_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _evidence(value: Any) -> tuple[list[str], list[float]]:
    """一筆資料裡需要在原文找到的字串和數值。"""
    texts: list[str] = []
    numbers: list[float] = []

    def walk(v: Any, key: str = "") -> None:
        if isinstance(v, dict):
            for k, inner in v.items():
                walk(inner, k)
        elif isinstance(v, list):
            for inner in v:
                walk(inner, key)
        elif isinstance(v, bool) or v is None or key == "channel":
            return
        elif isinstance(v, (int, float)):
            numbers.append(float(v))
        elif isinstance(v, str) and v:
            texts.append(v)

    walk(value)
    return texts, numbers


def grounded(item: BaseModel, raw: str, raw_numbers: set[float]) -> bool:
    texts, numbers = _evidence(item.model_dump())
    lowered = raw.lower()
    return all(t.lower() in lowered for t in texts) and all(
        any(abs(n - seen) < 1e-6 for seen in raw_numbers) for n in numbers
    )


def validate_answer(
    api_name: str, raw: str, answer_items: list[dict[str, Any]],
) -> tuple[list[BaseModel], int]:
    """回傳（通過驗證的資料, 被丟棄的筆數）。"""
    spec = SPECS[api_name]
    schema = spec.schema
    raw_numbers = {float(n) for n in _NUMBER.findall(raw)}
    kept: list[BaseModel] = []
    dropped = 0
    for entry in answer_items:
        try:
            item = schema.model_validate(entry)
        except ValidationError:
            dropped += 1
            continue
        ok = spec.grounded(item, raw) if spec.grounded else grounded(item, raw, raw_numbers)
        if ok:
            kept.append(item)
        else:
            dropped += 1
    return unique_items(kept), dropped


async def parse_with_ai(
    ai: AiClient, api_name: str, vendor: str, raw: str,
) -> tuple[list[BaseModel], int]:
    answer = await ai.ask(SYSTEM_PROMPT, build_prompt(api_name, vendor, raw), _Answer)
    return validate_answer(api_name, raw, answer.items)


async def parse_batch_with_ai(
    ai: AiClient, api_name: str, vendor: str, raws: list[str],
) -> dict[int, tuple[list[BaseModel], int]]:
    """一次問好幾份。回傳 {第幾份（從 0 起）: （通過驗證的資料, 被丟棄的筆數）}。

    AI 漏答的那幾份不會出現在結果裡，由呼叫端單獨再問。
    每一份的答案只拿它自己的原文來驗證，所以混到別份的內容會被丟掉。
    """
    answer = await ai.ask(
        SYSTEM_BATCH_PROMPT, build_batch_prompt(api_name, vendor, raws), _BatchAnswer,
    )
    results: dict[int, tuple[list[BaseModel], int]] = {}
    for entry in answer.answers:
        index = entry.id - 1
        if 0 <= index < len(raws) and index not in results:
            results[index] = validate_answer(api_name, raws[index], entry.items)
    return results


def pack(sizes: list[int], max_count: int, max_chars: int) -> list[list[int]]:
    """把一串長度照順序分成幾包：每包最多 max_count 份、合計最多 max_chars 個字。

    單獨一份就超過 max_chars 的自己一包。
    """
    packs: list[list[int]] = []
    current: list[int] = []
    total = 0
    for index, size in enumerate(sizes):
        if current and (len(current) >= max_count or total + size > max_chars):
            packs.append(current)
            current, total = [], 0
        current.append(index)
        total += size
    if current:
        packs.append(current)
    return packs


# ── 存檔時：用以前的結果，或排進佇列 ─────────────────────────────


RETRY_AFTER = timedelta(minutes=30)
# 失敗原因是 AI 服務本身有問題（不是這份輸出難解）時，錯誤訊息的開頭
OUTAGE = "AI 服務連不上："


def _keys(items: list[BaseModel]) -> set[str]:
    """這份資料提到哪些介面（沒有介面欄位的項目：每筆資料自己）。"""
    return {
        str(getattr(item, "interface_name", None) or item.model_dump_json()).lower()
        for item in items
    }


def covers(api_name: str, ai_items: list[BaseModel], parsed: list[BaseModel]) -> bool:
    """AI 的答案有沒有涵蓋解析器讀到的每一個介面。

    少了介面的答案不採用：少掉的那一顆可能正好是有問題的。
    """
    return _keys(parsed) <= _keys(ai_items)


def same_items(first: list[BaseModel], second: list[BaseModel]) -> bool:
    def dump(items: list[BaseModel]) -> list[str]:
        return sorted(item.model_dump_json(exclude_none=True) for item in items)

    return dump(first) == dump(second)


def parse_again(api_name: str, vendor: str, raw: str) -> list[BaseModel] | None:
    """用一般解析器再讀一次同一份輸出（核對用）；讀不了回 None。"""
    from app.core.enums import DeviceType
    from app.services.device_collection import item_sources
    from app.parsers.registry import parser_registry

    try:
        device_type = DeviceType(vendor)
        command = f"{api_name}_{device_type.api_value}_{item_sources().get(api_name, '').lower()}"
        parser = (
            parser_registry.get(command=command, device_type=device_type)
            or parser_registry.get(command=api_name, device_type=device_type)
        )
        return unique_items(parser.parse(raw)) if parser is not None else None
    except Exception:
        logger.exception("could not re-parse %s for comparison", api_name)
        return None


def _enabled() -> bool:
    from app.services.ai_client import get_ai_client

    return get_ai_client().enabled


async def resolve_or_enqueue(
    session: AsyncSession, target: Any, item: Any, *, enabled: bool | None = None,
) -> list[BaseModel] | None:
    """解析器讀不出來的一份輸出。

    Returns:
        以前 AI 解過同樣的輸出且有資料 → 那份資料（呼叫端直接存）。
        其他情況 → None（必要時已排進佇列）。
    """
    from app.core.config import settings

    api_name, raw = item.api_name, item.raw
    if api_name not in SPECS or not (enabled if enabled is not None else _enabled()):
        return None
    if not worth_asking(raw, settings.ai.max_input_chars):
        return None

    vendor = target.vendor.value
    h = raw_hash(api_name, vendor, raw)
    done = (
        await session.execute(
            select(AiParseJob)
            .where(
                AiParseJob.api_name == api_name,
                AiParseJob.vendor == vendor,
                AiParseJob.raw_hash == h,
                AiParseJob.status == "done",
            )
            .order_by(AiParseJob.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if done is not None:
        items = [SPECS[api_name].schema.model_validate(r) for r in done.result or []]
        return items or None

    # 剛失敗過就先不問：輸出每輪都在變的項目，不然每一輪都會重問一次
    recently_failed = (
        await session.execute(
            select(AiParseJob.id)
            .where(
                AiParseJob.device_id == target.device_id,
                AiParseJob.api_name == api_name,
                AiParseJob.status == "failed",
                AiParseJob.finished_at > _now() - RETRY_AFTER,
                # 服務中斷造成的失敗不算：服務回來就該馬上再問
                or_(AiParseJob.error.is_(None), AiParseJob.error.not_like(OUTAGE + "%")),
            )
            .limit(1)
        )
    ).first()
    if recently_failed is not None:
        return None

    # 這台設備這個項目只留最新的一份待解析
    await session.execute(
        delete(AiParseJob).where(
            AiParseJob.device_id == target.device_id,
            AiParseJob.api_name == api_name,
            AiParseJob.status == "pending",
        )
    )
    session.add(
        AiParseJob(
            maintenance_id=target.maintenance_id, device_id=target.device_id,
            identity_id=target.identity_id, storage_name=target.storage_name,
            api_name=api_name, vendor=vendor, raw_hash=h, raw=raw,
            reason=item.parse_problem, status="pending",
            created_at=_now(),
        )
    )
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── 背景工作：處理佇列 ───────────────────────────────────────────


async def _is_stale(session: AsyncSession, job: AiParseJob) -> bool:
    """這份輸出等到現在是否已經過時。"""
    current = await session.scalar(
        select(DeviceIdentity.id).where(
            DeviceIdentity.id == job.identity_id, DeviceIdentity.is_current.is_(True),
        )
    )
    if current is None:  # 設備被移除或換機了
        return True
    checked = await session.scalar(
        select(LatestCollectionBatch.last_checked_at).where(
            LatestCollectionBatch.device_id == job.device_id,
            LatestCollectionBatch.collection_type == job.api_name,
        )
    )
    return checked is not None and checked > job.created_at + STALE_TOLERANCE


async def _save_items(
    session: AsyncSession, job: AiParseJob, items: list[BaseModel],
) -> int | None:
    """把 AI 解出的資料存到設備名下，回傳所在的批次。"""
    from app.repositories.typed_records import get_typed_repo
    from app.services.device_collection import _clear_collection_error

    await get_typed_repo(job.api_name, session).save_batch(
        switch_hostname=job.storage_name, raw_data=None, parsed_items=items,
        maintenance_id=job.maintenance_id,
        device_id=job.device_id, identity_id=job.identity_id,
    )
    await _clear_collection_error(
        session, job.maintenance_id, job.api_name, job.storage_name, job.device_id,
    )
    return await session.scalar(
        select(LatestCollectionBatch.batch_id).where(
            LatestCollectionBatch.device_id == job.device_id,
            LatestCollectionBatch.collection_type == job.api_name,
        )
    )


async def _done_result(
    session_factory: SessionFactory, api_name: str, vendor: str, h: str, exclude_id: int,
) -> list[BaseModel] | None:
    async with session_factory() as session:
        done = (
            await session.execute(
                select(AiParseJob.result)
                .where(
                    AiParseJob.api_name == api_name, AiParseJob.vendor == vendor,
                    AiParseJob.raw_hash == h, AiParseJob.status.in_(("done", "stale")),
                    AiParseJob.id != exclude_id, AiParseJob.result.is_not(None),
                )
                .limit(1)
            )
        ).first()
    if done is None:
        return None
    return [SPECS[api_name].schema.model_validate(r) for r in done[0] or []]


Parsed = tuple[list[BaseModel], int]


async def _note_mismatch(job: AiParseJob, what: str) -> None:
    """解析器和 AI 對不上：寫進系統紀錄，這樣才知道哪一種輸出格式要修解析器。"""
    try:
        from app.services.system_log import write_log

        await write_log(
            level="WARNING", source="scheduler", module="ai_parse",
            maintenance_id=job.maintenance_id,
            summary=f"{job.storage_name} 的 {job.api_name}：{what}"[:500],
        )
    except Exception:
        logger.exception("could not record the parser mismatch")


async def process_job(
    session_factory: SessionFactory, ai: AiClient, job_id: int,
    *, parsed: Parsed | None = None, failure: str | None = None,
) -> str:
    """處理一筆工作，回傳最後的狀態。

    parsed：這份輸出已經（跟別份一起）問過 AI 了，直接用這個答案。
    failure：AI 服務有問題，不必再問，直接記成失敗。
    """
    async with session_factory() as session:
        job = await session.get(AiParseJob, job_id)
        if job is None or job.status != "pending":
            return "skipped"
        api_name, vendor, raw, job_hash = job.api_name, job.vendor, job.raw, job.raw_hash

    # 同一輪裡很多台設備常回一模一樣的輸出：前面解過就直接沿用
    reused = await _done_result(session_factory, api_name, vendor, job_hash, job_id)
    if reused is not None:
        items, error, status = reused, None, "done"
    elif failure is not None:
        items, error, status = [], (OUTAGE + failure)[:1000], "failed"
    else:
        try:
            items, dropped = parsed or await parse_with_ai(ai, api_name, vendor, raw)
            error = f"丟棄 {dropped} 筆在原始輸出裡找不到依據的資料" if dropped else None
            status = "done"
        except AiError as e:
            prefix = OUTAGE if isinstance(e, AiUnavailable) else ""
            items, error, status = [], (prefix + str(e))[:1000], "failed"

    async with session_factory() as session:
        job = await session.get(AiParseJob, job_id)
        if job is None:
            return "skipped"
        job.finished_at = _now()
        job.error = error
        job.model = ai.model
        if status == "done":
            job.result = [i.model_dump() for i in items]
            job.item_count = len(items)
            if items and await _is_stale(session, job):
                status = "stale"
            elif items and job.reason == "verify":
                # 解析器已經有資料了：兩邊一樣就不動，不一樣才換成 AI 的
                parsed_items = parse_again(api_name, vendor, raw)
                if parsed_items is not None and same_items(items, parsed_items):
                    pass
                elif parsed_items is not None and not covers(api_name, items, parsed_items):
                    job.error = "AI 的結果比一般解析器少了介面，沒有採用"
                    await _note_mismatch(job, "AI 的結果少了介面，維持一般解析器的結果")
                else:
                    job.saved_batch_id = await _save_items(session, job, items)
                    job.error = "和一般解析器的結果不一樣，已改用 AI 的結果"
                    await _note_mismatch(job, "一般解析器和 AI 的結果不一樣，已改用 AI 的結果")
            elif items:
                job.saved_batch_id = await _save_items(session, job, items)
        job.status = status
    return status


async def _ask_together(
    session_factory: SessionFactory, ai: AiClient,
    api_name: str, vendor: str, job_ids: list[int],
) -> tuple[dict[int, Parsed], str | None]:
    """把幾筆工作的輸出打包成一次請求。回傳（{工作: 答案}, 服務有問題時的說明）。

    沒拿到答案的工作（AI 漏答、整包回覆不合格）不在結果裡，之後各自單獨問。
    """
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(AiParseJob.id, AiParseJob.raw)
                .where(AiParseJob.id.in_(job_ids), AiParseJob.status == "pending")
            )
        ).all()
    raws = {job_id: raw for job_id, raw in rows}
    asked = [job_id for job_id in job_ids if job_id in raws]
    if len(asked) < 2:
        return {}, None
    try:
        answers = await parse_batch_with_ai(ai, api_name, vendor, [raws[j] for j in asked])
    except AiUnavailable as e:
        return {}, str(e)
    except AiError as e:
        logger.warning("AI batch of %d rejected, asking one by one: %s", len(asked), str(e)[:200])
        return {}, None
    return {asked[index]: parsed for index, parsed in answers.items()}, None


async def run_pending(
    session_factory: SessionFactory, ai: AiClient, *,
    limit: int = 500, batch_size: int | None = None, batch_chars: int | None = None,
) -> dict[str, int]:
    """處理佇列裡的工作（節流由 AiClient 負責）。

    同一種輸出（同項目、同廠牌）打包成一次請求，減少請求次數；
    內容一模一樣的只問一次。
    """
    from app.services import ai_settings

    cfg = ai_settings.effective()
    batch_size = max(1, batch_size if batch_size is not None else cfg.parse_batch_size)
    batch_chars = batch_chars if batch_chars is not None else cfg.parse_batch_chars

    async with session_factory() as session:
        pending = (
            await session.execute(
                select(
                    AiParseJob.id, AiParseJob.api_name, AiParseJob.vendor,
                    AiParseJob.raw_hash, func.length(AiParseJob.raw),
                )
                .where(AiParseJob.status == "pending")
                .order_by(AiParseJob.id)
                .limit(limit)
            )
        ).all()
    job_ids = [row[0] for row in pending]

    # 每一種輸出裡，內容不同的各取第一筆來問；其餘的等它解完直接沿用
    kinds: dict[tuple[str, str], dict[str, tuple[int, int]]] = {}
    for job_id, api_name, vendor, job_hash, size in pending:
        kinds.setdefault((api_name, vendor), {}).setdefault(job_hash, (job_id, size or 0))

    parsed: dict[int, Parsed] = {}
    failures: dict[int, str] = {}
    if batch_size > 1:
        for (api_name, vendor), firsts in kinds.items():
            jobs = list(firsts.values())
            for group in pack([size for _, size in jobs], batch_size, batch_chars):
                ids = [jobs[index][0] for index in group]
                if len(ids) < 2:
                    continue
                try:
                    answers, failure = await _ask_together(
                        session_factory, ai, api_name, vendor, ids,
                    )
                except Exception:
                    logger.exception("AI parse batch crashed")
                    continue
                parsed.update(answers)
                if failure:
                    failures.update(dict.fromkeys(ids, failure))

    stats: dict[str, int] = {}
    # 存檔一筆一筆來：牽涉同一台設備的資料
    for job_id in job_ids:
        try:
            status = await process_job(
                session_factory, ai, job_id,
                parsed=parsed.get(job_id), failure=failures.get(job_id),
            )
        except Exception:
            logger.exception("AI parse job %s crashed", job_id)
            status = "crashed"
            async with session_factory() as session:
                job = await session.get(AiParseJob, job_id)
                if job is not None and job.status == "pending":
                    job.status, job.error, job.finished_at = "failed", "處理時發生錯誤", _now()
        stats[status] = stats.get(status, 0) + 1
    return stats


_task: asyncio.Task[Any] | None = None


def ensure_running() -> bool:
    """佇列裡有工作時在背景處理；同時只跑一個。"""
    global _task
    from app.db.base import get_session_context
    from app.services.ai_client import get_ai_client

    ai = get_ai_client()
    if not ai.enabled or (_task is not None and not _task.done()):
        return False

    async def run() -> None:
        try:
            # 處理期間新排進來的也一併做完
            while (await run_pending(get_session_context, ai)):
                pass
        except Exception:
            logger.exception("AI parse worker crashed")

    _task = asyncio.create_task(run())
    return True


async def ai_items_by_switch(
    session: AsyncSession, maintenance_id: str,
) -> dict[str, dict[str, Any]]:
    """目前用的資料裡，哪些是 AI 解析出來的（不是一般解析器）。

    Returns:
        {資料表裡的設備名稱: {"device_id": id, "items": {項目, ...}}}
    """
    rows = (
        await session.execute(
            select(
                LatestCollectionBatch.switch_hostname,
                LatestCollectionBatch.device_id,
                LatestCollectionBatch.collection_type,
            )
            .join(
                AiParseJob,
                (AiParseJob.saved_batch_id == LatestCollectionBatch.batch_id)
                & (AiParseJob.api_name == LatestCollectionBatch.collection_type),
            )
            .where(LatestCollectionBatch.maintenance_id == maintenance_id)
            .distinct()
        )
    ).all()
    result: dict[str, dict[str, Any]] = {}
    for name, device_id, api_name in rows:
        entry = result.setdefault(name, {"device_id": device_id, "items": set()})
        entry["items"].add(api_name)
    return result


async def job_states(
    session: AsyncSession, device_id: int, batch_ids: dict[str, int],
) -> dict[str, dict[str, Any]]:
    """明細頁用：每個項目是不是 AI 解析的、是不是還在等 AI。"""
    states: dict[str, dict[str, Any]] = {}
    rows = (
        await session.execute(
            select(
                AiParseJob.api_name, AiParseJob.status,
                AiParseJob.saved_batch_id, AiParseJob.error,
            )
            .where(AiParseJob.device_id == device_id)
            .order_by(AiParseJob.id)
        )
    ).all()
    for api_name, status, saved_batch_id, error in rows:
        state = states.setdefault(api_name, {"parsed_by_ai": False, "ai_status": None})
        state["ai_status"] = status if status in ("pending", "failed") else None
        state["ai_error"] = error if status == "failed" else None
        if saved_batch_id is not None and saved_batch_id == batch_ids.get(api_name):
            state["parsed_by_ai"] = True
    return states
