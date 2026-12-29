"""
單台設備的「攤開」資料：把這台設備各類採集結果整理成一份，
供設備總覽頁和換機前後對照使用。
"""
from __future__ import annotations

import re

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.interfaces import normalize_interface_name
from app.db.models import (
    CollectionBatch,
    CollectionError,
    Device,
    DeviceIdentity,
    LatestCollectionBatch,
)
from app.parsers.protocols import unique_packages
from app.repositories.typed_records import TYPED_REPO_MAP
from app.services.device_collection import CLIENT_ITEMS, STATIC_ITEMS

# 這些欄位是儲存用的，不是設備資料
_INTERNAL_COLUMNS = frozenset(
    {"id", "batch_id", "maintenance_id", "switch_hostname", "collected_at"}
)
_NEIGHBOR_ITEMS = frozenset({"get_uplink_lldp", "get_uplink_cdp"})


_IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")


def short_name(name: str | None) -> str:
    """hostname 的比對鍵：去掉網域、不分大小寫。

    鄰居回報的名稱常帶網域後綴或大小寫不同（SW-01.example.com vs sw-01）。
    """
    text = (name or "").strip().lower()
    # 沒有名稱的設備用 IP 當標籤：IP 不是「主機.網域」，不能只留第一段
    if _IPV4.fullmatch(text):
        return text
    return text.split(".", 1)[0].strip()


def _row_dict(row: Any) -> dict[str, Any]:
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns
        if column.name not in _INTERNAL_COLUMNS
    }


async def identities_of(
    session: AsyncSession, device_id: int,
) -> list[DeviceIdentity]:
    """這個 IP 上出現過的每一台實體設備，現在這台排最前面。"""
    rows = (
        await session.execute(
            select(DeviceIdentity)
            .where(DeviceIdentity.device_id == device_id)
            .order_by(DeviceIdentity.is_current.desc(), DeviceIdentity.id.desc())
        )
    ).scalars().all()
    return list(rows)


async def _batches_for_identity(
    session: AsyncSession, identity: DeviceIdentity,
) -> dict[str, tuple[int, datetime, datetime | None]]:
    """每個項目該用哪一個批次：{項目: (batch_id, 資料時間, 最後確認時間)}。"""
    found: dict[str, tuple[int, datetime, datetime | None]] = {}

    if identity.is_current:
        latest = (
            await session.execute(
                select(LatestCollectionBatch).where(
                    LatestCollectionBatch.device_id == identity.device_id,
                    LatestCollectionBatch.identity_id == identity.id,
                )
            )
        ).scalars().all()
        for row in latest:
            found[row.collection_type] = (
                row.batch_id, row.collected_at, row.last_checked_at,
            )
        return found

    # 被換下來的設備：取它名下每個項目最後一個批次
    newest = (
        select(
            CollectionBatch.collection_type,
            func.max(CollectionBatch.id).label("batch_id"),
        )
        .where(CollectionBatch.identity_id == identity.id)
        .group_by(CollectionBatch.collection_type)
        .subquery()
    )
    batches = (
        await session.execute(
            select(CollectionBatch).join(
                newest, CollectionBatch.id == newest.c.batch_id,
            )
        )
    ).scalars().all()
    for batch in batches:
        found[batch.collection_type] = (batch.id, batch.collected_at, None)
    return found


