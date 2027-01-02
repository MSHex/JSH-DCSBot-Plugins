"""
Commendation votes and the three-strike window. Pure: no DCSServerBot, no discord.

A nomination passes when the vote is unanimous; a pilot whose nominations pass
`strikes` times within `window_days` of the first one is reported to the
generals. Miss the window and the count starts again.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

OPEN, PASSED, REJECTED, EXPIRED = 'open', 'passed', 'rejected', 'expired'


def outcome(votes: dict[int, bool], eligible: set[int], *, closed: bool,
            min_votes: int = 2, require_all: bool = False) -> str:
    """
    votes     voter id -> True (yay) / False (nay), eligible voters' only
    eligible  who may vote: every general, less the nominator and the nominee
    closed    the voting time is up

    One nay rejects at once: unanimity can no longer be reached. Every
    eligible general voting yay passes at once. When time is up, the yays pass
    if there are at least `min_votes` of them -- or, with `require_all`, only
    if nobody stayed silent.
    """
    cast = {v: y for v, y in votes.items() if v in eligible}
    if any(not y for y in cast.values()):
        return REJECTED
    yays = len(cast)
    if eligible and yays == len(eligible) and yays >= min(min_votes, len(eligible)):
        return PASSED
    if not closed:
        return OPEN
    if require_all:
        return EXPIRED
    return PASSED if yays >= max(1, min_votes) else EXPIRED


@dataclass
class Strike:
    count: int            # passed nominations in this run, after this one
    started_at: datetime  # when the run's first nomination passed
    complete: bool        # count reached `strikes`: report it, then start again
    reset: bool           # the previous run had run out and was dropped


def add_strike(started_at: Optional[datetime], count: int, now: datetime,
               window_days: int = 30, strikes: int = 3) -> Strike:
    """A nomination just passed. `started_at`/`count` are the pilot's run so far."""
    reset = False
    if started_at is None or count <= 0:
        started_at, count = now, 0
    elif now - started_at > timedelta(days=window_days):
        started_at, count, reset = now, 0, True
    count += 1
    return Strike(count, started_at, count >= strikes, reset)


def window_ends(started_at: datetime, window_days: int = 30) -> datetime:
    return started_at + timedelta(days=window_days)


def lapsed(started_at: Optional[datetime], now: datetime, window_days: int = 30) -> bool:
    return started_at is not None and now - started_at > timedelta(days=window_days)
