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
SUPPORT_ROLES = ['GCI', 'Blue Tactical Commander', 'Game Master']

DEFAULT_MARKERS = {'unsure': '*', 'multiple': '+', 'winglead': '★'}

#: Aircraft one pilot can sign up with in one go: one tasking menu per
#: aircraft, and Discord allows four menus above the Submit button.
MAX_AIRCRAFT = 4


def markers_of(*layers: Optional[dict]) -> dict:
    """Merge marker settings, oldest first. `tentative` is the pre-1.2 name of `unsure`."""
    out = dict(DEFAULT_MARKERS)
    for layer in layers:
        layer = dict(layer or {})
        if 'tentative' in layer and 'unsure' not in layer:
            layer['unsure'] = layer['tentative']
        layer.pop('tentative', None)
        out.update({k: v for k, v in layer.items() if v})
    return out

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
    #: Each role signed up for -> the taskings flown in it. Support roles
    #: (GCI, ...) carry none.
    roles: dict[str, list[str]] = field(default_factory=dict)
    unsure: bool = False
    declined: bool = False

    @property
    def taskings(self) -> list[str]:
        """Every tasking across this pilot's aircraft, first seen first."""
        out: list[str] = []
        for tasks in self.roles.values():
            out += [t for t in tasks if t not in out]
        return out


def label(p: Pilot, markers: dict, leads: dict[str, int], role: Optional[str] = None) -> str:
    """'Curse [DEAD★/Strike] * +' -- name, the taskings flown in `role` (the
    winglead marked on the one led), then the markers that apply."""
    text = p.name
    tasks = p.roles.get(role, []) if role else p.taskings
    if tasks:
        text += " [" + "/".join(t + (markers['winglead'] if leads.get(t) == p.discord_id else '')
                               for t in tasks) + "]"
    if p.unsure:
        text += f" {markers['unsure']}"
    if len(p.roles) > 1:
        text += f" {markers['multiple']}"
    return text


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + '…'


#: Starts every pilot in an aircraft or support column, so an entry that
#: wraps onto a second line still reads as one pilot.
BULLET = '• '


def column(names: list[str]) -> str:
    return clip('\n'.join(names), FIELD_VALUE_MAX) if names else 'No signups yet'


@dataclass
class Tasking:
    """The admin-editable body of one event. Carried over week to week until edited."""
    title: str = 'Weekly Tasking'
    subtitle: str = ''
    situation: str = ''
    objectives: str = ''
    notes: str = ''
    time: Optional[int] = None          # unix seconds, UTC; a Discord event's start wins
    event_url: str = ''                 # set at render time from the Discord event
    map: str = ''
    banner: str = ''
    missions: list[str] = field(default_factory=list)
    fixed_wing: list[str] = field(default_factory=list)
    rotary_wing: list[str] = field(default_factory=list)
    taskings: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> 'Tasking':
        d = dict(d or {})
        # Up to 1.1 every aircraft was in one `modules` list.
        if 'modules' in d and not d.get('fixed_wing') and not d.get('rotary_wing'):
            d['fixed_wing'] = d['modules']
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})

    @property
    def aircraft(self) -> list[str]:
        return list(self.fixed_wing) + [m for m in self.rotary_wing if m not in self.fixed_wing]


#: A mission's briefing: a subtitle and up to this many sections, which is
#: what one Discord form (5 boxes) can edit at once.
MAX_SECTIONS = 4


def parse_section(text: str) -> Optional[dict]:
    """A form box -> {'heading', 'text'}: the first line is the heading, the
    rest the text. Empty -> None (the section is removed)."""
    text = (text or '').strip('\n')
    if not text.strip():
        return None
    head, _, body = text.partition('\n')
    return {'heading': head.strip(), 'text': body.strip('\n')}


def section_box(section: dict) -> str:
    """The reverse of parse_section, to prefill the form."""
    return (section.get('heading') or '') + ('\n' + section['text'] if section.get('text') else '')


def mission_briefing(mission: dict, named: bool = False) -> str:
    """One mission's briefing in Discord markdown: subtitle, then each
    section as a bold heading over its text (as on the BLACK HORSE post)."""
    parts = []
    if named:
        parts.append(f"__**{mission['name']}**__")
    if mission.get('subtitle'):
        parts.append(f"**{mission['subtitle']}**")
    for sec in mission.get('sections') or []:
        head, body = sec.get('heading', '').strip(), sec.get('text', '').strip()
        parts.append('\n'.join(x for x in (f"**{head}**" if head else '', body) if x))
    return '\n\n'.join(p for p in parts if p)


