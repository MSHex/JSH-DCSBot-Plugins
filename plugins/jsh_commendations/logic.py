"""
Commendation votes, the medal ladder and the strike window. Pure: no
DCSServerBot, no discord.

A vote passes with more yays than nays (abstentions count for neither) and at
least `min_votes` yays, once every General Officer has voted or the time is up.
A veto from O-10 / O-11 rejects it outright. The nominator, if a General
Officer, votes yay by suggesting it; a Senior Officer nominator has no vote.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

OPEN, PASSED, REJECTED, VETOED, EXPIRED = 'open', 'passed', 'rejected', 'vetoed', 'expired'
YAY, NAY, ABSTAIN = 'yay', 'nay', 'abstain'
EVENT_DAYS = {4: 'Friday', 6: 'Sunday'}          # date.weekday() -> name

DEFAULT_LADDER = ['Air Medal', 'Bronze Star Medal', 'Distinguished Flying Cross',
                  'Silver Star', 'Medal of Honor']


def outcome(votes: dict[int, str], eligible: set[int], *, closed: bool, vetoed: bool = False,
            min_votes: int = 2) -> str:
    """
    votes     voter id -> 'yay' / 'nay' / 'abstain'; only eligible voters count
    eligible  every General Officer, less the nominee
    """
    if vetoed:
        return VETOED
    cast = {v: x for v, x in votes.items() if v in eligible}
    everyone = bool(eligible) and len(cast) == len(eligible)
    if not (closed or everyone):
        return OPEN
    yays = sum(1 for x in cast.values() if x == YAY)
    nays = sum(1 for x in cast.values() if x == NAY)
    if yays == 0 and nays == 0:
        return EXPIRED
    return PASSED if yays > nays and yays >= min(max(1, min_votes), len(eligible) or 1) else REJECTED


def tally(votes: dict[int, str]) -> dict[str, int]:
    out = {YAY: 0, NAY: 0, ABSTAIN: 0}
    for v in votes.values():
        out[v] = out.get(v, 0) + 1
    return out


def available(ladder: list[str], held: Iterable[str]) -> list[str]:
    """
    Medals open to a pilot: every rung up to and including the first one they
    do not hold. No Air Medal -> [Air Medal]; an Air Medal -> [Air Medal,
    Bronze Star Medal]; and so on. A medal needs the one before it.
    """
    have = {h.strip().lower() for h in held}
    for i, medal in enumerate(ladder):
        if medal.strip().lower() not in have:
            return ladder[:i + 1]
    return list(ladder)


def event_day(d: date) -> Optional[str]:
    """'Friday' / 'Sunday', or None for any other weekday."""
    return EVENT_DAYS.get(d.weekday())


def last_event_date(today: date, day: str) -> date:
    """The most recent `day` (Friday or Sunday) on or before today."""
    target = {v: k for k, v in EVENT_DAYS.items()}[day]
    return today - timedelta(days=(today.weekday() - target) % 7)


@dataclass
class Strike:
    count: int            # passed votes in this run, after this one
    started_at: datetime  # when the run's first vote passed
    complete: bool        # count reached `strikes`: a medal is due, start again
    reset: bool           # the previous run had run out and was dropped


def add_strike(started_at: Optional[datetime], count: int, now: datetime,
               window_days: int = 30, strikes: int = 1) -> Strike:
    """A vote just passed. With strikes: 1 every pass is complete."""
    reset = False
    if started_at is None or count <= 0:
        started_at, count = now, 0
    elif now - started_at > timedelta(days=window_days):
        started_at, count, reset = now, 0, True
    count += 1
    return Strike(count, started_at, count >= max(1, strikes), reset)


def window_ends(started_at: datetime, window_days: int = 30) -> datetime:
    return started_at + timedelta(days=window_days)


def lapsed(started_at: Optional[datetime], now: datetime, window_days: int = 30) -> bool:
    return started_at is not None and now - started_at > timedelta(days=window_days)
