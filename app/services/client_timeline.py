"""
Client 快照時間軸：每次撈取留下的一份快照是一欄，逐欄比對找出要注意的地方。

嚴重程度（由高到低，畫面也照這個順序排）：
1. Ping 不通：第一次 Ping 得到、現在不通。第一次就不通的不算（不是這次維修造成的）
2. 最新一次突然沒資料：以前採集得到，最新一次沒有（含整個 Client 消失）
3. 這次沒看到：最新一次沒有任何設備看到它，但上一次還在 — 可能只是 MAC 表
   老化了，等下一次撈取再確認；連續兩次都沒看到才算消失
4. 指標有變化：只比「第一次採集到的值」和「現在的值」。中途變過、現在已經
   恢復的不算，只在時間軸上看得到
5. 正常

沒採集到（空值）不算一個值：夾在中間的空值不算變化，只是照實顯示那一次
沒有資料；只有「最新一次是空的、而以前有」才算。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import CaseStatus
from app.db.models import Case, CaseNote, CaseWatch, ClientRecord, MaintenanceMacList

# 每次快照寫一筆這個 MAC 的標記，用來列出「有哪幾次快照」
SNAPSHOT_MARK = "__SNAPSHOT__"

# 逐欄比對的指標（Ping 另外處理：它看的是通不通，不是有沒有變）
INDICATORS: tuple[str, ...] = (
    "switch_hostname", "interface_name", "vlan_id",
    "link_status", "speed", "duplex", "acl_rules_applied",
)
LABELS: dict[str, str] = {
    "switch_hostname": "交換器",
    "interface_name": "介面",
    "vlan_id": "VLAN",
    "link_status": "連線狀態",
    "speed": "速率",
    "duplex": "雙工",
    "acl_rules_applied": "ACL",
}

# 接在哪台交換器、哪個介面：施工時設備常常整台換掉，換了位置不算問題，只是讓人看得到
LOCATION = frozenset({"switch_hostname", "interface_name"})
# 匯出的欄位順序：要看的指標在前，位置放最後
EXPORT_ORDER: tuple[str, ...] = (
    *(a for a in INDICATORS if a not in LOCATION),
    *(a for a in INDICATORS if a in LOCATION),
)
# 快照裡記的「這次沒撈到」→ 受影響的指標
NOT_COLLECTED: dict[str, tuple[str, ...]] = {
    "interface": ("link_status", "speed", "duplex"),
    "acl": ("acl_rules_applied",),
}
# 設備有回應、但這個值它自己不知道（Port 沒連線時的速率、不回報雙工的介面）
_NO_VALUE = frozenset({"unknown"})

# 三種狀態：不通過、待確認、通過
STATUS_FAIL = "fail"
STATUS_OK = "ok"
STATUS_PENDING = "pending"
STATUS_ORDER = (STATUS_FAIL, STATUS_PENDING, STATUS_OK)
FILTER_IGNORED = "ignored"   # 使用者略過的：照常監控，不算在通過 / 不通過裡
FILTERS = (*STATUS_ORDER, FILTER_IGNORED)

# 格子的狀態
CELL_VALUE = "value"      # 有值，跟上一個有採集到的值一樣（或是第一個值）
# 不在這批設備底下：不通過（不是底線開頭，所以會參與驗收判定）
OUTSIDE_FLAG = "outside"
# 只在 Port-Channel 上看得到：待確認，使用者按通過之後不再問
SUSPECT_FLAG = "suspect"

CELL_CHANGED = "changed"  # 有值，跟上一個有採集到的值不一樣
CELL_NONE = "none"        # 這次沒有資料：不算變化
CELL_LOST = "lost"        # 最新一次沒有資料，但以前有：算變化
CELL_ABSENT = "absent"    # 這次快照裡還沒有這個 Client


def _value(record: Any, attr: str) -> Any:
    value = getattr(record, attr, None)
    if isinstance(value, str):
        text = value.strip().lower()
        if not text or (attr in ("speed", "duplex") and text in _NO_VALUE):
            return None
    return value


def _vlans(record: Any) -> set[str]:
    """這個介面上學到這個 MAC 的所有 VLAN（舊快照只有一個）。"""
    seen = {str(v) for v in _data(record).get("vlans") or []}
    value = _value(record, "vlan_id")
    if value is not None:
        seen.add(str(value))
    return seen


def _unchanged(attr: str, old: Any, new: Any) -> bool:
    """兩次快照的這個指標算不算一樣。

    同一個 MAC 可以同時在好幾個 VLAN 學到（電話的語音 / 資料 VLAN），哪一筆
    先老化不一定：兩次有任何一個 VLAN 相同就不算變。
    """
    from app.services.case_service import _same

    if attr == "vlan_id" and _vlans(old) & _vlans(new):
        return True
    return _same(attr, _value(old, attr), _value(new, attr))


@dataclass
class _Baseline:
    """記下來的基準值，長得像一筆快照（只有那一個指標）。"""

    parsed_data: dict[str, Any]


def _from_baseline(attr: str, entry: Any) -> Any:
    if not isinstance(entry, dict) or entry.get("value") is None:
        return None
    record = _Baseline(parsed_data={"vlans": entry.get("vlans") or []})
    setattr(record, attr, entry["value"])
    return record


def _to_baseline(attr: str, record: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"value": _value(record, attr)}
    if attr == "vlan_id":
        entry["vlans"] = sorted(_vlans(record))
    return entry


def _data(record: Any) -> dict[str, Any]:
    data = getattr(record, "parsed_data", None)
    return data if isinstance(data, dict) else {}


# 有設備的 MAC 表撈不到時，「沒看到」最多連續等幾次才算消失
MAC_WAIT_ROUNDS = 3


@dataclass
class Analysis:
    """一個 Client 所有快照比對後的結果。"""

    # 指標 → 哪幾次快照（索引）的值跟上一個有採集到的值不一樣
    changed_at: dict[str, list[int]] = field(default_factory=dict)
    # 現在的值和第一次採集到的值不一樣的指標（驗收看這個）
    differs: list[str] = field(default_factory=list)
    # 最新一次沒資料、以前有的指標
    lost: list[str] = field(default_factory=list)
    missing: bool = False      # 以前看得到，連續兩次沒有任何設備看到
    unseen: bool = False       # 以前看得到，只有最新一次沒看到：先不判
    uncertain: bool = False    # 最新一次同時出現在不只一個介面
    outside: bool = False      # 最新一次只在往上層的介面看得到：不在這批設備底下
    suspect: bool = False      # 最新一次只在 Port-Channel 上看得到：位置要人確認
    ip_changed: bool = False   # IP 和第一次不一樣（只提示）
    ip_taken_by: str | None = None  # 它的 IP 現在在 ARP 表裡是另一個 MAC
    ping_fail: bool = False    # 第一次 Ping 得到，現在不通
    ping_was_down: bool = False  # 現在不通，但第一次就不通
    ping_unknown: bool = False  # 第一次 Ping 得到，現在沒有 Ping 結果
    new: bool = False          # 專案的第一次快照裡還沒有它
    # 最新一次沒撈到、所以這次沒辦法核對的指標
    not_collected: list[str] = field(default_factory=list)
    # 基準那一張沒有值、現在有了的指標（不是壞事，但要人重選基準）
    gained: list[str] = field(default_factory=list)
    # 基準沒有值、現在也沒有的指標：和基準一樣所以不影響結果，但可能是一直沒撈到，
    # 要讓人看得到
    blank: list[str] = field(default_factory=list)
    # 這次才第一次看到值的指標（要記成基準；不進 change_flags）
    learned: dict[str, Any] = field(default_factory=dict)
    # 最新一次有值的指標和它的值（還沒定基準時、人工通過時拿來當基準；不進 change_flags）
    current: dict[str, Any] = field(default_factory=dict)

    @property
    def changed(self) -> list[str]:
        return list(self.differs)

    @property
    def flapped(self) -> list[str]:
        """中途變過、現在已經和第一次一樣的指標。"""
        return [
            a for a in INDICATORS
            if self.changed_at.get(a) and a not in self.differs and a not in self.lost
        ]

    def flags(self) -> dict[str, Any]:
        """存進 Case.change_flags 的樣子（驗收判定用）。底線開頭的是補充資訊。"""
        from app.services.case_service import MISSING_FLAG

        flags: dict[str, Any] = {
            attr: attr in self.differs or attr in self.lost
            for attr in INDICATORS
        }
        flags["ping_reachable"] = self.ping_fail
        flags[MISSING_FLAG] = self.missing
        flags["_lost"] = list(self.lost)
        flags["_gained"] = list(self.gained)
        flags["_blank"] = list(self.blank)
        flags["_uncertain"] = self.uncertain
        flags[OUTSIDE_FLAG] = self.outside
        flags[SUSPECT_FLAG] = self.suspect
        flags["_ip_changed"] = self.ip_changed
        flags["_ip_taken_by"] = self.ip_taken_by
        flags["_unseen"] = self.unseen
        flags["_flapped"] = self.flapped
        flags["_ping_was_down"] = self.ping_was_down
        flags["_ping_unknown"] = self.ping_unknown
        flags["_new"] = self.new
        flags["_not_collected"] = list(self.not_collected)
        return flags


def analyze(
    snapshots: list[Any],
    ping: bool | None = None,
    first_ping: bool | None = None,
    new: bool = False,
    baseline: dict[str, Any] | None = None,
) -> Analysis:
    """比對一個 Client 的快照（舊 → 新）。

    ping = 目前最新的 Ping 結果；first_ping = 這個 Client 第一次的 Ping 結果
    （基準）；new = 專案的第一次快照裡還沒有它；baseline = 已經記下的各指標
    第一個值（舊快照會被清掉，不能每次都從手上的快照重找）。
    """
    from app.services.case_service import is_missing

    result = Analysis(
        ping_fail=ping is False and first_ping is not False,
        ping_was_down=ping is False and first_ping is False,
        ping_unknown=ping is None and first_ping is True,
        new=new,
    )
    if not snapshots:
        return result

    result.current = {
        attr: _to_baseline(attr, snapshots[-1])
        for attr in INDICATORS if _value(snapshots[-1], attr) is not None
    }
    latest = _data(snapshots[-1]).get("location")
    skipped = set(_data(snapshots[-1]).get("not_collected") or [])
    unread = {a for key in skipped for a in NOT_COLLECTED.get(key, ())}
    if is_missing(snapshots):
        # 只有最新一次沒看到：可能只是 MAC 表老化，連續兩次才算消失
        twice = _data(snapshots[-2]).get("location") == "missing"
        # 有設備的 MAC 表這次沒撈到：它可能就在那台底下，不能說它消失了
        # — 但最多等兩次：一直撈不到就不再等，照消失算
        trailing = 0
        for record in reversed(snapshots):
            if _data(record).get("location") != "missing":
                break
            trailing += 1
        if "mac" in skipped and trailing < MAC_WAIT_ROUNDS:
            twice = False
        result.missing, result.unseen = twice, not twice
    result.uncertain = latest == "uncertain"
    result.outside = latest == "outside"
    result.suspect = latest == "suspect"
    result.ip_taken_by = _data(snapshots[-1]).get("ip_taken_by") or None
    addresses = [ip for ip in (_value(s, "ip_address") for s in snapshots) if ip]
    result.ip_changed = bool(addresses) and addresses[0] != addresses[-1]

    # 基準是「一張」快照：已經記下基準的用記下的；還沒有的，用第一張位置確定的
    # （位置可疑的不當基準）。那一張沒有值的指標，之後才有值不補進基準 —
    # 那是「基準沒有、現在有了」，要人重選基準
    has_base = any((baseline or {}).get(a) is not None for a in INDICATORS if a not in LOCATION)
    base_record: Any = None
    if not has_base:
        base_record = next((
            r for r in snapshots
            if _data(r).get("location") != "suspect"
            and any(_value(r, a) is not None for a in INDICATORS)
        ), None)

    for attr in INDICATORS:
        first: Any = _from_baseline(attr, (baseline or {}).get(attr))
        known = first is not None
        if first is None and base_record is not None and _value(base_record, attr) is not None:
            first = base_record
        previous: Any = None   # 上一筆有值的快照
        changed: list[int] = []
        for index, record in enumerate(snapshots):
            if _value(record, attr) is None:
                continue
            if first is None and attr in LOCATION:
                # 位置不算指標，只用來標「換了位置」：第一筆位置確定的就是起點
                if _data(record).get("location") == "suspect":
                    continue
                first = record
            if previous is not None and not _unchanged(attr, previous, record):
                changed.append(index)
            previous = record
        if changed:
            result.changed_at[attr] = changed
        if first is not None and not known:
            result.learned[attr] = _to_baseline(attr, first)
        if first is not None and previous is not None and not _unchanged(attr, first, previous):
            result.differs.append(attr)
        if first is None:
            if (
                attr not in LOCATION and _value(snapshots[-1], attr) is not None
                and (has_base or base_record is not None)
            ):
                result.gained.append(attr)
            elif attr not in LOCATION and _value(snapshots[-1], attr) is None:
                # 看不到它接在哪裡時，位置以下的指標當然都沒有，不能怪這次沒撈到；
                # 但基準和現在都沒有值這件事一樣要標出來
                placed = not (result.missing or result.unseen or result.uncertain or result.outside)
                if attr in unread and placed:
                    # 系統知道這次沒撈到：不能當成「它就是沒有」
                    result.not_collected.append(attr)
                elif not (
                    # 介面讀到了，只是設備不回報這個值
                    attr in ("speed", "duplex") and _value(snapshots[-1], "link_status") is not None
                ):
                    result.blank.append(attr)
            continue
        if _value(snapshots[-1], attr) is not None:
            continue
        # 整個 Client 消失 / 位置不確定時，位置以下的指標當然都沒有 —
        # 那是同一件事，只報一次
        if result.missing or result.unseen or result.uncertain or result.outside:
            continue
        if attr in unread:
            # 系統知道這次沒撈到，不是它沒有：待確認，原因寫哪些沒撈到
            result.not_collected.append(attr)
        elif attr in LOCATION:
            continue  # 位置不算指標：有沒有位置已經由「消失 / 不確定」表示
        elif attr in ("speed", "duplex") and _value(snapshots[-1], "link_status") is not None:
            # 介面讀到了，只是設備不回報這個值（沒連線的 Port、不回報雙工的機種）
            continue
        else:
            result.lost.append(attr)
    return result


def _shown(value: Any) -> str | None:
    """清單上寫給人看的值（ACL 可能很長，只留開頭）。"""
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= 24 else text[:23] + "…"


def status_of(flags: dict[str, Any] | None, ping: bool | None) -> str:
    """通過、待確認或不通過：存好的 change_flags 加上目前的 Ping 結果。"""
    from app.services.case_service import VERDICT_FAIL, VERDICT_PENDING, change_verdict

    verdict = change_verdict(flags, ping)
    return (
        STATUS_FAIL if verdict == VERDICT_FAIL
        else STATUS_PENDING if verdict == VERDICT_PENDING else STATUS_OK
    )


# Case.status_before_ignore 的寫法：略過前的處理狀態，後面可以多一個記號。
#   "~"：系統自動略過的（沒有 IP、或只在 Port-Channel / 往上層的介面看得到，而且
#        從來沒 Ping 通過）。原因不在了就自動取消。
#   沒有記號：人略過的。系統不會自己動它，只有人能取消。
#   （"!" 是舊版留下的記號，現在當成人略過的。）
# 沒被略過時是 None；"-" 表示有人取消過略過，系統不要再自動略過它。
_IGNORED_WITH_PROBLEM = "!"
_IGNORED_BY_SYSTEM = "~"
_KEEP_SHOWN = "-"
_MARKS = _IGNORED_WITH_PROBLEM + _IGNORED_BY_SYSTEM


def ignored_by_system(case: Case | None) -> bool:
    return (
        case is not None and case.status == CaseStatus.IGNORED
        and (case.status_before_ignore or "").endswith(_IGNORED_BY_SYSTEM)
    )


def set_ignored(case: Case, ignored: bool, *, by_system: bool = False) -> bool:
    """改一個案件的略過狀態；回傳有沒有真的改到。"""
    if ignored:
        if case.status == CaseStatus.IGNORED:
            if by_system or not ignored_by_system(case):
                return False
            # 系統略過的，人再按一次略過：變成人略過的，系統之後不再自己取消
            case.status_before_ignore = case.status_before_ignore.rstrip(_MARKS)
            return True
        case.status_before_ignore = case.status.value + (_IGNORED_BY_SYSTEM if by_system else "")
        case.status = CaseStatus.IGNORED
        return True
    if case.status != CaseStatus.IGNORED:
        return False
    try:
        case.status = CaseStatus((case.status_before_ignore or "").rstrip(_MARKS))
    except ValueError:
        case.status = CaseStatus.ASSIGNED if case.assignee else CaseStatus.UNASSIGNED
    # 人取消的：記著，系統不要下一輪又把它略過
    case.status_before_ignore = None if by_system else _KEEP_SHOWN
    return True


HIDDEN_NO_IP = "no_ip"
HIDDEN_PORT_CHANNEL = "port_channel"


def hidden_reason(flags: dict[str, Any] | None, ping: bool | None, ip: str | None) -> str:
    """系統自己會略過它的原因（空的 = 不略過）。

    沒有 IP、或只在 Port-Channel / 往上層的介面看得到，而且從來沒有 Ping 通過。
    以前 Ping 得到的不算：那是真的出了問題。負責人按過通過的也不算。
    """
    flags = flags or {}
    if flags.get("_ever_ok") or flags.get("_accepted"):
        return ""
    if status_of(flags, ping) == STATUS_OK:
        return ""
    if not (ip or "").strip():
        return HIDDEN_NO_IP
    if flags.get(OUTSIDE_FLAG) or flags.get(SUSPECT_FLAG):
        return HIDDEN_PORT_CHANNEL
    return ""


def _hidden_by_nature(flags: dict[str, Any] | None, ping: bool | None, ip: str | None) -> bool:
    return bool(hidden_reason(flags, ping, ip))


async def sync_ignores(session: AsyncSession, maintenance_id: str) -> tuple[int, int]:
    """系統自己略過 / 取消略過客戶端。回傳（新略過幾個, 取消幾個）。呼叫的人負責 commit。

    略過：沒有 IP、或只在 Port-Channel / 往上層的介面看得到（它接的設備不在這批
    裡），而且從來沒 Ping 通過的。取消：系統略過的，原因不在了（拿到 IP、加入了它
    真正接的設備）。人略過的系統不動，只有人能取消。
    """
    rows = (
        await session.execute(
            select(Case, MaintenanceMacList.ip_address)
            .join(MaintenanceMacList, MaintenanceMacList.id == Case.client_id)
            .where(Case.maintenance_id == maintenance_id)
            # 旗標剛剛才用 UPDATE 改過：不要用這個連線裡記著的舊值
            .execution_options(populate_existing=True)
        )
    ).all()
    added = lifted = 0
    for case, ip in rows:
        hidden = _hidden_by_nature(case.change_flags, case.last_ping_reachable, ip)
        if case.status != CaseStatus.IGNORED:
            if hidden and case.status_before_ignore != _KEEP_SHOWN:
                added += set_ignored(case, True, by_system=True)
            continue
        before = case.status_before_ignore or ""
        if before.endswith(_IGNORED_BY_SYSTEM):
            if not hidden:
                lifted += set_ignored(case, False, by_system=True)
    return added, lifted


def cells(snapshots: list[Any | None], attr: str) -> list[dict[str, Any]]:
    """一個指標在每次快照的格子（None = 那次快照沒有這個 Client）。"""
    last_index = len(snapshots) - 1
    previous: Any = None
    out: list[dict[str, Any]] = []
    for index, record in enumerate(snapshots):
        if record is None:
            out.append({"value": None, "state": CELL_ABSENT})
            continue
        value = _value(record, attr)
        if value is None:
            lost = (
                index == last_index and previous is not None
                and attr in analyze([s for s in snapshots if s is not None]).lost
            )
            out.append({"value": None, "state": CELL_LOST if lost else CELL_NONE})
            continue
        changed = previous is not None and not _unchanged(attr, previous, record)
        out.append({
            "value": value,
            "state": CELL_CHANGED if changed else CELL_VALUE,
        })
        previous = record
    return out


# ── 查詢 ─────────────────────────────────────────────────────────


async def snapshot_times(session: AsyncSession, maintenance_id: str) -> list[datetime]:
    """這個專案有哪幾次快照（舊 → 新）。"""
    rows = await session.execute(
        select(ClientRecord.collected_at)
        .where(
            ClientRecord.maintenance_id == maintenance_id,
            ClientRecord.mac_address == SNAPSHOT_MARK,
        )
        .order_by(ClientRecord.collected_at)
    )
    return [t for (t,) in rows.all() if t is not None]


async def _snapshots_by_client(
    session: AsyncSession,
    maintenance_id: str,
    times: list[datetime],
    client_ids: list[int] | None = None,
) -> dict[int, dict[datetime, ClientRecord]]:
    if not times or client_ids == []:
        return {}
    stmt = select(ClientRecord).where(
        ClientRecord.maintenance_id == maintenance_id,
        ClientRecord.client_id.isnot(None),
        ClientRecord.collected_at.in_(times),
    )
    if client_ids is not None:
        stmt = stmt.where(ClientRecord.client_id.in_(client_ids))
    out: dict[int, dict[datetime, ClientRecord]] = defaultdict(dict)
    for record in (await session.execute(stmt)).scalars():
        out[record.client_id][record.collected_at] = record
    return out


# 比對用的快照：每個 Client 自己的第一份 + 最近這幾份。
# 全部讀進來的話，每 20 分鐘一份、幾千個 Client，幾天後就是上百萬筆。
ANALYSIS_RECENT = 12


def analysis_window(snapshots: list[Any]) -> list[Any]:
    if len(snapshots) <= ANALYSIS_RECENT + 1:
        return snapshots
    return [snapshots[0], *snapshots[-ANALYSIS_RECENT:]]


async def _first_snapshots(
    session: AsyncSession, maintenance_id: str, times: list[datetime],
) -> dict[int, ClientRecord]:
    """每個 Client 在這些快照裡最早的那一份。"""
    if not times:
        return {}
    earliest = (
        select(
            ClientRecord.client_id.label("client_id"),
            func.min(ClientRecord.collected_at).label("at"),
        )
        .where(
            ClientRecord.maintenance_id == maintenance_id,
            ClientRecord.client_id.isnot(None),
            ClientRecord.collected_at.in_(times),
        )
        .group_by(ClientRecord.client_id)
        .subquery()
    )
    rows = await session.execute(
        select(ClientRecord)
        .join(
            earliest,
            and_(
                ClientRecord.client_id == earliest.c.client_id,
                ClientRecord.collected_at == earliest.c.at,
            ),
        )
        .where(ClientRecord.maintenance_id == maintenance_id)
    )
    return {record.client_id: record for record in rows.scalars()}


async def analyze_all(
    session: AsyncSession,
    maintenance_id: str,
    pings: dict[int, bool | None],
    first_pings: dict[int, bool | None] | None = None,
    baselines: dict[int, dict[str, Any] | None] | None = None,
    since: dict[int, datetime] | None = None,
) -> dict[int, Analysis]:
    """每個 Client 的比對結果（client_id → Analysis）。

    since：選過基準快照的客戶端，只拿那張（含）之後的快照來比。
    """
    all_times = await snapshot_times(session, maintenance_id)
    times = all_times[-ANALYSIS_RECENT:]
    by_client = await _snapshots_by_client(session, maintenance_id, times)
    older = all_times[:-ANALYSIS_RECENT]
    if older:
        for client_id, record in (
            await _first_snapshots(session, maintenance_id, older)
        ).items():
            by_client[client_id][record.collected_at] = record
        times = [*older, *times]
    return {
        client_id: analyze(
            [
                records[t] for t in times
                if t in records and t >= (since or {}).get(client_id, t)
            ],
            pings.get(client_id),
            (first_pings or {}).get(client_id),
            new=bool(all_times) and all_times[0] not in records,
            baseline=(baselines or {}).get(client_id),
        )
        for client_id, records in by_client.items()
    }


def _base_ping_word(flags: dict[str, Any]) -> str:
    base = flags["_base_ping"] if "_base_ping" in flags else (
        True if flags.get("_ever_ok") else None
    )
    return "fail" if base is False else "ok" if base is True else "none"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _ping_cell(record: Any | None) -> str:
    if record is None:
        return CELL_ABSENT
    if record.ping_reachable is True:
        return "ok"
    if record.ping_reachable is False:
        return "fail"
    return "none"


def _latest_ping(cell: str, current: str) -> str:
    """最新一格跟著「現在」的 Ping 走。

    快照記的是撈取當下已知的結果，之後才補測到的不會回頭改它；
    最新那一格若跟現在不同，畫面就會一邊說通、一邊亮紅燈。
    """
    if cell == CELL_ABSENT or current not in ("ok", "fail"):
        return cell
    return current


# 各欄位的篩選：文字是「包含」，不分大小寫
TEXT_FILTERS = ("mac", "ip", "switch", "interface")
PING_FILTERS = ("ok", "fail", "none")
# 位置的幾種標示
PLACE_FILTERS = ("moved", "uncertain", "suspect", "outside", "missing")
# 「不一樣的指標」：any = 有任何一項不一樣
CHANGED_FILTERS: dict[str, str] = {
    "link": "連線狀態", "speed": "速率", "duplex": "雙工", "vlan": "VLAN", "acl": "ACL",
}


# 畫面上那一排「條件」藥丸：每一顆是一個「條件:值」
FACETS = (
    "has_ip:no", "place:outside", "place:suspect", "place:uncertain", "place:moved",
    "place:missing", "ping:fail", "ping:none", "changed:any",
    *(f"changed:{key}" for key in CHANGED_FILTERS),
    "talk:watched", "talk:noted", "skipped_by:system", "blank:any",
)
_STATUS_WORDS = {STATUS_OK: "通過", STATUS_PENDING: "待確認", STATUS_FAIL: "不通過"}
_PING_WORDS = {"ok": "Ping 通", "fail": "Ping 不通", "none": "沒有 Ping 結果"}


def _haystack(row: dict[str, Any]) -> str:
    """搜尋框比對的字：畫面上這一列看得到的每一欄。"""
    return " ".join(str(text).lower() for text in (
        row["mac_address"], row["ip_address"] or "沒有 IP", row["description"],
        row["switch_hostname"], row["interface_name"],
        _STATUS_WORDS[row["status"]], _PING_WORDS[row["ping"]],
        *row["changed"], *row["lost"], *row["flapped"],
        "缺指標" if row["blank"] else "",
        "撈取失敗" if row["not_collected"] else "",
        "略過" if row["ignored"] else "",
        "自動略過" if row["ignored_by"] == "system" else "",
        "自選基準" if row["accepted"] else "",
    ) if text)


def clean_filters(raw: dict[str, Any] | None) -> dict[str, str]:
    """只留認得、有填的條件。認不得的值丟 ValueError。"""
    found: dict[str, str] = {}
    for key, value in (raw or {}).items():
        text = str(value or "").strip()
        if not text:
            continue
        allowed = {
            "has_ip": ("yes", "no"), "ping": PING_FILTERS, "place": PLACE_FILTERS,
            "changed": ("any", *CHANGED_FILTERS),
            "talk": ("watched", "noted"), "skipped_by": ("system", "user"),
            "blank": ("any",),
        }.get(key)
        if key in TEXT_FILTERS:
            found[key] = text.lower()
        elif allowed is None or text not in allowed:
            raise ValueError(f"不認得的篩選條件：{key}={text}")
        else:
            found[key] = text
    return found


def _matches(row: dict[str, Any], filters: dict[str, str]) -> bool:
    for key, field in (
        ("mac", "mac_address"), ("ip", "ip_address"),
        ("switch", "switch_hostname"), ("interface", "interface_name"),
    ):
        if key in filters and filters[key] not in (row[field] or "").lower():
            return False
    if "has_ip" in filters and (filters["has_ip"] == "yes") != bool(row["ip_address"]):
        return False
    if "ping" in filters and row["ping"] != filters["ping"]:
        return False
    if "place" in filters and not row[filters["place"]]:
        return False
    if "talk" in filters and not row["watchers" if filters["talk"] == "watched" else "note_count"]:
        return False
    if "skipped_by" in filters and row["ignored_by"] != filters["skipped_by"]:
        return False
    if "blank" in filters and not row["blank"]:
        return False
    if "changed" in filters:
        different = {*row["changed"], *row["lost"]}
        wanted = filters["changed"]
        if not different or (wanted != "any" and CHANGED_FILTERS[wanted] not in different):
            return False
    return True


async def _latest_places(
    session: AsyncSession, maintenance_id: str,
) -> dict[int, tuple[str | None, str | None]]:
    """每個 Client 最新一筆紀錄的位置：{client_id: (交換器, 介面)}。"""
    newest = (
        select(func.max(ClientRecord.id))
        .where(
            ClientRecord.maintenance_id == maintenance_id,
            ClientRecord.client_id.is_not(None),
        )
        .group_by(ClientRecord.client_id)
    )
    return {
        client_id: (switch, interface)
        for client_id, switch, interface in (
            await session.execute(
                select(
                    ClientRecord.client_id, ClientRecord.switch_hostname,
                    ClientRecord.interface_name,
                ).where(ClientRecord.id.in_(newest))
            )
        ).all()
    }


async def _ranked(
    session: AsyncSession, maintenance_id: str, search: str, status: str,
    filters: dict[str, str] | None = None,
    facets: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """符合條件的 Client（最嚴重的排最前）與各狀態的數量。

    search 是全部欄位一起搜（見 _haystack），空白隔開的每個字都要有；filters 是
    另外勾的條件（見 clean_filters）。數量是套完 search 和 filters 之後、還沒分
    狀態的。facets 有給的話填進每個條件各有幾個（只套 search，方便挑條件）。
    """
    from app.services.case_service import change_verdict

    filters = filters or {}
    places = await _latest_places(session, maintenance_id)

    clients = (
        await session.execute(
            select(MaintenanceMacList).where(
                MaintenanceMacList.maintenance_id == maintenance_id,
            )
        )
    ).scalars().all()
    cases = {
        c.client_id: c
        for c in (
            await session.execute(
                select(Case).where(Case.maintenance_id == maintenance_id)
            )
        ).scalars()
    }

    # 討論度：幾個人在關注、幾則備註
    of_this = select(Case.id).where(Case.maintenance_id == maintenance_id)
    notes = dict((await session.execute(
        select(CaseNote.case_id, func.count())
        .where(CaseNote.case_id.in_(of_this)).group_by(CaseNote.case_id)
    )).all())
    watchers = dict((await session.execute(
        select(CaseWatch.case_id, func.count())
        .where(CaseWatch.case_id.in_(of_this)).group_by(CaseWatch.case_id)
    )).all())

    rows: list[dict[str, Any]] = []
    counts = dict.fromkeys(FILTERS, 0)
    terms = search.lower().split()
    for client in clients:
        case = cases.get(client.id)
        flags = (case.change_flags if case else None) or {}
        ping = case.last_ping_reachable if case else None
        row_status = status_of(flags, ping)
        ignored = case is not None and case.status == CaseStatus.IGNORED
        ip = (client.ip_address or "").strip()
        switch, interface = places.get(client.id, (None, None))
        accepted = flags.get("_accepted") if isinstance(flags.get("_accepted"), dict) else None
        rows.append({
            "client_id": client.id,
            "switch_hostname": switch,
            "interface_name": interface,
            "case_id": case.id if case else None,
            "mac_address": client.mac_address,
            "ip_address": ip or None,
            "description": client.description,
            "status": row_status,
            "verdict": change_verdict(flags, ping),
            # 負責人按過「通過」：誰、什麼時候
            "accepted": {
                "by": accepted.get("by"), "at": accepted.get("at"),
                "snapshot": accepted.get("snapshot"),
            } if accepted else None,
            "ignored": ignored,
            # 系統自己略過的（沒有 IP、不在這批設備底下）：原因不在了會自己取消
            "ignored_by": ("system" if ignored_by_system(case) else "user") if ignored else None,
            # 系統為什麼略過它：no_ip / port_channel
            "ignored_reason": hidden_reason(flags, ping, ip) if ignored_by_system(case) else "",
            "watchers": watchers.get(case.id, 0) if case else 0,
            "note_count": notes.get(case.id, 0) if case else 0,
            "ping": "fail" if ping is False else "ok" if ping is True else "none",
            # 基準的 Ping（舊資料沒記的：以前通過的算通）
            "base_ping": _base_ping_word(flags),
            "missing": bool(flags.get("missing")),
            "unseen": bool(flags.get("_unseen")),
            "uncertain": bool(flags.get("_uncertain")),
            "outside": bool(flags.get(OUTSIDE_FLAG)),
            "suspect": bool(flags.get(SUSPECT_FLAG)),
            "ip_changed": bool(flags.get("_ip_changed")),
            "ip_taken_by": flags.get("_ip_taken_by") or None,
            "flapped": [
                LABELS[a] for a in flags.get("_flapped") or []
                if a in LABELS and a not in LOCATION
            ],
            "lost": [LABELS[a] for a in flags.get("_lost") or [] if a in LABELS],
            "gained": [LABELS[a] for a in flags.get("_gained") or [] if a in LABELS],
            "blank": [LABELS[a] for a in flags.get("_blank") or [] if a in LABELS],
            "changed": [
                LABELS[a] for a in INDICATORS
                if flags.get(a) and a not in LOCATION
                and a not in (flags.get("_lost") or [])
            ],
            # 換了交換器或介面：不影響驗收，只讓人知道
            "moved": any(flags.get(a) for a in LOCATION),
            "not_collected": [
                LABELS[a] for a in flags.get("_not_collected") or [] if a in LABELS
            ],
        })
        row = rows[-1]
        if terms:
            haystack = _haystack(row)
            if not all(term in haystack for term in terms):
                rows.pop()
                continue
        if facets is not None:
            for name in FACETS:
                key, value = name.split(":")
                if _matches(row, {key: value}):
                    facets[name] = facets.get(name, 0) + 1
        keep = _matches(row, filters)
        if keep:
            # 略過的不算在通過 / 不通過裡：自己一類
            counts[FILTER_IGNORED if ignored else row_status] += 1
            if status == FILTER_IGNORED:
                keep = ignored
            elif status:
                keep = row_status == status and not ignored
        if not keep:
            rows.pop()

    # 略過的永遠在最後面（有人關注、有備註也一樣）；其餘的有人關注的在最前面
    # （越多人越前面），再來是有備註的，然後不通過在前、通過在後
    rows.sort(key=lambda r: (
        r["ignored"],
        0 if r["watchers"] else 1 if r["note_count"] else 2,
        -r["watchers"], -r["note_count"],
        STATUS_ORDER.index(r["status"]),
        r["mac_address"],
    ))
    return rows, counts


async def case_follow(session: AsyncSession, case: Case | None, watcher_key: str = "") -> dict[str, Any]:
    """誰在關注這個客戶端。"""
    if case is None:
        return {"watchers": [], "watching": False}
    watches = (await session.execute(
        select(CaseWatch).where(CaseWatch.case_id == case.id).order_by(CaseWatch.id)
    )).scalars().all()
    return {
        "watchers": [w.watcher_name for w in watches],
        "watching": bool(watcher_key) and any(w.watcher_key == watcher_key for w in watches),
    }


async def list_clients(
    session: AsyncSession,
    maintenance_id: str,
    *,
    search: str = "",
    status: str = "",
    page: int = 1,
    limit: int = 50,
    columns: int = 12,
    watcher_key: str = "",
    filters: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Client 清單：最嚴重的排最前，每列帶最近幾次快照的 Ping 燈號。"""
    from app.core.config import settings
    from app.core.shared import shared

    async def ranked() -> tuple[list[dict[str, Any]], dict[str, int], dict[str, int]]:
        found: dict[str, int] = {}
        rows, counts = await _ranked(session, maintenance_id, search, status, filters, found)
        return rows, counts, found

    # 排序要把整個專案的 Client 都算過一遍：同樣條件的人共用同一份
    rows, counts, facets = await shared(
        ("clients", maintenance_id, search, status, tuple(sorted((filters or {}).items()))),
        settings.page_share_seconds, ranked,
    )
    total = len(rows)
    limit = max(1, min(limit, 200))
    page = max(1, page)
    # 下面會往每一列加欄位，共用的那一份不能動
    visible = [dict(row) for row in rows[(page - 1) * limit: page * limit]]

    all_times = await snapshot_times(session, maintenance_id)
    times = all_times[-max(1, columns):]
    ids = [r["client_id"] for r in visible]
    by_client = await _snapshots_by_client(session, maintenance_id, times, ids)

    mine: set[int] = set()
    case_ids = [r["case_id"] for r in visible if r["case_id"]]
    if case_ids and watcher_key:
        mine = set((await session.execute(
            select(CaseWatch.case_id).where(
                CaseWatch.case_id.in_(case_ids), CaseWatch.watcher_key == watcher_key,
            )
        )).scalars())

    # 不一樣的指標要寫出「原本 → 現在」：基準在 Case 上（人工通過過的用那時的值）
    from app.services import client_accept

    accepted = await client_accept.load(session, maintenance_id) if ids else {}
    baselines = {
        client_id: client_accept.effective_baseline(baseline, accepted.get(client_id)) or {}
        for client_id, baseline in (await session.execute(
            select(Case.client_id, Case.baseline).where(
                Case.maintenance_id == maintenance_id, Case.client_id.in_(ids),
            )
        )).all()
    } if ids else {}

    for row in visible:
        records = by_client.get(row["client_id"], {})
        latest = next((records[t] for t in reversed(times) if t in records), None)
        base = baselines.get(row["client_id"], {})
        row["changes"] = {
            LABELS[attr]: {
                "from": _shown((base.get(attr) or {}).get("value")),
                "to": _shown(_value(latest, attr) if latest is not None else None),
            }
            for attr in INDICATORS
            if attr not in LOCATION and LABELS[attr] in (*row["changed"], *row["lost"])
        }
        row["pings"] = [_ping_cell(records.get(t)) for t in times]
        if row["pings"]:
            row["pings"][-1] = _latest_ping(row["pings"][-1], row["ping"])
        row["watching"] = row["case_id"] in mine

    return {
        "times": [_iso(t) for t in times],
        "snapshot_count": len(all_times),
        "total": total,
        "page": page,
        "limit": limit,
        "counts": counts,
        # 每個條件各有幾個（只套搜尋的字）：畫面上的條件藥丸用
        "facets": facets,
        "items": visible,
    }


