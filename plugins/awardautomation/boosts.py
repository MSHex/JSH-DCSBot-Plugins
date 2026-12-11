"""
Server-boost medals: pure helpers, no discord and no database.

Discord tells a bot two things about boosting: a "X just boosted the server!"
system message for every new boost, and `member.premium_since`, when the
member's current unbroken run of boosting began (None once every boost has
lapsed). It has no per-member boost count and posts nothing when a boost
lapses. So a member's boosts are the boost messages they posted since their
`premium_since`; all of them lapsing resets that to nothing.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

#: A boost message can land a little before premium_since is stamped.
SLACK = timedelta(minutes=10)


@dataclass(frozen=True)
class Tier:
    boosts: int
    award: str          # Logbook award name, or its ID as text
    credits: int

    @property
    def rule_key(self) -> str:
        return f"boost:{self.boosts}"


DEFAULT_TIERS = (Tier(2, 'Meritorious Service Medal', 2000), Tier(4, 'Legion of Merit', 3000))


def parse_tiers(raw) -> list[Tier]:
    if not raw:
        return list(DEFAULT_TIERS)
    tiers = [Tier(int(t['boosts']), str(t['award']), max(0, int(t.get('credits', 0)))) for t in raw]
    return sorted(tiers, key=lambda t: t.boosts)


def boosts_in_message(content: Optional[str]) -> int:
    """Buying several at once posts one message whose content is the number."""
    content = (content or '').strip()
    return int(content) if content.isdigit() and int(content) > 0 else 1


def _utc(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def boost_count(messages: Iterable[tuple[datetime, int]], premium_since: Optional[datetime]) -> int:
    """Boosts in the current run: messages (posted_at, boosts) since premium_since."""
    if premium_since is None:
        return 0
    start = _utc(premium_since) - SLACK
    return max(1, sum(n for at, n in messages if _utc(at) >= start))


def tiers_due(count: int, tiers: Iterable[Tier]) -> set[str]:
    """Rule keys of every tier `count` boosts reaches: 4 boosts hold both medals."""
    return {t.rule_key for t in tiers if count >= t.boosts}
