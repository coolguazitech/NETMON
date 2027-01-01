"""
設備探索：廠區 + IP 清單 → 每個 IP 是哪一台設備、怎麼存取它。

流程（每次執行）：

1. **Ping** — 整批 IP 一次問 Ping 服務。不通的設備直接標記，不進入下一階段，
   省掉每台數秒到數十秒的 SNMP 逾時等待。
2. **認識設備** — 對通的設備讀 hostname / 廠牌 / 型號 / 序號。
   SNMP 優先，取不到（或取不到序號）改用 API。
   上次是靠 API 才取得的設備，這次直接先走 API，不再浪費時間等 SNMP 逾時。
3. **存檔** — 每 25 台一個交易寫入，同時更新進度。

網路 I/O 期間不佔用資料庫連線；同一個專案同時只會有一次執行。
"""
from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.enums import DeviceType, TenantGroup
from app.core.timezone import now_utc
from app.db.models import CollectionRun, Device, MaintenanceConfig
from app.parsers.protocols import DeviceIdentityData
from app.services.device_identity import IdentityChange, apply_observation

logger = logging.getLogger(__name__)

# 設備身分（名稱、廠牌、型號、序號）用哪種方式讀。只有一種：不做備援。
IDENTITY_METHODS: tuple[str, ...] = ("snmp",)

# 每幾台寫一次資料庫（同時更新進度）
SAVE_BATCH = 25
# 「執行中」超過這個時間視為上一個行程已死，允許重新啟動
STALE_RUN_AFTER = timedelta(minutes=30)
# 存檔時撞到別的工作正在寫：整批重來，最多試幾次、每次多等一點
SAVE_ATTEMPTS = 4
SAVE_RETRY_WAIT = 0.25



def is_lock_error(error: BaseException) -> bool:
    """別的工作正好在寫同一批資料（鎖住、死結、等鎖逾時）：不是資料有問題，再試一次通常就過。"""
    lowered = str(error).lower()
    return any(word in lowered for word in ("database is locked", "deadlock", "lock wait timeout"))


def plain_reason(error: BaseException) -> str:
    """畫面上給人看的失敗原因：一句話。完整的錯誤（含 SQL）只寫進日誌。"""
    text = str(error)
    lowered = text.lower()
    if is_lock_error(error):
        return "資料庫正忙，這次沒存成功；下一次撈取會再試"
    if any(word in lowered for word in ("connection refused", "can't connect", "lost connection", "gone away")):
        return "連不到資料庫；下一次撈取會再試"
    # 資料庫的錯誤訊息後面會帶整句 SQL：只留第一句
    first = text.split("[SQL", 1)[0].split("\n", 1)[0].strip()
    return f"{type(error).__name__}：{first}"[:200] if first else type(error).__name__

class ProbeStatus(str, Enum):
    """一台設備最近一次探索的結果。"""

    PENDING = "pending"            # 還沒探索過
    OK = "ok"                      # 取得身分，含序號
    NO_SERIAL = "no_serial"        # 有回應，但 SNMP 和 API 都取不到序號
    UNCONFIRMED = "unconfirmed"    # 有回應但取不到序號，無法確認還是不是原本那台
    UNREACHABLE = "unreachable"    # Ping 不通
    NO_ACCESS = "no_access"        # Ping 通，但 SNMP 和 API 都取不到任何資訊


