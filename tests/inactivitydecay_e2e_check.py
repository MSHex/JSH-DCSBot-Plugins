"""
InactivityDecay end to end: the real commands.py, rules.py and notifications.py
against a real PostgreSQL holding DCSServerBot's schema and the plugin's
tables (fresh install AND the 1.3 -> 1.4 upgrade), with a fake Discord guild.

    python3 -B tests/inactivitydecay_e2e_check.py <DCSServerBot checkout> [DSN]

The plugin's clock is moved forward month by month; Discord is a set of
in-memory members and roles whose removals and DMs are recorded.
"""
import asyncio
import datetime as dt
import pathlib
import re
import subprocess
import sys
import types

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from pg_stub import Pool, lit, psql as _psql  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
BOT = pathlib.Path(sys.argv[1])
DSN = sys.argv[2] if len(sys.argv) > 2 else 'host=/var/tmp/pgtest dbname=postgres user=postgres'
DB = 'id_e2e'
DBDSN = re.sub(r'dbname=\S+', f'dbname={DB}', DSN)
psql = lambda sql: _psql(DBDSN, sql)          # noqa: E731
POOL = Pool(DBDSN)


# ------------------------------------------------------------------ discord stand-ins
class NotFound(Exception):
    pass


class Role:
    def __init__(self, id, position=1, managed=False):
        self.id, self.position, self.managed = id, position, managed

    def __ge__(self, other): return self.position >= other.position
    def __gt__(self, other): return self.position > other.position
    def is_default(self): return False


class Member:
    def __init__(self, guild, id, roles, name=None):
        self.guild, self.id, self.roles, self.bot = guild, id, list(roles), False
        self.display_name = self.name = name or f'pilot{id}'
        self.dms = []

    @property
    def top_role(self):
        return max(self.roles, key=lambda r: r.position)

    async def remove_roles(self, role, reason=None, atomic=True):
        self.roles = [r for r in self.roles if r.id != role.id]
        self.guild.removed.append((self.id, role.id))

    async def send(self, text, **k):
        self.dms.append(text)


class Channel:
    def __init__(self, guild):
        self.guild, self.sent = guild, []

    async def send(self, text, **k):
        self.sent.append(text)


class Guild:
    def __init__(self):
        self.id, self.owner_id, self.members, self.roles, self.removed = 1, 0, {}, {}, []
        bot_role = Role(999, position=100)
        self.me = types.SimpleNamespace(guild_permissions=types.SimpleNamespace(manage_roles=True),
                                        top_role=bot_role)

    def get_role(self, rid):
        return self.roles.get(rid)

    async def fetch_member(self, mid):
        if mid not in self.members:
            raise NotFound(mid)
        return self.members[mid]

    async def fetch_members(self, limit=None):
        for m in list(self.members.values()):
            yield m


def install_stubs():
    def passthrough(*a, **k):
        if len(a) == 1 and callable(a[0]) and not k:
            return a[0]
        return lambda f: f

    class Group:
        def __init__(self, *a, **k): pass
        def command(self, *a, **k): return lambda f: f

    class Plugin:
        def __init__(self, bot, eventlistener=None): self.bot = bot
        def __class_getitem__(cls, item): return cls

    class EventListener:
        def __class_getitem__(cls, item): return cls

    class _Range:
        def __class_getitem__(cls, item): return int

    class _Loop:
        def __init__(self, f): self.f = f
        def before_loop(self, f): return f

    core = types.ModuleType('core')
    core.Group, core.Plugin, core.EventListener = Group, Plugin, EventListener
    core.PluginRequiredError = RuntimeError
    core.Server = object
    core.event = lambda **k: (lambda f: f)
    core.utils = types.SimpleNamespace(app_has_role=passthrough, safe_start=lambda *a: None,
                                       safe_cancel=passthrough)
    discord = types.ModuleType('discord')
    discord.NotFound, discord.Forbidden, discord.HTTPException = NotFound, PermissionError, OSError
    discord.Interaction = discord.Member = discord.File = object
    discord.AllowedMentions = types.SimpleNamespace(none=lambda: None)
    discord.utils = types.SimpleNamespace(escape_markdown=lambda s: s, escape_mentions=lambda s: s)
    app = types.SimpleNamespace(guild_only=passthrough, describe=passthrough, Range=_Range)
    discord.app_commands = app
    ext = types.ModuleType('discord.ext')
    ext.commands = types.SimpleNamespace(Cog=types.SimpleNamespace(listener=lambda *a, **k: (lambda f: f)))
    ext.tasks = types.SimpleNamespace(loop=lambda **k: (lambda f: _Loop(f)))
    discord.ext = ext
    psycopg = types.ModuleType('psycopg')
    rows = types.ModuleType('psycopg.rows')
    rows.dict_row = object()
    ptypes = types.ModuleType('psycopg.types')
    pjson = types.ModuleType('psycopg.types.json')
    pjson.Jsonb = lambda obj: types.SimpleNamespace(obj=obj)
    psycopg.rows = rows
    sys.modules.update({'core': core, 'discord': discord, 'discord.app_commands': app,
                        'discord.ext': ext, 'discord.ext.commands': ext.commands,
                        'discord.ext.tasks': ext.tasks, 'psycopg': psycopg, 'psycopg.rows': rows,
                        'psycopg.types': ptypes, 'psycopg.types.json': pjson})
    pkg = types.ModuleType('plugins')
    pkg.__path__ = [str(REPO / 'plugins')]
    sys.modules['plugins'] = pkg


