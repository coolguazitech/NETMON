"""
設備清冊：使用者只輸入廠區和 IP 清單，其餘資訊由探索流程填入。
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import TenantGroup
from app.db.models import Device, MaintenanceConfig

# 使用者貼上的清單可能用換行、空白、逗號、分號、頓號分隔
_SEPARATORS = re.compile(r"[\s,;，；、]+")


@dataclass
class ParsedIpList:
    """解析使用者輸入的 IP 清單的結果。"""

    valid: list[str] = field(default_factory=list)       # 去重後、依輸入順序
    invalid: list[str] = field(default_factory=list)     # 不是合法 IPv4 的字串
    duplicates: list[str] = field(default_factory=list)  # 輸入中重複出現的 IP


def parse_ip_list(raw: str | list[str]) -> ParsedIpList:
    """把使用者輸入整理成乾淨的 IPv4 清單。

    只接受單一 IPv4 位址；網段（10.0.0.0/24）、範圍、hostname 都算不合法，
    因為「要處理哪些設備」必須由使用者明確列出。
    """
    text = raw if isinstance(raw, str) else "\n".join(raw)
    result = ParsedIpList()
    seen: set[str] = set()

    for token in _SEPARATORS.split(text):
        if not token:
            continue
        try:
            ip = str(ipaddress.IPv4Address(token))
        except ValueError:
            result.invalid.append(token)
            continue
        if ip in seen:
            if ip not in result.duplicates:
                result.duplicates.append(ip)
            continue
        seen.add(ip)
        result.valid.append(ip)

    return result


@dataclass
class AddDevicesResult:
    added: list[str]
    already_present: list[str]


class FabNotSetError(Exception):
    """歲修還沒設定廠區，無法加入設備。"""


async def get_maintenance(
    session: AsyncSession, maintenance_id: str,
) -> MaintenanceConfig | None:
    result = await session.execute(
        select(MaintenanceConfig).where(
            MaintenanceConfig.maintenance_id == maintenance_id,
        )
    )
    return result.scalars().first()


async def set_fab(
    session: AsyncSession, maintenance_id: str, tenant_group: TenantGroup,
) -> None:
    """設定歲修的廠區，並同步到它底下所有設備。不 commit。"""
    await session.execute(
        update(MaintenanceConfig)
        .where(MaintenanceConfig.maintenance_id == maintenance_id)
        .values(tenant_group=tenant_group)
    )
    await session.execute(
        update(Device)
        .where(Device.maintenance_id == maintenance_id)
        .values(tenant_group=tenant_group)
    )


async def add_devices(
    session: AsyncSession, maintenance_id: str, ips: list[str],
) -> AddDevicesResult:
    """把 IP 加入歲修的設備清冊。已在清冊中的 IP 略過。不 commit。

    Raises:
        FabNotSetError: 歲修不存在或尚未設定廠區。
    """
    maintenance = await get_maintenance(session, maintenance_id)
    if maintenance is None or maintenance.tenant_group is None:
        raise FabNotSetError(maintenance_id)

    existing = set(
        (
            await session.execute(
                select(Device.ip_address).where(
                    Device.maintenance_id == maintenance_id,
                )
            )
        ).scalars()
    )

    added: list[str] = []
    already: list[str] = []
    for ip in ips:
        if ip in existing:
            already.append(ip)
            continue
        session.add(Device(
            maintenance_id=maintenance_id,
            ip_address=ip,
            tenant_group=maintenance.tenant_group,
            probe_status="pending",
        ))
        existing.add(ip)
        added.append(ip)

    await session.flush()
    return AddDevicesResult(added=added, already_present=already)
