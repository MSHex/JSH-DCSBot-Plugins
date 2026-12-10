"""
The congratulation cards AwardAutomation posts for every Logbook award and
qualification, however it was given: by a rule here, by jsh_cq or jsh_awards,
by the Logbook's own automatic grants, or by an admin's command.

Pure: no discord, no database. The cog turns a card into an embed.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

#: Under every card when the pilot can switch the ping off (jsh_ranks' command).
PING_HINT = "Don't want the ping? /rankup-ping off"


@dataclass
class Card:
    title: str
    description: str
    fields: list[tuple[str, str]] = field(default_factory=list)
    thumbnail: Optional[str] = None        # the medal's image
    ribbon: Optional[tuple[str, list]] = None   # (award name, ribbon colours) to draw under it
    footer: Optional[str] = None


def short_date(value: datetime) -> str:
    """'21 Apr 27', as the Logbook card writes dates."""
    return f"{value:%d %b %y}"


def award_card(*, pilot: str, mention: Optional[str], award: str, citation: Optional[str] = None,
               credits: Optional[int] = None, granted_by: Optional[str] = None,
               image_url: Optional[str] = None, ribbon_colors: Optional[list] = None,
               repeat: int = 1, ping_hint: bool = False) -> Card:
    """
    'Awarded the Distinguished Service Medal': the pilot named (and pinged by
    the caller), the citation, the credits it paid, who gave it if a person
    did, the medal on the right and its ribbon underneath.
    """
    who = mention or f"**{pilot}**"
    times = f" for the {ordinal(repeat)} time" if repeat > 1 else ''
    lines = [f"Congratulations {who}, awarded the **{award}**{times}! 🎉"]
    if citation:
        lines.append(f"*{citation.strip()}*")
    fields = []
    if credits:
        fields.append(('Credits', f"+{credits:,}"))
    if granted_by:
        fields.append(('Awarded by', granted_by))
    return Card(title=f"🏅 Awarded the {award}", description='\n\n'.join(lines), fields=fields,
                thumbnail=image_url or None, ribbon=(award, ribbon_colors) if ribbon_colors else None,
                footer=PING_HINT if ping_hint else None)


def qualification_card(*, pilot: str, mention: Optional[str], qualification: str,
                       expires_at: Optional[datetime] = None, granted_by: Optional[str] = None,
                       description: Optional[str] = None, aircraft: Optional[str] = None,
                       renewed: bool = False, ping_hint: bool = False) -> Card:
    """'Qualified: AAR', with what it's for, until when, and who signed it off."""
    who = mention or f"**{pilot}**"
    verb = 'is qualified again' if renewed else 'is now qualified'
    lines = [f"Congratulations {who}, {verb}: **{qualification}**! 🎓"]
    if description:
        lines.append(f"*{description.strip()}*")
    fields = []
    if aircraft:
        fields.append(('Aircraft', aircraft))
    fields.append(('Valid until', short_date(expires_at) if expires_at else 'No expiry'))
    if granted_by:
        fields.append(('Signed off by', granted_by))
    return Card(title=f"🎓 Qualified: {qualification}", description='\n\n'.join(lines), fields=fields,
                footer=PING_HINT if ping_hint else None)


def ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th, 11th, 21st."""
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}" + {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')


def too_old(granted_at: datetime, now: datetime, lookback_hours: float) -> bool:
    """Grants older than the look-back are recorded but not announced: the bot
    was down, or this is the first start, and a flood of old news helps nobody."""
    if isinstance(granted_at, str):
        granted_at = datetime.fromisoformat(granted_at)
    if granted_at.tzinfo is None:
        granted_at = granted_at.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now - granted_at > timedelta(hours=lookback_hours)