async def client_detail(
    session: AsyncSession, maintenance_id: str, client_id: int, watcher_key: str = "",
) -> dict[str, Any] | None:
    """一個 Client 的每一次快照、每一個指標。"""
    client = (
        await session.execute(
            select(MaintenanceMacList).where(
                MaintenanceMacList.maintenance_id == maintenance_id,
                MaintenanceMacList.id == client_id,
            )
        )
    ).scalar_one_or_none()
    if client is None:
        return None
    case = (
        await session.execute(
            select(Case).where(
                Case.maintenance_id == maintenance_id, Case.client_id == client_id,
            )
        )
    ).scalar_one_or_none()

    times = await snapshot_times(session, maintenance_id)
    records = (
        await _snapshots_by_client(session, maintenance_id, times, [client_id])
    ).get(client_id, {})
    # 這個 Client 出現之前的快照不用列
    first = next((i for i, t in enumerate(times) if t in records), len(times))
    times = times[first:]
    snapshots: list[ClientRecord | None] = [records.get(t) for t in times]

    ping = case.last_ping_reachable if case else None
    from app.services import client_accept
    from app.services.case_service import fail_reasons

    accepts = await client_accept.load(session, maintenance_id)
    mine = accepts.get(client_id)
    first_ping = client_accept.base_ping(case.first_ping_reachable if case else None, mine)
    # 選過基準快照的：只拿那張（含）之後的來比
    after = client_accept.since(mine)
    analysis = analyze(
        analysis_window([
            s for s, t in zip(snapshots, times, strict=True)
            if s is not None and (after is None or t >= after)
        ]), ping,
        first_ping, new=first > 0,
        baseline=client_accept.effective_baseline(
            case.baseline if case else None, accepts.get(client_id),
        ),
    )
    # 和清單同一套判定：用存好的旗標（沒有就用剛算的），加上現在的 Ping
    flags = dict((case.change_flags if case else None) or analysis.flags())
    accepted = flags.get("_accepted") if isinstance(flags.get("_accepted"), dict) else None

    columns = []
    for t, record in zip(times, snapshots, strict=True):
        data = _data(record) if record is not None else {}
        columns.append({
            "time": _iso(t),
            # 當基準的那一張
            "baseline": bool(accepted) and accepted.get("snapshot") == _iso(t),
            "ping": _ping_cell(record),
            "location": data.get("location"),
            "candidates": data.get("candidates") or [],
            "not_collected": data.get("not_collected") or [],
            "ai": data.get("ai") or [],
        })
    # 沒有人選過：系統的基準是第一張有 Ping 結果的
    picked = client_accept.chosen(accepted)
    if not picked:
        for column in columns:
            if column["ping"] in ("ok", "fail"):
                column["baseline"] = True
                break
    if columns:
        columns[-1]["ping"] = _latest_ping(
            columns[-1]["ping"], "fail" if ping is False else "ok" if ping is True else "none",
        )

    return {
        "client_id": client.id,
        "case_id": case.id if case else None,
        "mac_address": client.mac_address,
        "ip_address": (client.ip_address or "").strip() or None,
        "description": client.description,
        "status": status_of(flags, ping),
        "reasons": sorted(fail_reasons(flags, ping)),
        "accepted": (
            {"by": accepted.get("by"), "at": accepted.get("at"),
             "snapshot": accepted.get("snapshot")} if accepted else None
        ),
        # 基準的 Ping：通 / 不通 / 還沒有結果
        "base_ping": "fail" if first_ping is False else "ok" if first_ping is True else "none",
        "ignored": case is not None and case.status == CaseStatus.IGNORED,
        "ignored_by": (
            ("system" if ignored_by_system(case) else "user")
            if case is not None and case.status == CaseStatus.IGNORED else None
        ),
        **(await case_follow(session, case, watcher_key)),
        # 專案的第一次快照裡還沒有它（只用來標第一欄是「第一次看到」還是「維修前」）
        "new": analysis.new,
        "ping": "fail" if ping is False else "ok" if ping is True else "none",
        "missing": analysis.missing,
        "unseen": analysis.unseen,
        "uncertain": analysis.uncertain,
        "outside": analysis.outside,
        "suspect": analysis.suspect,
        "ip_changed": analysis.ip_changed,
        "ip_taken_by": analysis.ip_taken_by,
        "flapped": [LABELS[a] for a in analysis.flapped],
        "lost": [LABELS[a] for a in analysis.lost],
        "gained": [LABELS[a] for a in flags.get("_gained") or [] if a in LABELS],
        "blank": [LABELS[a] for a in flags.get("_blank") or [] if a in LABELS],
        "not_collected": [LABELS[a] for a in flags.get("_not_collected") or [] if a in LABELS],
        "changed": [LABELS[a] for a in analysis.changed if a not in analysis.lost],
        "columns": columns,
        "rows": [
            {"attribute": attr, "label": LABELS[attr], "cells": cells(snapshots, attr)}
            for attr in INDICATORS
        ],
    }


