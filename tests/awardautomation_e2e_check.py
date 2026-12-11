"""
AwardAutomation end to end: the real plugin code (commands.py + rules.py)
against a real PostgreSQL holding DCSServerBot's own schema.

    python3 -B tests/awardautomation_e2e_check.py <DCSServerBot checkout> [DSN]

No discord.py, psycopg or bot runtime is needed: those boundaries are stubbed,
and SQL goes to PostgreSQL through psql, one statement at a time. Every
scenario builds its own database from the bot's tables.sql files, so it tests
the SQL the bot will actually run, not a mock of it.
"""
import asyncio
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys
import types

REPO = pathlib.Path(__file__).resolve().parent.parent
BOT = pathlib.Path(sys.argv[1])
DSN = sys.argv[2] if len(sys.argv) > 2 else 'host=/var/tmp/pgtest dbname=postgres user=postgres'
DB = 'aa_e2e'
PSQL = '/usr/lib/postgresql/16/bin/psql'
DBDSN = re.sub(r'dbname=\S+', f'dbname={DB}', DSN)


def psql(sql, dsn=None):
    r = subprocess.run([PSQL, dsn or DBDSN, '-X', '-q', '-tA', '-v', 'ON_ERROR_STOP=1'],
                       input=sql, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip())
    return r.stdout


def lit(v):
    if v is None:
        return 'NULL'
    if isinstance(v, bool):
        return 'TRUE' if v else 'FALSE'
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return 'ARRAY[' + ','.join(lit(x) for x in v) + ']::text[]' if v else "'{}'::text[]"
    return "'" + str(v).replace("'", "''") + "'"


# ------------------------------------------------------------------ stubs
class _Cursor:
    def __init__(self, dicts):
        self.dicts, self.rows = dicts, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, query, params=()):
        it = iter(params)
        q = re.sub(r'%s', lambda m: lit(next(it)), query).strip().rstrip(';')
        q = q.replace('%%', '%')
        returns = re.match(r'(?is)^\s*(SELECT|WITH)\b', q) or re.search(r'(?is)\bRETURNING\b', q)
        if returns:
            out = psql(f"WITH q AS ({q}) SELECT COALESCE(json_agg(q), '[]') FROM q;")
            rows = json.loads(out)
            self.rows = rows if self.dicts else [tuple(r.values()) for r in rows]
        else:
            psql(q + ';')
            self.rows = []

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return list(self.rows)


class _Conn:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def cursor(self, row_factory=None):
        return _Cursor(row_factory is not None)


class _Pool:
    def connection(self):
        return _Conn()


def install_stubs():
    def anything(*a, **k):
        if len(a) == 1 and callable(a[0]) and not k:
            return a[0]
        return lambda f: f

    class Group:
        def __init__(self, *a, **k):
            pass

        def command(self, *a, **k):
            return lambda f: f

    class Plugin:
        def __init__(self, bot, eventlistener=None):
            self.bot = bot

    core = types.ModuleType('core')
    core.Group, core.Plugin = Group, Plugin
    core.PluginRequiredError = RuntimeError
    core.get_translation = lambda name: (lambda s: s)
    core.utils = types.SimpleNamespace(app_has_role=anything, safe_start=lambda *a: None,
                                       safe_cancel=anything, get_ephemeral=lambda i: True)

    class _Loop:
        def __init__(self, f):
            self.f = f

        def before_loop(self, f):
            return f

        def change_interval(self, **k):
            pass

    discord = types.ModuleType('discord')
    class Embed:
        def __init__(self, *a, **k):
            pass

        def __getattr__(self, name):
            return lambda *a, **k: None

    discord.Interaction = discord.Member = discord.Message = object
    discord.File = lambda fp, filename=None: ('file', filename)
    discord.AllowedMentions = lambda **k: k
    discord.Embed = Embed
    discord.Forbidden = discord.HTTPException = Exception
    discord.Color = types.SimpleNamespace(blue=lambda: 0, gold=lambda: 0, green=lambda: 0,
                                          red=lambda: 0, orange=lambda: 0)
    class _Range:
        def __class_getitem__(cls, item):
            return int
    discord.Object = lambda id: types.SimpleNamespace(id=id)
    discord.app_commands = types.SimpleNamespace(Range=_Range, guild_only=anything, describe=anything,
                                                 autocomplete=anything, rename=anything)
    ext = types.ModuleType('discord.ext')
    ext.tasks = types.SimpleNamespace(loop=lambda **k: (lambda f: _Loop(f)))
    ext.commands = types.SimpleNamespace(Cog=types.SimpleNamespace(listener=lambda *a, **k: (lambda f: f)))
    discord.ext = ext
    psycopg = types.ModuleType('psycopg')
    rows = types.ModuleType('psycopg.rows')
    rows.dict_row = object()
    psycopg.rows = rows
    services = types.ModuleType('services')
    bot = types.ModuleType('services.bot')
    bot.DCSServerBot = object
    sys.modules.update({'core': core, 'discord': discord, 'discord.app_commands': discord.app_commands,
                        'discord.ext': ext, 'discord.ext.tasks': ext.tasks, 'discord.ext.commands': ext.commands, 'psycopg': psycopg,
                        'psycopg.rows': rows, 'services': services, 'services.bot': bot})
    pkg = types.ModuleType('plugins')
    pkg.__path__ = [str(REPO / 'plugins')]
    sys.modules['plugins'] = pkg