install_stubs()
import importlib  # noqa: E402
cmd = importlib.import_module('plugins.inactivitydecay.commands')

CLOCK = {'now': dt.datetime(2026, 1, 15, 12, 0)}
cmd.utcnow = lambda: CLOCK['now']
_notif = importlib.import_module('plugins.inactivitydecay.notifications')


class _FrozenDatetime(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return CLOCK['now'].replace(tzinfo=tz) if tz else CLOCK['now']


_notif.datetime = _FrozenDatetime          # warning re-checks use the same clock

PILOT, E1, E5, O3, EXEMPT = 10, 11, 15, 23, 90
CFG = {'enabled': True, 'campaign_id': 1, 'pilot_role_id': PILOT, 'e1_role_ids': [E1],
       'enlisted_role_ids': [E5], 'officer_role_ids': [O3], 'exempt_role_ids': [EXEMPT],
       'deduction_percent': 10, 'removal_months': 6, 'rollout_notice_days': 7, 'warning_days': 7,
       'notify_pilot': True, 'notify_channel': 555}


class Log:
    def __init__(self): self.lines = []
    def info(self, m, *a, **k): pass
    def warning(self, m, *a, **k): self.lines.append(m % a if a else m)
    def debug(self, *a, **k): pass

    def exception(self, m, *a, **k):
        self.lines.append((m % a if a else m) + ' :: ' + repr(sys.exc_info()[1]))


def make():
    guild = Guild()
    for rid, pos in ((PILOT, 1), (E1, 2), (E5, 3), (O3, 4), (EXEMPT, 5)):
        guild.roles[rid] = Role(rid, pos)
    channel = Channel(guild)
    p = cmd.InactivityDecay.__new__(cmd.InactivityDecay)
    p.lock, p.connections, p.ineligible = asyncio.Lock(), {}, set()
    p.log, p.apool = Log(), POOL
    p.get_config = lambda server=None: CFG
    p.bot = types.SimpleNamespace(guilds=[guild], servers={}, get_channel=lambda cid: channel if cid == 555 else None,
                                  get_user=lambda i: None, locals={})

    async def audit(*a, **k): pass
    p.bot.audit = audit
    return p, guild, channel


def fresh_db(upgrade=False):
    _psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    _psql(DSN, f'CREATE DATABASE {DB};')
    psql('CREATE EXTENSION IF NOT EXISTS btree_gist;')
    for f in ['sql/tables.sql', 'plugins/mission/db/tables.sql', 'plugins/gamemaster/db/tables.sql',
              'plugins/creditsystem/db/tables.sql']:
        subprocess.run(['/usr/lib/postgresql/16/bin/psql', DBDSN, '-X', '-q', '-f', str(BOT / f)],
                       capture_output=True)
    if upgrade:      # what a 1.3 deployment has, then the 1.4 migration
        old = subprocess.run(['git', '-C', str(REPO), 'show', 'main:plugins/inactivitydecay/db/tables.sql'],
                             capture_output=True, text=True).stdout
        psql(old)
        psql((REPO / 'plugins/inactivitydecay/db/update_v1.3.sql').read_text())
    else:
        psql((REPO / 'plugins/inactivitydecay/db/tables.sql').read_text())
    psql("INSERT INTO campaigns (id, name, start) VALUES (1, 'Dynamic', '2025-01-01');")


def pilot(guild, did, roles, points=1000, seen='2026-01-10 12:00', ucids=1):
    m = Member(guild, did, [guild.roles[r] for r in roles])
    guild.members[did] = m
    for i in range(ucids):
        ucid = f'{did:0>31}{i}'
        psql(f"INSERT INTO players (ucid, name, discord_id, manual, last_seen) VALUES ({lit(ucid)}, 'p', {did}, TRUE, {lit(seen)});")
    psql(f"INSERT INTO credits VALUES (1, '{did:0>31}0', {points});")
    return m


def points(did):
    return int(psql(f"SELECT points FROM credits WHERE player_ucid='{did:0>31}0';"))


def roles(m):
    return sorted(r.id for r in m.roles)


fails = []


def check(cond, msg):
    print(('  ok   ' if cond else '  FAIL ') + msg)
    if not cond:
        fails.append(msg)


async def month(p, n=1, day=None):
    for _ in range(n):
        CLOCK['now'] = cmd.months_after(CLOCK['now'], 1)
    if day:
        CLOCK['now'] = CLOCK['now'] + dt.timedelta(days=day)
    return await p.scan(apply=True)


async def run(upgrade):
    print(f"\n=== {'upgrade from 1.3' if upgrade else 'fresh install'} ===")
    fresh_db(upgrade)
    CLOCK['now'] = dt.datetime(2026, 1, 15, 12, 0)
    p, g, ch = make()
    off = pilot(g, 101, [PILOT, O3])                       # officer: 2 months grace
    enl = pilot(g, 102, [PILOT, E5])                       # enlisted: 1 month grace
    rookie = pilot(g, 103, [PILOT, E1])                    # E-1: removal after 1 month
    ex = pilot(g, 104, [PILOT, O3, EXEMPT])                # exempt role
    twin = pilot(g, 105, [PILOT, E5], ucids=2)             # two UCIDs: the newest one is used
    newer = f'{105:0>31}1'
    psql(f"UPDATE players SET last_seen = '2026-01-12 12:00' WHERE ucid = '{newer}';"
         f"INSERT INTO credits VALUES (1, '{newer}', 2000);")
    back = pilot(g, 106, [PILOT, E5])                      # will come back

    r = {x['user']: x['action'] for x in await p.scan(apply=True)}
    check(r.get(101) == 'waiting' and r.get(102) == 'waiting', f'first scan only enrols ({r.get(101)}, {r.get(102)})')
    check(r.get(104) == 'protected', f'exempt role is protected ({r.get(104)})')
    check(r.get(105) == 'waiting', f'two UCIDs: enrolled, not skipped ({r.get(105)})')

    # Leave via the same code path /inactivity leave uses for its audit row.
    async with POOL.connection() as conn:
        async with conn.cursor() as cur:
            try:
                await p.admin_event(cur, back, 'leave_start', 'test leave')
                ok = True
            except Exception as e:
                ok = False
                print('       ', str(e).splitlines()[0][:150])
    check(ok, 'an admin event (leave/resume/reinstate) can be written to the ledger')

    CLOCK['now'] = dt.datetime(2026, 2, 5, 12, 0)                     # enlisted due Feb 10
    r = {x['user']: x['action'] for x in await p.scan(apply=True)}
    check(r.get(102) == 'warn_first' and any('deduction is due' in t for t in enl.dms),
          f'enlisted: warning DM inside the 7-day window ({r.get(102)}, {len(enl.dms)} DM)')
    check(points(102) == 1000, 'a warning changes no credits')
    CLOCK['now'] = dt.datetime(2026, 1, 15, 12, 0)
    r = {x['user']: x['action'] for x in await month(p, 1)}           # Feb 15
    check(r.get(102) == 'deduct' and points(102) == 900, f'enlisted: first 10% after a month ({r.get(102)}, {points(102)})')
    check(r.get(101) in ('waiting', 'warn_first'), f'officer still in grace ({r.get(101)})')
    check(r.get(103) == 'remove_entry' and E1 not in roles(rookie) and PILOT not in roles(rookie),
          f'E-1: ranks then Pilot removed after a month ({r.get(103)}, roles {roles(rookie)})')
    check(points(103) == 1000, 'E-1 removal leaves credits alone')
    twin_points = int(psql(f"SELECT points FROM credits WHERE player_ucid = '{105:0>31}1';"))
    check(points(105) == 1000 and twin_points == 1800,
          f'two UCIDs: the most recently seen one is charged ({points(105)} / {twin_points})')

    psql(f"UPDATE players SET last_seen = {lit(CLOCK['now'] + dt.timedelta(days=20))} WHERE discord_id = 106;")
    r = {x['user']: x['action'] for x in await month(p, 1)}           # Mar 15
    check(r.get(106) == 'waiting' and points(106) == 900, f'a pilot who flew again starts over ({r.get(106)}, {points(106)})')
    check(r.get(101) == 'deduct' and points(101) == 900, f'officer: first 10% after two months ({r.get(101)}, {points(101)})')
    check(r.get(102) == 'deduct' and points(102) == 810, f'enlisted: second month ({points(102)})')

    for _ in range(4):
        await month(p, 1)
    r = {x['user']: x['action'] for x in await month(p, 1, day=1)}    # > 6 months after first deduction
    check(points(102) == 0 and PILOT not in roles(enl) and E5 not in roles(enl),
          f'enlisted: credits zeroed, rank and Pilot removed after 6 months ({points(102)}, roles {roles(enl)})')
    order = [rid for mid, rid in g.removed if mid == 102]
    check(order and order[-1] == PILOT, f'Pilot is removed last (order {order})')
    check(points(104) == 1000 and PILOT in roles(ex), 'exempt pilot untouched throughout')
    check(any('Inactivity notice' in t for t in ch.sent), f'staff notices reach the channel ({len(ch.sent)} sent)')
    for line in p.log.lines:
        print('        log:', line[:160])


async def main():
    await run(upgrade=False)
    await run(upgrade=True)
    print()
    print(f'{len(fails)} failure(s)' if fails else 'all InactivityDecay end-to-end checks passed')
    _psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    sys.exit(1 if fails else 0)


asyncio.run(main())
