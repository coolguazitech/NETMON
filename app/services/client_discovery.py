"""Client 自動發現：使用者不用提供 Client 清單。

Client = 清冊裡的設備在 MAC 表看到的每一個 MAC；
IP 由 Router 設備的 ARP 表配上（配不到就沒有 IP，照樣追蹤，只是不 Ping）。

- 只增不減：看過的 Client 會一直留在清單裡，之後消失才看得出來。
- 不算 Client 的 MAC：
  - 群播 / 廣播位址
  - 清冊裡設備自己的 MAC（ARP 裡對到設備管理 IP 的）
  - 只在「往上層的 Port-Channel」出現的 — 它不在這批設備底下
- 位置只看最新一輪撈到的 MAC 表。沒跟上這一輪的設備（已下線、Ping 不通、
  沒有回應）不採信，否則被換掉的舊設備最後一次的 MAC 表會讓 Client
  看起來同時在兩個地方。唯一的例外是「Ping 得到、只是這輪撈取失敗」的設備，
  暫時沿用它上一次的資料。
"""
from __future__ import annotations

import ipaddress
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.enums import ClientDetectionStatus, TenantGroup
from app.db.models import (
    ArpRecord,
    Device,
    LatestCollectionBatch,
    MacTableRecord,
    MaintenanceConfig,
    MaintenanceMacList,
)
from app.services.client_location import Seen, is_downstream

logger = logging.getLogger(__name__)


@dataclass
class Sightings:
    """這次可採信的 MAC 表 + ARP 表。"""

    by_mac: dict[str, list[Seen]] = field(default_factory=dict)
    # 每個介面上學到幾個不同的 MAC
    mac_count: dict[tuple[str, str], int] = field(default_factory=dict)
    ips_by_mac: dict[str, list[str]] = field(default_factory=dict)
    # 清冊裡設備自己的 MAC
    device_macs: set[str] = field(default_factory=set)
    # IP 來自「AI 解析的 ARP 表」的 MAC
    ai_ip_macs: set[str] = field(default_factory=set)
    # ARP 表裡每個 IP 現在是哪些 MAC
    macs_by_ip: dict[str, list[str]] = field(default_factory=dict)
    # 鄰居表看到對面是交換器的介面：(設備, 介面) → "up" / "down"
    port_kinds: dict[tuple[str, str], str] = field(default_factory=dict)
    # 上行已經從鄰居表認出來的設備：它其他的介面不照編號猜成上行
    uplink_known: set[str] = field(default_factory=set)

    def kind_of(self, seen: Seen) -> str | None:
        from app.services.client_location import NOT_SWITCH
        from app.services.links import _norm

        kind = self.port_kinds.get((seen.switch, _norm(seen.interface)))
        if kind is None and seen.switch in self.uplink_known:
            return NOT_SWITCH
        return kind


def _is_unicast(mac: str) -> bool:
    try:
        return int(mac[:2], 16) & 1 == 0 and mac != "00:00:00:00:00:00"
    except ValueError:
        return False


def _ip_key(ip: str) -> tuple[int, int | str]:
    try:
        return (0, int(ipaddress.IPv4Address(ip)))
    except ValueError:
        return (1, ip)


