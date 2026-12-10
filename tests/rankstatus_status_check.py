"""
rankstatus /pilot status end to end: the real command with Discord stubbed,
the new queries (qualifications, last seen) against a real PostgreSQL. The
point is who sees what: last seen and discipline only for the pilot
themselves and the admins, never for another pilot.

    python3 -B tests/rankstatus_status_check.py [DSN]

Needs neither discord.py, psycopg nor the bot.
"""
import asyncio
import datetime as dt
import importlib
import pathlib
import sys
import types

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tests'))
import pg_stub  # noqa: E402

DSN = sys.argv[1] if len(sys.argv) > 1 else 'host=/var/tmp/pgtest dbname=postgres user=postgres'
DB = 'rankstatus_check'
DBDSN = DSN.replace('dbname=postgres', f'dbname={DB}')
EPHEMERAL = {'value': True}


class Embed:
    def __init__(self, title=None, description=None, color=None, **k):
        self.title, self.description, self.fields, self.footer = title, description, [], ''

    def add_field(self, name, value, inline=True):
        self.fields.append(types.SimpleNamespace(name=name, value=value, inline=inline))

    def set_field_at(self, index, name, value, inline=True):
        self.fields[index] = types.SimpleNamespace(name=name, value=value, inline=inline)

    def set_author(self, **k): pass
    def set_thumbnail(self, **k): pass
    def set_image(self, **k): pass

    def set_footer(self, text):
        self.footer = text

    def field(self, start):
        """A field's text, without the blank spacer line the card adds under each section."""
        value = next((f.value for f in self.fields if f.name.startswith(start)), None)
        return value.removesuffix('\n\u200b') if value is not None else None


def install_stubs():
    def passthrough(*a, **k):
        if len(a) == 1 and callable(a[0]) and not k:
            return a[0]
        return lambda f: f

    class Group:
        def __init__(self, *a, **k): pass

        def command(self, *a, **k):
            return lambda f: f

    class Plugin:
        def __init__(self, bot, eventlistener=None):
            self.bot = bot

    core = types.ModuleType('core')
    core.Group, core.Plugin, core.PluginRequiredError = Group, Plugin, Exception
    core.get_translation = lambda name: (lambda text: text)
    core.utils = types.SimpleNamespace(
        get_ephemeral=lambda i: EPHEMERAL['value'],
        check_roles=lambda roles, user: any(r.name in roles for r in getattr(user, 'roles', [])),
        app_has_role=passthrough, selection=None, get_command=None)
    discord = types.ModuleType('discord')
    discord.Embed, discord.File = Embed, object
    discord.Color = types.SimpleNamespace(blue=lambda: 0, dark_grey=lambda: 0)
    discord.Interaction, discord.Member = object, object
    discord.abc = types.SimpleNamespace(User=object)
    discord.SelectOption = object
    discord.app_commands = types.SimpleNamespace(describe=passthrough, guild_only=passthrough)
    ribbon = types.ModuleType('plugins.logbook.utils.ribbon')
    ribbon.create_ribbon_rack, ribbon.HAS_IMAGING = (lambda *a: None), False
    rows = types.ModuleType('psycopg.rows')
    rows.dict_row = object()
    bot = types.ModuleType('services.bot')
    bot.DCSServerBot = object
    pkg = types.ModuleType('plugins')
    pkg.__path__ = [str(REPO / 'plugins')]
    sys.modules.update({
        'core': core, 'discord': discord, 'discord.app_commands': discord.app_commands,
        'plugins': pkg, 'plugins.logbook': types.ModuleType('plugins.logbook'),
        'plugins.logbook.utils': types.ModuleType('plugins.logbook.utils'),
        'plugins.logbook.utils.ribbon': ribbon, 'psycopg': types.ModuleType('psycopg'),
        'psycopg.rows': rows, 'services': types.ModuleType('services'), 'services.bot': bot})


install_stubs()
rs = importlib.import_module('plugins.rankstatus.commands')


class Response:
    def __init__(self, it):
        self.it, self.done = it, False

    def is_done(self):
        return self.done

    async def defer(self, ephemeral=False):
        self.done = True

    async def send_message(self, **k):
        self.done = True
        self.it.sent.append(k)


class Followup:
    def __init__(self, it):
        self.it = it

    async def send(self, **k):
        self.it.sent.append(k)


def user(uid, name, admin=False):
    return types.SimpleNamespace(id=uid, display_name=name, mention=f'<@{uid}>',
                                 display_avatar=types.SimpleNamespace(url='x'),
                                 roles=[types.SimpleNamespace(name='DCS Admin')] if admin else [])


def interaction(viewer):
    it = types.SimpleNamespace(user=viewer, sent=[])
    it.response, it.followup = Response(it), Followup(it)
    return it


fails = []


def check(cond, msg):
    print(('  ok   ' if cond else '  FAIL ') + msg)
    if not cond:
        fails.append(msg)


def psql(sql):
    return pg_stub.psql(DBDSN, sql)


