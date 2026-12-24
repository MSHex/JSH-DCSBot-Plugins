"""
Rank gates for the dynamic campaign's F10 Support Store (Joker's Token
Economy script). Pure helpers: nothing here imports DCSServerBot or discord.

The store's own menu has no rank check. The mission-side support_store.lua
wraps TOKEN_STORE.PurchaseSupport and refuses an item whose required rank the
pilot has not reached. Requirements and pilots are both compared as positions
on the full rank ladder (earned ranks, then granted-only ones), so the gate
follows the Discord ladder exactly, not Foothold's coarser rank_map levels.
"""
import re
from typing import Optional

_CODE = re.compile(r'\(([A-Za-z]+-\d+[A-Za-z]*)\)')


def rank_code(rank: str) -> Optional[str]:
    """'Second Lieutenant (O-1)' -> 'O-1'."""
    m = _CODE.search(rank or '')
    return m.group(1).upper() if m else None


def position(ladder: list[str], rank: Optional[str]) -> int:
    """1-based position of `rank` on the ladder; 0 for no rank or one not on it."""
    if not rank:
        return 0
    try:
        return ladder.index(rank) + 1
    except ValueError:
        return 0


def requirement(ladder: list[str], wanted) -> Optional[tuple[int, str]]:
    """
    Where a configured requirement sits on the ladder: a pay-grade code
    ('O-1', any case) or a full rank name. None if no rank matches.
    """
    wanted = str(wanted).strip()
    for i, rank in enumerate(ladder, start=1):
        if rank == wanted:
            return i, rank
    code = wanted.upper()
    for i, rank in enumerate(ladder, start=1):
        if rank_code(rank) == code:
            return i, rank
    return None


def requirements(ladder: list[str], config: dict) -> tuple[dict[str, dict], list[str]]:
    """
    `support_store.requirements` (store item name -> rank) resolved against the
    ladder: ({item: {'pos': n, 'rank': name}}, [items whose rank matched nothing]).
    """
    out, unknown = {}, []
    for item, wanted in (config or {}).items():
        found = requirement(ladder, wanted)
        if found:
            out[str(item)] = {'pos': found[0], 'rank': found[1]}
        else:
            unknown.append(str(item))
    return out, unknown