async def load_sightings(session: AsyncSession, maintenance_id: str) -> Sightings:
    devices = {
        d.id: d
        for d in (
            await session.execute(
                select(Device).where(Device.maintenance_id == maintenance_id)
            )
        ).scalars()
    }
    device_ips = {d.ip_address for d in devices.values()}

    latest = (
        await session.execute(
            select(LatestCollectionBatch).where(
                LatestCollectionBatch.maintenance_id == maintenance_id,
                LatestCollectionBatch.collection_type.in_(
                    ("get_mac_table", "get_arp_table")
                ),
            )
        )
    ).scalars().all()

    mac_batches = [b for b in latest if b.collection_type == "get_mac_table"]
    arp_batches = [b for b in latest if b.collection_type == "get_arp_table"]

    result = Sightings()
    # 這一輪有跟上的 ARP 表；None = 沒有 MAC 表可以對時間，全部都算
    fresh_arp: set[int] | None = None

    if mac_batches:
        from app.db.models import CollectionRun, MaintenanceConfig
        from app.services import auto_collect

        newest = max(b.last_checked_at for b in mac_batches)
        this_round = timedelta(seconds=settings.client_sighting_round_seconds)
        # 「這一輪」從最近一次撈完的撈取開始算：使用者可以自己調撈取頻率，
        # 用固定的時間範圍會把上一輪的表也算進來。還在撈的那一次不算
        # （它還沒撈完的設備會被誤判成沒跟上）。
        round_start = (
            await session.execute(
                select(CollectionRun.started_at)
                .where(
                    CollectionRun.maintenance_id == maintenance_id,
                    CollectionRun.stage.in_(("assemble", "done")),
                    # 只有探索、沒撈資料的那幾次（加入設備時）不是一輪
                    CollectionRun.scope.is_not(None),
                )
                .order_by(CollectionRun.id.desc())
                .limit(1)
            )
        ).scalar()
        maintenance = (
            await session.execute(
                select(MaintenanceConfig).where(
                    MaintenanceConfig.maintenance_id == maintenance_id,
                )
            )
        ).scalars().first()
        # 撈取間隔拉長時，「暫時沿用上一次的表」也要跟著拉長，至少撐過兩輪
        grace = timedelta(seconds=max(
            settings.client_sighting_max_age_seconds,
            auto_collect.minutes_of(maintenance) * 60 * 2.5,
        ))

        def _naive(value: datetime) -> datetime:
            return value.replace(tzinfo=None) if value.tzinfo else value

        def trusted(batch: LatestCollectionBatch) -> bool:
            device = devices.get(batch.device_id) if batch.device_id else None
            if device is not None and device.is_reachable is False:
                return False
            age = newest - batch.last_checked_at
            if round_start is not None and _naive(batch.last_checked_at) >= _naive(round_start):
                return True
            if round_start is None and age <= this_round:
                return True
            # 沒跟上最新一輪：只有確定還 Ping 得到的設備（單純撈取失敗）才沿用
            return (
                device is not None and device.is_reachable is True and age <= grace
            )

        batch_ids = [b.batch_id for b in mac_batches if trusted(b)]
        fresh_arp = {b.batch_id for b in arp_batches if trusted(b)}
        rows = (
            await session.execute(
                select(
                    MacTableRecord.switch_hostname,
                    MacTableRecord.interface_name,
                    MacTableRecord.vlan_id,
                    MacTableRecord.mac_address,
                ).where(MacTableRecord.batch_id.in_(batch_ids))
            )
        ).all() if batch_ids else []

        by_mac: dict[str, list[Seen]] = defaultdict(list)
        per_port: dict[tuple[str, str], set[str]] = defaultdict(set)
        for switch, interface, vlan, mac in rows:
            mac = mac.upper()
            by_mac[mac].append(Seen(switch, interface, vlan))
            per_port[(switch, interface)].add(mac)
        result.by_mac = dict(by_mac)
        result.mac_count = {port: len(macs) for port, macs in per_port.items()}

        from app.services import links

        name_of = {b.device_id: b.switch_hostname for b in mac_batches if b.device_id}
        has_upstream: set[int] = set()
        ports_of = await links.switch_ports(session, maintenance_id, has_upstream)
        for device_id, ports in ports_of.items():
            if device_id in name_of:
                for interface, kind in ports.items():
                    result.port_kinds[(name_of[device_id], interface)] = kind
                # 最上層的設備（上游不在清單裡）不算：它往外的 Port-Channel 還是照編號認
                if device_id in has_upstream:
                    result.uplink_known.add(name_of[device_id])

    if arp_batches:
        from app.services.ai_parse import ai_items_by_switch

        by_ai = {
            name
            for name, entry in (await ai_items_by_switch(session, maintenance_id)).items()
            if "get_arp_table" in entry["items"]
        }
        rows = (
            await session.execute(
                select(
                    ArpRecord.mac_address, ArpRecord.ip_address,
                    ArpRecord.switch_hostname, ArpRecord.batch_id,
                ).where(
                    ArpRecord.batch_id.in_([b.batch_id for b in arp_batches])
                )
            )
        ).all()
        # 已經下線的舊 Router 還留著維修前的 ARP 表：「現在誰在用哪個 IP」只看
        # 這一輪有跟上的；完全沒有的時候才退回全部。
        if not fresh_arp:
            fresh_arp = None
        ips: dict[str, set[str]] = defaultdict(set)
        stale_ips: dict[str, set[str]] = defaultdict(set)
        owners: dict[str, set[str]] = defaultdict(set)
        for mac, ip, gateway, batch_id in rows:
            mac = mac.upper()
            if gateway in by_ai:
                result.ai_ip_macs.add(mac)
            if ip in device_ips:
                result.device_macs.add(mac)
            if fresh_arp is not None and batch_id not in fresh_arp:
                stale_ips[mac].add(ip)
                continue
            owners[ip].add(mac)
            ips[mac].add(ip)
        for mac, values in stale_ips.items():
            # 新的表裡查不到這個 MAC 時，舊表的 IP 至少還能用來 Ping
            ips.setdefault(mac, values)
        result.ips_by_mac = {
            mac: sorted(values, key=_ip_key) for mac, values in ips.items()
        }
        result.macs_by_ip = {ip: sorted(macs) for ip, macs in owners.items()}

    return result


