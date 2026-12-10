"""
jsh_tasking end to end: the real cog against a real PostgreSQL, with Discord
replaced by stubs that record what would be sent. Each scenario builds its own
database, so it tests the SQL as well as the logic.

    python3 -B tests/tasking_e2e_check.py [DSN]

Needs neither discord.py, psycopg nor the bot.
"""
import asyncio
import datetime as dt
import importlib
import itertools
import pathlib
import subprocess
import sys
import types

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'tests'))
import pg_stub  # noqa: E402

DSN = sys.argv[1] if len(sys.argv) > 1 else 'host=/var/tmp/pgtest dbname=postgres user=postgres'
DB = 'jsh_tasking_e2e'
DBDSN = DSN.replace('dbname=postgres', f'dbname={DB}')
ids = itertools.count(1000)


def psql(sql, dsn=None):
    return pg_stub.psql(dsn or DBDSN, sql)


# ----------------------------------------------------------------- stubs
class Embed:
    def __init__(self, title=None, description=None, colour=None, **k):
        self.title, self.description, self.fields, self.footer = title, description, [], None

    def add_field(self, name, value, inline=True):
        self.fields.append((name, value, inline))

    def set_image(self, url):
        self.image = url

    def set_footer(self, text):
        self.footer = text
        return self

    def field(self, name):
        return next((v for n, v, _ in self.fields if n == name), None)


class Item:
    def __init__(self, custom_id=None, label=None, placeholder=None, options=(), min_values=1, max_values=1,
                 row=None, style=None, url=None, **k):
        self.custom_id, self.label, self.placeholder, self.options = custom_id, label, placeholder, list(options)
        self.max_values, self.row, self.url, self.values = max_values, row, url, []
        self.callback = None


class View:
    def __init__(self, timeout=None):
        self.children = []

    def add_item(self, item):
        self.children.append(item)

    def stop(self):
        pass

    def item(self, text):
        """A child whose label, placeholder or custom_id contains `text`."""
        return next(c for c in self.children
                    if text in f"{c.label or ''}|{c.placeholder or ''}|{c.custom_id or ''}")


class Modal:
    def __init_subclass__(cls, **k):
        pass

    def __init__(self):
        self.children = []

    def add_item(self, item):
        self.children.append(item)


class TextInput:
    def __init__(self, **k):
        self.label = k.get('label')
        self.value = k.get('default') or ''


class Option:
    def __init__(self, label, value, default=False, description=None):
        self.label, self.value, self.default, self.description = label, value, default, description


class NotFound(Exception):
    pass


class Message:
    def __init__(self, channel, content=None, embed=None, view=None):
        self.id = next(ids)
        self.channel, self.content, self.embed, self.view = channel, content, embed, view
        self.jump_url = f"https://discord.com/channels/1/{channel.id}/{self.id}"
        self.pinned = False

    async def edit(self, embed=None, view=None, **k):
        self.embed, self.view = embed or self.embed, view or self.view

    async def delete(self):
        self.channel.messages.pop(self.id, None)


class Scheduled:
    def __init__(self, eid, start):
        self.id, self.start_time = eid, start
        self.url = f"https://discord.com/events/1/{eid}"


class Guild:
    id = 1
    default_role = me = object()

    def __init__(self):
        self.events = {}

    def get_scheduled_event(self, eid):
        return self.events.get(eid)

    async def fetch_scheduled_event(self, eid):
        if eid not in self.events:
            raise NotFound(f"Unknown Guild Scheduled Event {eid}")
        return self.events[eid]


class Channel:
    def __init__(self, cid, guild):
        self.id, self.guild, self.messages = cid, guild, {}
        self.mention = f"<#{cid}>"

    async def send(self, content=None, embed=None, view=None, **k):
        m = Message(self, content, embed, view)
        self.messages[m.id] = m
        return m

    async def fetch_message(self, mid):
        if mid not in self.messages:
            raise NotFound(mid)
        return self.messages[mid]

    async def purge(self, limit=None, check=None, oldest_first=False):
        self.messages = {i: m for i, m in self.messages.items() if m.pinned}

    async def set_permissions(self, *a, **k):
        pass

    def tasking_posts(self):
        return [m for m in self.messages.values() if m.view is not None]


class Response:
    def __init__(self, it):
        self.it, self.done = it, False

    def is_done(self):
        return self.done

    async def defer(self, **k):
        self.done = True

    async def send_message(self, content=None, view=None, **k):
        self.done = True
        self.it.sent.append((content, view))

    async def edit_message(self, content=None, view=None, **k):
        self.done = True
        self.it.edited.append((content, view))

    async def send_modal(self, modal):
        self.done = True
        self.it.modal = modal


class Followup:
    def __init__(self, it):
        self.it = it

    async def send(self, content=None, view=None, **k):
        self.it.sent.append((content, view))


class Interaction:
    def __init__(self, uid=1, name='Curse', admin=False):
        self.user = types.SimpleNamespace(id=uid, display_name=name,
                                          roles=[types.SimpleNamespace(name='DCS Admin')] if admin else [])
        self.response, self.followup = Response(self), Followup(self)
        self.sent, self.edited, self.modal, self.channel = [], [], None, None

    def last_view(self):
        return next(v for _, v in reversed(self.sent + self.edited) if v is not None)

    def last_text(self):
        return next(c for c, _ in reversed(self.sent + self.edited) if c)


