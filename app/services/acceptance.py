"""
驗收的總計算：首頁和驗收報告都從這裡拿結果。

分成兩塊，各自有自己的通過率：

- 設備驗收：只看「維修後還存在」的設備（Device.in_acceptance 且未下線）。
  每個項目、每個驗收單位有三種狀態：
      pass     通過
      fail     不通過
      pending  還不能判定（沒資料、等 AI、等使用者確認、輸出裡沒有門檻）
  通過率 = pass / 全部，pending 不算通過也不算失敗。
- 比對（Client 驗收）：以 MAC 為準看維修前後的變化（規則在 case_service）。

使用者不需要逐台設定期望：
    版本           每個型號一條標準（version_check）
    UPLINK / PC    在系統撈到的連線上打勾確認（links）
    其餘           設備自己回報的狀態、模組自己的門檻、和第一次撈到的值比較
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import roles
from app.db.models import (
    AiParseJob,
    Case,
    ClientRecord,
    CollectionBatch,
    Device,
    InterfaceErrorRecord,
    LatestCollectionBatch,
    MaintenanceConfig,
)
from app.services import auto_collect, device_data, links, version_check
from app.core.enums import CaseStatus
from app.services.ai_client import get_ai_client
from app.services.case_service import (
    MISSING_FLAG,
    VERDICT_FAIL,
    VERDICT_MOVED,
    VERDICT_PENDING,
    change_verdict,
)

PASS = "pass"
FAIL = "fail"
PENDING = "pending"

# 首頁卡片的順序
CHECKS: tuple[tuple[str, str], ...] = (
    ("ping", "設備 Ping"),
    ("version", "版本"),
    ("uplink", "UPLINK"),
    ("transceiver", "光模組"),
    ("power", "電源"),
    ("fan", "風扇"),
    ("error_count", "介面錯誤"),
)
CHECK_KEYS = frozenset(key for key, _ in CHECKS)

_ERROR_COUNTERS = (
    # SNMP 撈到的是「輸入錯誤 + 輸出錯誤」的總和，存在 crc_errors 欄位裡
    ("crc_errors", "錯誤數"), ("input_errors", "輸入錯誤"), ("output_errors", "輸出錯誤"),
)
_MAX_REASONS = 5  # 一台設備列出的問題上限，其餘以「…等 N 項」帶過


def _join(problems: list[str]) -> str:
    shown = "；".join(problems[:_MAX_REASONS])
    if len(problems) > _MAX_REASONS:
        shown += f"…等 {len(problems)} 項"
    return shown


AI_JUDGED = "AI 判定"   # 結論是 AI 下的（版本是不是完全等於標準）
AI_PARSED = "AI 解析"   # 資料是 AI 從設備輸出讀出來的（判定仍照規則）


def _unit(device: Device, state: str, reason: str = "", part: str = "") -> dict[str, Any]:
    """一個驗收單位。part 是細項（哪個介面、哪顆電源）；整台一個單位的是空字串。"""
    return {
        "device_id": device.id,
        "device": links.device_label(device),
        "ip": device.ip_address,
        "part": part,
        "state": state,
        "reason": reason,
        "ai": "",  # 這個結果有沒有用到 AI：AI_JUDGED / AI_PARSED / ""
    }


_DIGITS = re.compile(r"(\d+)")


def natural(text: str) -> list[Any]:
    """Eth1/2 排在 Eth1/10 前面。"""
    return [int(t) if t.isdigit() else t.lower() for t in _DIGITS.split(text or "")]


def unit_key(unit: dict[str, Any]) -> str:
    return f"{unit['device_id']}:{unit.get('part') or ''}"


def ignore_mark(check: str, part: str = "") -> str:
    """存在 Device.ignored_checks 裡的寫法：整台是項目名稱，細項是「項目:細項」。"""
    return f"{check}:{part}" if part else check


def track_mark(check: str, part: str = "") -> str:
    """關注（固定排在最上面）也記在 Device.ignored_checks：「track@項目:細項」。"""
    return f"track@{ignore_mark(check, part)}"


def _with_ai(unit: dict[str, Any], label: str) -> dict[str, Any]:
    unit["ai"] = label
    return unit


def _stale(device: Device, entry: dict[str, Any], *api_names: str) -> bool:
    """這台設備這個項目這次沒有撈到：留著的是舊資料，不能拿來判定。"""
    return device.is_reachable is False or _unreadable(device) or bool(
        set(api_names) & set(entry["failed_items"])
    )


def _unreadable(device: Device) -> bool:
    """這一輪根本沒有去撈它：讀不到（SNMP / API 都不通），或撈取當時連不到。

    撈取時連不到、之後 Ping 又通了的也算：手上的還是出事前的舊資料。
    """
    return device.probe_status in ("no_access", "unconfirmed", "unreachable")


def _no_data(device: Device, entry: dict[str, Any], *api_names: str) -> dict[str, Any]:
    if device.is_reachable is False:
        return _unit(device, PENDING, "設備連不到，無法判定")
    if device.probe_status == "unreachable":
        return _unit(device, PENDING, "上一次撈取時連不到，等下一次撈取才能判定")
    if _unreadable(device):
        return _unit(device, PENDING, "Ping 得到但讀不到設備（SNMP 不通），無法判定")
    if set(api_names) & set(entry["failed_items"]):
        return _unit(device, PENDING, "這次撈取失敗，無法判定")
    return _unit(device, PENDING, "還沒撈到資料")


# ── 各項目 ───────────────────────────────────────────────────────

def _ping(device: Device) -> dict[str, Any]:
    if device.is_reachable is True:
        return _unit(device, PASS)
    if device.is_reachable is False:
        return _unit(device, FAIL, "Ping 不到")
    return _unit(device, PENDING, "還沒 Ping 過")


def _version(
    device: Device, entry: dict[str, Any], check: dict[str, Any] | None,
    has_standard: bool,
) -> dict[str, Any] | None:
    """None = 這個型號沒有設標準，不列入驗收。"""
    if not has_standard:
        return None
    if not entry["version"] or _stale(device, entry, "get_version"):
        return _no_data(device, entry, "get_version")
    if check is None:
        return None
    verdict = check["verdict"]
    detail = f"目前 {entry['version']}，標準 {check['standard']}"
    ai = AI_JUDGED if check.get("source") == "ai" else ""
    # 有人按過「算符合 / 算不符合」：畫面上可以取消
    manual = check.get("source") == "human"
    if verdict == version_check.MATCH:
        # 通過的也帶著比對內容：使用者要能看到是拿什麼和什麼比，不同意可以改判
        return {**_with_ai(_unit(device, PASS), ai), "detail": detail, "manual": manual}
    if verdict == version_check.MISMATCH:
        reason = check.get("reason")
        return {
            **_with_ai(
                _unit(device, FAIL, f"{detail}（{reason}）" if reason else detail), ai,
            ),
            "manual": manual,
        }
    if verdict == version_check.PENDING:
        return _unit(device, PENDING, f"等待 AI 判定：{detail}")
    # AI 沒把握的那幾題：把它的看法一起給人參考
    hint = check.get("reason") if check.get("source") == "ai" else ""
    return _unit(device, PENDING, f"待確認：{detail}（{hint}）" if hint else f"待確認：{detail}")


def _healthy_units(
    device: Device, entry: dict[str, Any], key: str, api_name: str, noun: str,
    first_ok: int | None = None,
) -> list[dict[str, Any]]:
    """電源 / 風扇：每一個各算一個單位，回報正常就通過。

    空槽與不提供狀態的零件不列入，所以被拔掉的那一顆只會讓數量變少 —
    靠 first_ok（這台設備第一次撈到時正常的數量）才看得出來，另外算一個
    「數量」單位。
    """
    from app.core.config import settings

    value = entry[key]
    if value is None or _stale(device, entry, api_name):
        return [_no_data(device, entry, api_name)]
    if value["total"] == 0:
        return [_unit(device, PENDING, f"設備沒有回報任何{noun}")]
    healthy = settings.operational_healthy_set
    units: list[dict[str, Any]] = []
    seen: Counter[str] = Counter()
    for part, status in entry.get(f"{key}_units") or []:
        if status.lower() in device_data.NOT_COUNTED:
            continue
        seen[part] += 1
        name = part if seen[part] == 1 else f"{part} #{seen[part]}"
        if status.lower() in healthy:
            units.append(_unit(device, PASS, part=name))
        else:
            units.append(_unit(device, FAIL, f"狀態 {status or '不明'}", part=name))
    # 壞掉的那幾顆上面已經各自列了；這裡只管「整顆不見了」的
    broken = sum(1 for u in units if u["state"] == FAIL)
    if first_ok is not None and value["ok"] + broken < first_ok:
        units.append(_unit(
            device, FAIL,
            f"正常的{noun}第一次撈到時有 {first_ok} 個，目前 {value['ok']} 個", part="數量",
        ))
    return units or [_unit(device, PASS)]


async def _first_healthy(
    session: AsyncSession, maintenance_id: str, api_name: str,
) -> dict[int, int]:
    """每台設備（目前這一台實體）第一次撈到時，有幾個零件是正常的。"""
    from app.core.config import settings
    from app.repositories.typed_records import TYPED_REPO_MAP

    latest = (
        await session.execute(
            select(LatestCollectionBatch.device_id, LatestCollectionBatch.identity_id).where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.collection_type == api_name,
                LatestCollectionBatch.device_id.is_not(None),
                LatestCollectionBatch.identity_id.is_not(None),
            )
        )
    ).all()
    identity_ids = {identity_id for _, identity_id in latest}
    if not identity_ids:
        return {}
    first_of = dict(
        (
            await session.execute(
                select(CollectionBatch.identity_id, func.min(CollectionBatch.id))
                .where(
                    CollectionBatch.collection_type == api_name,
                    CollectionBatch.identity_id.in_(identity_ids),
                    # 剛開機還沒回報任何零件的那一次不能當基準
                    CollectionBatch.item_count > 0,
                )
                .group_by(CollectionBatch.identity_id)
            )
        ).all()
    )
    model = TYPED_REPO_MAP[api_name].model
    healthy = settings.operational_healthy_set
    ok_in: dict[int, int] = dict.fromkeys(first_of.values(), 0)
    for batch_id, status, count in (
        await session.execute(
            select(model.batch_id, model.status, func.count(model.id))
            .where(model.batch_id.in_(list(first_of.values())))
            .group_by(model.batch_id, model.status)
        )
    ).all():
        if (status or "").lower() in healthy:
            ok_in[batch_id] += count
    return {
        device_id: ok_in[first_of[identity_id]]
        for device_id, identity_id in latest if identity_id in first_of
    }


def _transceiver_units(
    device: Device, entry: dict[str, Any], waiting_ai: bool,
) -> list[dict[str, Any]]:
    """光模組：一個介面一個單位，用模組自己的門檻判。"""
    units = _transceiver_verdicts(device, entry, waiting_ai)
    if "get_gbic_details" in entry.get("ai_items", ()):
        for unit in units:
            unit["ai"] = AI_PARSED
    return units


def _transceiver_verdicts(
    device: Device, entry: dict[str, Any], waiting_ai: bool,
) -> list[dict[str, Any]]:
    if _stale(device, entry, "get_gbic_details"):
        return [_no_data(device, entry, "get_gbic_details")]
    if entry["transceivers"] is None:
        if waiting_ai:
            return [_unit(device, PENDING, "等待 AI 解析")]
        return [_no_data(device, entry, "get_gbic_details")]
    modules = entry.get("transceiver_units") or {}
    if not modules:
        if waiting_ai:
            return [_unit(device, PENDING, "等待 AI 解析")]
        return [_unit(device, PASS)]
    units = []
    for interface in sorted(modules, key=natural):
        issues = modules[interface]
        if issues:
            units.append(_unit(device, FAIL, "；".join(issues), part=interface))
        elif issues is None:
            units.append(_unit(
                device, PENDING,
                "等待 AI 解析" if waiting_ai else "沒有門檻或告警資訊，無法判定",
                part=interface,
            ))
        elif waiting_ai:
            # 一般解析器說正常，但各型號格式不一：AI 核對完才算數
            units.append(_unit(device, PENDING, "等待 AI 核對", part=interface))
        else:
            units.append(_unit(device, PASS, part=interface))
    return units


def _counters_of(record: InterfaceErrorRecord) -> dict[str, int]:
    return {column: getattr(record, column) or 0 for column, _ in _ERROR_COUNTERS}


def error_growth(
    base: dict[str, dict[str, int]], now: dict[str, dict[str, int]],
) -> list[str]:
    """和基準比，哪些介面的錯誤計數增加了（一個介面一句）。"""
    return [f"{interface} {text}" for interface, text in error_growth_parts(base, now).items()]


def error_growth_parts(
    base: dict[str, dict[str, int]], now: dict[str, dict[str, int]],
) -> dict[str, str]:
    """和基準比，哪些介面的錯誤計數增加了：{介面: "錯誤數 +3、輸入錯誤 +1"}。

    - 基準裡沒有的介面當成 0：撈取時計數是 0 的介面不會存下來，所以
      「原本乾淨、後來出現錯誤」的介面在基準裡是找不到的。
    - 現在的計數比基準小：設備重開機讓計數歸零過，歸零後累積的全部算新增。
    """
    problems: dict[str, str] = {}
    for interface, counters in sorted(now.items()):
        before = base.get(interface, {})
        grown = []
        for column, label in _ERROR_COUNTERS:
            value, start = counters.get(column, 0), before.get(column, 0)
            added = value - start if value >= start else value
            if added > 0:
                grown.append(f"{label} +{added}")
        if grown:
            problems[interface] = "、".join(grown)
    return problems


async def _latest_error_counters(
    session: AsyncSession, maintenance_id: str,
) -> dict[int, tuple[int | None, int, dict[str, dict[str, int]]]]:
    """每台設備最新一次的錯誤計數：{device_id: (identity_id, batch_id, {介面: 計數})}。"""
    latest = (
        await session.execute(
            select(
                LatestCollectionBatch.device_id,
                LatestCollectionBatch.identity_id,
                LatestCollectionBatch.batch_id,
            ).where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.collection_type == "get_error_count",
                LatestCollectionBatch.device_id.is_not(None),
            )
        )
    ).all()
    counters = await _counters_by_batch(session, {batch_id for _, _, batch_id in latest})
    return {
        device_id: (identity_id, batch_id, counters.get(batch_id, {}))
        for device_id, identity_id, batch_id in latest
    }


async def _counters_by_batch(
    session: AsyncSession, batch_ids: set[int],
) -> dict[int, dict[str, dict[str, int]]]:
    found: dict[int, dict[str, dict[str, int]]] = {}
    if not batch_ids:
        return found
    records = (
        await session.execute(
            select(InterfaceErrorRecord).where(InterfaceErrorRecord.batch_id.in_(batch_ids))
        )
    ).scalars().all()
    for record in records:
        found.setdefault(record.batch_id, {})[record.interface_name] = _counters_of(record)
    return found


async def error_growth_by_device(
    session: AsyncSession, maintenance_id: str, devices: list[Device],
    _parts: dict[int, tuple[dict[str, str], str, list[str]]] | None = None,
) -> dict[int, tuple[list[str], str]]:
    """每台設備：和基準比，哪些介面的錯誤計數增加了。

    基準是使用者按「重新起算」時存下的計數；沒按過（或設備已換成另一台
    實體）就是這台設備第一次撈到的那一筆。

    Returns:
        {device_id: ([..問題..], "比…時增加")}；沒撈過的設備不在裡面。
    """
    latest = await _latest_error_counters(session, maintenance_id)
    if not latest:
        return {}

    identity_ids = {identity_id for identity_id, _, _ in latest.values() if identity_id}
    first_of: dict[int, int] = {}
    if identity_ids:
        first_of = dict(
            (
                await session.execute(
                    select(CollectionBatch.identity_id, func.min(CollectionBatch.id))
                    .where(
                        CollectionBatch.collection_type == "get_error_count",
                        CollectionBatch.identity_id.in_(identity_ids),
                    )
                    .group_by(CollectionBatch.identity_id)
                )
            ).all()
        )
    first_counters = await _counters_by_batch(session, set(first_of.values()))
    rebased = {d.id: d.error_baseline for d in devices if d.error_baseline}

    result: dict[int, tuple[list[str], str]] = {}
    for device_id, (identity_id, batch_id, now) in latest.items():
        marker = rebased.get(device_id)
        if marker and marker.get("identity_id") == identity_id:
            base = marker.get("counters") or {}
            since = f"比重新起算時（{_local_time(marker.get('at'))}）增加"
        else:
            base = first_counters.get(first_of.get(identity_id, batch_id), {})
            since = "比第一次撈到時增加"
        result[device_id] = (error_growth(base, now), since)
        if _parts is not None:
            _parts[device_id] = (error_growth_parts(base, now), since, sorted(now, key=natural))
    return result


async def error_units_by_device(
    session: AsyncSession, maintenance_id: str, devices: list[Device],
) -> dict[int, tuple[dict[str, str], str, list[str]]]:
    """每台設備：({介面: 增加了什麼}, "比…時增加", [有錯誤計數的介面])。"""
    found: dict[int, tuple[dict[str, str], str, list[str]]] = {}
    await error_growth_by_device(session, maintenance_id, devices, _parts=found)
    return found


def _local_time(value: str | None) -> str:
    from datetime import datetime, timezone

    from app.core.timezone import get_app_timezone

    if not value:
        return ""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(get_app_timezone()).strftime("%m/%d %H:%M")


async def reset_error_baseline(
    session: AsyncSession,
    maintenance_id: str,
    device_ids: list[int] | None,
    username: str | None,
) -> int:
    """「重新起算」：把這些設備現在的錯誤計數存成新的基準。

    device_ids=None 表示這個專案所有列入驗收的設備。只處理撈得到資料的設備。
    """
    from datetime import datetime, timezone

    devices = (
        await session.execute(
            select(Device).where(
                Device.maintenance_id == maintenance_id, Device.in_acceptance.is_(True),
            )
        )
    ).scalars().all()
    latest = await _latest_error_counters(session, maintenance_id)
    from app.services import links

    failed = await links._failed_items(
        session, maintenance_id, {d.id: d for d in devices},
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    wanted = None if device_ids is None else set(device_ids)
    updated = 0
    for device in devices:
        if (wanted is not None and device.id not in wanted) or device.id not in latest:
            continue
        if (
            device.is_reachable is False or _unreadable(device)
            or "get_error_count" in failed.get(device.id, ())
        ):
            continue  # 這次沒撈到的設備手上只有舊計數，不能當成「現在」的基準
        identity_id, _, counters = latest[device.id]
        device.error_baseline = {
            "identity_id": identity_id, "at": now, "by": username, "counters": counters,
        }
        updated += 1
    await session.flush()
    return updated


async def _waiting_ai(
    session: AsyncSession, maintenance_id: str,
) -> dict[int, set[str]]:
    rows = await session.execute(
        select(AiParseJob.device_id, AiParseJob.api_name).where(
            AiParseJob.maintenance_id == maintenance_id,
            AiParseJob.status == "pending",
        )
    )
    waiting: dict[int, set[str]] = {}
    for device_id, api_name in rows.all():
        waiting.setdefault(device_id, set()).add(api_name)
    return waiting


async def client_acceptance(
    session: AsyncSession, maintenance_id: str,
) -> dict[str, Any]:
    """以 MAC 為準的驗收：沒變化 / 只換位置（通過但提示）/ 不通過。

    另外回報三個讓使用者知道現況的數字（不另外影響通過率）：
    missing = 消失（已算在不通過裡）、uncertain = 位置不確定、no_ip = 沒有 IP。
    """
    rows = (
        await session.execute(
            # 略過的照常監控，但不算在驗收裡（另外記在 ignored）
            select(
                Case.client_id, Case.change_flags, Case.last_ping_reachable, Case.status,
            ).where(
                Case.maintenance_id == maintenance_id,
            )
        )
    ).all()
    result = {
        "total": 0, "ignored": 0, "ok": 0, "moved": 0, "fail": 0,
        # 要人看一下的：Ping 得到但指標和基準不一樣，或從來沒有 Ping 通過
        "pending": 0,
        "missing": 0, "uncertain": 0, "no_ip": 0,
        # 跑到這批設備以外的（已算在不通過裡）
        "outside": 0,
        # 通過，但有指標從基準到現在都沒有值（可能是一直沒撈到）
        "blank": 0,
        # ACL 或 IP 是 AI 從設備輸出解析出來的 Client 數
        "ai": 0,
        # 小助手提醒的不通過／待確認（略過的本來就不算，和上面的數字一樣）
        "open": {"fail": 0, "pending": 0},
    }
    failing: list[int] = []
    counted: set[int] = set()
    for client_id, stored, ping, case_status in rows:
        if case_status == CaseStatus.IGNORED:
            result["ignored"] += 1
            continue
        skipped = False
        counted.add(client_id)
        result["total"] += 1
        # Ping 一直在更新，兩次撈取之間也會變：和「客戶端」頁一樣用現在的結果，
        # 不用上一次撈取時存下來的
        flags = dict(stored or {})
        verdict = change_verdict(flags, ping)
        if verdict == VERDICT_FAIL:
            result["fail"] += 1
            if not skipped:
                result["open"]["fail"] += 1
                failing.append(client_id)
        elif verdict == VERDICT_PENDING:
            result["pending"] += 1
            result["open"]["pending"] += not skipped
        elif verdict == VERDICT_MOVED:
            result["moved"] += 1
            result["blank"] += bool(flags.get("_blank"))
        else:
            result["ok"] += 1
            result["blank"] += bool(flags.get("_blank"))
        if flags.get(MISSING_FLAG):
            result["missing"] += 1
        if flags.get("outside"):
            result["outside"] += 1

    if counted:
        newest = (
            select(func.max(ClientRecord.id))
            .where(
                ClientRecord.maintenance_id == maintenance_id,
                ClientRecord.client_id.is_not(None),
            )
            .group_by(ClientRecord.client_id)
        )
        for client_id, ip, data in (
            await session.execute(
                select(
                    ClientRecord.client_id, ClientRecord.ip_address,
                    ClientRecord.parsed_data,
                ).where(ClientRecord.id.in_(newest))
            )
        ).all():
            if client_id not in counted:
                continue
            if not ip:
                result["no_ip"] += 1
            if isinstance(data, dict) and data.get("location") == "uncertain":
                result["uncertain"] += 1
            if isinstance(data, dict) and data.get("ai"):
                result["ai"] += 1

    # 「是哪幾個不通過」的指紋：小助手用來分辨是不是同一批
    result["fail_sig"] = (
        hashlib.sha1(",".join(map(str, sorted(failing))).encode()).hexdigest()[:12]
        if failing else ""
    )
    passed = result["ok"] + result["moved"]
    result["pass_count"] = passed
    result["pass_rate"] = _rate(passed, result["total"])
    return result


def _iso_utc(value: datetime | None) -> str | None:
    """資料庫裡的時間是不帶時區的 UTC；交給前端時標明，免得被當成本地時間。"""
    return value.isoformat(timespec="seconds") + "Z" if value else None


def _rate(passed: int, total: int) -> int:
    return math.floor(passed / total * 100) if total else 0


def _status(total: int, failed: int, pending: int, rate: int) -> str:
    """卡片顏色：no-data / success / pending / error。"""
    if total == 0:
        return "no-data"
    if failed == 0:
        return "pending" if pending else "success"
    # 有不通過就是紅的：通過率再高，那幾台還是要處理
    return "error"


def _tally(units: list[dict[str, Any]], ignored_of: dict[int, set[str]], key: str) -> dict[str, Any]:
    """一個項目的統計。被使用者忽略的不通過 / 待判定算通過。

    忽略可以是整台（這台的這個項目都不看），也可以只是一個細項（某個介面）。
    """
    passed = failed = pending = ignored = 0
    items: list[dict[str, Any]] = []
    passing: list[dict[str, Any]] = []
    ai_count = sum(1 for unit in units if unit.get("ai"))
    for unit in units:
        marks = ignored_of.get(unit["device_id"], set())
        part = unit.get("part") or ""
        unit["tracked"] = track_mark(key, part) in marks
        unit["ignored"] = unit["state"] != PASS and (
            key in marks or ignore_mark(key, part) in marks
        )
        if unit["state"] == PASS:
            passed += 1
            passing.append(unit)
            continue
        items.append(unit)
        if unit["ignored"]:
            ignored += 1
            passed += 1
        elif unit["state"] == FAIL:
            failed += 1
        else:
            pending += 1
    total = len(units)
    rate = _rate(passed, total)
    # 關注的固定在最上面（略過的還是最後）
    items.sort(key=lambda u: (
        u["ignored"], not u["tracked"], u["state"] != FAIL, u["device"].lower(),
        natural(u.get("part") or ""),
    ))
    passing.sort(key=lambda u: (
        not u["tracked"], u["device"].lower(), natural(u.get("part") or ""),
    ))
    return {
        "total_count": total,
        "pass_count": passed,
        "fail_count": failed,
        "pending_count": pending,
        "ignored_count": ignored,
        # 結果有用到 AI 的單位數（含通過的）
        "ai_count": ai_count,
        "pass_rate": rate,
        "status": _status(total, failed, pending, rate),
        "items": items,
        # 通過的單位：報告和匯出要列出每台設備的結果
        "passed": passing,
    }


async def evaluate(session: AsyncSession, maintenance_id: str) -> dict[str, Any]:
    """整個專案的驗收結果。"""
    devices = (
        await session.execute(
            select(Device)
            .where(Device.maintenance_id == maintenance_id)
            .order_by(Device.id)
        )
    ).scalars().all()
    scope = [d for d in devices if d.in_acceptance]
    by_id = {d.id: d for d in scope}

    summary = await device_data.inventory_summary(session, maintenance_id)
    standards = await version_check.get_standards(session, maintenance_id)
    version_checks = await version_check.check_versions(
        session,
        maintenance_id,
        {d.id: summary[d.id]["version"] for d in scope},
        ai_enabled=get_ai_client().enabled,
    )
    if any(c and c["verdict"] == version_check.PENDING for c in version_checks.values()):
        version_check.ensure_judging(maintenance_id)
    growth = await error_units_by_device(session, maintenance_id, scope)
    first_power = await _first_healthy(session, maintenance_id, "get_power")
    first_fan = await _first_healthy(session, maintenance_id, "get_fan")
    waiting = await _waiting_ai(session, maintenance_id)
    uplink_view = await links.uplink_overview(session, maintenance_id)

    units: dict[str, list[dict[str, Any]]] = {key: [] for key, _ in CHECKS}
    models_without_standard: set[str] = set()
    for device in scope:
        entry = summary[device.id]
        units["ping"].append(_ping(device))

        has_standard = bool(version_check.standard_for(standards, device.model))
        if not has_standard and device.model:
            models_without_standard.add(device.model)
        version = _version(
            device, entry, version_checks.get(device.id), has_standard,
        )
        if version is not None:
            units["version"].append(version)

        # 光模組、電源、風扇、介面錯誤：一個介面（一顆零件）一個驗收單位
        units["transceiver"].extend(
            _transceiver_units(
                device, entry, "get_gbic_details" in waiting.get(device.id, set()),
            )
        )
        units["power"].extend(_healthy_units(
            device, entry, "power", "get_power", "電源", first_power.get(device.id),
        ))
        units["fan"].extend(_healthy_units(
            device, entry, "fan", "get_fan", "風扇", first_fan.get(device.id),
        ))

        grown = growth.get(device.id)
        if grown is None or _stale(device, entry, "get_error_count"):
            units["error_count"].append(_no_data(device, entry, "get_error_count"))
        elif not grown[2]:
            units["error_count"].append(_unit(device, PASS))
        else:
            for interface in grown[2]:
                added = grown[0].get(interface)
                units["error_count"].append(
                    _unit(device, FAIL, f"{grown[1]}：{added}", part=interface) if added
                    else _unit(device, PASS, part=interface)
                )

    # UPLINK：看的是「這台有沒有兩條在用的上行」，所以一台設備一個單位
    for entry in uplink_view["devices"]:
        units["uplink"].append({
            "device_id": entry["device_id"], "device": entry["device"],
            "ip": entry["ip"], "part": "", "state": entry["state"],
            "reason": entry["reason"],
        })

    ignored_of = {d.id: set(d.ignored_checks or []) for d in scope}
    checks: dict[str, Any] = {}
    overall = {"total_count": 0, "pass_count": 0, "fail_count": 0, "pending_count": 0}
    for key, title in CHECKS:
        checks[key] = {"title": title, **_tally(units[key], ignored_of, key)}
        for field in overall:
            overall[field] += checks[key][field]
    overall["pass_rate"] = _rate(overall["pass_count"], overall["total_count"])
    overall["status"] = _status(
        overall["total_count"], overall["fail_count"],
        overall["pending_count"], overall["pass_rate"],
    )

    link_counts = {
        **links.counts(uplink_view["devices"]),
        # 和 Gateway 是一對卻沒被標成 Gateway 的設備：兩台都要標
        "unmarked_gateways": uplink_view["unmarked_gateways"],
    }
    models = {d.model for d in scope if d.model}
    last_full = await auto_collect.last_full_collect(session, maintenance_id)
    maintenance = (
        await session.execute(
            select(MaintenanceConfig).where(
                MaintenanceConfig.maintenance_id == maintenance_id,
            )
        )
    ).scalars().first()
    return {
        "maintenance_id": maintenance_id,
        "devices": {
            "in_scope": len(scope),
            "not_in_scope": len(devices) - len(scope),
        },
        "checks": checks,
        "overall": overall,
        "clients": await client_acceptance(session, maintenance_id),
        "setup": {
            "version": {
                "models": len(models),
                "models_without_standard": sorted(models_without_standard),
            },
            "links": link_counts,
            # 沒有 Router 就撈不到 ARP，Client 會沒有 IP
            # 只算驗收範圍內的：Gateway 也汰換時，舊的兩台移出驗收後，
            # 新的兩台沒標就會提醒
            "gateways": sum(1 for d in scope if d.is_gateway),
            # 標成 Router、角色卻不是 RT 的
            "gateways_wrong_role": sorted(
                d.hostname or d.ip_address for d in scope
                if d.is_gateway and not roles.can_be_gateway(d.hostname)
            ),
            # 版本、電源、風扇、光模組、介面錯誤、UPLINK 的結果是這個時間撈的
            "last_full_collect": _iso_utc(last_full),
            # 設備清單動過之後還沒重撈：這些結果是異動前的
            "list_changed": auto_collect.list_changed_since(maintenance, last_full),
            # 看起來被換掉的舊設備：提示使用者一鍵移出驗收（系統不自動排除）
            "replaced": sorted(
                [
                    *await replaced_candidates(session, maintenance_id, scope),
                    *await links.replaced_gateways(session, maintenance_id),
                ],
                key=lambda r: r["hostname"],
            ),
            "ai": {
                "enabled": get_ai_client().enabled,
                "waiting_parse": sum(len(v) for v in waiting.values()),
                "waiting_version": sum(
                    1 for c in version_checks.values()
                    if c and c["verdict"] == version_check.PENDING
                ),
            },
        },
    }


async def replaced_candidates(
    session: AsyncSession, maintenance_id: str, scope: list[Device],
) -> list[dict[str, Any]]:
    """列入驗收、但看起來已經被換掉的設備。

    條件：以前讀得到它（有序號）、現在 Ping 不通，而且以前接在它身上的
    Client 至少一半已經出現在別台設備上。只是提示 — 也可能是真的故障，
    所以由使用者確認，系統不自動排除。
    """
    from app.services import client_timeline

    down = {
        d.hostname: d for d in scope
        if d.is_reachable is False and d.current_serial and d.hostname
    }
    if not down:
        return []
    times = await client_timeline.snapshot_times(session, maintenance_id)
    if len(times) < 2:
        return []

    former: dict[str, set[int]] = {name: set() for name in down}
    for client_id, name in (
        await session.execute(
            select(ClientRecord.client_id, ClientRecord.switch_hostname)
            .where(
                ClientRecord.maintenance_id == maintenance_id,
                ClientRecord.client_id.isnot(None),
                ClientRecord.switch_hostname.in_(list(down)),
                ClientRecord.collected_at.in_(times[:-1]),
            )
            .distinct()
        )
    ).all():
        former[name].add(client_id)
    client_ids = set().union(*former.values())
    if not client_ids:
        return []
    now_on = dict(
        (
            await session.execute(
                select(ClientRecord.client_id, ClientRecord.switch_hostname).where(
                    ClientRecord.maintenance_id == maintenance_id,
                    ClientRecord.client_id.in_(client_ids),
                    ClientRecord.collected_at == times[-1],
                )
            )
        ).all()
    )

    found = []
    for name, device in down.items():
        clients = former[name]
        moved = sum(1 for c in clients if now_on.get(c) not in (None, name))
        if moved and moved * 2 >= len(clients):
            found.append({
                "device_id": device.id, "hostname": name, "ip": device.ip_address,
                "clients": len(clients), "moved": moved,
                "reason": f"{len(clients)} 個客戶端中 {moved} 個已在別台設備",
            })
    return sorted(found, key=lambda f: f["hostname"])


def by_device(check: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """把一個項目的細項收回「一台設備一個結果」（報告的設備清單、提醒用）。

    沒被略過的細項裡有不通過就是不通過，否則有待確認就是待確認，其餘通過；
    原因是那幾個細項的原因接起來。全部都被略過的算略過。
    """
    grouped: dict[int, list[dict[str, Any]]] = {}
    for unit in (*check["items"], *check["passed"]):
        grouped.setdefault(unit["device_id"], []).append(unit)
    result: dict[int, dict[str, Any]] = {}
    for device_id, units in grouped.items():
        active = [u for u in units if not u.get("ignored")]
        failed = [u for u in active if u["state"] == FAIL]
        waiting = [u for u in active if u["state"] == PENDING]
        shown = failed or waiting
        state = FAIL if failed else PENDING if waiting else PASS
        skipped = [u for u in units if u.get("ignored")]
        if not shown and skipped:
            # 有問題的都被略過了：照略過的那幾個寫
            shown, state = skipped, skipped[0]["state"]
        first = units[0]
        result[device_id] = {
            "device_id": device_id, "device": first["device"], "ip": first["ip"],
            "part": "", "state": state,
            "reason": _join([
                f"{u['part']}：{u['reason']}" if u.get("part") else u["reason"]
                for u in shown if u["reason"]
            ]),
            "detail": next((u["detail"] for u in units if u.get("detail")), ""),
            "ai": next((u["ai"] for u in units if u.get("ai")), ""),
            "ignored": bool(skipped) and not (failed or waiting),
            "parts": len(units),
        }
    return result


TABS = ("fail", "pending", "passed", "skipped", "all")
_IN_TAB = {
    "pending": lambda u: not u["ignored"] and u["state"] == PENDING,
    "fail": lambda u: not u["ignored"] and u["state"] == FAIL,
    "passed": lambda u: u["state"] == PASS,
    "skipped": lambda u: bool(u["ignored"]),
    "all": lambda u: True,
}


def select_units(
    check: dict[str, Any], tab: str = "", search: str = "",
) -> tuple[str, dict[str, int], list[dict[str, Any]]]:
    """明細那一頁要列的單位：先照搜尋字（設備、IP、細項、原因）篩，再分頁籤。

    tab 沒給：有不通過先看不通過，沒有就看待確認，都沒有才是已通過。
    Returns: (實際的頁籤, 每個頁籤的數量, 這個頁籤的單位)
    """
    term = search.strip().lower()
    units = [
        u for u in (*check["items"], *check["passed"])
        if not term or any(
            term in str(u.get(field) or "").lower()
            for field in ("device", "ip", "part", "reason", "detail")
        )
    ]
    counts = {key: sum(1 for u in units if match(u)) for key, match in _IN_TAB.items()}
    if tab not in _IN_TAB:
        tab = "fail" if counts["fail"] else "pending" if counts["pending"] else "passed"
    shown = [u for u in units if _IN_TAB[tab](u)]
    # 「全部」是兩段接起來的：關注的要再提到最前面一次（其餘順序不變）
    shown.sort(key=lambda u: bool(u.get("ignored")) or not u.get("tracked"))
    return tab, counts, shown


async def set_ignored(
    session: AsyncSession, maintenance_id: str, check_key: str,
    targets: list[dict[str, Any]], ignored: bool,
    all_units: list[dict[str, Any]],
) -> int:
    """把這幾個單位略過（或取消略過）。回傳更動的單位數。呼叫的人負責 commit。

    targets：要改的單位；all_units：這個項目全部的單位（取消一個「整台略過」
    底下的細項時，要把同一台其他沒通過的細項改成各自略過）。
    """
    if check_key not in CHECK_KEYS:
        raise ValueError(f"不認得的驗收項目：{check_key}")
    by_device_id: dict[int, list[dict[str, Any]]] = {}
    for unit in targets:
        by_device_id.setdefault(unit["device_id"], []).append(unit)
    if not by_device_id:
        return 0
    # 同一台設備的略過清單是一個欄位：鎖住再改，兩個人同時改不同的介面才不會互蓋
    devices = (
        await session.execute(
            select(Device)
            .where(
                Device.maintenance_id == maintenance_id,
                Device.id.in_(sorted(by_device_id)),
            )
            .order_by(Device.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    changed = 0
    for device in devices:
        marks = list(device.ignored_checks or [])
        before = list(marks)
        for unit in by_device_id[device.id]:
            part = unit.get("part") or ""
            mark = ignore_mark(check_key, part)
            if ignored:
                # 細項只略過沒通過的；整台一個單位的（UPLINK…）隨時可以略過
                if (part and unit["state"] == PASS) or check_key in marks or mark in marks:
                    continue
                marks.append(mark)
                changed += 1
                continue
            if mark in marks:
                marks.remove(mark)
                changed += 1
            elif check_key in marks and part:
                # 原本是整台略過：拆成「其他沒通過的細項各自略過」，只放回這一個
                marks.remove(check_key)
                for other in all_units:
                    other_part = other.get("part") or ""
                    if (
                        other["device_id"] == device.id and other_part
                        and other_part != part and other["state"] != PASS
                    ):
                        marks.append(ignore_mark(check_key, other_part))
                changed += 1
        if marks != before:
            # 重新指派，JSON 欄位才會被標記為已變更
            device.ignored_checks = list(dict.fromkeys(marks)) or None
    await session.flush()
    return changed


async def set_tracked(
    session: AsyncSession, maintenance_id: str, check_key: str,
    targets: list[dict[str, Any]], tracked: bool,
) -> int:
    """關注（或取消關注）這幾個單位：關注的固定排在最上面。回傳更動的單位數。

    只影響排序，不影響判定。呼叫的人負責 commit。
    """
    if check_key not in CHECK_KEYS:
        raise ValueError(f"不認得的驗收項目：{check_key}")
    wanted: dict[int, list[str]] = {}
    for unit in targets:
        wanted.setdefault(unit["device_id"], []).append(unit.get("part") or "")
    if not wanted:
        return 0
    devices = (
        await session.execute(
            select(Device)
            .where(Device.maintenance_id == maintenance_id, Device.id.in_(sorted(wanted)))
            .order_by(Device.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().all()
    changed = 0
    for device in devices:
        marks = list(device.ignored_checks or [])
        before = list(marks)
        for part in wanted[device.id]:
            mark = track_mark(check_key, part)
            if tracked and mark not in marks:
                marks.append(mark)
                changed += 1
            elif not tracked and mark in marks:
                marks.remove(mark)
                changed += 1
        if marks != before:
            device.ignored_checks = list(dict.fromkeys(marks)) or None
    await session.flush()
    return changed


async def toggle_ignore(
    session: AsyncSession, device: Device, check: str,
) -> bool:
    """切換「這台設備的這個項目不驗收」。回傳切換後是否忽略。"""
    if check not in CHECK_KEYS:
        raise ValueError(f"不認得的驗收項目：{check}")
    current = list(device.ignored_checks or [])
    if check in current:
        current.remove(check)
    else:
        current.append(check)
    device.ignored_checks = current  # 重新指派，JSON 欄位才會被標記為已變更
    await session.flush()
    return check in current


def _summary_text(check: dict[str, Any]) -> str:
    if check["total_count"] == 0:
        return "沒有驗收項目"
    text = f"{check['pass_count']}/{check['total_count']} 通過"
    if check["fail_count"]:
        text += f"，{check['fail_count']} 不通過"
    if check["pending_count"]:
        text += f"，{check['pending_count']} 待確認"
    return text


async def shared_report(session: AsyncSession, maintenance_id: str) -> dict[str, Any]:
    """給畫面用的驗收結果：幾秒內大家共用同一份（見 app.core.shared）。只能讀，不能改它的內容。"""
    from app.core.config import settings
    from app.core.shared import shared

    return await shared(
        ("report", maintenance_id), settings.page_share_seconds,
        lambda: evaluate(session, maintenance_id),
    )


def summary_of(report: dict[str, Any]) -> dict[str, Any]:
    """首頁摘要：設備驗收各項目、Client 驗收、還沒完成的設定。"""
    indicators = {
        key: {
            "title": check["title"],
            "total_count": check["total_count"],
            "pass_count": check["pass_count"],
            "fail_count": check["fail_count"],
            "pending_count": check["pending_count"],
            "ignored_count": check["ignored_count"],
            "ai_count": check["ai_count"],
            "pass_rate": check["pass_rate"],
            "status": check["status"],
            "summary": _summary_text(check),
            "collection_errors": 0,
        }
        for key, check in report["checks"].items()
    }
    return {
        "maintenance_id": report["maintenance_id"],
        "indicators": indicators,
        "overall": report["overall"],
        "clients": report["clients"],
        "devices": report["devices"],
        "setup": report["setup"],
    }


async def dashboard_summary(session: AsyncSession, maintenance_id: str) -> dict[str, Any]:
    return summary_of(await shared_report(session, maintenance_id))
