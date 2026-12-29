"""Client 接在哪一台設備的哪個介面。

同一個 MAC 會出現在路徑上每一台交換器的 MAC 表裡，但只有直連的那台
是學在「不接其他交換器」的介面上。

哪個介面接的是交換器：
- 鄰居表（LLDP / CDP）有看到對面是交換器 → 以它為準（kind_of 回傳 UP / DOWN）。
- 沒有鄰居資料 → 退回這個環境的慣例：交換器互連一律綁 Port-Channel，
  往上層的 Port-Channel 編號小於門檻。
- 這台的上行已經從鄰居表認出來時，其他 Port-Channel 就不照編號猜成上行：
  接入層常有伺服器自己綁的小編號 Port-Channel。

1. 先拿掉接交換器的介面和 Port-Channel，剩下唯一一個 → 就是它。
2. 剩下兩個以上 → 最下層的設備優先；還是分不出來就不猜，回報「位置不確定」
   並列出候選（通常代表有一條交換器互連沒有綁 Port-Channel）。
3. 一個都不剩 → Client 自己用 Port-Channel 接、它的交換器不在清單裡，或只是
   末端那台的 MAC 表這次還沒學到它。下面照樣挑一個最像的，但標成「位置可疑」
   由使用者確認 — 這種快照的速率、VLAN 是 Port-Channel 的，不能拿來當基準：
   a. 去掉往上層的；全部都是往上層 → 「不在這批設備底下」
   a2. 對面不是交換器的 Port-Channel 優先（那是 Client 自己的）
   b. 選「那個 Port-Channel 上 MAC 最少」的 — 接 Client 的只有一兩個，
      接交換器的有一大堆
   c. 一樣多 → 編號大的優先
   d. 還是一樣（MLAG 兩台同號）→ 固定挑名稱排序在前的那台

純邏輯，不碰資料庫。
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app.core.interfaces import is_port_channel as _normalized_is_port_channel
from app.core.interfaces import normalize_interface_name
from app.core.roles import is_access, rank_of

LOCATED = "located"      # 找到唯一的位置
UNCERTAIN = "uncertain"  # 有看到，但分不出是哪一個
MISSING = "missing"      # 這次沒有任何設備看到它
OUTSIDE = "outside"      # 只在往上層的介面看得到：它不在這批設備底下
SUSPECT = "suspect"      # 只在 Port-Channel 上看得到：挑了一個，但要人確認

# 介面對面是交換器時的方向
UP = "up"      # 往上層（或 MLAG 的另一台）
DOWN = "down"  # 往下層的交換器
# 這台的上行已經從鄰居表認出來了，而這個介面不在裡面：它不是接交換器的
# （伺服器自己綁的 Port-Channel 編號再小也不是上行）
NOT_SWITCH = "client"
KindOf = Callable[["Seen"], "str | None"]

_TRAILING_NUMBER = re.compile(r"(\d+)(?:\.\d+)?$")


@dataclass(frozen=True)
class Seen:
    """某台設備在某個介面上學到這個 MAC。"""

    switch: str
    interface: str
    vlan: int | None = None

    @property
    def port(self) -> tuple[str, str]:
        return (self.switch, self.interface)

    def __str__(self) -> str:
        return f"{self.switch} {self.interface}"


@dataclass
class Location:
    state: str
    seen: Seen | None = None
    candidates: list[Seen] = field(default_factory=list)


def is_port_channel(interface: str | None) -> bool:
    """長名稱（Bridge-Aggregation1、Port-channel12）也認得。"""
    return _normalized_is_port_channel(normalize_interface_name(interface or ""))


def channel_number(interface: str) -> int | None:
    """BAGG101 / Po12 → 101 / 12。"""
    m = _TRAILING_NUMBER.search(interface or "")
    return int(m.group(1)) if m else None


def is_uplink_channel(interface: str, uplink_below: int) -> bool:
    number = channel_number(interface)
    return number is not None and number < uplink_below


def is_downstream(seen: Seen, uplink_below: int, kind_of: KindOf | None = None) -> bool:
    """這個介面是往 Client 的方向（不是往上層）。"""
    return port_kind(seen, uplink_below, kind_of) != UP


def _unique_ports(sightings: list[Seen]) -> list[Seen]:
    """同一個介面在多個 VLAN 學到同一個 MAC 只算一個候選（留 VLAN 最小的）。"""
    best: dict[tuple[str, str], Seen] = {}
    for s in sorted(sightings, key=lambda s: (s.switch, s.interface, s.vlan or 0)):
        best.setdefault(s.port, s)
    return list(best.values())


def port_kind(seen: Seen, uplink_below: int, kind_of: KindOf | None = None) -> str | None:
    """這個介面對面是不是交換器：UP / DOWN，不是（或不知道）回 None。"""
    known = kind_of(seen) if kind_of is not None else None
    if known == NOT_SWITCH:
        return None
    if known is not None:
        return known
    if is_port_channel(seen.interface) and is_uplink_channel(seen.interface, uplink_below):
        return UP
    return None


def locate(
    sightings: list[Seen],
    mac_count: dict[tuple[str, str], int],
    *,
    uplink_below: int = 100,
    kind_of: KindOf | None = None,
) -> Location:
    candidates = _unique_ports(sightings)
    if not candidates:
        return Location(MISSING)
    kinds = {s.port: port_kind(s, uplink_below, kind_of) for s in candidates}

    direct = [
        s for s in candidates
        if not is_port_channel(s.interface) and kinds[s.port] is None
    ]
    if len(direct) == 1:
        return Location(LOCATED, direct[0], candidates)
    if len(direct) > 1:
        # 最下層的設備優先（看不出角色的排在最上面）
        ranks = {s.port: rank_of(s.switch) or 0 for s in direct}
        lowest = [s for s in direct if ranks[s.port] == max(ranks.values())]
        if len(lowest) == 1:
            return Location(LOCATED, lowest[0], candidates)
        return Location(UNCERTAIN, None, direct)

    downlinks = [s for s in candidates if kinds[s.port] != UP]
    if not downlinks:
        return Location(OUTSIDE, None, candidates)

    # 對面不是交換器的優先（Client 自己的 Port-Channel）；再來接入層的設備優先
    downlinks = [s for s in downlinks if kinds[s.port] is None] or downlinks
    downlinks = [s for s in downlinks if is_access(s.switch)] or downlinks
    chosen = min(
        downlinks,
        key=lambda s: (
            mac_count.get(s.port, 0),
            -(channel_number(s.interface) or 0),
            s.switch.lower(),
            s.interface,
        ),
    )
    return Location(SUSPECT, chosen, candidates)