def description(t: Tasking, missions: Iterable[dict] = ()) -> str:
    """The post's description: any pre-1.6 event briefing, then the briefing
    of each mission chosen for the event, in the event's order."""
    parts = []
    if t.subtitle:
        parts.append(f"**{t.subtitle}**")
    for head, body in (('SITUATION', t.situation), ('OUR MAIN OBJECTIVE(S)', t.objectives),
                       ('NOTES', t.notes)):
        if body:
            parts.append(f"**{head}**\n{body}")
    missions = list(missions)
    parts += [mission_briefing(m, named=len(missions) > 1) for m in missions]
    return clip('\n\n'.join(p for p in parts if p), DESCRIPTION_MAX)


def legacy_briefing(body: dict) -> Optional[dict]:
    """A pre-1.6 event briefing as a mission's {subtitle, sections}, or None."""
    sections = [{'heading': h, 'text': body[k]} for k, h in (
        ('situation', 'SITUATION'), ('objectives', 'OUR MAIN OBJECTIVE(S)'), ('notes', 'NOTES')) if body.get(k)]
    if not sections and not body.get('subtitle'):
        return None
    return {'subtitle': body.get('subtitle') or '', 'sections': sections}


BREAK = ('\u200b', '\u200b', False)


def fields(t: Tasking, pilots: Iterable[Pilot], leads: dict[str, int], markers: dict,
           intel: list[tuple[str, str]]) -> list[tuple[str, str, bool]]:
    """(name, value, inline) for every field, in display order, within Discord's limits."""
    markers = markers_of(markers)
    pilots = list(pilots)
    active = [p for p in pilots if not p.declined]
    out: list[tuple[str, str, bool]] = []

    if t.time:
        when = f"<t:{int(t.time)}:F> (<t:{int(t.time)}:R>)"
        out.append(('Time', when + (f" — [Event]({t.event_url})" if t.event_url else ''), False))
    if t.map:
        out.append(('Map', t.map, False))
    if t.missions:
        out.append(('Missions', clip(' • '.join(t.missions), FIELD_VALUE_MAX), False))
    if t.taskings:
        lead_lines = [f"{task}: " + next((p.name for p in active if leads.get(task) == p.discord_id), '—')
                      for task in t.taskings]
        out.append((f"Taskings / Winglead {markers['winglead']}", column(lead_lines), False))

    # Fixed wing, then rotary wing, each group on its own rows. Unused
    # aircraft are skipped to keep the embed under 25 fields.
    for group in (t.fixed_wing, t.rotary_wing):
        flown = False
        for role in group:
            names = [BULLET + label(p, markers, leads, role) for p in active if role in p.roles]
            if names:
                out.append((f"{role} ({len(names)})", column(names), True))
                flown = True
        if flown:
            out.append(BREAK)
    # Support roles always show, as on the original board.
    for role in SUPPORT_ROLES:
        names = [BULLET + label(p, markers, leads, role) for p in active if role in p.roles]
        out.append((f"{role} ({len(names)})", column(names), True))

    unsure = [p.name for p in active if p.unsure]
    if unsure:
        out.append(('Unsure', column(unsure), False))
    declined = [p.name for p in pilots if p.declined]
    if declined:
        out.append(('Declined', column(declined), False))
    if intel:
        out.append(('Intel', clip('\n'.join(f"[{n}]({u})" for n, u in intel), FIELD_VALUE_MAX), False))
    out.append(('\u200b', f"{markers['unsure']} = Unsure, {markers['multiple']} = Multiple roles, "
                    f"{markers['winglead']} = Winglead", False))

    # Keep inside 25 fields: drop the least important (the end) first.
    if len(out) > FIELDS_MAX:
        out = out[:FIELDS_MAX - 1] + [out[-1]]
    return out


def taskings_for(aircraft: str, t: Tasking, capabilities: Optional[dict] = None) -> list[str]:
    """The event's taskings this aircraft can fly, in the event's order. An
    aircraft missing from `capabilities` can fly every one."""
    able = (capabilities or {}).get(aircraft)
    if able is None:
        return list(t.taskings)
    able = {str(x).casefold() for x in able}
    return [x for x in t.taskings if x.casefold() in able]


def unknown_aircraft_taskings(picked: dict[str, list[str]], t: Tasking,
                              capabilities: Optional[dict] = None) -> list[str]:
    """Aircraft or taskings in a sign-up that the event no longer offers, or
    that the aircraft cannot fly ('Mi-24P: CAP')."""
    bad = [a for a in picked if a not in t.aircraft]
    for aircraft, tasks in picked.items():
        able = taskings_for(aircraft, t, capabilities)
        bad += [x if x not in t.taskings else f"{aircraft}: {x}" for x in tasks if x not in able]
    return bad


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
