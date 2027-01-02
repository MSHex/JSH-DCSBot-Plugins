import asyncio
import discord

from core import Plugin, Group, utils, DEFAULT_TAG
from datetime import datetime, timedelta, timezone
from discord import app_commands
from discord.ext import tasks
from psycopg.rows import dict_row
from services.bot import DCSServerBot
from typing import Optional

from . import logic

CID = 'jsh_commend:'         # custom_id prefix; must never change, the buttons are persistent
ADMIN_ROLES = ['DCS Admin', 'Admin']


def utcnow() -> datetime:
    """Naive UTC, as every TIMESTAMP column here is stored."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Commendations(Plugin):
    """
    /commend suggests a pilot for a commendation. The generals vote on it with
    Yay / Nay buttons; the nominator cannot vote. A unanimous vote is a strike,
    and `strikes` of them within `window_days` of the first are reported to the
    generals' channel. A run that runs out starts again.
    """

    def __init__(self, bot: DCSServerBot, eventlistener=None):
        super().__init__(bot, eventlistener)
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------- config
    def cfg(self) -> dict:
        return self.locals.get(DEFAULT_TAG, {}) or {}

    def voter_roles(self) -> list[str]:
        return [str(r) for r in (self.cfg().get('voter_roles') or [])]

    def guild(self) -> Optional[discord.Guild]:
        return self.bot.guilds[0] if self.bot.guilds else None

    @staticmethod
    def _has_role(member: discord.Member, roles: list[str]) -> bool:
        for role in member.roles:
            if role.name in roles or str(role.id) in roles:
                return True
        return False

    def eligible(self, nominee: int, nominator: int) -> set[int]:
        """Every member holding a voter role, less the nominator and the nominee."""
        guild, roles = self.guild(), self.voter_roles()
        if not guild or not roles:
            return set()
        return {m.id for m in guild.members
                if not m.bot and m.id not in (nominee, nominator) and self._has_role(m, roles)}

    def voter_mentions(self) -> tuple[str, list[discord.Role]]:
        guild = self.guild()
        found = [r for r in (guild.roles if guild else [])
                 if r.name in self.voter_roles() or str(r.id) in self.voter_roles()]
        return ' '.join(r.mention for r in found), found

    # ------------------------------------------------------------- lifecycle
    async def cog_load(self) -> None:
        await super().cog_load()
        if not (self.node.master and self.cfg().get('enabled', True)):
            return
        async with self.apool.connection() as conn:
            cursor = await conn.execute(
                "SELECT id, message_id FROM jsh_commend_nominations WHERE status = 'open'")
            for nid, message_id in await cursor.fetchall():
                if message_id:
                    self.bot.add_view(VoteView(self, nid), message_id=message_id)
        utils.safe_start(self.closer)

    async def cog_unload(self) -> None:
        await utils.safe_cancel(self.closer)
        await super().cog_unload()

    @tasks.loop(minutes=10)
    async def closer(self):
        """Close nominations whose voting time is up."""
        try:
            async with self.apool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT id FROM jsh_commend_nominations WHERE status = 'open' AND closes_at <= %s",
                    (utcnow(),))
                due = [r[0] for r in await cursor.fetchall()]
            for nid in due:
                await self.evaluate(nid, closed=True)
        except Exception:
            self.log.exception("Commendations: could not close due nominations")

    @closer.before_loop
    async def before_closer(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ data
    async def nomination(self, nid: int) -> Optional[dict]:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("SELECT * FROM jsh_commend_nominations WHERE id = %s", (nid,))
                return await cursor.fetchone()

    async def votes(self, nid: int) -> dict[int, bool]:
        async with self.apool.connection() as conn:
            cursor = await conn.execute(
                "SELECT voter, yay FROM jsh_commend_votes WHERE nomination_id = %s", (nid,))
            return {int(v): bool(y) for v, y in await cursor.fetchall()}

    async def run(self, nominee: int) -> Optional[dict]:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("SELECT * FROM jsh_commend_runs WHERE nominee = %s", (nominee,))
                return await cursor.fetchone()

    # ------------------------------------------------------------ the vote
    def member_name(self, uid: int) -> str:
        guild = self.guild()
        m = guild.get_member(uid) if guild else None
        return m.display_name if m else f"<@{uid}>"

    async def embed(self, nom: dict, votes: dict[int, bool], eligible: set[int]) -> discord.Embed:
        status = nom['status']
        colour = {logic.OPEN: discord.Color.blurple(), logic.PASSED: discord.Color.green(),
                  logic.REJECTED: discord.Color.red()}.get(status, discord.Color.dark_grey())
        e = discord.Embed(title=f"🎖️ Commendation #{nom['id']}: {self.member_name(nom['nominee'])}",
                          description=f"<@{nom['nominee']}>\n\n*{nom['reason']}*", color=colour)
        e.add_field(name='Suggested by', value=f"<@{nom['nominator']}> (cannot vote)", inline=True)
        yay = [v for v, y in votes.items() if y]
        nay = [v for v, y in votes.items() if not y]
        waiting = [v for v in eligible if v not in votes]
        e.add_field(name='Votes', value=f"✅ {len(yay)}  ❌ {len(nay)}"
                    + (f"  ⏳ {len(waiting)} to vote" if status == logic.OPEN else ''), inline=True)
        if status == logic.OPEN:
            e.add_field(name='Closes', value=f"<t:{int(nom['closes_at'].replace(tzinfo=timezone.utc).timestamp())}:R>",
                        inline=True)
            e.set_footer(text="Must be unanimous. One nay rejects it.")
        else:
            text = {logic.PASSED: f"✅ Passed — strike {nom.get('strike') or '?'} of {self.cfg().get('strikes', 3)}",
                    logic.REJECTED: "❌ Rejected", logic.EXPIRED: "⌛ Expired — not enough votes in time",
                    'withdrawn': "Withdrawn"}.get(status, status)
            e.add_field(name='Result', value=text, inline=False)
        return e

    async def refresh_message(self, nom: dict, votes: dict[int, bool], eligible: set[int]) -> None:
        channel = self.bot.get_channel(nom['channel_id']) if nom.get('channel_id') else None
        if not channel or not nom.get('message_id'):
            return
        try:
            message = await channel.fetch_message(nom['message_id'])
            view = VoteView(self, nom['id'], disabled=nom['status'] != logic.OPEN)
            await message.edit(embed=await self.embed(nom, votes, eligible), view=view)
        except discord.HTTPException as ex:
            self.log.warning(f"Commendations: could not update the vote on #{nom['id']}: {ex}")

    async def vote(self, interaction: discord.Interaction, nid: int, yay: bool) -> None:
        await interaction.response.defer(ephemeral=True)
        nom = await self.nomination(nid)
        if not nom or nom['status'] != logic.OPEN:
            await interaction.followup.send("This vote is closed.", ephemeral=True)
            return
        member = interaction.user
        if member.id == nom['nominator']:
            await interaction.followup.send("You suggested this commendation, so you cannot vote on it.",
                                            ephemeral=True)
            return
        if member.id == nom['nominee']:
            await interaction.followup.send("You cannot vote on your own commendation.", ephemeral=True)
            return
        if not isinstance(member, discord.Member) or not self._has_role(member, self.voter_roles()):
            await interaction.followup.send("Only the generals vote on commendations.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            await conn.execute("""
                INSERT INTO jsh_commend_votes (nomination_id, voter, yay) VALUES (%s, %s, %s)
                ON CONFLICT (nomination_id, voter) DO UPDATE SET yay = excluded.yay,
                    voted_at = NOW() AT TIME ZONE 'utc'
            """, (nid, member.id, yay))
        await interaction.followup.send(f"Voted {'✅ yay' if yay else '❌ nay'} on #{nid}.", ephemeral=True)
        await self.evaluate(nid, closed=False)

    async def evaluate(self, nid: int, closed: bool) -> str:
        """Recount a nomination and settle it if the vote is decided."""
        async with self._lock:
            nom = await self.nomination(nid)
            if not nom or nom['status'] != logic.OPEN:
                return nom['status'] if nom else 'missing'
            cfg = self.cfg()
            votes = await self.votes(nid)
            eligible = self.eligible(nom['nominee'], nom['nominator'])
            result = logic.outcome(votes, eligible, closed=closed,
                                   min_votes=int(cfg.get('min_votes', 2)),
                                   require_all=bool(cfg.get('require_all', False)))
            if result == logic.OPEN:
                await self.refresh_message(nom, votes, eligible)
                return result
            strike = None
            if result == logic.PASSED:
                strike = await self.add_strike(nom)
            async with self.apool.connection() as conn:
                await conn.execute("""
                    UPDATE jsh_commend_nominations SET status = %s, closed_at = %s, strike = %s WHERE id = %s
                """, (result, utcnow(), strike.count if strike else None, nid))
            nom.update(status=result, strike=strike.count if strike else None)
            await self.refresh_message(nom, votes, eligible)
        await self.announce(nom, result, strike)
        return result

    async def add_strike(self, nom: dict) -> logic.Strike:
        cfg = self.cfg()
        run = await self.run(nom['nominee'])
        strike = logic.add_strike(run['started_at'] if run else None, run['strikes'] if run else 0, utcnow(),
                                  int(cfg.get('window_days', 30)), int(cfg.get('strikes', 3)))
        async with self.apool.connection() as conn:
            if strike.complete:
                await conn.execute("DELETE FROM jsh_commend_runs WHERE nominee = %s", (nom['nominee'],))
            else:
                await conn.execute("""
                    INSERT INTO jsh_commend_runs (nominee, started_at, strikes) VALUES (%s, %s, %s)
                    ON CONFLICT (nominee) DO UPDATE SET started_at = excluded.started_at, strikes = excluded.strikes
                """, (nom['nominee'], strike.started_at, strike.count))
        return strike

    async def announce(self, nom: dict, result: str, strike: Optional[logic.Strike]) -> None:
        cfg = self.cfg()
        channel = self.bot.get_channel(int(cfg['vote_channel'])) if cfg.get('vote_channel') else None
        who = f"<@{nom['nominee']}>"
        if result == logic.PASSED and strike:
            total = int(cfg.get('strikes', 3))
            if strike.complete:
                await self.report(nom, strike)
            elif channel:
                until = logic.window_ends(strike.started_at, int(cfg.get('window_days', 30)))
                note = " (their previous run had lapsed, so this starts a new one)" if strike.reset else ""
                await channel.send(
                    f"✅ Commendation #{nom['id']} for {who} passed: **strike {strike.count} of {total}**{note}. "
                    f"{total - strike.count} more by <t:{int(until.replace(tzinfo=timezone.utc).timestamp())}:D>.",
                    allowed_mentions=discord.AllowedMentions.none())
        elif channel and result in (logic.REJECTED, logic.EXPIRED):
            await channel.send(f"Commendation #{nom['id']} for {who}: "
                               f"{'rejected' if result == logic.REJECTED else 'expired without enough votes'}.",
                               allowed_mentions=discord.AllowedMentions.none())

    async def report(self, nom: dict, strike: logic.Strike) -> None:
        """The last strike: tell the generals the pilot has earned the commendation."""
        cfg = self.cfg()
        cid = cfg.get('notify_channel') or cfg.get('vote_channel')
        channel = self.bot.get_channel(int(cid)) if cid else None
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT id, nominator, reason, closed_at FROM jsh_commend_nominations
                    WHERE nominee = %s AND status = 'passed' AND closed_at >= %s ORDER BY closed_at
                """, (nom['nominee'], strike.started_at - timedelta(seconds=1)))
                passed = (await cursor.fetchall())[-int(cfg.get('strikes', 3)):]
        lines = [f"{i}. <t:{int(p['closed_at'].replace(tzinfo=timezone.utc).timestamp())}:d> — "
                 f"*{p['reason']}* (suggested by <@{p['nominator']}>)" for i, p in enumerate(passed, 1)]
        mention, roles = self.voter_mentions()
        text = (f"{mention if cfg.get('ping_voters', True) else ''}\n🎖️ **<@{nom['nominee']}> should receive "
                f"a commendation.** They were voted in {strike.count} times within "
                f"{cfg.get('window_days', 30)} days:\n" + "\n".join(lines))
        self.log.info(f"Commendations: {nom['nominee']} completed {strike.count} strikes")
        if channel:
            await channel.send(text.strip(), allowed_mentions=discord.AllowedMentions(
                roles=roles if cfg.get('ping_voters', True) else False, users=False, everyone=False))
        else:
            self.log.warning("Commendations: notify_channel / vote_channel not found; the report was not posted")

    # -------------------------------------------------------------- commands
    commend = Group(name="commend", description="Suggest and vote on commendations")

    @commend.command(name='pilot', description='Suggest a pilot for a commendation')
    @app_commands.guild_only()
    @app_commands.describe(pilot='The pilot to commend', reason='What they did, in a sentence or two')
    async def commend_pilot(self, interaction: discord.Interaction, pilot: discord.Member,
                            reason: app_commands.Range[str, 10, 500]):
        await interaction.response.defer(ephemeral=True)
        cfg = self.cfg()
        if not cfg.get('enabled', True):
            await interaction.followup.send("Commendations are switched off.", ephemeral=True)
            return
        nominators = [str(r) for r in (cfg.get('nominator_roles') or [])]
        if nominators and not self._has_role(interaction.user, nominators):
            await interaction.followup.send("You don't have a role that may suggest commendations.",
                                            ephemeral=True)
            return
        if pilot.id == interaction.user.id or pilot.bot:
            await interaction.followup.send("Pick another pilot.", ephemeral=True)
            return
        channel = self.bot.get_channel(int(cfg['vote_channel'])) if cfg.get('vote_channel') else None
        if not channel:
            await interaction.followup.send("`vote_channel` is not set in jsh_commendations.yaml.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            cursor = await conn.execute(
                "SELECT id FROM jsh_commend_nominations WHERE nominee = %s AND status = 'open'", (pilot.id,))
            if await cursor.fetchone():
                await interaction.followup.send(
                    f"{pilot.display_name} already has a commendation being voted on. Wait for it to close.",
                    ephemeral=True)
                return
            cursor = await conn.execute("""
                INSERT INTO jsh_commend_nominations (nominee, nominator, reason, closes_at)
                VALUES (%s, %s, %s, %s) RETURNING id
            """, (pilot.id, interaction.user.id, reason.strip(),
                  utcnow() + timedelta(hours=float(cfg.get('vote_hours', 72)))))
            nid = (await cursor.fetchone())[0]
        nom = await self.nomination(nid)
        eligible = self.eligible(pilot.id, interaction.user.id)
        mention, roles = self.voter_mentions()
        ping = cfg.get('ping_voters', True)
        message = await channel.send(
            content=(mention or None) if ping else None,
            embed=await self.embed(nom, {}, eligible), view=VoteView(self, nid),
            allowed_mentions=discord.AllowedMentions(roles=roles if ping else False, users=False, everyone=False))
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_commend_nominations SET channel_id = %s, message_id = %s WHERE id = %s",
                               (channel.id, message.id, nid))
        self.bot.add_view(VoteView(self, nid), message_id=message.id)
        await interaction.followup.send(
            f"Suggested. The generals vote on it here: {message.jump_url}", ephemeral=True)
        if not eligible:
            self.log.warning("Commendations: no member holds a voter_roles role; nothing can pass")

    @commend.command(name='status', description="A pilot's commendation strikes")
    @app_commands.guild_only()
    async def commend_status(self, interaction: discord.Interaction, pilot: discord.Member):
        await interaction.response.defer(ephemeral=True)
        cfg = self.cfg()
        total, days = int(cfg.get('strikes', 3)), int(cfg.get('window_days', 30))
        run = await self.run(pilot.id)
        if run and logic.lapsed(run['started_at'], utcnow(), days):
            async with self.apool.connection() as conn:
                await conn.execute("DELETE FROM jsh_commend_runs WHERE nominee = %s", (pilot.id,))
            run = None
        if run:
            until = logic.window_ends(run['started_at'], days).replace(tzinfo=timezone.utc)
            text = (f"**{pilot.display_name}**: strike {run['strikes']} of {total}. "
                    f"{total - run['strikes']} more needed by <t:{int(until.timestamp())}:D> "
                    f"(<t:{int(until.timestamp())}:R>), or the count starts again.")
        else:
            text = f"**{pilot.display_name}**: no strikes in a current run (0 of {total})."
        async with self.apool.connection() as conn:
            cursor = await conn.execute("""
                SELECT id, channel_id, message_id FROM jsh_commend_nominations
                WHERE nominee = %s AND status = 'open'
            """, (pilot.id,))
            row = await cursor.fetchone()
        if row and row[2]:
            guild = interaction.guild.id if interaction.guild else 0
            text += f"\nBeing voted on now: https://discord.com/channels/{guild}/{row[1]}/{row[2]}"
        await interaction.followup.send(text, ephemeral=True)

    @commend.command(name='withdraw', description='Withdraw an open commendation (its nominator or an admin)')
    @app_commands.guild_only()
    async def commend_withdraw(self, interaction: discord.Interaction, number: int):
        await interaction.response.defer(ephemeral=True)
        nom = await self.nomination(number)
        if not nom or nom['status'] != logic.OPEN:
            await interaction.followup.send(f"No open commendation #{number}.", ephemeral=True)
            return
        is_admin = isinstance(interaction.user, discord.Member) and self._has_role(interaction.user, ADMIN_ROLES)
        if interaction.user.id != nom['nominator'] and not is_admin:
            await interaction.followup.send("Only its nominator or an admin can withdraw it.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_commend_nominations SET status = 'withdrawn', closed_at = %s WHERE id = %s",
                               (utcnow(), number))
        nom['status'] = 'withdrawn'
        await self.refresh_message(nom, await self.votes(number), set())
        await interaction.followup.send(f"Commendation #{number} withdrawn.", ephemeral=True)


class VoteView(discord.ui.View):
    """Yay / Nay. Persistent: fixed custom_ids and no timeout, re-registered on load."""

    def __init__(self, plugin: Commendations, nid: int, disabled: bool = False):
        super().__init__(timeout=None)
        for yay, label, style in ((True, 'Yay', discord.ButtonStyle.success),
                                  (False, 'Nay', discord.ButtonStyle.danger)):
            button = discord.ui.Button(custom_id=f"{CID}{nid}:{'y' if yay else 'n'}", label=label,
                                       style=style, disabled=disabled)
            button.callback = self._callback(plugin, nid, yay)
            self.add_item(button)

    @staticmethod
    def _callback(plugin: Commendations, nid: int, yay: bool):
        async def callback(interaction: discord.Interaction):
            await plugin.vote(interaction, nid, yay)
        return callback


async def setup(bot: DCSServerBot):
    await bot.add_cog(Commendations(bot))