async def device_data(
    session: AsyncSession,
    device: Device,
    identity: DeviceIdentity,
) -> dict[str, Any]:
    """一台實體設備各個項目的最新資料。

    Returns:
        {項目: {"collected_at", "last_checked_at", "error", "rows": [...]}}
        還沒撈過的項目不會出現。鄰居項目的每一列多一個 remote_device_id：
        鄰居若在同一個專案的清冊裡，就是它的 devices.id，否則為 None。
    """
    batches = await _batches_for_identity(session, identity)

    errors: dict[str, str] = {}
    if identity.is_current:
        rows = (
            await session.execute(
                select(
                    CollectionError.collection_type,
                    CollectionError.switch_hostname,
                    CollectionError.error_message,
                    CollectionError.device_id,
                ).where(CollectionError.maintenance_id == device.maintenance_id)
            )
        ).all()
        names = {device.hostname, device.ip_address}
        if device.hostname:
            names.add(f"{device.hostname} ({device.ip_address})")
        errors = {
            t: msg for t, name, msg, owner in rows
            if owner == device.id or (owner is None and name in names)
        }

    inventory: dict[str, int] = {}
    if any(name in batches for name in _NEIGHBOR_ITEMS):
        peers = (
            await session.execute(
                select(Device.id, Device.hostname).where(
                    Device.maintenance_id == device.maintenance_id,
                    Device.hostname.is_not(None),
                )
            )
        ).all()
        inventory = {short_name(name): peer_id for peer_id, name in peers}

    result: dict[str, Any] = {}
    for api_name in CLIENT_ITEMS + STATIC_ITEMS:
        if api_name not in batches and api_name not in errors:
            continue
        entry: dict[str, Any] = {
            "collected_at": None,
            "last_checked_at": None,
            "error": errors.get(api_name),
            "rows": [],
        }
        if api_name in batches:
            batch_id, collected_at, last_checked_at = batches[api_name]
            model = TYPED_REPO_MAP[api_name].model
            records = (
                await session.execute(
                    select(model).where(model.batch_id == batch_id).order_by(model.id)
                )
            ).scalars().all()
            entry["collected_at"] = collected_at
            entry["last_checked_at"] = last_checked_at
            entry["rows"] = [_row_dict(r) for r in records]
            if api_name == "get_channel_group":
                # 成員的寫法跟其他畫面一致（短的介面名稱）
                for row in entry["rows"]:
                    row["members"] = [
                        normalize_interface_name(m) for m in row.get("members") or []
                    ]
                    row["member_status"] = {
                        normalize_interface_name(m): state
                        for m, state in (row.get("member_status") or {}).items()
                    }
            if api_name in _NEIGHBOR_ITEMS:
                for row in entry["rows"]:
                    row["remote_device_id"] = inventory.get(
                        short_name(row.get("remote_hostname")),
                    )
        result[api_name] = entry

    if "get_gbic_details" in result:
        down = _down_interfaces(result.get("get_interface_status", {}).get("rows", []))
        result["get_gbic_details"]["rows"] = [
            _transceiver_row(row, down) for row in result["get_gbic_details"]["rows"]
        ]

    # 哪些項目是 AI 解析的、哪些還在等 AI
    if identity.is_current:
        from app.services.ai_parse import job_states

        states = await job_states(
            session, device.id, {name: b[0] for name, b in batches.items()},
        )
        for api_name, state in states.items():
            if api_name in result:
                result[api_name].update(state)
    return result


# ── 光模組判定 ───────────────────────────────────────────────────

_TRANSCEIVER_METRICS = (
    ("temperature", "溫度"), ("voltage", "電壓"),
    ("tx_power", "Tx"), ("rx_power", "Rx"),
)
_TRANSCEIVER_EXTRA = (
    *(f"{name}_{side}" for name, _ in _TRANSCEIVER_METRICS for side in ("low", "high")),
    "device_alarm",
)


_POWER_METRICS = ("tx_power", "rx_power")


def transceiver_issues(row: Any, link_up: bool = True) -> list[str] | None:
    """一顆光模組（一個通道）有什麼問題。

    用模組自己的告警門檻和設備自己標示的告警判斷，不靠人工設定的範圍。

    link_up=False：介面本身不是 up（備用埠、關閉的介面）。沒接光纖收光本來
    就很低，所以不判收發光，只看溫度與電壓；該通卻斷掉的線由 UPLINK 負責。

    Returns:
        None  — 沒有門檻也沒有設備告警資訊，無法判斷（例如資料來自 SNMP）
        []    — 正常
        [...] — 問題說明
    """
    def get(key: str) -> Any:
        return row.get(key) if isinstance(row, dict) else getattr(row, key, None)

    issues: list[str] = []
    known = False

    alarm = get("device_alarm")
    if alarm is not None:
        known = True
        about_power = any(word in alarm.lower() for word in ("rx", "tx"))
        if alarm and (link_up or not about_power):
            issues.append(f"設備告警：{alarm}")

    for name, label in _TRANSCEIVER_METRICS:
        if not link_up and name in _POWER_METRICS:
            known = True  # 介面沒有 up：收發光不判，不算「判不出來」
            continue
        value, low, high = get(name), get(f"{name}_low"), get(f"{name}_high")
        if value is None or (low is None and high is None):
            continue
        known = True
        if low is not None and value < low:
            issues.append(f"{label} 過低（{value:g}，下限 {low:g}）")
        elif high is not None and value > high:
            issues.append(f"{label} 過高（{value:g}，上限 {high:g}）")

    return issues if known else None


