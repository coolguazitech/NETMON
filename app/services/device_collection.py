"""
逐台採集：對清冊裡已辨識的設備撈各類資料，記在「設備 + 序號」名下。

每台設備、每個項目各自決定怎麼撈：

- 這台設備上次是用 SNMP 辨識的 → 先 SNMP，失敗才改 API
- 這台設備上次是用 API 辨識的 → 先 API，失敗才試 SNMP
- 只有 API 才有的項目（ACL）→ 只走 API
- 版本：API 的資訊比 SNMP 完整，所以先 API、失敗才用 SNMP

單一項目失敗不影響其他項目，也不會覆蓋上次成功的資料 — 只記錄錯誤。

對設備的負載控制：
- 同時處理的設備數有上限（discovery_concurrency）
- 同一台設備同時最多跑 collection_per_device_parallel 個 SNMP 項目
- 全部設備合計同時最多 collection_api_concurrency 個 API 請求
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.parsers.protocols import unique_items
from app.core.enums import DeviceType, TenantGroup
from app.db.models import (
    CollectionError,
    Device,
    DeviceIdentity,
    LatestCollectionBatch,
)

logger = logging.getLogger(__name__)

SCOPE_FULL = "full"
SCOPE_CLIENT = "client"

# 會隨 Client 上下線而變的項目：定時自動撈（預設每 20 分鐘）+ 手動撈
CLIENT_ITEMS: tuple[str, ...] = (
    "get_mac_table",
    "get_arp_table",
    "get_interface_status",
    "get_static_acl",
    "get_dynamic_acl",
)
# 幾乎不變的項目：只在手動撈（或專案啟動）時撈
STATIC_ITEMS: tuple[str, ...] = (
    "get_version",
    "get_fan",
    "get_power",
    "get_gbic_details",
    "get_error_count",
    "get_channel_group",
    "get_uplink_lldp",
    "get_uplink_cdp",
)

ITEM_LABELS: dict[str, str] = {
    "get_mac_table": "MAC 表", "get_arp_table": "ARP 表", "get_interface_status": "介面狀態",
    "get_static_acl": "靜態 ACL", "get_dynamic_acl": "動態 ACL", "get_version": "版本",
    "get_fan": "風扇", "get_power": "電源", "get_gbic_details": "光模組",
    "get_error_count": "介面錯誤", "get_channel_group": "Port-Channel",
    "get_uplink_lldp": "LLDP 鄰居", "get_uplink_cdp": "CDP 鄰居",
}

# 只對 Router 設備撈（ARP 表只有做三層轉送的那台才有 Client 的資料）
GATEWAY_ONLY_ITEMS = frozenset({"get_arp_table"})
# 每個項目固定用一種方式撈，沒有備援：撈不到就是失敗，直接讓使用者看到
# 是哪個來源出問題。沒列在這裡的項目一律走 SNMP。
# - ACL：SNMP 沒有
# - 版本：SNMP 的版本資訊不完整
# - 光模組：告警門檻只有 CLI 輸出才有
API_ITEMS = frozenset({
    "get_static_acl", "get_dynamic_acl", "get_version", "get_gbic_details",
})
# 只有 Cisco 才有 CDP
_CISCO_ONLY_ITEMS = frozenset({"get_uplink_cdp"})

# 有身分紀錄、可以把資料記到它名下的探索狀態
_COLLECTABLE_STATUSES = ("ok", "no_serial")


def items_for_scope(scope: str) -> tuple[str, ...]:
    if scope == SCOPE_CLIENT:
        return CLIENT_ITEMS
    if scope == SCOPE_FULL:
        return CLIENT_ITEMS + STATIC_ITEMS
    raise ValueError(f"unknown collection scope: {scope!r}")


@lru_cache(maxsize=1)
def item_sources() -> dict[str, str]:
    """各項目走 API 時的來源（FAPI / DAPI），讀自 config/scheduler.yaml。"""
    path = Path("config/scheduler.yaml")
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}
    return {
        name: (fc or {}).get("source", "")
        for name, fc in (config.get("fetchers") or {}).items()
    }


# ── 資料結構 ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class CollectTarget:
    """一台要採集的設備（從資料庫讀出後就與 session 無關）。"""

    device_id: int
    identity_id: int
    ip: str
    # 資料表裡用來標示這台設備的名稱：通常是 hostname；
    # 沒有 hostname 用 IP；同一專案裡有重名時加上 IP 區分。
    storage_name: str
    hostname: str
    vendor: DeviceType
    access: str  # 上次成功辨識的方式："snmp" / "api"
    tenant_group: TenantGroup
    maintenance_id: str
    is_gateway: bool = False
    # False = 認不出廠牌（vendor 只是暫時當成預設值）
    vendor_known: bool = True


def items_for_target(
    target: CollectTarget, api_names: tuple[str, ...],
) -> tuple[str, ...]:
    """這台設備實際要撈的項目。"""
    if target.is_gateway:
        return api_names
    return tuple(n for n in api_names if n not in GATEWAY_ONLY_ITEMS)


@dataclass
class ItemResult:
    api_name: str
    status: str  # "ok" / "failed" / "skipped"
    via: str | None = None
    items: list[BaseModel] = field(default_factory=list)
    error: str | None = None
    # 一般解析器讀不出來的 API 原始輸出，存檔時交給 AI 備援解析
    raw: str | None = None
    parse_problem: str | None = None  # "empty" / "error"


@dataclass
class DeviceCollectResult:
    target: CollectTarget
    items: list[ItemResult]
    # 存檔時和上一次比出來的變化：這次才開始撈不到的、這次恢復的
    newly_failed: list[str] = field(default_factory=list)
    recovered: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        """ok = 全部成功；partial = 部分失敗；failed = 沒有任何一項成功。"""
        attempted = [i for i in self.items if i.status != "skipped"]
        ok = [i for i in attempted if i.status == "ok"]
        if not attempted or len(ok) == len(attempted):
            return "ok"
        return "partial" if ok else "failed"


class ItemUnsupported(Exception):
    """這個項目無法用這種方式撈（沒有採集器 / 沒設定端點 / 沒有解析器 / 設備回的畫面讀不懂）。

    raw：讀不懂的那份畫面，留給 AI 試。
    """

    def __init__(self, message: str, raw: str | None = None) -> None:
        super().__init__(message)
        self.raw = raw


class ParseFailed(Exception):
    """API 有回應，但解析器處理它時出錯。帶著原始輸出，讓 AI 有機會解析。"""

    def __init__(self, raw: str, cause: Exception) -> None:
        super().__init__(f"解析失敗：{type(cause).__name__}: {cause}")
        self.raw = raw


class ApiItems(list):  # type: ignore[type-arg]
    """API 撈法的結果：解析後的資料，另外帶著原始輸出。"""

    raw: str | None = None


# 一種撈法：成功回傳解析後的資料；不支援拋 ItemUnsupported；失敗拋其他例外。
CollectFn = Callable[[CollectTarget, str], Awaitable[list[BaseModel]]]
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
ProgressFn = Callable[[int, int], Awaitable[None]]
# ItemResult.parse_problem：解析器有讀出資料，請 AI 再核對一次
VERIFY = "verify"

# 正在撈的專案：撈完幾個項目 / 總共幾個項目。設備是同時撈的，整台做完的台數會
# 很久不動、最後一起跳滿；項目數才看得出有在前進。只放在記憶體，給進度條用。
_item_progress: dict[str, list[int]] = {}


def item_progress(maintenance_id: str) -> float | None:
    """這個專案這一次撈到哪裡（0–1）；沒有在撈回 None。"""
    done, total = _item_progress.get(maintenance_id) or (0, 0)
    return done / total if total else None


# ── 預設的 SNMP / API 撈法 ───────────────────────────────────────


class ApiUnresponsive(RuntimeError):
    """API 等這台設備等到逾時。同一輪裡這台的其他 API 項目不再送出。"""


def make_snmp_collect() -> CollectFn:
    """建立一次執行用的 SNMP 撈法（ifIndex 對照表在這次執行內共用）。"""
    from app.snmp.collection_service import get_snmp_collection_service
    from app.snmp.session_cache import SnmpSessionCache

    service = get_snmp_collection_service()
    cache = SnmpSessionCache(
        engine=service.engine,
        communities=settings.snmp_community_list,
        port=settings.snmp_port,
        timeout=settings.snmp_timeout,
        retries=settings.snmp_retries,
    )

    async def collect(target: CollectTarget, api_name: str) -> list[BaseModel]:
        collector = service.collectors.get(api_name)
        if collector is None or not settings.snmp_community_list:
            raise ItemUnsupported(api_name)
        snmp_target = await cache.get_target(target.ip)
        _, items = await collector.collect_with_retry(
            target=snmp_target,
            device_type=target.vendor,
            session_cache=cache,
            engine=service.engine,
            max_retries=settings.snmp_collector_retries,
        )
        return items

    return collect


def make_api_collect(http: Any) -> CollectFn:
    """建立一次執行用的 API 撈法（共用同一個 HTTP 連線池）。"""
    from app.fetchers.base import FetchContext
    from app.fetchers.registry import fetcher_registry
    from app.parsers import parser_registry

    async def collect(target: CollectTarget, api_name: str) -> list[BaseModel]:
        from app.fetchers.ssh import answers, rejected, uses_ssh

        direct = uses_ssh(api_name)
        if not direct and not getattr(settings.fetcher_endpoint, api_name, ""):
            raise ItemUnsupported(f"{api_name}: 未設定 API 端點")
        if api_name not in fetcher_registry:
            raise ItemUnsupported(f"{api_name}: fetcher 未註冊")

        source = item_sources().get(api_name, "")
        command = f"{api_name}_{target.vendor.api_value}_{source.lower()}"
        parser = (
            parser_registry.get(command=command, device_type=target.vendor)
            or parser_registry.get(command=api_name, device_type=target.vendor)
        )
        if parser is None:
            raise ItemUnsupported(f"{api_name}: {target.vendor.value} 沒有解析器")

        result = await fetcher_registry.get_or_raise(api_name).fetch(
            FetchContext(
                switch_ip=target.ip,
                switch_hostname=target.hostname,
                device_type=target.vendor,
                tenant_group=target.tenant_group,
                http=http,
                maintenance_id=target.maintenance_id,
            )
        )
        if not result.success:
            if result.unresponsive:
                raise ApiUnresponsive(result.error or "API 沒有回應")
            raise RuntimeError(result.error or "API 沒有回應")
        raw = result.raw_output if isinstance(result.raw_output, str) else None
        try:
            items = ApiItems(unique_items(parser.parse(result.raw_output)))
        except Exception as e:
            if direct:
                # 登得進設備、指令也下了，只是回來的畫面讀不懂（多半是這台不支援這個指令）：
                # 這台就當沒有這個項目，不算撈取失敗，其他項目照問
                logger.info("%s %s: 畫面讀不懂，跳過（%s: %s）", target.ip, api_name, type(e).__name__, e)
                raise ItemUnsupported(f"{api_name}: 畫面讀不懂", raw=raw) from e
            if raw:
                raise ParseFailed(raw, e) from e
            raise
        if direct and not items and raw and rejected(raw):
            # 沒讀出資料，而且畫面是設備在說指令不能下：不能當成「這台沒有資料」存起來
            logger.info("%s %s: 設備不接受這個指令，跳過", target.ip, api_name)
            raise ItemUnsupported(f"{api_name}: 設備不接受這個指令")
        if direct and not items and raw and raw.strip() and not answers(api_name, raw):
            # 沒讀出資料，畫面也不像這個指令的答案：一樣不能當成「這台沒有資料」
            logger.info("%s %s: 畫面不像這個指令的答案，跳過", target.ip, api_name)
            raise ItemUnsupported(f"{api_name}: 畫面不像這個指令的答案", raw=raw)
        items.raw = raw
        return items

    return collect


# ── 單台設備（純邏輯，不碰資料庫）────────────────────────────────


def method_for(api_name: str) -> str:
    """這個項目用哪一種方式撈："api" 或 "snmp"。"""
    return "api" if api_name in API_ITEMS else "snmp"


def method_order(api_name: str, access: str = "") -> list[str]:
    """這個項目要嘗試的方式 — 固定只有一種（access 已不影響結果）。"""
    return [method_for(api_name)]


async def collect_item(
    target: CollectTarget,
    api_name: str,
    *,
    snmp: CollectFn,
    api: CollectFn,
) -> ItemResult:
    """撈一個項目：依序嘗試各種方式，第一個成功的為準。"""
    if api_name in _CISCO_ONLY_ITEMS and target.vendor == DeviceType.HPE:
        return ItemResult(api_name=api_name, status="skipped")
    if not target.vendor_known and method_for(api_name) == "api":
        # API 的網址和解析器都跟廠牌走：猜一個廠牌去撈只會得到一串看不懂的解析錯誤
        return ItemResult(
            api_name=api_name, status="failed",
            error="認不出這台設備的廠牌，這個項目無法撈取",
        )

    errors: list[str] = []
    empty: ItemResult | None = None   # 成功但沒有資料的結果（先留著，換下一種方式試）
    unparsed: str | None = None       # 解析器出錯時的 API 原始輸出
    for method in method_order(api_name, target.access):
        fn = snmp if method == "snmp" else api
        try:
            items = await fn(target, api_name)
        except ItemUnsupported as e:
            unparsed = e.raw or unparsed
            continue
        except Exception as e:
            if isinstance(e, ParseFailed):
                unparsed = e.raw
            errors.append(f"{method.upper()}: {type(e).__name__}: {e}"[:300])
            logger.debug(
                "%s via %s failed for %s: %s", api_name, method, target.ip, e,
            )
            continue
        result = ItemResult(
            api_name=api_name, status="ok", via=method, items=list(items),
            raw=getattr(items, "raw", None),
        )
        if items:
            # API 有回應但讀不懂、改用別的方式拿到了資料：資料先用這份，
            # API 的原始輸出仍交給 AI — 它可能有這種方式拿不到的內容（如光模組門檻）
            if empty is not None and empty.raw:
                result.raw, result.parse_problem = empty.raw, "empty"
            elif result.raw and api_name in settings.ai.verify_items:
                # 讀出來了，但各型號格式不一：原始輸出也交給 AI 核對
                result.parse_problem = VERIFY
            return result
        # 沒有資料：可能真的沒有，也可能是這種方式讀不懂 → 還有別的方式就再試
        if empty is None or result.raw:
            empty = result

    if empty is not None:
        if empty.raw:
            empty.parse_problem = "empty"
        return empty
    if not errors:  # 沒有任何方式可以撈這個項目
        return ItemResult(
            api_name=api_name, status="skipped",
            raw=unparsed, parse_problem="error" if unparsed else None,
        )
    return ItemResult(
        api_name=api_name, status="failed", error="；".join(errors)[:1000],
        raw=unparsed, parse_problem="error" if unparsed else None,
    )


@dataclass
class QueueWait:
    """一台設備目前有幾個項目在排隊等共用名額（API 同時請求數）。

    排隊是在等別台設備，不是這台設備慢，所以不算進這台的時間上限。
    """

    waiting: int = 0
    waited: float = 0.0


async def collect_device(
    target: CollectTarget,
    api_names: tuple[str, ...],
    *,
    snmp: CollectFn,
    api: CollectFn,
    parallel: int,
    timeout: float | None = None,
    queue: QueueWait | None = None,
    on_item: Callable[[], None] | None = None,
) -> DeviceCollectResult:
    """撈一台設備的所有項目，同時最多 parallel 個。

    超過 timeout 時，已經撈完的項目照常算數，只有還沒撈完的算失敗。
    """
    sem = asyncio.Semaphore(max(1, parallel))
    queue = queue or QueueWait()

    async def one(api_name: str) -> ItemResult:
        try:
            async with sem:
                return await collect_item(target, api_name, snmp=snmp, api=api)
        finally:
            if on_item is not None:
                on_item()

    tasks = {asyncio.create_task(one(name)): name for name in api_names}
    pending = set(tasks)
    started = time.monotonic()
    try:
        while pending:
            if timeout is None:
                remaining: float | None = None
            else:
                remaining = started + timeout + queue.waited - time.monotonic()
                if remaining <= 0:
                    if queue.waiting == 0:
                        break
                    remaining = 1.0  # 還有項目在排隊：等它排到再重新算
            _, pending = await asyncio.wait(
                pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED,
            )
    finally:
        for task in pending:
            task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    message = f"整台設備超過 {timeout or 0:.0f} 秒未完成"
    results = [
        ItemResult(api_name=name, status="failed", error=message)
        if task in pending else task.result()
        for task, name in tasks.items()
    ]
    if pending:
        logger.warning(
            "%s: %s（%d / %d 個項目沒撈完）",
            target.ip, message, len(pending), len(tasks),
        )
    return DeviceCollectResult(target=target, items=results)


# ── 資料庫：讀出目標、寫入結果 ───────────────────────────────────


def _short(name: str) -> str:
    """hostname 的比對鍵：去掉網域、不分大小寫。"""
    return name.split(".", 1)[0].strip().lower()


async def load_targets(
    session: AsyncSession, maintenance_id: str, tenant_group: TenantGroup,
) -> list[CollectTarget]:
    """清冊中可以採集的設備：未下線、Ping 不是不通、已有身分紀錄。"""
    rows = (
        await session.execute(
            select(Device, DeviceIdentity.id)
            .join(
                DeviceIdentity,
                and_(
                    DeviceIdentity.device_id == Device.id,
                    DeviceIdentity.is_current.is_(True),
                ),
            )
            .where(
                Device.maintenance_id == maintenance_id,
                Device.probe_status.in_(_COLLECTABLE_STATUSES),
                or_(Device.is_reachable.is_(None), Device.is_reachable.is_(True)),
            )
            .order_by(Device.id)
        )
    ).all()

    # 重複與否看整份清冊：其中一台暫時不通時，另一台的名稱不能跟著變
    every_name = (
        await session.execute(
            select(Device.hostname).where(
                Device.maintenance_id == maintenance_id, Device.hostname.is_not(None),
            )
        )
    ).scalars()
    name_counts = Counter(_short(name) for name in every_name if name)
    targets: list[CollectTarget] = []
    for device, identity_id in rows:
        hostname = device.hostname or ""
        if not hostname:
            storage_name = device.ip_address
        elif name_counts[_short(hostname)] > 1:
            storage_name = f"{hostname} ({device.ip_address})"
        else:
            storage_name = hostname
        try:
            vendor = DeviceType(device.vendor or device.vendor_hint or "")
            vendor_known = True
        except ValueError:
            # 標準的 SNMP 項目（MAC 表、介面、鄰居）不分廠牌，照樣撈得到
            vendor, vendor_known = DeviceType.HPE, False
        targets.append(CollectTarget(
            device_id=device.id,
            identity_id=identity_id,
            ip=device.ip_address,
            storage_name=storage_name,
            hostname=hostname,
            vendor=vendor,
            access=device.identity_source or "snmp",
            tenant_group=tenant_group,
            maintenance_id=maintenance_id,
            is_gateway=bool(device.is_gateway),
            vendor_known=vendor_known,
        ))
    return targets


# ── 「這個項目現在撈不到」的紀錄：撈到就清掉，撈不到就寫上原因 ──


def _error_of(hostname: str, device_id: int | None) -> Any:
    """這台設備的錯誤紀錄：認設備 id；還沒記 id 的舊紀錄認名稱。"""
    by_name = CollectionError.switch_hostname == hostname
    if device_id is None:
        return by_name
    return or_(CollectionError.device_id == device_id, by_name)


async def _clear_collection_error(
    session: Any,
    maintenance_id: str,
    api_name: str,
    hostname: str,
    device_id: int | None = None,
) -> None:
    """撈到了：清掉這個項目的錯誤紀錄。"""
    from sqlalchemy import delete

    await session.execute(
        delete(CollectionError).where(
            CollectionError.maintenance_id == maintenance_id,
            CollectionError.collection_type == api_name,
            _error_of(hostname, device_id),
        )
    )


async def _upsert_collection_error(
    session: Any,
    maintenance_id: str,
    api_name: str,
    hostname: str,
    error_msg: str,
    device_id: int | None = None,
) -> None:
    """撈不到：記下（或更新）原因。"""
    from datetime import datetime, timezone

    from sqlalchemy import select

    stmt = select(CollectionError).where(
        CollectionError.maintenance_id == maintenance_id,
        CollectionError.collection_type == api_name,
        CollectionError.switch_hostname == hostname,
    )
    result = await session.execute(stmt)
    existing = result.scalar_one_or_none()

    if existing:
        existing.device_id = device_id
        existing.error_message = error_msg
        existing.occurred_at = datetime.now(timezone.utc)
    else:
        session.add(CollectionError(
            maintenance_id=maintenance_id,
            collection_type=api_name,
            switch_hostname=hostname,
            device_id=device_id,
            error_message=error_msg,
            occurred_at=datetime.now(timezone.utc),
        ))


async def save_device_result(
    session: AsyncSession, result: DeviceCollectResult,
) -> None:
    """把一台設備的結果寫入資料庫。不 commit。"""
    from app.repositories.typed_records import get_typed_repo
    target = result.target
    mid = target.maintenance_id

    # 撈到一半這台被使用者從清單移除了：結果不存，否則會留下沒有主人的資料，
    # 它底下剛被移除的客戶端也會跟著被重新發現
    if await session.scalar(select(Device.id).where(Device.id == target.device_id)) is None:
        return

    # 「目前狀態」表只留現在這台的資料：
    # - 這個 IP 換機了（序號不同）→ 舊的列作廢，下面會重建
    # - 這個名稱之前屬於別的設備 → 現在歸這台
    # 歷史批次（collection_batches）不動，換機前的資料仍查得到。
    # 先查再照主鍵改：一句帶 OR 的 DELETE 在 MariaDB 會把整個專案的列都鎖住
    kept: dict[Any, dict[str, Any]] = {}
    for model in (LatestCollectionBatch, CollectionError):
        rows = (
            await session.execute(
                select(model).where(
                    model.maintenance_id == mid,
                    or_(
                        model.device_id == target.device_id,
                        model.switch_hostname == target.storage_name,
                    ),
                )
            )
        ).scalars().all()
        mine: dict[str, Any] = {}
        for row in sorted(rows, key=lambda r: r.switch_hostname != target.storage_name):
            is_batch = model is LatestCollectionBatch
            if row.device_id is None and not is_batch:
                row.device_id = target.device_id  # 還沒記設備的舊錯誤紀錄：歸這台
            replaced = is_batch and row.identity_id != target.identity_id
            if (
                row.device_id != target.device_id or replaced
                or row.collection_type in mine
            ):
                await session.delete(row)
                continue
            mine[row.collection_type] = row
        kept[model] = mine
        await session.flush()
        # 只是名稱變了（改名、出現同名的另一台）：資料還是這台的，改名稱就好。
        # 刪掉的話，這一輪沒撈的項目要等下一次完整撈取才會回來。
        for row in mine.values():
            if row.switch_hostname == target.storage_name:
                continue
            row.switch_hostname = target.storage_name
            if model is LatestCollectionBatch:
                # 下次撈到時就算內容一樣也存成新的一批：明細列上才會是新名稱
                row.data_hash = ""
        await session.flush()

    from app.services import ai_parse

    # 這台已經不會撈的項目（不再是 Router、換了廠牌…）留下的錯誤不算數
    every_item = set(items_for_target(target, CLIENT_ITEMS + STATIC_ITEMS))
    skipped = {i.api_name for i in result.items if i.status == "skipped"}
    # 照上面已經讀出來的列一筆一筆刪：整句的 DELETE 沒刪到東西時，MariaDB 仍會留下
    # 間隙鎖，很多台同時開始撈不到（要新增錯誤紀錄）時會互相卡死
    errors = kept[CollectionError]
    for name in [n for n in errors if n not in every_item or n in skipped]:
        await session.delete(errors.pop(name))
    failing_before = set(errors)
    result.newly_failed, result.recovered = [], []

    for item in result.items:
        # 解析器讀不出來的輸出：AI 以前解過同樣的就直接用，否則排進佇列
        if item.raw and item.parse_problem:
            known = await ai_parse.resolve_or_enqueue(session, target, item)
            if known and (
                item.parse_problem != VERIFY
                or ai_parse.covers(item.api_name, known, item.items)
            ):
                item.items, item.status = known, "ok"

        if item.status == "ok":
            await get_typed_repo(item.api_name, session).save_batch(
                switch_hostname=target.storage_name,
                raw_data=None,
                parsed_items=item.items,
                maintenance_id=mid,
                device_id=target.device_id,
                identity_id=target.identity_id,
            )
            if item.api_name in errors:
                await session.delete(errors.pop(item.api_name))
            if item.api_name in failing_before:
                result.recovered.append(item.api_name)
        elif item.status == "failed":
            if item.api_name not in failing_before:
                result.newly_failed.append(item.api_name)
            # 不覆蓋上次成功的資料，只記錄錯誤
            await _upsert_collection_error(
                session, mid, item.api_name, target.storage_name,
                item.error or "採集失敗", target.device_id,
            )


async def _log_changes(result: DeviceCollectResult) -> None:
    """一直撈不到不會每輪都記：只記「開始撈不到」和「恢復」，一台設備一筆。"""
    if not (result.newly_failed or result.recovered):
        return
    try:
        from app.services.system_log import write_log

        target = result.target
        errors = {i.api_name: i.error for i in result.items}

        def names(items: list[str]) -> str:
            return "、".join(ITEM_LABELS.get(name, name) for name in items)

        if result.newly_failed:
            await write_log(
                level="WARNING", source="service", module="collection",
                maintenance_id=target.maintenance_id,
                summary=f"{target.storage_name} 開始撈不到：{names(result.newly_failed)}",
                detail="\n".join(
                    f"{ITEM_LABELS.get(name, name)}：{errors.get(name) or '採集失敗'}"
                    for name in result.newly_failed
                ),
            )
        if result.recovered:
            await write_log(
                level="INFO", source="service", module="collection",
                maintenance_id=target.maintenance_id,
                summary=f"{target.storage_name} 恢復，又撈得到了：{names(result.recovered)}",
            )
    except Exception:
        logger.exception("Could not log collection changes for %s", result.target.ip)


# ── 一次採集 ─────────────────────────────────────────────────────


def _default_session_factory() -> AbstractAsyncContextManager[AsyncSession]:
    from app.db.base import get_session_context

    return get_session_context()


class DeviceCollectionService:
    """對一個專案的清冊執行一次採集。對外動作可注入，方便測試。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory | None = None,
        snmp_factory: Callable[[], CollectFn] | None = None,
        api_factory: Callable[[Any], CollectFn] | None = None,
        device_concurrency: int | None = None,
        per_device_parallel: int | None = None,
        api_concurrency: int | None = None,
        device_timeout: float | None = None,
    ) -> None:
        self._session_factory = session_factory or _default_session_factory
        self._snmp_factory = snmp_factory or make_snmp_collect
        self._api_factory = api_factory or make_api_collect
        self._device_concurrency = (
            device_concurrency or settings.discovery_concurrency
        )
        self._per_device_parallel = (
            per_device_parallel or settings.collection_per_device_parallel
        )
        self._api_concurrency = api_concurrency or settings.collection_api_concurrency
        self._device_timeout = device_timeout or settings.collection_device_timeout

    async def collect(
        self,
        maintenance_id: str,
        tenant_group: TenantGroup,
        scope: str,
        *,
        progress: ProgressFn | None = None,
    ) -> dict[str, int]:
        """執行一次採集。

        Returns:
            各種結果的台數：collected_ok / collected_partial / collected_failed。
        """
        import httpx

        api_names = items_for_scope(scope)
        async with self._session_factory() as session:
            targets = await load_targets(session, maintenance_id, tenant_group)

        counts: Counter[str] = Counter()
        if progress is not None:
            await progress(0, len(targets))
        items = _item_progress[maintenance_id] = [
            0, sum(len(items_for_target(t, api_names)) for t in targets),
        ]

        def item_done() -> None:
            items[0] += 1
        if not targets:
            return dict(counts)

        # 走 SSH 時同時幾台跟著 SSH 的連線上限走，不然設備名額會先卡住
        device_sem = asyncio.Semaphore(
            max(self._device_concurrency, settings.ssh.max_sessions)
            if settings.ssh.enabled else self._device_concurrency
        )
        # 走 SSH 時，同時幾台由 SSH 的連線上限決定（一台一條連線）
        api_sem = asyncio.Semaphore(
            max(1, settings.ssh.max_sessions) if settings.ssh.enabled else self._api_concurrency
        )
        # 同時存檔的台數要遠小於資料庫的連線數：很多台同時撈完（例如 SSH 全部馬上失敗）時，
        # 存檔會把連線全部佔走，畫面和排程就都拿不到連線
        save_sem = asyncio.Semaphore(
            max(1, (settings.db_pool_size + settings.db_max_overflow) // 3)
        )
        snmp = self._snmp_factory()

        async with httpx.AsyncClient(
            verify=False,
            timeout=30.0,
            limits=httpx.Limits(
                max_connections=self._api_concurrency + 5,
                max_keepalive_connections=5,
            ),
        ) as http:
            raw_api = self._api_factory(http)

            queues: dict[int, QueueWait] = {t.device_id: QueueWait() for t in targets}

            # API 是替我們登入設備下指令：同一台一次只送一個請求；有一個等到逾時，
            # 這一輪就不再對這台送 — 逾時的請求會佔住 API 的排程，拖慢所有設備
            turns: dict[int, asyncio.Lock] = {t.device_id: asyncio.Lock() for t in targets}
            silent: set[int] = set()

            async def api(target: CollectTarget, api_name: str) -> list[BaseModel]:
                async with turns[target.device_id]:
                    if target.device_id in silent:
                        raise ApiUnresponsive("同一台的前一個請求沒有回應，這一輪不再送出")
                    queue = queues[target.device_id]
                    began = time.monotonic()
                    queue.waiting += 1
                    try:
                        await api_sem.acquire()
                    finally:
                        queue.waiting -= 1
                        queue.waited += time.monotonic() - began
                    try:
                        return await raw_api(target, api_name)
                    except ApiUnresponsive:
                        silent.add(target.device_id)
                        raise
                    finally:
                        api_sem.release()

            async def one(target: CollectTarget) -> DeviceCollectResult:
                names = items_for_target(target, api_names)
                async with device_sem:
                    result = await collect_device(
                        target, names, snmp=snmp, api=api,
                        parallel=self._per_device_parallel,
                        timeout=self._device_timeout,
                        queue=queues[target.device_id],
                        on_item=item_done,
                    )
                    if settings.ssh.enabled:
                        # 這台問完了：馬上登出，連線名額讓給下一台
                        from app.fetchers.ssh import ssh_pool

                        await ssh_pool.done_with(target.ip)
                # 存檔在名額之外，讓下一台可以先開始
                async with save_sem:
                    await self._save(result)
                return result

            tasks = [asyncio.create_task(one(t)) for t in targets]
            done = 0
            # 台數少時每台都回報；多的時候大約分二十次
            every = max(1, len(targets) // 20)
            try:
                for finished in asyncio.as_completed(tasks):
                    result = await finished
                    counts[f"collected_{result.status}"] += 1
                    done += 1
                    if progress is not None and (
                        done % every == 0 or done == len(targets)
                    ):
                        await progress(done, len(targets))
            finally:
                _item_progress.pop(maintenance_id, None)
                for task in tasks:
                    if not task.done():
                        task.cancel()
                if settings.ssh.enabled:
                    # 這一輪撈完：全部登出，不留 session 在交換器上
                    from app.fetchers.ssh import ssh_pool

                    await ssh_pool.close_all()

        # 解析器讀不出來的輸出已排進佇列，撈取結束後在背景交給 AI
        from app.services import ai_parse

        ai_parse.ensure_running()
        return dict(counts)

    async def _save(self, result: DeviceCollectResult) -> None:
        """存一台設備的結果。存檔失敗只影響這一台。"""
        import random

        from sqlalchemy.orm.exc import StaleDataError

        attempts = 5
        for attempt in range(attempts):
            try:
                async with self._session_factory() as session:
                    await save_device_result(session, result)
                await _log_changes(result)
                return
            except Exception as e:
                # 和別台的存檔撞在一起（互鎖、或同名的列剛被對方動過）：重來一次就好
                clash = "Deadlock" in str(e) or isinstance(e, StaleDataError)
                if clash and attempt < attempts - 1:
                    await asyncio.sleep(0.2 * (attempt + 1) + random.uniform(0, 0.3))
                    continue
                logger.exception(
                    "Could not save collected data for %s", result.target.ip,
                )
                for item in result.items:
                    if item.status == "ok":
                        item.status = "failed"
                        item.error = f"存檔失敗: {type(e).__name__}"
                await self._record_save_failure(result)
                return

    async def _record_save_failure(self, result: DeviceCollectResult) -> None:
        """存檔失敗也要留下紀錄，不然驗收會拿上一次的舊資料當成這次的。

        絕不往外丟例外：這裡出錯只記 log，不能拖垮整輪撈取。
        """
        target = result.target
        for attempt in range(3):
            try:
                async with self._session_factory() as session:
                    for item in result.items:
                        if item.status != "failed":
                            continue
                        await _upsert_collection_error(
                            session, target.maintenance_id, item.api_name,
                            target.storage_name, item.error or "採集失敗",
                            target.device_id,
                        )
                    await session.commit()
                return
            except Exception:
                if attempt == 2:
                    logger.exception(
                        "Could not record the save failure for %s", target.ip,
                    )
                else:
                    await asyncio.sleep(0.3 * (attempt + 1))


_service: DeviceCollectionService | None = None


def get_device_collection_service() -> DeviceCollectionService:
    global _service
    if _service is None:
        _service = DeviceCollectionService()
    return _service
