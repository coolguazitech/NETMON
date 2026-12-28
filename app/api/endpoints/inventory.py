"""
設備清冊 API：使用者只輸入廠區和 IP 清單，其餘由系統探索。
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.endpoints.auth import (
    check_maintenance_access,
    get_current_user,
    require_write,
)
from app.core import roles
from app.core.enums import TenantGroup
from app.db.base import get_async_session
from app.db.models import CollectionRun, Device
from app.services import (
    acceptance, auto_collect, device_collection, device_data, inventory, links, version_check,
)
from app.services.ai_client import get_ai_client
from app.services.system_log import audit
from app.services.device_collection import SCOPE_CLIENT, SCOPE_FULL
from app.services.discovery import (
    DiscoveryError,
    get_discovery_service,
    latest_run,
)

router = APIRouter()


async def _audit(user: dict[str, Any], maintenance_id: str, summary: str, level: str = "INFO") -> None:
    await audit(user, summary, maintenance_id=maintenance_id, module="inventory", level=level)


def _name(device: Device) -> str:
    return device.hostname or device.ip_address


# ===== Schemas =====


class DeviceOut(BaseModel):
    id: int
    ip_address: str
    hostname: str | None
    vendor: str | None
    model: str | None
    serial_number: str | None
    access_method: str | None
    is_reachable: bool | None
    probe_status: str
    probe_error: str | None
    last_probed_at: datetime | None
    in_acceptance: bool
    is_gateway: bool
    four_uplinks: bool = False
    description: str | None
    # 設備在拓樸裡的角色；名稱看不出來時為 None
    role: str | None = None
    # 標成閘道、角色卻不是 RT
    gateway_role_wrong: bool = False


class RunOut(BaseModel):
    id: int
    trigger: str
    status: str
    scope: str | None
    stage: str
    total_devices: int
    processed_devices: int
    # 撈資料階段走到哪裡（0–1，以項目計）；不在那個階段時是 None
    progress: float | None = None
    summary: dict[str, int] | None
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class InventoryOut(BaseModel):
    maintenance_id: str
    tenant_group: TenantGroup | None
    devices: list[DeviceOut]
    run: RunOut | None
    # 多久自動撈一次 Client 相關資料（分鐘）；0 = 不自動撈
    auto_collect_minutes: int = 0
    # 目前這次結束後還有一次完整撈取等著跑
    full_queued: bool = False
    # 上一次「全部項目」撈取的時間
    last_full_collect: datetime | None = None
    # 第一次「全部項目」撈取的時間：維修前的基準
    first_full_collect: datetime | None = None
    # 設備清單動過之後還沒重撈：畫面上的資料是異動前的
    list_changed: bool = False


class AutoCollectIn(BaseModel):
    minutes: int


class FabIn(BaseModel):
    tenant_group: TenantGroup


class AddDevicesIn(BaseModel):
    # 可以是陣列，也可以是整段貼上的文字（換行 / 空白 / 逗號分隔）
    ips: list[str] | str = ""
    # Client 的閘道設備：一樣加入清冊，另外標成閘道（只有閘道會被撈 ARP 表）
    gateway_ips: list[str] | str = ""
    # UPLINK 要有四條的設備：一樣加入清冊，另外標起來（沒填在這裡的只要兩條）
    four_uplink_ips: list[str] | str = ""
    # 廠區還沒設定時可以一起帶，省一次請求
    tenant_group: TenantGroup | None = None
    # 加入後是否立刻開始探索
    discover: bool = True


class AddDevicesOut(BaseModel):
    added: list[str]
    already_present: list[str]
    duplicates: list[str]
    invalid: list[str]
    run_id: int | None


class DeviceUpdateIn(BaseModel):
    in_acceptance: bool | None = None
    is_gateway: bool | None = None
    description: str | None = Field(default=None, max_length=500)


class DiscoverIn(BaseModel):
    # 忽略「上次是靠 API 才通」的記憶，全部重新先試 SNMP
    force_snmp_first: bool = False


class DiscoverOut(BaseModel):
    run_id: int
    started: bool  # False = 已有一次在執行，回傳的是那一次
    # True = 進行中的那次範圍比較小，結束後會自動接著做這次要求的完整撈取
    queued: bool = False


class CollectIn(BaseModel):
    # "full" = 全部項目；"client" = 只撈 Client 相關（MAC 表、介面狀態、ACL）
    scope: str = Field(default=SCOPE_FULL, pattern=f"^({SCOPE_FULL}|{SCOPE_CLIENT})$")


class IdentityOut(BaseModel):
    id: int
    serial_number: str | None
    hostname: str | None
    vendor: str | None
    model: str | None
    is_current: bool
    first_seen_at: datetime
    last_seen_at: datetime
    previous_hostname: str | None
    hostname_changed_at: datetime | None


class DeviceDataOut(BaseModel):
    device: DeviceOut
    # 這個 IP 上出現過的每一台實體設備，現在這台排第一
    identities: list[IdentityOut]
    # 這份資料屬於哪一台（預設是現在這台；指定 identity_id 可看被換下來的）
    identity_id: int | None
    # {項目: {collected_at, last_checked_at, error, rows}}
    data: dict[str, Any]


# ===== Helpers =====


def _device_out(d: Device) -> DeviceOut:
    return DeviceOut(
        id=d.id,
        ip_address=d.ip_address,
        hostname=d.hostname,
        vendor=d.vendor,
        model=d.model,
        serial_number=d.current_serial,
        access_method=d.identity_source,
        is_reachable=d.is_reachable,
        probe_status=d.probe_status,
        probe_error=d.probe_error,
        last_probed_at=d.last_probed_at,
        in_acceptance=d.in_acceptance,
        is_gateway=bool(d.is_gateway),
        four_uplinks=bool(d.four_uplinks),
        description=d.description,
        role=roles.role_of(d.hostname),
        gateway_role_wrong=bool(d.is_gateway) and not roles.can_be_gateway(d.hostname),
    )


def _run_out(r: CollectionRun | None) -> RunOut | None:
    if r is None:
        return None
    return RunOut(
        id=r.id,
        trigger=r.trigger,
        status=r.status,
        scope=r.scope,
        stage=r.stage,
        total_devices=r.total_devices,
        processed_devices=r.processed_devices,
        progress=(
            device_collection.item_progress(r.maintenance_id)
            if r.status == "running" and r.stage == "collect" else None
        ),
        summary=r.summary,
        error=r.error,
        started_at=r.started_at,
        finished_at=r.finished_at,
    )


def _ip_sort_key(ip: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in ip.split("."))
    except ValueError:
        return (999,)


async def _get_device(
    session: AsyncSession, maintenance_id: str, device_id: int,
) -> Device:
    device = await session.get(Device, device_id)
    if device is None or device.maintenance_id != maintenance_id:
        raise HTTPException(status_code=404, detail="設備不存在")
    return device


# ===== Endpoints =====


@router.get("/{maintenance_id}", response_model=InventoryOut)
async def get_inventory(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> InventoryOut:
    """設備清冊 + 最近一次探索的進度。前端在探索進行中輪詢這一支即可。"""
    check_maintenance_access(user, maintenance_id)
    maintenance = await inventory.get_maintenance(session, maintenance_id)
    if maintenance is None:
        raise HTTPException(status_code=404, detail="專案不存在")

    devices = (
        await session.execute(
            select(Device).where(Device.maintenance_id == maintenance_id)
        )
    ).scalars().all()

    last_full = await auto_collect.last_full_collect(session, maintenance_id)
    return InventoryOut(
        maintenance_id=maintenance_id,
        tenant_group=maintenance.tenant_group,
        devices=[
            _device_out(d)
            for d in sorted(devices, key=lambda d: _ip_sort_key(d.ip_address))
        ],
        run=_run_out(await latest_run(session, maintenance_id)),
        auto_collect_minutes=auto_collect.minutes_of(maintenance),
        full_queued=get_discovery_service().full_queued(maintenance_id),
        last_full_collect=last_full,
        first_full_collect=await auto_collect.first_full_collect(session, maintenance_id),
        list_changed=auto_collect.list_changed_since(maintenance, last_full),
    )


@router.put("/{maintenance_id}/auto-collect")
async def set_auto_collect(
    maintenance_id: str,
    body: AutoCollectIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """設定多久自動撈一次 Client 相關資料；0 = 不自動撈（只靠手動）。"""
    check_maintenance_access(user, maintenance_id)
    if not auto_collect.valid(body.minutes):
        raise HTTPException(
            status_code=400,
            detail=f"間隔要在 {auto_collect.MIN_MINUTES} 到 "
            f"{auto_collect.MAX_MINUTES} 分鐘之間，或 0（不自動撈）",
        )
    if not await auto_collect.set_minutes(session, maintenance_id, body.minutes):
        raise HTTPException(status_code=404, detail="專案不存在")
    await session.commit()
    await _audit(
        user, maintenance_id,
        f"自動撈取改成每 {body.minutes} 分鐘一次" if body.minutes else "關掉自動撈取",
    )
    return {"auto_collect_minutes": body.minutes}


@router.put("/{maintenance_id}/fab")
async def set_fab(
    maintenance_id: str,
    body: FabIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, str]:
    """設定專案的廠區（決定 Ping 服務要打哪一個廠區）。"""
    check_maintenance_access(user, maintenance_id)
    if await inventory.get_maintenance(session, maintenance_id) is None:
        raise HTTPException(status_code=404, detail="專案不存在")
    await inventory.set_fab(session, maintenance_id, body.tenant_group)
    await session.commit()
    await _audit(user, maintenance_id, f"廠區設成 {body.tenant_group.value}")
    return {"tenant_group": body.tenant_group.value}


@router.post("/{maintenance_id}/devices", response_model=AddDevicesOut)
async def add_devices(
    maintenance_id: str,
    body: AddDevicesIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> AddDevicesOut:
    """貼上 IP 清單。合法的 IP 加入清冊，並（預設）立刻認識新設備（Ping + 辨識）。

    不跟著撈資料：清單常常要調好幾次，每次都全部重撈會打爆設備、API 和 AI。
    """
    check_maintenance_access(user, maintenance_id)
    if await inventory.get_maintenance(session, maintenance_id) is None:
        raise HTTPException(status_code=404, detail="專案不存在")

    gateways = inventory.parse_ip_list(body.gateway_ips)
    four = inventory.parse_ip_list(body.four_uplink_ips)
    plain = inventory.parse_ip_list(body.ips)
    # 兩條和四條只能是其中一種；閘道那一格不受限
    both = [ip for ip in plain.valid if ip in set(four.valid)]
    if both:
        raise HTTPException(
            status_code=400,
            detail="同一個 IP 不能同時填在「設備」和「四條 UPLINK」兩格："
            + "、".join(both[:10]) + ("…" if len(both) > 10 else ""),
        )
    parsed = inventory.parse_ip_list(
        [body.ips if isinstance(body.ips, str) else "\n".join(body.ips)]
        + four.valid + gateways.valid
    )
    for extra in (four, gateways):
        parsed.invalid += [t for t in extra.invalid if t not in parsed.invalid]
    # 閘道那一格和其他格重複不算重複輸入
    marked = set(gateways.valid) | set(four.valid)
    parsed.duplicates = [
        ip for ip in parsed.duplicates if ip not in marked
    ] + four.duplicates + gateways.duplicates
    if not parsed.valid:
        raise HTTPException(status_code=400, detail="清單中沒有合法的 IPv4 位址")

    if body.tenant_group is not None:
        await inventory.set_fab(session, maintenance_id, body.tenant_group)
        await session.flush()
        session.expire_all()

    try:
        result = await inventory.add_devices(session, maintenance_id, parsed.valid)
    except inventory.FabNotSetError:
        raise HTTPException(status_code=400, detail="請先選擇廠區") from None
    if gateways.valid:
        await _require_gateway_role(
            session, maintenance_id, Device.ip_address.in_(gateways.valid),
        )
        await session.execute(
            update(Device)
            .where(
                Device.maintenance_id == maintenance_id,
                Device.ip_address.in_(gateways.valid),
            )
            .values(is_gateway=True)
        )

    if four.valid:
        await session.execute(
            update(Device)
            .where(
                Device.maintenance_id == maintenance_id,
                Device.ip_address.in_(four.valid),
            )
            .values(four_uplinks=True)
        )

    if result.added or gateways.valid:
        await auto_collect.mark_list_changed(session, maintenance_id)
    # 探索在背景用自己的連線讀設備，必須先讓這批設備落地
    await session.commit()
    if result.added or gateways.valid or four.valid:
        await _audit(
            user, maintenance_id,
            f"加入 {len(result.added)} 台設備"
            + (f"；{len(gateways.valid)} 台標成閘道" if gateways.valid else "")
            + (f"；{len(four.valid)} 台標成要四條 UPLINK" if four.valid else ""),
        )

    run_id: int | None = None
    if body.discover:
        try:
            # 只認識新設備；資料等使用者調整完再撈
            run_id, _ = await get_discovery_service().start(
                maintenance_id,
                trigger="manual",
                triggered_by=user.get("username"),
            )
        except DiscoveryError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None

    return AddDevicesOut(
        added=result.added,
        already_present=result.already_present,
        duplicates=parsed.duplicates,
        invalid=parsed.invalid,
        run_id=run_id,
    )


@router.patch("/{maintenance_id}/devices/{device_id}", response_model=DeviceOut)
async def update_device(
    maintenance_id: str,
    device_id: int,
    body: DeviceUpdateIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> DeviceOut:
    """修改單一設備：是否列入驗收、是否為閘道、備註。"""
    check_maintenance_access(user, maintenance_id)
    device = await _get_device(session, maintenance_id, device_id)
    if body.in_acceptance is not None:
        device.in_acceptance = body.in_acceptance
    if body.is_gateway is not None:
        if body.is_gateway and not roles.can_be_gateway(device.hostname):
            raise HTTPException(status_code=400, detail=_gateway_role_error([_name(device)]))
        device.is_gateway = body.is_gateway
    if body.description is not None:
        device.description = body.description or None
    await session.flush()
    out = _device_out(device)
    changes = []
    if body.in_acceptance is not None:
        changes.append("列入驗收" if body.in_acceptance else "移出驗收")
    if body.is_gateway is not None:
        changes.append("標成閘道" if body.is_gateway else "取消閘道")
    if body.description is not None:
        changes.append("改備註")
    if body.is_gateway is not None:
        await auto_collect.mark_list_changed(session, maintenance_id)
    await session.commit()
    if changes:
        await _audit(user, maintenance_id, f"設備 {_name(device)}：{'、'.join(changes)}")
    return out


@router.get("/{maintenance_id}/devices/{device_id}/removal-impact")
async def removal_impact(
    maintenance_id: str,
    device_id: int,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """移除這台設備會連帶影響什麼（按下確定之前給使用者看）。"""
    check_maintenance_access(user, maintenance_id)
    device = await _get_device(session, maintenance_id, device_id)
    return await inventory.removal_impact(session, device)


@router.delete("/{maintenance_id}/devices/{device_id}")
async def delete_device(
    maintenance_id: str,
    device_id: int,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, bool]:
    """從清冊移除（輸入錯誤時用），撈到的資料和接在它底下的客戶端一起刪掉。

    設備不再使用請改用「不列入驗收」，資料才會保留。
    """
    check_maintenance_access(user, maintenance_id)
    device = await _get_device(session, maintenance_id, device_id)
    name = _name(device)
    clients = await _remove_devices(session, maintenance_id, [device])
    await session.commit()
    await _audit(
        user, maintenance_id,
        f"從清單移除設備 {name}" + (f"（連同 {clients} 個客戶端）" if clients else ""),
        level="WARNING",
    )
    return {"deleted": True}


async def _remove_devices(
    session: AsyncSession, maintenance_id: str, devices: list[Device],
) -> int:
    """移除設備，連同最新一次接在它們底下的客戶端。回傳移除的客戶端數。"""
    from app.services import client_assembly

    below = await inventory.clients_on(session, maintenance_id, devices)
    # 和背景的客戶端拼裝錯開：它正在替這些客戶端寫紀錄時不能同時刪
    async with client_assembly.lock_for(maintenance_id):
        for device in devices:
            await inventory.remove_device(session, device)
        clients = await inventory.remove_clients(session, maintenance_id, below)
        await auto_collect.mark_list_changed(session, maintenance_id)
        await session.commit()
    return clients


class RemoveDevicesIn(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=5000)


@router.post("/{maintenance_id}/devices/remove")
async def remove_devices(
    maintenance_id: str,
    body: RemoveDevicesIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """一次從清冊移除好幾台設備，撈到的資料和接在它們底下的客戶端一起刪掉。"""
    check_maintenance_access(user, maintenance_id)
    devices = list(
        (
            await session.execute(
                select(Device).where(
                    Device.maintenance_id == maintenance_id,
                    Device.id.in_(body.device_ids),
                )
            )
        ).scalars()
    )
    if not devices:
        return {"removed": 0, "clients": 0}
    clients = await _remove_devices(session, maintenance_id, devices)
    await session.commit()
    names = "、".join(_name(d) for d in devices[:5]) + ("…" if len(devices) > 5 else "")
    await _audit(
        user, maintenance_id,
        f"從清單移除 {len(devices)} 台設備（{names}）"
        + (f"，連同 {clients} 個客戶端" if clients else ""),
        level="WARNING",
    )
    return {"removed": len(devices), "clients": clients}


@router.post("/{maintenance_id}/discover", response_model=DiscoverOut)
async def discover(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(require_write())],
    body: DiscoverIn | None = None,
) -> DiscoverOut:
    """重新探索整份清冊。已有一次在執行時不會重複啟動。"""
    check_maintenance_access(user, maintenance_id)
    try:
        run_id, started = await get_discovery_service().start(
            maintenance_id,
            trigger="manual",
            triggered_by=user.get("username"),
            force_snmp_first=bool(body and body.force_snmp_first),
        )
    except DiscoveryError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    if started:
        await _audit(user, maintenance_id, "按下重新探索")
    return DiscoverOut(run_id=run_id, started=started)


@router.post("/{maintenance_id}/collect", response_model=DiscoverOut)
async def collect(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(require_write())],
    body: CollectIn | None = None,
) -> DiscoverOut:
    """撈取一次：先探索（Ping、確認每個 IP 現在是哪一台），再撈資料。

    已有一次在執行時不會重複啟動，回傳進行中的那一次。
    進度用 GET /{maintenance_id} 的 run 欄位查。
    """
    check_maintenance_access(user, maintenance_id)
    try:
        run_id, started = await get_discovery_service().start(
            maintenance_id,
            trigger="manual",
            triggered_by=user.get("username"),
            scope=(body.scope if body else SCOPE_FULL),
        )
    except DiscoveryError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    if started:
        scope = body.scope if body else SCOPE_FULL
        await _audit(
            user, maintenance_id,
            "按下撈取（只撈客戶端相關項目）" if scope == SCOPE_CLIENT else "按下撈取（全部項目）",
        )
    return DiscoverOut(
        run_id=run_id, started=started,
        queued=not started and get_discovery_service().full_queued(maintenance_id),
    )


@router.get(
    "/{maintenance_id}/devices/{device_id}/data", response_model=DeviceDataOut,
)
async def get_device_data(
    maintenance_id: str,
    device_id: int,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    identity_id: int | None = None,
    session: AsyncSession = Depends(get_async_session),
) -> DeviceDataOut:
    """一台設備撈到的所有資料。

    換過機的 IP 可以用 identity_id 指定要看哪一台，做換機前後對照。
    """
    check_maintenance_access(user, maintenance_id)
    device = await _get_device(session, maintenance_id, device_id)
    identities = await device_data.identities_of(session, device.id)

    chosen = None
    if identity_id is not None:
        chosen = next((i for i in identities if i.id == identity_id), None)
        if chosen is None:
            raise HTTPException(status_code=404, detail="這個 IP 上沒有這台設備的紀錄")
    elif identities and identities[0].is_current:
        chosen = identities[0]

    return DeviceDataOut(
        device=_device_out(device),
        identities=[
            IdentityOut(
                id=i.id,
                serial_number=i.serial_number,
                hostname=i.hostname,
                vendor=i.vendor,
                model=i.model,
                is_current=i.is_current,
                first_seen_at=i.first_seen_at,
                last_seen_at=i.last_seen_at,
                previous_hostname=i.previous_hostname,
                hostname_changed_at=i.hostname_changed_at,
            )
            for i in identities
        ],
        identity_id=chosen.id if chosen else None,
        data=(
            await device_data.device_data(session, device, chosen) if chosen else {}
        ),
    )


@router.get("/{maintenance_id}/summary")
async def get_summary(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[int, dict[str, Any]]:
    """每台設備一份精簡摘要（版本、風扇、電源、介面、鄰居…），供總覽頁整排比較。

    比清冊本身重，所以獨立一支：前端在載入時和每次撈取結束後各抓一次即可。
    """
    check_maintenance_access(user, maintenance_id)
    summary = await device_data.inventory_summary(session, maintenance_id)

    # 版本是否符合標準：規則能判的當場判，要問 AI 的在背景問，下次輪詢就有答案
    checks = await version_check.check_versions(
        session,
        maintenance_id,
        {device_id: entry["version"] for device_id, entry in summary.items()},
        ai_enabled=get_ai_client().enabled,
    )
    for device_id, check in checks.items():
        summary[device_id]["version_check"] = check
    if any(c and c["verdict"] == version_check.PENDING for c in checks.values()):
        version_check.ensure_judging(maintenance_id)

    # 錯誤計數：有計數不等於有問題，比基準增加的介面才要標出來
    devices = list(
        (await session.execute(select(Device).where(Device.maintenance_id == maintenance_id))).scalars()
    )
    for device_id, (grown, _) in (await acceptance.error_growth_by_device(session, maintenance_id, devices)).items():
        if device_id in summary:
            summary[device_id]["error_growing"] = len(grown)

    # 每台設備每個驗收項目的結果：這一頁的顏色照這個標，和「總覽」才會一致
    report = await acceptance.evaluate(session, maintenance_id)
    for entry in summary.values():
        entry["accept"] = {}   # 沒有列在某個項目裡 = 那個項目對這台沒有意見
    for key, check in (report.get("checks") or {}).items():
        for unit in check.get("items") or []:
            entry = summary.get(unit["device_id"])
            if entry is not None:
                entry["accept"][key] = (
                    "ignored" if unit.get("ignored") else unit["state"]
                )
    return summary


# ===== 版本標準 =====


class VersionStandardsIn(BaseModel):
    # {型號: 標準版本}；型號 "*" = 其他所有型號
    standards: dict[str, str] = Field(max_length=500)

    @field_validator("standards")
    @classmethod
    def _reasonable(cls, value: dict[str, str]) -> dict[str, str]:
        for model, standard in value.items():
            if len(model) > 255 or len(standard) > 1000:
                raise ValueError("型號最長 255 個字，標準版本最長 1000 個字")
        return value


class VersionOverrideIn(BaseModel):
    device_id: int
    # match / mismatch；None = 取消人工判定
    verdict: str | None = None
    note: str | None = Field(None, max_length=500)


@router.get("/{maintenance_id}/version-standards")
async def get_version_standards(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """目前的標準，加上每個型號有幾台、現在各跑什麼版本（當作建議）。"""
    check_maintenance_access(user, maintenance_id)
    summary = await device_data.inventory_summary(session, maintenance_id)
    models = dict(
        (
            await session.execute(
                select(Device.id, Device.model).where(
                    Device.maintenance_id == maintenance_id,
                    # 不列入驗收的設備不需要為它的型號設標準
                    Device.in_acceptance.is_(True),
                )
            )
        ).all()
    )
    versions = {i: summary.get(i, {}).get("version") for i in models}

    # 照目前存的標準，每個型號有幾台符合 — 使用者存完馬上看得到系統有沒有看懂
    checks = await version_check.check_versions(
        session, maintenance_id, versions, ai_enabled=get_ai_client().enabled,
    )
    results: dict[str, dict[str, int]] = {}
    for device_id, check in checks.items():
        model = models.get(device_id)
        if check and model:
            tally = results.setdefault(model, {})
            tally[check["verdict"]] = tally.get(check["verdict"], 0) + 1
            if check.get("source") == "ai":  # 這幾台的結論是 AI 下的
                tally["by_ai"] = tally.get("by_ai", 0) + 1
    if any(c and c["verdict"] == version_check.PENDING for c in checks.values()):
        version_check.ensure_judging(maintenance_id)

    return {
        "standards": await version_check.get_standards(session, maintenance_id),
        "models": version_check.model_overview(models, versions),
        "results": results,
        "ai_enabled": get_ai_client().enabled,
    }


@router.put("/{maintenance_id}/version-standards")
async def put_version_standards(
    maintenance_id: str,
    body: VersionStandardsIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, str]:
    check_maintenance_access(user, maintenance_id)
    saved = await version_check.set_standards(session, maintenance_id, body.standards)
    await session.commit()
    await _audit(
        user, maintenance_id,
        "設定版本標準：" + "、".join(f"{m} → {v}" for m, v in saved.items())
        if saved else "清空版本標準",
    )
    return saved


@router.put("/{maintenance_id}/version-override")
async def put_version_override(
    maintenance_id: str,
    body: VersionOverrideIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, bool]:
    """人工判定這台的版本算不算符合（同型號同版本的設備一起適用）。"""
    check_maintenance_access(user, maintenance_id)
    if body.verdict not in (None, version_check.MATCH, version_check.MISMATCH):
        raise HTTPException(status_code=422, detail="verdict 只能是 match 或 mismatch")
    device = await _get_device(session, maintenance_id, body.device_id)
    summary = await device_data.inventory_summary(session, maintenance_id)
    actual = summary.get(device.id, {}).get("version")
    standards = await version_check.get_standards(session, maintenance_id)
    standard = version_check.standard_for(standards, device.model)
    if not standard or not actual:
        raise HTTPException(status_code=409, detail="這台設備沒有可比對的標準或版本")
    await version_check.set_override(
        session, maintenance_id,
        model=device.model, standard=standard, actual=actual,
        verdict=body.verdict, note=body.note, user=user.get("username"),
    )
    await session.commit()
    verdict = {version_check.MATCH: "算符合", version_check.MISMATCH: "算不符合"}.get(
        body.verdict, "取消人工判定",
    )
    await _audit(
        user, maintenance_id,
        f"版本人工判定：{device.model} 的 {actual}（標準 {standard}）{verdict}",
    )
    return {"ok": True}


# ===== 驗收範圍 =====


class AcceptanceScopeIn(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=5000)
    in_acceptance: bool


@router.put("/{maintenance_id}/acceptance-scope")
async def put_acceptance_scope(
    maintenance_id: str,
    body: AcceptanceScopeIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """一次標記多台設備「維修後還在 / 維修後下線」。

    維修後下線的舊設備照常撈取（它身上的 Client 是維修前的基準），
    只是不納入設備驗收。
    """
    check_maintenance_access(user, maintenance_id)
    result = await session.execute(
        update(Device)
        .where(
            Device.maintenance_id == maintenance_id,
            Device.id.in_(body.device_ids),
        )
        .values(in_acceptance=body.in_acceptance)
    )
    updated = result.rowcount or 0
    await session.commit()
    if updated:
        await _audit(
            user, maintenance_id,
            f"把 {updated} 台設備{'列入' if body.in_acceptance else '移出'}驗收",
        )
    return {"updated": updated}


class ErrorBaselineIn(BaseModel):
    # None = 這個專案所有列入驗收的設備
    device_ids: list[int] | None = Field(default=None, max_length=5000)


@router.put("/{maintenance_id}/error-baseline")
async def put_error_baseline(
    maintenance_id: str,
    body: ErrorBaselineIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """介面錯誤「重新起算」：以現在的計數為新基準，之後再增加才算不通過。"""
    from app.services import acceptance

    check_maintenance_access(user, maintenance_id)
    updated = await acceptance.reset_error_baseline(
        session, maintenance_id, body.device_ids, user.get("username"),
    )
    await session.commit()
    if updated:
        await _audit(user, maintenance_id, f"介面錯誤重新起算（{updated} 台設備）")
    return {"updated": updated}


def _gateway_role_error(names: list[str]) -> str:
    return f"只有角色是 RT 的設備可以當閘道：{'、'.join(names)} 不是 RT"


async def _require_gateway_role(session: AsyncSession, maintenance_id: str, which: Any) -> None:
    """要標成閘道的設備，已經知道名稱的必須是 RT；還沒辨識出名稱的先放行，辨識後再標出來。"""
    found = await session.execute(
        select(Device).where(Device.maintenance_id == maintenance_id, which)
    )
    wrong = [_name(d) for d in found.scalars() if not roles.can_be_gateway(d.hostname)]
    if wrong:
        raise HTTPException(status_code=400, detail=_gateway_role_error(wrong))


class GatewaysIn(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=5000)
    is_gateway: bool


@router.put("/{maintenance_id}/gateways")
async def put_gateways(
    maintenance_id: str,
    body: GatewaysIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """一次把多台設備標成（或取消）Client 的閘道。

    只有閘道會被撈 ARP 表，用來把 Client 的 MAC 配上 IP。
    """
    check_maintenance_access(user, maintenance_id)
    if body.is_gateway:
        await _require_gateway_role(session, maintenance_id, Device.id.in_(body.device_ids))
    result = await session.execute(
        update(Device)
        .where(
            Device.maintenance_id == maintenance_id,
            Device.id.in_(body.device_ids),
        )
        .values(is_gateway=body.is_gateway)
    )
    updated = result.rowcount or 0
    if updated:
        await auto_collect.mark_list_changed(session, maintenance_id)
        await session.commit()
        await _audit(
            user, maintenance_id,
            f"把 {updated} 台設備{'標成' if body.is_gateway else '取消'}閘道",
        )
    return {"updated": updated}


class FourUplinksIn(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=5000)
    four_uplinks: bool


@router.put("/{maintenance_id}/four-uplinks")
async def put_four_uplinks(
    maintenance_id: str,
    body: FourUplinksIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, int]:
    """一次把多台設備標成（或取消）「UPLINK 要有四條」；沒標的只要兩條。"""
    check_maintenance_access(user, maintenance_id)
    result = await session.execute(
        update(Device)
        .where(
            Device.maintenance_id == maintenance_id,
            Device.id.in_(body.device_ids),
        )
        .values(four_uplinks=body.four_uplinks)
    )
    updated = result.rowcount or 0
    if updated:
        await session.commit()
        await _audit(
            user, maintenance_id,
            f"把 {updated} 台設備的 UPLINK 改成要{'四' if body.four_uplinks else '兩'}條",
        )
    return {"updated": updated}


# ===== UPLINK 核對（含 Port-Channel）=====


class UplinkExpectedIn(BaseModel):
    # 哪一組（沒綁 Port-Channel 的那幾條是 None）
    port_channel: str | None = Field(default=None, max_length=100)
    # 本機的哪一個埠；沒給 = 整組
    local: str | None = Field(default=None, max_length=100)
    # 應該接到哪一台；None = 目前都沒看到正確的鄰居
    peer: str | None = Field(default=None, max_length=200)


class UplinkConfirmIn(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=5000)
    # True = 判定（通過或不通過）；False = 取消判定
    confirmed: bool = True
    verdict: Literal["pass", "fail"] = "pass"
    # 判一台不通過時：每一組應該接到哪一台
    expected: list[UplinkExpectedIn] | None = Field(default=None, max_length=200)


class UplinkTrackIn(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=5000)
    tracked: bool = True


class UpstreamPairIn(BaseModel):
    # 一對，或單獨一台
    device_ids: list[int] = Field(min_length=1, max_length=2)
    confirmed: bool = True


async def _uplinks_out(session: AsyncSession, maintenance_id: str) -> dict[str, Any]:
    view = await links.uplink_overview(session, maintenance_id)
    from app.services.ai_client import get_ai_client

    return {
        **view, "counts": links.counts(view["devices"]),
        "ai_enabled": get_ai_client().enabled,
    }


@router.get("/{maintenance_id}/uplinks")
async def get_uplinks(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(get_current_user)],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """每台設備目前的 UPLINK（以 Port-Channel 為單位）與核對狀態。"""
    check_maintenance_access(user, maintenance_id)
    return await _uplinks_out(session, maintenance_id)


@router.put("/{maintenance_id}/uplinks/confirm")
async def put_uplink_confirm(
    maintenance_id: str,
    body: UplinkConfirmIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """把這幾台設備目前的 UPLINK 記成核對過（或取消）。"""
    check_maintenance_access(user, maintenance_id)
    updated = await links.confirm_uplinks(
        session, maintenance_id, body.device_ids, body.confirmed, user.get("username"),
        body.verdict,
        [want.model_dump() for want in body.expected] if body.expected else None,
    )
    await session.commit()
    if updated:
        action = (
            "取消判定" if not body.confirmed
            else "判定不通過" if body.verdict == "fail" else "核對通過"
        )
        await _audit(user, maintenance_id, f"{action} {updated} 台設備的 UPLINK")
    return {**await _uplinks_out(session, maintenance_id), "updated": updated}


@router.put("/{maintenance_id}/uplinks/track")
async def put_uplink_track(
    maintenance_id: str,
    body: UplinkTrackIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """追蹤（置頂）或取消追蹤這幾台設備的 UPLINK。"""
    check_maintenance_access(user, maintenance_id)
    updated = await links.track_uplinks(
        session, maintenance_id, body.device_ids, body.tracked,
    )
    return {**await _uplinks_out(session, maintenance_id), "updated": updated}


@router.put("/{maintenance_id}/uplinks/pairs")
async def put_upstream_pair(
    maintenance_id: str,
    body: UpstreamPairIn,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """把一兩台設備確認成上游對（或取消）。"""
    check_maintenance_access(user, maintenance_id)
    if len(set(body.device_ids)) != len(body.device_ids):
        raise HTTPException(status_code=400, detail="同一台設備不能選兩次")
    updated = await links.set_upstream_pair(
        session, maintenance_id, body.device_ids, body.confirmed,
    )
    if updated:
        await _audit(
            user, maintenance_id,
            f"{'確認' if body.confirmed else '取消'} {len(body.device_ids)} 台設備的上游對",
        )
    return {**await _uplinks_out(session, maintenance_id), "updated": updated}


@router.post("/{maintenance_id}/uplinks/explain")
async def post_uplink_explain(
    maintenance_id: str,
    user: Annotated[dict[str, Any], Depends(require_write())],
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """請 AI 替被標成可疑的設備各寫一句說明（不影響判定）。"""
    check_maintenance_access(user, maintenance_id)
    from app.services.ai_client import AiError, get_ai_client

    try:
        result = await links.explain(session, maintenance_id, get_ai_client())
    except AiError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return {**await _uplinks_out(session, maintenance_id), **result}
