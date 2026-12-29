"""
Case Service.

每個 Client 一筆 Case：存驗收判定用的 change_flags、目前的 Ping 結果與備註。
（舊的案件流程 — 指派、結案、自動重開 — 已隨案件頁移除。）
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, select, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import CaseStatus, UserRole
from app.db.models import (
    Case, CaseNote, ClientRecord, MaintenanceMacList, User,
)
from app.services.system_log import write_log

logger = logging.getLogger(__name__)

# 這次啟動後已經把整段歷史看過一遍的專案（見 record_first_pings）
_first_pings_swept: set[str] = set()
# 一次 UPDATE 最多帶幾個 id
WRITE_CHUNK = 500
# 一個客戶端最多幾則備註；同一個人一分鐘內最多寫幾則
NOTES_PER_CASE = 200
NOTE_BURST = 20
NOTE_BURST_WINDOW = timedelta(minutes=1)

# 驗收政策：以 MAC 為準，過程中哪些變化可以接受。
# 只有「換了位置」（換介面、換交換器）不影響驗收 — 但仍要讓使用者看到；
# 其餘任何變化（Ping、VLAN、ACL、連線狀態、速率、雙工）都算不通過。
ALLOWED_CHANGES = frozenset({"interface_name", "switch_hostname"})

VERDICT_OK = "ok"        # Ping 得到，指標和基準一樣
VERDICT_MOVED = "moved"  # 同上，只是換了位置：通過，但要標出來
VERDICT_FAIL = "fail"    # 以前 Ping 得到，現在 Ping 不到
VERDICT_PENDING = "pending"  # 要人看一下：指標和基準不一樣，或從來沒有 Ping 通過

# 位置那一類的事（換位置、消失、不在這批設備底下）只標出來，不參與判定
_LOCATION_FLAGS = frozenset({*ALLOWED_CHANGES, "missing", "outside"})
# 「這次沒撈到」裡不算數的：MAC 表沒撈到是位置的事
_UNREAD_LOCATION = frozenset({*ALLOWED_CHANGES, "mac"})


# 不是壞事、但要人看一下的原因：位置可疑；基準沒有值、現在有了；
# 系統知道這次有指標沒撈到（沒得比）
_UNSURE_REASONS = frozenset({"suspect", "gained", "not_collected"})


def fail_reasons(flags: dict[str, Any] | None, ping: bool | None) -> set[str]:
    """這個 MAC 現在為什麼不算通過（空的就是通過）。

    "ping" = 現在 Ping 不到；其餘是和基準不一樣（或後來沒有值）的指標。
    位置不算。負責人按過「通過」的那幾個原因（flags["_accepted"]["allow"]）不算。
    """
    flags = flags or {}
    reasons = {
        attr for attr, on in flags.items()
        if on and not attr.startswith("_") and attr not in _LOCATION_FLAGS
        and attr != "ping_reachable"   # Ping 看現在的結果，不看存下來的
    }
    # Ping 和基準比：沒有結果、或和基準不一樣都算（基準時就不通、現在也不通不算）。
    # 舊資料沒有記基準的 Ping：照舊，現在 Ping 不到就算
    picked = isinstance(flags.get("_accepted"), dict) and flags["_accepted"].get("snapshot")
    if "_base_ping" in flags:
        # 人選的那張快照沒有 Ping 結果（例如沒有 IP）、現在也沒有：一樣，不算
        same = ping == flags["_base_ping"] and (ping is not None or picked)
        if not same:
            reasons.add("ping")
    elif ping is not True:
        reasons.add("ping")
    # 系統知道這次沒撈到的指標：沒得比
    if set(flags.get("_not_collected") or []) - _UNREAD_LOCATION:
        reasons.add("not_collected")
    if flags.get("_gained"):
        reasons.add("gained")
    accepted = flags.get("_accepted")
    if isinstance(accepted, dict):
        reasons -= set(accepted.get("allow") or [])
    return reasons


def change_verdict(flags: dict[str, Any] | None, ping: bool | None = None) -> str:
    """一個 MAC 的驗收結果。

    和基準快照比（位置不算）：
    - Ping 和基準一樣、指標也一樣 → 通過（換了位置另外標）。基準時就不通、現在
      也不通，一樣是通過。
    - 變壞了 → 不通過：指標和基準不一樣、基準有值現在撈到的是沒有、
      基準時 Ping 通現在不通。
    - 從沒有到有，不是壞事 → 待確認（要人重選基準）：基準沒有值的指標現在有了、
      基準時 Ping 不通現在通了、還沒有基準的 Ping（例如沒有 IP）。
    - 沒得比 → 待確認：系統知道這次有指標沒撈到（原因寫哪些）、只在
      Port-Channel 上看得到。
    """
    flags = flags or {}
    reasons = fail_reasons(flags, ping)
    if "ping" in reasons:
        # 基準時通、現在不通（或沒有結果）是不通過；基準時不通現在通了、或還沒有基準，要人看
        return VERDICT_FAIL if flags.get("_ever_ok") else VERDICT_PENDING
    if reasons - _UNSURE_REASONS:
        return VERDICT_FAIL
    if reasons:
        return VERDICT_PENDING
    moved = any((flags or {}).get(attr) for attr in ALLOWED_CHANGES)
    return VERDICT_MOVED if moved else VERDICT_OK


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

# 維修前看得到的 Client 現在整個不見了：不通過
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


def wrote(note: CaseNote, user_id: int | None, display_name: str) -> bool:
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

        # 備註沒有上限的話，一個人（或一支寫壞的程式）就能把資料庫塞滿
        total = await session.scalar(
            select(func.count()).select_from(CaseNote).where(CaseNote.case_id == case_id)
        )
        if (total or 0) >= NOTES_PER_CASE:
            return {"error": f"這個客戶端的備註已經有 {NOTES_PER_CASE} 則，請先刪掉舊的"}
        # 訪客沒有帳號：同一個名字算同一個人
        who = (
            CaseNote.author_id == author_id if author_id is not None
            else and_(CaseNote.author_id.is_(None), CaseNote.author == author)
        )
        since = datetime.now(timezone.utc).replace(tzinfo=None) - NOTE_BURST_WINDOW
        recent = await session.scalar(
            select(func.count()).select_from(CaseNote).where(
                who, CaseNote.created_at >= since,
            )
        )
        if (recent or 0) >= NOTE_BURST:
            return {"error": "備註寫得太頻繁了，請等一分鐘再寫"}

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
        """這個專案、這個案件底下的這則備註；不屬於這個專案的當作不存在。"""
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
        moderator: bool = False,
        previous: str | None = None,
    ) -> dict[str, Any] | None:
        """修改備註：原作者，或 moderator（root、這個專案的負責人）。

        previous 是開始改的時候看到的內容：兩個人同時改同一則，後送的那個
        不會把前一個蓋掉，而是回 conflict。
        """
        note = await self._note_in(session, maintenance_id, case_id, note_id)
        if not note:
            return None

        if not moderator and not wrote(note, user_id, user_display_name):
            return {"error": "只有原作者、root 或這個專案的負責人 可以修改"}

        # 比對和寫入是同一句，中間插不進別人的修改
        unchanged = CaseNote.content == previous if previous is not None else True
        changed = await session.execute(
            update(CaseNote)
            .where(CaseNote.id == note.id, unchanged)
            .values(content=content.strip())
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        if not changed.rowcount:
            return {"conflict": True}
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
        moderator: bool = False,
    ) -> dict[str, Any] | None:
        """刪除備註：原作者，或 moderator（root、這個專案的負責人）。"""
        note = await self._note_in(session, maintenance_id, case_id, note_id)
        if not note:
            return None

        if not moderator and not wrote(note, user_id, user_display_name):
            return {"error": "只有原作者、root 或這個專案的負責人 可以刪除"}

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

        changed: dict[tuple[bool | None, datetime | None], list[int]] = {}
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
            changed.setdefault((ping_reachable, new_since), []).append(client_id)

        # 一台交換器斷掉時幾千個客戶端同時變：結果一樣的一次寫完，不要一個一個寫
        for (ping_reachable, new_since), client_ids in changed.items():
            for start in range(0, len(client_ids), WRITE_CHUNK):
                await session.execute(
                    update(Case)
                    .where(
                        Case.maintenance_id == maintenance_id,
                        Case.client_id.in_(client_ids[start:start + WRITE_CHUNK]),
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
        專案，現在的結果可能已經是維修後的。回傳這次新記下的個數。

        基準記成「不通」的就是不通：之後通了算和基準不一樣，由人換一張基準。
        """
        # 從來沒有 Ping 結果的（例如沒有 IP）不用每分鐘都翻它的整段歷史：
        # 程式啟動後第一次全部看一遍（升級前留下的舊紀錄），之後只看現在有結果的
        known = (
            [Case.last_ping_reachable.isnot(None)]
            if maintenance_id in _first_pings_swept else []
        )
        _first_pings_swept.add(maintenance_id)
        without_baseline = [
            client_id
            for (client_id,) in (
                await session.execute(
                    select(Case.client_id).where(
                        Case.maintenance_id == maintenance_id,
                        Case.first_ping_reachable.is_(None),
                        *known,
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
        for value in (True, False):
            client_ids = [client_id for client_id, first in first_pings if bool(first) is value]
            for start in range(0, len(client_ids), WRITE_CHUNK):
                await session.execute(
                    update(Case)
                    .where(
                        Case.maintenance_id == maintenance_id,
                        Case.client_id.in_(client_ids[start:start + WRITE_CHUNK]),
                        Case.first_ping_reachable.is_(None),
                    )
                    .values(first_ping_reachable=value)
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
        from app.services import client_accept
        from app.services.client_timeline import INDICATORS, Analysis, analyze_all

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
        accepted = await client_accept.load(session, maintenance_id)
        # 基準的 Ping：選過基準快照的用那張的，否則是系統記下的第一次結果
        bases = {r[1]: client_accept.base_ping(r[4], accepted.get(r[1])) for r in rows}
        if full:
            pings = {r[1]: r[2] for r in rows}
            baselines = {
                r[1]: client_accept.effective_baseline(r[5], accepted.get(r[1])) for r in rows
            }
            since = {
                client_id: at for client_id, a in accepted.items()
                if (at := client_accept.since(a)) is not None
            }
            analyses = await analyze_all(
                session, maintenance_id, pings, bases, baselines, since,
            )
            for case_id, client_id, ping, old, _, baseline in rows:
                first = bases[client_id]
                picked = client_accept.chosen(accepted.get(client_id))
                analysis = analyses.get(client_id) or Analysis(
                    ping_fail=ping is False and first is not False,
                    ping_was_down=ping is False and first is False,
                    ping_unknown=ping is None and first is True,
                )
                flags = analysis.flags()
                flags["_ever_ok"] = first is True
                flags["_base_ping"] = first
                if client_id in accepted:
                    a = accepted[client_id]
                    flags["_accepted"] = {
                        "by": a["by"], "at": a["at"], "allow": a["allow"],
                        "snapshot": a["snapshot"],
                    }
                values: dict[str, Any] = {}
                if first is None and not picked:
                    # 還沒有 Ping 結果：基準還沒定，跟著最新的值走；第一次有結果時才定下來
                    for attr in INDICATORS:
                        flags[attr] = False
                    flags["_lost"] = []
                    flags["_gained"] = []
                    flags["_blank"] = []
                    if analysis.suspect:
                        # 位置可疑：這次的值不能當基準，之前記到的可疑基準也清掉
                        if client_accept.tainted(baseline):
                            values["baseline"] = {}
                    elif analysis.current != (baseline or {}):
                        values["baseline"] = dict(analysis.current)
                if flags != old:
                    values["change_flags"] = flags
                fixed = first is not None or picked
                if fixed and analysis.learned:
                    # 只補還沒記過的指標，記過的不覆蓋
                    dropped = not picked and client_accept.tainted(baseline)
                    kept = {} if dropped else (baseline or {})
                    values["baseline"] = {**analysis.learned, **kept}
                elif fixed and not picked and client_accept.tainted(baseline):
                    values["baseline"] = {}
                if values:
                    await session.execute(
                        update(Case).where(Case.id == case_id).values(**values)
                    )
                    updated += 1
        else:
            for case_id, client_id, ping, old, _, _ in rows:
                first = bases[client_id]
                flags = dict(old or {})
                flags["ping_reachable"] = ping is False and first is not False
                flags["_ping_was_down"] = ping is False and first is False
                flags["_ping_unknown"] = ping is None and first is True
                flags["_ever_ok"] = first is True
                flags["_base_ping"] = first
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
        # 沒有 IP、只在 Port-Channel / 上層看得到的自動略過；原因不在了自動取消。人略過的不動
        from app.services.client_timeline import sync_ignores

        added, lifted = await sync_ignores(session, maintenance_id)
        if added or lifted:
            await session.commit()
            parts = []
            if added:
                parts.append(f"{added} 個客戶端沒有 IP 或只在 Port-Channel / 上層看得到，自動略過")
            if lifted:
                parts.append(f"{lifted} 個系統略過的客戶端原因不在了，自動取消略過")
            try:
                from app.services.system_log import write_log

                await write_log(
                    level="INFO", source="scheduler", module="clients",
                    summary="；".join(parts), maintenance_id=maintenance_id,
                )
            except Exception:
                logger.exception("could not log the automatic ignores")
        return updated
