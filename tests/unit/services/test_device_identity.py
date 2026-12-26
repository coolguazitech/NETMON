"""Unit tests for device identity resolution (app.services.device_identity)."""
from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.enums import DeviceType, TenantGroup
from app.db.base import Base
from app.db.models import Device, DeviceIdentity
from app.parsers.protocols import DeviceIdentityData
from app.services.device_identity import (
    IdentityChange,
    apply_observation,
    classify,
    get_current_identity,
)

pytest.importorskip("aiosqlite")

T0 = datetime(2026, 12, 1, 8, 0, 0)


def obs(
    serial: str | None = "SN-A",
    hostname: str | None = "SW-01",
    vendor: DeviceType | None = DeviceType.HPE,
    model: str | None = "FF 5710",
) -> DeviceIdentityData:
    return DeviceIdentityData(
        serial_number=serial, hostname=hostname, vendor=vendor, model=model,
    )


def known(serial: str | None = "SN-A", hostname: str | None = "SW-01") -> DeviceIdentity:
    return DeviceIdentity(
        device_id=1, serial_number=serial, hostname=hostname,
        is_current=True, first_seen_at=T0, last_seen_at=T0,
    )


# ── classify (pure) ──────────────────────────────────────────────


def test_classify_first_seen() -> None:
    assert classify(None, obs()) == IdentityChange.FIRST_SEEN
    assert classify(None, obs(serial=None)) == IdentityChange.FIRST_SEEN


def test_classify_unchanged() -> None:
    assert classify(known(), obs()) == IdentityChange.UNCHANGED


def test_classify_renamed_when_serial_same() -> None:
    assert classify(known(), obs(hostname="SW-01-NEW")) == IdentityChange.RENAMED


def test_classify_replaced_when_serial_differs() -> None:
    assert classify(known(), obs(serial="SN-B")) == IdentityChange.REPLACED


def test_classify_replaced_takes_priority_over_rename() -> None:
    """序號變了就是換機，即使 hostname 也一起變。"""
    assert classify(
        known(), obs(serial="SN-B", hostname="OTHER"),
    ) == IdentityChange.REPLACED


def test_classify_serial_unknown_never_reports_replacement() -> None:
    """取不到序號時不下換機的結論，即使 hostname 不同。"""
    assert classify(
        known(), obs(serial=None, hostname="OTHER"),
    ) == IdentityChange.SERIAL_UNKNOWN


def test_classify_serial_learned() -> None:
    assert classify(known(serial=None), obs()) == IdentityChange.SERIAL_LEARNED


def test_classify_missing_hostname_is_not_a_rename() -> None:
    """這次沒取到 hostname（例如 API 來源）不算改名。"""
    assert classify(known(), obs(hostname=None)) == IdentityChange.UNCHANGED
    assert classify(known(hostname=None), obs()) == IdentityChange.UNCHANGED