def _transceiver_row(row: dict[str, Any], down: set[str] = frozenset()) -> dict[str, Any]:
    """明細頁的一列：門檻欄位收成一個「判定」，不攤成九欄。"""
    link_up = _interface_key(row.get("interface_name")) not in down
    issues = transceiver_issues(row, link_up)
    # 判定用的是哪些門檻：寫出來讓人對得回設備的輸出（每顆模組的門檻都是它自己回報的）
    limits = []
    for name, label in _TRANSCEIVER_METRICS:
        low, high = row.get(f"{name}_low"), row.get(f"{name}_high")
        if low is not None or high is not None:
            limits.append(
                f"{label} {'' if low is None else format(low, 'g')}～{'' if high is None else format(high, 'g')}"
            )
    if not limits and row.get("device_alarm") is not None:
        limits.append("設備自己標示告警")
    for key in _TRANSCEIVER_EXTRA:
        row.pop(key, None)
    row["thresholds"] = "；".join(limits) or None
    row["check"] = None if issues is None else ("；".join(issues) or "通過")
    if not link_up and row["check"] is not None:
        row["check"] += "（介面沒有 up，不判收發光）"
    return row


def _interface_key(name: str | None) -> str:
    return normalize_interface_name((name or "").strip()).lower()


def _down_interfaces(rows: list[Any]) -> set[str]:
    """介面狀態裡不是 up 的介面。"""
    def get(row: Any, key: str) -> Any:
        return row.get(key) if isinstance(row, dict) else getattr(row, key, None)

    return {
        _interface_key(get(row, "interface_name"))
        for row in rows if (get(row, "link_status") or "").lower() != "up"
    }


# ── 整份清冊的摘要（總覽頁一列一台）──────────────────────────────

# 風扇 / 電源：不列入計數的狀態（空槽、零件不提供狀態）
NOT_COUNTED = frozenset({"absent", "unsupported"})

async def _grouped(
    session: AsyncSession,
    maintenance_id: str,
    api_name: str,
    *group_columns: Any,
    where: Any = None,
) -> list[Any]:
    """某個項目「目前狀態」的列數，依設備（和額外欄位）分組。

    在資料庫裡彙總，不把 MAC 表這種大表整個讀進來。
    """
    model = TYPED_REPO_MAP[api_name].model
    stmt = (
        select(LatestCollectionBatch.device_id, *group_columns, func.count(model.id))
        .join(model, model.batch_id == LatestCollectionBatch.batch_id)
        .where(
            LatestCollectionBatch.maintenance_id == maintenance_id,
            LatestCollectionBatch.collection_type == api_name,
            LatestCollectionBatch.device_id.is_not(None),
        )
        .group_by(LatestCollectionBatch.device_id, *group_columns)
    )
    if where is not None:
        stmt = stmt.where(where)
    return list((await session.execute(stmt)).all())