async def sync_client_list(
    session: AsyncSession, maintenance_id: str, sightings: Sightings,
) -> dict[str, int]:
    """把新看到的 MAC 加進 Client 清單，並補上之前沒有的 IP。不 commit。"""
    existing: dict[str, list[MaintenanceMacList]] = defaultdict(list)
    for entry in (
        await session.execute(
            select(MaintenanceMacList).where(
                MaintenanceMacList.maintenance_id == maintenance_id
            )
        )
    ).scalars():
        existing[entry.mac_address.upper()].append(entry)

    tenant_group = (
        await session.scalar(
            select(MaintenanceConfig.tenant_group).where(
                MaintenanceConfig.maintenance_id == maintenance_id
            )
        )
    ) or TenantGroup.F18
    uplink_below = settings.client_uplink_channel_below

    counts = {"added": 0, "ip_filled": 0, "ip_changed": 0, "not_clients": 0}
    for mac, seen in sightings.by_mac.items():
        ips = sightings.ips_by_mac.get(mac, [])
        if mac in existing:
            if ips:
                for entry in existing[mac]:
                    current = (entry.ip_address or "").strip()
                    if not current:
                        entry.ip_address = ips[0]
                        counts["ip_filled"] += 1
                    elif current not in ips:
                        # ARP 裡這個 MAC 已經是別的 IP：跟著改，不然會一直 Ping 舊的
                        entry.ip_address = ips[0]
                        counts["ip_changed"] += 1
            continue
        if (
            not _is_unicast(mac)
            or mac in sightings.device_macs
            or not any(is_downstream(s, uplink_below, sightings.kind_of) for s in seen)
        ):
            counts["not_clients"] += 1
            continue
        session.add(
            MaintenanceMacList(
                maintenance_id=maintenance_id,
                mac_address=mac,
                ip_address=ips[0] if ips else "",
                tenant_group=tenant_group,
                detection_status=ClientDetectionStatus.NOT_CHECKED,
            )
        )
        counts["added"] += 1

    if counts["added"] or counts["ip_filled"] or counts["ip_changed"]:
        await session.flush()
        logger.info(
            "Client discovery %s: %d new, %d got an IP",
            maintenance_id, counts["added"], counts["ip_filled"],
        )
    return counts