# ── apply_observation (against a real database) ──────────────────


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(
            Base.metadata.create_all,
            tables=[Device.__table__, DeviceIdentity.__table__],
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


@pytest.fixture
async def device(session: AsyncSession) -> Device:
    d = Device(
        maintenance_id="MAINT-001",
        ip_address="10.0.0.1",
        tenant_group=TenantGroup.F18,
    )
    session.add(d)
    await session.flush()
    return d


async def _identities(session: AsyncSession, device: Device) -> list[DeviceIdentity]:
    result = await session.execute(
        select(DeviceIdentity)
        .where(DeviceIdentity.device_id == device.id)
        .order_by(DeviceIdentity.id)
    )
    return list(result.scalars().all())


async def test_first_observation_creates_identity_and_fills_device(
    session: AsyncSession, device: Device,
) -> None:
    result = await apply_observation(
        session, device, obs(), source="snmp", seen_at=T0,
    )

    assert result.change == IdentityChange.FIRST_SEEN
    assert result.previous is None
    assert result.identity.is_current is True
    assert result.identity.first_seen_at == T0

    # 使用者只填 IP，其餘由探測結果帶入
    assert device.current_serial == "SN-A"
    assert device.hostname == "SW-01"
    assert device.vendor == "HPE"
    assert device.model == "FF 5710"
    assert device.identity_source == "snmp"
    assert device.last_identified_at == T0


async def test_same_device_only_updates_last_seen(
    session: AsyncSession, device: Device,
) -> None:
    await apply_observation(session, device, obs(), source="snmp", seen_at=T0)
    later = T0 + timedelta(hours=1)

    result = await apply_observation(
        session, device, obs(), source="snmp", seen_at=later,
    )

    assert result.change == IdentityChange.UNCHANGED
    identities = await _identities(session, device)
    assert len(identities) == 1
    assert identities[0].first_seen_at == T0
    assert identities[0].last_seen_at == later


async def test_rename_keeps_identity_and_records_old_name(
    session: AsyncSession, device: Device,
) -> None:
    await apply_observation(session, device, obs(), source="snmp", seen_at=T0)
    later = T0 + timedelta(hours=1)

    result = await apply_observation(
        session, device, obs(hostname="SW-01-NEW"), source="snmp", seen_at=later,
    )

    assert result.change == IdentityChange.RENAMED
    identities = await _identities(session, device)
    assert len(identities) == 1
    assert identities[0].hostname == "SW-01-NEW"
    assert identities[0].previous_hostname == "SW-01"
    assert identities[0].hostname_changed_at == later
    assert device.hostname == "SW-01-NEW"
    assert device.current_serial == "SN-A"


async def test_replacement_keeps_old_identity_for_comparison(
    session: AsyncSession, device: Device,
) -> None:
    await apply_observation(session, device, obs(), source="snmp", seen_at=T0)
    later = T0 + timedelta(hours=2)

    result = await apply_observation(
        session, device,
        obs(serial="SN-B", model="FF 5945"),
        source="snmp", seen_at=later,
    )

    assert result.change == IdentityChange.REPLACED
    assert result.previous is not None
    assert result.previous.serial_number == "SN-A"
    assert result.identity.serial_number == "SN-B"

    old, new = await _identities(session, device)
    # 舊機紀錄保留，資料不被新機覆蓋
    assert (old.serial_number, old.is_current, old.model) == ("SN-A", False, "FF 5710")
    assert old.last_seen_at == T0
    assert (new.serial_number, new.is_current, new.model) == ("SN-B", True, "FF 5945")
    assert new.first_seen_at == later

    assert device.current_serial == "SN-B"
    assert device.model == "FF 5945"
    assert (await get_current_identity(session, device.id)).serial_number == "SN-B"


async def test_swapping_back_reuses_the_original_identity(
    session: AsyncSession, device: Device,
) -> None:
    await apply_observation(session, device, obs(serial="SN-A"), source="snmp", seen_at=T0)
    await apply_observation(
        session, device, obs(serial="SN-B"), source="snmp",
        seen_at=T0 + timedelta(hours=1),
    )

    result = await apply_observation(
        session, device, obs(serial="SN-A"), source="snmp",
        seen_at=T0 + timedelta(hours=2),
    )

    assert result.change == IdentityChange.REPLACED
    identities = await _identities(session, device)
    assert len(identities) == 2  # 沒有為 SN-A 建第二筆
    by_serial = {i.serial_number: i for i in identities}
    assert by_serial["SN-A"].is_current is True
    assert by_serial["SN-A"].first_seen_at == T0  # 首次出現時間保留
    assert by_serial["SN-B"].is_current is False
    assert sum(i.is_current for i in identities) == 1


async def test_unknown_serial_then_learned_stays_one_identity(
    session: AsyncSession, device: Device,
) -> None:
    first = await apply_observation(
        session, device, obs(serial=None), source="api", seen_at=T0,
    )
    assert first.change == IdentityChange.FIRST_SEEN
    assert device.current_serial is None

    second = await apply_observation(
        session, device, obs(serial="SN-A"), source="snmp",
        seen_at=T0 + timedelta(hours=1),
    )

    assert second.change == IdentityChange.SERIAL_LEARNED
    identities = await _identities(session, device)
    assert len(identities) == 1
    assert identities[0].serial_number == "SN-A"
    assert identities[0].first_seen_at == T0
    assert device.current_serial == "SN-A"
    assert device.identity_source == "snmp"


async def test_serial_unknown_does_not_touch_a_known_device(
    session: AsyncSession, device: Device,
) -> None:
    """已知序號的設備，遇到取不到序號的探測時資料不可被改動。

    情境：換機後 SNMP 還沒通，只有 API 回了新機的 hostname 但沒有序號。
    此時不能把新機的 hostname 寫到舊機名下。
    """
    await apply_observation(session, device, obs(), source="snmp", seen_at=T0)

    result = await apply_observation(
        session, device,
        obs(serial=None, hostname="SOMEONE-ELSE", model="OTHER"),
        source="api", seen_at=T0 + timedelta(hours=1),
    )

    assert result.change == IdentityChange.SERIAL_UNKNOWN
    identities = await _identities(session, device)
    assert len(identities) == 1
    assert identities[0].hostname == "SW-01"
    assert identities[0].model == "FF 5710"
    assert identities[0].last_seen_at == T0
    assert device.hostname == "SW-01"
    assert device.identity_source == "snmp"
    assert device.last_identified_at == T0


async def test_partial_observation_does_not_erase_known_fields(
    session: AsyncSession, device: Device,
) -> None:
    """API 來源取不到 hostname / 型號時，保留先前 SNMP 取得的值。"""
    await apply_observation(session, device, obs(), source="snmp", seen_at=T0)

    await apply_observation(
        session, device,
        obs(hostname=None, vendor=None, model=None),
        source="api", seen_at=T0 + timedelta(hours=1),
    )

    assert device.hostname == "SW-01"
    assert device.vendor == "HPE"
    assert device.model == "FF 5710"
    assert device.identity_source == "api"


async def test_timezone_aware_timestamp_is_stored_as_utc(
    session: AsyncSession, device: Device,
) -> None:
    taipei = timezone(timedelta(hours=8))
    seen = datetime(2026, 12, 1, 16, 0, 0, tzinfo=taipei)  # == 08:00 UTC

    result = await apply_observation(
        session, device, obs(), source="snmp", seen_at=seen,
    )

    assert result.identity.first_seen_at == T0


async def test_devices_are_independent(session: AsyncSession, device: Device) -> None:
    other = Device(
        maintenance_id="MAINT-001", ip_address="10.0.0.2",
        tenant_group=TenantGroup.F18,
    )
    session.add(other)
    await session.flush()

    await apply_observation(session, device, obs(serial="SN-A"), source="snmp", seen_at=T0)
    result = await apply_observation(
        session, other, obs(serial="SN-B"), source="snmp", seen_at=T0,
    )

    assert result.change == IdentityChange.FIRST_SEEN
    assert device.current_serial == "SN-A"
    assert other.current_serial == "SN-B"


TOP = "S1-L1_A-M1-0-1-RT-X"


async def test_a_top_layer_device_is_marked_as_gateway_when_its_name_appears(
    session: AsyncSession, device: Device,
) -> None:
    await apply_observation(session, device, obs(), source="snmp", seen_at=T0)
    assert not device.is_gateway   # 名稱看不出角色：不動

    await apply_observation(
        session, device, obs(hostname=TOP), source="snmp", seen_at=T0 + timedelta(hours=1),
    )
    assert device.is_gateway is True

    # 使用者手動取消後，名稱沒變就不會被標回來
    device.is_gateway = False
    await apply_observation(
        session, device, obs(hostname=TOP), source="snmp", seen_at=T0 + timedelta(hours=2),
    )
    assert device.is_gateway is False


async def test_other_layers_are_not_marked_as_gateway(
    session: AsyncSession, device: Device,
) -> None:
    await apply_observation(
        session, device, obs(hostname="S1-L1_B-M2-0-11-AGG-X"), source="snmp", seen_at=T0,
    )
    assert not device.is_gateway
