"""客戶端的基準快照：負責人從歷史快照裡選一張，之後就拿它和現在比。

系統自己會先抓一版（每個指標第一次看到的值、第一次的 Ping 結果）。負責人覺得
那一版不對（例如當時 ACL 還沒撈到、當時 Ping 剛好不通），就選另一張快照當基準：
那張快照的各指標和 Ping 成為新的基準，之後還可以再改。選「現在這張」就等於
「現在這個樣子是對的」。

選了哪一張存在 Judgement（每個專案、每個客戶端一筆）；那張快照的值同時寫進
Case.baseline（之後才第一次看到的指標會補進去）。舊版的「人工通過」也存在這裡
（沒有 snapshot 的那種），照舊的方式解讀。
"""
from __future__ import annotations

from datetime import datetime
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
            "ping": data.get("ping"),
            "snapshot": data.get("snapshot") or None,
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
    if chosen(accepted):
        # 選過基準：Case.baseline 就是那張快照的值（加上之後才第一次看到的指標）
        return baseline
    if tainted(baseline):
        baseline = None
    if not accepted:
        return baseline
    values = {
        attr: entry for attr, entry in accepted["values"].items()
        if isinstance(entry, dict) and entry.get("value") is not None
    }
    return {**(baseline or {}), **values}


def chosen(accepted: dict[str, Any] | None) -> bool:
    """這一筆是「選了一張快照當基準」（不是舊版的人工通過）。"""
    return bool(accepted and accepted.get("snapshot"))


def base_ping(first: bool | None, accepted: dict[str, Any] | None) -> bool | None:
    """基準的 Ping：選過基準的用那張快照的，否則是系統記下的第一次結果。"""
    return accepted.get("ping") if chosen(accepted) else first


def since(accepted: dict[str, Any] | None) -> datetime | None:
    """選過基準的：只拿那張快照（含）之後的來比。"""
    if not chosen(accepted):
        return None
    try:
        return datetime.fromisoformat(accepted["snapshot"])
    except (TypeError, ValueError):
        return None


async def choose(
    session: AsyncSession, maintenance_id: str, client_ids: list[int],
    username: str | None, at: datetime | None = None,
) -> tuple[int, int]:
    """把這幾個客戶端的基準換成某一張快照（at=None：最新的那張）。

    回傳（換了幾個, 那張快照裡沒有它所以沒換的幾個）。
    呼叫的人要先拿到 client_assembly 的鎖：背景的比對也會寫 Case.baseline。
    """
    from app.services.case_service import CaseService
    from app.services.client_timeline import (
        INDICATORS, _snapshots_by_client, _to_baseline, _value, snapshot_times,
    )

    ids = sorted(set(client_ids))
    times = await snapshot_times(session, maintenance_id)
    if not ids or not times:
        return 0, len(ids)
    if at is None:
        at = times[-1]
    elif at not in times:
        raise ValueError("沒有這一張快照")
    records: dict[int, Any] = {}
    for start in range(0, len(ids), 500):
        found = await _snapshots_by_client(session, maintenance_id, [at], ids[start:start + 500])
        records.update({client_id: by_time[at] for client_id, by_time in found.items()})
    cases = {
        case.client_id: case
        for start in range(0, len(ids), 500)
        for case in (
            await session.execute(
                select(Case).where(
                    Case.maintenance_id == maintenance_id,
                    Case.client_id.in_(ids[start:start + 500]),
                )
            )
        ).scalars()
    }
    changed = 0
    for client_id in ids:
        record, case = records.get(client_id), cases.get(client_id)
        if record is None or case is None:
            continue
        values = {
            attr: _to_baseline(attr, record)
            for attr in INDICATORS if _value(record, attr) is not None
        }
        await session.execute(
            delete(Judgement).where(
                Judgement.maintenance_id == maintenance_id, Judgement.kind == KIND,
                Judgement.input_hash == str(client_id),
            )
        )
        session.add(Judgement(
            maintenance_id=maintenance_id, kind=KIND, input_hash=str(client_id),
            input={
                "allow": [], "values": values, "ping": record.ping_reachable,
                "snapshot": at.isoformat(),
            },
            verdict="pass", source="human", decided_by=username,
        ))
        case.baseline = values
        changed += 1
    await session.commit()
    if changed:
        await CaseService().update_change_flags(maintenance_id, session, full=True)
    return changed, len(ids) - changed


async def restore(session: AsyncSession, maintenance_id: str, client_ids: list[int]) -> int:
    """取消選的基準（或舊版的人工通過），回到系統自己抓的那一版。回傳取消的個數。

    選過基準的 Case.baseline 是那張快照的值：清掉，系統從手上的快照重新抓。
    """
    from sqlalchemy import update

    from app.services.case_service import CaseService

    ids = sorted(set(client_ids))
    known = await load(session, maintenance_id)
    rechosen = [i for i in ids if chosen(known.get(i))]
    result = await session.execute(
        delete(Judgement).where(
            Judgement.maintenance_id == maintenance_id, Judgement.kind == KIND,
            Judgement.input_hash.in_([str(i) for i in ids]),
        )
    )
    for start in range(0, len(rechosen), 500):
        await session.execute(
            update(Case)
            .where(
                Case.maintenance_id == maintenance_id,
                Case.client_id.in_(rechosen[start:start + 500]),
            )
            .values(baseline=None)
        )
    await session.commit()
    removed = result.rowcount or 0
    if removed:
        await CaseService().update_change_flags(maintenance_id, session, full=True)
    return removed
