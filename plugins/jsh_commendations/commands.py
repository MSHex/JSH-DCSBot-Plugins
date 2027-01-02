import asyncio
import discord

from core import Plugin, Group, utils, DEFAULT_TAG
from datetime import date, datetime, timedelta, timezone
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


def stamp(dt: datetime, style: str = 'R') -> str:
    return f"<t:{int(dt.replace(tzinfo=timezone.utc).timestamp())}:{style}>"


def day_text(d: date) -> str:
    return f"{logic.event_day(d) or d.strftime('%A')}, {d.strftime('%d %b %Y')}"


class Commendations(Plugin):
    """
    Senior and General Officers suggest a pilot for a commendation through a
    form. General Officers vote Yay / Nay / Abstain in the generals' chat; an
    O-10 or O-11 can veto. A passed vote lists the medals open to the pilot
    (each medal needs the one before it) and an O-10 / O-11 picks one.
    """

    def __init__(self, bot: DCSServerBot, eventlistener=None):
        super().__init__(bot, eventlistener)
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------- config
    def cfg(self) -> dict:
        return self.locals.get(DEFAULT_TAG, {}) or {}

    def roles(self, key: str, default: list[str]) -> list[str]:
        value = self.cfg().get(key)
        return [str(r) for r in (default if value is None else value)]

    def voter_roles(self) -> list[str]:
        return self.roles('voter_roles', ['General Officers'])

    def nominator_roles(self) -> list[str]:
        return self.roles('nominator_roles', ['Senior Officers', 'General Officers'])

    def veto_roles(self) -> list[str]:
        return self.roles('veto_roles', ['General (O-10)', 'General of the Air Force (O-11)'])

    def medal_roles(self) -> list[str]:
        return self.roles('medal_roles', self.veto_roles())

    def ladder(self) -> list[str]:
        return [str(m) for m in (self.cfg().get('medal_ladder') or logic.DEFAULT_LADDER)]

    def medal_credits(self) -> dict[str, int]:
        """
        AwardAutomation's manual_rewards, the credits each medal pays when
        granted by hand, so the post can show them. Empty without it.
        """
        cog = self.bot.cogs.get('AwardAutomation')
        try:
            return cog.manual_rewards() if cog and hasattr(cog, 'manual_rewards') else {}
        except Exception:
            return {}

    def award_label(self, medal: str) -> str:
        credits = self.medal_credits().get(medal.strip().lower())
        return f"{medal} ({credits:,} credits)" if credits else medal

    def guild(self) -> Optional[discord.Guild]:
        return self.bot.guilds[0] if self.bot.guilds else None

    @staticmethod
    def has_role(member, roles: list[str]) -> bool:
        return isinstance(member, discord.Member) and any(
            r.name in roles or str(r.id) in roles for r in member.roles)

    def eligible(self, nominee: int) -> set[int]:
        """Every General Officer, less the nominee."""
        guild, roles = self.guild(), self.voter_roles()
        if not guild:
            return set()
        return {m.id for m in guild.members if not m.bot and m.id != nominee and self.has_role(m, roles)}

    def voter_mentions(self) -> tuple[str, list[discord.Role]]:
        guild, wanted = self.guild(), self.voter_roles()
        found = [r for r in (guild.roles if guild else []) if r.name in wanted or str(r.id) in wanted]
        return ' '.join(r.mention for r in found), found

    def channel(self, key: str):
        cid = self.cfg().get(key) or (self.cfg().get('vote_channel') if key == 'notify_channel' else None)
        return self.bot.get_channel(int(cid)) if cid else None

    # ------------------------------------------------------------- lifecycle
    async def cog_load(self) -> None:
        await super().cog_load()
        if not (self.node.master and self.cfg().get('enabled', True)):
            return
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT * FROM jsh_commend_nominations
                    WHERE message_id IS NOT NULL AND (status = 'open' OR (medal_due AND medal IS NULL))
                """)
                for nom in await cursor.fetchall():
                    view = VoteView(self, nom['id']) if nom['status'] == logic.OPEN else \
                        MedalView(self, nom['id'], self.ladder())
                    self.bot.add_view(view, message_id=nom['message_id'])
        await self.check_ladder()
        utils.safe_start(self.closer)

    async def check_ladder(self) -> None:
        """
        Every ladder medal must be a Logbook award by exactly that name, or
        held medals never count, grant_award fails, and AwardAutomation's
        manual_rewards (keyed by the same names) pays nothing. Say so at load.
        """
        try:
            async with self.apool.connection() as conn:
                cursor = await conn.execute("SELECT to_regclass('logbook_awards') IS NOT NULL")
                if not (await cursor.fetchone())[0]:
                    return
                cursor = await conn.execute("SELECT LOWER(name) FROM logbook_awards")
                names = {r[0] for r in await cursor.fetchall()}
        except Exception:
            return
        rewards = self.medal_credits()
        for medal in self.ladder():
            if medal.lower() not in names:
                self.log.warning(f"Commendations: medal_ladder has {medal!r}, but the Logbook has no award "
                                 f"by that name. Fix the spelling in one or the other.")
            elif self.bot.cogs.get('AwardAutomation') and medal.lower() not in rewards:
                self.log.warning(f"Commendations: {medal!r} is not in AwardAutomation's manual_rewards, "
                                 f"so granting it pays no credits.")

    async def cog_unload(self) -> None:
        await utils.safe_cancel(self.closer)
        await super().cog_unload()

    @tasks.loop(minutes=10)
    async def closer(self):
        """Close votes whose time is up."""
        try:
            async with self.apool.connection() as conn:
                cursor = await conn.execute(
                    "SELECT id FROM jsh_commend_nominations WHERE status = 'open' AND closes_at <= %s",
                    (utcnow(),))
                due = [r[0] for r in await cursor.fetchall()]
            for nid in due:
                await self.evaluate(nid, closed=True)
        except Exception:
            self.log.exception("Commendations: could not close due votes")

    @closer.before_loop
    async def before_closer(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ data
    async def nomination(self, nid: int) -> Optional[dict]:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("SELECT * FROM jsh_commend_nominations WHERE id = %s", (nid,))
                return await cursor.fetchone()

    async def votes(self, nid: int) -> dict[int, str]:
        async with self.apool.connection() as conn:
            cursor = await conn.execute(
                "SELECT voter, vote FROM jsh_commend_votes WHERE nomination_id = %s", (nid,))
            return {int(v): str(x) for v, x in await cursor.fetchall()}

    async def previous(self, nominee: int, before: Optional[int] = None, limit: int = 25) -> list[dict]:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT id, reason, event_date, status, medal, created_at FROM jsh_commend_nominations
                    WHERE nominee = %s AND (%s::INT IS NULL OR id < %s) AND status <> 'withdrawn'
                    ORDER BY id DESC LIMIT %s
                """, (nominee, before, before, limit))
                return await cursor.fetchall()

    async def current_run(self, nominee: int) -> Optional[dict]:
        """The pilot's run of strikes, or None if there is none or it lapsed."""
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("SELECT * FROM jsh_commend_runs WHERE nominee = %s", (nominee,))
                run = await cursor.fetchone()
        if run and logic.lapsed(run['started_at'], utcnow(), int(self.cfg().get('window_days', 30))):
            return None
        return run

    async def ucid(self, discord_id: Optional[int]) -> Optional[str]:
        if not discord_id:
            return None
        async with self.apool.connection() as conn:
            cursor = await conn.execute("""
                SELECT ucid FROM players WHERE discord_id = %s AND discord_id > 0
                ORDER BY last_seen DESC NULLS LAST LIMIT 1
            """, (discord_id,))
            row = await cursor.fetchone()
        return row[0] if row else None

    async def held(self, nominee: int) -> list[str]:
        """Ladder medals the pilot has: in the Logbook, or picked for them here."""
        held: set[str] = set()
        async with self.apool.connection() as conn:
            cursor = await conn.execute(
                "SELECT medal FROM jsh_commend_nominations WHERE nominee = %s AND medal IS NOT NULL", (nominee,))
            held |= {r[0] for r in await cursor.fetchall()}
            cursor = await conn.execute("SELECT to_regclass('logbook_pilot_awards') IS NOT NULL")
            if (await cursor.fetchone())[0]:
                cursor = await conn.execute("""
                    SELECT DISTINCT a.name FROM logbook_pilot_awards pa
                    JOIN logbook_awards a ON a.id = pa.award_id
                    JOIN players p ON p.ucid = pa.player_ucid
                    WHERE p.discord_id = %s AND p.discord_id > 0
                """, (nominee,))
                held |= {r[0] for r in await cursor.fetchall()}
        order = {m.lower(): m for m in self.ladder()}
        mine = {h.lower() for h in held if h}
        return [m for k, m in order.items() if k in mine]

    # --------------------------------------------------------------- the post
    def name(self, uid: int) -> str:
        guild = self.guild()
        m = guild.get_member(uid) if guild else None
        return m.display_name if m else f"<@{uid}>"

    async def embed(self, nom: dict) -> discord.Embed:
        cfg, status = self.cfg(), nom['status']
        votes = await self.votes(nom['id'])
        eligible = self.eligible(nom['nominee'])
        held = await self.held(nom['nominee'])
        colour = {logic.OPEN: discord.Color.blurple(), logic.PASSED: discord.Color.green()}.get(
            status, discord.Color.red() if status in (logic.REJECTED, logic.VETOED) else discord.Color.dark_grey())
        e = discord.Embed(title=f"🎖️ Commendation #{nom['id']} — {self.name(nom['nominee'])}", color=colour)
        e.add_field(name='Pilot', value=f"<@{nom['nominee']}>", inline=True)
        e.add_field(name='Event', value=day_text(nom['event_date']), inline=True)
        guild = self.guild()
        nominator = guild.get_member(nom['nominator']) if guild else None
        role = 'General Officer — counts as a yay' if self.has_role(nominator, self.voter_roles()) \
            else 'Senior Officer — no vote'
        e.add_field(name='Suggested by', value=f"<@{nom['nominator']}>\n{role}", inline=True)
        e.add_field(name='Why', value=nom['reason'][:1024], inline=False)

        prev = await self.previous(nom['nominee'], before=nom['id'], limit=5)
        lines = [f"#{p['id']} · {p['event_date'].strftime('%d %b %y')} · "
                 + (f"**{p['medal']}**" if p['medal'] else p['status']) for p in prev]
        e.add_field(name='Previous commendations', value='\n'.join(lines) or 'None', inline=True)
        e.add_field(name='Medals held', value=', '.join(held) or 'None', inline=True)
        e.add_field(name='Available awards', value='\n'.join(
            self.award_label(m) for m in logic.available(self.ladder(), held)), inline=True)

        total, days = int(cfg.get('strikes', 3)), int(cfg.get('window_days', 30))
        if total > 1 and status == logic.OPEN:
            run = await self.current_run(nom['nominee'])
            e.add_field(name='Strikes', value=(
                f"{run['strikes']} of {total} so far — the rest by "
                f"{stamp(logic.window_ends(run['started_at'], days), 'D')}" if run else
                f"0 of {total} — a pass starts a {days}-day window"), inline=True)
        t = logic.tally({v: x for v, x in votes.items() if v in eligible})
        waiting = len([v for v in eligible if v not in votes])
        e.add_field(name='Votes', value=f"✅ {t[logic.YAY]}  ❌ {t[logic.NAY]}  ➖ {t[logic.ABSTAIN]}"
                    + (f"  ⏳ {waiting} to vote" if status == logic.OPEN else ''), inline=True)
        if status == logic.OPEN:
            e.add_field(name='Closes', value=stamp(nom['closes_at']), inline=True)
            e.set_footer(text=f"General Officers vote. More yays than nays passes (at least "
                              f"{cfg.get('min_votes', 2)}). O-10 and O-11 can veto.")
        else:
            total = int(cfg.get('strikes', 3))
            text = {
                logic.PASSED: "✅ Passed" + (f" — strike {nom.get('strike')} of {total}" if total > 1 else ''),
                logic.REJECTED: "❌ Rejected", logic.EXPIRED: "⌛ Expired — no votes in time",
                logic.VETOED: f"⛔ Vetoed by <@{nom.get('vetoed_by')}>", 'withdrawn': "Withdrawn",
            }.get(status, status)
            if nom.get('medal'):
                text += f"\n🎖️ **{nom['medal']}** — picked by <@{nom['medal_by']}>"
            elif nom.get('medal_due'):
                text += "\nAn O-10 / O-11 picks the medal below."
            e.add_field(name='Result', value=text, inline=False)
        return e

    async def refresh(self, nom: dict) -> None:
        channel = self.bot.get_channel(nom['channel_id']) if nom.get('channel_id') else None
        if not channel or not nom.get('message_id'):
            return
        if nom['status'] == logic.OPEN:
            view = VoteView(self, nom['id'])
        elif nom.get('medal_due') and not nom.get('medal'):
            held = await self.held(nom['nominee'])
            view = MedalView(self, nom['id'], logic.available(self.ladder(), held))
        else:
            view = None
        try:
            message = await channel.fetch_message(nom['message_id'])
            await message.edit(embed=await self.embed(nom), view=view)
            if view:
                self.bot.add_view(view, message_id=message.id)
        except discord.HTTPException as ex:
            self.log.warning(f"Commendations: could not update #{nom['id']}: {ex}")

    # -------------------------------------------------------------- voting
    async def vote(self, interaction: discord.Interaction, nid: int, choice: str) -> None:
        await interaction.response.defer(ephemeral=True)
        nom = await self.nomination(nid)
        member = interaction.user
        if not nom or nom['status'] != logic.OPEN:
            await interaction.followup.send("This vote is closed.", ephemeral=True)
            return
        if member.id == nom['nominee']:
            await interaction.followup.send("You cannot vote on your own commendation.", ephemeral=True)
            return
        if choice == 'veto':
            if not self.has_role(member, self.veto_roles()):
                await interaction.followup.send("Only an O-10 or O-11 can veto.", ephemeral=True)
                return
            async with self.apool.connection() as conn:
                await conn.execute("UPDATE jsh_commend_nominations SET vetoed_by = %s WHERE id = %s",
                                   (member.id, nid))
            await interaction.followup.send(f"Commendation #{nid} vetoed.", ephemeral=True)
            await self.evaluate(nid, closed=True)
            return
        if not self.has_role(member, self.voter_roles()):
            await interaction.followup.send("Only General Officers vote on commendations.", ephemeral=True)
            return
        if member.id == nom['nominator']:
            await interaction.followup.send("You suggested it, so it already counts as your yay.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            await conn.execute("""
                INSERT INTO jsh_commend_votes (nomination_id, voter, vote) VALUES (%s, %s, %s)
                ON CONFLICT (nomination_id, voter) DO UPDATE SET vote = excluded.vote,
                    voted_at = NOW() AT TIME ZONE 'utc'
            """, (nid, member.id, choice))
        label = {logic.YAY: '✅ yay', logic.NAY: '❌ nay', logic.ABSTAIN: '➖ abstain'}[choice]
        await interaction.followup.send(f"Voted {label} on #{nid}. You can change it while the vote is open.",
                                        ephemeral=True)
        await self.evaluate(nid, closed=False)

    async def evaluate(self, nid: int, closed: bool) -> str:
        """Recount a vote and settle it if it is decided."""
        async with self._lock:
            nom = await self.nomination(nid)
            if not nom or nom['status'] != logic.OPEN:
                return nom['status'] if nom else 'missing'
            cfg = self.cfg()
            result = logic.outcome(await self.votes(nid), self.eligible(nom['nominee']), closed=closed,
                                   vetoed=bool(nom.get('vetoed_by')), min_votes=int(cfg.get('min_votes', 2)))
            if result == logic.OPEN:
                await self.refresh(nom)
                return result
            strike = await self.add_strike(nom) if result == logic.PASSED else None
            due = bool(strike and strike.complete)
            async with self.apool.connection() as conn:
                await conn.execute("""
                    UPDATE jsh_commend_nominations SET status = %s, closed_at = %s, strike = %s, medal_due = %s
                    WHERE id = %s
                """, (result, utcnow(), strike.count if strike else None, due, nid))
            nom.update(status=result, strike=strike.count if strike else None, medal_due=due)
            await self.refresh(nom)
        await self.announce(nom, result, strike)
        return result

    async def add_strike(self, nom: dict) -> logic.Strike:
        cfg = self.cfg()
        total, days = int(cfg.get('strikes', 3)), int(cfg.get('window_days', 30))
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("SELECT * FROM jsh_commend_runs WHERE nominee = %s", (nom['nominee'],))
                run = await cursor.fetchone()
            strike = logic.add_strike(run['started_at'] if run else None, run['strikes'] if run else 0,
                                      utcnow(), days, total)
            if strike.complete:
                await conn.execute("DELETE FROM jsh_commend_runs WHERE nominee = %s", (nom['nominee'],))
            else:
                await conn.execute("""
                    INSERT INTO jsh_commend_runs (nominee, started_at, strikes) VALUES (%s, %s, %s)
                    ON CONFLICT (nominee) DO UPDATE SET started_at = excluded.started_at, strikes = excluded.strikes
                """, (nom['nominee'], strike.started_at, strike.count))
        return strike

    async def announce(self, nom: dict, result: str, strike: Optional[logic.Strike]) -> None:
        channel = self.channel('vote_channel')
        if not channel:
            return
        who = f"<@{nom['nominee']}>"
        quiet = discord.AllowedMentions.none()
        if result == logic.PASSED and strike and strike.complete:
            held = await self.held(nom['nominee'])
            options = ', '.join(self.award_label(m) for m in logic.available(self.ladder(), held))
            await channel.send(f"✅ Commendation #{nom['id']} for {who} passed. Available awards: **{options}**. "
                               f"An O-10 / O-11 picks one on the post.", allowed_mentions=quiet)
        elif result == logic.PASSED and strike:
            total, days = int(self.cfg().get('strikes', 3)), int(self.cfg().get('window_days', 30))
            until = logic.window_ends(strike.started_at, days)
            note = " (the previous run had lapsed, so this starts a new one)" if strike.reset else ""
            await channel.send(f"✅ Commendation #{nom['id']} for {who} passed: strike {strike.count} of {total}"
                               f"{note}. {total - strike.count} more by {stamp(until, 'D')} for a medal.",
                               allowed_mentions=quiet)
        else:
            text = {logic.REJECTED: 'rejected', logic.VETOED: 'vetoed',
                    logic.EXPIRED: 'expired with no votes'}.get(result, result)
            await channel.send(f"Commendation #{nom['id']} for {who}: {text}.", allowed_mentions=quiet)

    # ---------------------------------------------------------------- medal
    async def pick_medal(self, interaction: discord.Interaction, nid: int, medal: str) -> None:
        await interaction.response.defer(ephemeral=True)
        if not self.has_role(interaction.user, self.medal_roles()):
            await interaction.followup.send("Only an O-10 or O-11 picks the medal.", ephemeral=True)
            return
        async with self._lock:
            nom = await self.nomination(nid)
            if not nom or not nom.get('medal_due') or nom.get('medal'):
                await interaction.followup.send("The medal for this commendation is already picked.",
                                                ephemeral=True)
                return
            allowed = logic.available(self.ladder(), await self.held(nom['nominee']))
            if medal not in allowed:
                await interaction.followup.send(
                    f"{medal} is not open to this pilot yet. Available: {', '.join(allowed)}.", ephemeral=True)
                return
            async with self.apool.connection() as conn:
                await conn.execute("UPDATE jsh_commend_nominations SET medal = %s, medal_by = %s WHERE id = %s",
                                   (medal, interaction.user.id, nid))
            nom.update(medal=medal, medal_by=interaction.user.id)
            granted = await self.grant(nom) if self.cfg().get('grant_award') else None
            await self.refresh(nom)
        await interaction.followup.send(f"{medal} picked for #{nid}." + (f" {granted}" if granted else ''),
                                        ephemeral=True)
        channel = self.channel('notify_channel')
        if channel:
            await channel.send(
                f"🎖️ <@{nom['nominee']}> is to be awarded the **{medal}** (commendation #{nid}, "
                f"{day_text(nom['event_date'])}, picked by <@{interaction.user.id}>)."
                + (f"\n{granted}" if granted else ''),
                allowed_mentions=discord.AllowedMentions(users=[discord.Object(nom['nominee'])], roles=False))

    async def grant(self, nom: dict) -> str:
        """grant_award: put the medal in the Logbook, as /award would."""
        ucid = await self.ucid(nom['nominee'])
        if not ucid:
            return "Not granted in the Logbook: the pilot's Discord is not linked to a DCS player."
        async with self.apool.connection() as conn:
            cursor = await conn.execute("SELECT to_regclass('logbook_awards') IS NOT NULL")
            if not (await cursor.fetchone())[0]:
                return "Not granted: the Logbook plugin is not installed."
            cursor = await conn.execute("SELECT id FROM logbook_awards WHERE LOWER(name) = LOWER(%s)",
                                        (nom['medal'],))
            row = await cursor.fetchone()
            if not row:
                return f"Not granted: the Logbook has no award named {nom['medal']!r}."
            await conn.execute("""
                INSERT INTO logbook_pilot_awards (player_ucid, award_id, granted_by, granted_at, citation)
                VALUES (%s, %s, %s, NOW() AT TIME ZONE 'utc', %s)
            """, (ucid, row[0], await self.ucid(nom['medal_by']), nom['reason'][:500]))
        return "Granted in the Logbook."

    # ---------------------------------------------------------- suggesting
    async def open_form(self, interaction: discord.Interaction, pilot: discord.Member, day: str) -> None:
        """Checks that need no database, then the form. A modal has to be the first response."""
        cfg = self.cfg()
        problem = None
        if not cfg.get('enabled', True):
            problem = "Commendations are switched off."
        elif not self.has_role(interaction.user, self.nominator_roles()):
            problem = "Only Senior Officers and General Officers can suggest a commendation."
        elif pilot.id == interaction.user.id or pilot.bot:
            problem = "Pick another pilot."
        elif not self.channel('vote_channel'):
            problem = "`vote_channel` is not set in jsh_commendations.yaml."
        if problem:
            await interaction.response.send_message(problem, ephemeral=True)
            return
        await interaction.response.send_modal(CommendForm(self, pilot, day))

    async def submit(self, interaction: discord.Interaction, pilot: discord.Member, reason: str,
                     when: str) -> None:
        await interaction.response.defer(ephemeral=True)
        cfg = self.cfg()
        try:
            event_date = date.fromisoformat(when.strip())
        except ValueError:
            await interaction.followup.send(f"`{when}` is not a date like 2027-01-01.", ephemeral=True)
            return
        if not logic.event_day(event_date):
            await interaction.followup.send(
                f"{event_date:%d %b %Y} is a {event_date:%A}. Events are on Friday or Sunday.", ephemeral=True)
            return
        if event_date > utcnow().date():
            await interaction.followup.send("That date is in the future.", ephemeral=True)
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
                INSERT INTO jsh_commend_nominations (nominee, nominator, reason, event_date, closes_at)
                VALUES (%s, %s, %s, %s, %s) RETURNING id
            """, (pilot.id, interaction.user.id, reason.strip(), event_date,
                  utcnow() + timedelta(hours=float(cfg.get('vote_hours', 72)))))
            nid = (await cursor.fetchone())[0]
            # A General Officer suggesting it votes yay by doing so.
            if self.has_role(interaction.user, self.voter_roles()):
                await conn.execute("INSERT INTO jsh_commend_votes (nomination_id, voter, vote) VALUES (%s, %s, %s)",
                                   (nid, interaction.user.id, logic.YAY))
        nom = await self.nomination(nid)
        channel = self.channel('vote_channel')
        mention, roles = self.voter_mentions()
        ping = cfg.get('ping_voters', True)
        message = await channel.send(
            content=(mention or None) if ping else None, embed=await self.embed(nom), view=VoteView(self, nid),
            allowed_mentions=discord.AllowedMentions(roles=roles if ping else False, users=False, everyone=False))
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_commend_nominations SET channel_id = %s, message_id = %s WHERE id = %s",
                               (channel.id, message.id, nid))
        self.bot.add_view(VoteView(self, nid), message_id=message.id)
        await interaction.followup.send(f"Sent to the generals: {message.jump_url}", ephemeral=True)

    # -------------------------------------------------------------- commands
    commend = Group(name="commend", description="Suggest and vote on commendations")

    @commend.command(name='pilot', description='Suggest a pilot for a commendation (Senior / General Officers)')
    @app_commands.guild_only()
    @app_commands.describe(pilot='The pilot to commend', day='The event it happened in')
    @app_commands.choices(day=[app_commands.Choice(name='Friday', value='Friday'),
                               app_commands.Choice(name='Sunday', value='Sunday')])
    async def commend_pilot(self, interaction: discord.Interaction, pilot: discord.Member,
                            day: app_commands.Choice[str]):
        await self.open_form(interaction, pilot, day.value)

    @commend.command(name='history', description="A pilot's commendations and medals")
    @app_commands.guild_only()
    async def commend_history(self, interaction: discord.Interaction, pilot: discord.Member):
        await interaction.response.defer(ephemeral=True)
        rows = await self.previous(pilot.id, limit=25)
        held = await self.held(pilot.id)
        e = discord.Embed(title=f"Commendations — {pilot.display_name}", color=discord.Color.gold())
        lines = []
        for r in rows:
            result = f"**{r['medal']}**" if r['medal'] else r['status']
            lines.append(f"#{r['id']} · {day_text(r['event_date'])} · {result}\n*{r['reason'][:120]}*")
        e.description = '\n'.join(lines)[:4000] or 'No commendations yet.'
        e.add_field(name='Medals held', value=', '.join(held) or 'None', inline=True)
        e.add_field(name='Available awards', value=', '.join(
            self.award_label(m) for m in logic.available(self.ladder(), held)), inline=True)
        total = int(self.cfg().get('strikes', 3))
        if total > 1:
            async with self.apool.connection() as conn:
                async with conn.cursor(row_factory=dict_row) as cursor:
                    await cursor.execute("SELECT * FROM jsh_commend_runs WHERE nominee = %s", (pilot.id,))
                    run = await cursor.fetchone()
            days = int(self.cfg().get('window_days', 30))
            if run and not logic.lapsed(run['started_at'], utcnow(), days):
                e.add_field(name='Current run', value=f"{run['strikes']} of {total}, until "
                            f"{stamp(logic.window_ends(run['started_at'], days), 'D')}", inline=True)
        await interaction.followup.send(embed=e, ephemeral=True)

    @commend.command(name='withdraw', description='Withdraw an open commendation (its nominator or an admin)')
    @app_commands.guild_only()
    async def commend_withdraw(self, interaction: discord.Interaction, number: int):
        await interaction.response.defer(ephemeral=True)
        nom = await self.nomination(number)
        if not nom or nom['status'] != logic.OPEN:
            await interaction.followup.send(f"No open commendation #{number}.", ephemeral=True)
            return
        if interaction.user.id != nom['nominator'] and not self.has_role(interaction.user, ADMIN_ROLES):
            await interaction.followup.send("Only its nominator or an admin can withdraw it.", ephemeral=True)
            return
        async with self.apool.connection() as conn:
            await conn.execute("UPDATE jsh_commend_nominations SET status = 'withdrawn', closed_at = %s WHERE id = %s",
                               (utcnow(), number))
        nom['status'] = 'withdrawn'
        await self.refresh(nom)
        await interaction.followup.send(f"Commendation #{number} withdrawn.", ephemeral=True)