install_stubs()
import importlib  # noqa: E402
aa = importlib.import_module('plugins.awardautomation.commands')


class Log:
    def __init__(self):
        self.lines = []

    def _add(self, level, msg, *a, **k):
        self.lines.append((level, msg % a if a else msg))

    def info(self, m, *a, **k): self._add('info', m, *a)
    def warning(self, m, *a, **k): self._add('warning', m, *a)
    def error(self, m, *a, **k): self._add('error', m, *a)
    def debug(self, m, *a, **k): pass

    def exception(self, m, *a, **k):
        self._add('exception', (m % a if a else m) + ' :: ' + repr(sys.exc_info()[1]))


def make_plugin(config, hardcore_loaded=False):
    p = aa.AwardAutomation.__new__(aa.AwardAutomation)
    async def none(*a, **k):
        return None
    p.bot = types.SimpleNamespace(cogs={'Hardcore': object()} if hardcore_loaded else {}, servers={},
                                  get_member_by_ucid=none, audit=none, get_channel=lambda i: None)
    p.apool = _Pool()
    p.log = Log()
    p._scan_lock = asyncio.Lock()
    p._hardcore_error_logged = False
    p._selector_warned = set()
    p.get_config = lambda server=None, plugin_name=None: ({} if plugin_name else config)
    return p


# ------------------------------------------------------------------ fixture
def fresh_db():
    psql(f'DROP DATABASE IF EXISTS {DB};', DSN)
    psql(f'CREATE DATABASE {DB};', DSN)
    psql('CREATE EXTENSION IF NOT EXISTS btree_gist;')
    for f in ['sql/tables.sql', 'plugins/mission/db/tables.sql', 'plugins/gamemaster/db/tables.sql',
              'plugins/userstats/db/tables.sql', 'plugins/creditsystem/db/tables.sql',
              'plugins/logbook/db/tables.sql']:
        subprocess.run([PSQL, DBDSN, '-X', '-q', '-f', str(BOT / f)], capture_output=True)
    psql((REPO / 'plugins/hardcore/db/tables.sql').read_text())
    psql((REPO / 'plugins/awardautomation/db/tables.sql').read_text())
    psql("""
    INSERT INTO servers (server_name) VALUES ('Campaign NA'), ('Campaign Old'), ('Foothold');
    INSERT INTO campaigns (id, name, start) VALUES (1, 'Dynamic', (NOW() AT TIME ZONE 'utc') - INTERVAL '400 days');
    INSERT INTO campaigns_servers VALUES (1, 'Campaign NA'), (1, 'Foothold');
    INSERT INTO logbook_awards (id, name) VALUES (12, 'Air Force Cross'), (14, 'Airman''s Medal'),
      (17, 'Aerial Achievement Medal'), (18, 'Combat Action Medal'), (24, 'Air Commendation Medal'),
      (26, 'Combat Readiness Medal'), (28, 'Air Achievement Medal');
    INSERT INTO logbook_qualifications (id, name) VALUES (15, 'AAR'), (16, 'IFR');
    """)


def pilot(ucid, name=None):
    psql(f"INSERT INTO players (ucid, name) VALUES ({lit(ucid)}, {lit(name or ucid)}) ON CONFLICT DO NOTHING;")


_mid = {}


