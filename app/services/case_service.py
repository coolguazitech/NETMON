"""
Case Service.

每個 Client 一筆 Case：存驗收判定用的 change_flags、目前的 Ping 結果與備註。
（舊的案件流程 — 指派、結案、自動重開 — 已隨案件頁移除。）
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import CaseStatus, UserRole
from app.db.models import (
    Case, CaseNote, ClientRecord, MaintenanceMacList, User,
)
from app.services.system_log import write_log

logger = logging.getLogger(__name__)

# 驗收政策：以 MAC 為準，歲修過程中哪些變化可以接受。
# 只有「換了位置」（換介面、換交換器）不影響驗收 — 但仍要讓使用者看到；
# 其餘任何變化（Ping、VLAN、ACL、連線狀態、速率、雙工）都算不通過。
ALLOWED_CHANGES = frozenset({"interface_name", "switch_hostname"})

VERDICT_OK = "ok"        # 沒有任何變化
VERDICT_MOVED = "moved"  # 只換了位置：通過，但要提示
VERDICT_FAIL = "fail"    # 有不允許的變化
VERDICT_PENDING = "pending"  # 這次沒看到，還不能判：等下一次撈取


def change_verdict(flags: dict[str, Any] | None) -> str:
    """一個 MAC 算不算通過驗收。

    flags 由 client_timeline.analyze 算出：Ping 不通（第一次通、現在不通）、消失
    （連續兩次沒看到）、指標和第一次不一樣、或最新一次突然沒資料都算不通過，
    只有「換了位置」例外。
    底線開頭的是補充資訊，不參與判定。
    """
    changed = {
        attr for attr, on in (flags or {}).items()
        if on and not attr.startswith("_")
    }
    if changed - ALLOWED_CHANGES:
        return VERDICT_FAIL
    if (flags or {}).get("_unseen") or (flags or {}).get("_not_collected"):
        return VERDICT_PENDING
    # 本來 Ping 得到，現在沒有 Ping 結果：不知道通不通，不能算通過
    if (flags or {}).get("_ping_unknown"):
        return VERDICT_PENDING
    # 同時出現在好幾個介面、認不出接在哪：速率、雙工、ACL 都沒核對到，不能算通過
    if (flags or {}).get("_uncertain"):
        return VERDICT_PENDING
    return VERDICT_MOVED if changed else VERDICT_OK


def _was_seen(record: Any) -> bool:
    """這筆紀錄當時有沒有任何設備看到這個 MAC。"""
    data = record.parsed_data if isinstance(record.parsed_data, dict) else None
    if data and data.get("location"):
        return data["location"] != "missing"
    return record.switch_hostname is not None


def is_missing(records: list[Any]) -> bool:
    """以前看得到、現在沒有任何設備看到它。

    只認有明確記下「這次沒看到」的紀錄；舊版留下的空白紀錄不算。
    """
    if not records:
        return False
    data = records[-1].parsed_data
    gone = isinstance(data, dict) and data.get("location") == "missing"
    return gone and any(_was_seen(r) for r in records[:-1])

# 歲修前看得到的 Client 現在整個不見了：不通過
MISSING_FLAG = "missing"

def _speed_mbps(value: Any) -> int | None:
    """"1G" / "1000M" / "1000" / "a-1000" → Mbps；看不懂（如 "auto"）回 None。"""
    m = re.search(r"(\d+(?:\.\d+)?)\s*([gGmM]?)", str(value))
    if not m:
        return None
    number = float(m.group(1))
    return int(number * 1000) if m.group(2).lower() == "g" else int(number)


def _same(attr: str | None, a: Any, b: Any) -> bool:
    if attr == "speed":
        x, y = _speed_mbps(a), _speed_mbps(b)
        if x is not None and y is not None:
            return x == y
    return str(a).strip().lower() == str(b).strip().lower()


def _wrote(note: CaseNote, user_id: int | None, display_name: str) -> bool:
    """是不是這則備註的作者。有記使用者 id 的以 id 為準，名稱一樣不算。"""
    if note.author_id is not None:
        return user_id is not None and note.author_id == user_id
    return bool(display_name) and note.author == display_name


class CaseService:
    """案件管理服務。"""

    async def sync_cases(
        self,
        maintenance_id: str,
        session: AsyncSession,
    ) -> dict[str, int]:
        """
        同步案件與 MaintenanceMacList。

        為每個 MAC 建立缺失的 Case 列；
        預設指派人來自 default_assignee，若無則使用第一個 ROOT 使用者。

        Returns:
            {"created": N, "total": M}
        """
        # 取得所有 Client
        client_stmt = select(MaintenanceMacList).where(
            MaintenanceMacList.maintenance_id == maintenance_id,
        )
        client_result = await session.execute(client_stmt)
        client_list = client_result.scalars().all()

        # 取得現有 Case 的 client_id 集合
        case_stmt = select(Case.client_id).where(
            Case.maintenance_id == maintenance_id,
        )
        case_result = await session.execute(case_stmt)
        existing_client_ids = {row[0] for row in case_result.fetchall()}

        # 取得預設 ROOT 使用者
        root_stmt = select(User.display_name).where(
            User.role == UserRole.ROOT,
            User.is_active == True,  # noqa: E712
        ).limit(1)
        root_result = await session.execute(root_stmt)
        default_root = root_result.scalar()

        created = 0
        for client in client_list:
            if client.id in existing_client_ids:
                continue

            assignee = client.default_assignee or default_root
            status = CaseStatus.ASSIGNED if assignee else CaseStatus.UNASSIGNED

            case = Case(
                maintenance_id=maintenance_id,
                client_id=client.id,
                mac_address=client.mac_address.upper(),
                status=status,
                assignee=assignee,
                change_flags={},
            )
            session.add(case)
            created += 1

        if created > 0:
            await session.commit()
            logger.info(
                "同步案件: 新增 %d 筆 maintenance_id=%s",
                created, maintenance_id,
            )
            await write_log(
                level="INFO",
                source="scheduler",
                summary=f"自動同步案件: 新增 {created} 筆",
                module="case_sync",
                maintenance_id=maintenance_id,
            )

        return {"created": created, "total": len(client_list)}

    async def add_note(
        self,
        case_id: int,
        maintenance_id: str,
        author: str,
        user_role: str,
        content: str,
        session: AsyncSession,
        author_id: int | None = None,
    ) -> dict[str, Any] | None:
        """新增筆記（任何登入使用者皆可新增，作為討論區）。"""
        stmt = select(Case).where(
            Case.id == case_id,
            Case.maintenance_id == maintenance_id,
        )
        result = await session.execute(stmt)
        case = result.scalar_one_or_none()

        if not case:
            return None

        note = CaseNote(
            case_id=case_id,
            author=author,
            author_id=author_id,
            content=content.strip(),
        )
        session.add(note)
        await session.commit()
        await session.refresh(note)

        return {
            "id": note.id,
            "author": note.author,
            "content": note.content,
            "created_at": note.created_at.isoformat() if note.created_at else None,
        }

    @staticmethod
    async def _note_in(
        session: AsyncSession, maintenance_id: str | None, case_id: int, note_id: int,
    ) -> CaseNote | None:
        """這場歲修、這個案件底下的這則備註；不屬於這場歲修的當作不存在。"""
        stmt = select(CaseNote).join(Case, Case.id == CaseNote.case_id).where(
            CaseNote.id == note_id, CaseNote.case_id == case_id,
        )
        if maintenance_id is not None:
            stmt = stmt.where(Case.maintenance_id == maintenance_id)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def update_note(
        self,
        note_id: int,
        case_id: int,
        user_display_name: str,
        user_role: str,
        content: str,
        session: AsyncSession,
        maintenance_id: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any] | None:
        """修改筆記（只有原作者可修改）。"""
        note = await self._note_in(session, maintenance_id, case_id, note_id)
        if not note:
            return None

        if not _wrote(note, user_id, user_display_name):
            return {"error": "只有原作者可以修改筆記"}

        note.content = content.strip()
        await session.commit()
        await session.refresh(note)

        return {
            "id": note.id,
            "author": note.author,
            "content": note.content,
            "created_at": note.created_at.isoformat() if note.created_at else None,
        }

    async def delete_note(
        self,
        note_id: int,
        case_id: int,
        user_display_name: str,
        user_role: str,
        session: AsyncSession,
        maintenance_id: str | None = None,
        user_id: int | None = None,
    ) -> dict[str, Any] | None:
        """刪除筆記（只有原作者可刪除）。"""
        note = await self._note_in(session, maintenance_id, case_id, note_id)
        if not note:
            return None

        if not _wrote(note, user_id, user_display_name):
            return {"error": "只有原作者可以刪除筆記"}

        await session.delete(note)
        await session.commit()

        return {"deleted": True}

    async def update_ping_status(
        self,
        maintenance_id: str,
        session: AsyncSession,
    ) -> None:
        """
        從最新 ClientRecord 更新所有 Case 的 last_ping_reachable 和 ping_reachable_since。

        - ping_reachable_since: 紀錄 ping 首次轉為可達的時間，用於 anti-flapping。
          - 不可達 → 可達：設為 now()
          - 可達 → 可達：保持原值不變
          - 可達 → 不可達：清除為 NULL
        """
        now = datetime.now(timezone.utc)

        # 每個 client_id 最新的一筆（編號最大的那筆；不必把整段歷史排序一遍）
        newest = (
            select(func.max(ClientRecord.id))
            .where(
                ClientRecord.maintenance_id == maintenance_id,
                ClientRecord.client_id.isnot(None),
            )
            .group_by(ClientRecord.client_id)
        )
        latest_stmt = select(
            ClientRecord.client_id, ClientRecord.ping_reachable,
        ).where(ClientRecord.id.in_(newest))
        result = await session.execute(latest_stmt)
        latest_pings = result.fetchall()

        # 取得現有 Case 的 ping 狀態
        case_stmt = select(
            Case.client_id, Case.last_ping_reachable, Case.ping_reachable_since,
        ).where(Case.maintenance_id == maintenance_id)
        case_result = await session.execute(case_stmt)
        case_states = {
            row[0]: (row[1], row[2])
            for row in case_result.fetchall()
        }

        for client_id, ping_reachable in latest_pings:
            old_reachable, old_since = case_states.get(client_id, (None, None))
            # 這次沒有 Ping 結果（Ping 服務漏回、暫時沒 IP）不能把「不通」洗掉
            if ping_reachable is None and old_reachable is False:
                ping_reachable = False

            # 計算 ping_reachable_since
            if ping_reachable is True:
                if old_reachable is True and old_since is not None:
                    # 持續可達：保持原始時間
                    new_since = old_since
                else:
                    # 新轉為可達：記錄起始時間
                    new_since = now
            else:
                # 不可達或未知：清除計時器
                new_since = None

            if client_id in case_states and (ping_reachable, new_since) == (old_reachable, old_since):
                continue  # 沒變就不寫：兩萬個客戶端每分鐘各寫一次沒有意義
            await session.execute(
                update(Case)
                .where(
                    Case.maintenance_id == maintenance_id,
                    Case.client_id == client_id,
                )
                .values(
                    last_ping_reachable=ping_reachable,
                    ping_reachable_since=new_since,
                )
            )

        await session.commit()

    async def record_first_pings(
        self,
        maintenance_id: str,
        session: AsyncSession,
    ) -> int:
        """記下每個 Client 第一次的 Ping 結果（驗收的基準）。

        用最早一筆有 Ping 結果的紀錄，不是「現在」的結果 — 升級前就在跑的
        歲修，現在的結果可能已經是歲修後的。回傳這次新記下的個數。

        基準記成「不通」的，之後只要看過它通一次就改成「通」：第一次剛好掉一個
        封包，不能讓它從此不管怎麼斷都算「本來就不通」。
        """
        await session.execute(
            update(Case)
            .where(
                Case.maintenance_id == maintenance_id,
                Case.first_ping_reachable.is_(False),
                Case.last_ping_reachable.is_(True),
            )
            .values(first_ping_reachable=True)
        )
        await session.commit()
        without_baseline = [
            client_id
            for (client_id,) in (
                await session.execute(
                    select(Case.client_id).where(
                        Case.maintenance_id == maintenance_id,
                        Case.first_ping_reachable.is_(None),
                    )
                )
            ).all()
        ]
        if not without_baseline:
            return 0
        earliest = (
            select(
                ClientRecord.client_id,
                ClientRecord.ping_reachable,
                func.row_number().over(
                    partition_by=ClientRecord.client_id,
                    order_by=(ClientRecord.collected_at, ClientRecord.id),
                ).label("rn"),
            )
            .where(
                ClientRecord.maintenance_id == maintenance_id,
                ClientRecord.client_id.in_(without_baseline),
                ClientRecord.ping_reachable.isnot(None),
            )
            .subquery()
        )
        first_pings = (
            await session.execute(
                select(earliest.c.client_id, earliest.c.ping_reachable)
                .where(earliest.c.rn == 1)
            )
        ).all()
        for client_id, first in first_pings:
            await session.execute(
                update(Case)
                .where(
                    Case.maintenance_id == maintenance_id,
                    Case.client_id == client_id,
                    Case.first_ping_reachable.is_(None),
                )
                .values(first_ping_reachable=first)
            )
        await session.commit()
        return len(first_pings)

    async def update_change_flags(
        self,
        maintenance_id: str,
        session: AsyncSession,
        full: bool = True,
    ) -> int:
        """
        更新所有 Case 的 change_flags（驗收判定與 Client 頁排序用）。

        full=True（一次撈取剛結束）：重新比對每個 Client 的所有快照。
        full=False（兩次撈取之間）：快照沒變，只更新 Ping 通不通。
        """
        from app.services.client_timeline import Analysis, analyze_all

        rows = (
            await session.execute(
                select(
                    Case.id, Case.client_id, Case.last_ping_reachable,
                    Case.change_flags, Case.first_ping_reachable, Case.baseline,
                ).where(Case.maintenance_id == maintenance_id)
            )
        ).all()
        if not rows:
            return 0

        updated = 0
        if full:
            pings = {r[1]: r[2] for r in rows}
            firsts = {r[1]: r[4] for r in rows}
            baselines = {r[1]: r[5] for r in rows}
            analyses = await analyze_all(
                session, maintenance_id, pings, firsts, baselines,
            )
            for case_id, client_id, ping, old, first, baseline in rows:
                analysis = analyses.get(client_id) or Analysis(
                    ping_fail=ping is False and first is not False,
                    ping_was_down=ping is False and first is False,
                    ping_unknown=ping is None and first is True,
                )
                flags = analysis.flags()
                values: dict[str, Any] = {}
                if flags != old:
                    values["change_flags"] = flags
                if analysis.learned:
                    # 只補還沒記過的指標，記過的不覆蓋
                    values["baseline"] = {**analysis.learned, **(baseline or {})}
                if values:
                    await session.execute(
                        update(Case).where(Case.id == case_id).values(**values)
                    )
                    updated += 1
        else:
            for case_id, _, ping, old, first, _ in rows:
                flags = dict(old or {})
                flags["ping_reachable"] = ping is False and first is not False
                flags["_ping_was_down"] = ping is False and first is False
                flags["_ping_unknown"] = ping is None and first is True
                if flags != old:
                    await session.execute(
                        update(Case).where(Case.id == case_id).values(change_flags=flags)
                    )
                    updated += 1

        await session.commit()
        if updated:
            logger.info(
                "Updated change_flags for %d cases in %s", updated, maintenance_id,
            )
        return updated
