"""
Hardcore end to end: the real economy.py, policy.py and commands.py against a
real PostgreSQL holding DCSServerBot's schema and hardcore's own tables.

    python3 -B tests/hardcore_e2e_check.py <DCSServerBot checkout> [DSN] [hardcore.yaml]

Mission telemetry is simulated at the boundary the Lua uses (observe /
record_incident / settle), and time is moved by rewriting segment_started_at.
"""
import asyncio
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
DB = 'hc_e2e'
DBDSN = re.sub(r'dbname=\S+', f'dbname={DB}', DSN)
psql = lambda sql: _psql(DBDSN, sql)          # noqa: E731
POOL = Pool(DBDSN)


# ------------------------------------------------------------------ stubs
def install_stubs():
    def passthrough(*a, **k):
        if len(a) == 1 and callable(a[0]) and not k:
            return a[0]
        return lambda f: f

    class Group:
        def __init__(self, *a, **k): pass
        def command(self, *a, **k): return lambda f: f

    class Plugin:
        def __init__(self, bot, eventlistener=None):
            self.bot = bot

        def __class_getitem__(cls, item):
            return cls

    class EventListener:
        def __init__(self, plugin):
            self.plugin, self.bot, self.log, self.apool = plugin, plugin.bot, plugin.log, plugin.apool

    async def running(node, server=None):
        row = await (await POOL.connection().execute("""
            SELECT c.id, c.name FROM campaigns c JOIN campaigns_servers s ON s.campaign_id = c.id
            WHERE s.server_name = %s AND (now() AT TIME ZONE 'utc') BETWEEN c.start
              AND COALESCE(c.stop, now() AT TIME ZONE 'utc')""", (server.name,))).fetchone()
        return (row[0], row[1]) if row else (None, None)

    core = types.ModuleType('core')
    core.Group, core.Plugin, core.EventListener = Group, Plugin, EventListener
    core.PluginRequiredError = RuntimeError
    core.Server = object
    core.Status = types.SimpleNamespace(RUNNING='Running')
    core.event = lambda **k: (lambda f: f)
    core.utils = types.SimpleNamespace(app_has_role=passthrough, get_running_campaign_async=running)

    class Embed:
        def __init__(self, *a, **k): pass
        def __getattr__(self, n): return lambda *a, **k: None

    discord = types.ModuleType('discord')
    discord.Interaction = discord.Member = object
    discord.Embed = Embed
    discord.Forbidden = discord.HTTPException = Exception
    discord.Color = types.SimpleNamespace(blue=lambda: 0, orange=lambda: 0)
    discord.app_commands = types.SimpleNamespace(guild_only=passthrough, describe=passthrough)
    psycopg = types.ModuleType('psycopg')
    rows = types.ModuleType('psycopg.rows')
    rows.dict_row = object()
    psycopg.rows = rows
    services = types.ModuleType('services')
    botmod = types.ModuleType('services.bot')
    botmod.DCSServerBot = object
    sys.modules.update({'core': core, 'discord': discord, 'discord.app_commands': discord.app_commands,
                        'psycopg': psycopg, 'psycopg.rows': rows, 'services': services,
                        'services.bot': botmod})
    pkg = types.ModuleType('plugins')
    pkg.__path__ = [str(REPO / 'plugins')]
    sys.modules['plugins'] = pkg


install_stubs()
import importlib  # noqa: E402
economy_mod = importlib.import_module('plugins.hardcore.economy')
commands_mod = importlib.import_module('plugins.hardcore.commands')


class Log:
    def __init__(self): self.lines = []
    def info(self, m, *a, **k): self.lines.append(('info', m % a if a else m))
    def warning(self, m, *a, **k): self.lines.append(('warning', m % a if a else m))
    def error(self, m, *a, **k): self.lines.append(('error', m % a if a else m))
    def debug(self, *a, **k): pass


class Server:
    def __init__(self, name):
        self.name = name

    def get_player(self, **k): return None
    def get_active_players(self): return []
    async def send_to_dcs(self, data): pass


