"""
jsh_tasking's logic with no Discord or DCSServerBot imports, so it can be
unit-tested in the container: the weekly schedule, and turning the stored
tasking plus its sign-ups into embed text.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Optional

WEEKDAYS = ['MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT', 'SUN']

#: Support roles always offered in the sign-up menu, next to the modules.
SUPPORT_ROLES = ['GCI', 'Blue Tactical Commander', 'Game Master']

#: `winglead` marks a flight's lead (seat 1); the key keeps its pre-1.8 name
#: so a configured marker still applies.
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


def label(p: Pilot, markers: dict, role: Optional[str] = None) -> str:
    """'Curse [DEAD/Strike] * +' -- name, the taskings flown in `role`, then
    the markers that apply."""
    text = p.name
    tasks = p.roles.get(role, []) if role else p.taskings
    if tasks:
        text += " [" + "/".join(tasks) + "]"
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


# ------------------------------------------------------------------- flights
#: Seats in a flight: 1-1 lead, 1-2 wingman, 1-3 element lead, 1-4 element wingman.
MAX_SEATS = 4

#: Callsign pools by primary role. The yaml's `flights.pools` replaces a role's
#: list; roles it doesn't name keep these. Traditional USAF/USN/USMC/Army
#: callsigns, without DCS's AI AWACS and tanker names, brevity words or JSH's
#: squadron names.
DEFAULT_POOLS = {
    'CAP': ['Eagle', 'Raptor', 'Hunter', 'Phantom', 'Ghostrider', 'Victory', 'Cobra', 'Fang', 'Vegas',
            'Cylon', 'Bengal', 'Falcon'],
    'Escort': ['Saber', 'Knight', 'Shield', 'Guardian', 'Lancer', 'Pistol', 'Razor', 'Spear', 'Bullet',
               'Ghost', 'Banshee', 'Bobcat'],
    'SEAD': ['Weasel', 'Wild', 'Stinger', 'Venom', 'Brat', 'Harley', 'Psycho', 'Tiger', 'Ringo', 'Sluggo',
             'Tron', 'Zapper'],
    'DEAD': ['Reaper', 'Hammer', 'Maul', 'Anvil', 'Axe', 'Brutus', 'Havoc', 'Doom', 'Crunch', 'Digger'],
    'Strike': ['Iron', 'Raider', 'Rocket', 'Brick', 'Dice', 'Pecos', 'Gamble', 'Sword', 'Dude', 'Chief',
               'Thunder', 'Bolt'],
    'CAS': ['Hawg', 'Boar', 'Tusk', 'Cannon', 'Bronco', 'Duster', 'Warthog', 'Devil', 'Bulldog', 'Death', 'Cuda'],
    'Recon': ['Nail', 'Covey', 'Misty', 'Snoop', 'Hoover', 'Topcat', 'Pinyon', 'Argus', 'Aspen', 'Cobalt'],
    'Logistics': ['Herky', 'Reach', 'Boxcar', 'Atlas', 'Hook', 'Pegasus', 'Workhorse', 'Mover', 'Outlaw',
                  'Summit', 'Camel', 'Wombat'],
    'CSAR': ['Jolly', 'Pedro', 'Sandy', 'King', 'Kingfish', 'Dustoff', 'Fever', 'Tarzan', 'Angel', 'Pararescue'],
    'Attack helicopters': ['Apache', 'Gunslinger', 'Palehorse', 'Gunfighter', 'Scarface', 'Vengeance',
                           'Mongoose', 'Crazyhorse', 'Bootleg', 'Sioux'],
    'GCI': ['Red Crown', 'Chalice', 'Disco', 'Bandsaw', 'Sentry', 'Goliath', 'Showtime', 'Baron', 'Scout',
            'Checkmate', 'Backstop', 'Watchdog'],
}
#: Tasking names that mean the same pool.
POOL_ALIASES = {'logi': 'Logistics', 'logistic': 'Logistics', 'awacs': 'GCI'}
#: A helicopter flight with one of these primary roles is an attack-helicopter flight.
ROTARY_COMBAT = {'cas', 'dead', 'escort', 'recon'}


def pools_of(configured: Optional[dict]) -> dict[str, list[str]]:
    """The default pools with the yaml's lists laid over them, by role."""
    out = {k: list(v) for k, v in DEFAULT_POOLS.items()}
    for role, names in (configured or {}).items():
        names = [str(n).strip() for n in (names or []) if str(n).strip()]
        if names:
            match = next((k for k in out if k.casefold() == str(role).casefold()), str(role))
            out[match] = names
    return out


