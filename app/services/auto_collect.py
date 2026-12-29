"""
自動撈取的頻率：每個專案自己決定多久撈一次 Client 相關資料。

設定存在 MaintenanceConfig.config_data["auto_collect_minutes"]：
沒設定 = 用系統預設（AUTO_COLLECT_INTERVAL_SECONDS），0 = 不自動撈。
第一次快照（維修前的基準）要使用者自己按；做過之後才開始自動撈。
排程每分鐘看一次哪些專案「到時間了」；手動撈取也會重新起算。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import CollectionRun, MaintenanceConfig

KEY = "auto_collect_minutes"
MIN_MINUTES = 5
MAX_MINUTES = 24 * 60
# 排程多久檢查一次有沒有專案到時間
TICK_SECONDS = 60


def default_minutes() -> int:
    return max(MIN_MINUTES, settings.auto_collect_interval_seconds // 60)


def valid(minutes: int) -> bool:
    return minutes == 0 or MIN_MINUTES <= minutes <= MAX_MINUTES


def minutes_of(maintenance: MaintenanceConfig | None) -> int:
    """這個專案多久自動撈一次（分鐘）；0 = 不自動撈。"""
    data = maintenance.config_data if maintenance is not None else None
    value = data.get(KEY) if isinstance(data, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and valid(value):
        return value
    return default_minutes()


def full_minutes_of(maintenance: MaintenanceConfig | None) -> int:
    """「全部項目」實際上多久會自動撈一次（分鐘）；0 = 不會自動撈。"""
    minutes = minutes_of(maintenance)
    seconds = settings.auto_full_collect_interval_seconds
    if minutes == 0 or seconds <= 0:
        return 0
    return max(minutes, seconds // 60)


async def _maintenance(
    session: AsyncSession, maintenance_id: str,
) -> MaintenanceConfig | None:
    return (
        await session.execute(
            select(MaintenanceConfig).where(
                MaintenanceConfig.maintenance_id == maintenance_id,
            )
        )
    ).scalars().first()


async def set_minutes(
    session: AsyncSession, maintenance_id: str, minutes: int,
) -> bool:
    """存下頻率。專案不存在回 False。不 commit。"""
    maintenance = await _maintenance(session, maintenance_id)
    if maintenance is None:
        return False
    data = dict(maintenance.config_data or {})
    data[KEY] = minutes
    maintenance.config_data = data  # 換成新物件，JSON 欄位才會被寫回
    await session.flush()
    return True


# 一次撈取失敗後隔多久再試（比正常間隔短，但不會每分鐘重試）
RETRY_AFTER = timedelta(minutes=5)
_SLACK = timedelta(seconds=TICK_SECONDS / 2)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _last_started(
    session: AsyncSession, maintenance_id: str, *conditions: Any,
) -> datetime | None:
    return (
        await session.execute(
            select(CollectionRun.started_at)
            .where(CollectionRun.maintenance_id == maintenance_id, *conditions)
            .order_by(CollectionRun.id.desc())
            .limit(1)
        )
    ).scalar()


async def is_due(
    session: AsyncSession, maintenance_id: str, now: datetime | None = None,
) -> bool:
    """距離上一次撈取（不論自動或手動）是否已經超過設定的間隔。

    只有探索、沒撈資料的那幾次（例如加入設備時）不算；
    上一次失敗或中斷的話，RETRY_AFTER 之後就再試。
    """
    minutes = minutes_of(await _maintenance(session, maintenance_id))
    if minutes == 0:
        return False
    now = now or _now()
    collected = CollectionRun.scope.is_not(None)
    last = await _last_started(session, maintenance_id, collected)
    if last is None:
        # 第一次快照是維修前的基準：要使用者自己按，系統不會偷偷先撈
        return False
    interval = timedelta(minutes=minutes)
    last_good = await _last_started(
        session, maintenance_id, collected,
        CollectionRun.status.in_(("done", "running")),
    )
    if last_good != last:  # 最近一次沒有成功
        interval = min(interval, RETRY_AFTER)
    # 排程每 TICK_SECONDS 才看一次，留半個 tick 的餘裕免得每次都晚一分鐘
    return now - last >= interval - _SLACK


async def last_full_collect(
    session: AsyncSession, maintenance_id: str,
) -> datetime | None:
    """上一次「全部項目」撈取完成的開始時間。"""
    return await _last_started(
        session, maintenance_id,
        CollectionRun.scope == "full", CollectionRun.status == "done",
    )


LIST_CHANGED_KEY = "list_changed_at"


async def mark_list_changed(session: AsyncSession, maintenance_id: str) -> None:
    """設備清單動過（加入、移除、改 Router）：記下時間，不馬上重撈（呼叫的人負責 commit）。

    連續調整清單時每改一次就全部重撈，會把設備、API 和 AI 打爆；
    改成提醒使用者，調整完再自己按一次，或等下一次自動撈取。
    """
    maintenance = (
        await session.execute(
            select(MaintenanceConfig).where(
                MaintenanceConfig.maintenance_id == maintenance_id,
            )
        )
    ).scalars().first()
    if maintenance is None:
        return
    data = dict(maintenance.config_data or {})
    data[LIST_CHANGED_KEY] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    maintenance.config_data = data  # 換成新物件，JSON 欄位才會被寫回


def clear_list_changed(maintenance: Any) -> None:
    """一次完整撈取開始了：之前的異動這一次都會撈到（呼叫的人負責 commit）。"""
    data = maintenance.config_data
    if isinstance(data, dict) and LIST_CHANGED_KEY in data:
        maintenance.config_data = {k: v for k, v in data.items() if k != LIST_CHANGED_KEY}


def list_changed_since(maintenance: Any, last_full: datetime | None) -> bool:
    """清單動過之後，還沒有開始過任何一次完整撈取。

    還沒做過第一次快照時不算：那時要提醒的是「先做第一次快照」。
    """
    data = maintenance.config_data if maintenance is not None else None
    return last_full is not None and isinstance(data, dict) and bool(data.get(LIST_CHANGED_KEY))


async def first_full_collect(
    session: AsyncSession, maintenance_id: str,
) -> datetime | None:
    """第一次「全部項目」撈取完成的開始時間：維修前的基準。"""
    return (
        await session.execute(
            select(CollectionRun.started_at)
            .where(
                CollectionRun.maintenance_id == maintenance_id,
                CollectionRun.scope == "full", CollectionRun.status == "done",
            )
            .order_by(CollectionRun.id)
            .limit(1)
        )
    ).scalar()


async def full_is_due(
    session: AsyncSession, maintenance_id: str, now: datetime | None = None,
) -> bool:
    """這一次自動撈取要不要撈全部項目。

    平常只撈會隨客戶端變動的項目；電源、風扇、光模組、介面錯誤、UPLINK、版本
    每隔 AUTO_FULL_COLLECT_INTERVAL_SECONDS 才跟著撈一次。
    """
    seconds = settings.auto_full_collect_interval_seconds
    if seconds <= 0:
        return False
    last = await last_full_collect(session, maintenance_id)
    if last is None:
        return True
    return (now or _now()) - last >= timedelta(seconds=seconds) - _SLACK