# ── 匯出 ─────────────────────────────────────────────────────────

STATUS_LABELS = {STATUS_FAIL: "不通過", STATUS_PENDING: "待確認", STATUS_OK: "通過"}
_PING_LABELS = {"ok": "通", "fail": "不通", "none": "", CELL_ABSENT: ""}
_LOCATION_LABELS = {
    "missing": "沒有設備看到", "uncertain": "位置不確定", "outside": "不在這批設備底下",
    "suspect": "位置可疑",
}
_NOT_COLLECTED_LABELS = {
    "interface": "介面狀態", "acl": "ACL", "mac": "部分設備的 MAC 表",
}


def _local(value: datetime | None) -> str:
    """資料庫裡是不帶時區的 UTC；匯出給人看的用系統設定的時區。"""
    if value is None:
        return ""
    from datetime import timezone

    from app.core.timezone import get_app_timezone

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(get_app_timezone()).strftime("%Y-%m-%d %H:%M")


def _safe(value: Any) -> str:
    """試算表會把 = + - @ 開頭的內容當公式執行：前面補一個單引號。"""
    text = "" if value is None else str(value)
    return f"'{text}" if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _status_text(row: dict[str, Any]) -> str:
    """匯出的狀態欄。"""
    return STATUS_LABELS[row["status"]]