class CommendForm(discord.ui.Modal):
    """Who (from the command), why, and the Friday or Sunday it happened."""

    def __init__(self, plugin: Commendations, pilot: discord.Member, day: str):
        super().__init__(title=f"Commend {pilot.display_name}"[:45])
        self.plugin, self.pilot = plugin, pilot
        self.reason = discord.ui.TextInput(label='Why are they being commended?', style=discord.TextStyle.paragraph,
                                           min_length=10, max_length=1000,
                                           placeholder='What they did, where, and why it stood out.')
        self.when = discord.ui.TextInput(label=f'Date of the event ({day})', min_length=10, max_length=10,
                                         default=logic.last_event_date(utcnow().date(), day).isoformat(),
                                         placeholder='YYYY-MM-DD')
        self.add_item(self.reason)
        self.add_item(self.when)

    async def on_submit(self, interaction: discord.Interaction):
        await self.plugin.submit(interaction, self.pilot, str(self.reason.value), str(self.when.value))


class VoteView(discord.ui.View):
    """Yay / Nay / Abstain / Veto. Persistent: fixed custom_ids, no timeout, re-registered on load."""

    def __init__(self, plugin: Commendations, nid: int):
        super().__init__(timeout=None)
        for choice, label, style in ((logic.YAY, 'Yay', discord.ButtonStyle.success),
                                     (logic.NAY, 'Nay', discord.ButtonStyle.danger),
                                     (logic.ABSTAIN, 'Abstain', discord.ButtonStyle.secondary),
                                     ('veto', 'Veto (O-10 / O-11)', discord.ButtonStyle.secondary)):
            button = discord.ui.Button(custom_id=f"{CID}{nid}:{choice}", label=label, style=style)
            button.callback = self._callback(plugin, nid, choice)
            self.add_item(button)

    @staticmethod
    def _callback(plugin: Commendations, nid: int, choice: str):
        async def callback(interaction: discord.Interaction):
            await plugin.vote(interaction, nid, choice)
        return callback


class MedalView(discord.ui.View):
    """The medal an O-10 / O-11 picks from the pilot's available awards."""

    def __init__(self, plugin: Commendations, nid: int, options: list[str]):
        super().__init__(timeout=None)
        select = discord.ui.Select(custom_id=f"{CID}{nid}:medal", placeholder='Award medal (O-10 / O-11)',
                                   options=[discord.SelectOption(label=plugin.award_label(m)[:100], value=m)
                                            for m in options[:25]])

        async def callback(interaction: discord.Interaction):
            await plugin.pick_medal(interaction, nid, select.values[0])
        select.callback = callback
        self.add_item(select)


async def setup(bot: DCSServerBot):
    await bot.add_cog(Commendations(bot))