async def inventory_summary(
    session: AsyncSession, maintenance_id: str,
) -> dict[int, dict[str, Any]]:
    """每台設備一份精簡摘要，讓總覽頁可以整排比較、一眼看出不一樣的那台。

    Returns:
        {device_id: {
            "version": "pkg1, pkg2" | None,
            "fan" / "power" / "port_channel" / "interfaces": {"ok": n, "total": n} | None,
            "transceivers" / "neighbors" / "mac_count" / "error_interfaces": n | None,
            "last_collected_at": datetime | None,
            "failed_items": [項目, ...],
        }}
        值為 None 表示這個項目還沒撈過（和「撈到 0 筆」不同）。
    """
    from app.core.config import settings
    from app.db.models import InterfaceErrorRecord, VersionRecord

    healthy = settings.operational_healthy_set  # 與風扇 / 電源指標同一套判定

    devices = (
        await session.execute(
            select(Device.id, Device.hostname, Device.ip_address).where(
                Device.maintenance_id == maintenance_id,
            )
        )
    ).all()
    summary: dict[int, dict[str, Any]] = {
        device_id: {
            "version": None, "fan": None, "power": None, "port_channel": None,
            "interfaces": None, "transceivers": None, "neighbors": None,
            "mac_count": None, "error_interfaces": None,
            "transceiver_alarms": None, "transceiver_problems": [], "transceiver_unjudged": 0,
            # 細項：{介面: 問題清單（[] = 正常，None = 判不出來）}、[(編號, 狀態)]
            "transceiver_units": {}, "power_units": [], "fan_units": [],
            "last_collected_at": None, "failed_items": [],
            # 目前的資料裡由 AI 解析出來的項目（一般解析器讀不出來）
            "ai_items": [],
        }
        for device_id, _, _ in devices
    }
    if not summary:
        return summary

    from app.services.ai_parse import ai_items_by_switch

    for entry in (await ai_items_by_switch(session, maintenance_id)).values():
        if entry["device_id"] in summary:
            summary[entry["device_id"]]["ai_items"] = sorted(entry["items"])

    # 哪些項目撈過、最後確認時間（撈到 0 筆的項目在下面的彙總查不到，靠這裡補 0）
    latest = (
        await session.execute(
            select(
                LatestCollectionBatch.device_id,
                LatestCollectionBatch.collection_type,
                LatestCollectionBatch.last_checked_at,
            ).where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.device_id.is_not(None),
            )
        )
    ).all()
    collected: dict[int, set[str]] = {}
    for device_id, api_name, checked_at in latest:
        entry = summary.get(device_id)
        if entry is None:
            continue
        collected.setdefault(device_id, set()).add(api_name)
        if entry["last_collected_at"] is None or checked_at > entry["last_collected_at"]:
            entry["last_collected_at"] = checked_at

    def has(device_id: int, *api_names: str) -> bool:
        return bool(collected.get(device_id, set()) & set(api_names))

    for device_id, entry in summary.items():
        for key, names in (
            ("fan", ("get_fan",)), ("power", ("get_power",)),
            ("port_channel", ("get_channel_group",)),
            ("interfaces", ("get_interface_status",)),
        ):
            if has(device_id, *names):
                entry[key] = {"ok": 0, "total": 0}
        for key, names in (
            ("transceivers", ("get_gbic_details",)),
            ("neighbors", ("get_uplink_lldp", "get_uplink_cdp")),
            ("mac_count", ("get_mac_table",)),
            ("error_interfaces", ("get_error_count",)),
        ):
            if has(device_id, *names):
                entry[key] = 0

    # 有「正常 / 全部」概念的項目
    for key, api_name, column_name, good in (
        ("fan", "get_fan", "status", healthy),
        ("power", "get_power", "status", healthy),
        ("port_channel", "get_channel_group", "status", {"up"}),
        ("interfaces", "get_interface_status", "link_status", {"up"}),
    ):
        column = getattr(TYPED_REPO_MAP[api_name].model, column_name)
        for device_id, status, count in await _grouped(
            session, maintenance_id, api_name, column,
        ):
            entry = summary.get(device_id)
            if entry is None or entry[key] is None:
                continue
            if key in ("fan", "power") and (status or "").lower() in NOT_COUNTED:
                continue  # 空槽、不提供狀態的零件：不算正常也不算異常
            entry[key]["total"] += count
            if (status or "").lower() in good:
                entry[key]["ok"] += count

    # 電源 / 風扇一個一個列出來：驗收以每一個為單位
    for key, api_name, id_column in (
        ("fan_units", "get_fan", "fan_id"), ("power_units", "get_power", "ps_id"),
    ):
        model = TYPED_REPO_MAP[api_name].model
        for device_id, part, status in (
            await session.execute(
                select(
                    LatestCollectionBatch.device_id, getattr(model, id_column), model.status,
                )
                .join(model, model.batch_id == LatestCollectionBatch.batch_id)
                .where(
                    LatestCollectionBatch.maintenance_id == maintenance_id,
                    LatestCollectionBatch.collection_type == api_name,
                    LatestCollectionBatch.device_id.is_not(None),
                )
                .order_by(model.id)
            )
        ).all():
            if device_id in summary:
                summary[device_id][key].append((str(part or ""), status or ""))

    # 單純計數的項目
    for key, api_name in (
        ("mac_count", "get_mac_table"),
        ("neighbors", "get_uplink_lldp"),
        ("neighbors", "get_uplink_cdp"),
    ):
        for device_id, count in await _grouped(session, maintenance_id, api_name):
            if device_id in summary and summary[device_id][key] is not None:
                summary[device_id][key] += count

    # 光模組：一個介面可能有多個通道（多列），算介面數；
    # 同時用模組自己的門檻判斷有幾個介面有問題（None = 沒有門檻資訊，無法判斷）
    transceiver = TYPED_REPO_MAP["get_gbic_details"].model
    modules = (
        await session.execute(
            select(LatestCollectionBatch.device_id, transceiver)
            .join(transceiver, transceiver.batch_id == LatestCollectionBatch.batch_id)
            .where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.collection_type == "get_gbic_details",
                LatestCollectionBatch.device_id.is_not(None),
            )
        )
    ).all()
    status = TYPED_REPO_MAP["get_interface_status"].model
    down: dict[int, set[str]] = {}
    for device_id, name, link_status in (
        await session.execute(
            select(LatestCollectionBatch.device_id, status.interface_name, status.link_status)
            .join(status, status.batch_id == LatestCollectionBatch.batch_id)
            .where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.collection_type == "get_interface_status",
                LatestCollectionBatch.device_id.is_not(None),
            )
        )
    ).all():
        if (link_status or "").lower() != "up":
            down.setdefault(device_id, set()).add(_interface_key(name))

    interfaces: dict[int, set[str]] = {}
    bad: dict[int, set[str]] = {}
    unjudged: dict[int, set[str]] = {}
    judged: set[int] = set()
    for device_id, record in modules:
        interfaces.setdefault(device_id, set()).add(record.interface_name)
        link_up = _interface_key(record.interface_name) not in down.get(device_id, ())
        issues = transceiver_issues(record, link_up)
        if device_id in summary:
            # 一個介面有好幾個通道：有一個判得出來就算判得出來，問題合在一起
            units = summary[device_id]["transceiver_units"]
            before = units.get(record.interface_name, None)
            if record.interface_name not in units or before is None:
                units[record.interface_name] = None if issues is None else list(issues)
            elif issues:
                before.extend(i for i in issues if i not in before)
        if issues is None:
            unjudged.setdefault(device_id, set()).add(record.interface_name)
        if issues is not None:
            judged.add(device_id)
            if issues:
                bad.setdefault(device_id, set()).add(record.interface_name)
                if device_id in summary:
                    summary[device_id]["transceiver_problems"].append(
                        f"{record.interface_name}：{'；'.join(issues)}"
                    )
    for device_id, names in interfaces.items():
        if device_id in summary and summary[device_id]["transceivers"] is not None:
            summary[device_id]["transceivers"] = len(names)
            if device_id in judged:
                summary[device_id]["transceiver_alarms"] = len(bad.get(device_id, ()))
            # 沒有門檻也沒有設備告警、判不出來的介面數
            summary[device_id]["transceiver_unjudged"] = len(unjudged.get(device_id, ()))

    # 有任何錯誤計數不為 0 的介面數
    for device_id, count in await _grouped(
        session, maintenance_id, "get_error_count",
        where=(
            InterfaceErrorRecord.crc_errors + InterfaceErrorRecord.input_errors
            + InterfaceErrorRecord.output_errors + InterfaceErrorRecord.collisions
            + InterfaceErrorRecord.giants + InterfaceErrorRecord.runts
        ) > 0,
    ):
        if device_id in summary and summary[device_id]["error_interfaces"] is not None:
            summary[device_id]["error_interfaces"] = count

    # 版本
    versions = (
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
    for device_id, packages in versions:
        if device_id in summary:
            summary[device_id]["version"] = ", ".join(unique_packages(packages)) or None

    # 失敗的項目（錯誤表以名稱為鍵，對回設備）
    name_to_device: dict[str, int] = {}
    for device_id, hostname, ip in devices:
        name_to_device[ip] = device_id
        if hostname:
            name_to_device.setdefault(hostname, device_id)
            name_to_device[f"{hostname} ({ip})"] = device_id
    errors = (
        await session.execute(
            select(
                CollectionError.switch_hostname, CollectionError.collection_type,
                CollectionError.device_id,
            ).where(CollectionError.maintenance_id == maintenance_id)
        )
    ).all()
    for name, api_name, owner in errors:
        device_id = owner if owner is not None else name_to_device.get(name)
        if device_id in summary and api_name not in summary[device_id]["failed_items"]:
            summary[device_id]["failed_items"].append(api_name)
    for entry in summary.values():
        entry["failed_items"].sort()

    return summary