def pool_for(primary: str, rotary: bool, pools: dict[str, list[str]]) -> list[str]:
    """The callsigns a flight with this primary role draws from; [] if none."""
    by_key = {k.casefold(): v for k, v in pools.items()}
    key = str(primary).casefold()
    if rotary and key in ROTARY_COMBAT and by_key.get('attack helicopters'):
        return by_key['attack helicopters']
    key = POOL_ALIASES.get(key, primary).casefold()
    return list(by_key.get(key) or [])


def next_number(name: str, used: Iterable[tuple[str, int]]) -> int:
    """The first flight number not yet used with this name in the event."""
    taken = {n for c, n in used if c.casefold() == name.casefold()}
    number = 1
    while number in taken:
        number += 1
    return number


def draw_callsign(pool: list[str], used: Iterable[tuple[str, int]],
                  rng: random.Random = random) -> Optional[tuple[str, int]]:
    """A random name no flight in the event uses yet, numbered 1; once every
    name is taken, a random name with its next number. None for an empty pool."""
    if not pool:
        return None
    used = list(used)
    names = {c.casefold() for c, _ in used}
    fresh = [n for n in pool if n.casefold() not in names]
    name = rng.choice(fresh or pool)
    return name, next_number(name, used)


#: The last word of a module name that makes it one crew position of a
#: multicrew aircraft: "AH-64D CPG" is the CPG seat of the AH-64D.
CREW_WORDS = {'pilot', 'cpg', 'rio', 'wso', 'gunner', 'operator', 'navigator', 'nav', 'copilot', 'co-pilot'}


def crew_of(module: str, multicrew: Optional[dict] = None) -> tuple[str, str]:
    """(aircraft, crew position) for a module: ('AH-64D', 'CPG') for
    'AH-64D CPG', ('F-16C', '') for a single-seater. The yaml's `multicrew`
    ({aircraft: [modules]}) wins; otherwise a trailing crew word is recognised."""
    for base, modules in (multicrew or {}).items():
        if module in (modules or []):
            position = module[len(base):].strip() if module.startswith(str(base)) else ''
            return str(base), position or module
    head, _, last = module.rpartition(' ')
    if head and last.casefold() in CREW_WORDS:
        return head, last
    return module, ''


def crew_positions(base: str, t: 'Tasking', multicrew: Optional[dict] = None) -> list[str]:
    """Every crew position the event offers for an aircraft, in its order."""
    return [crew_of(m, multicrew)[1] for m in t.aircraft
            if crew_of(m, multicrew)[0] == base and crew_of(m, multicrew)[1]]


@dataclass
class Seat:
    """One pilot in a flight. `seat` is the aircraft's place (1-4); a
    multicrew aircraft's crew share one seat, each in their own `position`."""
    seat: int
    discord_id: int
    name: str
    aircraft: str                       # the module signed up with, e.g. "AH-64D CPG"
    position: str = ''                  # "" for a single-seater
    closed: bool = False                # a pilot who flies without a human back-seater


@dataclass
class Flight:
    id: int
    taskings: list[str]
    primary: str
    callsign: str
    number: int
    similar: bool
    seats: list[Seat] = field(default_factory=list)
    multicrew: Optional[dict] = None
    radio: str = ''                     # intraflight frequency or channel, set by the lead

    def type_of(self, s: Seat) -> str:
        return crew_of(s.aircraft, self.multicrew)[0]

    @property
    def slots(self) -> dict[int, list[Seat]]:
        """Aircraft seat -> its crew. A flight is full at four aircraft, not
        four pilots: two crewed AH-64Ds take two seats."""
        out: dict[int, list[Seat]] = {}
        for s in sorted(self.seats, key=lambda s: s.seat):
            out.setdefault(s.seat, []).append(s)
        return out

    @property
    def lead(self) -> Optional[Seat]:
        """The flight lead: in the first aircraft, its pilot if it has one."""
        if not self.slots:
            return None
        crew = self.slots[min(self.slots)]
        return next((s for s in crew if s.position.casefold() == 'pilot'), crew[0])

    @property
    def aircraft(self) -> Optional[str]:
        """The type a Similar flight takes: its lead's."""
        return self.type_of(self.lead) if self.lead else None

    @property
    def open(self) -> int:
        return MAX_SEATS - len(self.slots)

    @property
    def roles(self) -> list[str]:
        """Taskings with the primary role first."""
        return [self.primary] + [x for x in self.taskings if x != self.primary]

    def has(self, discord_id: int) -> bool:
        return any(s.discord_id == discord_id for s in self.seats)

    def title(self) -> str:
        kind = f"{self.aircraft} only" if self.similar and self.aircraft else ('mixed' if not self.similar else '')
        return ' · '.join(x for x in (f"{self.callsign} {self.number}", '/'.join(self.roles), kind) if x)


#: The longest radio entry the lead may type: "251.000 MHz CH 126".
RADIO_MAX = 20
RADIO_MHZ = (30.0, 400.0)
RADIO_CHANNELS = (1, 126)


