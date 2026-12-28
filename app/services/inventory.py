"""
設備清冊：使用者只輸入廠區和 IP 清單，其餘資訊由探索流程填入。
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field

from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import TenantGroup
from app.db.models import (
    AiParseJob,
    ClientRecord,
    CollectionBatch,
    CollectionError,
    Device,
    DeviceIdentity,
    LatestCollectionBatch,
    MaintenanceConfig,
    MaintenanceMacList,
)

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
    """專案還沒設定廠區，無法加入設備。"""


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
    """設定專案的廠區，並同步到它底下所有設備。不 commit。"""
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
    """把 IP 加入專案的設備清冊。已在清冊中的 IP 略過。不 commit。

    Raises:
        FabNotSetError: 專案不存在或尚未設定廠區。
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


async def clients_on(
    session: AsyncSession, maintenance_id: str, devices: list[Device],
) -> list[int]:
    """最後一次有位置時接在這幾台設備上的客戶端。

    看「最後一次有位置」而不是「最新一次」：設備先壞掉或先拔掉再被移除時，
    它底下的客戶端最新一次已經沒有位置了，照最新一次看會全部留下來。
    """
    # 客戶端紀錄上記的是撈取時存檔用的名稱：沒有名稱的設備是 IP，同名的兩台會帶上 IP
    stored = (
        await session.execute(
            select(LatestCollectionBatch.switch_hostname).where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.device_id.in_([d.id for d in devices]),
            ).distinct()
        )
    ).scalars().all() if devices else []
    names = sorted({
        name for name in (*stored, *(d.hostname for d in devices), *(d.ip_address for d in devices))
        if name
    })
    if not names:
        return []
    newest = (
        select(func.max(ClientRecord.id))
        .where(
            ClientRecord.maintenance_id == maintenance_id,
            ClientRecord.client_id.is_not(None),
            ClientRecord.switch_hostname.is_not(None),
        )
        .group_by(ClientRecord.client_id)
    )
    found: list[int] = []
    for start in range(0, len(names), 200):
        found += (
            await session.execute(
                select(ClientRecord.client_id).where(
                    ClientRecord.id.in_(newest),
                    ClientRecord.switch_hostname.in_(names[start:start + 200]),
                )
            )
        ).scalars().all()
    return sorted(set(found))


async def remove_clients(
    session: AsyncSession, maintenance_id: str, client_ids: list[int],
) -> int:
    """把這幾個客戶端連同紀錄、備註、關注一起移除（呼叫的人負責 commit）。回傳移除的個數。

    還接在清單裡的設備上的客戶端，下一輪撈取會被重新發現，當成新的客戶端。
    不依賴資料庫的 ON DELETE CASCADE（SQLite 預設不啟用）。
    """
    from app.db.models import Case, CaseNote, CaseWatch, Judgement, LatestClientRecord
    from app.services.client_accept import KIND as ACCEPT_KIND

    removed = 0
    ids = sorted(set(client_ids))
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        cases = select(Case.id).where(
            Case.maintenance_id == maintenance_id, Case.client_id.in_(chunk),
        )
        for model in (CaseNote, CaseWatch):
            await session.execute(delete(model).where(model.case_id.in_(cases)))
        await session.execute(
            delete(Case).where(Case.maintenance_id == maintenance_id, Case.client_id.in_(chunk))
        )
        # 人工通過的紀錄也要清：編號之後被新的客戶端用到時不能繼承
        await session.execute(
            delete(Judgement).where(
                Judgement.maintenance_id == maintenance_id, Judgement.kind == ACCEPT_KIND,
                Judgement.input_hash.in_([str(i) for i in chunk]),
            )
        )
        for model in (LatestClientRecord, ClientRecord):
            await session.execute(
                delete(model).where(
                    model.maintenance_id == maintenance_id, model.client_id.in_(chunk),
                )
            )
        result = await session.execute(
            delete(MaintenanceMacList).where(
                MaintenanceMacList.maintenance_id == maintenance_id,
                MaintenanceMacList.id.in_(chunk),
            )
        )
        removed += result.rowcount or 0
    return removed


async def removal_impact(session: AsyncSession, device: Device) -> dict[str, Any]:
    """移除這台設備會連帶影響什麼：給使用者在按下確定之前看。"""
    from app.services import links

    clients = len(await clients_on(session, device.maintenance_id, [device]))

    others = (
        await session.execute(
            select(Device).where(
                Device.maintenance_id == device.maintenance_id, Device.id != device.id,
            )
        )
    ).scalars().all()
    topology = await links._topology(session, device.maintenance_id)
    downstream = sum(
        1 for device_id, found in topology.neighbors.items()
        if device_id != device.id and any(
            n["peer_id"] == device.id and topology.is_upstream(device_id, n)
            for n in found
        )
    )
    return {
        "clients": clients,
        "is_gateway": bool(device.is_gateway),
        "other_gateways": sum(1 for d in others if d.is_gateway and d.in_acceptance),
        "pair_with": [
            d.hostname or d.ip_address for d in others
            if device.upstream_group is not None
            and d.upstream_group == device.upstream_group
        ],
        "downstream": downstream,
    }


async def remove_device(session: AsyncSession, device: Device) -> None:
    """把這台設備連同它留下的所有東西一起移除（呼叫的人負責 commit）。

    撈到的資料不能留著：它還掛在這台設備的編號和名稱底下，客戶端定位會繼續把
    機台算在這台上，之後加進來的設備也可能接手到同一個編號。
    不依賴資料庫的 ON DELETE CASCADE（SQLite 預設不啟用）。
    """
    from app.repositories.typed_records import TYPED_REPO_MAP

    batch_ids = select(CollectionBatch.id).where(CollectionBatch.device_id == device.id)
    for model in {repo.model for repo in TYPED_REPO_MAP.values()}:
        await session.execute(delete(model).where(model.batch_id.in_(batch_ids)))
    await session.execute(
        delete(LatestCollectionBatch).where(LatestCollectionBatch.device_id == device.id)
    )
    await session.execute(
        delete(CollectionBatch).where(CollectionBatch.device_id == device.id)
    )
    # 撈取失敗的紀錄留著會被當成「還有設備沒撈到」
    await session.execute(
        delete(CollectionError).where(CollectionError.device_id == device.id)
    )
    # 還在排隊的 AI 解析不用做了；做完的留著當快取（同樣的輸出不用再問）
    await session.execute(
        delete(AiParseJob).where(
            AiParseJob.device_id == device.id, AiParseJob.status == "pending",
        )
    )
    await session.execute(
        delete(DeviceIdentity).where(DeviceIdentity.device_id == device.id)
    )
    # 它所在的上游對只剩一台就不成對了，而且那一對的代號可能就是這台的編號
    if device.upstream_group is not None:
        await session.execute(
            update(Device)
            .where(
                Device.maintenance_id == device.maintenance_id,
                Device.upstream_group == device.upstream_group,
            )
            .values(upstream_group=None)
        )
    await session.delete(device)
