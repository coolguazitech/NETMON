"""客戶端的人工通過：負責人看過之後接受「現在這個樣子」。

接受的是當下的狀態，不是從此不管：
- 當下各指標的值成為新的基準，之後再變一樣算不通過。
- 當下成立的其他原因（Ping 不通、沒有設備看到它…）記在 allow 裡，之後不再因為這些原因不通過。

存在 Judgement（每個專案、每個客戶端一筆），不寫回 Case：背景的比對一直在改寫
Case，兩邊同時寫會互相蓋掉。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Case, Judgement

KIND = "client_accept"


async def load(session: AsyncSession, maintenance_id: str) -> dict[int, dict[str, Any]]:
    """client_id → {"allow": [...], "values": {...}, "by": ..., "at": ...}"""
    rows = (
        await session.execute(
            select(Judgement).where(
                Judgement.maintenance_id == maintenance_id, Judgement.kind == KIND,
            )
        )
    ).scalars().all()
    found: dict[int, dict[str, Any]] = {}
    for row in rows:
        data = row.input if isinstance(row.input, dict) else {}
        found[int(row.input_hash)] = {
            "allow": list(data.get("allow") or []),
            "values": dict(data.get("values") or {}),
            "by": row.decided_by or "",
            "at": row.created_at.isoformat(timespec="seconds") if row.created_at else None,
        }
    return found


def tainted(baseline: dict[str, Any] | None) -> bool:
    """這份基準是在「位置可疑」的快照上記下的：介面是 Port-Channel。

    那時的速率、VLAN 是 Port-Channel 的，之後正確位置的快照跟它比反而每次都不一樣。
    """
    from app.core.interfaces import is_port_channel, normalize_interface_name

    entry = (baseline or {}).get("interface_name")
    value = entry.get("value") if isinstance(entry, dict) else None
    return bool(value) and is_port_channel(normalize_interface_name(str(value)))


def effective_baseline(
    baseline: dict[str, Any] | None, accepted: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """比對用的基準：人工通過時的值蓋過原本的（當時沒有值的指標維持原本的基準）。

    系統自己記下的基準如果是在 Port-Channel 上記的就不採用（見 `tainted`）；
    人工通過的不受限 — 那是使用者看過、確認它就是接在那裡。
    """
    if tainted(baseline):
        baseline = None
    if not accepted:
        return baseline
    values = {
        attr: entry for attr, entry in accepted["values"].items()
        if isinstance(entry, dict) and entry.get("value") is not None
    }
    return {**(baseline or {}), **values}


async def accept(
    session: AsyncSession, maintenance_id: str, client_ids: list[int], username: str | None,
) -> int:
    """把這幾個客戶端現在的樣子記成通過。已經通過的不動。回傳新記下的個數。"""
    from app.services.case_service import CaseService, fail_reasons
    from app.services.client_timeline import INDICATORS, analyze_all

    wanted = set(client_ids)
    cases = (
        await session.execute(
            select(Case).where(Case.maintenance_id == maintenance_id)
        )
    ).scalars().all()
    known = await load(session, maintenance_id)
    analyses = await analyze_all(
        session, maintenance_id,
        {c.client_id: c.last_ping_reachable for c in cases},
        {c.client_id: c.first_ping_reachable for c in cases},
        {c.client_id: effective_baseline(c.baseline, known.get(c.client_id)) for c in cases},
    )
    added = 0
    for case in cases:
        if case.client_id not in wanted:
            continue
        analysis = analyses.get(case.client_id)
        flags = analysis.flags() if analysis else dict(case.change_flags or {})
        allowed = set((known.get(case.client_id) or {}).get("allow", []))
        reasons = fail_reasons(flags, case.last_ping_reachable) - allowed
        if not reasons:
            continue  # 本來就通過，或另一個人剛剛已經按過
        current = analysis.current if analysis else {}
        # 現在有值的指標：把值記成新基準就好；沒有值的沒得記，只能記成「這個原因不算」
        rebased = {a for a in INDICATORS if a in current}
        allow = sorted({*reasons - rebased, *allowed})
        await session.execute(
            delete(Judgement).where(
                Judgement.maintenance_id == maintenance_id, Judgement.kind == KIND,
                Judgement.input_hash == str(case.client_id),
            )
        )
        session.add(Judgement(
            maintenance_id=maintenance_id, kind=KIND, input_hash=str(case.client_id),
            input={"allow": allow, "values": current},
            verdict="pass", source="human", decided_by=username,
        ))
        added += 1
    try:
        await session.commit()
    except IntegrityError:
        # 兩個人同時按了同一個：另一邊已經記下，這邊不用再記
        await session.rollback()
        added = 0
    await CaseService().update_change_flags(maintenance_id, session, full=True)
    return added


async def restore(session: AsyncSession, maintenance_id: str, client_ids: list[int]) -> int:
    """取消人工通過，回到系統自己的判定。回傳取消的個數。"""
    from app.services.case_service import CaseService

    result = await session.execute(
        delete(Judgement).where(
            Judgement.maintenance_id == maintenance_id, Judgement.kind == KIND,
            Judgement.input_hash.in_([str(i) for i in set(client_ids)]),
        )
    )
    await session.commit()
    removed = result.rowcount or 0
    if removed:
        await CaseService().update_change_flags(maintenance_id, session, full=True)
    return removed
