"""設備在拓樸裡的角色。"""
from __future__ import annotations

RT = "RT"
AGG = "AGG"
EDGE = "EDGE"
TOR = "TOR"

_RANK = {RT: 0, AGG: 1, EDGE: 2, TOR: 2}
_FIELDS = 7
_ROLE_FIELD = 5


def role_of(hostname: str | None) -> str | None:
    parts = (hostname or "").strip().split(".")[0].upper().split("-")
    if len(parts) != _FIELDS or not all(parts):
        return None
    role = parts[_ROLE_FIELD]
    return role if role in _RANK else None


def can_be_gateway(hostname: str | None) -> bool:
    role = role_of(hostname)
    return role is None or role == RT


def rank_of(hostname: str | None) -> int | None:
    role = role_of(hostname)
    return None if role is None else _RANK[role]


def is_access(hostname: str | None) -> bool:
    return role_of(hostname) in (EDGE, TOR)