def parse_radio(text: str) -> str:
    """
    A flight's intraflight radio, tidied to '251.000 MHz', 'CH 12', or both
    ('251.000 MHz · CH 12'). A frequency is 30-400 MHz with up to three
    decimals; a channel is 1-126. A decimal point or 'MHz' marks a frequency,
    'CH' a channel; a bare whole number is a channel up to 126 and a
    frequency above. '' clears it. Raises ValueError for anything else.
    """
    import re
    raw = (text or '').strip()
    if not raw:
        return ''
    if len(raw) > RADIO_MAX:
        raise ValueError(f"at most {RADIO_MAX} characters, like 251.000 MHz, CH 12, or 251.000 MHz CH 12")
    hint = "a frequency like 251.000 MHz (30–400), a channel like CH 12 (1–126), or both"
    mhz, channel = None, None
    rest = re.sub(r'(\d),(\d)', r'\1.\2', raw)          # 251,5 is a decimal comma
    m = re.search(r'(?i)\b(?:ch(?:an(?:nel)?)?\s*(\d{1,3})|(\d{1,3})\s*ch)\b', rest)
    if m:
        channel = int(m.group(1) or m.group(2))
        rest = (rest[:m.start()] + ' ' + rest[m.end():])
    rest = re.sub(r'[\s/·,|-]+', ' ', rest).strip()
    if rest:
        f = re.fullmatch(r'(?i)(\d{1,3})(?:\.(\d{1,3}))?\s*(mhz)?', rest)
        if not f:
            raise ValueError(hint)
        whole, frac, unit = int(f.group(1)), f.group(2), f.group(3)
        if frac is None and not unit and channel is None and whole <= RADIO_CHANNELS[1]:
            channel = whole                       # a bare number up to 126: a channel
        else:
            value = whole + int((frac or '0').ljust(3, '0')) / 1000
            if not RADIO_MHZ[0] <= value <= RADIO_MHZ[1]:
                raise ValueError(f"a frequency between {RADIO_MHZ[0]:.3f} and {RADIO_MHZ[1]:.3f} MHz")
            mhz = f"{whole}.{(frac or '').ljust(3, '0')} MHz"
    if channel is not None and not RADIO_CHANNELS[0] <= channel <= RADIO_CHANNELS[1]:
        raise ValueError(f"a channel between {RADIO_CHANNELS[0]} and {RADIO_CHANNELS[1]}")
    return ' · '.join(x for x in (mhz, f"CH {channel}" if channel is not None else None) if x)


def joinable_aircraft(flight: Flight, mine: Iterable[str], t: Tasking,
                      capabilities: Optional[dict], multicrew: Optional[dict] = None) -> list[str]:
    """Which of a pilot's aircraft may take a place: in a Similar flight only
    the lead's type, an aircraft that can fly at least one of its taskings,
    and room for it -- a free seat, or a crew position free in an aircraft of
    its type already in the flight."""
    out = []
    for module in mine:
        base, _ = crew_of(module, multicrew)
        if flight.similar and flight.aircraft and base != flight.aircraft:
            continue
        if not set(taskings_for(module, t, capabilities)) & set(flight.taskings):
            continue
        if seat_for(flight, module, multicrew) is not None:
            out.append(module)
    return out


def seat_for(flight: Flight, module: str, multicrew: Optional[dict] = None) -> Optional[int]:
    """Where a module goes. A crew position joins the first aircraft of its
    type that lacks it (the back seat of the lead's AH-64D before a second
    AH-64D). Otherwise the free seat that keeps one type per element where
    possible (1-1/1-2, 1-3/1-4). None when there's no room."""
    base, position = crew_of(module, multicrew)
    slots = flight.slots
    if position:
        for n, crew in slots.items():
            if (flight.type_of(crew[0]) == base and position not in {c.position for c in crew}
                    and not any(c.closed for c in crew)):
                return n
    taken = {n: flight.type_of(crew[0]) for n, crew in slots.items()}
    free = [n for n in range(1, MAX_SEATS + 1) if n not in taken]
    if not free:
        return None

    def score(n: int) -> tuple[int, int]:
        partner = n + 1 if n % 2 else n - 1
        if partner not in taken:
            return 1, n                          # an empty element
        return (0 if taken[partner] == base else 2), n
    return min(free, key=score)


