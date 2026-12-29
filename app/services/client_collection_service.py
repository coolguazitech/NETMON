"""
Client Collection Service — 純 DB 讀取版。

從 scheduler 獨立採集的 typed record tables 讀取資料，
組裝成 ClientRecord 寫入 client_records 表。

Client 清單不用使用者提供：設備 MAC 表看到的每個 MAC 都是 Client
（見 client_discovery），接在哪裡由 client_location 的規則決定。

資料來源：
  0. arp_records（Router）  → MAC 的 IP
  1. mac_table_records   → MAC 在哪台 switch / 哪個 interface / 哪個 VLAN
  2. interface_status_records → 該 interface 的 speed / duplex / link_status
  3. nms_ping ping_records   → client IP 的 ping 狀態
  4. static_acl / dynamic_acl records → 該 interface 的 ACL 規則
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import get_session_context
from app.db.models import ClientRecord, LatestClientRecord, MaintenanceMacList
from app.services.client_timeline import SNAPSHOT_MARK

logger = logging.getLogger(__name__)

# ── MAC 匹配 helpers ────────────────────────────────────────────

def _parse_speed_mbps(speed: str | None) -> int | None:
    """將 speed 字串轉為 Mbps 數值。'1G'→1000, '2.5G'→2500, '100M'→100。"""
    if not speed:
        return None
    s = speed.strip().upper()
    if s.endswith("G"):
        try:
            return int(float(s[:-1]) * 1000)
        except ValueError:
            return None
    if s.endswith("M"):
        try:
            return int(s[:-1])
        except ValueError:
            return None
    try:
        return int(s)
    except ValueError:
        return None


class ClientCollectionService:
    """
    客戶端資料組裝服務。

    純 DB 讀取：從 scheduler 獨立採集的 typed record tables 讀取，
    組裝為 ClientRecord 寫入 DB。不直接呼叫任何 fetcher。
    """

    def __init__(self) -> None:
        pass

    async def collect_client_data(
        self,
        maintenance_id: str,
        snapshot: bool = False,
    ) -> dict[str, Any]:
        """
        主入口：從 DB 讀取已採集的資料，組裝 ClientRecord。

        Args:
            maintenance_id: 專案 ID
            snapshot: True = 一次撈取剛結束，每個 Client 都留下一筆快照
                （畫面上的一欄）。False = 兩次撈取之間的例行拼裝，只在
                資料有變時才寫，而且不算快照。

        Returns:
            採集統計
        """
        results: dict[str, Any] = {
            "collection_type": "client",
            "maintenance_id": maintenance_id,
            "total": 0,
            "success": 0,
            "failed": 0,
            "errors": [],
            "client_records_count": 0,
        }

        now = datetime.now(timezone.utc)

        async with get_session_context() as session:
            # 1. 這次可採信的 MAC 表 / ARP 表，並把新看到的 MAC 加進 Client 清單
            from app.core.config import settings
            from app.repositories.typed_records import get_typed_repo
            from app.services import client_discovery
            from app.services.client_location import LOCATED, OUTSIDE, SUSPECT, UNCERTAIN, locate

            sightings = await client_discovery.load_sightings(
                session, maintenance_id,
            )
            discovered = await client_discovery.sync_client_list(
                session, maintenance_id, sightings,
            )
            results["discovered"] = discovered["added"]

            client_list = await self._load_client_list(
                maintenance_id, session,
            )

            if not client_list:
                await self._write_snapshot_marker(
                    session=session,
                    maintenance_id=maintenance_id,
                    collected_at=now,
                )
                logger.info(
                    "Wrote snapshot marker for %s (no clients yet)",
                    maintenance_id,
                )
                return results

            # 2. 介面狀態、Ping、ACL
            if_records = await get_typed_repo(
                "get_interface_status", session,
            ).get_latest_per_device(maintenance_id)
            ping_records = await get_typed_repo(
                "nms_ping", session,
            ).get_latest_per_device(maintenance_id)
            sacl_records = await get_typed_repo(
                "get_static_acl", session,
            ).get_latest_per_device(maintenance_id)
            dacl_records = await get_typed_repo(
                "get_dynamic_acl", session,
            ).get_latest_per_device(maintenance_id)

            # (switch_hostname, interface_name) → record
            if_map: dict[tuple[str, str], Any] = {
                (r.switch_hostname, r.interface_name): r for r in if_records
            }
            ping_map: dict[str, bool] = {
                r.target: r.is_reachable for r in ping_records
            }
            # static ACL 優先，dynamic ACL 補充
            acl_map: dict[tuple[str, str], str | None] = {}
            # 動態 ACL 是一條連線一筆：有記 MAC 的只給那個 MAC，
            # 沒記的（舊資料）才照介面給；同一個介面多筆時取固定的一筆
            session_acl: dict[tuple[str, str], str | None] = {}
            for r in sorted(
                dacl_records, key=lambda r: (r.switch_hostname, r.interface_name,
                                             r.acl_number or ""),
            ):
                if r.mac_address:
                    session_acl[(r.switch_hostname, r.mac_address.upper())] = r.acl_number
                elif r.acl_number:
                    acl_map.setdefault((r.switch_hostname, r.interface_name), r.acl_number)
            for r in sacl_records:
                if r.acl_number:
                    acl_map[(r.switch_hostname, r.interface_name)] = r.acl_number

            # 哪些交換器的 ACL 是 AI 從設備輸出解析出來的
            from app.services.ai_parse import ai_items_by_switch

            ai_acl_switches = {
                name
                for name, entry in (
                    await ai_items_by_switch(session, maintenance_id)
                ).items()
                if entry["items"] & {"get_static_acl", "get_dynamic_acl"}
            }

            # 這次沒撈成功的 (交換器, 項目)：手上只剩上一次的舊資料，不能當成
            # 這次的值 — 留空並記下「這次沒採集到」
            from app.db.models import CollectionError

            failed_items: set[tuple[str, str]] = {
                (name, item)
                for name, item in (
                    await session.execute(
                        select(
                            CollectionError.switch_hostname,
                            CollectionError.collection_type,
                        ).where(CollectionError.maintenance_id == maintenance_id)
                    )
                ).all()
            }
            # 只算現在還撈得到的設備：斷線或已移除的設備留下的舊錯誤，不能讓
            # 所有客戶端永遠停在「待確認」
            from app.db.models import Device
            from app.services.links import _failed_items

            live = {
                d.id: d
                for d in (
                    await session.execute(
                        select(Device).where(
                            Device.maintenance_id == maintenance_id,
                            Device.is_reachable.is_not(False),
                            Device.probe_status.in_(("ok", "no_serial")),
                        )
                    )
                ).scalars()
            }
            mac_table_failed = any(
                "get_mac_table" in items
                for items in (await _failed_items(session, maintenance_id, live)).values()
            )

            # 3. 每個 Client 一筆：位置 → 該介面的速率 / 雙工 / ACL
            all_records: list[ClientRecord] = []
            for client in client_list:
                location = locate(
                    sightings.by_mac.get(client.mac_address.upper(), []),
                    sightings.mac_count,
                    uplink_below=settings.client_uplink_channel_below,
                    kind_of=sightings.kind_of,
                )
                seen = location.seen
                if_rec = if_map.get(seen.port) if seen else None
                ip = (client.ip_address or "").strip() or None
                # 這個 IP 在 ARP 表裡現在是別的 MAC（常見：機台換了網卡）
                owners = sightings.macs_by_ip.get(ip, []) if ip else []
                taken_by = (
                    owners[0] if owners and client.mac_address.upper() not in owners
                    else None
                )
                acl = acl_map.get(seen.port) if seen else None
                if seen and acl is None:
                    acl = session_acl.get((seen.switch, client.mac_address.upper()))
                # 這個介面上所有學到它的 VLAN（電話會同時在語音和資料 VLAN）
                vlans = sorted({
                    s.vlan
                    for s in sightings.by_mac.get(client.mac_address.upper(), [])
                    if seen and s.port == seen.port and s.vlan is not None
                })
                # 這筆裡哪些資料這次沒採集到
                not_collected: list[str] = []
                if seen:
                    if (seen.switch, "get_interface_status") in failed_items:
                        if_rec = None
                        not_collected.append("interface")
                    if (
                        (seen.switch, "get_static_acl") in failed_items
                        or (seen.switch, "get_dynamic_acl") in failed_items
                    ):
                        # 靜態、動態 ACL 只要有一邊沒撈到就不能確定結果
                        acl = None
                        not_collected.append("acl")
                elif mac_table_failed:
                    # 沒有設備看到它，但也有設備的 MAC 表這次沒撈到
                    not_collected.append("mac")
                # 這筆裡哪些值是 AI 解析出來的，畫面上要標示
                by_ai = []
                if acl is not None and seen.switch in ai_acl_switches:
                    by_ai.append("acl")
                if ip and client.mac_address.upper() in sightings.ai_ip_macs:
                    by_ai.append("ip")
                all_records.append(ClientRecord(
                    maintenance_id=maintenance_id,
                    collected_at=now,
                    client_id=client.id,
                    mac_address=client.mac_address,
                    ip_address=ip,
                    switch_hostname=seen.switch if seen else None,
                    interface_name=seen.interface if seen else None,
                    vlan_id=seen.vlan if seen else None,
                    speed=if_rec.speed if if_rec else None,
                    duplex=if_rec.duplex if if_rec else None,
                    link_status=if_rec.link_status if if_rec else None,
                    ping_reachable=ping_map.get(ip) if ip else None,
                    acl_rules_applied=acl,
                    parsed_data={
                        "snapshot": snapshot,
                        "not_collected": not_collected,
                        "location": location.state,
                        "vlans": vlans,
                        "ai": by_ai,
                        "ip_taken_by": taken_by,
                        "candidates": (
                            [str(s) for s in location.candidates]
                            if location.state in (UNCERTAIN, OUTSIDE, SUSPECT) else []
                        ),
                    },
                ))

            results["total"] = len(sightings.by_mac)
            results["success"] = 1 if sightings.by_mac else 0
            results["client_records_count"] = sum(
                1 for r in all_records if r.parsed_data["location"] == LOCATED
            )

            # 9. Per-MAC 變更偵測 + 選擇性寫入
            if all_records:
                records_to_write = await self._save_changed_records(
                    session=session,
                    maintenance_id=maintenance_id,
                    all_records=all_records,
                    now=now,
                    write_all=snapshot,
                )
                if snapshot:
                    await self._write_snapshot_marker(
                        session=session,
                        maintenance_id=maintenance_id,
                        collected_at=now,
                        mark=SNAPSHOT_MARK,
                    )
                if records_to_write:
                    logger.info(
                        "Saved %d/%d changed client records for %s",
                        records_to_write, len(all_records), maintenance_id,
                    )
                else:
                    logger.debug(
                        "No client data change for %s (%d records checked)",
                        maintenance_id, len(all_records),
                    )
            else:
                await self._write_snapshot_marker(
                    session=session,
                    maintenance_id=maintenance_id,
                    collected_at=now,
                )
                logger.info(
                    "Wrote snapshot marker for %s (no records)",
                    maintenance_id,
                )

        # 清理超過 7 天的舊資料：只在一次撈取結束後做，不用每分鐘掃一遍
        if snapshot:
            async with get_session_context() as session:
                deleted = await self._cleanup_old_records(
                    session=session,
                    maintenance_id=maintenance_id,
                    retention_days=7,
                )
                if deleted > 0:
                    results["deleted_old_records"] = deleted

        logger.info(
            "Client collection done for %s: %d records",
            maintenance_id, results["client_records_count"],
        )
        return results

    # ── Per-client change detection ──────────────────────────────

    @staticmethod
    def _compute_client_record_hash(record: ClientRecord) -> str:
        """計算單一 ClientRecord 資料欄位的 SHA-256 hash（16 hex chars）。

        只 hash 「狀態」欄位，不含 identity 欄位（mac_address, ip_address）。
        """
        import hashlib

        key = (
            f"{record.switch_hostname}|{record.interface_name}|"
            f"{record.vlan_id}|{record.speed}|{record.duplex}|"
            f"{record.link_status}|{record.ping_reachable}|"
            f"{record.acl_rules_applied}"
        )
        # 位置狀態（找到 / 不確定 / 消失）變了也要留下一筆
        if isinstance(record.parsed_data, dict):
            location = record.parsed_data.get("location")
            candidates = ",".join(record.parsed_data.get("candidates") or [])
            by_ai = ",".join(record.parsed_data.get("ai") or [])
            key += f"|{location}|{candidates}|{by_ai}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    async def _save_changed_records(
        self,
        session: AsyncSession,
        maintenance_id: str,
        all_records: list[ClientRecord],
        now: datetime,
        write_all: bool = False,
    ) -> int:
        """Per-client hash 比對，只寫入有變化的 ClientRecord。

        write_all=True（快照）：不管有沒有變，每個 Client 都寫一筆。

        Returns:
            寫入的記錄數量。
        """
        # 一次載入此專案所有 LatestClientRecord（以 client_id 為 key）
        latest_stmt = select(LatestClientRecord).where(
            LatestClientRecord.maintenance_id == maintenance_id,
        )
        latest_result = await session.execute(latest_stmt)
        latest_map: dict[int, LatestClientRecord] = {
            row.client_id: row
            for row in latest_result.scalars().all()
        }

        records_to_write: list[ClientRecord] = []

        for record in all_records:
            client_id = record.client_id
            if not client_id:
                continue
            new_hash = self._compute_client_record_hash(record)
            existing = latest_map.get(client_id)

            if existing and existing.data_hash == new_hash and not write_all:
                # 資料未變化 → 只更新 last_checked_at
                existing.last_checked_at = now
            else:
                # 資料有變化（或首次見到）→ 寫新 ClientRecord
                records_to_write.append(record)

                if existing:
                    existing.data_hash = new_hash
                    existing.collected_at = now
                    existing.last_checked_at = now
                else:
                    session.add(LatestClientRecord(
                        maintenance_id=maintenance_id,
                        client_id=client_id,
                        mac_address=(record.mac_address or "").upper(),
                        data_hash=new_hash,
                        collected_at=now,
                        last_checked_at=now,
                    ))

        if records_to_write:
            await self._phase4_save(session, records_to_write)

        await session.flush()
        return len(records_to_write)

    # ── On-demand detection ─────────────────────────────────────

    async def detect_clients(
        self,
        maintenance_id: str,
    ) -> dict[str, Any]:
        """
        偵測客戶端狀態（純 DB 讀取版）。

        從已採集的 nms_ping 和 mac_table 結果判斷偵測狀態：
        - MAC 在 mac_table 中且 ping 通 → DETECTED
        - MAC 在 mac_table 中但 ping 不通 → NOT_DETECTED
        - MAC 不在 mac_table 中 → NOT_DETECTED
        """
        from sqlalchemy import update

        from app.core.enums import ClientDetectionStatus
        from app.repositories.typed_records import get_typed_repo

        results: dict[str, Any] = {
            "maintenance_id": maintenance_id,
            "total": 0,
            "detected": 0,
            "not_detected": 0,
            "errors": [],
        }

        async with get_session_context() as session:
            clients = await self._load_client_list(maintenance_id, session)
            results["total"] = len(clients)

            if not clients:
                return results

            # Reset all to NOT_CHECKED
            reset_stmt = (
                update(MaintenanceMacList)
                .where(MaintenanceMacList.maintenance_id == maintenance_id)
                .values(detection_status=ClientDetectionStatus.NOT_CHECKED)
            )
            await session.execute(reset_stmt)

            # Read latest mac_table records
            mac_repo = get_typed_repo("get_mac_table", session)
            mac_records = await mac_repo.get_latest_per_device(
                maintenance_id,
            )
            found_macs = {r.mac_address.upper() for r in mac_records}

            # Read latest nms_ping records
            ping_repo = get_typed_repo("nms_ping", session)
            ping_records = await ping_repo.get_latest_per_device(
                maintenance_id,
            )
            ping_map = {r.target: r.is_reachable for r in ping_records}

            # Determine detection status
            ids_by_status: dict[ClientDetectionStatus, list[int]] = {}
            for client in clients:
                mac_upper = client.mac_address.upper()
                ip = client.ip_address

                ping_ok = ping_map.get(ip) if ip else None
                in_mac_table = mac_upper in found_macs

                if in_mac_table and ping_ok:
                    status = ClientDetectionStatus.DETECTED
                    results["detected"] += 1
                else:
                    status = ClientDetectionStatus.NOT_DETECTED
                    results["not_detected"] += 1

                ids_by_status.setdefault(status, []).append(client.id)

            # 一種狀態一批寫入，不是一個 Client 一句 UPDATE
            for status, ids in ids_by_status.items():
                for start in range(0, len(ids), 500):
                    await session.execute(
                        update(MaintenanceMacList)
                        .where(MaintenanceMacList.id.in_(ids[start:start + 500]))
                        .values(detection_status=status)
                    )

            await session.commit()

        logger.info(
            "Client detection done for %s: %d detected, %d not_detected",
            maintenance_id,
            results["detected"],
            results["not_detected"],
        )
        return results

    # ── Helpers ───────────────────────────────────────────────────

    async def _load_client_list(
        self,
        maintenance_id: str,
        session: AsyncSession,
    ) -> list[MaintenanceMacList]:
        """載入完整的 Client 清單（包含 IP、MAC、tenant_group）。"""
        stmt = select(MaintenanceMacList).where(
            MaintenanceMacList.maintenance_id == maintenance_id
        )
        result = await session.execute(stmt)
        clients = result.scalars().all()

        logger.info(
            "Loaded client list for %s: %d clients",
            maintenance_id, len(clients),
        )
        return list(clients)

    async def _write_snapshot_marker(
        self,
        session: AsyncSession,
        maintenance_id: str,
        collected_at: datetime,
        mark: str = "__MARKER__",
    ) -> None:
        """寫入時間點標記。

        __MARKER__：Checkpoint 列表的時間點；
        SNAPSHOT_MARK：一次撈取留下了一份完整快照（Client 頁的一欄）。
        """
        marker = ClientRecord(
            maintenance_id=maintenance_id,
            collected_at=collected_at,
            mac_address=mark,
            ip_address=None,
            switch_hostname="__SYSTEM__",
            interface_name=None,
            vlan_id=None,
            speed=None,
            duplex=None,
            link_status=None,
            ping_reachable=None,
            acl_rules_applied=None,
        )
        session.add(marker)
        await session.flush()

    async def _phase4_save(
        self,
        session: AsyncSession,
        records: list[ClientRecord],
    ) -> None:
        """批量寫入 ClientRecord 到 client_records 表。"""
        for record in records:
            session.add(record)
        await session.flush()

    async def _cleanup_old_records(
        self,
        session: AsyncSession,
        maintenance_id: str,
        retention_days: int = 30,
    ) -> int:
        """清理超過保留期限的舊 ClientRecord。

        每個 Client 的第一份快照永遠留著：它是比對的基準。清單常常在維修前
        好幾天就建好，基準被清掉的話，比對會悄悄變成「跟比較晚的那一份比」。
        """
        from sqlalchemy import delete, func

        cutoff_time = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
            days=retention_days,
        )
        old = (
            ClientRecord.maintenance_id == maintenance_id,
            ClientRecord.collected_at < cutoff_time,
        )
        old_rows = (
            await session.execute(
                select(
                    ClientRecord.id, ClientRecord.client_id,
                    ClientRecord.collected_at, ClientRecord.mac_address,
                ).where(*old)
            )
        ).all()
        if not old_rows:
            return 0

        snapshot_times = select(ClientRecord.collected_at).where(
            ClientRecord.maintenance_id == maintenance_id,
            ClientRecord.mac_address == SNAPSHOT_MARK,
        )
        first_of = dict(
            (
                await session.execute(
                    select(ClientRecord.client_id, func.min(ClientRecord.collected_at))
                    .where(
                        ClientRecord.maintenance_id == maintenance_id,
                        ClientRecord.client_id.isnot(None),
                        ClientRecord.collected_at.in_(snapshot_times),
                    )
                    .group_by(ClientRecord.client_id)
                )
            ).all()
        )
        baseline_times = set(first_of.values())
        keep = [
            record_id
            for record_id, client_id, collected_at, mac in old_rows
            if (client_id is not None and first_of.get(client_id) == collected_at)
            # 那幾份快照的標記也留著，畫面才知道那是一次快照
            or (mac == SNAPSHOT_MARK and collected_at in baseline_times)
        ]
        if len(keep) == len(old_rows):
            return 0

        stmt = delete(ClientRecord).where(*old)
        if keep:
            stmt = stmt.where(ClientRecord.id.notin_(keep))
        result = await session.execute(stmt)
        await session.commit()

        return result.rowcount or 0


# ── Singleton ────────────────────────────────────────────────────

_client_collection_service: ClientCollectionService | None = None


def get_client_collection_service() -> ClientCollectionService:
    """Get or create ClientCollectionService instance."""
    global _client_collection_service
    if _client_collection_service is None:
        _client_collection_service = ClientCollectionService()
    return _client_collection_service