CFG = {'enabled': True, 'buyin_fee': 500, 'block_minutes': 15, 'normal_reward': 25,
       'hardcore_reward': 37.5, 'death_penalties': {0: 0, 1: 20, 2: 50, 3: 90}, 'dm_receipt': True}


def make(cfg_by_server, max_points=None):
    async def none(*a, **k): return None
    credit = types.SimpleNamespace(get_config=lambda server=None: {'max_points': max_points}
                                   if max_points is not None else {})
    plugin = commands_mod.Hardcore.__new__(commands_mod.Hardcore)
    plugin.log = Log()
    plugin.apool = POOL
    plugin.node = types.SimpleNamespace(apool=POOL)
    servers = {name: Server(name) for name in cfg_by_server}
    plugin.bot = types.SimpleNamespace(servers=servers, cogs={'CreditSystem': credit},
                                       get_member_by_ucid=none, loop=asyncio.get_event_loop())
    plugin.get_config = lambda server=None, plugin_name=None: cfg_by_server.get(server.name if server else None, {})
    plugin.economy = economy_mod.EconomyService(plugin)
    return plugin, servers


def fresh_db():
    _psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    _psql(DSN, f'CREATE DATABASE {DB};')
    psql('CREATE EXTENSION IF NOT EXISTS btree_gist;')
    for f in ['sql/tables.sql', 'plugins/mission/db/tables.sql', 'plugins/gamemaster/db/tables.sql',
              'plugins/creditsystem/db/tables.sql']:
        subprocess.run(['/usr/lib/postgresql/16/bin/psql', DBDSN, '-X', '-q', '-f', str(BOT / f)],
                       capture_output=True)
    psql((REPO / 'plugins/hardcore/db/tables.sql').read_text())
    psql((REPO / 'plugins/hardcore/db/update_v2.0.sql').read_text())
    if (REPO / 'plugins/hardcore/db/update_v2.2.sql').exists():
        psql((REPO / 'plugins/hardcore/db/update_v2.2.sql').read_text())
    psql("""INSERT INTO servers (server_name) VALUES ('Campaign NA'), ('Foothold');
            INSERT INTO campaigns (id, name, start) VALUES (1, 'Dynamic', (NOW() AT TIME ZONE 'utc') - INTERVAL '30 days');
            INSERT INTO campaigns_servers VALUES (1, 'Campaign NA'), (1, 'Foothold');""")


def pilot(ucid, credits=0):
    psql(f"INSERT INTO players (ucid, name) VALUES ({lit(ucid)}, {lit(ucid)});"
         f"INSERT INTO credits VALUES (1, {lit(ucid)}, {credits});")


def balance(ucid):
    return int(psql(f"SELECT points FROM credits WHERE campaign_id=1 AND player_ucid={lit(ucid)};"))


_seq = {'n': 0}


def tele(role='aircraft', **extra):
    _seq['n'] += 1
    return {'role': role, 'epoch': 'e1', 'seq': _seq['n'], 'airborne': role == 'aircraft',
            'protected': False, **extra}


def fly(ucid, minutes):
    """Pretend the open segment started `minutes` ago."""
    psql(f"UPDATE hardcore_sessions SET segment_started_at = timezone('utc', clock_timestamp()) "
         f"- INTERVAL '{minutes} minutes' WHERE player_ucid={lit(ucid)} AND NOT settled;")


fails = []


def check(cond, msg):
    print(('  ok   ' if cond else '  FAIL ') + msg)
    if not cond:
        fails.append(msg)