def install_stubs():
    def passthrough(*a, **k):
        if len(a) == 1 and callable(a[0]) and not k:
            return a[0]
        return lambda f: f

    class Cmd:
        def __init__(self, f):
            self.f = f

        def autocomplete(self, name):
            return lambda g: g

    class Group:
        def __init__(self, *a, **k):
            pass

        def command(self, *a, **k):
            return lambda f: Cmd(f)

    class Plugin:
        def __init__(self, bot, eventlistener=None):
            self.bot = bot

        async def cog_load(self):
            pass

    class Loop:
        def __init__(self, f):
            self.f = f

        def before_loop(self, f):
            return f

    core = types.ModuleType('core')
    core.Plugin, core.Group, core.DEFAULT_TAG = Plugin, Group, 'DEFAULT'
    core.utils = types.SimpleNamespace(safe_start=lambda *a: None, safe_cancel=passthrough)
    discord = types.ModuleType('discord')
    discord.Embed, discord.Message, discord.NotFound = Embed, Message, NotFound
    discord.Forbidden, discord.HTTPException = PermissionError, Exception
    discord.Interaction, discord.TextChannel = Interaction, Channel
    discord.abc = types.SimpleNamespace(Messageable=object, User=object)
    discord.Colour = lambda v=0: v
    discord.Colour.dark_grey = lambda: 0
    discord.ButtonStyle = types.SimpleNamespace(primary=1, secondary=2, success=3, danger=4)
    discord.TextStyle = types.SimpleNamespace(short=1, paragraph=2)
    discord.SelectOption = Option
    discord.Object = lambda i: i
    discord.AllowedMentions = type('AllowedMentions', (), {
        '__init__': lambda self, **k: None, 'none': staticmethod(lambda: None)})
    discord.ui = types.SimpleNamespace(View=View, Select=Item, Button=Item, Modal=Modal, TextInput=TextInput)
    app_commands = types.SimpleNamespace(guild_only=passthrough, describe=passthrough)

    class Choice:
        def __init__(self, name, value):
            self.name, self.value = name, value

        def __class_getitem__(cls, item):
            return cls
    app_commands.Choice = Choice
    discord.app_commands = app_commands
    ext = types.ModuleType('discord.ext')
    ext.tasks = types.SimpleNamespace(loop=lambda **k: (lambda f: Loop(f)))
    psycopg = types.ModuleType('psycopg')
    rows = types.ModuleType('psycopg.rows')
    rows.dict_row = object()
    pjson = types.ModuleType('psycopg.types.json')

    class Json:
        def __init__(self, obj):
            self.obj = obj

    class Jsonb(Json):
        pass
    pjson.Json, pjson.Jsonb = Json, Jsonb
    services = types.ModuleType('services')
    bot = types.ModuleType('services.bot')
    bot.DCSServerBot = object
    sys.modules.update({'core': core, 'discord': discord, 'discord.app_commands': app_commands,
                        'discord.ext': ext, 'discord.ext.tasks': ext.tasks, 'psycopg': psycopg,
                        'psycopg.rows': rows, 'psycopg.types': types.ModuleType('psycopg.types'),
                        'psycopg.types.json': pjson, 'services': services, 'services.bot': bot})
    pkg = types.ModuleType('plugins')
    pkg.__path__ = [str(REPO / 'plugins')]
    sys.modules['plugins'] = pkg


install_stubs()
tk = importlib.import_module('plugins.jsh_tasking.commands')
model = importlib.import_module('plugins.jsh_tasking.model')


class Log:
    def __init__(self):
        self.lines = []

    def info(self, m, *a, **k): self.lines.append(('info', m))
    def warning(self, m, *a, **k): self.lines.append(('warning', m))
    def error(self, m, *a, **k): self.lines.append(('error', m))
    def exception(self, m, *a, **k): self.lines.append(('error', m))


CFG = {
    'enabled': True, 'channel': 77, 'admin_roles': ['DCS Admin'], 'pilot_roles': [5],
    'fixed_wing': ['F-16C', 'F/A-18C', 'A-10C II', 'AV-8B', 'F-15E'],
    'rotary_wing': ['Ka-50', 'AH-64D Pilot', 'UH-1H', 'AH-64D CPG'],
    'taskings': ['CAP', 'CAS', 'DEAD', 'Strike'],
    'capabilities': {'UH-1H': ['CAS'], 'AH-64D Pilot': ['CAS', 'DEAD'], 'AH-64D CPG': ['CAS', 'DEAD']},
    'events': [{'key': 'friday', 'title': 'Friday Op', 'discord_event': 900},
               {'key': 'sunday', 'title': 'Sunday Op'}],
}


def make(cfg=None):
    guild = Guild()
    channel = Channel(77, guild)
    views = []
    async def ready():
        pass
    bot = types.SimpleNamespace(get_channel=lambda cid: channel if int(cid) == 77 else None, wait_until_ready=ready,
                                add_view=lambda v, message_id=None: views.append((v, message_id)))
    p = tk.Tasking.__new__(tk.Tasking)
    tk.Tasking.__init__(p, bot)
    p.locals = {'DEFAULT': cfg or CFG}
    p.apool = pg_stub.Pool(DBDSN)
    p.log = Log()
    p.node = types.SimpleNamespace(master=True)
    return p, channel, guild, views


def fresh_db(tables=None):
    pg_stub.psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    pg_stub.psql(DSN, f'CREATE DATABASE {DB};')
    psql(tables or (REPO / 'plugins/jsh_tasking/db/tables.sql').read_text())


fails = []


def check(cond, msg):
    print(('  ok   ' if cond else '  FAIL ') + msg)
    if not cond:
        fails.append(msg)


