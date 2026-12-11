import asyncio
import io
import json

import discord

from core import Group, Plugin, PluginRequiredError, get_translation, utils
from discord import app_commands, SelectOption
from plugins.logbook.utils.ribbon import create_ribbon_rack, HAS_IMAGING
from psycopg.rows import dict_row
from services.bot import DCSServerBot
from typing import Optional

from .ranks import (
    airframe_name,
    calculate_kd_ratio,
    calculate_matching_credit_loss,
    format_decimal,
    format_playtime,
    get_rank_progress,
    last_seen_text,
    qualification_line,
    progress_bar,
    SPACER,
)

_ = get_translation(__name__.split('.')[1])


class RankStatus(Plugin):
    pilot = Group(name="pilot", description=_("Commands to view pilot campaign progress"))

    async def get_campaign_status(self, ucid: str) -> list[dict]:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT c.id, c.name, COALESCE(cr.points, 0) AS credits,
                           COALESCE(stats.playtime, 0) AS playtime,
                           ARRAY(
                               SELECT cs.server_name
                               FROM campaigns_servers cs
                               WHERE cs.campaign_id = c.id
                               ORDER BY cs.server_name
                           ) AS servers
                    FROM campaigns c
                    LEFT JOIN credits cr ON cr.campaign_id = c.id AND cr.player_ucid = %s
                    LEFT JOIN LATERAL (
                        SELECT ROUND(SUM(EXTRACT(EPOCH FROM (s.hop_off - s.hop_on)))) AS playtime
                        FROM statistics s
                        JOIN missions m ON m.id = s.mission_id
                        JOIN campaigns_servers cs
                          ON cs.campaign_id = c.id AND cs.server_name = m.server_name
                        WHERE s.player_ucid = %s
                          AND tsrange(s.hop_on, CASE WHEN s.hop_off < s.hop_on THEN s.hop_on ELSE s.hop_off END) && tsrange(c.start, c.stop)
                    ) stats ON TRUE
                    WHERE (now() AT TIME ZONE 'utc')
                          BETWEEN c.start AND COALESCE(c.stop, now() AT TIME ZONE 'utc')
                    ORDER BY c.start DESC
                """, (ucid, ucid))
                return await cursor.fetchall()

    async def get_awards(self, ucid: str) -> list[dict]:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT a.name, a.ribbon_colors, COUNT(*)::INTEGER AS count,
                           MAX(pa.granted_at) AS last_granted
                    FROM logbook_pilot_awards pa
                    JOIN logbook_awards a ON a.id = pa.award_id
                    WHERE pa.player_ucid = %s
                    GROUP BY a.id, a.name, a.ribbon_colors
                    ORDER BY last_granted DESC, a.name
                """, (ucid,))
                return await cursor.fetchall()

    async def get_qualifications(self, ucid: str) -> list[dict]:
        """The pilot's Logbook qualifications with their dates, current first,
        then expired; newest first within each."""
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT q.name, pq.granted_at, pq.expires_at
                    FROM logbook_pilot_qualifications pq
                    JOIN logbook_qualifications q ON q.id = pq.qualification_id
                    WHERE pq.player_ucid = %s
                    ORDER BY (pq.expires_at IS NOT NULL AND pq.expires_at < (now() AT TIME ZONE 'utc')),
                             pq.granted_at DESC, q.name
                """, (ucid,))
                return await cursor.fetchall()

    async def get_presence(self, member: discord.abc.User, ucid: str) -> tuple[Optional[object], Optional[str]]:
        """(last time seen on our servers, the server they're on right now).
        Across every DCS account linked to this Discord user."""
        async with self.apool.connection() as conn:
            cursor = await conn.execute("""
                SELECT ucid, last_seen FROM players
                WHERE ucid = %s OR (discord_id = %s AND discord_id > 0)
            """, (ucid, member.id))
            rows = await cursor.fetchall()
        ucids = {row[0] for row in rows} | {ucid}
        seen = [row[1] for row in rows if row[1] is not None]
        for server in self.bot.servers.values():
            for linked in ucids:
                if server.get_player(ucid=linked):
                    return (max(seen) if seen else None), server.name
        return (max(seen) if seen else None), None

    async def get_campaign_combat_stats(self, campaign_id: int, ucid: str) -> dict:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    WITH campaign_stats AS (
                        SELECT s.*
                        FROM statistics s
                        JOIN missions m ON m.id = s.mission_id
                        JOIN campaigns c ON c.id = %s
                        JOIN campaigns_servers cs
                          ON cs.campaign_id = c.id AND cs.server_name = m.server_name
                        WHERE s.player_ucid = %s
                          AND tsrange(s.hop_on, CASE WHEN s.hop_off < s.hop_on THEN s.hop_on ELSE s.hop_off END) && tsrange(c.start, c.stop)
                    )
                    SELECT COALESCE(SUM(kills), 0)::INTEGER AS kills,
                           COALESCE(SUM(
                               COALESCE(deaths_planes, 0) + COALESCE(deaths_helicopters, 0) +
                               COALESCE(deaths_ships, 0) + COALESCE(deaths_sams, 0) +
                               COALESCE(deaths_ground, 0)
                           ), 0)::INTEGER AS deaths,
                           COALESCE(SUM(teamkills), 0)::INTEGER AS friendly_kills
                    FROM campaign_stats
                """, (campaign_id, ucid))
                summary = dict(await cursor.fetchone())

                await cursor.execute("""
                    WITH campaign_stats AS (
                        SELECT s.*
                        FROM statistics s
                        JOIN missions m ON m.id = s.mission_id
                        JOIN campaigns c ON c.id = %s
                        JOIN campaigns_servers cs
                          ON cs.campaign_id = c.id AND cs.server_name = m.server_name
                        WHERE s.player_ucid = %s
                          AND s.hop_off IS NOT NULL
                          AND tsrange(s.hop_on, CASE WHEN s.hop_off < s.hop_on THEN s.hop_on ELSE s.hop_off END) && tsrange(c.start, c.stop)
                    )
                    SELECT slot,
                           ROUND(SUM(EXTRACT(EPOCH FROM (hop_off - hop_on))))::BIGINT AS playtime
                    FROM campaign_stats
                    GROUP BY slot
                    ORDER BY playtime DESC, slot
                    LIMIT 3
                """, (campaign_id, ucid))
                summary['top_aircraft'] = await cursor.fetchall()
                return summary

    async def get_squadrons(self, ucid: str) -> list[dict]:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT s.name, sm.position
                    FROM squadron_members sm
                    JOIN squadrons s ON s.id = sm.squadron_id
                    WHERE sm.player_ucid = %s
                    ORDER BY s.name
                """, (ucid,))
                return await cursor.fetchall()

    async def get_penalty_summary(self, ucid: str) -> dict:
        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT COALESCE(SUM(points), 0) AS points,
                           COUNT(*)::INTEGER AS event_count
                    FROM pu_events
                    WHERE init_id = %s
                """, (ucid,))
                return dict(await cursor.fetchone())

    def get_friendly_kill_reasons(self, servers: list[str]) -> list[str]:
        if 'punishment' not in self.bot.plugins:
            return []

        configs = []
        try:
            configs.append(self.get_config(plugin_name='punishment'))
            for server_name in servers:
                server = self.bot.servers.get(server_name)
                if server:
                    configs.append(self.get_config(server, plugin_name='punishment'))
        except Exception:
            self.log.exception("RankStatus could not read Punishment configuration.")
            return []

        reasons = set()
        for config in configs:
            for penalty in config.get('penalties', []):
                if penalty.get('event') in {'kill', 'collision_kill'}:
                    reasons.add(penalty.get('reason') or penalty['event'])
        return sorted(reasons)

    async def get_fk_credit_loss(self, campaign_id: int, ucid: str, reasons: list[str]) -> int | None:
        if not reasons:
            return None

        async with self.apool.connection() as conn:
            async with conn.cursor(row_factory=dict_row) as cursor:
                await cursor.execute("""
                    SELECT old_points, new_points, remark
                    FROM credits_log
                    WHERE campaign_id = %s
                      AND player_ucid = %s
                      AND event = 'punishment'
                      AND old_points > new_points
                """, (campaign_id, ucid))
                return calculate_matching_credit_loss(await cursor.fetchall(), reasons)

    async def get_hardcore_status(self, ucid: str) -> dict | None:
        hardcore = self.bot.cogs.get('Hardcore')
        if not hardcore or not hasattr(hardcore, 'economy'):
            return None
        server = await hardcore.resolve_economy_server()
        if not server:
            return None
        return await hardcore.economy.status_for(server, ucid)

    async def get_optional_data(self, label: str, operation):
        try:
            return await operation
        except Exception:
            self.log.exception("RankStatus could not load optional %s data.", label)
            return None

    def get_achievements(self, servers: list[str]) -> list[dict]:
        achievements = self.get_config(plugin_name='creditsystem').get('achievements')
        if achievements:
            return achievements

        for server_name in servers:
            server = self.bot.servers.get(server_name)
            if not server:
                continue
            achievements = self.get_config(server, plugin_name='creditsystem').get('achievements')
            if achievements:
                return achievements
        return []

    # ----------------------------------------------------- granted ranks
    # jsh_ranks is OPTIONAL here. Everything below degrades to "no grant" if
    # it is not installed, so rankstatus keeps working on its own.
    @staticmethod
    def _grants_module():
        """
        Imported lazily, on purpose, for two separate reasons.

        At module level it would make rankstatus fail to load wherever
        jsh_ranks is not installed -- importing plugins.jsh_ranks runs its
        __init__, which pulls in its commands module and everything under it.

        It would also risk a cycle: jsh_ranks.commands imports
        plugins.rankstatus.ranks. That is a different module from this one and
        harmless today, but a module-level import here would make the two
        packages import each other, which is one refactor away from breaking.
        """
        try:
            from plugins.jsh_ranks import grants
            return grants
        except Exception:
            return None

    async def get_granted_rank(self, ucid: str) -> tuple[Optional[dict], Optional[str]]:
        """
        The pilot's manually granted rank as an achievement-shaped dict, plus
        the line to show in place of promotion progress -- or (None, None).

        Returns the creditsystem.yaml shape so the embed renders it through
        the paths it already has, rather than growing a second one.
        """
        grants = self._grants_module()
        if not grants:
            return None, None
        try:
            async with self.apool.connection() as conn:
                cursor = await conn.execute(grants.GRANTS_TABLE_EXISTS)
                if not (await cursor.fetchone())[0]:
                    return None, None
                cursor = await conn.execute(grants.GRANT_FOR_UCID, (ucid, ucid))
                row = await cursor.fetchone()
            if not row:
                return None, None
            name = row[0]
            # The granted_ranks block is global, so DEFAULT is the right read.
            config = self.get_config(plugin_name='jsh_ranks') or {}
            spec = grants.resolve_spec(config.get('granted_ranks') or {}, name)
            status = grants.status_line(
                name, spec,
                fmt=config.get('granted_status_format'),
                default_status=config.get('default_granted_status'))
            return grants.as_achievement(name, spec), status
        except Exception as ex:
            # A missing plugin, a missing table or a config gap must never
            # take down /pilot status; the earned rank is still correct.
            self.log.debug(f"RankStatus: could not read granted rank for {ucid}: {ex}")
            return None, None

    def get_achievement_name(self, achievement: dict | None) -> str:
        if not achievement:
            return _('Unranked')
        if 'role' in achievement:
            role = self.bot.get_role(achievement['role'])
            return role.name if role else str(achievement['role'])
        if achievement.get('badge'):
            return achievement['badge']['name']
        return _('Unnamed rank')

    @pilot.command(description=_("Shows a player's rank and progress in the current campaign"))
    @app_commands.describe(user=_('Player to check; leave empty to check yourself'))
    @app_commands.guild_only()
    @utils.app_has_role('DCS')
    async def status(self, interaction: discord.Interaction, user: discord.Member | None = None):
        ephemeral = utils.get_ephemeral(interaction)

        async def send_message(**kwargs):
            if interaction.response.is_done():
                await interaction.followup.send(**kwargs, ephemeral=ephemeral)
            else:
                await interaction.response.send_message(**kwargs, ephemeral=ephemeral)

        await interaction.response.defer(ephemeral=ephemeral)

        member = user or interaction.user
        ucid = await self.bot.get_ucid_by_member(member)
        if not ucid:
            if member == interaction.user:
                mission = self.bot.cogs['Mission']
                await send_message(content=_("Use {} to link your account.").format(
                    (await utils.get_command(self.bot, name=mission.linkme.name)).mention))
            else:
                await send_message(content=_('{} has not linked a DCS account.').format(member.mention))
            return

        data = await self.get_campaign_status(ucid)
        if not data:
            await send_message(content=_('There is no active campaign at the moment.'))
            return

        if len(data) > 1:
            selected = await utils.selection(
                interaction,
                title=_("Campaign Status"),
                options=[
                    SelectOption(label=row['name'], value=str(index), default=(index == 0))
                    for index, row in enumerate(data)
                ],
                ephemeral=ephemeral
            )
            if selected is None:
                return
            selected = int(selected)
        else:
            selected = 0

        campaign = data[selected]
        achievements = self.get_achievements(campaign['servers'])
        if not achievements:
            await send_message(content=_('No ranks are configured for this campaign.'))
            return

        credits = int(campaign['credits'])
        playtime = int(campaign['playtime']) / 3600.0
        current_rank, next_rank = get_rank_progress(achievements, credits, playtime)
        # A granted rank replaces the earned one outright: it is a position,
        # not a milestone, so there is nothing left to progress toward and the
        # earned rung underneath it is not shown. Credits and flight time are
        # still displayed -- those are facts about the pilot either way, and
        # they keep accruing for when a grant is revoked.
        granted_rank, granted_status = await self.get_granted_rank(ucid)
        if granted_rank:
            next_rank = None
        is_self = member.id == interaction.user.id
        can_view_private = is_self or utils.check_roles(
            self.bot.roles.get('DCS Admin', []), interaction.user)

        awards, combat, squadrons, qualifications = await asyncio.gather(
            self.get_awards(ucid),
            self.get_campaign_combat_stats(campaign['id'], ucid),
            self.get_squadrons(ucid),
            self.get_optional_data('Logbook qualifications', self.get_qualifications(ucid))
        )
        # When they were last on our servers is the pilot's own business:
        # only they and the admins see it.
        presence = await self.get_presence(member, ucid) if can_view_private else None

        penalty = fk_credit_loss = hardcore = None
        if can_view_private and 'punishment' in self.bot.plugins:
            fk_reasons = self.get_friendly_kill_reasons(campaign['servers'])
            penalty, fk_credit_loss = await asyncio.gather(
                self.get_optional_data('Punishment', self.get_penalty_summary(ucid)),
                self.get_optional_data(
                    'friendly-kill credit loss',
                    self.get_fk_credit_loss(campaign['id'], ucid, fk_reasons)
                )
            )
        if can_view_private and 'hardcore' in self.bot.plugins:
            hardcore = await self.get_optional_data('Hardcore', self.get_hardcore_status(ucid))

        embed = discord.Embed(
            title=_('Pilot Status'),
            description=_('**Campaign:** {campaign}').format(campaign=campaign['name']),
            color=discord.Color.blue()
        )
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        display_rank = granted_rank or current_rank
        embed.add_field(
            name=_('🎖️ Current Rank'),
            value=f"**{self.get_achievement_name(display_rank)}**", inline=True)
        embed.add_field(name=_('💳 Available Credits'), value=f"**{credits:,}**", inline=True)
        embed.add_field(name=_('⏱️ Campaign Flight Time'), value=f"**{format_playtime(playtime)}**", inline=True)

        if next_rank:
            next_credits = next_rank.get('credits')
            next_playtime = next_rank.get('playtime')
            progress = [_('**Target Rank:** {rank}').format(rank=self.get_achievement_name(next_rank))]
            if next_credits is not None:
                remaining_credits = max(0, next_credits - credits)
                progress.append(
                    _('💳 **Credits:** {current:,} / {required:,} · **{remaining:,} remaining**').format(
                        remaining=remaining_credits, current=credits, required=next_credits
                    )
                )
                progress.append(progress_bar(credits, next_credits,
                                             start=(current_rank or {}).get('credits', 0)))
            if next_playtime is not None:
                remaining_playtime = max(0, next_playtime - playtime)
                progress.append(
                    _('⏱️ **Flight Time:** {current} / {required} · **{remaining} remaining**').format(
                        remaining=format_playtime(remaining_playtime, round_up=True),
                        current=format_playtime(playtime),
                        required=format_playtime(next_playtime)
                    )
                )
                progress.append(progress_bar(playtime, next_playtime,
                                             start=(current_rank or {}).get('playtime', 0)))
            if next_rank.get('combined') and next_credits is not None and next_playtime is not None:
                progress.append(_('🔒 Both requirements must be met.'))
            elif next_credits is not None and next_playtime is not None:
                progress.append(_('🔓 Either requirement may be met.'))
            embed.add_field(name=_('📈 Promotion Progress'), value='\n'.join(progress), inline=False)
        else:
            embed.add_field(
                name=_('📈 Promotion Progress'),
                value=(granted_status if granted_rank
                       else _('🏆 Maximum campaign rank achieved.')),
                inline=False)

        combat_row = {_('⚔️ Combat Record'), _('🛩️ Preferred Airframes'), _('🛡️ Pilot Profile')}
        kills = int(combat['kills'])
        deaths = int(combat['deaths'])
        kd_ratio = calculate_kd_ratio(kills, deaths)
        embed.add_field(
            name=_('⚔️ Combat Record'),
            value=_('**K/D:** {ratio} ({kills} kills / {deaths} deaths)\n'
                    '**Friendly kills:** {friendly_kills}').format(
                        ratio=format_decimal(kd_ratio),
                        kills=kills,
                        deaths=deaths,
                        friendly_kills=int(combat['friendly_kills'])
                    ),
            inline=True
        )

        aircraft = combat['top_aircraft']
        if aircraft:
            aircraft_value = '\n'.join(
                f"{index}. **{airframe_name(row['slot'])}** — {format_playtime(int(row['playtime']) / 3600.0)}"
                for index, row in enumerate(aircraft, start=1)
            )
        else:
            aircraft_value = _('No completed campaign flights yet.')
        embed.add_field(name=_('🛩️ Preferred Airframes'), value=aircraft_value, inline=True)

        if squadrons:
            squadron_value = '\n'.join(
                f"**{row['name']}**" + (f" — {row['position']}" if row.get('position') else '')
                for row in squadrons[:5]
            )
            if len(squadrons) > 5:
                squadron_value += _('\n…and {count} more').format(count=len(squadrons) - 5)
        else:
            squadron_value = _('Independent')

        profile_lines = [_('**Squadron:** {squadron}').format(squadron=squadron_value)]
        if hardcore:
            hardcore_mode = _('🔥 Active (+50%)') if hardcore['hardcore'] else _('🛡️ Normal')
            profile_lines.append(_('**Hardcore:** {mode}').format(mode=hardcore_mode))
            if (hardcore.get('session') or {}).get('hardcore_revoked'):
                profile_lines.append(_('⚠️ Revoked for the current session'))
        embed.add_field(name=_('🛡️ Pilot Profile'), value='\n'.join(profile_lines), inline=True)

        # Private sections (last seen, discipline). In a private reply they
        # stay on the card; in a public one they'd show to the channel, so
        # they go in a second message only the viewer sees.
        private: list[tuple[str, str]] = []
        if presence is not None:
            last_seen, online_on = presence
            private.append((
                _('🕓 Last on our servers'),
                _('🟢 Online now on **{server}**').format(server=online_on) if online_on
                else last_seen_text(last_seen)))

        if penalty is not None:
            discipline_lines = [
                _('**Current penalty points:** {points}').format(
                    points=format_decimal(float(penalty['points']))),
                _('**Active penalty events:** {count}').format(count=penalty['event_count'])
            ]
            if fk_credit_loss is not None:
                discipline_lines.append(
                    _('**Campaign credits lost to friendly kills:** {credits:,}').format(
                        credits=fk_credit_loss)
                )
                discipline_lines.append(_('*Matched from recorded punishment reasons.*'))
            private.append((_('⚠️ Discipline'), '\n'.join(discipline_lines)))
        if ephemeral:
            for name, value in private:
                embed.add_field(name=name, value=value, inline=False)

        if not qualifications:
            embed.add_field(name=_('🎓 Qualifications (0)'), value=_('None yet.'), inline=False)
        else:
            lines, value = [qualification_line(q['name'], q['granted_at'], q['expires_at'])
                            for q in qualifications], ''
            for shown, line in enumerate(lines):
                candidate = value + ('\n' if value else '') + line
                if len(candidate) > 1000:
                    value += _('\n*…and {remaining} more*').format(remaining=len(lines) - shown)
                    break
                value = candidate
            embed.add_field(name=_('🎓 Qualifications ({count})').format(count=len(qualifications)),
                            value=value, inline=False)

        total_awards = sum(int(award['count']) for award in awards)
        if awards:
            award_lines = [
                f"• **{award['name']}**" + (f" ×{award['count']}" if award['count'] > 1 else '')
                for award in awards
            ]
            award_value = ''
            shown = 0
            for line in award_lines:
                candidate = award_value + ('\n' if award_value else '') + line
                if len(candidate) > 1000:
                    award_value += _('\n*…and {remaining} more award types*').format(
                        remaining=len(award_lines) - shown)
                    break
                award_value = candidate
                shown += 1
            embed.add_field(
                name=_('🏅 Awards ({count})').format(count=total_awards), value=award_value, inline=False)
        else:
            embed.add_field(name=_('🏅 Awards'), value=_('No awards earned yet.'), inline=False)

        # A blank line under every section but the last, so each category
        # stands apart. Not under the Combat / Airframes / Profile row:
        # Discord already leaves room after a row of tall inline fields, and
        # a blank line there doubled the gap.
        for index, item in enumerate(embed.fields[:-1]):
            if item.name in combat_row:
                continue
            if len(item.value) + len(SPACER) <= 1024:
                embed.set_field_at(index, name=item.name, value=item.value + SPACER, inline=item.inline)

        # The granted badge wins when it has artwork; a granted rank with no
        # `badge.img` configured falls back to the earned rank's, which is
        # better than an embed with no thumbnail at all.
        thumbnail = None
        if granted_rank and granted_rank.get('badge', {}).get('img'):
            thumbnail = granted_rank['badge']['img']
        elif current_rank and current_rank.get('badge', {}).get('img'):
            thumbnail = current_rank['badge']['img']
        if thumbnail:
            embed.set_thumbnail(url=thumbnail)

        file = None
        if awards and HAS_IMAGING:
            ribbon_awards = []
            for award in awards:
                colors = award.get('ribbon_colors')
                if isinstance(colors, str):
                    try:
                        colors = json.loads(colors)
                    except (json.JSONDecodeError, TypeError):
                        colors = None
                ribbon_awards.append((award['name'], colors, int(award['count'])))

            ribbon_bytes = await asyncio.to_thread(create_ribbon_rack, ribbon_awards)
            if ribbon_bytes:
                file = discord.File(io.BytesIO(ribbon_bytes), filename='pilot-ribbons.png')
                embed.set_image(url='attachment://pilot-ribbons.png')

        embed.set_footer(text=_(
            'Rank, combat data and airframes use the selected campaign. '
            'Squadron, penalties and Hardcore are current; qualifications and awards are from the Logbook.'
        ) + (_(' Last seen and discipline are shown only to you and the admins.') if private else ''))
        if file:
            await send_message(embed=embed, file=file)
        else:
            await send_message(embed=embed)
        if private and not ephemeral:
            only_you = discord.Embed(title=_('Pilot Status — only you can see this'), color=discord.Color.dark_grey())
            only_you.set_author(name=member.display_name, icon_url=member.display_avatar.url)
            for name, value in private:
                only_you.add_field(name=name, value=value, inline=False)
            await interaction.followup.send(embed=only_you, ephemeral=True)


async def setup(bot: DCSServerBot):
    for plugin in ['mission', 'userstats', 'gamemaster', 'creditsystem', 'logbook']:
        if plugin not in bot.plugins:
            raise PluginRequiredError(plugin)
    await bot.add_cog(RankStatus(bot))