async def main():
    live = None
    if len(sys.argv) > 3:
        import yaml
        live = yaml.safe_load(open(sys.argv[3]))

    print('\n1. buy-in')
    fresh_db()
    hc, srv = make({'Campaign NA': CFG})
    s = srv['Campaign NA']
    pilot('rich', 1000); pilot('poor', 100)
    ok, msg, bal = await hc.economy.enroll(s, 'rich')
    check(ok and bal == 500 and balance('rich') == 500, f'enroll charges 500 (balance {balance("rich")})')
    ok, msg, _ = await hc.economy.enroll(s, 'rich')
    check(not ok and balance('rich') == 500, 'second enroll refused, nothing charged')
    ok, msg, _ = await hc.economy.enroll(s, 'poor')
    check(not ok and balance('poor') == 100, 'enroll refused below the fee')

    print('\n2. earnings: 31 minutes = 2 blocks')
    pilot('normal', 0)
    for u in ('rich', 'normal'):
        await hc.economy.observe(s, u, u, tele())
        fly(u, 31)
        await hc.economy.settle(s, u)
    check(balance('rich') == 500 + 75, f'Hardcore pays 2 x 37.5 = 75 (got {balance("rich") - 500})')
    check(balance('normal') == 50, f'Normal pays 2 x 25 = 50 (got {balance("normal")})')

    print('\n3. half-credit carry')
    for expected in (37, 38):
        before = balance('rich')
        await hc.economy.observe(s, 'rich', 'rich', tele())
        fly('rich', 16)
        await hc.economy.settle(s, 'rich')
        check(balance('rich') - before == expected, f'1 Hardcore block pays {expected} (got {balance("rich") - before})')

    print('\n4. losses')
    await hc.economy.observe(s, 'rich', 'rich', tele())
    fly('rich', 31)
    await hc.economy.record_incident(s, 'rich', tele(kind='ejection', spawn='u1'))
    check(psql("SELECT active FROM hardcore_status WHERE player_ucid='rich';").strip() == 't',
          'first unprotected ejection: allowance used, Hardcore kept')
    await hc.economy.observe(s, 'rich', 'rich', tele())
    fly('rich', 31)
    await hc.economy.record_incident(s, 'rich', tele(kind='death', spawn='u2'))
    check(psql("SELECT active FROM hardcore_status WHERE player_ucid='rich';").strip() == 'f',
          'unprotected death: Hardcore revoked')
    before = balance('rich')
    await hc.economy.settle(s, 'rich')
    # 4 aircraft blocks, revoked -> Normal 25 each = 100; 2 losses -> 50% -> 50
    check(balance('rich') - before == 50, f'revoked session settles at Normal less 50% (got {balance("rich") - before})')
    await hc.economy.observe(s, 'normal', 'normal', tele())
    await hc.economy.record_incident(s, 'normal', tele(kind='death', spawn='u3', protected=True))
    check(psql("SELECT deaths FROM hardcore_sessions WHERE player_ucid='normal' AND NOT settled;").strip() == '0',
          'protected death is not counted')
    await hc.economy.record_incident(s, 'normal', tele(kind='death', spawn='u3'))
    check(psql("SELECT deaths FROM hardcore_sessions WHERE player_ucid='normal' AND NOT settled;").strip() == '0',
          'a second report for the same aircraft is ignored')
    await hc.economy.settle(s, 'normal')

    print('\n5. support slots pay Normal rate')
    ok, _, _ = await hc.economy.enroll(s, 'rich')
    before = balance('rich')
    await hc.economy.observe(s, 'rich', 'rich', tele(role='support'))
    fly('rich', 31)
    await hc.economy.settle(s, 'rich')
    check(balance('rich') - before == 50, f'Hardcore pilot in a support slot earns 2 x 25 (got {balance("rich") - before})')

    print('\n6. max_points cap')
    fresh_db()
    hc, srv = make({'Campaign NA': CFG}, max_points=1010)
    s = srv['Campaign NA']
    pilot('capped', 1000)
    await hc.economy.observe(s, 'capped', 'capped', tele())
    fly('capped', 31)
    await hc.economy.settle(s, 'capped')
    check(balance('capped') == 1010, f'payout stops at max_points (balance {balance("capped")})')

    print('\n7. restart: stale session closed at its last telemetry, not at restart time')
    pilot('gone', 0)
    await hc.economy.observe(s, 'gone', 'gone', tele())
    psql("UPDATE hardcore_sessions SET segment_started_at = timezone('utc', clock_timestamp()) - INTERVAL '120 minutes',"
         " last_seen_at = timezone('utc', clock_timestamp()) - INTERVAL '89 minutes' WHERE player_ucid='gone';")
    await hc.economy.reconcile_server(s)
    secs = int(psql("SELECT aircraft_seconds FROM hardcore_sessions WHERE player_ucid='gone';"))
    check(30 * 60 <= secs <= 32 * 60 and balance('gone') == 50,
          f'paid 31 confirmed minutes = 2 blocks (counted {secs // 60} min, paid {balance("gone")})')

    print('\n9. losses are remembered across reconnects for the whole mission')
    fresh_db()
    hc, srv = make({'Campaign NA': CFG})
    s = srv['Campaign NA']
    psql("INSERT INTO missions (server_name, mission_name, mission_theatre, mission_start) "
         "VALUES ('Campaign NA', 'm', 'Sinai', (NOW() AT TIME ZONE 'utc') - INTERVAL '3 hours');")
    pilot('phoenix', 0)
    await hc.economy.observe(s, 'phoenix', 'phoenix', tele())
    for i in range(3):
        await hc.economy.record_incident(s, 'phoenix', tele(kind='death', spawn=f'p{i}'))
        await hc.economy.observe(s, 'phoenix', 'phoenix', tele())
    await hc.economy.settle(s, 'phoenix')                     # disconnects after 3 deaths
    before = balance('phoenix')
    await hc.economy.observe(s, 'phoenix', 'phoenix', tele())  # reconnects
    deaths = int(psql("SELECT deaths FROM hardcore_sessions WHERE player_ucid='phoenix' AND NOT settled;"))
    check(deaths == 3, f'reconnected pilot still has 3 losses (got {deaths})')
    fly('phoenix', 31)
    await hc.economy.settle(s, 'phoenix')
    check(balance('phoenix') - before == 5, f'2 blocks at 90% penalty pay 5 (got {balance("phoenix") - before})')
    psql("INSERT INTO missions (server_name, mission_name, mission_theatre) VALUES ('Campaign NA', 'm2', 'Sinai');")
    await hc.economy.observe(s, 'phoenix', 'phoenix', tele())
    deaths = int(psql("SELECT deaths FROM hardcore_sessions WHERE player_ucid='phoenix' AND NOT settled;"))
    check(deaths == 0, f'a new mission starts the count at 0 (got {deaths})')
    await hc.economy.settle(s, 'phoenix')

    print('\n8. player commands with the LIVE hardcore.yaml')
    if live:
        enabled = [k for k, v in live.items() if k not in ('DEFAULT', 'commands')
                   and {**live.get('DEFAULT', {}), **(v or {})}.get('enabled')]
        cfgs = {name: {**live['DEFAULT'], **(live[name] or {})} for name in enabled}
        psql("INSERT INTO servers VALUES ('DCS.dcs_serverrelease'), ('JSH Dedicated Campaign') ON CONFLICT DO NOTHING;"
             "INSERT INTO campaigns_servers VALUES (1, 'DCS.dcs_serverrelease'), (1, 'JSH Dedicated Campaign');")
        hc, _ = make(cfgs)
        server = await hc.resolve_economy_server()
        check(server is not None,
              f'/hardcore status|join can pick an economy server (enabled instances: {enabled})')
        psql("INSERT INTO players VALUES ('flying') ON CONFLICT DO NOTHING;"
             "INSERT INTO hardcore_sessions (server_name, player_ucid, campaign_id) VALUES ('JSH Dedicated Campaign', 'flying', 1);")
        server = await hc.resolve_economy_server('flying')
        check(server and server.name == 'JSH Dedicated Campaign', 'status reports the server the pilot is flying on')
    else:
        print('  (skipped: pass hardcore.yaml as the third argument)')

    print()
    print(f'{len(fails)} failure(s)' if fails else 'all Hardcore end-to-end checks passed')
    _psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    sys.exit(1 if fails else 0)


asyncio.run(main())