def flight_text(f: Flight, t: Tasking, capabilities: Optional[dict], markers: dict) -> str:
    """One flight, an aircraft per line: '1-1 ★ Red — F-16C'; a crewed
    aircraft as '1-1 ★ Curse (Pilot) · Fred (CPG) — AH-64D', with a crew
    position nobody has taken shown open; the part an aircraft flies when it
    can't fly them all ('— JF-17 [CAP]'); then the open seats."""
    lines = [f"Radio: **{f.radio}**"] if f.radio else []
    lead = f.lead
    for n, crew in f.slots.items():
        base = f.type_of(crew[0])
        order = crew_positions(base, t, f.multicrew)
        crew = sorted(crew, key=lambda c: order.index(c.position) if c.position in order else len(order))
        names = []
        for c in crew:
            names.append((f"{markers['winglead']} " if c is lead else '') + c.name
                         + (f" ({c.position})" if c.position else ''))
        missing = [p for p in crew_positions(base, t, f.multicrew) if p not in {c.position for c in crew}]
        if any(c.closed for c in crew):
            names.append('*crew closed*')
        elif crew[0].position:
            names += [f"*{p} open*" for p in missing]
        text = f"{f.number}-{n} " + ' · '.join(names)
        if not f.similar:
            text += f" — {base}"
        flown = set()
        for c in crew:
            flown |= set(taskings_for(c.aircraft, t, capabilities))
        able = [x for x in f.roles if x in flown]
        if able and len(able) < len(f.roles):
            text += f" [{'/'.join(able)}]"
        lines.append(text)
    if f.open:
        lines.append(f"*{f.open} open*")
    return clip('\n'.join(lines), FIELD_VALUE_MAX)


def flight_line(f: Flight, markers: dict) -> str:
    """The compact form, when the post runs out of fields."""
    lead = f.lead.name if f.lead else '—'
    return (f"**{f.title()}** · {markers['winglead']} {lead} · {len(f.slots)}/{MAX_SEATS}"
            + (f" · {f.radio}" if f.radio else ''))


def packages(t: Tasking, flights: list[Flight], capabilities: Optional[dict], markers: dict,
             as_fields: int) -> list[tuple[str, str, bool]]:
    """The Packages section: a heading, then `as_fields` flights as their own
    columns and any others one line each."""
    aircraft = sum(len(f.slots) for f in flights)
    crew = sum(len(f.seats) for f in flights)
    # The count is the field's text, not its name: a field must have text, and
    # a blank placeholder there left an empty line under the heading.
    count = (f"{len(flights)} flight{'s' if len(flights) != 1 else ''} · {aircraft} aircraft"
             + (f" ({crew} crew)" if crew != aircraft else '')
             + f" · {sum(f.open for f in flights)} open") if flights else \
        "No flights yet: **Create flight** to start one."
    out = [('Packages', count, False)]
    for f in flights[:as_fields]:
        out.append((clip(f.title(), 256), flight_text(f, t, capabilities, markers), True))
    rest = flights[as_fields:]
    if rest:
        out.append(('More flights', clip('\n'.join(flight_line(f, markers) for f in rest), FIELD_VALUE_MAX), False))
    if flights:
        out.append(BREAK)
    return out


def fields(t: Tasking, pilots: Iterable[Pilot], flights: Iterable[Flight], markers: dict,
           intel: list[tuple[str, str]], capabilities: Optional[dict] = None) -> list[tuple[str, str, bool]]:
    """(name, value, inline) for every field, in display order, within Discord's limits.
    Flights get columns of their own while the post has fields to spare."""
    flights = list(flights)
    for shown in range(len(flights), -1, -1):
        out = _fields(t, pilots, flights, markers, intel, capabilities, shown)
        if len(out) <= FIELDS_MAX:
            return out
    # Still too many: drop the least important (the end) first, legend kept.
    return out[:FIELDS_MAX - 1] + [out[-1]]


def _fields(t: Tasking, pilots: Iterable[Pilot], flights: list[Flight], markers: dict,
            intel: list[tuple[str, str]], capabilities: Optional[dict], shown: int) -> list[tuple[str, str, bool]]:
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
    if t.taskings or flights:
        if out:
            # A blank line between the details above (Time, Map, Missions)
            # and Packages. An empty line alone is trimmed by Discord; a
            # zero-width space is not.
            name, value, inline = out[-1]
            out[-1] = (name, clip(value, FIELD_VALUE_MAX - 2) + '\n\u200b', inline)
        out += packages(t, flights, capabilities, markers, shown)

    # Fixed wing, then rotary wing, each group on its own rows. Unused
    # aircraft are skipped to keep the embed under 25 fields.
    for group in (t.fixed_wing, t.rotary_wing):
        flown = False
        for role in group:
            names = [BULLET + label(p, markers, role) for p in active if role in p.roles]
            if names:
                out.append((f"{role} ({len(names)})", column(names), True))
                flown = True
        if flown:
            out.append(BREAK)
    # Support roles always show, as on the original board.
    for role in SUPPORT_ROLES:
        names = [BULLET + label(p, markers, role) for p in active if role in p.roles]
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
                    f"{markers['winglead']} = Flight lead", False))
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
