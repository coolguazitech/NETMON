"""
設備身分判定 — 把「這次探測到的身分」對到「這個 IP 已知的設備」。

採集以 IP 出發，但資料要記在實體設備（序號）名下。每次探測到身分後
呼叫 apply_observation()，它會判斷這次看到的是：

    FIRST_SEEN      這個 IP 第一次取得身分
    UNCHANGED       同一台，沒有變化
    RENAMED         同一台（序號相同），hostname 變了
    REPLACED        換機了（序號不同）
    SERIAL_LEARNED  原本序號未知，這次取得了 — 視為同一台，補上序號
    SERIAL_UNKNOWN  這次取不到序號，無法判斷是否換機 — 保持現狀

並更新 Device / DeviceIdentity。換機時舊的 DeviceIdentity 會保留
（is_current = False），它名下的採集資料要留著做換機前後對照。

判斷規則本身是純函式 classify()，不碰資料庫，方便單獨測試。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import roles
from app.core.timezone import now_utc
from app.db.models import Device, DeviceIdentity
from app.parsers.protocols import DeviceIdentityData

logger = logging.getLogger(__name__)


class IdentityChange(str, Enum):
    """一次身分探測相對於已知狀態的變化。"""

    FIRST_SEEN = "first_seen"
    UNCHANGED = "unchanged"
    RENAMED = "renamed"
    REPLACED = "replaced"
    SERIAL_LEARNED = "serial_learned"
    SERIAL_UNKNOWN = "serial_unknown"


@dataclass(frozen=True)
class IdentityResult:
    """apply_observation() 的結果。

    identity: 現在這台設備的紀錄（採集資料應記在它名下）。
    previous: 只有 REPLACED 時有值 — 被換下來的那台。
    """

    change: IdentityChange
    identity: DeviceIdentity
    previous: DeviceIdentity | None = None


_HARDWARE_CHECKS = ("fan", "power", "transceiver", "error_count", "version")


def classify(
    current: DeviceIdentity | None,
    observed: DeviceIdentityData,
) -> IdentityChange:
    """判斷這次探測相對於目前已知身分的變化（純函式）。

    序號是唯一的判斷依據：hostname 可以改、廠牌與型號可能因來源不同而
    有出入，只有序號變了才算換機。取不到序號時一律不下「換機」的結論 —
    寧可漏報也不誤報，因為誤報會把同一台設備的資料拆成兩份。
    """
    if current is None:
        return IdentityChange.FIRST_SEEN

    if observed.serial_number is None:
        return IdentityChange.SERIAL_UNKNOWN

    if current.serial_number is None:
        return IdentityChange.SERIAL_LEARNED

    if current.serial_number != observed.serial_number:
        return IdentityChange.REPLACED

    if (
        observed.hostname
        and current.hostname
        and observed.hostname != current.hostname
    ):
        return IdentityChange.RENAMED

    return IdentityChange.UNCHANGED


def _naive_utc(moment: datetime) -> datetime:
    """DB 的 DateTime 欄位不帶時區，統一存 UTC 的 naive 值。"""
    if moment.tzinfo is not None:
        return moment.astimezone(UTC).replace(tzinfo=None)
    return moment


def _fill_details(
    identity: DeviceIdentity,
    observed: DeviceIdentityData,
    seen_at: datetime,
) -> None:
    """用這次探測到的值更新 identity；沒探測到的欄位保留原值。

    保留原值是因為兩種來源能取得的欄位不同（例如 API 取不到 hostname），
    不能讓一次資訊較少的探測把先前已知的資料清掉。
    """
    if observed.hostname and observed.hostname != identity.hostname:
        if identity.hostname:
            identity.previous_hostname = identity.hostname
            identity.hostname_changed_at = seen_at
        identity.hostname = observed.hostname
    if observed.vendor is not None:
        identity.vendor = observed.vendor.value
    if observed.model:
        identity.model = observed.model
    identity.last_seen_at = seen_at


def _sync_device(
    device: Device,
    identity: DeviceIdentity,
    source: str,
    seen_at: datetime,
) -> None:
    """把目前這台的身分同步到 Device 的快取欄位。"""
    device.current_serial = identity.serial_number
    # 名稱第一次出現或改了，而且是最上層的設備：自動標成 Gateway（要向它撈 ARP）。
    # 只在名稱變動時做，使用者之後手動取消不會被標回來。
    if identity.hostname != device.hostname and roles.role_of(identity.hostname) == roles.RT:
        device.is_gateway = True
    device.hostname = identity.hostname
    device.vendor = identity.vendor
    device.model = identity.model
    device.identity_source = source
    device.last_identified_at = seen_at


async def get_current_identity(
    session: AsyncSession, device_id: int,
) -> DeviceIdentity | None:
    """取得某個 Device 目前這台的身分紀錄。"""
    result = await session.execute(
        select(DeviceIdentity).where(
            DeviceIdentity.device_id == device_id,
            DeviceIdentity.is_current.is_(True),
        )
    )
    return result.scalars().first()


async def apply_observation(
    session: AsyncSession,
    device: Device,
    observed: DeviceIdentityData,
    *,
    source: str,
    seen_at: datetime | None = None,
) -> IdentityResult:
    """記錄一次身分探測，更新 Device / DeviceIdentity。

    Args:
        device: 必須已存在於 session（有 id）。
        observed: 探測到的身分。
        source: 身分來源，"snmp" 或 "api"。
        seen_at: 探測時間，預設為現在。

    不會 commit — 由呼叫端的 session 管理交易。
    """
    seen_at = _naive_utc(seen_at or now_utc())
    current = await get_current_identity(session, device.id)
    change = classify(current, observed)
    previous: DeviceIdentity | None = None

    if change == IdentityChange.FIRST_SEEN:
        identity = DeviceIdentity(
            device_id=device.id,
            serial_number=observed.serial_number,
            is_current=True,
            first_seen_at=seen_at,
            last_seen_at=seen_at,
        )
        session.add(identity)
        _fill_details(identity, observed, seen_at)

    elif change == IdentityChange.REPLACED:
        assert current is not None
        previous = current
        previous.is_current = False

        # 同一個序號以前在這個 IP 出現過（例如換機後又換回來）→ 沿用舊紀錄，
        # 不新建，否則會違反 (device_id, serial_number) 唯一性。
        result = await session.execute(
            select(DeviceIdentity).where(
                DeviceIdentity.device_id == device.id,
                DeviceIdentity.serial_number == observed.serial_number,
            )
        )
        identity = result.scalars().first()  # type: ignore[assignment]
        if identity is None:
            identity = DeviceIdentity(
                device_id=device.id,
                serial_number=observed.serial_number,
                first_seen_at=seen_at,
                last_seen_at=seen_at,
            )
            session.add(identity)
        identity.is_current = True
        _fill_details(identity, observed, seen_at)
        # 針對舊機身硬體按的「略過」不沿用到新機身（例如舊的那台本來就壞一顆風扇）；
        # UPLINK 的略過看的是位置不是機身，留著。
        # 細項的略過寫成「項目:細項」、關注前面多「track@」，一樣跟著舊的那一台走
        kept = [
            c for c in (device.ignored_checks or [])
            if str(c).split("@", 1)[-1].split(":", 1)[0] not in _HARDWARE_CHECKS
        ]
        if kept != (device.ignored_checks or []):
            device.ignored_checks = kept or None

        logger.warning(
            "Device %s (%s) replaced: serial %s -> %s",
            device.ip_address, device.maintenance_id,
            previous.serial_number, identity.serial_number,
        )

    else:
        # UNCHANGED / RENAMED / SERIAL_LEARNED / SERIAL_UNKNOWN：同一筆紀錄
        assert current is not None
        identity = current
        if change == IdentityChange.SERIAL_LEARNED:
            identity.serial_number = observed.serial_number

        # 這次取不到序號、但已知這個 IP 上是哪個序號：無法確認現在回應的
        # 還是不是那一台，所以不更新它的任何資料（包含最後出現時間）。
        # 否則換機後若只有 API 通、又取不到序號，新機的 hostname 會被
        # 寫到舊機名下。
        unconfirmed = (
            change == IdentityChange.SERIAL_UNKNOWN
            and identity.serial_number is not None
        )
        if not unconfirmed:
            _fill_details(identity, observed, seen_at)

        if change == IdentityChange.RENAMED:
            logger.info(
                "Device %s (%s) renamed: %s -> %s (serial %s)",
                device.ip_address, device.maintenance_id,
                identity.previous_hostname, identity.hostname,
                identity.serial_number,
            )

    await session.flush()
    if not (
        change == IdentityChange.SERIAL_UNKNOWN
        and identity.serial_number is not None
    ):
        _sync_device(device, identity, source, seen_at)
        await session.flush()

    return IdentityResult(change=change, identity=identity, previous=previous)
