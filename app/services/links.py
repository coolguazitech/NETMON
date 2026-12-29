"""
每台設備的 UPLINK（含 Port-Channel）：照實列出、標出可疑的地方，由使用者判定。

做法：系統撈鄰居與 Port-Channel，把每台設備「往上游的連線」以 Port-Channel
為單位列出來（成員介面、各自接到對端哪台的哪個介面）。哪些設備是「上游對」
（集結層的一對，或單獨一台）由系統依連線推測，使用者覺得不對再改；使用者確認
過的優先。系統再依固定的規則替每台設備列出可疑的地方（見 `_assess`），分成
可疑 / 留意 / 正常三級，分數只用來排序。
通過或不通過都由使用者按；按下時把當時看到的內容存成快照，之後只要撈到的
內容和快照不一樣（少一條、多一條、成員或對端換了），就退回待確認並列出差異。
判不通過時，使用者替每一組 UPLINK 選「應該接到哪一台」（或「目前都沒看到
正確的鄰居」）；之後那一台出現在那一組裡，會在退回待確認時一併說明。

- 這次沒撈到的設備（Ping 不到、或鄰居項目撈取失敗）不拿舊資料來比。
- 最上層的設備沒有上游，不列入。
- AI 不參與判定，只替被標成可疑的設備寫一句白話說明（`explain`）。

誰是上游：
1. 兩端的角色都看得出來、而且不同層時，以角色為準。
2. 其餘情況從 Gateway（以及最上層角色的設備）沿著連線往外走，離得比較近的
   那一端是上游。MLAG 的兩台（別台設備的同一組 Port-Channel 同時接到它們）
   是同一層，當成同一個節點來算距離。
3. 輔助：上游不在清冊裡、也看不出角色時，對端接在「這台學到最多 MAC 的
   介面」上的連線推測是 UPLINK。
4. 沒有 Gateway 可以算距離時，對端是使用者確認過的上游對、自己不是，
   對端就是上游。
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import roles
from app.core.interfaces import normalize_interface_name
from app.db.models import (
    CollectionError,
    Device,
    LatestCollectionBatch,
    MacTableRecord,
)
from app.repositories.typed_records import TYPED_REPO_MAP
from app.services.device_data import short_name

_NEIGHBOR_ITEMS = ("get_uplink_lldp", "get_uplink_cdp")  # 同一介面 LLDP 優先
_PORT_CHANNEL_ITEM = "get_channel_group"
_MAC_ITEM = "get_mac_table"

PASS = "pass"
FAIL = "fail"
PENDING = "pending"

# 要有幾條在用的 UPLINK。Port-Channel 綁了四條、只有兩條在用也算夠
REQUIRED = 2

# 可疑程度
SUSPECT = "suspect"
WATCH = "watch"
OK = "ok"
_WEIGHT = {SUSPECT: 40, WATCH: 10}
LEVEL_LABELS = {SUSPECT: "可疑", WATCH: "留意", OK: "正常"}


def _norm(interface: str | None) -> str:
    return normalize_interface_name((interface or "").strip()).lower()


def device_label(device: Device) -> str:
    return device.hostname or device.ip_address


def peer_key(peer_device_id: int | None, peer_name: str | None) -> str:
    if peer_device_id is not None:
        return f"d:{peer_device_id}"
    return f"n:{short_name(peer_name)}"


async def _latest_rows(
    session: AsyncSession, maintenance_id: str, api_name: str,
) -> list[tuple[int, Any]]:
    model = TYPED_REPO_MAP[api_name].model
    rows = await session.execute(
        select(LatestCollectionBatch.device_id, model)
        .join(model, model.batch_id == LatestCollectionBatch.batch_id)
        .where(
            LatestCollectionBatch.maintenance_id == maintenance_id,
            LatestCollectionBatch.collection_type == api_name,
            LatestCollectionBatch.device_id.is_not(None),
        )
        .order_by(model.id)
    )
    return [(device_id, record) for device_id, record in rows.all()]


async def _collected(
    session: AsyncSession, maintenance_id: str, api_names: tuple[str, ...],
) -> set[int]:
    rows = await session.execute(
        select(LatestCollectionBatch.device_id).where(
            LatestCollectionBatch.maintenance_id == maintenance_id,
            LatestCollectionBatch.collection_type.in_(api_names),
            LatestCollectionBatch.device_id.is_not(None),
        )
    )
    return {device_id for (device_id,) in rows.all()}


async def _failed_items(
    session: AsyncSession, maintenance_id: str, devices: dict[int, Device],
) -> dict[int, set[str]]:
    """每台設備最近一次撈取失敗的項目（錯誤表以名稱為鍵，對回設備）。"""
    by_name: dict[str, int] = {}
    for device_id, d in devices.items():
        by_name[d.ip_address] = device_id
        if d.hostname:
            by_name.setdefault(d.hostname, device_id)
            by_name[f"{d.hostname} ({d.ip_address})"] = device_id
    rows = await session.execute(
        select(
            CollectionError.switch_hostname, CollectionError.collection_type,
            CollectionError.device_id,
        ).where(CollectionError.maintenance_id == maintenance_id)
    )
    failed: dict[int, set[str]] = {}
    for name, api_name, owner in rows.all():
        device_id = owner if owner in devices else (None if owner else by_name.get(name))
        if device_id is not None:
            failed.setdefault(device_id, set()).add(api_name)
    return failed


async def _mac_counts(
    session: AsyncSession, maintenance_id: str,
) -> dict[int, dict[str, int]]:
    """每台設備每個介面學到幾個 MAC。"""
    rows = await session.execute(
        select(
            LatestCollectionBatch.device_id,
            MacTableRecord.interface_name,
            func.count(MacTableRecord.id),
        )
        .join(MacTableRecord, MacTableRecord.batch_id == LatestCollectionBatch.batch_id)
        .where(
            LatestCollectionBatch.maintenance_id == maintenance_id,
            LatestCollectionBatch.collection_type == _MAC_ITEM,
            LatestCollectionBatch.device_id.is_not(None),
        )
        .group_by(LatestCollectionBatch.device_id, MacTableRecord.interface_name)
    )
    counts: dict[int, dict[str, int]] = {}
    for device_id, interface, n in rows.all():
        per = counts.setdefault(device_id, {})
        per[_norm(interface)] = per.get(_norm(interface), 0) + n
    return counts


def _distances(
    gateways: set[int], edges: dict[int, set[int]],
) -> dict[int, int]:
    """每台設備離最近的 Gateway 幾段連線；連不到的不在結果裡。"""
    distance = dict.fromkeys(gateways, 0)
    queue = list(gateways)
    while queue:
        node = queue.pop(0)
        for other in edges.get(node, ()):
            if other not in distance:
                distance[other] = distance[node] + 1
                queue.append(other)
    return distance


def _pairs(parent: dict[int, int]) -> Any:
    def find(node: int) -> int:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    return find


class _Topology:
    """這個專案目前撈到的鄰居與 Port-Channel，只含這次有撈到的資料。"""

    def __init__(self) -> None:
        self.devices: dict[int, Device] = {}
        self.in_scope: set[int] = set()
        self.seeds: set[int] = set()            # Gateway 與最上層角色的設備
        self.ever: set[int] = set()             # 曾經撈到過鄰居（含舊資料）
        self.fresh: set[int] = set()            # 這次有撈到鄰居
        # 設備 → [{local, peer_id, peer, remote}]
        self.neighbors: dict[int, list[dict[str, Any]]] = {}
        self.channels: dict[int, list[Any]] = {}  # 這次有撈到 Port-Channel 的設備
        self.mac_counts: dict[int, dict[str, int]] = {}
        self.pair_of: Any = None
        self.distance: dict[int, int] = {}
        self.group_of: dict[int, int] = {}      # 使用者確認過的上游對
        # 判定時採用的上游對：確認過的，加上系統推測的
        self.trusted: dict[int, int] = {}
        self.partial: set[int] = set()          # 這次鄰居 / Port-Channel 沒撈齊

    def group_members(self, group: int) -> list[int]:
        return sorted(d for d, g in self.group_of.items() if g == group)

    def trusted_members(self, group: int) -> list[int]:
        return sorted(d for d, g in self.trusted.items() if g == group)

    def label(self, device_id: int) -> str:
        return device_label(self.devices[device_id])

    def channel_of(self, device_id: int, interface: str) -> Any | None:
        target = _norm(interface)
        for record in self.channels.get(device_id, ()):
            if target in {_norm(m) for m in (record.members or [])}:
                return record
        return None

    def is_upstream(self, device_id: int, neighbor: dict[str, Any]) -> bool:
        """對這台設備來說，這個鄰居是不是上游。"""
        mine = roles.rank_of(self.devices[device_id].hostname)
        peer_id = neighbor["peer_id"]
        theirs = roles.rank_of(
            self.devices[peer_id].hostname if peer_id is not None else neighbor["peer"]
        )
        if mine is not None and theirs is not None and mine != theirs:
            return theirs < mine
        if peer_id is None:
            return False
        if self.pair_of(device_id) == self.pair_of(peer_id):
            return False
        near, far = self.distance.get(peer_id), self.distance.get(device_id)
        if near is not None and far is not None:
            return near < far
        return peer_id in self.group_of and device_id not in self.group_of

    def guessed(self, device_id: int, neighbor: dict[str, Any]) -> bool:
        """上游不在清冊裡時：對端接在這台學到最多 MAC 的介面上。"""
        per_interface = self.mac_counts.get(device_id)
        if neighbor["peer_id"] is not None or not per_interface:
            return False
        channel = self.channel_of(device_id, neighbor["local"])
        carrier = _norm(channel.interface_name if channel else neighbor["local"])
        learned = per_interface.get(carrier, 0)
        return learned >= 2 and learned == max(per_interface.values())


async def _topology(session: AsyncSession, maintenance_id: str) -> _Topology:
    t = _Topology()
    t.devices = {
        d.id: d
        for d in (
            await session.execute(
                select(Device).where(Device.maintenance_id == maintenance_id)
            )
        ).scalars().all()
    }
    t.in_scope = {device_id for device_id, d in t.devices.items() if d.in_acceptance}
    t.group_of = {
        device_id: d.upstream_group
        for device_id, d in t.devices.items() if d.upstream_group is not None
    }
    # 只從驗收範圍內的出發：汰換掉、已移出驗收的舊 Gateway 不算
    t.seeds = {
        device_id for device_id in t.in_scope
        if t.devices[device_id].is_gateway
        or roles.role_of(t.devices[device_id].hostname) == roles.RT
    }
    by_name: dict[str, int] = {}
    for device_id, d in t.devices.items():
        if d.hostname:
            by_name.setdefault(short_name(d.hostname), device_id)

    # 這次沒撈到的資料不用：Ping 不到的設備整台跳過撈取，留著的是舊資料
    failed = await _failed_items(session, maintenance_id, t.devices)
    # 這次鄰居或 Port-Channel 有任一項沒撈到的設備：看到的連線不完整
    t.partial = {
        device_id for device_id, items in failed.items()
        if items & {*_NEIGHBOR_ITEMS, _PORT_CHANNEL_ITEM}
    }

    from app.services.acceptance import _unreadable as unreadable

    def usable(device_id: int, api_name: str) -> bool:
        device = t.devices.get(device_id)
        return (
            device is not None and device.is_reachable is not False
            and not unreadable(device)
            and api_name not in failed.get(device_id, ())
        )

    seen: set[tuple[int, str]] = set()
    for api_name in _NEIGHBOR_ITEMS:
        collected = await _collected(session, maintenance_id, (api_name,))
        t.ever |= collected
        t.fresh |= {d for d in collected if usable(d, api_name)}
        for device_id, record in await _latest_rows(session, maintenance_id, api_name):
            if not usable(device_id, api_name):
                continue
            marker = (device_id, _norm(record.local_interface))
            if marker in seen or not short_name(record.remote_hostname):
                continue
            seen.add(marker)
            peer_id = by_name.get(short_name(record.remote_hostname))
            if peer_id == device_id:
                continue
            t.neighbors.setdefault(device_id, []).append({
                "local": record.local_interface,
                "peer_id": peer_id,
                "peer": (
                    t.label(peer_id) if peer_id is not None else record.remote_hostname
                ),
                "remote": record.remote_interface or "",
            })

    t.channels = {
        device_id: []
        for device_id in await _collected(session, maintenance_id, (_PORT_CHANNEL_ITEM,))
        if usable(device_id, _PORT_CHANNEL_ITEM)
    }
    for device_id, record in await _latest_rows(
        session, maintenance_id, _PORT_CHANNEL_ITEM,
    ):
        if device_id in t.channels:
            t.channels[device_id].append(record)

    mac_counts = await _mac_counts(session, maintenance_id)
    t.mac_counts = {d: c for d, c in mac_counts.items() if usable(d, _MAC_ITEM)}

    # MLAG 的一對：使用者確認過的照他說的；其餘的用「某台設備的同一組
    # Port-Channel 同時接到兩台不同的設備」推測。確認過的不再跟別台併在一起，
    # 接錯線的下游才不會把兩對黏成一對。
    parent: dict[int, int] = {}
    t.pair_of = _pairs(parent)
    for group in set(t.group_of.values()):
        first, *rest = t.group_members(group)
        for other in rest:
            parent[t.pair_of(other)] = t.pair_of(first)
    far_ends: dict[tuple[int, str], set[int]] = {}
    edges: dict[int, set[int]] = {}
    for device_id, found in t.neighbors.items():
        for neighbor in found:
            peer_id = neighbor["peer_id"]
            if peer_id is None:
                continue
            edges.setdefault(device_id, set()).add(peer_id)
            edges.setdefault(peer_id, set()).add(device_id)
            channel = t.channel_of(device_id, neighbor["local"])
            if channel is not None:
                far_ends.setdefault(
                    (device_id, _norm(channel.interface_name)), set(),
                ).add(peer_id)
    # 一台設備只跟一台配成一對，越多下游這樣接的越優先：
    # 單獨一台接錯線的下游不會把別台跟它的對端黏成一對。
    votes: Counter[tuple[int, int]] = Counter()
    for others in far_ends.values():
        loose = sorted(o for o in others if o not in t.group_of)
        if len(loose) == 2:
            votes[(loose[0], loose[1])] += 1
    matched: set[int] = set()
    for (a, b), _ in sorted(votes.items(), key=lambda v: (-v[1], v[0])):
        if a not in matched and b not in matched:
            matched |= {a, b}
            parent[t.pair_of(b)] = t.pair_of(a)
    for others in far_ends.values():
        loose = sorted(o for o in others if o not in t.group_of and o not in matched)
        if len(loose) > 2:
            for other in loose[1:]:
                parent[t.pair_of(other)] = t.pair_of(loose[0])

    group_edges: dict[int, set[int]] = {}
    for node, others in edges.items():
        for other in others:
            if t.pair_of(node) != t.pair_of(other):
                group_edges.setdefault(t.pair_of(node), set()).add(t.pair_of(other))
    group_distance = _distances({t.pair_of(g) for g in t.seeds}, group_edges)
    t.distance = {
        device_id: group_distance[t.pair_of(device_id)]
        for device_id in t.devices if t.pair_of(device_id) in group_distance
    }
    return t


async def switch_ports(
    session: AsyncSession, maintenance_id: str,
    with_upstream: set[int] | None = None,
) -> dict[int, dict[str, str]]:
    """每台設備上「對面是交換器」的介面：{device_id: {介面（正規化）: "up" / "down"}}。

    對面在清單裡、或名稱看得出角色的才算交換器 — 伺服器、AP 也會發 LLDP，
    它們接的是客戶端的埠。綁成 Port-Channel 的，Port-Channel 本身也一起標。
    MLAG 的另一台算 "up"：客戶端不會直接接在互連線上。

    with_upstream：有給的話，把「鄰居表裡真的看得到上游設備」的設備放進去
    （只有 MLAG 互連、或上游是猜的不算）。
    """
    t = await _topology(session, maintenance_id)
    result: dict[int, dict[str, str]] = {}
    for device_id, found in t.neighbors.items():
        if with_upstream is not None and any(t.is_upstream(device_id, n) for n in found):
            with_upstream.add(device_id)
        guessed = (
            [] if any(t.is_upstream(device_id, n) for n in found) or device_id in t.seeds
            else [n for n in found if t.guessed(device_id, n)]
        )
        ports = result.setdefault(device_id, {})
        for neighbor in found:
            peer_id = neighbor["peer_id"]
            if peer_id is None and roles.role_of(neighbor["peer"]) is None and neighbor not in guessed:
                continue
            up = (
                t.is_upstream(device_id, neighbor)
                or neighbor in guessed
                or (peer_id is not None and t.pair_of(device_id) == t.pair_of(peer_id))
            )
            kind = "up" if up else "down"
            channel = t.channel_of(device_id, neighbor["local"])
            for name in (neighbor["local"], channel.interface_name if channel else None):
                if name and ports.get(_norm(name)) != "up":
                    ports[_norm(name)] = kind
    return result


def _member_key(member: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        _norm(member.get("port_channel")), _norm(member.get("local")),
        short_name(member.get("peer")), _norm(member.get("remote")),
    )


def _describe(member: dict[str, Any]) -> str:
    target = f"{member['peer']} {member['remote']}".strip() if member.get("peer") else "沒有鄰居"
    channel = f"（{member['port_channel']}）" if member.get("port_channel") else "（沒綁 Port-Channel）"
    return f"{member['local']} → {target}{channel}"


def _changes(before: list[dict[str, Any]], now: list[dict[str, Any]]) -> list[str]:
    old = {_member_key(m): m for m in before}
    new = {_member_key(m): m for m in now}
    return [
        *(f"少了 {_describe(old[k])}" for k in sorted(old.keys() - new.keys())),
        *(f"多了 {_describe(new[k])}" for k in sorted(new.keys() - old.keys())),
    ]


def _groups(t: _Topology, device_id: int) -> list[dict[str, Any]]:
    """這台設備往上游的連線，以 Port-Channel 為單位。"""
    found = t.neighbors.get(device_id, [])
    upstream = [n for n in found if t.is_upstream(device_id, n)]
    if not upstream and device_id not in t.seeds:
        upstream = [n for n in found if t.guessed(device_id, n)]
    by_local = {_norm(n["local"]): n for n in found}
    uplink_ports = {_norm(n["local"]) for n in upstream}

    groups: dict[str, dict[str, Any]] = {}
    loose: list[dict[str, Any]] = []
    for neighbor in upstream:
        channel = t.channel_of(device_id, neighbor["local"])
        if channel is None:
            loose.append({
                "local": neighbor["local"], "peer": neighbor["peer"],
                "peer_id": neighbor["peer_id"],
                "peer_role": roles.role_of(neighbor["peer"]),
                "remote": neighbor["remote"], "up": True, "uplink": True,
                "port_channel": None,
            })
            continue
        name = channel.interface_name
        if name in groups:
            continue
        statuses = {
            _norm(m): (status or "").lower()
            for m, status in (channel.member_status or {}).items()
        }
        # 這一組的每個成員都列出來，包含沒看到鄰居、或接到別處的
        members = []
        for member in channel.members or []:
            seen = by_local.get(_norm(member))
            members.append({
                # 和鄰居表同一種寫法，使用者才對得起來
                "local": seen["local"] if seen else normalize_interface_name(member),
                "peer": seen["peer"] if seen else None,
                "peer_id": seen["peer_id"] if seen else None,
                "peer_role": roles.role_of(seen["peer"]) if seen else None,
                "remote": seen["remote"] if seen else "",
                "up": statuses.get(_norm(member), "up") == "up",
                "uplink": _norm(member) in uplink_ports,
                "port_channel": name,
            })
        groups[name] = {
            "port_channel": name,
            "status": (channel.status or "").lower(),
            "members": sorted(members, key=lambda m: _norm(m["local"])),
        }
    result = sorted(groups.values(), key=lambda g: _norm(g["port_channel"]))
    if loose:
        result.append({
            "port_channel": None, "status": None,
            "members": sorted(loose, key=lambda m: _norm(m["local"])),
        })
    return result


def working_uplinks(groups: list[dict[str, Any]]) -> int:
    """真的在用的 UPLINK 條數：有連上、也看得到上游的成員。"""
    return sum(1 for g in groups for m in g["members"] if m["uplink"] and m["up"])


def _snapshot(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "port_channel": m["port_channel"], "local": m["local"],
            "peer": m["peer"], "remote": m["remote"],
        }
        for group in groups for m in group["members"]
    ]


def _finding(
    code: str, level: str, text: str,
    members: Any = (), where: str = "",
) -> dict[str, Any]:
    """ports / where：畫面要標在哪幾個成員的哪一格（local / peer / remote）。"""
    return {
        "code": code, "level": level, "text": text,
        "ports": sorted({m["local"] for m in members}), "where": where,
    }


def _names(values: Any) -> str:
    return "、".join(sorted({str(v) for v in values}))


def _group_label(t: _Topology, group: int) -> str:
    return " / ".join(t.label(d) for d in t.trusted_members(group))


def _assess(
    t: _Topology, device_id: int, groups: list[dict[str, Any]], channel_data: bool,
) -> list[dict[str, Any]]:
    """這台設備的 UPLINK 有哪些地方值得看。規則是固定的，同樣的資料結果一樣。

    可疑：接到兩個不同的上游對、Port-Channel 裡有成員接到不是上游的設備、
          對面看得到別台卻沒回報這條。
    留意：上游不在任何上游對裡（含串接）、上游不在清冊裡、只有一條、
          成員沒連上或沒看到鄰居、沒綁 Port-Channel、對面回報的埠不一樣。

    有 REQUIRED 條在用就夠了：Port-Channel 裡多綁、沒在用的成員（沒連上、
    沒看到鄰居）不算問題；不夠時才把那幾個成員標出來。
    """
    members = [m for g in groups for m in g["members"]]
    uplinks = [m for m in members if m["uplink"]]
    if not uplinks:
        return [_finding("no_uplink", WATCH, "沒有看到任何 UPLINK")]
    found: list[dict[str, Any]] = []

    confirmed = {t.trusted[m["peer_id"]] for m in uplinks if m["peer_id"] in t.trusted}
    others = [
        m for m in uplinks if m["peer_id"] is not None and m["peer_id"] not in t.trusted
    ]
    outside = [m for m in uplinks if m["peer_id"] is None]
    if len(confirmed) > 1:
        # 標少數的那一邊；兩邊一樣多就都標
        sides = Counter(t.trusted[m["peer_id"]] for m in uplinks if m["peer_id"] in t.trusted)
        most = max(sides.values())
        usual = [g for g, n in sides.items() if n == most]
        odd = [
            m for m in uplinks if m["peer_id"] in t.trusted
            and (len(usual) > 1 or t.trusted[m["peer_id"]] != usual[0])
        ]
        found.append(_finding(
            "split", SUSPECT,
            f"UPLINK 接到 {len(confirmed)} 個不同的上游對："
            + "；".join(_group_label(t, g) for g in sorted(confirmed)),
            odd, "peer",
        ))
        if others:
            # 另外還接到沒確認過的設備：一樣標出來
            found.append(_finding(
                "unconfirmed", WATCH,
                f"上游 {_names(m['peer'] for m in others)} 不在任何上游對裡",
                others, "peer",
            ))
    elif confirmed and others:
        found.append(_finding(
            "split", SUSPECT,
            f"一部分接到上游對 {_group_label(t, next(iter(confirmed)))}，"
            f"另一部分接到 {_names(m['peer'] for m in others)}",
            others, "peer",
        ))
    elif others:
        found.append(_finding(
            "unconfirmed", WATCH,
            f"上游 {_names(m['peer'] for m in others)} 不在任何上游對裡"
            "（如果是串接，核對後按通過即可）",
            others, "peer",
        ))
    if outside:
        found.append(_finding(
            "outside", WATCH, f"上游 {_names(m['peer'] for m in outside)} 不在設備清單裡",
            outside, "peer",
        ))

    strangers = [m for m in members if m["peer"] and not m["uplink"]]
    if strangers:
        found.append(_finding(
            "not_upstream", SUSPECT,
            "Port-Channel 裡有成員接到不是上游的設備："
            + _names(f"{m['local']} → {m['peer']}" for m in strangers),
            strangers, "peer",
        ))

    unseen: list[dict[str, Any]] = []
    other_port: list[dict[str, Any]] = []
    for m in uplinks:
        peer_id = m["peer_id"]
        if peer_id is None or peer_id not in t.fresh:
            continue
        theirs = t.neighbors.get(peer_id, [])
        if not any(n["peer_id"] is not None for n in theirs):
            continue  # 對面誰都沒回報：沒得比
        back = [n for n in theirs if n["peer_id"] == device_id]
        if not back:
            unseen.append(m)
        elif m["remote"] and not any(_norm(n["local"]) == _norm(m["remote"]) for n in back):
            other_port.append(m)
    if unseen:
        found.append(_finding(
            "unseen_back", SUSPECT,
            "對面沒有回報這條連線：" + _names(f"{m['local']} → {m['peer']}" for m in unseen),
            unseen, "peer",
        ))
    if other_port:
        found.append(_finding(
            "other_port", WATCH,
            "對面回報的埠不一樣："
            + _names(f"{m['local']} → {m['peer']} {m['remote']}" for m in other_port),
            other_port, "remote",
        ))

    working = working_uplinks(groups)
    enough = working >= REQUIRED
    if len(uplinks) == 1:
        found.append(_finding("single", WATCH, "只有一條 UPLINK"))
    down = [] if enough else [m for m in members if not m["up"]]
    if down or (
        not enough
        and any(g["port_channel"] and g["status"] not in ("up", "") for g in groups)
    ):
        found.append(_finding(
            "member_down", WATCH,
            "成員沒有連上：" + _names(m["local"] for m in down) if down
            else "Port-Channel 不是 up",
            down, "local",
        ))
    silent = [] if enough else [m for m in members if not m["peer"]]
    if silent:
        found.append(_finding(
            "no_neighbor", WATCH, "成員沒有看到鄰居：" + _names(m["local"] for m in silent),
            silent, "peer",
        ))
    if channel_data and any(g["port_channel"] is None for g in groups):
        found.append(_finding("no_channel", WATCH, "有 UPLINK 沒綁進 Port-Channel"))
    return found


def _shape(entry: dict[str, Any]) -> tuple[int, int]:
    peers = {
        m["peer"] for g in entry["groups"] for m in g["members"] if m["uplink"]
    }
    return entry["uplink_count"], len(peers)


def _compare_with_peers(listed: list[dict[str, Any]]) -> None:
    """同角色的設備大多長得一樣時，不一樣的那幾台標出來。"""
    by_role: dict[str, list[dict[str, Any]]] = {}
    for entry in listed:
        if entry["role"] and entry["collected"] and entry["uplink_count"]:
            by_role.setdefault(entry["role"], []).append(entry)
    for role, same in by_role.items():
        if len(same) < 3:
            continue
        (usual, count), = Counter(_shape(e) for e in same).most_common(1)
        if count * 3 < len(same) * 2:
            continue
        for entry in same:
            if _shape(entry) != usual:
                entry["findings"].append(_finding(
                    "unlike_peers", WATCH,
                    f"跟其他 {role} 不一樣：{count} 台都是 {usual[0]} 條接到 {usual[1]} 台",
                ))


def _grade(entry: dict[str, Any]) -> None:
    levels = {f["level"] for f in entry["findings"]}
    entry["level"] = SUSPECT if SUSPECT in levels else WATCH if WATCH in levels else OK
    entry["score"] = min(100, sum(_WEIGHT[f["level"]] for f in entry["findings"]))


def _arrived(expected: list[dict[str, Any]], groups: list[dict[str, Any]]) -> list[str]:
    """使用者指定「應該接到」的鄰居裡，現在已經出現在那一組的。"""
    seen: dict[str | None, set[str]] = {}
    on_port: dict[str, str] = {}
    for group in groups:
        seen.setdefault(group["port_channel"], set()).update(
            (m["peer"] or "").lower() for m in group["members"] if m["peer"]
        )
        on_port.update({_norm(m["local"]): (m["peer"] or "").lower() for m in group["members"]})
    everywhere = set().union(*seen.values()) if seen else set()
    arrived: list[str] = []
    for want in expected:
        if not want.get("peer"):
            continue
        peer = want["peer"].lower()
        port = _norm(want.get("local"))
        if port and port in on_port:
            # 指定到埠的：那個埠接上了才算
            here = on_port[port] == peer
        else:
            # 只指定到組的（或那個埠已經不在了）：那一組裡出現就算；組也不在了就看全部
            here = peer in seen.get(want.get("port_channel"), everywhere)
        if here and want["peer"] not in arrived:
            arrived.append(want["peer"])
    return arrived


def _review_key(entry: dict[str, Any]) -> str:
    """AI 說明對應的內容；內容變了，舊的說明就不再顯示。"""
    content = json.dumps(
        [_snapshot(entry["groups"]), sorted(f["text"] for f in entry["findings"])],
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha1(content.encode()).hexdigest()[:16]


def _upstream_pairs(t: _Topology) -> list[dict[str, Any]]:
    """上游對：使用者確認過的，加上系統依連線提出的候選。

    候選的依據：下游設備的同一組 Port-Channel 同時接到這兩台（幾台下游這樣接
    就有幾票）；沒綁在同一組、但某台下游的上游剛好就是這兩台，算半票。
    票數多的先配對；有下游、卻配不到另一台的列成單獨一台。
    """
    votes: Counter[tuple[int, int]] = Counter()
    loose: Counter[tuple[int, int]] = Counter()
    below: dict[int, set[int]] = {}
    for device_id, found in t.neighbors.items():
        per_channel: dict[str, set[int]] = {}
        for neighbor in found:
            peer_id = neighbor["peer_id"]
            if peer_id is None or not t.is_upstream(device_id, neighbor):
                continue
            below.setdefault(peer_id, set()).add(device_id)
            channel = t.channel_of(device_id, neighbor["local"])
            if channel is not None:
                per_channel.setdefault(_norm(channel.interface_name), set()).add(peer_id)
        bundled = set()
        for ends in per_channel.values():
            if len(ends) == 2:
                votes[tuple(sorted(ends))] += 1  # type: ignore[arg-type]
                bundled.add(tuple(sorted(ends)))
        above = {
            n["peer_id"] for n in found
            if n["peer_id"] is not None and t.is_upstream(device_id, n)
        }
        if len(above) == 2 and tuple(sorted(above)) not in bundled:
            loose[tuple(sorted(above))] += 1  # type: ignore[arg-type]

    def describe(ids: list[int], confirmed: bool, shared: int) -> dict[str, Any]:
        return {
            "key": min(ids), "device_ids": ids, "confirmed": confirmed, "shared": shared,
            "devices": [
                {
                    "device_id": d, "device": t.label(d), "ip": t.devices[d].ip_address,
                    "role": roles.role_of(t.devices[d].hostname),
                }
                for d in ids
            ],
            "downstream": len(set().union(*(below.get(d, set()) for d in ids))),
        }

    result = []
    for group in sorted(set(t.group_of.values())):
        ids = t.group_members(group)
        shared = votes.get((ids[0], ids[1]), 0) if len(ids) == 2 else 0
        result.append(describe(ids, True, shared))
    taken = set(t.group_of)
    weight = {pair: votes[pair] * 2 + loose[pair] for pair in set(votes) | set(loose)}
    for (a, b), _ in sorted(weight.items(), key=lambda v: (-v[1], v[0])):
        if a in taken or b in taken or a not in t.in_scope or b not in t.in_scope:
            continue
        taken |= {a, b}
        result.append(describe([a, b], False, votes[(a, b)]))
    for device_id in sorted((set(below) | t.seeds) & t.in_scope - taken):
        result.append(describe([device_id], False, 0))
    return result


async def uplink_overview(
    session: AsyncSession, maintenance_id: str,
) -> dict[str, Any]:
    """每台設備目前的 UPLINK 與確認狀態。

    Returns:
        {"devices": [...], "gateways": n, "unmarked_gateways": [名稱, ...],
         "pairs": [上游對：確認過的與候選]}

    每台設備：
        device_id, device, ip, role, collected, channel_data,
        groups [{port_channel, status, members [{local, peer, remote, up, uplink, added}]}],
        uplink_count, working (真的在用的條數), state (pass / fail / pending), reason, changes [差異說明],
        removed [核對時有、現在沒有的成員], ignored, confirmed ({by, at} 或 None), confirmable,
        level (suspect / watch / ok), score, findings [{code, level, text}],
        tracked, ai (AI 的白話說明或 None)
    """
    t = await _topology(session, maintenance_id)
    pairs = _upstream_pairs(t)
    t.trusted = dict(t.group_of)
    for pair in pairs:
        if not pair["confirmed"]:
            t.trusted.update({d: pair["key"] for d in pair["device_ids"]})
    top = {t.pair_of(seed) for seed in t.seeds}
    listed = []
    for device_id in sorted(t.in_scope):
        device = t.devices[device_id]
        role = roles.role_of(device.hostname)
        if role == roles.RT or (role is None and t.pair_of(device_id) in top):
            continue  # 最上層沒有上游（Gateway 的 MLAG 另一台也算）
        collected = device_id in t.fresh
        groups = _groups(t, device_id) if collected else []
        now = _snapshot(groups)
        uplink_count = sum(1 for g in groups for m in g["members"] if m["uplink"])
        saved = device.uplink_confirmed or None
        changes: list[str] = []
        removed: list[dict[str, Any]] = []
        state, reason = PENDING, ""
        recheck = False
        if device.is_reachable is False:
            reason = "設備連不到，無法判定"
        elif not collected:
            reason = (
                "這次沒撈到鄰居資料，無法判定" if device_id in t.ever
                else "還沒撈到鄰居資料"
            )
        elif saved is not None:
            before = saved.get("links") or []
            changes = _changes(before, now)
            # 給畫面直接標在表格上：少掉的那幾條、以及現在多出來的
            current = {_member_key(m) for m in now}
            removed = [m for m in before if _member_key(m) not in current]
            known = {_member_key(m) for m in before}
            for group in groups:
                for member in group["members"]:
                    member["added"] = _member_key(member) not in known
            if changes and device_id in t.partial:
                # 少掉的可能只是這次沒撈到，不能當成線路變了
                changes, removed = [], []
                for group in groups:
                    for member in group["members"]:
                        member["added"] = False
                reason = "這次鄰居或 Port-Channel 資料沒撈齊，先不和核對時比對"
            elif changes:
                reason = "跟確認時不一樣：" + "；".join(changes[:3]) + (
                    f"…等 {len(changes)} 處" if len(changes) > 3 else ""
                )
                arrived = _arrived(saved.get("expected") or [], groups)
                if saved.get("verdict") == FAIL and arrived:
                    reason = f"你指定的鄰居 {_names(arrived)} 出現了，請重新核對"
                elif saved.get("verdict") == FAIL and not saved.get("expected"):
                    # 沒指定正確的鄰居、直接判不通過的（例如埠 down）：線路變了也還是不通過，
                    # 直到系統自己看不出任何問題 —— 那時直接通過，不用再核對一次
                    state, reason, recheck = FAIL, "你判定不通過", True
                elif saved.get("verdict") != FAIL:
                    # 通過之後線路變了（例如四條掉成兩條）：還有兩條在用、也沒被標成
                    # 可疑就照樣通過，不用再核對一次
                    recheck = True
            elif saved.get("verdict") == FAIL:
                state, reason = FAIL, "你判定不通過"
            else:
                state = PASS
        elif not uplink_count:
            reason = (
                "還沒指定 Router，無法判斷它的上游" if role is None and not t.seeds
                else "沒有看到任何 UPLINK：請確認線路，或把它的上游設備加進設備清單"
            )
        elif device_id in t.partial:
            reason = "這次鄰居或 Port-Channel 資料沒撈齊，撈齊後才能核對"
        else:
            reason = "等你核對"
        working = working_uplinks(groups)
        review = device.uplink_review or {}
        listed.append({
            "findings": (
                _assess(t, device_id, groups, device_id in t.channels)
                if collected else []
            ),
            "required": REQUIRED, "working": working,
            "tracked": bool(review.get("tracked")),
            "_recheck": recheck,
            "ai": review.get("ai"),
            "device_id": device_id, "device": device_label(device),
            "ip": device.ip_address, "role": role,
            "collected": collected, "channel_data": device_id in t.channels,
            "groups": groups, "uplink_count": uplink_count,
            "state": state, "reason": reason, "changes": changes, "removed": removed,
            # 使用者說這台的 UPLINK 不用驗收（例如本來就沒有上游的獨立設備）
            "ignored": "uplink" in (device.ignored_checks or []),
            "confirmed": (
                {"by": saved.get("by"), "at": saved.get("at")} if saved else None
            ),
            # 判不通過時指定的：每一組應該接到哪一台（peer 是 None = 還沒看到正確的）
            "expected": (
                (saved.get("expected") or []) if saved and saved.get("verdict") == FAIL
                else []
            ),
            # 這台看得到的所有鄰居（選「應該接到哪一台」時優先列出）
            "neighbors": sorted(
                {n["peer"] for n in t.neighbors.get(device_id, []) if n["peer"]},
                key=str.lower,
            ),
            # 撈得到資料就可以判：系統怎麼判的都可以改
            "confirmable": collected,
            # 系統自己能下結論的條件：資料撈齊、看得到 UPLINK
            "_complete": collected and uplink_count > 0 and device_id not in t.partial,
        })

    _compare_with_peers(listed)
    for entry in listed:
        _grade(entry)
        # 有兩條在用、也沒被標成可疑（接錯）的：自動通過，不用一台一台按。
        # 沒有存起來，所以之後不夠兩條或變得可疑就會自己回到待確認；
        # 使用者按過的照他按的。
        clean = (
            entry.pop("_complete") and entry["working"] >= REQUIRED
            and entry["level"] != SUSPECT
        )
        entry["auto"] = (
            entry["state"] == PENDING and entry["confirmed"] is None and clean
        )
        # 判過之後線路變了、系統現在看不出問題 → 也自動通過
        if entry.pop("_recheck") and clean:
            entry["auto"] = True
        if entry["auto"]:
            entry["state"], entry["reason"], entry["changes"] = PASS, "", []
            entry["removed"] = []
            for group in entry["groups"]:
                for member in group["members"]:
                    member["added"] = False
        elif entry["state"] == PENDING and entry["reason"] == "等你核對":
            entry["reason"] = (
                "系統覺得接錯了，等你核對" if entry["level"] == SUSPECT
                else f"在用的 UPLINK 只有 {entry['working']} 條，等你核對"
            )
        note = entry["ai"] or {}
        entry["ai"] = note.get("text") if note.get("key") == _review_key(entry) else None

    # Gateway 是一對時兩台都要標：和某台 Gateway 是 MLAG 一對、自己卻沒被標的設備
    gateways = {d for d in t.in_scope if t.devices[d].is_gateway}
    gateway_pairs = {t.pair_of(g) for g in gateways}
    unmarked = sorted(
        t.label(device_id) for device_id in t.devices
        if device_id not in gateways and t.pair_of(device_id) in gateway_pairs
    )
    return {
        # 追蹤的置頂；其餘還沒通過的在前，越可疑越前面
        "devices": sorted(
            listed,
            key=lambda d: (
                not d["tracked"], d["state"] == PASS, -d["score"], d["device"].lower(),
            ),
        ),
        "gateways": len(t.seeds),
        "unmarked_gateways": unmarked,
        "pairs": pairs,
        # 判不通過時「應該接到哪一台」的選項
        "inventory": sorted(
            (t.label(d) for d in t.in_scope), key=str.lower,
        ),
    }


async def confirm_uplinks(
    session: AsyncSession, maintenance_id: str,
    device_ids: list[int], confirmed: bool, username: str | None,
    verdict: str = PASS, expected: list[dict[str, Any]] | None = None,
) -> int:
    """把這幾台設備目前的 UPLINK 判成通過 / 不通過（或取消）。回傳更動的台數。

    這次沒撈到資料的設備不能判 — 沒有東西可以核對。其餘的不管系統怎麼判，
    都可以改成通過或不通過。

    expected：判不通過時，每一個埠（或每一組）應該接到哪一台
    （[{port_channel, local, peer}]，local 是本機的埠，沒給就是整組，peer 是 None = 目前都沒看到正確的鄰居）；
    只在一次判一台時採用。
    """
    wanted = set(device_ids)
    devices = {
        d.id: d
        for d in (
            await session.execute(
                select(Device).where(
                    Device.maintenance_id == maintenance_id, Device.id.in_(wanted),
                )
            )
        ).scalars().all()
    }
    updated = 0
    if not confirmed:
        for device in devices.values():
            if device.uplink_confirmed is not None:
                device.uplink_confirmed = None
                updated += 1
    else:
        view = await uplink_overview(session, maintenance_id)
        now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        for entry in view["devices"]:
            device = devices.get(entry["device_id"])
            if device is None or not entry["collected"]:
                continue
            device.uplink_confirmed = {
                "links": _snapshot(entry["groups"]), "by": username, "at": now,
                "verdict": FAIL if verdict == FAIL else PASS,
            }
            if verdict == FAIL and expected and len(wanted) == 1:
                # 只記「現在接的不是它」的：指定的和現在一樣的埠沒有東西要等
                current = {
                    _norm(m["local"]): (m["peer"] or "").lower()
                    for g in entry["groups"] for m in g["members"]
                }
                device.uplink_confirmed["expected"] = [
                    {
                        "port_channel": want.get("port_channel") or None,
                        "peer": (want.get("peer") or "").strip() or None,
                        **({"local": want["local"]} if want.get("local") else {}),
                    }
                    for want in expected
                    if not want.get("local")
                    or current.get(_norm(want["local"])) != (want.get("peer") or "").strip().lower()
                ]
            updated += 1
    if updated:
        await session.commit()
    return updated


def counts(devices: list[dict[str, Any]]) -> dict[str, int]:
    """還要使用者處理的台數；使用者略過的設備不算。"""
    active = [d for d in devices if not d["ignored"]]
    return {
        "confirmed": sum(1 for d in active if d["state"] == PASS),
        "rejected": sum(1 for d in active if d["state"] == FAIL),
        "suspect": sum(
            1 for d in active if d["state"] == PENDING and d.get("level") == SUSPECT
        ),
        "to_confirm": sum(
            1 for d in active if d["state"] == PENDING and d["confirmable"] and not d["changes"]
        ),
        "changed": sum(1 for d in active if d["changes"]),
        "no_upstream": sum(
            1 for d in active if d["collected"] and not d["uplink_count"] and not d["confirmed"]
        ),
    }


async def _devices_in(
    session: AsyncSession, maintenance_id: str,
) -> dict[int, Device]:
    rows = await session.execute(
        select(Device).where(Device.maintenance_id == maintenance_id)
    )
    return {d.id: d for d in rows.scalars().all()}


async def track_uplinks(
    session: AsyncSession, maintenance_id: str, device_ids: list[int], tracked: bool,
) -> int:
    """追蹤（置頂）或取消追蹤。回傳更動的台數。"""
    devices = await _devices_in(session, maintenance_id)
    updated = 0
    for device_id in set(device_ids):
        device = devices.get(device_id)
        review = dict((device.uplink_review if device else None) or {})
        if device is None or bool(review.get("tracked")) == tracked:
            continue
        review["tracked"] = tracked
        device.uplink_review = review
        updated += 1
    if updated:
        await session.commit()
    return updated


async def set_upstream_pair(
    session: AsyncSession, maintenance_id: str, device_ids: list[int], confirmed: bool,
) -> int:
    """把這一兩台設備確認成一個上游對（或取消）。回傳更動的台數。

    一台設備只會在一個上游對裡：它原本所在的那一對會整對解散。
    """
    devices = await _devices_in(session, maintenance_id)
    wanted = sorted(set(device_ids) & set(devices))
    if not wanted or (confirmed and len(wanted) != len(set(device_ids))):
        return 0
    old_groups = {devices[d].upstream_group for d in wanted} - {None}
    updated = 0
    for device in devices.values():
        if device.upstream_group in old_groups and device.id not in (wanted if confirmed else ()):
            device.upstream_group = None
            updated += 1
    if confirmed:
        for device_id in wanted:
            if devices[device_id].upstream_group != wanted[0]:
                devices[device_id].upstream_group = wanted[0]
                updated += 1
    if updated:
        await session.commit()
    return updated


# ── AI 的白話說明 ────────────────────────────────────────────────

EXPLAIN_LIMIT = 30

EXPLAIN_PROMPT = """你是網路工程師的助手。下面每一段是一台交換器往上游的連線，\
以及系統依固定規則標出的可疑之處。設備名稱都換成了代號。
請替每一台寫一句話（繁體中文，60 字以內），說明這樣接可能是什麼狀況、
現場該先確認什麼。不要重複列出連線，不要下「正常」或「異常」的結論。
每台一行，格式固定是「代號: 說明」，不要有其他文字。"""

_ANSWER_LINE = re.compile(r"^\s*(D\d+)\s*[:：]\s*(.+?)\s*$")


_PORT_NAME = re.compile(r"(?:[A-Za-z]+(?:-[A-Za-z]+)?)?\d+(?:[/:.]\d+)*")
_MAC_LIKE = re.compile(
    r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|(?:[0-9A-Fa-f]{4}[.-]){2}[0-9A-Fa-f]{4}"
    r"|[0-9A-Fa-f]{12}"
)


def _port_only(text: str | None) -> str:
    """給 AI 的埠名只送長得像介面名稱的；對端回報的可能是描述文字或 MAC。"""
    value = (text or "").strip()
    if not value:
        return ""
    ok = len(value) <= 40 and _PORT_NAME.fullmatch(value) and not _MAC_LIKE.fullmatch(value)
    return value if ok else "（埠）"


def _finding_for_ai(finding: dict[str, Any], remotes: set[str]) -> str:
    """系統標出的說明裡也可能帶著對端回報的原文：不像介面名稱的一樣遮掉。"""
    text = finding["text"]
    for raw in sorted(remotes, key=len, reverse=True):
        safe = _port_only(raw)
        if safe != raw:
            text = text.replace(raw, safe)
    return text


class _Aliases:
    """送給 AI 之前把設備名稱換成代號（D = 要說明的設備，U = 它的對端）。"""

    def __init__(self) -> None:
        self._alias: dict[str, str] = {}

    def of(self, name: str | None, prefix: str = "U") -> str:
        key = short_name(name) or "?"
        if key not in self._alias:
            count = sum(1 for a in self._alias.values() if a.startswith(prefix)) + 1
            self._alias[key] = f"{prefix}{count}"
        return self._alias[key]

    def hide(self, text: str, names: list[str]) -> str:
        for name in sorted(names, key=len, reverse=True):
            text = text.replace(name, self.of(name))
        return text


def _restore(text: str, labels: dict[str, str]) -> str:
    return re.sub(
        r"(?<![A-Za-z0-9])([DU]\d+)(?![A-Za-z0-9])",
        lambda m: labels.get(m.group(1), m.group(1)), text,
    )


def build_explain_prompt(
    entries: list[dict[str, Any]], known: list[str] | None = None,
) -> tuple[str, dict[str, int], dict[str, str]]:
    """回傳 (提示內容, {代號: device_id}, {代號: 顯示名稱})。

    known：其他可能出現在系統說明文字裡的設備名稱（例如上游對的另一台），
    一樣換成代號，名稱不會送出去。
    """
    aliases = _Aliases()
    codes: dict[str, int] = {}
    labels: dict[str, str] = {}
    shown: list[str] = []  # 會出現在系統說明文字裡的名稱
    for entry in entries:
        code = aliases.of(entry["device"], "D")
        codes[code] = entry["device_id"]
        labels[code] = entry["device"]
        shown.append(entry["device"])
    for entry in entries:
        for group in entry["groups"]:
            for m in group["members"]:
                if m["peer"] and m["peer"] not in shown:
                    shown.append(m["peer"])
    shown.extend(n for n in known or [] if n and n not in shown)
    parts = []
    for entry in entries:
        code = aliases.of(entry["device"], "D")
        lines = [f"【{code}】角色 {entry['role'] or '不明'}"]
        remotes = {
            (m.get("remote") or "").strip()
            for group in entry["groups"] for m in group["members"]
        } - {""}
        for group in entry["groups"]:
            lines.append(f"  {group['port_channel'] or '沒綁 Port-Channel'}：")
            for m in group["members"]:
                peer = (
                    f"{aliases.of(m['peer'])} {_port_only(m['remote'])}".strip()
                    if m["peer"] else "沒有鄰居"
                )
                lines.append(
                    f"    {_port_only(m['local'])} → {peer}" + ("" if m["up"] else "（埠 Down）")
                )
        lines.append("  系統標出：")
        lines.extend(
            f"    - {aliases.hide(_finding_for_ai(f, remotes), shown)}"
            for f in entry["findings"]
        )
        parts.append("\n".join(lines))
    for name in shown:
        labels.setdefault(aliases.of(name), name)
    return "\n\n".join(parts), codes, labels


def read_explanations(reply: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in reply.splitlines():
        match = _ANSWER_LINE.match(line.strip().lstrip("-*• "))
        if match:
            found.setdefault(match.group(1), match.group(2)[:200])
    return found


async def explain(session: AsyncSession, maintenance_id: str, ai: Any) -> dict[str, int]:
    """請 AI 替還沒通過、被標成可疑的設備各寫一句說明。一次請求問完。

    Returns:
        {"asked": 問了幾台, "explained": 得到幾台的說明, "left": 這次沒問到的台數}

    Raises:
        AiError: AI 服務沒設定、連不上或回應看不懂。
    """
    view = await uplink_overview(session, maintenance_id)
    waiting = [
        d for d in view["devices"]
        if d["level"] == SUSPECT and d["state"] != PASS and not d["ignored"] and not d["ai"]
    ]
    targets = waiting[:EXPLAIN_LIMIT]
    if not targets:
        return {"asked": 0, "explained": 0, "left": 0}
    known = [d["device"] for d in view["devices"]] + [
        d["device"] for pair in view["pairs"] for d in pair["devices"]
    ]
    prompt, codes, labels = build_explain_prompt(targets, known)
    reply = await ai.chat([
        {"role": "system", "content": EXPLAIN_PROMPT},
        {"role": "user", "content": prompt},
    ])
    answers = read_explanations(reply)
    devices = await _devices_in(session, maintenance_id)
    by_id = {d["device_id"]: d for d in targets}
    explained = 0
    for code, text in answers.items():
        device = devices.get(codes.get(code, -1))
        if device is None:
            continue
        device.uplink_review = {
            **(device.uplink_review or {}),
            "ai": {
                "key": _review_key(by_id[device.id]),
                "text": _restore(text, labels),
            },
        }
        explained += 1
    if explained:
        await session.commit()
    return {
        "asked": len(targets), "explained": explained,
        "left": len(waiting) - len(targets),
    }


async def replaced_gateways(
    session: AsyncSession, maintenance_id: str,
) -> list[dict[str, Any]]:
    """列入驗收、但看起來已經被換掉的 Gateway。

    Gateway 下面接的是交換器不是 Client，所以不能用「Client 搬走了」判斷。
    條件：這台 Gateway Ping 不到，而且原本接到它的設備（它下線前最後一次
    回報的鄰居）現在都看不到它、改接到另一台活著的
    Gateway。只是提示 — 也可能是真的故障，由使用者確認，系統不自動排除。
    """
    devices = {
        d.id: d
        for d in (
            await session.execute(
                select(Device).where(Device.maintenance_id == maintenance_id)
            )
        ).scalars().all()
    }
    in_scope = {device_id for device_id, d in devices.items() if d.in_acceptance}
    gateways = {
        device_id for device_id in in_scope
        if devices[device_id].is_gateway
        or roles.role_of(devices[device_id].hostname) == roles.RT
    }
    dead = {g for g in gateways if devices[g].is_reachable is False}
    alive = gateways - dead
    if not dead or not alive:
        return []

    by_name: dict[str, int] = {}
    for device_id, d in devices.items():
        if d.hostname:
            by_name.setdefault(short_name(d.hostname), device_id)
    failed = await _failed_items(session, maintenance_id, devices)

    former: dict[int, set[int]] = {g: set() for g in dead}   # 舊 Gateway → 原本接它的設備
    now: dict[int, set[int]] = {}                             # 設備 → 這次撈到它接著誰
    fresh: set[int] = set()
    for api_name in _NEIGHBOR_ITEMS:
        fresh |= {
            device_id
            for device_id in await _collected(session, maintenance_id, (api_name,))
            if device_id in devices and devices[device_id].is_reachable is not False
            and api_name not in failed.get(device_id, ())
        }
        for device_id, record in await _latest_rows(session, maintenance_id, api_name):
            peer_id = by_name.get(short_name(record.remote_hostname))
            if peer_id is None or peer_id == device_id:
                continue
            if device_id in dead:
                former[device_id].add(peer_id)  # 下線前留下的最後一份鄰居
            elif device_id in fresh and api_name not in failed.get(device_id, ()):
                now.setdefault(device_id, set()).add(peer_id)
    found = []
    for gateway in sorted(dead):
        # 只看現在還活著、這次有撈到鄰居的一般設備；其他 Gateway 不算
        witnesses = {
            d for d in former[gateway]
            if d in in_scope and d not in gateways and d in fresh
        }
        moved = {
            d for d in witnesses
            if gateway not in now.get(d, set()) and now.get(d, set()) & alive
        }
        if witnesses and moved == witnesses:
            device = devices[gateway]
            found.append({
                "device_id": gateway, "hostname": device_label(device),
                "ip": device.ip_address, "clients": 0, "moved": 0,
                "reason": f"原本接它的 {len(witnesses)} 台設備都改接到別台 Router",
            })
    return found