def flight(ucid, server, hours, slot='F-14B', kills=0, deaths=0, air_kills=0, days_ago=None,
           hop_off_before_on=False):
    if server not in _mid:
        _mid[server] = int(psql(f"""INSERT INTO missions (server_name, mission_name, mission_theatre, mission_start)
            VALUES ({lit(server)}, 'm', 'Caucasus', (NOW() AT TIME ZONE 'utc') - INTERVAL '300 days') RETURNING id;""").strip())
    if days_ago is None:                       # end the session well before now
        days_ago = int(hours // 24) + 2 + len(_mid) * 60
    on = f"(NOW() AT TIME ZONE 'utc') - INTERVAL '{days_ago} days'"
    off = f"{on} - INTERVAL '1 hour'" if hop_off_before_on else f"{on} + INTERVAL '{hours * 3600} seconds'"
    psql(f"""INSERT INTO statistics (mission_id, player_ucid, slot, side, hop_on, hop_off, kills,
            kills_planes, deaths_planes)
            VALUES ({_mid[server]}, {lit(ucid)}, {lit(slot)}, 2, {on}, {off}, {kills}, {air_kills}, {deaths});""")


def awards(ucid):
    return psql(f"SELECT award_id FROM logbook_pilot_awards WHERE player_ucid={lit(ucid)} ORDER BY award_id;").split()


def credits(ucid):
    return int(psql(f"SELECT COALESCE((SELECT points FROM credits WHERE campaign_id=1 AND player_ucid={lit(ucid)}),0);"))


# ------------------------------------------------------------------ scenarios
LIVE = None
fails = []


def check(cond, msg):
    print(('  ok   ' if cond else '  FAIL ') + msg)
    if not cond:
        fails.append(msg)


def config(**over):
    c = json.loads(json.dumps(LIVE))
    for k, v in over.items():
        c[k] = v
    return c


async def scenario(title, setup, cfg, expect, hardcore=False, live_instances=None):
    print(f'\n{title}')
    _mid.clear()
    fresh_db()
    setup()
    p = make_plugin(cfg, hardcore)
    for instance, server in (live_instances or {}).items():
        p.bot.servers[server] = types.SimpleNamespace(name=server, instance=types.SimpleNamespace(name=instance),
                                                      get_player=lambda **k: None)
    await p._validate_configuration()
    try:
        results = await p.scan()
    except Exception as ex:                    # in the bot this kills the reconcile loop
        results = []
        check(False, f'scan() raised: {str(ex).splitlines()[0][:120]}')
    for line in p.log.lines:
        if line[0] in ('error', 'exception'):
            print('       log:', line[1][:160])
    expect(p, results)
    return p, results


async def main():
    global LIVE
    import yaml  # noqa: F401  (only to fail early with a clear message)
    LIVE = yaml.safe_load(open(sys.argv[3] if len(sys.argv) > 3 else
                               REPO / 'plugins/awardautomation/config/awardautomation.yaml'))['DEFAULT']
    LIVE['bootstrap_existing'] = True
    LIVE['hardcore'] = {'server': 'JSH Dedicated Campaign'}
    LIVE['rules']['aerial_achievement']['server'] = 'JSH Dedicated Campaign'

    def instances_ok():
        psql("INSERT INTO instances (node, instance, port, server_name) VALUES ('GoyaGang', 'JSH Dedicated Campaign', 6666, 'Campaign NA');")

    # 1. The rules work at all, on a clean database.
    def s1():
        instances_ok()
        for u in ('ace', 'mover', 'trucker'):
            pilot(u)
        flight('ace', 'Campaign NA', 600, kills=600, deaths=5, air_kills=60)   # 120 K/D, 600 h, 60 air kills
        flight('ace', 'Foothold', 500)                            # +500 h campaign
        flight('trucker', 'Campaign NA', 320, slot='CH-47Fbl1')                # 2 x 150 cargo hours
        psql("INSERT INTO logbook_pilot_qualifications (player_ucid, qualification_id) VALUES ('mover',15),('mover',16);")

    def e1(p, r):
        check(awards('ace') == ['12', '17', '18', '18'], f"ace: AFC, Aerial Achievement, 2x Combat Action (got {awards('ace')})")
        check(credits('ace') == 4500 + 1500 + 750 * 2, f"ace credits {credits('ace')}")
        check(awards('trucker') == ['14', '14'], f"trucker: 2x Airman's Medal (got {awards('trucker')})")
        check(awards('mover') == ['26'], f"mover: Combat Readiness (got {awards('mover')})")
    p, _ = await scenario('1. clean database: every statistical rule and Combat Readiness pay', s1, config(), e1)

    # 1b. A second scan pays nothing twice.
    before = (awards('ace'), awards('trucker'), credits('ace'))
    await p.scan()
    check((awards('ace'), awards('trucker'), credits('ace')) == before, 'second scan pays nothing again')

    # 1c. An admin revokes the Air Force Cross with /award revoke (Logbook
    #     deletes the newest logbook row for that award): its credits go back.
    before = credits('ace')
    psql("""DELETE FROM logbook_pilot_awards WHERE player_ucid = 'ace' AND award_id = 12
            AND granted_at = (SELECT max(granted_at) FROM logbook_pilot_awards
                              WHERE player_ucid = 'ace' AND award_id = 12);""")
    await p.scan()
    check(credits('ace') == before - 4500, f"revoking the Air Force Cross takes its 4500 back ({before} -> {credits('ace')})")
    check('12' not in awards('ace'), f"...and does not award it again (got {awards('ace')})")
    await p.scan()
    check(credits('ace') == before - 4500, 'a second scan takes nothing more')
    log = psql("SELECT event, old_points - new_points FROM credits_log WHERE player_ucid='ace' AND event='award_revoked';").split()
    check(log == ['award_revoked|4500'], f"credits_log records the reversal ({log})")
    psql("UPDATE credits SET points = 100 WHERE player_ucid = 'trucker';")
    psql("""DELETE FROM logbook_pilot_awards WHERE player_ucid = 'trucker' AND award_id = 14
            AND granted_at = (SELECT max(granted_at) FROM logbook_pilot_awards
                              WHERE player_ucid = 'trucker' AND award_id = 14);""")
    await p.scan()
    check(credits('trucker') == 0, f"a revoke never leaves a negative balance (got {credits('trucker')})")

    # 2. One session with hop_off < hop_on (the bot's close_all_statistics bug).
    def s2():
        s1()
        pilot('glitch')
        flight('glitch', 'Campaign NA', 1, hop_off_before_on=True)

    def e2(p, r):
        check(awards('ace') and awards('mover'), f"one bad statistics row does not stop everyone's awards "
                                                 f"(ace {awards('ace')}, mover {awards('mover')})")
    await scenario('2. one inverted session anywhere in the campaign', s2, config(), e2)

    # 3. The instance name maps to two servers (the campaign moved node).
    def s3():
        s1()
        psql("INSERT INTO instances (node, instance, port, server_name) VALUES ('NASA-SERVER', 'JSH Dedicated Campaign', 6666, 'Campaign Old');")

    def e3(p, r):
        check({'12', '18'} <= set(awards('ace')) and '14' in awards('trucker'),
              f"a bad aerial_achievement server does not cancel the other statistical rules "
              f"(ace {awards('ace')}, trucker {awards('trucker')})")
    await scenario('3. aerial_achievement/hardcore selector matches two servers after the node move', s3, config(), e3)

    # 4. The server the selector names is not in the campaign.
    def s4():
        s1()
        psql("DELETE FROM instances; INSERT INTO instances (node, instance, port, server_name) "
             "VALUES ('NASA-SERVER', 'JSH Dedicated Campaign', 6666, 'Campaign Old');")

    def e4(p, r):
        check({'12', '18'} <= set(awards('ace')) and '14' in awards('trucker'),
              f"a server outside the campaign does not cancel the other rules "
              f"(ace {awards('ace')}, trucker {awards('trucker')})")
    await scenario('4. selector resolves to a server that is not in the campaign', s4, config(), e4)

    # 5. bootstrap_existing false: existing holders are locked, not paid; new progress pays.
    def e5(p, r):
        check(awards('ace') == [] and awards('mover') == [], 'bootstrap false: nothing retroactive')
    p5, _ = await scenario('5. bootstrap_existing: false locks existing progress', s1,
                           config(bootstrap_existing=False), e5)
    flight('trucker', 'Campaign NA', 160, slot='CH-47Fbl1', days_ago=400)
    await p5.scan()
    check(awards('trucker') == ['14'], f"...and the next 150 cargo hours pay one Airman's Medal (got {awards('trucker')})")

    # 7. A statistical rule over a list of servers.
    def s7():
        instances_ok()
        pilot('split'); pilot('elsewhere')
        flight('split', 'Campaign NA', 10, air_kills=30)
        flight('split', 'Foothold', 10, air_kills=25)            # 55 across both
        flight('elsewhere', 'Campaign Old', 10, air_kills=80)    # server not listed
        psql("INSERT INTO campaigns_servers VALUES (1, 'Campaign Old');")

    def e7(p, r):
        check('17' in awards('split'), f"30 + 25 air kills over two listed servers earn Aerial Achievement (got {awards('split')})")
        check('17' not in awards('elsewhere'), f"kills on an unlisted server do not count (got {awards('elsewhere')})")
    listed = config()
    listed['rules']['aerial_achievement'].pop('server', None)
    listed['rules']['aerial_achievement'].update(scope='server', servers=['JSH Dedicated Campaign', 'Foothold'])
    await scenario('7. aerial_achievement.servers: figures added across the listed servers', s7, listed, e7)

    # 6. Hardcore streak medals across two servers.
    def s6():
        instances_ok()
        psql("INSERT INTO instances (node, instance, port, server_name) VALUES ('NASA-SERVER', 'Foothold Alpha', 7777, 'Foothold');")
        pilot('hc')
        for i in range(10):                      # alternate servers, newest last
            server = 'Campaign NA' if i % 2 else 'Foothold'
            psql(f"""INSERT INTO hardcore_sessions (server_name, player_ucid, campaign_id, hardcore_at_start,
                     settled, gross_half_units, settled_at)
                     VALUES ('{server}', 'hc', 1, TRUE, TRUE, 50, (NOW() AT TIME ZONE 'utc') - INTERVAL '{10 - i} hours');""")

    def e6(p, r):
        check('28' in awards('hc'), f"10 Hardcore sessions over two servers earn the Air Achievement Medal (got {awards('hc')})")
    two = config(); two['hardcore'] = {'servers': ['JSH Dedicated Campaign', 'Foothold Alpha']}
    await scenario('6. hardcore.servers: one streak across two servers', s6, two, e6, hardcore=True)

    def e6b(p, r):
        check('28' not in awards('hc'), f"with one server only 5 sessions count, no medal (got {awards('hc')})")
    await scenario('6b. hardcore.server: a single server still counts only its own sessions', s6, config(), e6b, hardcore=True)

    # 8. An instance the instances table does not know, but the running bot does.
    def s8():
        s6()
        psql("DELETE FROM instances;")

    def e8(p, r):
        check('28' in awards('hc'), f"instance names resolve through the running bot when the DB lacks them (got {awards('hc')})")
    live_bot = {'JSH Dedicated Campaign': 'Campaign NA', 'Foothold Alpha': 'Foothold'}
    two8 = config(); two8['hardcore'] = {'servers': ['JSH Dedicated Campaign', 'Foothold Alpha']}
    await scenario('8. instance missing from the instances table', s8, two8, e8, hardcore=True, live_instances=live_bot)

    # 12. The agent's DCS is stopped: its instance is in neither the instances
    # table nor the running bot. The name it last resolved to still counts.
    p12, _ = await scenario('12a. instance known to the running bot', s8, two8,
                            lambda p, r: None, hardcore=True, live_instances=live_bot)
    psql("DELETE FROM logbook_pilot_awards; DELETE FROM awardautomation_state; DELETE FROM awardautomation_ledger;")
    p12.bot.servers.clear()                           # both servers stopped
    p12._hardcore_error_logged = False
    await p12.scan()
    errors = [l for l in p12.log.lines if l[0] in ('error', 'exception')]
    check('28' in awards('hc') and not errors,
          f"12b. stopped servers still resolve from the last time they ran (got {awards('hc')}, {errors[:1]})")

    def e12c(p, r):
        warned = [l[1] for l in p.log.lines if l[0] == 'warning' and 'Nowhere Server' in l[1]]
        errors = [l for l in p.log.lines if l[0] in ('error', 'exception')]
        check(not errors and len(warned) == 1, f"12c. an unknown server is skipped with one warning, not an error ({warned}, {errors[:1]})")
    three = config(); three['hardcore'] = {'servers': ['JSH Dedicated Campaign', 'Foothold Alpha', 'Nowhere Server']}
    p12c, _ = await scenario('12c. one of three hardcore servers unknown', s6, three, e12c, hardcore=True)
    await p12c.scan()
    check(len([l for l in p12c.log.lines if l[0] == 'warning' and 'Nowhere Server' in l[1]]) == 1, "12c. warned once only")
    p12d = make_plugin(three, True)
    await p12d.scan()
    check('28' in awards('hc'), f"12c. the two known servers still count (got {awards('hc')})")

    # 9. repeat: true / false per rule.
    def s9():
        instances_ok()
        pilot('killer'); pilot('hauler'); pilot('pro')
        flight('killer', 'Campaign NA', 5, air_kills=110)
        flight('hauler', 'Campaign NA', 320, slot='CH-47Fbl1')
        psql("INSERT INTO logbook_pilot_qualifications (player_ucid, qualification_id) VALUES ('pro',15),('pro',16);")

    def rcfg(**rules):
        c = config()
        for key, value in rules.items():
            c['rules'][key]['repeat'] = value
        c['rules']['aerial_achievement'].update(scope='campaign')
        return c

    def e9(p, r):
        check(awards('killer').count('17') == 2, f"aerial_achievement repeat: 110 air kills = 2 medals (got {awards('killer')})")
        check(awards('hauler').count('14') == 1, f"airmans_medal repeat false: 320 cargo hours = 1 medal (got {awards('hauler')})")
    p9, _ = await scenario('9. repeat: true on aerial_achievement, false on airmans_medal', s9,
                           rcfg(aerial_achievement=True, airmans_medal=False, combat_readiness=False), e9)
    psql("DELETE FROM logbook_pilot_qualifications WHERE player_ucid='pro';")
    await p9.scan()
    psql("INSERT INTO logbook_pilot_qualifications (player_ucid, qualification_id) VALUES ('pro',15),('pro',16);")
    await p9.scan()
    check(awards('pro').count('26') == 1, f"combat_readiness repeat false: lapsing and requalifying pays nothing more (got {awards('pro')})")

    def e9b(p, r):
        check(awards('killer').count('17') == 1, f"aerial_achievement default (once): 1 medal (got {awards('killer')})")
        check(awards('hauler').count('14') == 2, f"airmans_medal default (repeat): 2 medals (got {awards('hauler')})")
    p9b, _ = await scenario('9b. defaults unchanged', s9, rcfg(), e9b)
    psql("DELETE FROM logbook_pilot_qualifications WHERE player_ucid='pro';")
    await p9b.scan()
    psql("INSERT INTO logbook_pilot_qualifications (player_ucid, qualification_id) VALUES ('pro',15),('pro',16);")
    await p9b.scan()
    check(awards('pro').count('26') == 2, f"combat_readiness default (repeat): requalifying pays again (got {awards('pro')})")

    # 9c. Hardcore repeat: a new streak after a broken one earns the medal again.
    def s9c():
        s6()
    hc = config(); hc['hardcore'] = {'servers': ['JSH Dedicated Campaign', 'Foothold Alpha']}
    hc['rules']['air_achievement']['repeat'] = True
    p9c, _ = await scenario('9c. hardcore air_achievement repeat: true', s9c, hc, lambda p, r: None, hardcore=True)
    psql("""INSERT INTO hardcore_sessions (server_name, player_ucid, campaign_id, hardcore_at_start, hardcore_revoked,
             settled, gross_half_units, settled_at)
             VALUES ('Campaign NA', 'hc', 1, TRUE, TRUE, TRUE, 50, (NOW() AT TIME ZONE 'utc') - INTERVAL '30 minutes');""")
    await p9c.scan()                                   # streak broken -> reset
    for i in range(10):
        psql(f"""INSERT INTO hardcore_sessions (server_name, player_ucid, campaign_id, hardcore_at_start,
                 settled, gross_half_units, settled_at)
                 VALUES ('Campaign NA', 'hc', 1, TRUE, TRUE, 50, (NOW() AT TIME ZONE 'utc') - INTERVAL '{20 - i} minutes');""")
    await p9c.scan()
    check(awards('hc').count('28') == 2, f"a second 10-session streak earns a second Air Achievement Medal (got {awards('hc')})")

    # 10. Air Commendation: every 100 pilots rescued or captured (jsh_csar).
    def s10():
        instances_ok()
        psql((REPO / 'plugins/jsh_csar/db/tables.sql').read_text())
        for u in ('medic', 'near', 'oldie'):
            pilot(u)
            flight(u, 'Campaign NA', 2)
        def rescue(u, server, n, status='Healthy', days=5):
            psql(f"""INSERT INTO jsh_csar_rescues (server_name, player_ucid, player_name, pilot_status, rescues, rescued_at)
                     VALUES ({lit(server)}, {lit(u)}, {lit(u)}, {lit(status)}, {n},
                             (NOW() AT TIME ZONE 'utc') - INTERVAL '{days} days');""")
        rescue('medic', 'Campaign NA', 150)
        rescue('medic', 'Foothold', 60, 'RedPilot')            # captures count too
        rescue('near', 'Campaign NA', 99)
        rescue('near', 'Campaign Old', 50)                      # not in the campaign
        rescue('oldie', 'Campaign NA', 300, days=500)           # before the campaign began

    def e10(p, r):
        check(awards('medic').count('24') == 2, f"210 rescued/captured = 2 Air Commendation Medals (got {awards('medic')})")
        check(credits('medic') >= 3000, f"medic paid 2 x 1500 (got {credits('medic')})")
        check('24' not in awards('near'), f"99 in the campaign, 50 outside it: no medal (got {awards('near')})")
        check('24' not in awards('oldie'), f"rescues before the campaign started do not count (got {awards('oldie')})")
    p10, _ = await scenario('10. air_commendation: every 100 rescued/captured pilots', s10, config(), e10)
    psql("""INSERT INTO jsh_csar_rescues (server_name, player_ucid, player_name, pilot_status, rescues)
            VALUES ('Campaign NA', 'near', 'near', 'Wounded', 1);""")
    await p10.scan()
    check(awards('near').count('24') == 1, f"the 100th rescue earns the medal on the next scan (got {awards('near')})")

    once = config(); once['rules']['air_commendation']['repeat'] = False
    await scenario('10b. air_commendation repeat: false', s10, once,
                   lambda p, r: check(awards('medic').count('24') == 1, f"repeat false: one medal (got {awards('medic')})"))

    def s10c():
        instances_ok(); pilot('medic'); flight('medic', 'Campaign NA', 2)
    await scenario('10c. jsh_csar not installed', s10c, config(),
                   lambda p, r: check('24' not in awards('medic') and not any(l[0] in ('error', 'exception') for l in p.log.lines),
                                      'no jsh_csar table: no medal, no error'))

    # ------------------------------------------------------------ announcements
    print('\n11. announcements: every Logbook award and qualification, however granted')
    fresh_db()
    pilot('ace', 'Ace'); pilot('admin', 'Admin'); pilot('quiet', 'Quiet')
    psql("""UPDATE logbook_awards SET ribbon_colors = '["#ff0000","#0000ff"]', image_url = 'https://x/afc.png' WHERE id = 12;
            INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at)
            VALUES ('ace', 14, 'admin', (NOW() AT TIME ZONE 'utc') - INTERVAL '30 days');""")
    sent = []

    class Chan:
        async def send(self, **k):
            sent.append(k)
    members = {'ace': types.SimpleNamespace(id=1, mention='<@1>', display_name='Ace',
                                            display_avatar=types.SimpleNamespace(url='a')),
               'quiet': types.SimpleNamespace(id=2, mention='<@2>', display_name='Quiet',
                                              display_avatar=types.SimpleNamespace(url='q'))}
    cfg = config(); cfg['announce'] = {'channel': 99}
    p11 = make_plugin(cfg)
    async def member(ucid):
        return members.get(ucid)
    p11.bot.get_member_by_ucid = member
    p11.bot.get_channel = lambda i: Chan() if i == 99 else None
    p11.bot.plugins = {}
    p11._ribbon = lambda name, colors: b'png'
    check(await p11.announce_new() == 0 and not sent, 'first run: the award already in the Logbook is not announced')
    psql("""INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at, citation)
            VALUES ('ace', 12, 'admin', NOW() AT TIME ZONE 'utc', 'For valour');
            INSERT INTO logbook_pilot_qualifications (player_ucid, qualification_id, granted_by, granted_at)
            VALUES ('quiet', 15, 'admin', NOW() AT TIME ZONE 'utc');
            CREATE TABLE jsh_ranks_ping_off (discord_id BIGINT PRIMARY KEY); INSERT INTO jsh_ranks_ping_off VALUES (2);""")
    n = await p11.announce_new()
    check(n == 2 and len(sent) == 2, f'a manual award and a qualification are both announced (got {n})')
    award = next((k for k in sent if k.get('file')), {})
    check(award.get('content') == '<@1>' and award.get('file') == ('file', 'ribbon.png'),
          f"the award pings the pilot and carries the ribbon (got {award})")
    qual = next((k for k in sent if not k.get('file')), {})
    check(qual.get('content') is None and qual.get('allowed_mentions', {}).get('users') == [],
          f"a pilot with pings off is not pinged (got {qual})")
    sent.clear()
    check(await p11.announce_new() == 0 and not sent, 'nothing is announced twice')
    psql("""INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_at)
            VALUES ('ace', 17, (NOW() AT TIME ZONE 'utc') - INTERVAL '10 days');""")
    check(await p11.announce_new() == 0 and not sent, 'a grant older than lookback_hours is recorded, not posted')
    psql("""UPDATE logbook_pilot_qualifications SET granted_at = NOW() AT TIME ZONE 'utc' + INTERVAL '1 second'
            WHERE player_ucid = 'quiet';""")
    check(await p11.announce_new() == 1 and len(sent) == 1, 'a renewed qualification is announced again')

    print('\n12. manual_rewards: credits for an award granted by hand')
    fresh_db()
    pilot('curse', 'Curse'); pilot('joker', 'Joker')
    psql("""INSERT INTO logbook_awards (id, name) VALUES (40, 'Legion of Merit');
            INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at)
            VALUES ('curse', 40, 'joker', (NOW() AT TIME ZONE 'utc') - INTERVAL '30 days');""")
    cfg = config(); cfg['manual_rewards'] = {'legion of merit': 2000}
    p12 = make_plugin(cfg)
    await p12.scan()
    check(credits('curse') == 0, f"a grant older than the look-back is not paid (got {credits('curse')})")
    psql("""INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at)
            VALUES ('curse', 40, 'joker', NOW() AT TIME ZONE 'utc'),
                   ('curse', 14, 'joker', NOW() AT TIME ZONE 'utc');""")
    await p12.scan()
    check(credits('curse') == 2000, f"Legion of Merit granted by hand pays 2000; an unlisted award pays nothing (got {credits('curse')})")
    await p12.scan(); await p12.announce_new()
    check(credits('curse') == 2000, f"paid once (got {credits('curse')})")
    psql("DELETE FROM logbook_pilot_awards WHERE award_id = 40 AND granted_at > (NOW() AT TIME ZONE 'utc') - INTERVAL '1 day';")
    await p12.scan()
    check(credits('curse') == 0, f"/award revoke takes the credits back (got {credits('curse')})")
    psql("""INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at)
            VALUES ('curse', 40, 'joker', NOW() AT TIME ZONE 'utc');""")
    await p12.scan()
    check(credits('curse') == 2000, f"granted again after a revoke: paid again (got {credits('curse')})")

    print('\n13. server boosts: 2 -> Meritorious Service, 4 -> Legion of Merit, lapsing takes both back')
    fresh_db()
    psql("""INSERT INTO players (ucid, name, discord_id, last_seen) VALUES
              ('curse', 'Curse', 11, NOW() AT TIME ZONE 'utc'), ('joker', 'Joker', 22, NOW() AT TIME ZONE 'utc');
            INSERT INTO logbook_awards (id, name) VALUES (40, 'Legion of Merit'), (41, 'Meritorious Service Medal');""")
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    now = _dt.now(_tz.utc)
    def msg(mid, who, days_ago, content=''):
        return types.SimpleNamespace(id=mid, author=types.SimpleNamespace(id=who), content=content,
                                     created_at=now - _td(days=days_ago))
    def booster(did, since_days):
        return types.SimpleNamespace(id=did, premium_since=None if since_days is None else now - _td(days=since_days))
    cfg = config(); cfg['boosts'] = {'enabled': True, 'channel': 7}
    p13 = make_plugin(cfg)
    p13._tasks = set()
    guild = types.SimpleNamespace(premium_subscribers=[booster(11, 30), booster(22, 5)])
    p13.bot.guilds = [guild]
    # Curse: an old lapsed run (1), then 2 in this run. Joker: 1.
    await p13._record_boosts([msg(1, 11, 200), msg(2, 11, 30), msg(3, 11, 20), msg(4, 22, 5)])
    await p13.sync_boosts()
    check(sorted(awards('curse')) == ['41'] and credits('curse') == 2000,
          f"2 boosts in the current run: Meritorious Service + 2000; the lapsed run does not count (got {awards('curse')}, {credits('curse')})")
    check(awards('joker') == [] and credits('joker') == 0, f"1 boost: nothing (got {awards('joker')})")
    await p13._record_boosts([msg(5, 11, 2)])
    await p13.sync_boosts()
    check(sorted(awards('curse')) == ['41'] and credits('curse') == 2000, f"3 boosts: no change (got {awards('curse')}, {credits('curse')})")
    await p13._record_boosts([msg(6, 11, 1)])
    await p13.sync_boosts(); await p13.sync_boosts()
    check(sorted(awards('curse')) == ['40', '41'] and credits('curse') == 5000,
          f"4 boosts: Legion of Merit + 3000, once (got {awards('curse')}, {credits('curse')})")
    guild.premium_subscribers = [booster(22, 5)]                  # Curse's boosts all lapse
    await p13.sync_boosts()
    check(awards('curse') == [] and credits('curse') == 0,
          f"boosts lapsed: both medals and 5000 credits taken back (got {awards('curse')}, {credits('curse')})")
    guild.premium_subscribers = [booster(11, 0), booster(22, 5)]   # boosts again: a new run, 0 messages yet
    await p13.sync_boosts()
    check(awards('curse') == [], f"a new run starts from 1 (got {awards('curse')})")
    psql("INSERT INTO awardautomation_boost_override VALUES (22, 2, NULL);")
    await p13.sync_boosts()
    check(awards('joker') == [], 'an override from another run is ignored')
    since = guild.premium_subscribers[1].premium_since.replace(tzinfo=None)
    psql(f"UPDATE awardautomation_boost_override SET premium_since = '{since.isoformat()}';")
    await p13.sync_boosts()
    check(awards('joker') == ['41'], f"admin override for this run: 2 boosts -> medal (got {awards('joker')})")
    later = _dt.now(_tz.utc)
    guild.premium_subscribers = [types.SimpleNamespace(id=11, premium_since=later), booster(22, 5)]
    await p13._record_boosts([types.SimpleNamespace(id=9, author=types.SimpleNamespace(id=11), content='2',
                                                    created_at=later)])
    await p13.sync_boosts()
    check(awards('curse') == ['41'] and credits('curse') == 2000,
          f"boosting again (2 at once) earns the medal again (got {awards('curse')}, {credits('curse')})")

    print('\n14. boosts: members who already hold the medal by hand')
    fresh_db()
    psql("""INSERT INTO players (ucid, name, discord_id, last_seen) VALUES
              ('curse', 'Curse', 11, NOW() AT TIME ZONE 'utc'), ('joker', 'Joker', 22, NOW() AT TIME ZONE 'utc');
            INSERT INTO logbook_awards (id, name) VALUES (40, 'Legion of Merit'), (41, 'Meritorious Service Medal');
            INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at) VALUES
              ('curse', 41, 'joker', (NOW() AT TIME ZONE 'utc') - INTERVAL '40 days'),
              ('joker', 41, 'curse', (NOW() AT TIME ZONE 'utc') - INTERVAL '40 days');
            INSERT INTO credits (campaign_id, player_ucid, points) VALUES (1, 'curse', 2000), (1, 'joker', 2000);""")
    p14 = make_plugin(cfg); p14._tasks = set()
    g14 = types.SimpleNamespace(premium_subscribers=[booster(11, 30), booster(22, 30)])
    p14.bot.guilds = [g14]
    await p14._record_boosts([msg(21, 11, 30, '2'), msg(22, 22, 30)])       # Curse 2 boosts, Joker 1
    await p14.sync_boosts(); await p14.sync_boosts()
    check(awards('curse') == ['41'] and credits('curse') == 2000,
          f"already holds the medal: no second medal, nothing paid again (got {awards('curse')}, {credits('curse')})")
    check(awards('joker') == ['41'] and credits('joker') == 2000,
          f"holds it but the bot counts fewer boosts: left alone, nothing deducted (got {awards('joker')}, {credits('joker')})")
    g14.premium_subscribers = [booster(22, 30)]
    await p14.sync_boosts()
    check(awards('curse') == [] and credits('curse') == 2000,
          f"boosts lapse: the medal comes off; credits the bot never paid are not deducted (got {awards('curse')}, {credits('curse')})")

    print()
    print(f'{len(fails)} failure(s)' if fails else 'all AwardAutomation end-to-end checks passed')
    psql(f'DROP DATABASE IF EXISTS {DB};', DSN)
    sys.exit(1 if fails else 0)


asyncio.run(main())
