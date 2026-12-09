"""
jsh_tasking's logic with no Discord or DCSServerBot imports, so it can be
unit-tested in the container: the weekly schedule, and turning the stored
tasking plus its sign-ups into embed text.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Optional

WEEKDAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']

#: Support roles always offered in the sign-up menu, next to the modules.
SUPPORT_ROLES = ['GCI', 'Blue Tactical Commander', 'Package Planner']

DEFAULT_MARKERS = {'tentative': '*', 'multiple': '+', 'winglead': '★'}

#: Discord's own limits for an embed.
FIELD_VALUE_MAX = 1024
DESCRIPTION_MAX = 4096
FIELDS_MAX = 25
TOTAL_MAX = 6000


# ------------------------------------------------------------------ schedule
@dataclass(frozen=True)
class Slot:
    """A weekly moment, e.g. MON 19:00 UTC."""
    weekday: int
    at: time

    @classmethod
    def parse(cls, text: str) -> 'Slot':
        """'MON 19:00' -> Slot(0, 19:00). Raises ValueError on anything else."""
        parts = str(text).strip().upper().split()
        if len(parts) != 2 or parts[0][:3] not in WEEKDAYS:
            raise ValueError(f"schedule entry must look like 'MON 19:00', not {text!r}")
        hh, mm = parts[1].split(':')
        return cls(WEEKDAYS.index(parts[0][:3]), time(int(hh), int(mm)))

    def in_week(self, week: date) -> datetime:
        """This slot's UTC moment in the week that starts on Monday `week`."""
        return datetime.combine(week + timedelta(days=self.weekday), self.at, tzinfo=timezone.utc)


def week_of(now: datetime) -> date:
    """The Monday (UTC) of the week `now` falls in."""
    now = now.astimezone(timezone.utc)
    return now.date() - timedelta(days=now.weekday())


def due(now: datetime, slot: Slot, done: bool, grace: timedelta) -> bool:
    """
    True when this week's `slot` has passed, has not run yet, and is no more
    than `grace` late. The grace keeps a bot that was down on Thursday from
    sending Thursday's reminder on Saturday.
    """
    if done:
        return False
    moment = slot.in_week(week_of(now))
    return moment <= now <= moment + grace


# ------------------------------------------------------------------- signups
@dataclass
class Pilot:
    discord_id: int
    name: str
    roles: list[str] = field(default_factory=list)
    taskings: list[str] = field(default_factory=list)
    tentative: bool = False
    declined: bool = False


def label(p: Pilot, markers: dict, leads: dict[str, int]) -> str:
    """'Curse [SEAD★/DEAD] * +' -- name, taskings (winglead marked on the
    one led), then the markers that apply."""
    text = p.name
    if p.taskings:
        text += " [" + "/".join(t + (markers['winglead'] if leads.get(t) == p.discord_id else '')
                               for t in p.taskings) + "]"
    if p.tentative:
        text += f" {markers['tentative']}"
    if len(p.roles) > 1:
        text += f" {markers['multiple']}"
    return text


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + '…'


def column(names: list[str]) -> str:
    return clip('\n'.join(names), FIELD_VALUE_MAX) if names else 'No signups yet'


@dataclass
class Tasking:
    """The admin-editable body. Carried over week to week until edited."""
    title: str = 'Weekly Tasking'
    subtitle: str = ''
    situation: str = ''
    objectives: str = ''
    notes: str = ''
    time: Optional[int] = None          # unix seconds, UTC
    map: str = ''
    mods: str = ''
    host: str = ''
    banner: str = ''
    missions: list[str] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)
    taskings: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> 'Tasking':
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


def description(t: Tasking) -> str:
    parts = []
    if t.subtitle:
        parts.append(f"**{t.subtitle}**")
    for head, body in (('SITUATION', t.situation), ('OUR MAIN OBJECTIVE(S)', t.objectives),
                       ('NOTES', t.notes)):
        if body:
            parts.append(f"**{head}**\n{body}")
    return clip('\n\n'.join(parts), DESCRIPTION_MAX)


def fields(t: Tasking, pilots: Iterable[Pilot], leads: dict[str, int], markers: dict,
           intel: list[tuple[str, str]]) -> list[tuple[str, str, bool]]:
    """(name, value, inline) for every field, in display order, within Discord's limits."""
    markers = {**DEFAULT_MARKERS, **(markers or {})}
    pilots = list(pilots)
    active = [p for p in pilots if not p.declined]
    out: list[tuple[str, str, bool]] = []

    if t.time:
        out.append(('Time', f"<t:{int(t.time)}:F> (<t:{int(t.time)}:R>)", False))
    out.append(('Map', t.map or '—', True))
    out.append(('Required Mods', t.mods or '—', True))
    out.append(('Host', t.host or '—', True))
    if t.missions:
        out.append(('Missions', clip(' • '.join(t.missions), FIELD_VALUE_MAX), False))
    if t.taskings:
        lead_lines = [f"{task}: " + next((p.name for p in active if leads.get(task) == p.discord_id), '—')
                      for task in t.taskings]
        out.append((f"Taskings / Winglead {markers['winglead']}", column(lead_lines), False))

    # Unused modules are skipped to keep the embed under 25 fields.
    flown = False
    for role in t.modules:
        names = [label(p, markers, leads) for p in active if role in p.roles]
        if names:
            out.append((f"{role} ({len(names)})", column(names), True))
            flown = True
    if flown:
        # A blank full-width field ends the aircraft row, so the support roles
        # always start a row of their own instead of sharing one with a jet.
        out.append(('\u200b', '\u200b', False))
    # Support roles always show, as on the original board.
    for role in SUPPORT_ROLES:
        names = [label(p, markers, leads) for p in active if role in p.roles]
        out.append((f"{role} ({len(names)})", column(names), True))

    tentative = [p.name for p in active if p.tentative]
    if tentative:
        out.append(('Tentative', column(tentative), False))
    declined = [p.name for p in pilots if p.declined]
    if declined:
        out.append(('Declined', column(declined), False))
    if intel:
        out.append(('Intel', clip('\n'.join(f"[{n}]({u})" for n, u in intel), FIELD_VALUE_MAX), False))
    out.append(('\u200b', f"{markers['tentative']} = Tentative, {markers['multiple']} = Multiple roles, "
                    f"{markers['winglead']} = Winglead", False))

    # Keep inside 25 fields: drop the least important (the end) first.
    if len(out) > FIELDS_MAX:
        out = out[:FIELDS_MAX - 1] + [out[-1]]
    return out


def embed_size(title: str, desc: str, flds: list[tuple[str, str, bool]]) -> int:
    return len(title) + len(desc) + sum(len(n) + len(v) for n, v, _ in flds)


def role_ids(text: Optional[str]) -> list[int]:
    """Role IDs from what a user types: '<@&123…> <@&456…>', '123…, 456…', or a mix.
    Order kept, duplicates dropped."""
    import re
    out = []
    for m in re.finditer(r'<@&(\d{15,20})>|\b(\d{15,20})\b', text or ''):
        rid = int(m.group(1) or m.group(2))
        if rid not in out:
            out.append(rid)
    return out


def role_mentions(ids: Iterable[int]) -> str:
    return ' '.join(f"<@&{int(i)}>" for i in ids)


def parse_when(text: str) -> int:
    """'2026-12-15 19:00' (UTC) -> unix seconds."""
    dt = datetime.strptime(text.strip(), '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
    return int(dt.timestamp())