def _attention(row: dict[str, Any]) -> str:
    parts = []
    if row["ignored"]:
        parts.append("已略過")
    if row.get("accepted"):
        parts.append(f"自選基準（{row['accepted'].get('by') or ''}）")
    if row["ping"] == "fail":
        parts.append("Ping 不通")
    if row["missing"]:
        parts.append("消失")
    if row["unseen"]:
        parts.append("這次沒看到")
    if row["outside"]:
        parts.append("不在這批設備底下")
    if row["ip_taken_by"]:
        parts.append(f"這個 IP 現在是 {row['ip_taken_by']}（可能換了網卡）")
    if row["ip_changed"]:
        parts.append("IP 變了")
    if row["lost"]:
        parts.append("最新無資料：" + "、".join(row["lost"]))
    if row["changed"]:
        parts.append("有變化：" + "、".join(row["changed"]))
    if row["not_collected"]:
        parts.append("這次沒撈到：" + "、".join(row["not_collected"]))
    if row["flapped"]:
        parts.append("中途變過、已恢復：" + "、".join(row["flapped"]))
    if row["uncertain"]:
        parts.append("位置不確定（速率、雙工、ACL 無法核對）")
    if row.get("suspect"):
        parts.append("位置可疑（只在 Port-Channel 上看到，請確認）")
    if row["moved"]:
        parts.append("已換位置（不影響驗收）")
    return "；".join(parts)


