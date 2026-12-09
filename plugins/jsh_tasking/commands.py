import asyncio
import discord

from core import Plugin, Group, utils, DEFAULT_TAG
from datetime import datetime, timedelta, timezone
from discord import app_commands
from discord.ext import tasks
from psycopg.rows import dict_row
from psycopg.types.json import Json
from services.bot import DCSServerBot
from typing import Literal, Optional

from . import model

CID = 'jsh_tasking:'          # custom_id prefix; must never change, buttons are persistent


class Tasking(Plugin):
    """
    A weekly tasking board in a dedicated read-only channel: an admin-edited
    briefing carried over week to week, sign-ups by module or support role,
    a DCS tasking and winglead per pilot, persistent extra messages, and
    scheduled pings. Runs on the master node only.
    """

    def __init__(self, bot: DCSServerBot, eventlistener=None):
        super().__init__(bot, eventlistener)
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------- config
    def cfg(self) -> dict:
        return self.locals.get(DEFAULT_TAG, {}) or {}

    def channel(self) -> Optional[discord.TextChannel]:
        cid = self.cfg().get('channel')
        return self.bot.get_channel(int(cid)) if cid else None

    def message_channel(self, state: dict) -> Optional[discord.abc.Messageable]:
        """Where the live tasking message is: the last /tasking post target, else `channel`."""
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

    # ------------------------------------------------------------- lifecycle
    async def cog_load(self) -> None:
        await super().cog_load()
        if self.node.master and self.cfg().get('enabled', True):
            state = await self.state()
            self.bot.add_view(await self.view(state), message_id=state.get('message_id'))
            utils.safe_start(self.schedule)

    async def cog_unload(self) -> None:
        await utils.safe_cancel(self.schedule)
        await super().cog_unload()

    # -------------------------------------------------------------------- db
    async def state(self) -> dict:
        async with self.apool.connection() as conn:
            await conn.execute("INSERT INTO jsh_tasking_state (id, body) VALUES (1, %(b)s) "
                               "ON CONFLICT (id) DO NOTHING", {'b': Json(self.defaults())})
            cur = await conn.cursor(row_factory=dict_row).execute(
                "SELECT * FROM jsh_tasking_state WHERE id = 1")
            return await cur.fetchone()

    def defaults(self) -> dict:
        cfg = self.cfg()
        return {'title': cfg.get('title', 'Weekly Tasking'),
                'modules': list(cfg.get('modules') or [])[:25],
                'taskings': list(cfg.get('taskings') or [])[:25]}

    def markers(self, state: dict) -> dict:
        return {**model.DEFAULT_MARKERS, **(self.cfg().get('markers') or {}), **(state.get('markers') or {})}

    async def save_body(self, changes: dict, user_id: int) -> None:
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_state SET body = body || %(c)s, updated_by = %(u)s, "
                               "updated_at = now() AT TIME ZONE 'utc' WHERE id = 1",
                               {'c': Json(changes), 'u': user_id})

    async def pilots(self, week) -> tuple[list[model.Pilot], dict[str, int]]:
        async with self.apool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute("""
                SELECT p.*, COALESCE(array_agg(r.role) FILTER (WHERE r.role IS NOT NULL), '{}') AS roles
                FROM jsh_tasking_pilots p
                LEFT JOIN jsh_tasking_roles r ON r.week = p.week AND r.discord_id = p.discord_id
                WHERE p.week = %(w)s GROUP BY p.week, p.discord_id ORDER BY p.name""", {'w': week})
            pilots = [model.Pilot(r['discord_id'], r['name'], list(r['roles']), list(r['taskings']),
                                  r['tentative'], r['declined']) for r in await cur.fetchall()]
            cur = await conn.execute("SELECT tasking, discord_id FROM jsh_tasking_leads WHERE week = %(w)s",
                                     {'w': week})
            leads = {t: d for t, d in await cur.fetchall()}
        return pilots, leads

    # ------------------------------------------------------------ rendering
    async def embed(self, state: dict) -> discord.Embed:
        t = model.Tasking.from_dict(state['body'])
        pilots, leads = await self.pilots(state['week'])
        desc = model.description(t)
        flds = model.fields(t, pilots, leads, self.markers(state), self.intel())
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

    async def view(self, state: dict) -> discord.ui.View:
        return TaskingView(self, model.Tasking.from_dict(state['body']), self.intel())

    async def refresh(self) -> None:
        """Redraw the tasking message after any change."""
        async with self._lock:
            state = await self.state()
            channel = self.message_channel(state)
            if not channel or not state.get('message_id'):
                return
            try:
                message = await channel.fetch_message(state['message_id'])
            except discord.NotFound:
                return
            view = await self.view(state)
            await message.edit(embed=await self.embed(state), view=view)
            self.bot.add_view(view, message_id=message.id)

    # --------------------------------------------------------------- signups
    async def winglead_picker(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        state = await self.state()
        pilots, leads = await self.pilots(state['week']) if state['week'] else ([], {})
        me = next((p for p in pilots if p.discord_id == interaction.user.id), None)
        if not me or not me.taskings:
            await interaction.followup.send("Pick your taskings first; winglead is per tasking.", ephemeral=True)
            return
        await interaction.followup.send("Which of your taskings do you lead?", ephemeral=True,
                                        view=WingleadView(self, me.taskings,
                                                          [t for t in me.taskings if leads.get(t) == me.discord_id]))

    async def signup(self, interaction: discord.Interaction, action: str, value=None) -> None:
        await interaction.response.defer(ephemeral=True)
        state = await self.state()
        week, uid = state['week'], interaction.user.id
        if not week:
            await interaction.followup.send("No tasking is posted yet.", ephemeral=True)
            return
        name = interaction.user.display_name
        reply = None
        async with self.apool.connection() as conn:
            async with conn.transaction():
                if action != 'withdraw':
                    await conn.execute("""
                        INSERT INTO jsh_tasking_pilots (week, discord_id, name) VALUES (%(w)s, %(u)s, %(n)s)
                        ON CONFLICT (week, discord_id) DO UPDATE SET name = excluded.name""",
                                       {'w': week, 'u': uid, 'n': name})
                p = {'w': week, 'u': uid}
                if action == 'aircraft':
                    # Replaces the aircraft only; GCI / BTC / Planner are toggled separately.
                    await conn.execute("DELETE FROM jsh_tasking_roles WHERE week=%(w)s AND discord_id=%(u)s "
                                       "AND role <> ALL(%(s)s)", {**p, 's': model.SUPPORT_ROLES})
                    for role in value:
                        await conn.execute("INSERT INTO jsh_tasking_roles VALUES (%(w)s, %(u)s, %(r)s) "
                                           "ON CONFLICT DO NOTHING", {**p, 'r': role})
                    await conn.execute("UPDATE jsh_tasking_pilots SET declined=FALSE "
                                       "WHERE week=%(w)s AND discord_id=%(u)s", p)
                    reply = f"Aircraft: {', '.join(value) or 'none'}."
                elif action == 'support':
                    cur = await conn.execute("DELETE FROM jsh_tasking_roles WHERE week=%(w)s AND discord_id=%(u)s "
                                             "AND role=%(r)s RETURNING role", {**p, 'r': value})
                    if await cur.fetchone():
                        reply = f"Removed from {value}."
                    else:
                        await conn.execute("INSERT INTO jsh_tasking_roles VALUES (%(w)s, %(u)s, %(r)s)",
                                           {**p, 'r': value})
                        await conn.execute("UPDATE jsh_tasking_pilots SET declined=FALSE "
                                           "WHERE week=%(w)s AND discord_id=%(u)s", p)
                        reply = f"Signed up as {value}."
                elif action == 'taskings':
                    await conn.execute("DELETE FROM jsh_tasking_leads WHERE week=%(w)s AND discord_id=%(u)s "
                                       "AND tasking <> ALL(%(t)s)", {**p, 't': value})
                    await conn.execute("UPDATE jsh_tasking_pilots SET taskings=%(t)s, declined=FALSE "
                                       "WHERE week=%(w)s AND discord_id=%(u)s", {**p, 't': value})
                    reply = f"Taskings: {', '.join(value) or 'none'}."
                elif action == 'winglead':
                    # value: the taskings this pilot wants to lead (from WingleadView).
                    cur = await conn.execute("SELECT taskings FROM jsh_tasking_pilots "
                                             "WHERE week=%(w)s AND discord_id=%(u)s", p)
                    mine = (await cur.fetchone())[0] or []
                    await conn.execute("DELETE FROM jsh_tasking_leads WHERE week=%(w)s AND discord_id=%(u)s "
                                       "AND tasking <> ALL(%(t)s)", {**p, 't': value})
                    took, taken = [], []
                    for t in value:
                        if t not in mine:
                            continue
                        cur = await conn.execute("INSERT INTO jsh_tasking_leads VALUES (%(w)s, %(t)s, %(u)s) "
                                                 "ON CONFLICT (week, tasking) DO NOTHING RETURNING tasking",
                                                 {**p, 't': t})
                        if await cur.fetchone():
                            took.append(t)
                        else:
                            cur = await conn.execute("SELECT discord_id FROM jsh_tasking_leads "
                                                     "WHERE week=%(w)s AND tasking=%(t)s", {**p, 't': t})
                            holder = (await cur.fetchone())[0]
                            (took if holder == uid else taken).append(t if holder == uid else f"{t} (<@{holder}>)")
                    reply = (f"Winglead for: {', '.join(took) or 'none'}."
                             + (f" Already led: {', '.join(taken)}." if taken else ''))
                elif action == 'tentative':
                    cur = await conn.execute("UPDATE jsh_tasking_pilots SET tentative = NOT tentative, "
                                             "declined=FALSE WHERE week=%(w)s AND discord_id=%(u)s "
                                             "RETURNING tentative", p)
                    reply = "Marked tentative." if (await cur.fetchone())[0] else "No longer tentative."
                elif action == 'declined':
                    await conn.execute("DELETE FROM jsh_tasking_roles WHERE week=%(w)s AND discord_id=%(u)s", p)
                    await conn.execute("DELETE FROM jsh_tasking_leads WHERE week=%(w)s AND discord_id=%(u)s", p)
                    await conn.execute("UPDATE jsh_tasking_pilots SET declined=TRUE, tentative=FALSE, "
                                       "taskings='{}' WHERE week=%(w)s AND discord_id=%(u)s", p)
                    reply = "Marked as declined."
                elif action == 'withdraw':
                    await conn.execute("DELETE FROM jsh_tasking_pilots WHERE week=%(w)s AND discord_id=%(u)s", p)
                    reply = "Removed from this week's tasking."
        await self.refresh()
        await interaction.followup.send(reply, ephemeral=True)

    # ------------------------------------------------------------- weekly jobs
    async def reset(self) -> Optional[discord.Message]:
        """New week: clear the channel, repost the boards and the carried-over tasking."""
        channel = self.channel()
        if not channel:
            self.log.warning("JSH Tasking: channel not found; set `channel` in jsh_tasking.yaml.")
            return None
        week = model.week_of(datetime.now(timezone.utc))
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
                await conn.execute("UPDATE jsh_tasking_state SET week=%(w)s WHERE id=1", {'w': week})
                keep = int(self.cfg().get('keep_weeks', 8))
                await conn.execute("DELETE FROM jsh_tasking_pilots WHERE week < %(w)s",
                                   {'w': week - timedelta(weeks=keep)})
            state = await self.state()
            view = await self.view(state)
            msg = await channel.send(embed=await self.embed(state), view=view,
                                     allowed_mentions=discord.AllowedMentions.none())
            async with self.apool.connection() as conn:
                await conn.execute("UPDATE jsh_tasking_state SET message_id=%(m)s, channel_id=%(c)s WHERE id=1",
                                   {'m': msg.id, 'c': channel.id})
                await conn.execute("INSERT INTO jsh_tasking_runs (week, job) VALUES (%(w)s, 'reset') "
                                   "ON CONFLICT DO NOTHING", {'w': week})
            self.bot.add_view(view, message_id=msg.id)
        self.log.info(f"JSH Tasking: weekly reset for {week}.")
        return msg

    def board_embed(self, board: dict) -> discord.Embed:
        return discord.Embed(title=board['title'], description=model.clip(board['content'], 4096),
                             colour=discord.Colour.dark_grey()).set_footer(text=f"Board #{board['id']}")

    async def jump(self) -> str:
        state = await self.state()
        channel = self.message_channel(state)
        return (f"https://discord.com/channels/{channel.guild.id}/{channel.id}/{state['message_id']}"
                if channel and state.get('message_id') else '')

    def pilot_roles(self) -> list[int]:
        return [int(r) for r in (self.cfg().get('pilot_roles') or [])]

    async def ping(self, roles: Optional[list[int]] = None, channel=None) -> None:
        state = await self.state()
        channel = channel or self.message_channel(state)
        roles = self.pilot_roles() if roles is None else roles
        if not channel or not roles:
            return
        await channel.send(f"{model.role_mentions(roles)} This week's tasking is up — sign up here: "
                           f"{await self.jump()}",
                           allowed_mentions=discord.AllowedMentions(
                               roles=[discord.Object(r) for r in roles], users=False, everyone=False))

    async def remind(self) -> None:
        channel = self.channel()
        state = await self.state()
        if not channel or not state.get('week'):
            return
        pilots, _ = await self.pilots(state['week'])
        ids = [p.discord_id for p in pilots if not p.declined]
        if not ids:
            return
        head = f"Reminder: tasking {await self.jump()}\n"
        chunk = head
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
        except Exception as ex:
            self.log.exception(f"JSH Tasking: scheduled job failed: {ex}")

    @schedule.before_loop
    async def before_schedule(self):
        await self.bot.wait_until_ready()

    # -------------------------------------------------------------- commands
    tasking = Group(name="tasking", description="Weekly tasking board")

    @tasking.command(name='edit', description='Edit the briefing text (carried over each week)')
    @app_commands.guild_only()
    async def edit(self, interaction: discord.Interaction):
        if await self.deny(interaction):
            return
        t = model.Tasking.from_dict((await self.state())['body'])
        await interaction.response.send_modal(BriefingModal(self, t))

    @tasking.command(name='details', description='Set time, map, mods, host or banner')
    @app_commands.guild_only()
    @app_commands.describe(time='UTC, as 2026-12-15 19:00', banner='Image URL', title='Embed title')
    async def details(self, interaction: discord.Interaction, time: Optional[str] = None,
                      map: Optional[str] = None, mods: Optional[str] = None, host: Optional[str] = None,
                      banner: Optional[str] = None, title: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        changes = {k: v for k, v in (('map', map), ('mods', mods), ('host', host),
                                     ('banner', banner), ('title', title)) if v is not None}
        if time:
            try:
                changes['time'] = model.parse_when(time)
            except ValueError:
                await interaction.followup.send("Time must look like `2026-12-15 19:00` (UTC).", ephemeral=True)
                return
        await self.save_body(changes, interaction.user.id)
        await self.refresh()
        await interaction.followup.send("Updated.", ephemeral=True)

    @tasking.command(name='choose', description='Pick this tasking\'s missions, modules or DCS taskings')
    @app_commands.guild_only()
    async def choose(self, interaction: discord.Interaction,
                     what: Literal['missions', 'modules', 'taskings']):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        options = list(self.cfg().get(what) or [])[:25]
        if not options:
            await interaction.followup.send(f"No `{what}` listed in jsh_tasking.yaml.", ephemeral=True)
            return
        current = model.Tasking.from_dict((await self.state())['body'])
        await interaction.followup.send(f"Choose {what}:", ephemeral=True,
                                        view=ChooseView(self, what, options, getattr(current, what)))

    @tasking.command(name='marker', description='Change a marker (tentative / multiple roles / winglead)')
    @app_commands.guild_only()
    @app_commands.describe(value='Text or emoji, e.g. * or :hourglass: or <:name:id>')
    async def marker(self, interaction: discord.Interaction,
                     kind: Literal['tentative', 'multiple', 'winglead'], value: str):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_tasking_state SET markers = markers || %(m)s WHERE id = 1",
                               {'m': Json({kind: value.strip()[:64]})})
        await self.refresh()
        await interaction.followup.send(f"{kind} marker is now {value}.", ephemeral=True)

    async def post(self, channel) -> discord.Message:
        """Post the menu without a reset: nothing is cleared, sign-ups are kept,
        and the previous menu is deleted so only one is live."""
        async with self._lock:
            state = await self.state()
            old = self.message_channel(state)
            if old and state.get('message_id'):
                try:
                    await (await old.fetch_message(state['message_id'])).delete()
                except (discord.NotFound, discord.Forbidden):
                    pass
            async with self.apool.connection() as conn:
                # Before the first reset there is no week yet; start this one.
                await conn.execute("UPDATE jsh_tasking_state SET week = COALESCE(week, %(w)s) WHERE id=1",
                                   {'w': model.week_of(datetime.now(timezone.utc))})
            state = await self.state()
            view = await self.view(state)
            msg = await channel.send(embed=await self.embed(state), view=view,
                                     allowed_mentions=discord.AllowedMentions.none())
            async with self.apool.connection() as conn:
                await conn.execute("UPDATE jsh_tasking_state SET message_id=%(m)s, channel_id=%(c)s WHERE id=1",
                                   {'m': msg.id, 'c': channel.id})
            self.bot.add_view(view, message_id=msg.id)
        return msg

    @tasking.command(name='post', description='Spawn the tasking menu now (no reset; sign-ups kept)')
    @app_commands.guild_only()
    @app_commands.describe(here='Post in this channel instead of the tasking channel, e.g. for testing',
                           mention='Ping roles with the post (default: no)',
                           roles='Roles to ping, e.g. @Pilots @Hexe or their IDs. Default: pilot_roles from the yaml')
    async def post_cmd(self, interaction: discord.Interaction, here: bool = False, mention: bool = False,
                       roles: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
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
            msg = await self.post(channel)
            if mention:
                await self.ping(wanted, channel)
        except discord.Forbidden:
            await interaction.followup.send(f"I can't post in {channel.mention}.", ephemeral=True)
            return
        await interaction.followup.send(f"Posted: {msg.jump_url}"
                                        + (f" — pinged {model.role_mentions(wanted)}" if mention else
                                           " — no one pinged"), ephemeral=True)

    @tasking.command(name='reset', description='Run the weekly reset now (clears sign-ups and the channel)')
    @app_commands.guild_only()
    async def reset_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if await self.deny(interaction):
            return
        msg = await self.reset()
        await interaction.followup.send(f"Posted: {msg.jump_url}" if msg else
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
    Persistent: fixed custom_ids and no timeout, re-registered on start.
    Row 0 aircraft, row 1 taskings, row 2 support roles + winglead,
    row 3 status, row 4 intel links -- Discord's five rows, all used.
    """

    def __init__(self, plugin: Tasking, t: model.Tasking, intel: list[tuple[str, str]]):
        super().__init__(timeout=None)
        self.plugin = plugin
        modules = list(t.modules)[:25]
        if modules:
            aircraft = discord.ui.Select(custom_id=CID + 'aircraft', placeholder='Aircraft (one or more)',
                                         min_values=0, max_values=len(modules), row=0,
                                         options=[discord.SelectOption(label=m[:100], value=m[:100])
                                                  for m in modules])
            aircraft.callback = lambda i: plugin.signup(i, 'aircraft', aircraft.values)
            self.add_item(aircraft)
        if t.taskings:
            task = discord.ui.Select(custom_id=CID + 'taskings', placeholder='Taskings (SEAD / DEAD / CAP / LOGI…)',
                                     min_values=0, max_values=min(25, len(t.taskings)), row=1,
                                     options=[discord.SelectOption(label=x[:100], value=x[:100])
                                              for x in t.taskings[:25]])
            task.callback = lambda i: plugin.signup(i, 'taskings', task.values)
            self.add_item(task)
        for n, role in enumerate(model.SUPPORT_ROLES):
            button = discord.ui.Button(custom_id=f"{CID}support{n}", label=role,
                                       style=discord.ButtonStyle.success, row=2)
            button.callback = (lambda r: (lambda i: plugin.signup(i, 'support', r)))(role)
            self.add_item(button)
        lead = discord.ui.Button(custom_id=CID + 'winglead', label='Winglead',
                                 style=discord.ButtonStyle.primary, row=2)
        lead.callback = plugin.winglead_picker
        self.add_item(lead)
        for key, label, style in (('tentative', 'Tentative', discord.ButtonStyle.secondary),
                                  ('declined', 'Declined', discord.ButtonStyle.secondary),
                                  ('withdraw', 'Withdraw', discord.ButtonStyle.danger)):
            button = discord.ui.Button(custom_id=CID + key, label=label, style=style, row=3)
            button.callback = (lambda k: (lambda i: plugin.signup(i, k)))(key)
            self.add_item(button)
        for name, url in intel[:5]:
            self.add_item(discord.ui.Button(label=name[:80], url=url, row=4))


class WingleadView(discord.ui.View):
    def __init__(self, plugin: Tasking, mine: list[str], leading: list[str]):
        super().__init__(timeout=300)
        select = discord.ui.Select(placeholder='Taskings you lead (none = step down)', min_values=0,
                                   max_values=len(mine),
                                   options=[discord.SelectOption(label=t[:100], value=t[:100],
                                                                 default=t in leading) for t in mine])
        select.callback = lambda i: plugin.signup(i, 'winglead', select.values)
        self.add_item(select)


class ChooseView(discord.ui.View):
    def __init__(self, plugin: Tasking, what: str, options: list[str], current: list[str]):
        super().__init__(timeout=300)
        select = discord.ui.Select(placeholder=f'Pick {what}', min_values=0, max_values=len(options),
                                   options=[discord.SelectOption(label=o[:100], value=o[:100],
                                                                 default=o in current) for o in options])

        async def chosen(interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            # Keep the config's order, not the click order.
            picked = [o for o in options if o in select.values]
            await plugin.save_body({what: picked}, interaction.user.id)
            await plugin.refresh()
            await interaction.followup.send(f"{what.capitalize()}: {', '.join(picked) or 'none'}.",
                                            ephemeral=True)
        select.callback = chosen
        self.add_item(select)


class BriefingModal(discord.ui.Modal, title='Edit briefing'):
    def __init__(self, plugin: Tasking, t: model.Tasking):
        super().__init__()
        self.plugin = plugin
        self.fields_ = {}
        for key, label, style, limit in (('title', 'Title', discord.TextStyle.short, 256),
                                         ('subtitle', 'Subtitle (e.g. Fulda Gap, 1972)', discord.TextStyle.short, 256),
                                         ('situation', 'Situation', discord.TextStyle.paragraph, 4000),
                                         ('objectives', 'Main objective(s)', discord.TextStyle.paragraph, 4000),
                                         ('notes', 'Notes', discord.TextStyle.paragraph, 4000)):
            item = discord.ui.TextInput(label=label, style=style, max_length=limit, required=key == 'title',
                                        default=(getattr(t, key) or '')[:limit])
            self.fields_[key] = item
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.plugin.save_body({k: v.value for k, v in self.fields_.items()}, interaction.user.id)
        await self.plugin.refresh()
        await interaction.followup.send("Briefing updated; it carries over to next week.", ephemeral=True)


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
