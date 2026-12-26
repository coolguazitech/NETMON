"""歲修：建立、啟用 / 暫停、刪除。"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import get_current_user, require_root
from app.core.enums import TenantGroup, UserRole
from app.db.base import get_async_session
from app.services.maintenance_time import _compute
from app.services.system_log import write_log

from app.db.models import (
    # Config & Checkpoints
    Checkpoint,
    MaintenanceConfig,
    # Collection
    CollectionBatch,
    CollectionError,
    # Typed Records (named after production DB tables)
    TransceiverRecord,
    PortChannelRecord,
    NeighborRecord,
    InterfaceErrorRecord,
    InterfaceStatusRecord,
    StaticAclRecord,
    DynamicAclRecord,
    MacTableRecord,
    ArpRecord,
    FanRecord,
    PowerRecord,
    VersionRecord,
    # Client
    ClientRecord,
    # Maintenance Lists
    MaintenanceMacList,
    # Contacts (通訊錄)
    Contact,
    ContactCategory,
    # Cases (案件)
    Case,
    CaseNote,
    # Meals (餐點)
    MealZone,
)



router = APIRouter(prefix="/maintenance", tags=["maintenance"])
logger = logging.getLogger(__name__)

# 歲修 ID 會出現在網址和檔名裡
_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,49}")


class MaintenanceCreate(BaseModel):
    id: str
    name: str | None = None
    # 廠區：一次歲修只有一個，決定 Ping 服務要打哪個廠區
    tenant_group: TenantGroup | None = None

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        value = value.strip()
        if not _ID_PATTERN.fullmatch(value):
            raise ValueError(
                "歲修 ID 只能用英文、數字和 - _ .，以英數字開頭，最長 50 個字"
            )
        return value

    @field_validator("name")
    @classmethod
    def _trimmed_name(cls, value: str | None) -> str | None:
        value = (value or "").strip()
        return value[:200] or None


class MaintenanceResponse(BaseModel):
    id: str
    name: str | None
    is_active: bool
    created_at: datetime
    tenant_group: TenantGroup | None = None
    # 累計啟用了多久（暫停期間不算）
    active_seconds: float = 0.0


def _out(config: MaintenanceConfig) -> dict[str, Any]:
    return {
        "id": config.maintenance_id,
        "name": config.name,
        "is_active": config.is_active,
        "created_at": config.created_at,
        "tenant_group": config.tenant_group,
        "active_seconds": round(_compute(
            is_active=config.is_active,
            accumulated=config.active_seconds_accumulated,
            last_activated_at=config.last_activated_at,
        ), 1),
    }


async def _get(session: AsyncSession, maintenance_id: str) -> MaintenanceConfig:
    config = (
        await session.execute(
            select(MaintenanceConfig).where(
                MaintenanceConfig.maintenance_id == maintenance_id
            )
        )
    ).scalar_one_or_none()
    if config is None:
        raise HTTPException(status_code=404, detail="歲修不存在")
    return config


@router.get("", response_model=list[MaintenanceResponse])
async def list_maintenances(
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> list[dict]:
    """歲修列表。管理員看得到全部，其他人只看得到被指派的那一場。"""
    stmt = select(MaintenanceConfig).order_by(MaintenanceConfig.created_at.desc())
    if user.get("role") != UserRole.ROOT.value:
        if not user.get("maintenance_id"):
            return []
        stmt = stmt.where(
            MaintenanceConfig.maintenance_id == user["maintenance_id"]
        )
    return [_out(c) for c in (await session.execute(stmt)).scalars().all()]


@router.post("", response_model=MaintenanceResponse)
async def create_maintenance(
    maintenance: MaintenanceCreate,
    session: AsyncSession = Depends(get_async_session),
    user: dict = Depends(require_root),
) -> dict:
    """建立歲修（建好是暫停的）。僅限管理員。"""
    existing = (
        await session.execute(
            select(MaintenanceConfig.id).where(
                func.lower(MaintenanceConfig.maintenance_id) == maintenance.id.lower()
            )
        )
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="這個歲修 ID 已經有了")

    config = MaintenanceConfig(
        maintenance_id=maintenance.id,
        name=maintenance.name,
        tenant_group=maintenance.tenant_group,
        is_active=False,
        last_activated_at=None,
    )
    session.add(config)
    await session.commit()
    await session.refresh(config)

    await write_log(
        level="INFO", source="user", username=user.get("username"),
        user_id=user.get("user_id"), summary=f"建立歲修「{maintenance.id}」",
        module="maintenance", maintenance_id=maintenance.id,
    )
    return _out(config)


@router.patch("/{maintenance_id}/toggle-active", response_model=MaintenanceResponse)
async def toggle_maintenance_active(
    maintenance_id: str,
    session: AsyncSession = Depends(get_async_session),
    user: dict = Depends(require_root),
) -> dict:
    """啟用 / 暫停。啟用中才會自動撈取和 Ping；不會自動停止。僅限管理員。"""
    config = await _get(session, maintenance_id)
    now = datetime.now(timezone.utc)

    if config.is_active:
        if config.last_activated_at:
            last = config.last_activated_at
            if last.tzinfo is None:
                last = last.replace(tzinfo=timezone.utc)
            config.active_seconds_accumulated = (
                (config.active_seconds_accumulated or 0)
                + int((now - last).total_seconds())
            )
        config.last_activated_at = None
        config.is_active = False
    else:
        config.last_activated_at = now
        config.is_active = True

    await session.commit()
    await session.refresh(config)

    if config.is_active and config.tenant_group is not None:
        # 啟用時自動完整撈一次，當作歲修前的基準。
        # 失敗不影響啟用本身；使用者隨時可以手動再撈。
        try:
            from app.services.device_collection import SCOPE_FULL
            from app.services.discovery import get_discovery_service

            await get_discovery_service().start(
                maintenance_id, trigger="activation", scope=SCOPE_FULL,
            )
        except Exception as e:
            logger.warning(
                "Could not start baseline collection for %s: %s", maintenance_id, e,
            )

    await write_log(
        level="INFO", source="user", username=user.get("username"),
        user_id=user.get("user_id"), module="maintenance",
        summary=f"{'啟用' if config.is_active else '暫停'}歲修「{maintenance_id}」",
        maintenance_id=maintenance_id,
    )
    return _out(config)


@router.get("/{maintenance_id}/delete-preview")
async def delete_preview(
    maintenance_id: str,
    session: AsyncSession = Depends(get_async_session),
    _: None = Depends(require_root),
) -> dict[str, int]:
    """刪除前讓使用者看到會刪掉多少東西。"""
    from app.db.models import Device, User

    await _get(session, maintenance_id)

    async def count(model: Any, *where: Any) -> int:
        return int(await session.scalar(
            select(func.count()).select_from(model).where(
                model.maintenance_id == maintenance_id, *where,
            )
        ) or 0)

    return {
        "devices": await count(Device),
        "clients": await count(MaintenanceMacList),
        "users": await count(User, User.role != UserRole.ROOT),
        "contacts": await count(Contact),
    }


@router.delete("/{maintenance_id}")
async def delete_maintenance(
    maintenance_id: str,
    session: AsyncSession = Depends(get_async_session),
    user: dict = Depends(require_root),
) -> dict:
    """刪除歲修和它所有的資料（含指派給它的使用者帳號）。僅限管理員。"""
    config = await _get(session, maintenance_id)

    # 還在跑的撈取先停掉，不然它會繼續往已經刪掉的歲修寫資料
    from app.services.discovery import get_discovery_service

    await get_discovery_service().cancel(maintenance_id)

    deleted_counts = {}

    # === 1. 刪除 Typed Records（採集記錄，先刪子表）===
    typed_records = [
        (TransceiverRecord, "transceiver_records"),
        (PortChannelRecord, "port_channel_records"),
        (NeighborRecord, "neighbor_records"),
        (InterfaceErrorRecord, "interface_error_records"),
        (StaticAclRecord, "static_acl_records"),
        (DynamicAclRecord, "dynamic_acl_records"),
        (MacTableRecord, "mac_table_records"),
        (ArpRecord, "arp_records"),
        (FanRecord, "fan_records"),
        (PowerRecord, "power_records"),
        (VersionRecord, "version_records"),
        (InterfaceStatusRecord, "interface_status_records"),
    ]
    for model, name in typed_records:
        result = await session.execute(
            delete(model).where(model.maintenance_id == maintenance_id)
        )
        deleted_counts[name] = result.rowcount

    # === 1.5 刪除可能存在的舊表（使用 raw SQL，忽略不存在的表）===
    # 嚴格允許清單 — 只有這些表名可以出現在 SQL 中
    _LEGACY_TABLE_ALLOWLIST = frozenset({
        "collection_records",
        "device_mappings",
        "interface_mappings",
        "uplink_records",
    })
    for table in _LEGACY_TABLE_ALLOWLIST:
        try:
            check_result = await session.execute(
                text("SELECT COUNT(*) FROM information_schema.tables WHERE table_name = :tbl"),
                {"tbl": table}
            )
            if check_result.scalar() > 0:
                # table 來自上方 frozenset 常量，安全
                result = await session.execute(
                    text(f"DELETE FROM `{table}` WHERE maintenance_id = :mid"),
                    {"mid": maintenance_id}
                )
                deleted_counts[table] = result.rowcount
            else:
                deleted_counts[table] = 0
        except Exception:
            deleted_counts[table] = 0

    # === 1.7 刪除 LatestCollectionBatch ===
    from app.db.models import LatestCollectionBatch
    result = await session.execute(
        delete(LatestCollectionBatch).where(
            LatestCollectionBatch.maintenance_id == maintenance_id
        )
    )
    deleted_counts["latest_collection_batches"] = result.rowcount

    # === 1.8 刪除 CollectionError ===
    result = await session.execute(
        delete(CollectionError).where(
            CollectionError.maintenance_id == maintenance_id
        )
    )
    deleted_counts["collection_errors"] = result.rowcount

    # === 2. 刪除 CollectionBatch ===
    result = await session.execute(
        delete(CollectionBatch).where(
            CollectionBatch.maintenance_id == maintenance_id
        )
    )
    deleted_counts["collection_batches"] = result.rowcount

    # === 4. 刪除案件相關（先刪 case_notes，再刪 cases）===
    case_ids_stmt = select(Case.id).where(Case.maintenance_id == maintenance_id)
    case_ids_result = await session.execute(case_ids_stmt)
    case_ids = [row[0] for row in case_ids_result.fetchall()]

    if case_ids:
        result = await session.execute(
            delete(CaseNote).where(CaseNote.case_id.in_(case_ids))
        )
        deleted_counts["case_notes"] = result.rowcount
    else:
        deleted_counts["case_notes"] = 0

    result = await session.execute(
        delete(Case).where(Case.maintenance_id == maintenance_id)
    )
    deleted_counts["cases"] = result.rowcount

    # === 5. 刪除 Client 相關 ===
    from app.db.models import LatestClientRecord
    result = await session.execute(
        delete(LatestClientRecord).where(
            LatestClientRecord.maintenance_id == maintenance_id
        )
    )
    deleted_counts["latest_client_records"] = result.rowcount

    result = await session.execute(
        delete(ClientRecord).where(
            ClientRecord.maintenance_id == maintenance_id
        )
    )
    deleted_counts["client_records"] = result.rowcount

    # === 5b. 刪除 Maintenance 資料清單 ===
    result = await session.execute(
        delete(MaintenanceMacList).where(
            MaintenanceMacList.maintenance_id == maintenance_id
        )
    )
    deleted_counts["mac_list"] = result.rowcount

    # === 5c. 刪除設備清冊（IP 為單位）、身分紀錄與探索執行紀錄 ===
    from app.db.models import CollectionRun, Device, DeviceIdentity

    await session.execute(
        delete(DeviceIdentity).where(
            DeviceIdentity.device_id.in_(
                select(Device.id).where(Device.maintenance_id == maintenance_id)
            )
        )
    )
    result = await session.execute(
        delete(Device).where(Device.maintenance_id == maintenance_id)
    )
    deleted_counts["devices"] = result.rowcount
    await session.execute(
        delete(CollectionRun).where(
            CollectionRun.maintenance_id == maintenance_id
        )
    )

    # === 6. 刪除 Checkpoint ===
    result = await session.execute(
        delete(Checkpoint).where(
            Checkpoint.maintenance_id == maintenance_id
        )
    )
    deleted_counts["checkpoints"] = result.rowcount

    # === 7. 刪除通訊錄 (Contacts) ===
    # 先刪聯絡人（含未分類的），再刪分類
    result = await session.execute(
        delete(Contact).where(Contact.maintenance_id == maintenance_id)
    )
    deleted_counts["contacts"] = result.rowcount

    # 先刪子分類（parent_id 不為空），再刪父分類，避免自引用 FK 衝突
    result_child = await session.execute(
        delete(ContactCategory).where(
            ContactCategory.maintenance_id == maintenance_id,
            ContactCategory.parent_id.isnot(None),
        )
    )
    result_parent = await session.execute(
        delete(ContactCategory).where(
            ContactCategory.maintenance_id == maintenance_id
        )
    )
    deleted_counts["contact_categories"] = result_child.rowcount + result_parent.rowcount

    # === 8. 刪除餐點狀態 (Meals) ===
    result = await session.execute(
        delete(MealZone).where(
            MealZone.maintenance_id == maintenance_id
        )
    )
    deleted_counts["meal_zones"] = result.rowcount

    # === 9. 刪除該歲修的非 ROOT 使用者 ===
    # 每個歲修的使用者是一次性的，歲修結束後一併刪除
    from app.db.models import User
    result = await session.execute(
        delete(User).where(
            User.maintenance_id == maintenance_id,
            User.role != UserRole.ROOT,
        )
    )
    deleted_counts["users_deleted"] = result.rowcount

    # === 9.5 版本標準、AI 判定、AI 解析工作等：留著的話，同一個 ID 再建一次會跑回來 ===
    from app.db.models import (
        AiParseJob,
        Judgement,
        PingRecord,
        ThresholdConfig,
        VersionStandard,
    )

    for model, name in (
        (VersionStandard, "version_standards"),
        (Judgement, "judgements"),
        (AiParseJob, "ai_parse_jobs"),
        (ThresholdConfig, "threshold_configs"),
        (PingRecord, "ping_records"),
    ):
        result = await session.execute(
            delete(model).where(model.maintenance_id == maintenance_id)
        )
        deleted_counts[name] = result.rowcount

    # === 10. 最後刪除歲修配置本身 ===
    await session.delete(config)

    await session.commit()

    total_deleted = sum(deleted_counts.values())
    await write_log(
        level="WARNING",
        source="user", username=user.get("username"), user_id=user.get("user_id"),
        summary=f"刪除歲修「{maintenance_id}」和它所有的資料",
        module="maintenance",
        maintenance_id=maintenance_id,
    )

    return {
        "message": f"歲修 {maintenance_id} 及相關資料已刪除",
        "deleted_counts": deleted_counts,
    }