def post(channel, key):
    """The live message for an event, by its title."""
    title = dict(friday='Friday Op', sunday='Sunday Op')[key]
    return next(m for m in channel.tasking_posts() if m.embed.title == title)


async def click(view, text, it):
    await view.item(text).callback(it)


async def choose(view, text, values, it):
    select = view.item(text)
    select.values = list(values)
    await select.callback(it)


async def sign_up(p, channel, event, fw=None, rw=None, taskings=None, uid=1, name='Curse'):
    """Open the picker, change only what is given, Submit, then the tasking step."""
    it = Interaction(uid, name)
    await click(post(channel, event).view, 'signup', it)
    view = it.last_view()
    if fw is not None:
        await choose(view, 'Fixed wing', fw, Interaction(uid, name))
    if rw is not None:
        await choose(view, 'Rotary wing', rw, Interaction(uid, name))
    submit = Interaction(uid, name)
    await click(view, 'Submit', submit)
    if submit.edited and submit.edited[-1][1] is not None:          # step 2: taskings per aircraft
        step2 = submit.edited[-1][1]
        for aircraft, tasks in (taskings or {}).items():
            await choose(step2, f'{aircraft}: taskings', tasks, Interaction(uid, name))
        done = Interaction(uid, name)
        await click(step2, 'Submit', done)
        return done
    return submit