async def matching_ids(
    session: AsyncSession, maintenance_id: str, *,
    search: str = "", status: str = "", filters: dict[str, str] | None = None,
) -> list[int]:
    """符合條件的每一個 Client 的 id（「選取全部符合的」用，不只這一頁）。"""
    rows, _ = await _ranked(session, maintenance_id, search, status, filters)
    return [row["client_id"] for row in rows]


async def export_table(
    session: AsyncSession,
    maintenance_id: str,
    *,
    search: str = "",
    status: str = "",
    history: bool = False,
    filters: dict[str, str] | None = None,
) -> list[list[str]]:
    """匯出用的表格（第一列是標題），順序和畫面一樣：最嚴重的排最前。

    history=False：每個 Client 一列，帶最新一次快照的值。
    history=True：每個 Client 的每一次快照各一列。
    """
    rows, _ = await _ranked(session, maintenance_id, search, status, filters)
    times = await snapshot_times(session, maintenance_id)
    by_client = await _snapshots_by_client(
        session, maintenance_id, times, [r["client_id"] for r in rows],
    )
    indicator_titles = [LABELS[a] for a in EXPORT_ORDER]

    def values(record: Any | None) -> list[str]:
        return [
            "" if record is None or _value(record, a) is None
            else _safe(_value(record, a))
            for a in EXPORT_ORDER
        ]

    def identity(row: dict[str, Any]) -> list[str]:
        return [
            _status_text(row), row["mac_address"],
            row["ip_address"] or "", _safe(row["description"]),
        ]

    if history:
        table = [[
            "狀態", "MAC", "IP", "說明", "快照時間", "Ping", "位置",
            *indicator_titles, "這次沒採集到",
        ]]
        for row in rows:
            records = by_client.get(row["client_id"], {})
            for t in times:
                record = records.get(t)
                if record is None:
                    continue
                data = _data(record)
                table.append([
                    *identity(row), _local(t), _PING_LABELS[_ping_cell(record)],
                    _LOCATION_LABELS.get(data.get("location"), ""),
                    *values(record),
                    "、".join(
                        _NOT_COLLECTED_LABELS.get(k, k)
                        for k in data.get("not_collected") or []
                    ),
                ])
        return table

    notes: dict[int, list[str]] = defaultdict(list)
    case_ids = [r["case_id"] for r in rows if r["case_id"]]
    if case_ids:
        for case_id, author, content in (
            await session.execute(
                select(CaseNote.case_id, CaseNote.author, CaseNote.content)
                .where(CaseNote.case_id.in_(case_ids))
                .order_by(CaseNote.id)
            )
        ).all():
            notes[case_id].append(f"{author}：{content}")

    table = [[
        "狀態", "MAC", "IP", "說明", "目前 Ping", "需要注意",
        *indicator_titles, "最新快照時間", "快照次數", "備註",
    ]]
    ping_now = {"ok": "通", "fail": "不通", "none": "沒有結果"}
    for row in rows:
        records = by_client.get(row["client_id"], {})
        seen = [t for t in times if t in records]
        latest = records[seen[-1]] if seen else None
        table.append([
            *identity(row), ping_now[row["ping"]], _attention(row),
            *values(latest), _local(seen[-1]) if seen else "", str(len(seen)),
            _safe("\n".join(notes.get(row["case_id"], []))),
        ])
    return table