def make(online_ucids=()):
    server = types.SimpleNamespace(name='JSH Foothold Bravo',
                                   get_player=lambda ucid=None, **k: object() if ucid in online_ucids else None)
    ucids = {11: 'curse-ucid', 22: 'fred-ucid'}
    bot = types.SimpleNamespace(
        servers={'b': server}, plugins={'logbook': 1, 'punishment': 1}, roles={'DCS Admin': ['DCS Admin']},
        get_ucid_by_member=lambda m: _async(ucids.get(m.id)))
    p = rs.RankStatus.__new__(rs.RankStatus)
    rs.RankStatus.__init__(p, bot)
    p.apool = pg_stub.Pool(DBDSN)
    p.log = types.SimpleNamespace(exception=lambda *a, **k: print('  log:', a), warning=print, info=print)

    async def canned_campaign(ucid):
        return [{'id': 1, 'name': 'JSH Main Campaign', 'credits': 16248, 'playtime': 402 * 3600, 'servers': ['b']}]

    async def canned(*a, **k):
        return {'kills': 3, 'deaths': 1, 'friendly_kills': 0, 'top_aircraft': []}

    async def none(*a, **k):
        return []

    async def granted(ucid):
        return None, None

    async def penalty(ucid):
        return {'points': 0.5, 'event_count': 1}

    async def fk(*a):
        return 0
    p.get_campaign_status, p.get_campaign_combat_stats = canned_campaign, canned
    p.get_awards = p.get_squadrons = none
    p.get_granted_rank, p.get_penalty_summary, p.get_fk_credit_loss = granted, penalty, fk
    p.get_achievements = lambda servers: [{'credits': 0, 'badge': {'name': 'Major (O-4)'}},
                                          {'credits': 24000, 'badge': {'name': 'Lt Col (O-5)'}}]
    p.get_friendly_kill_reasons = lambda servers: []
    return p


async def _async_value(v):
    return v


def _async(v):
    return _async_value(v)


def card(it):
    return it.sent[0]['embed']


def private_message(it):
    return next((k['embed'] for k in it.sent[1:] if k.get('ephemeral')), None)


async def main():
    pg_stub.psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    pg_stub.psql(DSN, f'CREATE DATABASE {DB};')
    psql("""
        CREATE TABLE players (ucid TEXT PRIMARY KEY, discord_id BIGINT NOT NULL DEFAULT -1, name TEXT,
                              last_seen TIMESTAMP);
        CREATE TABLE logbook_qualifications (id SERIAL PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE logbook_pilot_qualifications (player_ucid TEXT, qualification_id INT, granted_at TIMESTAMP,
                                                   expires_at TIMESTAMP);
        INSERT INTO players VALUES ('curse-ucid', 11, 'Curse', (now() AT TIME ZONE 'utc') - INTERVAL '21 days'),
                                   ('curse-alt', 11, 'Curse alt', (now() AT TIME ZONE 'utc') - INTERVAL '3 days'),
                                   ('fred-ucid', 22, 'Fred', NULL),
                                   ('stranger', -1, 'x', now() AT TIME ZONE 'utc');
        INSERT INTO logbook_qualifications (name) VALUES ('AAR'), ('VFR'), ('BVR');
        INSERT INTO logbook_pilot_qualifications VALUES
            ('curse-ucid', 1, '2026-10-23', '2099-04-21'),
            ('curse-ucid', 2, '2026-07-01', NULL),
            ('curse-ucid', 3, '2025-01-01', '2025-06-01');
    """)
    curse, fred, admin = user(11, 'Hexe 1-1 | Curse'), user(22, 'Horus 1-4 | Fredoflitz'), user(33, 'Joker', True)

    print('\n1. the pilot looks at themselves')
    it = interaction(curse)
    await make().status(it, None)
    c = card(it)
    seen = c.field('🕓 Last on our servers')
    check(seen is not None and '3 days ago' in seen and '<t:' in seen,
          f"last seen: the latest of both linked accounts, with the date and age ({seen!r})")
    check(c.field('⚠️ Discipline') is not None, "their own discipline too")
    quals = c.field('🎓 Qualifications (3)')
    check(quals is not None and quals.startswith('**AAR** (23 Oct 26 – 21 Apr 99)\n**VFR** (01 Jul 26)')
          and '~~**BVR**~~ (expired 01 Jun 25)' in quals,
          f"qualifications with dates, current first, expired struck through ({quals!r})")
    check('only to you and the admins' in c.footer, "the footer says who sees it")

    print('\n2. another pilot looks at them')
    it = interaction(fred)
    await make().status(it, curse)
    c = card(it)
    check(c.field('🕓 Last on our servers') is None and c.field('⚠️ Discipline') is None
          and private_message(it) is None and 'only to you' not in c.footer,
          "no last seen, no discipline, no hidden second message")
    check(c.field('🎓 Qualifications (3)') is not None, "qualifications are public, like the Logbook card")

    print('\n3. an admin looks at them')
    it = interaction(admin)
    await make().status(it, curse)
    check('3 days ago' in (card(it).field('🕓 Last on our servers') or ''), "the admin sees last seen")

    print('\n4. a public reply (admin channel): private sections go in a message only the viewer sees')
    EPHEMERAL['value'] = False
    it = interaction(curse)
    await make().status(it, None)
    hidden = private_message(it)
    check(card(it).field('🕓 Last on our servers') is None and card(it).field('⚠️ Discipline') is None,
          "nothing private on the public card")
    check(hidden is not None and hidden.field('🕓 Last on our servers') and hidden.field('⚠️ Discipline'),
          "both in the ephemeral follow-up")
    EPHEMERAL['value'] = True

    print('\n5. online now; never seen')
    it = interaction(curse)
    await make(online_ucids={'curse-alt'}).status(it, None)
    check(card(it).field('🕓 Last on our servers') == '🟢 Online now on **JSH Foothold Bravo**',
          "on a server right now (through the second linked account)")
    it = interaction(fred)
    await make().status(it, None)
    check(card(it).field('🕓 Last on our servers') == 'Never seen on our servers.'
          and card(it).field('🎓 Qualifications (0)') is not None,
          "no last_seen yet; no qualifications: the section still shows, as (0)")

    print()
    print(f'{len(fails)} failure(s)' if fails else 'all rankstatus status checks passed')
    pg_stub.psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    sys.exit(1 if fails else 0)


asyncio.run(main())