class RunStatus(str, Enum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class DiscoveryError(Exception):
    """探索無法開始（專案不存在、沒設定廠區…）。"""


# 辨識完成後的後續動作（可替換，測試時換成假的）
CollectStage = Callable[
    [str, TenantGroup, str, Callable[[int, int], Awaitable[None]]],
    Awaitable[dict[str, int]],
]
AssembleStage = Callable[[str], Awaitable[None]]


async def _default_collect(
    maintenance_id: str,
    tenant_group: TenantGroup,
    scope: str,
    progress: Callable[[int, int], Awaitable[None]],
) -> dict[str, int]:
    from app.services.device_collection import get_device_collection_service

    return await get_device_collection_service().collect(
        maintenance_id, tenant_group, scope, progress=progress,
    )


async def _default_assemble(maintenance_id: str) -> None:
    from app.services.client_assembly import assemble_clients
    from app.services.client_ping import ping_clients

    # 先拼一次才知道這次有哪些客戶端、IP 是什麼；Ping 一輪；再留快照。
    # 快照裡的 Ping 就是這一輪的結果：客戶端不另外定時 Ping
    await assemble_clients(maintenance_id, snapshot=False)
    try:
        await ping_clients(maintenance_id)
    except Exception:
        logger.exception("client ping failed for %s; the snapshot goes on without it", maintenance_id)
    # 每次撈取結束都留一份快照：Client 頁的一欄
    await assemble_clients(maintenance_id, snapshot=True)


# ── 可替換的對外動作（測試時換成假的）────────────────────────────

PingFn = Callable[[TenantGroup, list[str]], Awaitable[dict[str, bool]]]
SnmpProbeFn = Callable[[str], Awaitable[DeviceIdentityData]]
ApiProbeFn = Callable[
    [str, TenantGroup, DeviceType | None, str],
    Awaitable[DeviceIdentityData | None],
]
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def _default_ping(
    tenant_group: TenantGroup, addresses: list[str],
) -> dict[str, bool]:
    from app.services.ping_service import ping_addresses

    return await ping_addresses(tenant_group, addresses)


async def _default_snmp_probe(ip: str) -> DeviceIdentityData:
    """用 SNMP 探測身分。失敗時拋出 SnmpError（含逾時）。"""
    from app.snmp.collection_service import get_snmp_collection_service
    from app.snmp.engine import SnmpError, SnmpTimeoutError
    from app.snmp.identity import probe_identity
    from app.snmp.session_cache import SnmpSessionCache

    communities = settings.snmp_community_list
    if not communities:
        raise SnmpError("no SNMP community configured")

    engine = get_snmp_collection_service().engine
    cache = SnmpSessionCache(
        engine=engine,
        communities=communities,
        port=settings.snmp_port,
        timeout=settings.snmp_timeout,
        retries=settings.snmp_retries,
    )

    # 使用者明確要求探測：先前「最近不通」的記號不該擋住這次。
    SnmpSessionCache.forget_negative(ip)
    remembered = SnmpSessionCache.is_community_known(ip)
    try:
        return await probe_identity(await cache.get_target(ip), engine)
    except SnmpTimeoutError:
        if not remembered:
            raise
        # 記住的 community 不再有效（可能換機了）→ 忘掉，從頭試一次。
        SnmpSessionCache.forget(ip)
        return await probe_identity(await cache.get_target(ip), engine)


async def _default_api_probe(
    ip: str,
    tenant_group: TenantGroup,
    vendor_hint: DeviceType | None,
    maintenance_id: str,
) -> DeviceIdentityData | None:
    from app.fetchers.identity import fetch_identity_via_api

    return await fetch_identity_via_api(
        ip,
        tenant_group=tenant_group,
        vendor_hint=vendor_hint,
        maintenance_id=maintenance_id,
    )


# ── 單台設備的探測（純邏輯，不碰資料庫）──────────────────────────


@dataclass(frozen=True)
class DeviceSnapshot:
    """探測一台設備所需的資訊（從資料庫讀出後就與 session 無關）。"""

    id: int
    ip: str
    preferred_source: str | None     # 上次成功取得身分的方式
    vendor_hint: DeviceType | None


@dataclass(frozen=True)
class ProbeOutcome:
    device_id: int
    ip: str
    observed: DeviceIdentityData | None = None
    source: str | None = None
    error: str | None = None
    skipped_unreachable: bool = False


def _merge(
    primary: DeviceIdentityData, extra: DeviceIdentityData,
) -> DeviceIdentityData:
    """以 primary 為主，缺的欄位用 extra 補。"""
    return DeviceIdentityData(
        serial_number=primary.serial_number or extra.serial_number,
        hostname=primary.hostname or extra.hostname,
        vendor=primary.vendor or extra.vendor,
        model=primary.model or extra.model,
    )


def _to_device_type(value: str | None) -> DeviceType | None:
    if not value:
        return None
    try:
        return DeviceType(value)
    except ValueError:
        return None


async def probe_device(
    device: DeviceSnapshot,
    *,
    tenant_group: TenantGroup,
    maintenance_id: str,
    snmp_probe: SnmpProbeFn,
    api_probe: ApiProbeFn,
    force_snmp_first: bool = False,
) -> ProbeOutcome:
    """取得一台設備的身分。固定用 SNMP，沒有備援：取不到就是失敗。

    （api_probe 與下面合併兩種來源的邏輯保留著，IDENTITY_METHODS 加回 "api"
    就會恢復備援。）
    """
    order = list(IDENTITY_METHODS)

    best: DeviceIdentityData | None = None
    best_source: str | None = None
    errors: list[str] = []

    for method in order:
        found: DeviceIdentityData | None = None
        try:
            if method == "snmp":
                found = await snmp_probe(device.ip)
            else:
                hint = (best.vendor if best else None) or device.vendor_hint
                found = await api_probe(
                    device.ip, tenant_group, hint, maintenance_id,
                )
                if found is None:
                    errors.append("API: 未設定或沒有回應")
        except Exception as e:  # 單台失敗不可影響其他設備
            errors.append(f"{method.upper()}: {type(e).__name__}")
            logger.debug("Identity %s probe failed for %s: %s", method, device.ip, e)

        if found is None:
            continue

        if best is None:
            best, best_source = found, method
        elif found.serial_number and not best.serial_number:
            # 第二種方式補到了序號：以它為準，其餘欄位互補
            best, best_source = _merge(found, best), method
        else:
            best = _merge(best, found)

        if best.serial_number:
            break

    if best is None:
        return ProbeOutcome(
            device_id=device.id, ip=device.ip, error="；".join(errors)[:500],
        )
    return ProbeOutcome(
        device_id=device.id, ip=device.ip, observed=best, source=best_source,
    )


# ── 執行一次探索 ─────────────────────────────────────────────────


def _naive_now() -> datetime:
    return now_utc().replace(tzinfo=None)


def _default_session_factory() -> AbstractAsyncContextManager[AsyncSession]:
    from app.db.base import get_session_context

    return get_session_context()


class DiscoveryService:
    """探索流程。對外動作都可注入，方便測試。"""

    def __init__(
        self,
        *,
        session_factory: SessionFactory | None = None,
        ping: PingFn | None = None,
        snmp_probe: SnmpProbeFn | None = None,
        api_probe: ApiProbeFn | None = None,
        concurrency: int | None = None,
        collect: CollectStage | None = None,
        assemble: AssembleStage | None = None,
    ) -> None:
        self._session_factory = session_factory or _default_session_factory
        self._ping = ping or _default_ping
        self._snmp_probe = snmp_probe or _default_snmp_probe
        self._api_probe = api_probe or _default_api_probe
        self._concurrency = concurrency or settings.discovery_concurrency
        self._collect = collect or _default_collect
        self._assemble = assemble or _default_assemble
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # 進行中的那次範圍比較小時，使用者要求的完整撈取先記在這裡，結束後接著跑
        self._queued: dict[str, dict[str, Any]] = {}
        # 「有沒有在跑」到「記下這一次」之間不能有第二個人插進來
        self._starting = asyncio.Lock()

    # ── 啟動 / 查詢 ──

    async def start(
        self,
        maintenance_id: str,
        *,
        trigger: str = "manual",
        triggered_by: str | None = None,
        force_snmp_first: bool = False,
        scope: str | None = None,
    ) -> tuple[int, bool]:
        """在背景啟動一次執行。

        scope:
            None     — 只探索（Ping + 辨識設備）
            "client" — 探索後撈 Client 相關項目（MAC 表、介面狀態、ACL）
            "full"   — 探索後撈全部項目

        Returns:
            (run_id, started)。已有一次在執行時回傳那一次的 id 與 False。

        Raises:
            DiscoveryError: 專案不存在或尚未設定廠區。
        """
        async with self._starting:
            async with self._session_factory() as session:
                maintenance = (
                    await session.execute(
                        select(MaintenanceConfig).where(
                            MaintenanceConfig.maintenance_id == maintenance_id,
                        )
                    )
                ).scalars().first()
                if maintenance is None:
                    raise DiscoveryError(f"專案 {maintenance_id} 不存在")
                if maintenance.tenant_group is None:
                    raise DiscoveryError(f"專案 {maintenance_id} 尚未設定廠區")
                tenant_group = TenantGroup(maintenance.tenant_group)

                running = await self._find_running(session, maintenance_id)
                if running is not None:
                    if scope == "full" and running.scope != "full":
                        self._queued[maintenance_id] = {
                            "trigger": trigger,
                            "triggered_by": triggered_by,
                            "force_snmp_first": force_snmp_first,
                        }
                    return running.id, False

                run = CollectionRun(
                    maintenance_id=maintenance_id,
                    trigger=trigger,
                    triggered_by=triggered_by,
                    scope=scope,
                    status=RunStatus.RUNNING.value,
                    stage="ping",
                    total_devices=0,
                    processed_devices=0,
                    started_at=_naive_now(),
                )
                session.add(run)
                if scope == "full":
                    from app.services import auto_collect
                    auto_collect.clear_list_changed(maintenance)
                await session.flush()
                run_id = run.id

            task = asyncio.create_task(
                self._run_guarded(
                    run_id, maintenance_id, tenant_group, force_snmp_first, scope,
                ),
                name=f"discovery_{maintenance_id}",
            )
            self._tasks[maintenance_id] = task
            task.add_done_callback(
                lambda t: self._tasks.pop(maintenance_id, None)
                if self._tasks.get(maintenance_id) is t else None
            )
            return run_id, True

    def full_queued(self, maintenance_id: str) -> bool:
        """目前這次結束後，是不是還有一次完整撈取等著跑。"""
        return maintenance_id in self._queued

    async def cancel(self, maintenance_id: str) -> None:
        """停掉該專案正在跑的那一次（刪除施工時用），排隊中的也取消。"""
        # 停掉一次之後，可能剛好又有一次接著啟動：停到沒有為止
        for _ in range(5):
            async with self._starting:
                self._queued.pop(maintenance_id, None)
                task = self._tasks.get(maintenance_id)
                if task is None or task.done():
                    return
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def wait(self, maintenance_id: str) -> None:
        """等待該專案目前的探索結束（主要給測試用）。"""
        # 這一次跑完可能接著跑排隊中的完整撈取：等到都跑完
        for _ in range(5):
            task = self._tasks.get(maintenance_id)
            if task is None or task.done():
                return
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise  # 被取消的是等的人，不是那一次執行
            except Exception:
                pass

    async def _find_running(
        self, session: AsyncSession, maintenance_id: str,
    ) -> CollectionRun | None:
        """找出仍在執行的那一次；太久沒結束的視為中斷並標記。"""
        rows = (
            await session.execute(
                select(CollectionRun).where(
                    CollectionRun.maintenance_id == maintenance_id,
                    CollectionRun.status == RunStatus.RUNNING.value,
                )
            )
        ).scalars().all()

        alive: CollectionRun | None = None
        cutoff = _naive_now() - STALE_RUN_AFTER
        local = self._tasks.get(maintenance_id)
        for run in rows:
            in_this_process = local is not None and not local.done()
            if run.started_at < cutoff and not in_this_process:
                run.status = RunStatus.INTERRUPTED.value
                run.finished_at = _naive_now()
                run.error = "執行逾時未結束，視為中斷"
            else:
                alive = run
        await session.flush()
        return alive

    # ── 執行本體 ──

    async def _run_guarded(
        self,
        run_id: int,
        maintenance_id: str,
        tenant_group: TenantGroup,
        force_snmp_first: bool,
        scope: str | None = None,
    ) -> None:
        try:
            await self._run(
                run_id, maintenance_id, tenant_group, force_snmp_first, scope,
            )
        except asyncio.CancelledError:
            self._queued.pop(maintenance_id, None)
            await self._finish(run_id, RunStatus.INTERRUPTED, error="已中止")
            raise
        except Exception as e:
            logger.exception("Discovery run %d failed", run_id)
            await self._finish(
                run_id, RunStatus.FAILED, error=plain_reason(e),
            )
        # 和 start() 用同一把鎖：不然它剛看到「還在跑」、正要排隊時，這裡已經
        # 看過佇列是空的，那次完整撈取就沒有人接手了
        async with self._starting:
            queued = self._queued.pop(maintenance_id, None)
        if queued is not None:
            try:
                await self.start(maintenance_id, scope="full", **queued)
            except Exception:
                logger.exception("Queued full collection for %s did not start", maintenance_id)

    async def _run(
        self,
        run_id: int,
        maintenance_id: str,
        tenant_group: TenantGroup,
        force_snmp_first: bool,
        scope: str | None = None,
    ) -> None:
        # 讀出設備清單後立刻釋放連線
        async with self._session_factory() as session:
            devices = (
                await session.execute(
                    select(Device).where(
                        Device.maintenance_id == maintenance_id,
                    )
                )
            ).scalars().all()
            snapshots = [
                DeviceSnapshot(
                    id=d.id,
                    ip=d.ip_address,
                    preferred_source=d.identity_source,
                    vendor_hint=_to_device_type(d.vendor or d.vendor_hint),
                )
                for d in devices
            ]
            await session.execute(
                update(CollectionRun)
                .where(CollectionRun.id == run_id)
                .values(total_devices=len(snapshots))
            )

        counts: Counter[str] = Counter()

        # ── 階段 1：Ping ──
        reachability = await self._ping(tenant_group, [s.ip for s in snapshots])
        # 不通的再確認一次：只掉一次 Ping 就整台不撈，它身上的客戶端會全部變成沒看到
        silent = [ip for ip, ok in reachability.items() if ok is False]
        if silent:
            again = await self._ping(tenant_group, silent)
            reachability.update({ip: True for ip, ok in again.items() if ok})
        pinged_at = _naive_now()

        to_probe: list[DeviceSnapshot] = []
        unreachable: list[DeviceSnapshot] = []
        for snap in snapshots:
            state = reachability.get(snap.ip)
            if state is False and not settings.discovery_probe_unpingable:
                unreachable.append(snap)
            else:
                to_probe.append(snap)  # 通，或 Ping 服務沒回答（不知道）

        async with self._session_factory() as session:
            for snap in snapshots:
                if snap.ip not in reachability:
                    continue
                await session.execute(
                    update(Device)
                    .where(Device.id == snap.id)
                    .values(
                        is_reachable=reachability[snap.ip],
                        last_ping_at=pinged_at,
                    )
                )
            if unreachable:
                await session.execute(
                    update(Device)
                    .where(Device.id.in_([s.id for s in unreachable]))
                    .values(
                        probe_status=ProbeStatus.UNREACHABLE.value,
                        probe_error="Ping 不通",
                        last_probed_at=pinged_at,
                    )
                )
            if unreachable:
                counts[ProbeStatus.UNREACHABLE.value] = len(unreachable)
            await session.execute(
                update(CollectionRun)
                .where(CollectionRun.id == run_id)
                .values(stage="identify", processed_devices=len(unreachable))
            )

        # ── 階段 2 + 3：認識設備，分批存檔 ──
        processed = len(unreachable)
        async for batch in self._probe_in_batches(
            to_probe, tenant_group, maintenance_id, force_snmp_first,
        ):
            processed += len(batch)
            counts.update(await self._save_batch(batch, run_id, processed))

        # ── 階段 4：撈資料，記到設備 + 序號名下 ──
        if scope is not None:
            await self._set_stage(run_id, "collect", processed=0)

            async def progress(done: int, total: int) -> None:
                await self._set_stage(
                    run_id, "collect", processed=done, total=total,
                )

            counts.update(
                await self._collect(maintenance_id, tenant_group, scope, progress)
            )

            # ── 階段 5：用剛撈到的資料重新拼裝 Client 狀態 ──
            await self._set_stage(run_id, "assemble")
            try:
                await self._assemble(maintenance_id)
            except Exception as e:
                # 資料已經存好了，拼裝失敗不該讓整次執行算失敗；
                # 定時的拼裝工作稍後會再試。
                logger.exception("Client assembly failed for %s", maintenance_id)
                counts["assemble_failed"] = 1
                await self._set_stage(
                    run_id, "assemble",
                    error=f"客戶端拼裝失敗：{plain_reason(e)}",
                )

        await self._finish(run_id, RunStatus.DONE, summary=dict(counts))
        logger.info(
            "Discovery run %d for %s done: %s", run_id, maintenance_id, dict(counts),
        )

    async def _probe_in_batches(
        self,
        devices: list[DeviceSnapshot],
        tenant_group: TenantGroup,
        maintenance_id: str,
        force_snmp_first: bool,
    ) -> AsyncIterator[list[ProbeOutcome]]:
        """限制同時探測的台數；每完成 SAVE_BATCH 台交出一批。"""
        if not devices:
            return
        sem = asyncio.Semaphore(self._concurrency)

        async def one(device: DeviceSnapshot) -> ProbeOutcome:
            async with sem:
                return await probe_device(
                    device,
                    tenant_group=tenant_group,
                    maintenance_id=maintenance_id,
                    snmp_probe=self._snmp_probe,
                    api_probe=self._api_probe,
                    force_snmp_first=force_snmp_first,
                )

        tasks = [asyncio.create_task(one(d)) for d in devices]
        batch: list[ProbeOutcome] = []
        try:
            for finished in asyncio.as_completed(tasks):
                batch.append(await finished)
                if len(batch) >= SAVE_BATCH:
                    yield batch
                    batch = []
            if batch:
                yield batch
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()

    async def _save_batch(
        self, batch: list[ProbeOutcome], run_id: int, processed: int,
    ) -> Counter[str]:
        """存一批探測結果。撞到別的工作正在寫（鎖、死結）就整批重來，不讓整次撈取失敗。"""
        for attempt in range(1, SAVE_ATTEMPTS + 1):
            counts: Counter[str] = Counter()
            try:
                async with self._session_factory() as session:
                    for outcome in batch:
                        # 一台存不進去（例如名稱超過欄位長度）只跳過那一台
                        try:
                            async with session.begin_nested():
                                await self._save_outcome(session, outcome, counts)
                        except Exception as e:
                            if is_lock_error(e):
                                raise
                            counts["save_failed"] += 1
                            logger.exception(
                                "Discovery: could not save device %s", outcome.device_id,
                            )
                    await session.execute(
                        update(CollectionRun)
                        .where(CollectionRun.id == run_id)
                        .values(processed_devices=processed)
                    )
                return counts
            except Exception as e:
                if not is_lock_error(e) or attempt == SAVE_ATTEMPTS:
                    raise
                logger.warning(
                    "Discovery: database busy while saving %d devices (attempt %d/%d), retrying",
                    len(batch), attempt, SAVE_ATTEMPTS,
                )
                await asyncio.sleep(SAVE_RETRY_WAIT * attempt)
        return Counter()

    async def _save_outcome(
        self,
        session: AsyncSession,
        outcome: ProbeOutcome,
        counts: Counter[str],
    ) -> None:
        device = await session.get(Device, outcome.device_id)
        if device is None:  # 探測期間被使用者刪掉
            return
        device.last_probed_at = _naive_now()

        if outcome.observed is None:
            device.probe_status = ProbeStatus.NO_ACCESS.value
            device.probe_error = outcome.error or "SNMP 與 API 都沒有回應"
            counts[ProbeStatus.NO_ACCESS.value] += 1
            return

        result = await apply_observation(
            session, device, outcome.observed, source=outcome.source or "snmp",
        )
        if result.change == IdentityChange.SERIAL_UNKNOWN:
            if result.identity.serial_number is not None:
                status = ProbeStatus.UNCONFIRMED
                device.probe_error = "有回應但取不到序號，無法確認是否仍是同一台"
            else:
                status = ProbeStatus.NO_SERIAL
                device.probe_error = "SNMP 與 API 都取不到序號"
        elif result.identity.serial_number is None:
            status = ProbeStatus.NO_SERIAL
            device.probe_error = "SNMP 與 API 都取不到序號"
        else:
            status = ProbeStatus.OK
            device.probe_error = None

        device.probe_status = status.value
        counts[status.value] += 1
        if result.change in (IdentityChange.REPLACED, IdentityChange.RENAMED):
            counts[result.change.value] += 1

    async def _set_stage(
        self,
        run_id: int,
        stage: str,
        *,
        processed: int | None = None,
        total: int | None = None,
        error: str | None = None,
    ) -> None:
        values: dict[str, object] = {"stage": stage}
        if processed is not None:
            values["processed_devices"] = processed
        if total is not None:
            values["total_devices"] = total
        if error is not None:
            values["error"] = error
        async with self._session_factory() as session:
            await session.execute(
                update(CollectionRun)
                .where(CollectionRun.id == run_id)
                .values(**values)
            )

    async def _finish(
        self,
        run_id: int,
        status: RunStatus,
        *,
        summary: dict[str, int] | None = None,
        error: str | None = None,
    ) -> None:
        try:
            async with self._session_factory() as session:
                values: dict[str, object] = {
                    "status": status.value,
                    "finished_at": _naive_now(),
                }
                if status == RunStatus.DONE:
                    values["stage"] = "done"
                if summary is not None:
                    values["summary"] = summary
                if error is not None:
                    values["error"] = error
                await session.execute(
                    update(CollectionRun)
                    .where(CollectionRun.id == run_id)
                    .values(**values)
                )
        except Exception:
            logger.exception("Could not record final state of run %d", run_id)
        from app.core.shared import forget

        forget()      # 撈完一輪：畫面不要再拿之前算好的


async def mark_interrupted_runs(
    session_factory: SessionFactory | None = None,
) -> int:
    """服務啟動時呼叫：上次行程留下的「執行中」紀錄都已經不會再動了。"""
    factory = session_factory or _default_session_factory
    async with factory() as session:
        result = await session.execute(
            update(CollectionRun)
            .where(CollectionRun.status == RunStatus.RUNNING.value)
            .values(
                status=RunStatus.INTERRUPTED.value,
                finished_at=_naive_now(),
                error="服務重新啟動",
            )
        )
        return result.rowcount or 0


async def latest_run(
    session: AsyncSession, maintenance_id: str,
) -> CollectionRun | None:
    result = await session.execute(
        select(CollectionRun)
        .where(CollectionRun.maintenance_id == maintenance_id)
        .order_by(CollectionRun.id.desc())
        .limit(1)
    )
    return result.scalars().first()


# ── Singleton ────────────────────────────────────────────────────

_service: DiscoveryService | None = None


def get_discovery_service() -> DiscoveryService:
    global _service
    if _service is None:
        _service = DiscoveryService()
    return _service
