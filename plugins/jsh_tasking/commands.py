import asyncio
import discord

from core import Plugin, Group, utils, DEFAULT_TAG
from datetime import datetime, timedelta, timezone
from discord import app_commands
from discord.ext import tasks
from psycopg.rows import dict_row
from psycopg.types.json import Json, Jsonb
from services.bot import DCSServerBot
from typing import Literal, Optional

from . import model

CID = 'jsh_tasking:'          # custom_id prefix; must never change, buttons are persistent
DEFAULT_EVENT = 'default'     # the one event when `events` is not configured


class Tasking(Plugin):
    """
    A weekly tasking board in a dedicated read-only channel: one post per
    event (Friday, Sunday, ...), each with its own admin-edited briefing
    carried over week to week, sign-ups by aircraft (fixed and rotary wing)
    or support role, taskings per aircraft, flight packages of 1-4 pilots
    under one callsign, persistent extra messages, and scheduled pings.
    Runs on the master node only.
    """

    def __init__(self, bot: DCSServerBot, eventlistener=None):
        super().__init__(bot, eventlistener)
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()
        self._shown_time: dict[str, Optional[int]] = {}
        self._event_warned: set[int] = set()

    # ---------------------------------------------------------------- config
    def cfg(self) -> dict:
        return self.locals.get(DEFAULT_TAG, {}) or {}

    def events(self) -> list[dict]:
        """The configured events, in posting order. Without `events`, one."""
        out = []
        for ev in self.cfg().get('events') or []:
            key = str(ev.get('key') or '').strip()
            if key and key not in {e['key'] for e in out}:
                out.append({**ev, 'key': key})
        return out or [{'key': DEFAULT_EVENT}]

    def event_cfg(self, key: str) -> dict:
        return next((e for e in self.events() if e['key'] == key), {'key': key})

    def resolve_event(self, key: Optional[str]) -> Optional[str]:
        """An event key from a command argument; the first event when omitted."""
        keys = [e['key'] for e in self.events()]
        if not key:
            return keys[0]
        return next((k for k in keys if k.casefold() == key.strip().casefold()), None)

    def event_title(self, key: str) -> str:
        return str(self.event_cfg(key).get('title') or key)

    def channel(self) -> Optional[discord.TextChannel]:
        cid = self.cfg().get('channel')
        return self.bot.get_channel(int(cid)) if cid else None

    def message_channel(self, state: dict) -> Optional[discord.abc.Messageable]:
        """Where an event's live message is: the last /tasking post target, else `channel`."""
        return (self.bot.get_channel(int(state['channel_id'])) if state.get('channel_id') else None) \
            or self.channel()

    def is_admin(self, user: discord.abc.User) -> bool:
        cfg = self.cfg()
        if user.id in {int(x) for x in (cfg.get('admins') or [])}:
            return True
        wanted = set(cfg.get('admin_roles') or [])
        return any(r.name in wanted for r in getattr(user, 'roles', []))

    async def deny(self, interaction: discord.Interaction) -> bool:
        """Answers and returns True when the user may not edit the tasking."""
        if self.is_admin(interaction.user):
            return False
        send = (interaction.followup.send if interaction.response.is_done()
                else interaction.response.send_message)
        await send("Only tasking admins (jsh_tasking.yaml `admins`) can do that.", ephemeral=True)
        return True

    def intel(self) -> list[tuple[str, str]]:
        cfg = self.cfg()
        links = []
        if cfg.get('intel_channel') and self.channel():
            links.append(('Intel channel',
                          f"https://discord.com/channels/{self.channel().guild.id}/{int(cfg['intel_channel'])}"))
        links += [(str(i['label']), str(i['url'])) for i in (cfg.get('intel_links') or [])]
        return links[:5]

    def capabilities(self) -> dict[str, list[str]]:
        """Aircraft -> the taskings it can fly. Aircraft not listed fly any."""
        return {str(k): list(v or []) for k, v in (self.cfg().get('capabilities') or {}).items()}

    def flights_cfg(self) -> dict:
        return self.cfg().get('flights') or {}

    def callsign_mode(self) -> str:
        """`random` (default): the bot draws the callsign. `pick`: the creator chooses."""
        return 'pick' if str(self.flights_cfg().get('callsigns', 'random')).lower() == 'pick' else 'random'

    def multicrew(self) -> dict[str, list[str]]:
        """{aircraft: [crew modules]} from the yaml; crew positions are also
        recognised by name ("AH-64D CPG") without it."""
        return {str(k): [str(m) for m in (v or [])] for k, v in (self.cfg().get('multicrew') or {}).items()}

    def pools(self) -> dict[str, list[str]]:
        return model.pools_of(self.flights_cfg().get('pools'))

    def options(self, what: str) -> list[str]:
        """What /tasking choose offers for `what`, from the yaml."""
        cfg = self.cfg()
        values = cfg.get(what)
        if what == 'fixed_wing' and not values and not cfg.get('rotary_wing'):
            values = cfg.get('modules')                  # pre-1.2: one `modules` list
        return list(values or [])[:25]

    # ------------------------------------------------------------- lifecycle
    async def cog_load(self) -> None:
        await super().cog_load()
        if self.node.master and self.cfg().get('enabled', True):
            await self.adopt_legacy()
            await self.seed_missions()
            await self.adopt_briefings()
            for ev in self.events():
                state = await self.state(ev['key'])
                self.bot.add_view(await self.view(ev['key'], state), message_id=state.get('message_id'))
            # Redraw every post once ready: after an upgrade the live message
            # still carries the old buttons, and the event time may have moved.
            task = asyncio.create_task(self.redraw_all())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            utils.safe_start(self.schedule)

    async def redraw_all(self) -> None:
        await self.bot.wait_until_ready()
        for ev in self.events():
            try:
                await self.refresh(ev['key'])
            except Exception as ex:
                self.log.warning(f"JSH Tasking: could not redraw '{ev['key']}': {ex}")

    async def cog_unload(self) -> None:
        await utils.safe_cancel(self.schedule)
        await super().cog_unload()

    # -------------------------------------------------------------------- db
    async def adopt_legacy(self) -> None:
        """Up to 1.1 there was one tasking (event ''). It becomes the first event,
        sign-ups and live message included, so an upgrade loses nothing."""
        first = self.events()[0]['key']
        async with self.apool.connection() as conn:
            async with conn.transaction():
                cur = await conn.execute("SELECT 1 FROM jsh_tasking_state WHERE event = %(e)s", {'e': first})
                if await cur.fetchone():
                    return
                cur = await conn.execute("UPDATE jsh_tasking_state SET event = %(e)s WHERE event = '' "
                                         "RETURNING event", {'e': first})
                if await cur.fetchone():
                    # Cascades to jsh_tasking_roles / jsh_tasking_leads.
                    await conn.execute("UPDATE jsh_tasking_pilots SET event = %(e)s WHERE event = ''",
                                       {'e': first})
                    self.log.info(f"JSH Tasking: the existing tasking is now event '{first}'.")

    # -------------------------------------------------------------- missions
    async def seed_missions(self) -> None:
        """Missions are kept in the database and managed from Discord; the yaml
        `missions` list only seeds names that are not there yet."""
        async with self.apool.connection() as conn:
            for name in self.cfg().get('missions') or []:
                await conn.execute("INSERT INTO jsh_tasking_missions (name) VALUES (%(n)s) "
                                   "ON CONFLICT (name) DO NOTHING", {'n': str(name)[:100]})

    async def adopt_briefings(self) -> None:
        """Up to 1.5 the briefing (subtitle, situation, objectives, notes) was the
        event's. Move it onto the event's first mission (or a mission named after
        the post), unless that mission already has a briefing of its own."""
        for ev in self.events():
            state = await self.state(ev['key'])
            body = state['body']
            legacy = model.legacy_briefing(body)
            if not legacy:
                continue
            name = (body.get('missions') or [None])[0] or str(body.get('title') or self.event_title(ev['key']))[:100]
            async with self.apool.connection() as conn:
                await conn.execute("""
                    INSERT INTO jsh_tasking_missions (name, subtitle, sections) VALUES (%(n)s, %(s)s, %(x)s)
                    ON CONFLICT (name) DO UPDATE SET subtitle = excluded.subtitle, sections = excluded.sections
                    WHERE jsh_tasking_missions.sections = '[]'::jsonb AND jsh_tasking_missions.subtitle = ''""",
                                   {'n': name, 's': legacy['subtitle'], 'x': Jsonb(legacy['sections'])})
            missions = list(body.get('missions') or [])
            await self.save_body(ev['key'], {'subtitle': '', 'situation': '', 'objectives': '', 'notes': '',
                                             'missions': missions if name in missions else [name] + missions},
                                 state.get('updated_by') or 0)
            self.log.info(f"JSH Tasking: '{ev['key']}' briefing moved to mission '{name}'.")

    async def mission_names(self) -> list[str]:
        async with self.apool.connection() as conn:
            cur = await conn.execute("SELECT name FROM jsh_tasking_missions ORDER BY lower(name)")
            return [r[0] for r in await cur.fetchall()]

    async def mission(self, name: str) -> Optional[dict]:
        async with self.apool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT * FROM jsh_tasking_missions WHERE lower(name) = lower(%(n)s)", {'n': name.strip()})
            return await cur.fetchone()

    async def missions_of(self, names: list[str]) -> list[dict]:
        """The chosen missions, in the event's order; deleted ones are skipped."""
        if not names:
            return []
        async with self.apool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT * FROM jsh_tasking_missions WHERE name = ANY(%(n)s)", {'n': list(names)})
            rows = {r['name']: r for r in await cur.fetchall()}
        return [rows[n] for n in names if n in rows]

    async def events_using(self, name: str) -> list[str]:
        keys = []
        for ev in self.events():
            if name in ((await self.state(ev['key']))['body'].get('missions') or []):
                keys.append(ev['key'])
        return keys

    async def state(self, event: str) -> dict:
        async with self.apool.connection() as conn:
            await conn.execute("INSERT INTO jsh_tasking_state (event, body) VALUES (%(e)s, %(b)s) "
                               "ON CONFLICT (event) DO NOTHING", {'e': event, 'b': Json(self.defaults(event))})
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT * FROM jsh_tasking_state WHERE event = %(e)s", {'e': event})
            row = await cur.fetchone()
        split = self.split_legacy_modules(row['body'])
        if split:
            # A 1.1 tasking kept every aircraft in `modules`; read as-is, the
            # helicopters sat in the fixed-wing menu. Split it once, by the yaml.
            await self.save_body(event, split, row.get('updated_by') or 0)
            row['body'] = {**row['body'], **split}
            self.log.info(f"JSH Tasking: '{event}' aircraft split into fixed and rotary wing.")
        return row

    def split_legacy_modules(self, body: dict) -> Optional[dict]:
        """{fixed_wing, rotary_wing} from a pre-1.2 `modules` list, or None."""
        if not body.get('modules') or 'fixed_wing' in body or 'rotary_wing' in body:
            return None
        rotary = set(self.options('rotary_wing'))
        return {'fixed_wing': [m for m in body['modules'] if m not in rotary],
                'rotary_wing': [m for m in body['modules'] if m in rotary]}

    def defaults(self, event: str) -> dict:
        cfg = self.cfg()
        return {'title': self.event_cfg(event).get('title') or cfg.get('title', 'Weekly Tasking'),
                'fixed_wing': self.options('fixed_wing'),
                'rotary_wing': self.options('rotary_wing'),
                'taskings': self.options('taskings')}

    def markers(self, state: dict) -> dict:
        return model.markers_of(self.cfg().get('markers'), state.get('markers'))

    async def save_body(self, event: str, changes: dict, user_id: int) -> None:
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_state SET body = body || %(c)s, updated_by = %(u)s, "
                               "updated_at = now() AT TIME ZONE 'utc' WHERE event = %(e)s",
                               {'c': Jsonb(changes), 'u': user_id, 'e': event})

    async def pilots(self, week, event: str) -> tuple[list[model.Pilot], list[model.Flight]]:
        mc = self.multicrew()
        async with self.apool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute("""
                SELECT p.discord_id, p.name, p.tentative, p.declined,
                       COALESCE(json_agg(json_build_array(r.role, r.taskings))
                                FILTER (WHERE r.role IS NOT NULL), '[]') AS roles
                FROM jsh_tasking_pilots p
                LEFT JOIN jsh_tasking_roles r
                  ON r.week = p.week AND r.event = p.event AND r.discord_id = p.discord_id
                WHERE p.week = %(w)s AND p.event = %(e)s
                GROUP BY p.week, p.event, p.discord_id ORDER BY p.name""", {'w': week, 'e': event})
            pilots = [model.Pilot(r['discord_id'], r['name'], {role: list(t or []) for role, t in r['roles']},
                                  r['tentative'], r['declined']) for r in await cur.fetchall()]
            cur = await conn.cursor(row_factory=dict_row).execute("""
                SELECT f.id, f.taskings, f.primary_role, f.callsign, f.number, f.same_type, f.radio,
                       COALESCE(json_agg(json_build_array(s.seat, s.discord_id, p.name, s.aircraft, s.position,
                                                          s.closed)
                                         ORDER BY s.seat, s.position) FILTER (WHERE s.seat IS NOT NULL),
                                '[]') AS seats
                FROM jsh_tasking_flights f
                LEFT JOIN jsh_tasking_flight_seats s ON s.flight_id = f.id
                LEFT JOIN jsh_tasking_pilots p
                  ON p.week = s.week AND p.event = s.event AND p.discord_id = s.discord_id
                WHERE f.week = %(w)s AND f.event = %(e)s
                GROUP BY f.id ORDER BY f.id""", {'w': week, 'e': event})
            flights = [model.Flight(r['id'], list(r['taskings'] or []), r['primary_role'], r['callsign'],
                                    r["number"], r["same_type"],
                                    [model.Seat(int(a), int(b), c or str(b), d, e or '', bool(g))
                                     for a, b, c, d, e, g in r['seats']],
                                    multicrew=mc, radio=r['radio'] or '')
                       for r in await cur.fetchall()]
        return pilots, flights

    # ---------------------------------------------------------- event time
    async def discord_event(self, event: str) -> tuple[Optional[int], str]:
        """(start, url) of the event's Discord scheduled event, if one is set.
        A recurring event's start moves to the next occurrence by itself."""
        eid = self.event_cfg(event).get('discord_event')
        channel = self.channel()
        if not eid or not channel:
            return None, ''
        guild = channel.guild
        try:
            scheduled = guild.get_scheduled_event(int(eid)) or await guild.fetch_scheduled_event(int(eid))
        except discord.HTTPException as ex:
            if int(eid) not in self._event_warned:
                self._event_warned.add(int(eid))
                self.log.warning(f"JSH Tasking: Discord event {eid} for '{event}' not found ({ex}); "
                                 f"the time from /tasking details is shown instead.")
            return None, ''
        return int(scheduled.start_time.timestamp()), scheduled.url

    # ------------------------------------------------------------ rendering
    async def embed(self, event: str, state: dict) -> discord.Embed:
        t = model.Tasking.from_dict(state['body'])
        start, url = await self.discord_event(event)
        if start:
            t.time, t.event_url = start, url
        self._shown_time[event] = t.time
        pilots, flights = await self.pilots(state['week'], event)
        missions = await self.missions_of(t.missions)
        t.missions = [m['name'] for m in missions]
        desc = model.description(t, missions)
        flds = model.fields(t, pilots, flights, self.markers(state), self.intel(), self.capabilities())
        over = model.embed_size(t.title, desc, flds) - model.TOTAL_MAX + 50
        if over > 0:                                 # the briefing gives way, never the sign-ups
            desc = model.clip(desc, max(100, len(desc) - over))
        embed = discord.Embed(title=t.title, description=desc,
                              colour=discord.Colour(int(self.cfg().get('colour', 0x3498DB))))
        for name, value, inline in flds:
            embed.add_field(name=name, value=value, inline=inline)
        if t.banner:
            embed.set_image(url=t.banner)
        embed.set_footer(text=f"Sign-ups reset {self.cfg().get('reset', 'MON 00:00')}Z")
        return embed

    async def view(self, event: str, state: dict) -> discord.ui.View:
        return TaskingView(self, event, self.intel())

    async def refresh(self, event: str) -> None:
        """Redraw an event's message after any change."""
        async with self._lock:
            state = await self.state(event)
            channel = self.message_channel(state)
            if not channel or not state.get('message_id'):
                return
            try:
                message = await channel.fetch_message(state['message_id'])
            except discord.NotFound:
                return
            view = await self.view(event, state)
            await message.edit(embed=await self.embed(event, state), view=view)
            self.bot.add_view(view, message_id=message.id)

    # --------------------------------------------------------------- signups
    async def current(self, event: str, uid: int) -> tuple[model.Tasking, Optional[model.Pilot],
                                                           list[model.Flight], dict]:
        state = await self.state(event)
        pilots, flights = await self.pilots(state['week'], event) if state['week'] else ([], [])
        me = next((p for p in pilots if p.discord_id == uid), None)
        return model.Tasking.from_dict(state['body']), me, flights, state

    async def aircraft_picker(self, interaction: discord.Interaction, event: str) -> None:
        await interaction.response.defer(ephemeral=True)
        t, me, _, state = await self.current(event, interaction.user.id)
        if not state['week']:
            await interaction.followup.send("No tasking is posted yet.", ephemeral=True)
            return
        if not t.aircraft:
            await interaction.followup.send("No aircraft are offered for this event yet.", ephemeral=True)
            return
        mine = [r for r in (me.roles if me else {}) if r not in model.SUPPORT_ROLES]
        await interaction.followup.send(
            f"**{self.event_title(event)}** — pick up to {model.MAX_AIRCRAFT} aircraft, then **Submit**.",
            ephemeral=True, view=AircraftView(self, event, t, mine, me.roles if me else {}))

    # --------------------------------------------------------------- flights
    @staticmethod
    def my_aircraft(me: Optional[model.Pilot]) -> list[str]:
        return [r for r in (me.roles if me else {}) if r not in model.SUPPORT_ROLES]

    async def flight_creator(self, interaction: discord.Interaction, event: str) -> None:
        await interaction.response.defer(ephemeral=True)
        t, me, _, state = await self.current(event, interaction.user.id)
        mine = self.my_aircraft(me)
        if not state['week']:
            await interaction.followup.send("No tasking is posted yet.", ephemeral=True)
            return
        if not mine or me.declined:
            await interaction.followup.send("Sign up with an aircraft first (**Sign up / change aircraft**).",
                                            ephemeral=True)
            return
        view = CreateFlightView(self, event, t, mine)
        await interaction.followup.send(view.text(), ephemeral=True, view=view)

    async def flight_joiner(self, interaction: discord.Interaction, event: str) -> None:
        await interaction.response.defer(ephemeral=True)
        t, me, flights, state = await self.current(event, interaction.user.id)
        mine = self.my_aircraft(me)
        if not mine or me.declined:
            await interaction.followup.send("Sign up with an aircraft first (**Sign up / change aircraft**).",
                                            ephemeral=True)
            return
        caps = self.capabilities()
        open_to_me = [(f, model.joinable_aircraft(f, mine, t, caps, self.multicrew())) for f in flights
                      if f.open and not f.has(me.discord_id)]
        open_to_me = [(f, able) for f, able in open_to_me if able]
        if not open_to_me:
            await interaction.followup.send("No flight has a seat your aircraft can take. **Create flight** to "
                                            "start one.", ephemeral=True)
            return
        await interaction.followup.send("Pick a flight, then **Submit**.", ephemeral=True,
                                        view=JoinFlightView(self, event, open_to_me[:25]))

    async def flight_leaver(self, interaction: discord.Interaction, event: str) -> None:
        await interaction.response.defer(ephemeral=True)
        _, me, flights, _ = await self.current(event, interaction.user.id)
        mine = [f for f in flights if me and f.has(me.discord_id)]
        if not mine:
            await interaction.followup.send("You're not in a flight.", ephemeral=True)
            return
        await interaction.followup.send("Which flight(s) do you leave? Then **Submit**.", ephemeral=True,
                                        view=LeaveFlightView(self, event, mine[:25]))

    @staticmethod
    async def tidy_flights(conn, week, event: str) -> None:
        """After seats go: a flight that lost its lead is led by its next seat,
        and an empty flight is gone."""
        p = {'w': week, 'e': event}
        # The whole next aircraft moves up, crew and all.
        await conn.execute("""
            UPDATE jsh_tasking_flight_seats s SET seat = 1
            FROM (SELECT flight_id, MIN(seat) AS seat FROM jsh_tasking_flight_seats
                  WHERE week = %(w)s AND event = %(e)s
                  GROUP BY flight_id HAVING MIN(seat) > 1) m
            WHERE s.flight_id = m.flight_id AND s.seat = m.seat""", p)
        await conn.execute("""
            DELETE FROM jsh_tasking_flights f WHERE week = %(w)s AND event = %(e)s
              AND NOT EXISTS (SELECT 1 FROM jsh_tasking_flight_seats s WHERE s.flight_id = f.id)""", p)

    async def create_flight(self, interaction: discord.Interaction, event: str, aircraft: str,
                            taskings: list[str], primary: str, similar: bool,
                            callsign: Optional[str] = None) -> None:
        """A new flight with the creator in seat 1. The callsign is drawn from
        the primary role's pool unless `callsign` was picked from it."""
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        t, me, flights, state = await self.current(event, interaction.user.id)
        caps = self.capabilities()
        if aircraft not in self.my_aircraft(me):
            await interaction.followup.send(f"You're no longer signed up with the {aircraft}.", ephemeral=True)
            return
        able = model.taskings_for(aircraft, t, caps)
        taskings = [x for x in t.taskings if x in taskings and x in able]
        if not taskings or primary not in taskings:
            await interaction.followup.send("Those taskings aren't offered for this event or aircraft any more.",
                                            ephemeral=True)
            return
        rotary = aircraft in t.rotary_wing and aircraft not in t.fixed_wing
        pool = model.pool_for(primary, rotary, self.pools())
        if not pool:
            await interaction.followup.send(f"No callsigns are set up for {primary} (`flights.pools` in "
                                            f"jsh_tasking.yaml).", ephemeral=True)
            return
        week = state['week']
        async with self.apool.connection() as conn:
            async with conn.transaction():
                flight_id, name, number = None, None, None
                for _ in range(10):                   # someone else may take the name meanwhile
                    cur = await conn.execute("SELECT callsign, number FROM jsh_tasking_flights "
                                             "WHERE week=%(w)s AND event=%(e)s", {'w': week, 'e': event})
                    used = [(c, n) for c, n in await cur.fetchall()]
                    if callsign:
                        name, number = callsign, model.next_number(callsign, used)
                    else:
                        name, number = model.draw_callsign(pool, used)
                    cur = await conn.execute("""
                        INSERT INTO jsh_tasking_flights (week, event, taskings, primary_role, callsign, number,
                                                         same_type, created_by)
                        VALUES (%(w)s, %(e)s, %(t)s, %(p)s, %(c)s, %(n)s, %(s)s, %(u)s)
                        ON CONFLICT (week, event, callsign, number) DO NOTHING RETURNING id""",
                                             {'w': week, 'e': event, 't': taskings, 'p': primary, 'c': name,
                                              'n': number, 's': similar, 'u': interaction.user.id})
                    row = await cur.fetchone()
                    if row:
                        flight_id = row[0]
                        break
                if flight_id is None:
                    await interaction.followup.send("Couldn't get a free callsign; try again.", ephemeral=True)
                    return
                await conn.execute("INSERT INTO jsh_tasking_flight_seats (flight_id, seat, week, event, "
                                   "discord_id, aircraft, position) "
                                   "VALUES (%(f)s, 1, %(w)s, %(e)s, %(u)s, %(a)s, %(p)s)",
                                   {'f': flight_id, 'w': week, 'e': event, 'u': interaction.user.id,
                                    'a': aircraft, 'p': model.crew_of(aircraft, self.multicrew())[1]})
        await self.refresh(event)
        kind = f"{model.crew_of(aircraft, self.multicrew())[0]} only" if similar else 'mixed aircraft'
        await interaction.followup.send(f"You lead **{name} {number}** ({'/'.join([primary] + [x for x in taskings if x != primary])}, "
                                        f"{kind}). Others join with **Join flight**.", ephemeral=True)

    async def join_flight(self, interaction: discord.Interaction, event: str, flight_id: int,
                          aircraft: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        t, me, flights, state = await self.current(event, interaction.user.id)
        flight = next((f for f in flights if f.id == flight_id), None)
        if not flight:
            await interaction.followup.send("That flight is gone.", ephemeral=True)
            return
        if flight.has(interaction.user.id):
            await interaction.followup.send(f"You're already in {flight.callsign} {flight.number}.", ephemeral=True)
            return
        mc = self.multicrew()
        if aircraft not in model.joinable_aircraft(flight, self.my_aircraft(me), t, self.capabilities(), mc):
            await interaction.followup.send(f"The {aircraft} can't take a seat in {flight.callsign} "
                                            f"{flight.number}.", ephemeral=True)
            return
        seat = model.seat_for(flight, aircraft, mc)
        position = model.crew_of(aircraft, mc)[1]
        if seat is None:
            await interaction.followup.send(f"{flight.callsign} {flight.number} is full.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            cur = await conn.execute("""
                INSERT INTO jsh_tasking_flight_seats (flight_id, seat, week, event, discord_id, aircraft, position)
                VALUES (%(f)s, %(s)s, %(w)s, %(e)s, %(u)s, %(a)s, %(p)s)
                ON CONFLICT DO NOTHING RETURNING seat""",
                                     {'f': flight_id, 's': seat, 'w': state['week'], 'e': event,
                                      'u': interaction.user.id, 'a': aircraft, 'p': position})
            took = await cur.fetchone()
        if not took:
            await interaction.followup.send("Someone took that seat a moment ago; try again.", ephemeral=True)
            return
        await self.refresh(event)
        crew = [s.name for s in flight.slots.get(seat, [])]
        await interaction.followup.send(
            f"You're **{flight.callsign} {flight.number}-{seat}** in the {aircraft}"
            + (f", with {', '.join(crew)}." if crew else '.'), ephemeral=True)

    @staticmethod
    async def drop_seats(conn, cond: str, params: dict) -> tuple[int, list[int]]:
        """
        Delete the seats matching `cond`. A pilot takes their aircraft with
        them: the rest of its crew (CPG, RIO, WSO, ...) leave the flight too.
        Returns (seats dropped, crew sent out with them).
        """
        cur = await conn.execute(f"SELECT flight_id, seat FROM jsh_tasking_flight_seats "
                                 f"WHERE {cond} AND lower(position) = 'pilot'", params)
        crew: list[int] = []
        for flight_id, seat in await cur.fetchall():
            cur = await conn.execute("DELETE FROM jsh_tasking_flight_seats WHERE flight_id = %(f)s "
                                     "AND seat = %(s)s AND lower(position) <> 'pilot' RETURNING discord_id",
                                     {'f': flight_id, 's': seat})
            crew += [r[0] for r in await cur.fetchall()]
        cur = await conn.execute(f"DELETE FROM jsh_tasking_flight_seats WHERE {cond} RETURNING flight_id", params)
        return len(await cur.fetchall()), crew

    @staticmethod
    def crew_note(crew: list[int]) -> str:
        return f"\nYour crew left with you: {' '.join(f'<@{c}>' for c in crew)}." if crew else ''

    async def leave_flights(self, interaction: discord.Interaction, event: str, flight_ids: list[int]) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        state = await self.state(event)
        async with self.apool.connection() as conn:
            async with conn.transaction():
                _, crew = await self.drop_seats(conn, "discord_id = %(u)s AND flight_id = ANY(%(f)s)",
                                                {'u': interaction.user.id, 'f': flight_ids})
                await self.tidy_flights(conn, state['week'], event)
        await self.refresh(event)
        await interaction.followup.send(("Left." if flight_ids else "Nothing left.") + self.crew_note(crew),
                                        ephemeral=True)

    def crew_seat(self, flight: model.Flight, uid: int, t: model.Tasking) -> Optional[model.Seat]:
        """The seat `uid` pilots in this flight, if it's an aircraft with crew positions."""
        mine = next((s for s in flight.seats if s.discord_id == uid and s.position.casefold() == 'pilot'), None)
        if mine and len(model.crew_positions(flight.type_of(mine), t, flight.multicrew)) > 1:
            return mine
        return None

    async def flight_settings(self, interaction: discord.Interaction, event: str) -> None:
        await interaction.response.defer(ephemeral=True)
        t, me, flights, _ = await self.current(event, interaction.user.id)
        admin = self.is_admin(interaction.user)
        mine = [f for f in flights if (me and f.has(me.discord_id)) or admin]
        if not mine:
            await interaction.followup.send("You're not in a flight.", ephemeral=True)
            return
        view = FlightSettingsView(self, event, t, mine[:25], interaction.user.id, admin)
        await interaction.followup.send(view.text(), ephemeral=True, view=view)

    async def set_radio(self, interaction: discord.Interaction, event: str, flight_id: int, text: str) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        try:
            radio = model.parse_radio(text)
        except ValueError as ex:
            await interaction.followup.send(f"Radio not changed: {ex}.", ephemeral=True)
            return
        _, _, flights, _ = await self.current(event, interaction.user.id)
        flight = next((f for f in flights if f.id == flight_id), None)
        if not flight:
            await interaction.followup.send("That flight is gone.", ephemeral=True)
            return
        if not ((flight.lead and flight.lead.discord_id == interaction.user.id) or self.is_admin(interaction.user)):
            await interaction.followup.send("Only the flight lead sets the radio.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_flights SET radio = %(r)s WHERE id = %(f)s",
                               {'r': radio, 'f': flight_id})
        await self.refresh(event)
        await interaction.followup.send(f"{flight.callsign} {flight.number} radio: **{radio}**." if radio
                                        else f"{flight.callsign} {flight.number} radio cleared.", ephemeral=True)

    async def set_closed(self, interaction: discord.Interaction, event: str, flight_id: int, closed: bool) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        t, _, flights, _ = await self.current(event, interaction.user.id)
        flight = next((f for f in flights if f.id == flight_id), None)
        seat = self.crew_seat(flight, interaction.user.id, t) if flight else None
        if not seat:
            await interaction.followup.send("Only the pilot of a multicrew aircraft can open or close it.",
                                            ephemeral=True)
            return
        others = [c for c in flight.slots[seat.seat] if c.discord_id != interaction.user.id]
        if closed and others:
            names = ', '.join(c.name for c in others)
            await interaction.followup.send(f"{names} {'is' if len(others) == 1 else 'are'} already in your "
                                            f"{flight.type_of(seat)}'s crew; they'd have to leave it first.",
                                            ephemeral=True)
            return
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_flight_seats SET closed = %(c)s "
                               "WHERE flight_id = %(f)s AND discord_id = %(u)s",
                               {'c': closed, 'f': flight_id, 'u': interaction.user.id})
        await self.refresh(event)
        await interaction.followup.send(
            f"Your {flight.type_of(seat)} in {flight.callsign} {flight.number} is "
            + ("**closed**: no human crew can join it." if closed else "**open** to crew again."), ephemeral=True)

    async def signup(self, interaction: discord.Interaction, event: str, action: str, value=None) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        state = await self.state(event)
        week, uid = state['week'], interaction.user.id
        if not week:
            await interaction.followup.send("No tasking is posted yet.", ephemeral=True)
            return
        if action == 'aircraft':
            bad = model.unknown_aircraft_taskings(value, model.Tasking.from_dict(state['body']),
                                                  self.capabilities())
            if bad:
                await interaction.followup.send(f"Not offered for this event or aircraft: {', '.join(bad)}. Open the menu again.",
                                                ephemeral=True)
                return
        name = interaction.user.display_name
        reply = None
        p = {'w': week, 'e': event, 'u': uid}
        mine = "week=%(w)s AND event=%(e)s AND discord_id=%(u)s"
        async with self.apool.connection() as conn:
            async with conn.transaction():
                if action != 'withdraw':
                    await conn.execute("""
                        INSERT INTO jsh_tasking_pilots (week, event, discord_id, name)
                        VALUES (%(w)s, %(e)s, %(u)s, %(n)s)
                        ON CONFLICT (week, event, discord_id) DO UPDATE SET name = excluded.name""",
                                       {**p, 'n': name})
                if action == 'aircraft':
                    # value: {aircraft: [taskings]}. Replaces the aircraft only;
                    # GCI / BTC / Game Master are toggled separately.
                    await conn.execute(f"DELETE FROM jsh_tasking_roles WHERE {mine} AND role <> ALL(%(s)s)",
                                       {**p, 's': model.SUPPORT_ROLES})
                    for role, tasks in value.items():
                        await conn.execute("INSERT INTO jsh_tasking_roles (week, event, discord_id, role, taskings) "
                                           "VALUES (%(w)s, %(e)s, %(u)s, %(r)s, %(t)s)", {**p, 'r': role, 't': tasks})
                    # A seat goes with the aircraft it was for.
                    dropped, crew = await self.drop_seats(conn, f"{mine} AND aircraft <> ALL(%(a)s)",
                                                          {**p, 'a': list(value)})
                    await self.tidy_flights(conn, week, event)
                    await conn.execute(f"UPDATE jsh_tasking_pilots SET declined=FALSE WHERE {mine}", p)
                    reply = '\n'.join(f"**{a}**: {', '.join(t) or 'no tasking'}" for a, t in value.items()) \
                        or "No aircraft."
                    if dropped:
                        reply += f"\nLeft {dropped} flight(s) whose aircraft you dropped." + self.crew_note(crew)
                elif action == 'support':
                    cur = await conn.execute(f"DELETE FROM jsh_tasking_roles WHERE {mine} AND role=%(r)s "
                                             "RETURNING role", {**p, 'r': value})
                    if await cur.fetchone():
                        reply = f"Removed from {value}."
                    else:
                        await conn.execute("INSERT INTO jsh_tasking_roles (week, event, discord_id, role) "
                                           "VALUES (%(w)s, %(e)s, %(u)s, %(r)s)", {**p, 'r': value})
                        await conn.execute(f"UPDATE jsh_tasking_pilots SET declined=FALSE WHERE {mine}", p)
                        reply = f"Signed up as {value}."
                elif action == 'unsure':
                    cur = await conn.execute(f"UPDATE jsh_tasking_pilots SET tentative = NOT tentative, "
                                             f"declined=FALSE WHERE {mine} RETURNING tentative", p)
                    reply = "Marked unsure." if (await cur.fetchone())[0] else "No longer unsure."
                elif action == 'declined':
                    await conn.execute(f"DELETE FROM jsh_tasking_roles WHERE {mine}", p)
                    _, crew = await self.drop_seats(conn, mine, p)
                    await self.tidy_flights(conn, week, event)
                    await conn.execute(f"UPDATE jsh_tasking_pilots SET declined=TRUE, tentative=FALSE "
                                       f"WHERE {mine}", p)
                    reply = "Marked as declined." + self.crew_note(crew)
                elif action == 'withdraw':
                    _, crew = await self.drop_seats(conn, mine, p)       # before the cascade, to take the crew
                    await conn.execute(f"DELETE FROM jsh_tasking_pilots WHERE {mine}", p)
                    await self.tidy_flights(conn, week, event)
                    reply = f"Removed from {self.event_title(event)}." + self.crew_note(crew)
        await self.refresh(event)
        await interaction.followup.send(reply, ephemeral=True)

    # ------------------------------------------------------------- weekly jobs
    async def reset(self) -> list[discord.Message]:
        """New week: clear the channel, repost the boards, then one tasking per event."""
        channel = self.channel()
        if not channel:
            self.log.warning("JSH Tasking: channel not found; set `channel` in jsh_tasking.yaml.")
            return []
        week = model.week_of(datetime.now(timezone.utc))
        posted = []
        async with self._lock:
            if self.cfg().get('read_only', True):
                try:
                    await channel.set_permissions(channel.guild.default_role, send_messages=False,
                                                  create_public_threads=False, add_reactions=False)
                    await channel.set_permissions(channel.guild.me, send_messages=True, embed_links=True)
                except discord.Forbidden:
                    self.log.warning("JSH Tasking: no Manage Permissions on the channel; not made read-only.")
            await channel.purge(limit=None, check=lambda m: not m.pinned, oldest_first=False)
            async with self.apool.connection() as conn:
                cur = await conn.cursor(row_factory=dict_row).execute(
                    "SELECT * FROM jsh_tasking_boards ORDER BY id")
                for board in await cur.fetchall():
                    msg = await channel.send(embed=self.board_embed(board),
                                             allowed_mentions=discord.AllowedMentions.none())
                    await conn.execute("UPDATE jsh_tasking_boards SET message_id=%(m)s WHERE id=%(i)s",
                                       {'m': msg.id, 'i': board['id']})
                keep = int(self.cfg().get('keep_weeks', 8))
                await conn.execute("DELETE FROM jsh_tasking_pilots WHERE week < %(w)s",
                                   {'w': week - timedelta(weeks=keep)})
                await conn.execute("DELETE FROM jsh_tasking_flights WHERE week < %(w)s",
                                   {'w': week - timedelta(weeks=keep)})
            for ev in self.events():
                await self.state(ev['key'])
                async with self.apool.connection() as conn:
                    await conn.execute("UPDATE jsh_tasking_state SET week=%(w)s WHERE event=%(e)s",
                                       {'w': week, 'e': ev['key']})
                posted.append(await self._send(ev['key'], channel))
            async with self.apool.connection() as conn:
                await conn.execute("INSERT INTO jsh_tasking_runs (week, job) VALUES (%(w)s, 'reset') "
                                   "ON CONFLICT DO NOTHING", {'w': week})
        self.log.info(f"JSH Tasking: weekly reset for {week}.")
        return posted

    async def _send(self, event: str, channel) -> discord.Message:
        """Send an event's message and remember it. Caller holds the lock."""
        state = await self.state(event)
        view = await self.view(event, state)
        msg = await channel.send(embed=await self.embed(event, state), view=view,
                                 allowed_mentions=discord.AllowedMentions.none())
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_state SET message_id=%(m)s, channel_id=%(c)s WHERE event=%(e)s",
                               {'m': msg.id, 'c': channel.id, 'e': event})
        self.bot.add_view(view, message_id=msg.id)
        return msg

    def board_embed(self, board: dict) -> discord.Embed:
        return discord.Embed(title=board['title'], description=model.clip(board['content'], 4096),
                             colour=discord.Colour.dark_grey()).set_footer(text=f"Board #{board['id']}")

    async def jumps(self) -> str:
        """'Friday Op: <link> | Sunday Op: <link>' for every posted event."""
        out = []
        for ev in self.events():
            state = await self.state(ev['key'])
            channel = self.message_channel(state)
            if channel and state.get('message_id'):
                link = f"https://discord.com/channels/{channel.guild.id}/{channel.id}/{state['message_id']}"
                out.append(link if len(self.events()) == 1 else f"{self.event_title(ev['key'])}: {link}")
        return ' | '.join(out)

    def pilot_roles(self) -> list[int]:
        return [int(r) for r in (self.cfg().get('pilot_roles') or [])]

    async def ping(self, roles: Optional[list[int]] = None, channel=None) -> None:
        channel = channel or self.channel()
        roles = self.pilot_roles() if roles is None else roles
        if not channel or not roles:
            return
        await channel.send(f"{model.role_mentions(roles)} This week's tasking is up — sign up here: "
                           f"{await self.jumps()}",
                           allowed_mentions=discord.AllowedMentions(
                               roles=[discord.Object(r) for r in roles], users=False, everyone=False))

    async def remind(self) -> None:
        channel = self.channel()
        if not channel:
            return
        ids: list[int] = []
        for ev in self.events():
            state = await self.state(ev['key'])
            if state.get('week'):
                pilots, _ = await self.pilots(state['week'], ev['key'])
                ids += [p.discord_id for p in pilots if not p.declined and p.discord_id not in ids]
        if not ids:
            return
        chunk = f"Reminder: tasking {await self.jumps()}\n"
        for uid in ids:                              # 2000-character message limit
            if len(chunk) + 25 > 2000:
                await channel.send(chunk, allowed_mentions=discord.AllowedMentions(users=True))
                chunk = ''
            chunk += f"<@{uid}> "
        if chunk.strip():
            await channel.send(chunk, allowed_mentions=discord.AllowedMentions(users=True))

    @tasks.loop(minutes=1)
    async def schedule(self):
        now = datetime.now(timezone.utc)
        week = model.week_of(now)
        cfg = self.cfg()
        grace = timedelta(hours=float(cfg.get('grace_hours', 6)))
        try:
            async with self.apool.connection() as conn:
                cur = await conn.execute("SELECT job FROM jsh_tasking_runs WHERE week=%(w)s", {'w': week})
                done = {r[0] for r in await cur.fetchall()}
            # A missed reset is always caught up: the board must belong to this week.
            if 'reset' not in done and now >= model.Slot.parse(cfg.get('reset', 'MON 00:00')).in_week(week):
                await self.reset()
            for job, func in (('ping', self.ping), ('reminder', self.remind)):
                spec = cfg.get(job)
                if spec and model.due(now, model.Slot.parse(spec), job in done, grace):
                    async with self.apool.connection() as conn:
                        await conn.execute("INSERT INTO jsh_tasking_runs (week, job) VALUES (%(w)s, %(j)s) "
                                           "ON CONFLICT DO NOTHING", {'w': week, 'j': job})
                    await func()
            # A recurring Discord event moves on to its next date by itself;
            # redraw when the time shown is no longer the event's.
            for ev in self.events():
                start, _ = await self.discord_event(ev['key'])
                if start and ev['key'] in self._shown_time and self._shown_time[ev['key']] != start:
                    await self.refresh(ev['key'])
        except Exception as ex:
            self.log.exception(f"JSH Tasking: scheduled job failed: {ex}")

    @schedule.before_loop
    async def before_schedule(self):
        await self.bot.wait_until_ready()

    # -------------------------------------------------------------- commands
    tasking = Group(name="tasking", description="Weekly tasking board")

    async def event_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return [app_commands.Choice(name=self.event_title(e['key'])[:100], value=e['key'])
                for e in self.events()
                if current.casefold() in (e['key'] + ' ' + self.event_title(e['key'])).casefold()][:25]

    async def pick_event(self, interaction: discord.Interaction, event: Optional[str]) -> Optional[str]:
        key = self.resolve_event(event)
        if key is None:
            send = (interaction.followup.send if interaction.response.is_done()
                    else interaction.response.send_message)
            await send(f"No event `{event}`; configured: {', '.join(e['key'] for e in self.events())}.",
                       ephemeral=True)
        return key

    @tasking.command(name='details', description='Set an event\'s time, map, banner or title')
    @app_commands.guild_only()
    @app_commands.describe(event='Which post; default the first',
                           time='UTC, as 2026-12-15 19:00. Ignored when the event has a discord_event',
                           banner='Image URL', title='Embed title')
    async def details(self, interaction: discord.Interaction, event: Optional[str] = None,
                      time: Optional[str] = None, map: Optional[str] = None,
                      banner: Optional[str] = None, title: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        key = await self.pick_event(interaction, event)
        if key is None:
            return
        changes = {k: v for k, v in (('map', map), ('banner', banner), ('title', title)) if v is not None}
        if time:
            try:
                changes['time'] = model.parse_when(time)
            except ValueError:
                await interaction.followup.send("Time must look like `2026-12-15 19:00` (UTC).", ephemeral=True)
                return
        await self.save_body(key, changes, interaction.user.id)
        await self.refresh(key)
        await interaction.followup.send("Updated.", ephemeral=True)

    @tasking.command(name='choose', description='Pick an event\'s missions, aircraft or DCS taskings')
    @app_commands.guild_only()
    @app_commands.describe(event='Which post; default the first')
    async def choose(self, interaction: discord.Interaction,
                     what: Literal['missions', 'fixed_wing', 'rotary_wing', 'taskings'],
                     event: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        key = await self.pick_event(interaction, event)
        if key is None:
            return
        options = (await self.mission_names())[:25] if what == 'missions' else self.options(what)
        if not options:
            await interaction.followup.send("No missions yet: add one with `/tasking-mission add`." if what == 'missions'
                                            else f"No `{what}` listed in jsh_tasking.yaml.", ephemeral=True)
            return
        current = model.Tasking.from_dict((await self.state(key))['body'])
        await interaction.followup.send(f"{self.event_title(key)} — choose {what.replace('_', ' ')}, then **Submit**:",
                                        ephemeral=True, view=ChooseView(self, key, what, options, getattr(current, what)))

    @tasking.command(name='marker', description='Change a marker (unsure / multiple roles / winglead = flight lead)')
    @app_commands.guild_only()
    @app_commands.describe(value='Text or emoji, e.g. * or :hourglass: or <:name:id>')
    async def marker(self, interaction: discord.Interaction,
                     kind: Literal['unsure', 'multiple', 'winglead'], value: str):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_state SET markers = (markers - 'tentative') || %(m)s",
                               {'m': Jsonb({kind: value.strip()[:64]})})
        for ev in self.events():
            await self.refresh(ev['key'])
        await interaction.followup.send(f"{kind} marker is now {value}.", ephemeral=True)

    async def post(self, event: str, channel) -> discord.Message:
        """Post an event's menu without a reset: nothing is cleared, sign-ups are
        kept, and that event's previous menu is deleted so only one is live."""
        async with self._lock:
            state = await self.state(event)
            old = self.message_channel(state)
            if old and state.get('message_id'):
                try:
                    await (await old.fetch_message(state['message_id'])).delete()
                except (discord.NotFound, discord.Forbidden):
                    pass
            async with self.apool.connection() as conn:
                # Before the first reset there is no week yet; start this one.
                await conn.execute("UPDATE jsh_tasking_state SET week = COALESCE(week, %(w)s) WHERE event=%(e)s",
                                   {'w': model.week_of(datetime.now(timezone.utc)), 'e': event})
            return await self._send(event, channel)

    @tasking.command(name='post', description='Spawn the tasking menus now (no reset; sign-ups kept)')
    @app_commands.guild_only()
    @app_commands.describe(event='Only this post; default every event',
                           here='Post in this channel instead of the tasking channel, e.g. for testing',
                           mention='Ping roles with the post (default: no)',
                           roles='Roles to ping, e.g. @Pilots @Hexe or their IDs. Default: pilot_roles from the yaml')
    async def post_cmd(self, interaction: discord.Interaction, event: Optional[str] = None, here: bool = False,
                       mention: bool = False, roles: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        keys = [e['key'] for e in self.events()]
        if event:
            key = await self.pick_event(interaction, event)
            if key is None:
                return
            keys = [key]
        channel = interaction.channel if here else self.channel()
        if not channel:
            await interaction.followup.send("Set `channel` in jsh_tasking.yaml or use `here: True`.",
                                            ephemeral=True)
            return
        wanted = model.role_ids(roles) if roles else self.pilot_roles()
        if mention and not wanted:
            await interaction.followup.send("No roles to mention: pass `roles` or set `pilot_roles` in the yaml.",
                                            ephemeral=True)
            return
        try:
            links = [(await self.post(key, channel)).jump_url for key in keys]
            if mention:
                await self.ping(wanted, channel)
        except discord.Forbidden:
            await interaction.followup.send(f"I can't post in {channel.mention}.", ephemeral=True)
            return
        await interaction.followup.send(f"Posted: {' '.join(links)}"
                                        + (f" — pinged {model.role_mentions(wanted)}" if mention else
                                           " — no one pinged"), ephemeral=True)

    @tasking.command(name='reset', description='Run the weekly reset now (clears sign-ups and the channel)')
    @app_commands.guild_only()
    async def reset_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        posted = await self.reset()
        await interaction.followup.send(f"Posted: {' '.join(m.jump_url for m in posted)}" if posted else
                                        "Not posted: check `channel` in jsh_tasking.yaml.", ephemeral=True)

    @tasking.command(name='ping', description='Send the Monday ping or Thursday reminder now')
    @app_commands.guild_only()
    @app_commands.describe(roles='For the ping: roles to mention instead of pilot_roles, e.g. @Pilots @Hexe')
    async def ping_cmd(self, interaction: discord.Interaction, which: Literal['ping', 'reminder'],
                       roles: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        await (self.ping(model.role_ids(roles) if roles else None) if which == 'ping' else self.remind())
        await interaction.followup.send("Sent.", ephemeral=True)

    details.autocomplete('event')(event_names)
    choose.autocomplete('event')(event_names)
    post_cmd.autocomplete('event')(event_names)

    # ---- missions: each carries its briefing; events pick missions
    mission_group = Group(name="tasking-mission", description="Missions and their briefings")

    async def mission_choices(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        return [app_commands.Choice(name=n[:100], value=n[:100]) for n in await self.mission_names()
                if current.casefold() in n.casefold()][:25]

    async def redraw_using(self, name: str) -> list[str]:
        keys = await self.events_using(name)
        for key in keys:
            await self.refresh(key)
        return keys

    @mission_group.command(name='add', description='Add a mission (then /tasking-mission edit its briefing)')
    @app_commands.guild_only()
    @app_commands.describe(name='Mission name, e.g. Black Horse 02')
    async def mission_add(self, interaction: discord.Interaction, name: str):
        if await self.deny(interaction):
            return
        name = name.strip()[:100]
        if not name:
            await interaction.response.send_message("Give the mission a name.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            cur = await conn.execute("INSERT INTO jsh_tasking_missions (name, updated_by) VALUES (%(n)s, %(u)s) "
                                     "ON CONFLICT (name) DO NOTHING RETURNING name",
                                     {'n': name, 'u': interaction.user.id})
            added = await cur.fetchone()
        if not added:
            await interaction.response.send_message(f"**{name}** already exists.", ephemeral=True)
            return
        # Straight into its briefing; cancelling leaves an empty mission.
        await interaction.response.send_modal(MissionModal(self, {'name': name, 'subtitle': '', 'sections': []}))

    @mission_group.command(name='edit', description='Edit a mission\'s briefing (subtitle and up to 4 sections)')
    @app_commands.guild_only()
    async def mission_edit(self, interaction: discord.Interaction, mission: str):
        if await self.deny(interaction):
            return
        row = await self.mission(mission)
        if not row:
            await interaction.response.send_message(f"No mission **{mission}**.", ephemeral=True)
            return
        await interaction.response.send_modal(MissionModal(self, row))

    @mission_group.command(name='remove', description='Delete a mission and take it off every post')
    @app_commands.guild_only()
    async def mission_remove(self, interaction: discord.Interaction, mission: str):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        row = await self.mission(mission)
        if not row:
            await interaction.followup.send(f"No mission **{mission}**.", ephemeral=True)
            return
        keys = await self.events_using(row['name'])
        async with self.apool.connection() as conn:
            await conn.execute("DELETE FROM jsh_tasking_missions WHERE name = %(n)s", {'n': row['name']})
        for key in keys:
            body = (await self.state(key))['body']
            await self.save_body(key, {'missions': [m for m in body.get('missions') or [] if m != row['name']]},
                                 interaction.user.id)
            await self.refresh(key)
        await interaction.followup.send(f"Deleted **{row['name']}**"
                                        + (f" and took it off {', '.join(self.event_title(k) for k in keys)}." if keys
                                           else "."), ephemeral=True)

    @mission_group.command(name='list', description='List missions and the posts using them')
    @app_commands.guild_only()
    async def mission_list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        lines = []
        for name in await self.mission_names():
            used = [self.event_title(k) for k in await self.events_using(name)]
            lines.append(f"• **{name}**" + (f" — on {', '.join(used)}" if used else ''))
        await interaction.followup.send('\n'.join(lines)[:2000] or "No missions yet.", ephemeral=True)

    @mission_group.command(name='show', description='Preview a mission\'s briefing, privately')
    @app_commands.guild_only()
    async def mission_show(self, interaction: discord.Interaction, mission: str):
        await interaction.response.defer(ephemeral=True)
        row = await self.mission(mission)
        if not row:
            await interaction.followup.send(f"No mission **{mission}**.", ephemeral=True)
            return
        text = model.mission_briefing(row)
        await interaction.followup.send(
            embed=discord.Embed(title=row['name'], description=model.clip(text, model.DESCRIPTION_MAX) or '*(empty)*'),
            content=self.length_note(text), ephemeral=True)

    @staticmethod
    def length_note(text: str) -> str:
        n = len(text)
        note = f"Briefing: {n:,} / {model.DESCRIPTION_MAX:,} characters."
        if n > model.DESCRIPTION_MAX:
            note += f" **{n - model.DESCRIPTION_MAX:,} over: the end is cut off in the post.**"
        return note

    async def save_mission(self, interaction: discord.Interaction, name: str, subtitle: str,
                           sections: list[dict]) -> None:
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_missions SET subtitle=%(s)s, sections=%(x)s, updated_by=%(u)s, "
                               "updated_at = now() AT TIME ZONE 'utc' WHERE name=%(n)s",
                               {'s': subtitle, 'x': Jsonb(sections), 'u': interaction.user.id, 'n': name})
        keys = await self.redraw_using(name)
        text = model.mission_briefing({'name': name, 'subtitle': subtitle, 'sections': sections})
        await interaction.followup.send(
            f"**{name}** saved. {self.length_note(text)} "
            + (f"Updated: {', '.join(self.event_title(k) for k in keys)}." if keys
               else "Not on any post yet: `/tasking choose what: missions`."), ephemeral=True)

    mission_edit.autocomplete('mission')(mission_choices)
    mission_remove.autocomplete('mission')(mission_choices)
    mission_show.autocomplete('mission')(mission_choices)

    # ---- persistent boards
    board = Group(name="tasking-board", description="Persistent messages in the tasking channel")

    @board.command(name='add', description='Add a persistent message')
    @app_commands.guild_only()
    async def board_add(self, interaction: discord.Interaction):
        if await self.deny(interaction):
            return
        await interaction.response.send_modal(BoardModal(self, None, '', ''))

    @board.command(name='edit', description='Rewrite a persistent message')
    @app_commands.guild_only()
    async def board_edit(self, interaction: discord.Interaction, board_id: int):
        if await self.deny(interaction):
            return
        async with self.apool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT * FROM jsh_tasking_boards WHERE id=%(i)s", {'i': board_id})
            row = await cur.fetchone()
        if not row:
            await interaction.response.send_message(f"No board #{board_id}.", ephemeral=True)
            return
        await interaction.response.send_modal(BoardModal(self, board_id, row['title'], row['content']))

    @board.command(name='remove', description='Delete a persistent message')
    @app_commands.guild_only()
    async def board_remove(self, interaction: discord.Interaction, board_id: int):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        async with self.apool.connection() as conn:
            cur = await conn.execute("DELETE FROM jsh_tasking_boards WHERE id=%(i)s RETURNING message_id",
                                     {'i': board_id})
            row = await cur.fetchone()
        if row and row[0] and self.channel():
            try:
                await (await self.channel().fetch_message(row[0])).delete()
            except discord.NotFound:
                pass
        await interaction.followup.send("Removed." if row else f"No board #{board_id}.", ephemeral=True)

    @board.command(name='list', description='List persistent messages')
    @app_commands.guild_only()
    async def board_list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        async with self.apool.connection() as conn:
            cur = await conn.execute("SELECT id, title FROM jsh_tasking_boards ORDER BY id")
            rows = await cur.fetchall()
        await interaction.followup.send('\n'.join(f"#{i} — {t}" for i, t in rows) or "No boards.",
                                        ephemeral=True)

    async def save_board(self, board_id: Optional[int], title: str, content: str, user_id: int) -> str:
        channel = self.channel()
        async with self.apool.connection() as conn:
            if board_id is None:
                cur = await conn.cursor(row_factory=dict_row).execute(
                    "INSERT INTO jsh_tasking_boards (title, content, updated_by) VALUES (%(t)s, %(c)s, %(u)s) "
                    "RETURNING *", {'t': title, 'c': content, 'u': user_id})
            else:
                cur = await conn.cursor(row_factory=dict_row).execute(
                    "UPDATE jsh_tasking_boards SET title=%(t)s, content=%(c)s, updated_by=%(u)s, "
                    "updated_at = now() AT TIME ZONE 'utc' WHERE id=%(i)s RETURNING *",
                    {'t': title, 'c': content, 'u': user_id, 'i': board_id})
            row = await cur.fetchone()
            if not channel:
                return "Saved; it posts once `channel` is set."
            message = None
            if row['message_id']:
                try:
                    message = await channel.fetch_message(row['message_id'])
                    await message.edit(embed=self.board_embed(row))      # rewritten in place
                except discord.NotFound:
                    message = None
            if not message:
                message = await channel.send(embed=self.board_embed(row),
                                             allowed_mentions=discord.AllowedMentions.none())
                await conn.execute("UPDATE jsh_tasking_boards SET message_id=%(m)s WHERE id=%(i)s",
                                   {'m': message.id, 'i': row['id']})
        return f"Board #{row['id']} saved: {message.jump_url}"


# ------------------------------------------------------------------- views
class TaskingView(discord.ui.View):
    """
    Persistent: fixed custom_ids per event and no timeout, re-registered on
    start. Menus open privately with a Submit button, so nothing is saved
    until the pilot says so.
    """

    def __init__(self, plugin: Tasking, event: str, intel: list[tuple[str, str]]):
        super().__init__(timeout=None)
        cid = f"{CID}{event}:"
        signup = discord.ui.Button(custom_id=cid + 'signup', label='Sign up / change aircraft',
                                   style=discord.ButtonStyle.primary, row=0)
        signup.callback = lambda i: plugin.aircraft_picker(i, event)
        self.add_item(signup)
        for key, label, style, handler in (
                ('flight_create', 'Create flight', discord.ButtonStyle.primary, plugin.flight_creator),
                ('flight_join', 'Join flight', discord.ButtonStyle.primary, plugin.flight_joiner),
                ('flight_leave', 'Leave flight', discord.ButtonStyle.secondary, plugin.flight_leaver),
                ('flight_settings', 'Flight settings', discord.ButtonStyle.secondary, plugin.flight_settings)):
            button = discord.ui.Button(custom_id=cid + key, label=label, style=style, row=0)
            button.callback = (lambda h: (lambda i: h(i, event)))(handler)
            self.add_item(button)
        for n, role in enumerate(model.SUPPORT_ROLES):
            button = discord.ui.Button(custom_id=f"{cid}support{n}", label=role,
                                       style=discord.ButtonStyle.success, row=1)
            button.callback = (lambda r: (lambda i: plugin.signup(i, event, 'support', r)))(role)
            self.add_item(button)
        for key, label, style in (('unsure', 'Unsure', discord.ButtonStyle.secondary),
                                  ('declined', 'Declined', discord.ButtonStyle.secondary),
                                  ('withdraw', 'Withdraw', discord.ButtonStyle.danger)):
            button = discord.ui.Button(custom_id=cid + key, label=label, style=style, row=2)
            button.callback = (lambda k: (lambda i: plugin.signup(i, event, k)))(key)
            self.add_item(button)
        for name, url in intel[:5]:
            self.add_item(discord.ui.Button(label=name[:80], url=url, row=3))


def _select(placeholder: str, options: list[str], chosen: list[str], row: int,
            max_values: Optional[int] = None) -> discord.ui.Select:
    return discord.ui.Select(placeholder=placeholder[:150], min_values=0, row=row,
                             max_values=max(1, min(max_values or len(options), len(options))),
                             options=[discord.SelectOption(label=o[:100], value=o[:100], default=o in chosen)
                                      for o in options[:25]])


async def _keep(interaction: discord.Interaction) -> None:
    """A menu changed: acknowledge without saving. Submit saves.
    The choice is already held in the view, so a dropped acknowledgement
    (a network blip to Discord) loses nothing; don't let it raise."""
    try:
        await interaction.response.defer()
    except Exception:
        pass


class AircraftView(discord.ui.View):
    """Step 1: fixed-wing and rotary-wing menus, then Submit."""

    def __init__(self, plugin: Tasking, event: str, t: model.Tasking, mine: list[str],
                 current: dict[str, list[str]]):
        super().__init__(timeout=600)
        self.plugin, self.event, self.t, self.current = plugin, event, t, current
        self.picked = {'fw': [m for m in mine if m in t.fixed_wing],
                       'rw': [m for m in mine if m in t.rotary_wing and m not in t.fixed_wing]}
        for key, options, label, row in (('fw', t.fixed_wing, 'Fixed wing', 0),
                                         ('rw', [m for m in t.rotary_wing if m not in t.fixed_wing],
                                          'Rotary wing', 1)):
            if not options:
                continue
            select = _select(f'{label} (up to {model.MAX_AIRCRAFT} in all)', options, self.picked[key], row,
                             model.MAX_AIRCRAFT)

            async def changed(interaction: discord.Interaction, k=key, s=select):
                self.picked[k] = list(s.values)
                await _keep(interaction)
            select.callback = changed
            self.add_item(select)
        submit = discord.ui.Button(label='Submit', style=discord.ButtonStyle.success, row=2)
        submit.callback = self.submit
        self.add_item(submit)

    async def submit(self, interaction: discord.Interaction):
        chosen = [m for m in self.t.aircraft if m in self.picked['fw'] + self.picked['rw']]
        if len(chosen) > model.MAX_AIRCRAFT:
            await interaction.response.send_message(
                f"Pick at most {model.MAX_AIRCRAFT} aircraft (you picked {len(chosen)}).", ephemeral=True)
            return
        caps = self.plugin.capabilities()
        if not any(model.taskings_for(m, self.t, caps) for m in chosen):
            await interaction.response.edit_message(content="Saved.", view=None)
            await self.plugin.signup(interaction, self.event, 'aircraft', {m: [] for m in chosen})
            return
        await interaction.response.edit_message(
            content="Now the taskings for each aircraft, then **Submit**.",
            view=AircraftTaskingView(self.plugin, self.event, self.t, chosen, self.current))
        self.stop()


class AircraftTaskingView(discord.ui.View):
    """Step 2: one tasking menu per chosen aircraft, then Submit."""

    def __init__(self, plugin: Tasking, event: str, t: model.Tasking, aircraft: list[str],
                 current: dict[str, list[str]]):
        super().__init__(timeout=600)
        self.plugin, self.event = plugin, event
        caps = plugin.capabilities()
        able = {a: model.taskings_for(a, t, caps) for a in aircraft}
        # Only what each aircraft can fly is offered (no CAP for a Mi-24).
        self.picked = {a: [x for x in current.get(a, []) if x in able[a]] for a in aircraft}
        for row, aircraft_name in enumerate(aircraft[:model.MAX_AIRCRAFT]):
            if not able[aircraft_name]:
                continue                     # nothing it can fly this event: signed up without a tasking
            select = _select(f'{aircraft_name}: taskings', able[aircraft_name], self.picked[aircraft_name], row)

            async def changed(interaction: discord.Interaction, a=aircraft_name, s=select):
                self.picked[a] = list(s.values)
                await _keep(interaction)
            select.callback = changed
            self.add_item(select)
        submit = discord.ui.Button(label='Submit', style=discord.ButtonStyle.success, row=4)
        submit.callback = self.submit
        self.add_item(submit)

    async def submit(self, interaction: discord.Interaction):
        await interaction.response.edit_message(content="Saved.", view=None)
        await self.plugin.signup(interaction, self.event, 'aircraft', self.picked)
        self.stop()


class CreateFlightView(discord.ui.View):
    """
    Create a flight: your aircraft (if you signed up with more than one), its
    taskings, the primary role (if more than one tasking), similar or mixed,
    then Submit. A menu change redraws the form, since the choices on one
    menu depend on another.
    """

    def __init__(self, plugin: Tasking, event: str, t: model.Tasking, mine: list[str],
                 aircraft: Optional[str] = None, taskings: Optional[list[str]] = None,
                 primary: Optional[str] = None, similar: Optional[bool] = None):
        super().__init__(timeout=600)
        self.plugin, self.event, self.t, self.mine = plugin, event, t, mine
        caps = plugin.capabilities()
        flyable = [a for a in mine if model.taskings_for(a, t, caps)]
        self.aircraft = aircraft if aircraft in flyable else (flyable[0] if flyable else None)
        self.able = model.taskings_for(self.aircraft, t, caps) if self.aircraft else []
        self.taskings = [x for x in (taskings or []) if x in self.able]
        self.primary = primary if primary in self.taskings else (self.taskings[0] if self.taskings else None)
        self.similar = similar
        if len(flyable) > 1:
            self._menu(_select('Your aircraft for this flight', flyable, [self.aircraft], 0, 1), 'aircraft')
        if self.able:
            self._menu(_select('Taskings (one or several)', self.able, self.taskings, 1), 'taskings')
        if len(self.taskings) > 1:
            self._menu(_select('Primary role (decides the callsign)', self.taskings, [self.primary], 2, 1),
                       'primary')
        kinds = ['Similar', 'Dissimilar']
        chosen = [] if similar is None else [kinds[0] if similar else kinds[1]]
        menu = discord.ui.Select(placeholder='Similar (all one type) or Dissimilar (mixed)?', min_values=0,
                                 max_values=1, row=3, options=[
            discord.SelectOption(label='Similar', value='Similar', default='Similar' in chosen,
                                 description=(f"Every seat flies the {model.crew_of(self.aircraft, plugin.multicrew())[0]}"
                                              if self.aircraft else None)),
            discord.SelectOption(label='Dissimilar', value='Dissimilar', default='Dissimilar' in chosen,
                                 description='Any aircraft that can fly one of its taskings')])
        self._menu(menu, 'similar')
        submit = discord.ui.Button(label='Submit', style=discord.ButtonStyle.success, row=4)
        submit.callback = self.submit
        self.add_item(submit)

    def text(self) -> str:
        if not self.aircraft:
            return "None of your aircraft can fly this event's taskings."
        return "**Create flight** — pick its taskings and type, then **Submit**."

    def _menu(self, select: discord.ui.Select, what: str) -> None:
        async def changed(interaction: discord.Interaction):
            values = list(select.values)
            state = dict(aircraft=self.aircraft, taskings=self.taskings, primary=self.primary,
                         similar=self.similar)
            if what == 'aircraft':
                state['aircraft'] = values[0] if values else self.aircraft
            elif what == 'taskings':
                state['taskings'] = values
            elif what == 'primary':
                state['primary'] = values[0] if values else self.primary
            else:
                state['similar'] = None if not values else values[0] == 'Similar'
            view = CreateFlightView(self.plugin, self.event, self.t, self.mine, **state)
            await interaction.response.edit_message(content=view.text(), view=view)
            self.stop()
        select.callback = changed
        self.add_item(select)

    async def submit(self, interaction: discord.Interaction):
        if not self.taskings:
            await interaction.response.send_message("Pick at least one tasking.", ephemeral=True)
            return
        if self.similar is None:
            await interaction.response.send_message("Pick **Similar** or **Dissimilar**.", ephemeral=True)
            return
        if self.plugin.callsign_mode() == 'pick':
            rotary = self.aircraft in self.t.rotary_wing and self.aircraft not in self.t.fixed_wing
            pool = model.pool_for(self.primary, rotary, self.plugin.pools())
            if pool:
                _, _, flights, _ = await self.plugin.current(self.event, interaction.user.id)
                used = [(f.callsign, f.number) for f in flights]
                await interaction.response.edit_message(
                    content="Pick the callsign, then **Submit**.",
                    view=CallsignPickView(self.plugin, self.event, pool, used,
                                          (self.aircraft, self.taskings, self.primary, self.similar)))
                self.stop()
                return
        await interaction.response.edit_message(content="Creating the flight…", view=None)
        await self.plugin.create_flight(interaction, self.event, self.aircraft, self.taskings, self.primary,
                                        self.similar)
        self.stop()


class CallsignPickView(discord.ui.View):
    """`callsigns: pick`: the primary role's pool; a name in use gets its next number."""

    def __init__(self, plugin: Tasking, event: str, pool: list[str], used: list[tuple[str, int]], flight: tuple):
        super().__init__(timeout=600)
        self.picked = None
        menu = discord.ui.Select(placeholder='Callsign', min_values=1, max_values=1, row=0, options=[
            discord.SelectOption(label=f"{name} {model.next_number(name, used)}"[:100], value=name[:100])
            for name in pool[:25]])

        async def changed(interaction: discord.Interaction):
            self.picked = menu.values[0] if menu.values else None
            await _keep(interaction)
        menu.callback = changed
        self.add_item(menu)
        submit = discord.ui.Button(label='Submit', style=discord.ButtonStyle.success, row=1)

        async def done(interaction: discord.Interaction):
            if not self.picked:
                await interaction.response.send_message("Pick a callsign.", ephemeral=True)
                return
            await interaction.response.edit_message(content="Creating the flight…", view=None)
            await plugin.create_flight(interaction, event, *flight, callsign=self.picked)
            self.stop()
        submit.callback = done
        self.add_item(submit)


class JoinFlightView(discord.ui.View):
    """Flights with a seat for you, then (if more than one fits) which aircraft."""

    def __init__(self, plugin: Tasking, event: str, offers: list[tuple[model.Flight, list[str]]],
                 flight_id: Optional[int] = None, aircraft: Optional[str] = None):
        super().__init__(timeout=600)
        self.plugin, self.event, self.offers = plugin, event, offers
        self.flight = next((f for f, _ in offers if f.id == flight_id), None)
        able = next((a for f, a in offers if self.flight and f.id == self.flight.id), [])
        self.aircraft = aircraft if aircraft in able else (able[0] if able else None)
        menu = discord.ui.Select(placeholder='Flight', min_values=0, max_values=1, row=0, options=[
            discord.SelectOption(label=f.title()[:100], value=str(f.id), default=bool(self.flight and f.id == self.flight.id),
                                 description=(f"Lead {f.lead.name} · {f.open} open" if f.lead else f"{f.open} open")[:100])
            for f, _ in offers])

        async def picked(interaction: discord.Interaction):
            fid = int(menu.values[0]) if menu.values else None
            view = JoinFlightView(plugin, event, offers, fid)
            await interaction.response.edit_message(view=view)
            self.stop()
        menu.callback = picked
        self.add_item(menu)
        if len(able) > 1:
            which = _select('Your aircraft in it', able, [self.aircraft], 1, 1)

            async def chose(interaction: discord.Interaction):
                self.aircraft = which.values[0] if which.values else self.aircraft
                await _keep(interaction)
            which.callback = chose
            self.add_item(which)
        submit = discord.ui.Button(label='Submit', style=discord.ButtonStyle.success, row=2)

        async def done(interaction: discord.Interaction):
            if not self.flight or not self.aircraft:
                await interaction.response.send_message("Pick a flight.", ephemeral=True)
                return
            await interaction.response.edit_message(content="Joining…", view=None)
            await plugin.join_flight(interaction, event, self.flight.id, self.aircraft)
            self.stop()
        submit.callback = done
        self.add_item(submit)


class RadioModal(discord.ui.Modal, title='Intraflight radio'):
    def __init__(self, plugin: Tasking, event: str, flight: model.Flight):
        super().__init__()
        self.plugin, self.event, self.flight_id = plugin, event, flight.id
        self.radio = discord.ui.TextInput(label=f'{flight.callsign} {flight.number} radio (empty clears)',
                                          placeholder='251.000 MHz, CH 12, or 251.000 MHz CH 12', required=False,
                                          max_length=model.RADIO_MAX, default=flight.radio or None)
        self.add_item(self.radio)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.plugin.set_radio(interaction, self.event, self.flight_id, self.radio.value)


class FlightSettingsView(discord.ui.View):
    """Your flights; for the chosen one, its radio (the lead) and opening or
    closing your aircraft to crew (a multicrew aircraft's pilot)."""

    def __init__(self, plugin: Tasking, event: str, t: model.Tasking, flights: list[model.Flight],
                 uid: int, admin: bool, flight_id: Optional[int] = None):
        super().__init__(timeout=600)
        self.plugin, self.event, self.t, self.flights, self.uid, self.admin = plugin, event, t, flights, uid, admin
        self.flight = next((f for f in flights if f.id == flight_id), flights[0] if len(flights) == 1 else None)
        self.actions = 0
        if len(flights) > 1:
            menu = discord.ui.Select(placeholder='Flight', min_values=0, max_values=1, row=0, options=[
                discord.SelectOption(label=f.title()[:100], value=str(f.id),
                                     default=bool(self.flight and f.id == self.flight.id)) for f in flights])

            async def picked(interaction: discord.Interaction):
                fid = int(menu.values[0]) if menu.values else None
                view = FlightSettingsView(plugin, event, t, flights, uid, admin, fid)
                await interaction.response.edit_message(content=view.text(), view=view)
                self.stop()
            menu.callback = picked
            self.add_item(menu)
        f = self.flight
        if f and ((f.lead and f.lead.discord_id == uid) or admin):
            radio = discord.ui.Button(label='Set radio', style=discord.ButtonStyle.primary, row=1)

            async def ask(interaction: discord.Interaction):
                await interaction.response.send_modal(RadioModal(plugin, event, f))
            radio.callback = ask
            self.add_item(radio)
            self.actions += 1
        seat = plugin.crew_seat(f, uid, t) if f else None
        if seat:
            toggle = discord.ui.Button(label='Open to crew' if seat.closed else 'Close to crew',
                                       style=discord.ButtonStyle.secondary, row=1)

            async def flip(interaction: discord.Interaction):
                await interaction.response.edit_message(content="Saving…", view=None)
                await plugin.set_closed(interaction, event, f.id, not seat.closed)
                self.stop()
            toggle.callback = flip
            self.add_item(toggle)
            self.actions += 1

    def text(self) -> str:
        f = self.flight
        if not f:
            return "Pick a flight."
        lines = [f"**{f.title()}**", f"Radio: {f.radio or 'not set'}"]
        if not self.actions:
            lines.append("Only the flight lead sets the radio; only a multicrew aircraft's pilot opens or "
                         "closes it.")
        return '\n'.join(lines)


class LeaveFlightView(discord.ui.View):
    def __init__(self, plugin: Tasking, event: str, flights: list[model.Flight]):
        super().__init__(timeout=300)
        self.picked: list[int] = []
        menu = discord.ui.Select(placeholder='Flights to leave', min_values=0, max_values=len(flights), row=0,
                                 options=[discord.SelectOption(label=f.title()[:100], value=str(f.id))
                                          for f in flights])

        async def changed(interaction: discord.Interaction):
            self.picked = [int(v) for v in menu.values]
            await _keep(interaction)
        menu.callback = changed
        self.add_item(menu)
        submit = discord.ui.Button(label='Submit', style=discord.ButtonStyle.danger, row=1)

        async def done(interaction: discord.Interaction):
            await interaction.response.edit_message(content="Leaving…", view=None)
            await plugin.leave_flights(interaction, event, self.picked)
            self.stop()
        submit.callback = done
        self.add_item(submit)


class ChooseView(discord.ui.View):
    def __init__(self, plugin: Tasking, event: str, what: str, options: list[str], current: list[str]):
        super().__init__(timeout=300)
        self.picked = [o for o in options if o in current]
        select = _select(f"Pick {what.replace('_', ' ')}", options, current, 0)

        async def changed(interaction: discord.Interaction):
            self.picked = list(select.values)
            await _keep(interaction)
        select.callback = changed
        self.add_item(select)
        submit = discord.ui.Button(label='Submit', style=discord.ButtonStyle.success, row=1)

        async def done(interaction: discord.Interaction):
            await interaction.response.edit_message(content="Saved.", view=None)
            # Keep the config's order, not the click order.
            picked = [o for o in options if o in self.picked]
            await plugin.save_body(event, {what: picked}, interaction.user.id)
            await plugin.refresh(event)
            await interaction.followup.send(f"{what.replace('_', ' ').capitalize()}: {', '.join(picked) or 'none'}.",
                                            ephemeral=True)
            self.stop()
        submit.callback = done
        self.add_item(submit)


class MissionModal(discord.ui.Modal, title='Mission briefing'):
    """Subtitle plus up to four sections; in each box the first line is the
    heading and the rest its text. Discord markdown works. An empty box
    removes that section."""

    def __init__(self, plugin: Tasking, row: dict):
        super().__init__()
        self.plugin, self.name = plugin, row['name']
        self.subtitle = discord.ui.TextInput(label='Subtitle (e.g. Fulda Gap, 1972)', max_length=256,
                                             required=False, default=row.get('subtitle') or None)
        self.add_item(self.subtitle)
        sections = list(row.get('sections') or [])
        self.boxes = []
        for n in range(model.MAX_SECTIONS):
            box = discord.ui.TextInput(
                label=f'Section {n + 1}: first line is the heading', style=discord.TextStyle.paragraph,
                max_length=4000, required=False,
                placeholder='SITUATION\nFor twenty years the inner German border…' if n == 0 else None,
                default=model.section_box(sections[n]) if n < len(sections) else None)
            self.boxes.append(box)
            self.add_item(box)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        sections = [s for s in (model.parse_section(b.value) for b in self.boxes) if s]
        await self.plugin.save_mission(interaction, self.name, (self.subtitle.value or '').strip(), sections)


class BoardModal(discord.ui.Modal, title='Persistent message'):
    def __init__(self, plugin: Tasking, board_id: Optional[int], title: str, content: str):
        super().__init__()
        self.plugin, self.board_id = plugin, board_id
        self.heading = discord.ui.TextInput(label='Title', max_length=256, default=title or None)
        self.content = discord.ui.TextInput(label='Content', style=discord.TextStyle.paragraph,
                                            max_length=4000, default=content or None)
        self.add_item(self.heading)
        self.add_item(self.content)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        text = await self.plugin.save_board(self.board_id, self.heading.value, self.content.value,
                                            interaction.user.id)
        await interaction.followup.send(text, ephemeral=True)


async def setup(bot: DCSServerBot):
    await bot.add_cog(Tasking(bot))