async def main():
    start = dt.datetime(2026, 12, 11, 19, tzinfo=dt.timezone.utc)

    print('\n1. weekly reset: one post per event')
    fresh_db()
    p, channel, guild, views = make()
    guild.events[900] = Scheduled(900, start)
    await p.cog_load()
    posted = await p.reset()
    check(len(posted) == 2 and [m.embed.title for m in posted] == ['Friday Op', 'Sunday Op'],
          f"two posts, Friday then Sunday (got {[m.embed.title for m in posted]})")
    fri, sun = post(channel, 'friday'), post(channel, 'sunday')
    names = [n for n, _, _ in fri.embed.fields]
    check('Required Mods' not in names and 'Host' not in names, f"no Required Mods / Host fields ({names[:4]})")
    ts = int(start.timestamp())
    check(fri.embed.field('Time').removesuffix('\n\u200b') == f"<t:{ts}:F> (<t:{ts}:R>) — [Event](https://discord.com/events/1/900)",
          f"Friday's time comes from Discord event 900 (got {fri.embed.field('Time')})")
    check(sun.embed.field('Time') is None, "Sunday has no event and no /tasking details time: no Time field")
    labels = [c.label for c in fri.view.children]
    check('Unsure' in labels and 'Tentative' not in labels, f"buttons say Unsure ({labels})")
    check(fri.view.item('signup').custom_id != sun.view.item('signup').custom_id,
          "each post has its own persistent button ids")

    print('\n2. sign-up: separate fixed- and rotary-wing menus, Submit, taskings per aircraft')
    it = Interaction()
    await click(fri.view, 'signup', it)
    picker = it.last_view()
    placeholders = [c.placeholder for c in picker.children if c.placeholder]
    check(len(placeholders) == 2 and 'Fixed wing' in placeholders[0] and 'Rotary wing' in placeholders[1],
          f"two menus (got {placeholders})")
    check([o.label for o in picker.item('Rotary wing').options] == ['Ka-50', 'AH-64D Pilot', 'UH-1H', 'AH-64D CPG'],
          "the rotary menu holds only helicopters")
    await choose(picker, 'Fixed wing', ['F/A-18C'], Interaction())
    await choose(picker, 'Rotary wing', ['Ka-50'], Interaction())
    rows = psql("SELECT count(*) FROM jsh_tasking_roles;").strip()
    check(rows == '0', "changing a menu saves nothing before Submit")
    submit = Interaction()
    await click(picker, 'Submit', submit)
    step2 = submit.edited[-1][1]
    check([c.placeholder for c in step2.children if c.placeholder] == ['F/A-18C: taskings', 'Ka-50: taskings'],
          "step 2 has one tasking menu per aircraft")
    await choose(step2, 'F/A-18C: taskings', ['DEAD', 'Strike'], Interaction())
    await choose(step2, 'Ka-50: taskings', ['CAS'], Interaction())
    check(psql("SELECT count(*) FROM jsh_tasking_roles;").strip() == '0', "still nothing saved before the second Submit")
    await click(step2, 'Submit', Interaction())
    fri = post(channel, 'friday')
    check(fri.embed.field('F/A-18C (1)') == '• Curse [DEAD/Strike] +', f"Hornet column (got {fri.embed.field('F/A-18C (1)')})")
    check(fri.embed.field('Ka-50 (1)') == '• Curse [CAS] +', f"Ka-50 column has its own tasking (got {fri.embed.field('Ka-50 (1)')})")
    names = [n for n, _, _ in fri.embed.fields]
    check(names.index('Ka-50 (1)') == names.index('F/A-18C (1)') + 2 and names[names.index('F/A-18C (1)') + 1] == '​',
          "rotary wing starts its own row in the post")
    check(post(channel, 'sunday').embed.field('Ka-50 (1)') is None, "Sunday's post is untouched")

    print('\n3. reopening keeps what was picked unless changed')
    await sign_up(p, channel, 'friday')                        # touch nothing, Submit twice
    fri = post(channel, 'friday')
    check(fri.embed.field('Ka-50 (1)') == '• Curse [CAS] +' and fri.embed.field('F/A-18C (1)') == '• Curse [DEAD/Strike] +',
          f"untouched menus keep their defaults ({fri.embed.field('Ka-50 (1)')})")
    await sign_up(p, channel, 'friday', rw=[], taskings={'F/A-18C': ['CAP']})
    fri = post(channel, 'friday')
    check(fri.embed.field('Ka-50 (1)') is None and fri.embed.field('F/A-18C (1)') == '• Curse [CAP]',
          f"dropping the Ka-50 and re-tasking the Hornet (got {fri.embed.field('F/A-18C (1)')})")
    too_many = await sign_up(p, channel, 'friday', fw=['F-16C', 'F/A-18C', 'A-10C II', 'AV-8B'], rw=['Ka-50'])
    check('at most 4' in too_many.last_text(), f"five aircraft refused ({too_many.last_text()})")

    print('\n4. flight packages: create, join, leave; callsigns from the primary role')

    def said(it):
        """The last ephemeral reply (followup), not the edited form."""
        return next((c for c, _ in reversed(it.sent) if c), '')

    def flights_count():
        return int(psql("SELECT count(*) FROM jsh_tasking_flights;").strip())

    async def step(view, text, values, uid=1, name='Curse'):
        """Change a menu that redraws the form; return the new form."""
        it = Interaction(uid, name)
        await choose(view, text, values, it)
        return it.edited[-1][1] if it.edited and it.edited[-1][1] is not None else view

    async def create(uid, name, aircraft=None, taskings=(), primary=None, similar=False):
        it = Interaction(uid, name)
        await click(post(channel, 'friday').view, 'flight_create', it)
        view = it.last_view()
        if aircraft:
            view = await step(view, 'Your aircraft', [aircraft], uid, name)
        view = await step(view, 'Taskings (one', list(taskings), uid, name)
        if primary:
            view = await step(view, 'Primary role', [primary], uid, name)
        view = await step(view, 'Similar (all one', ['Similar' if similar else 'Dissimilar'], uid, name)
        before = flights_count()
        done = Interaction(uid, name)
        await click(view, 'Submit', done)
        return done, view, before

    async def join(uid, name, flight_title, aircraft=None):
        it = Interaction(uid, name)
        await click(post(channel, 'friday').view, 'flight_join', it)
        if 'Pick a flight' not in said(it):
            return it
        view = it.last_view()
        menu = view.item('Flight')
        value = next(o.value for o in menu.options if o.label == flight_title)
        view = await step(view, 'Flight', [value], uid, name)
        if aircraft:
            await choose(view, 'Your aircraft in it', [aircraft], Interaction(uid, name))
        done = Interaction(uid, name)
        await click(view, 'Submit', done)
        return done

    def packages():
        fri = post(channel, 'friday')
        return {n: v for n, v, _ in fri.embed.fields if n.startswith('Packages') or ' · ' in n or n == 'More flights'}

    labels = [c.label for c in post(channel, 'friday').view.children]
    check('Create flight' in labels and 'Join flight' in labels and 'Leave flight' in labels
          and 'Winglead' not in labels, f"flight buttons replace Winglead ({labels})")
    check(post(channel, 'friday').embed.field('Taskings / Winglead ★') is None
          and post(channel, 'friday').embed.field('Packages') == 'No flights yet: **Create flight** to start one.',
          "Packages replaces the Taskings / Winglead field")

    await sign_up(p, channel, 'friday', fw=['F/A-18C'], rw=['Ka-50'],
                  taskings={'F/A-18C': ['CAP', 'DEAD'], 'Ka-50': ['CAS']})
    await sign_up(p, channel, 'friday', fw=['F-16C'], rw=[], taskings={'F-16C': ['DEAD', 'CAP']}, uid=2, name='Papa')
    await sign_up(p, channel, 'friday', fw=['F-16C'], rw=[], taskings={'F-16C': ['DEAD']}, uid=4, name='Kite')

    done, form, before = await create(1, 'Curse', 'F/A-18C', ['CAP', 'DEAD'], 'DEAD')
    check(before == 0, "the form saves nothing before Submit")
    check([o.label for o in form.item('Primary role').options] == ['CAP', 'DEAD'],
          "the primary role is picked from the flight's own taskings")
    lead = said(done)
    dead_pool = tk.model.DEFAULT_POOLS['DEAD']
    name1 = next((n for n in dead_pool if f"You lead **{n} 1**" in lead), None)
    check(name1 is not None and 'DEAD/CAP' in lead, f"random callsign from the DEAD pool ({lead})")
    title1 = f"{name1} 1 · DEAD/CAP · mixed"
    check(packages().get(title1) == '1-1 ★ Curse — F/A-18C\n*3 open*' and packages().get('Packages') == '1 flight · 1 aircraft · 3 open',
          f"the flight on the post ({packages()})")

    await join(2, 'Papa', title1)
    await join(4, 'Kite', title1)
    check(packages().get(title1) == '1-1 ★ Curse — F/A-18C\n1-3 Papa — F-16C\n1-4 Kite — F-16C\n*1 open*',
          f"one type per element: the F-16s take 1-3 and 1-4 ({packages().get(title1)!r})")
    check(packages().get('Packages') == '1 flight · 3 aircraft · 1 open', "the heading counts, with no blank line")

    done, _, _ = await create(2, 'Papa', None, ['DEAD'], None, similar=True)
    name2 = next((n for n in dead_pool if f"You lead **{n} 1**" in said(done)), None)
    check(name2 not in (None, name1), f"a second DEAD flight draws an unused name ({name1}, {name2})")
    title2 = f"{name2} 1 · DEAD · F-16C only"
    check(packages().get(title2) == '1-1 ★ Papa\n*3 open*', f"a Similar flight ({packages().get(title2)!r})")
    nope = await join(1, 'Curse', title2)
    check('No flight has a seat' in said(nope), f"a Similar F-16 flight takes no F/A-18 ({said(nope)})")

    done, _, _ = await create(1, 'Curse', 'Ka-50', ['CAS'])
    heli = tk.model.DEFAULT_POOLS['Attack helicopters']
    check(any(f"You lead **{n} 1**" in said(done) for n in heli),
          f"a helicopter flying CAS draws from the attack-helicopter pool ({said(done)})")
    check(int(psql("SELECT count(*) FROM jsh_tasking_flight_seats WHERE discord_id = 1;").strip()) == 2,
          "one pilot, two flights (two modules)")

    it = Interaction(1, 'Curse')
    await click(post(channel, 'friday').view, 'flight_leave', it)
    menu = it.last_view().item('Flights to leave')
    fid1 = next(o.value for o in menu.options if o.label == title1)
    await choose(it.last_view(), 'Flights to leave', [fid1], Interaction(1, 'Curse'))
    await click(it.last_view(), 'Submit', Interaction(1, 'Curse'))
    check(packages().get(title1, '').startswith('1-1 ★ Papa — F-16C\n1-4 Kite'),
          f"the lead leaves: the next seat leads ({packages().get(title1)!r})")

    await click(post(channel, 'friday').view, 'withdraw', Interaction(2, 'Papa'))
    check(title2 not in packages() and packages().get(title1, '').startswith('1-1 ★ Kite — F-16C'),
          f"withdrawing empties Papa's flight (gone) and hands the other to Kite ({list(packages())})")
    changed = await sign_up(p, channel, 'friday', fw=['F/A-18C'], rw=[], taskings={'F/A-18C': ['DEAD']},
                            uid=4, name='Kite')
    check(title1 not in packages() and 'Left 1 flight' in said(changed),
          f"dropping the aircraft leaves its seat; the empty flight goes ({said(changed)})")

    p.locals['DEFAULT']['flights'] = {'callsigns': 'pick'}
    done, form, _ = await create(4, 'Kite', None, ['DEAD'])
    pick = done.last_view()
    check(isinstance(pick, tk.CallsignPickView), "callsigns: pick asks for the name")
    await choose(pick, 'Callsign', ['Reaper'], Interaction(4, 'Kite'))
    picked = Interaction(4, 'Kite')
    await click(pick, 'Submit', picked)
    done, _, _ = await create(4, 'Kite', None, ['DEAD'])
    second = done.last_view()
    check('Reaper 2' in [o.label for o in second.item('Callsign').options], "a name in use is offered with its next number")
    await choose(second, 'Callsign', ['Reaper'], Interaction(4, 'Kite'))
    again = Interaction(4, 'Kite')
    await click(second, 'Submit', again)
    check('**Reaper 1**' in said(picked) and '**Reaper 2**' in said(again),
          f"picked: Reaper 1, then Reaper 2 ({said(picked)} / {said(again)})")
    p.locals['DEFAULT'].pop('flights')
    check(not any(' · ' in n for n, _, _ in post(channel, 'sunday').embed.fields), "Sunday has no flights")
    print('\n4b. multicrew: a crew shares one aircraft seat')
    psql("DELETE FROM jsh_tasking_flights;")
    crews = [(1, 'Curse', 'AH-64D Pilot'), (5, 'Fred', 'AH-64D CPG'), (6, 'Goku', 'AH-64D Pilot'),
             (7, 'Wraith', 'AH-64D CPG')]
    for uid, who, module in crews:
        await sign_up(p, channel, 'friday', fw=[], rw=[module], taskings={module: ['CAS']}, uid=uid, name=who)
    done, _, _ = await create(1, 'Curse', None, ['CAS'], similar=True)
    heli = tk.model.DEFAULT_POOLS['Attack helicopters']
    name = next((n for n in heli if f"**{n} 1**" in said(done)), None)
    title = f"{name} 1 · CAS · AH-64D only"
    joined = await join(5, 'Fred', title)
    check('-1** in the AH-64D CPG, with Curse' in said(joined), f"the CPG joins the lead's AH-64D ({said(joined)})")
    await join(6, 'Goku', title)
    await join(7, 'Wraith', title)
    check(packages().get(title) == f'1-1 ★ Curse (Pilot) · Fred (CPG)\n1-2 Goku (Pilot) · Wraith (CPG)\n*2 open*',
          f"two crewed AH-64Ds: four people, two seats, two open ({packages().get(title)!r})")
    check(packages().get('Packages') == '1 flight · 2 aircraft (4 crew) · 2 open', f"the count ({packages().get('Packages')})")
    check(int(psql("SELECT count(*) FROM jsh_tasking_flight_seats;").strip()) == 4
          and int(psql("SELECT count(DISTINCT seat) FROM jsh_tasking_flight_seats;").strip()) == 2,
          "stored as 4 crew in 2 aircraft seats")
    print('\n4c. flight settings: radio (lead) and closing an aircraft to crew (its pilot)')

    async def settings(uid, who):
        it = Interaction(uid, who)
        await click(post(channel, 'friday').view, 'flight_settings', it)
        return it.last_view(), said(it)

    view, _ = await settings(6, 'Goku')
    labels = [c.label for c in view.children if c.label]
    check('Set radio' not in labels and 'Close to crew' in labels,
          f"Goku isn't the lead (no radio) but pilots an AH-64D (can close it) ({labels})")
    view, _ = await settings(1, 'Curse')
    ask = Interaction(1, 'Curse')
    await click(view, 'Set radio', ask)
    ask.modal.radio.value = '251,5'
    told = Interaction(1, 'Curse')
    await ask.modal.on_submit(told)
    check(packages().get(title, '').startswith('Radio: **251.500 MHz**\n1-1 ★ Curse') and '251.500 MHz' in said(told),
          f"the lead sets the radio, tidied ({said(told)})")
    view, _ = await settings(1, 'Curse')
    ask = Interaction(1, 'Curse')
    await click(view, 'Set radio', ask)
    ask.modal.radio.value = 'Texaco'
    told = Interaction(1, 'Curse')
    await ask.modal.on_submit(told)
    check('Radio not changed' in said(told) and 'Radio: **251.500 MHz**' in packages().get(title, ''),
          f"a radio in neither format is refused ({said(told)})")
    view, _ = await settings(1, 'Curse')
    shut = Interaction(1, 'Curse')
    await click(view, 'Close to crew', shut)
    check('Fred is already in your AH-64D' in said(shut), f"closing with a CPG aboard is refused ({said(shut)})")
    await click(post(channel, 'friday').view, 'withdraw', Interaction(7, 'Wraith'))
    await sign_up(p, channel, 'friday', fw=[], rw=['AH-64D CPG'], taskings={'AH-64D CPG': ['CAS']}, uid=7, name='Wraith')
    view, _ = await settings(6, 'Goku')
    shut = Interaction(6, 'Goku')
    await click(view, 'Close to crew', shut)
    check('**closed**' in said(shut) and '1-2 Goku (Pilot) · *crew closed*' in packages().get(title, ''),
          f"Goku flies alone: the post says so ({packages().get(title)!r})")
    joined = await join(7, 'Wraith', title)
    check('-3** in the AH-64D CPG' in said(joined) or '-4** in the AH-64D CPG' in said(joined),
          f"a CPG can't join a closed AH-64D and takes a new seat ({said(joined)})")
    view, _ = await settings(6, 'Goku')
    await click(view, 'Open to crew', Interaction(6, 'Goku'))
    check('1-2 Goku (Pilot) · *CPG open*' in packages().get(title, ''), "opened again")
    out = Interaction(7, 'Wraith')                       # back into Goku's AH-64D for what follows
    await click(post(channel, 'friday').view, 'flight_leave', out)
    await choose(out.last_view(), 'Flights to leave', [out.last_view().item('Flights to leave').options[0].value],
                 Interaction(7, 'Wraith'))
    await click(out.last_view(), 'Submit', Interaction(7, 'Wraith'))
    await join(7, 'Wraith', title)
    psql("UPDATE jsh_tasking_flights SET radio = '';")

    gone = Interaction(1, 'Curse')
    await click(post(channel, 'friday').view, 'withdraw', gone)
    check(packages().get(title) == '1-1 ★ Goku (Pilot) · Wraith (CPG)\n*3 open*' and '<@5>' in said(gone),
          f"the lead pilot leaves and takes his CPG; the next AH-64D leads ({packages().get(title)!r}, {said(gone)})")
    check(int(psql("SELECT count(*) FROM jsh_tasking_flight_seats WHERE discord_id = 5;").strip()) == 0,
          "Fred has no seat left, and is still signed up")
    await join(5, 'Fred', title)
    check(packages().get(title) == '1-1 ★ Goku (Pilot) · Wraith (CPG)\n1-2 Fred (CPG) · *Pilot open*\n*2 open*',
          f"Goku's AH-64D has a CPG, so Fred takes a second one, pilot open ({packages().get(title)!r})")
    out = Interaction(5, 'Fred')
    await click(post(channel, 'friday').view, 'flight_leave', out)
    await choose(out.last_view(), 'Flights to leave', [out.last_view().item('Flights to leave').options[0].value],
                 Interaction(5, 'Fred'))
    await click(out.last_view(), 'Submit', Interaction(5, 'Fred'))
    check(packages().get(title) == '1-1 ★ Goku (Pilot) · Wraith (CPG)\n*3 open*',
          f"a CPG leaving takes nobody with him ({packages().get(title)!r})")
    left = Interaction(6, 'Goku')
    await click(post(channel, 'friday').view, 'flight_leave', left)
    await choose(left.last_view(), 'Flights to leave', [left.last_view().item('Flights to leave').options[0].value],
                 Interaction(6, 'Goku'))
    done = Interaction(6, 'Goku')
    await click(left.last_view(), 'Submit', done)
    check(title not in packages() and '<@7>' in said(done),
          f"Leave flight as the pilot takes the CPG too; the empty flight goes ({said(done)})")
    psql("DELETE FROM jsh_tasking_flights;")
    for uid, who, _ in crews[1:]:
        await click(post(channel, 'friday').view, 'withdraw', Interaction(uid, who))
    await sign_up(p, channel, 'friday', fw=['F/A-18C'], rw=[], taskings={'F/A-18C': ['CAP']})
    await sign_up(p, channel, 'sunday', fw=['F-16C'], taskings={'F-16C': ['DEAD']}, uid=2, name='Papa')

    print('\n5. Unsure, Declined, support roles')
    await click(post(channel, 'friday').view, 'unsure', Interaction())
    fri = post(channel, 'friday')
    check(fri.embed.field('Unsure') == 'Curse' and fri.embed.field('Tentative') is None, "Unsure field")
    check(fri.embed.fields[-1][1].startswith('* = Unsure'), f"legend (got {fri.embed.fields[-1][1]})")
    await click(post(channel, 'friday').view, 'support0', Interaction(3, 'Kite'))
    check(post(channel, 'friday').embed.field('GCI (1)') == '• Kite', "GCI button")

    print('\n6. reminder: one role ping, no individual pilots')
    await p.remind()
    sent = [m.content for m in channel.messages.values() if m.content and 'Reminder' in m.content]
    check(len(sent) == 1 and sent[0].startswith('<@&5> ') and '<@1>' not in sent[0] and '<@2>' not in sent[0]
          and 'Friday Op:' in sent[0] and 'Sunday Op:' in sent[0],
          f"one reminder pinging @Pilots (pilot_roles), linking both posts ({sent})")
    quiet = dict(CFG, pilot_roles=[])
    p.locals['DEFAULT'] = quiet
    await p.remind()
    check(len([m for m in channel.messages.values() if m.content and 'Reminder' in m.content]) == 1
          and any('pilot_roles' in m for lvl, m in p.log.lines if lvl == 'warning'),
          "no pilot_roles: no reminder, and a warning, rather than pinging each pilot")
    p.locals['DEFAULT'] = CFG

    print('\n7. the Discord event moves on: the post follows')
    guild.events[900] = Scheduled(900, start + dt.timedelta(days=7))
    await p.schedule.f(p)
    nxt = int((start + dt.timedelta(days=7)).timestamp())
    check(f"<t:{nxt}:F>" in post(channel, 'friday').embed.field('Time'), "time redrawn to the next occurrence")
    del guild.events[900]
    await p.details.f(p, Interaction(admin=True), event='friday', time='2026-12-18 20:00')
    fri = post(channel, 'friday')
    warned = [m for lvl, m in p.log.lines if lvl == 'warning' and '900' in m]
    check('[Event]' not in fri.embed.field('Time') and len(warned) == 1,
          f"missing Discord event: /tasking details time shown, one warning ({fri.embed.field('Time')})")
    await p.refresh('friday')
    check(len([m for lvl, m in p.log.lines if lvl == 'warning' and '900' in m]) == 1, "warned once only")

    print('\n10. capabilities: each aircraft offers only what it can fly')
    it = Interaction(5, 'Huey')
    await click(post(channel, 'friday').view, 'signup', it)
    picker = it.last_view()
    await choose(picker, 'Rotary wing', ['UH-1H', 'AH-64D Pilot'], Interaction(5, 'Huey'))
    await choose(picker, 'Fixed wing', ['F-16C'], Interaction(5, 'Huey'))
    submit = Interaction(5, 'Huey')
    await click(picker, 'Submit', submit)
    step2 = submit.edited[-1][1]
    offered = {c.placeholder: [o.label for o in c.options] for c in step2.children if c.placeholder}
    check(offered == {'F-16C: taskings': ['CAP', 'CAS', 'DEAD', 'Strike'], 'AH-64D Pilot: taskings': ['CAS', 'DEAD'],
                      'UH-1H: taskings': ['CAS']}, f"menus filtered per aircraft ({offered})")
    forged = Interaction(5, 'Huey')
    await p.signup(forged, 'friday', 'aircraft', {'UH-1H': ['CAP']})
    check('UH-1H: CAP' in forged.last_text() and post(channel, 'friday').embed.field('UH-1H (1)') is None,
          f"a tasking the aircraft cannot fly is refused ({forged.last_text()})")

    print('\n11. missions: added, briefed, chosen, edited and removed from Discord, admins only')
    denied = Interaction(1, 'Curse')
    await p.mission_add.f(p, denied, name='Black Horse 02')
    check('Only tasking admins' in denied.last_text() and not await p.mission('Black Horse 02'),
          "a pilot cannot add a mission")
    admin = Interaction(9, 'Hexe', admin=True)
    await p.mission_add.f(p, admin, name='Black Horse 02')
    modal = admin.modal
    check(modal is not None and len(modal.children) == 5, "add opens the briefing form: subtitle + 4 sections")
    modal.subtitle.value = 'Fulda Gap, 1972'
    modal.boxes[0].value = 'SITUATION\nThe Warsaw Pact has **crossed**.\n- Meiningen\n- Fulda'
    modal.boxes[1].value = 'OUR MAIN OBJECTIVE(S)\nSlow them down.'
    saved = Interaction(9, 'Hexe', admin=True)
    await modal.on_submit(saved)
    check('Not on any post yet' in saved.last_text() and '/ 4,096 characters' in saved.last_text(),
          f"saved, with the length against Discord's limit ({saved.last_text()})")
    pick = Interaction(9, 'Hexe', admin=True)
    await p.choose.f(p, pick, what='missions', event='friday')
    view = pick.last_view()
    await choose(view, 'Pick missions', ['Black Horse 02'], Interaction(9, 'Hexe', admin=True))
    await click(view, 'Submit', Interaction(9, 'Hexe', admin=True))
    desc = post(channel, 'friday').embed.description
    check(desc == '**Fulda Gap, 1972**\n\n**SITUATION**\nThe Warsaw Pact has **crossed**.\n- Meiningen\n- Fulda'
                  '\n\n**OUR MAIN OBJECTIVE(S)**\nSlow them down.', f"Friday shows the mission's briefing ({desc!r})")
    check(not post(channel, 'sunday').embed.description, "Sunday does not")
    edit = Interaction(9, 'Hexe', admin=True)
    await p.mission_edit.f(p, edit, mission='black horse 02')
    check(edit.modal.boxes[1].value == 'OUR MAIN OBJECTIVE(S)\nSlow them down.', "edit is prefilled")
    edit.modal.boxes[1].value = ''
    edit.modal.boxes[2].value = 'NOTES\n' + 'x' * 4100
    done = Interaction(9, 'Hexe', admin=True)
    await edit.modal.on_submit(done)
    desc = post(channel, 'friday').embed.description
    check('OBJECTIVE' not in desc and '**NOTES**' in desc and len(desc) <= 4096,
          "an emptied box removes its section; the post stays within 4096")
    check('over: the end is cut off' in said(done) and 'Updated: Friday Op' in said(done),
          f"an over-long briefing is reported ({said(done)[:90]}...)")
    gone = Interaction(9, 'Hexe', admin=True)
    await p.mission_remove.f(p, gone, mission='Black Horse 02')
    check(not post(channel, 'friday').embed.description and 'took it off Friday Op' in gone.last_text()
          and 'Black Horse 02' not in (await p.state('friday'))['body']['missions'],
          f"remove deletes it and takes it off the post ({gone.last_text()})")

    print('\n8. upgrade from 1.1: the old tasking becomes the first event')
    # The 1.1 schema: tables.sql as it was just before the commit that dropped `id = 1`.
    git = ['git', '-C', str(REPO)]
    path = 'plugins/jsh_tasking/db/tables.sql'
    rev = subprocess.run(git + ['log', '-1', '--format=%H', '-S', 'CHECK (id = 1)', '--', path],
                         capture_output=True, text=True).stdout.strip()
    old_tables = subprocess.run(git + ['show', f'{rev}^:{path}'], capture_output=True, text=True).stdout
    if 'CHECK (id = 1)' not in old_tables:
        check(False, "could not read the 1.1 tables.sql from main")
    else:
        fresh_db(old_tables)
        week = model.week_of(dt.datetime.now(dt.timezone.utc))
        p, channel, guild, views = make()
        legacy = await channel.send(embed=Embed(title='Old'), view=View())
        psql(f"""INSERT INTO jsh_tasking_state (id, week, body, message_id, channel_id, markers)
                 VALUES (1, '{week}', '{{"title":"Friday Op","modules":["F-16C","Ka-50"],"taskings":["CAP","CAS"],"mods":"x","host":"y","subtitle":"Fulda Gap, 1972","situation":"Old text","missions":["BH"]}}',
                         {legacy.id}, 77, '{{"tentative":"?"}}');
                 INSERT INTO jsh_tasking_pilots (week, discord_id, name, taskings, tentative)
                 VALUES ('{week}', 1, 'Curse', '{{CAS}}', TRUE);
                 INSERT INTO jsh_tasking_roles VALUES ('{week}', 1, 'Ka-50'), ('{week}', 1, 'GCI');
                 INSERT INTO jsh_tasking_leads VALUES ('{week}', 'CAS', 1);""")
        # Every update from 1.1 on, in version order, as the bot runs them.
        updates = sorted((REPO / 'plugins/jsh_tasking/db').glob('update_v*.sql'),
                         key=lambda f: tuple(int(x) for x in f.stem[8:].split('.')))
        for f in updates:
            psql(f.read_text())
        await p.cog_load()
        await asyncio.gather(*p._tasks)                     # the start-up redraw, nothing else
        m = channel.messages[legacy.id]
        check(m.embed.field('Ka-50 (1)') == '• Curse [CAS] ? +',
              f"old sign-up, tasking and marker carried into Friday (got {m.embed.field('Ka-50 (1)')})")
        check(m.view.item('signup').custom_id == 'jsh_tasking:friday:signup', "start-up redraws the old message with the new buttons")
        check(m.embed.field('Required Mods') is None, "old mods/host no longer shown")
        body = (await p.state('friday'))['body']
        check(body.get('fixed_wing') == ['F-16C'] and body.get('rotary_wing') == ['Ka-50'],
              f"the old modules list is split by the yaml's rotary_wing (got {body.get('fixed_wing')}, {body.get('rotary_wing')})")
        it = Interaction(1, 'Curse')
        await click(m.view, 'signup', it)
        rw = it.last_view().item('Rotary wing')
        check([o.label for o in rw.options] == ['Ka-50'] and rw.options[0].default,
              "Ka-50 is in the rotary menu, still picked")
        moved = await p.mission('BH')
        check(moved and moved['subtitle'] == 'Fulda Gap, 1972' and moved['sections'] == [{'heading': 'SITUATION', 'text': 'Old text'}]
              and m.embed.description == '**Fulda Gap, 1972**\n\n**SITUATION**\nOld text',
              f"the 1.5 briefing moved onto the event's mission, post unchanged ({m.embed.description!r})")
        check(not (await p.state('friday'))['body'].get('situation'), "and is no longer stored on the event")
        sun = await p.state('sunday')
        check(sun['message_id'] is None and sun['body']['title'] == 'Sunday Op', "Sunday starts fresh")

    print('\n9. no events configured: one post, as before')
    fresh_db()
    single = {k: v for k, v in CFG.items() if k != 'events'}
    p, channel, guild, views = make(single)
    await p.cog_load()
    posted = await p.reset()
    check(len(posted) == 1 and posted[0].view.item('signup').custom_id == 'jsh_tasking:default:signup',
          "one post under the 'default' event")

    print()
    print(f'{len(fails)} failure(s)' if fails else 'all jsh_tasking end-to-end checks passed')
    pg_stub.psql(DSN, f'DROP DATABASE IF EXISTS {DB};')
    sys.exit(1 if fails else 0)


asyncio.run(main())
