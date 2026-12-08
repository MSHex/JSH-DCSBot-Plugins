from __future__ import annotations

import asyncio
import io
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

import discord
from discord import app_commands
from discord.ext import commands, tasks
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from core import Group, Plugin, PluginRequiredError, utils
from .listener import InactivityDecayListener
from .notifications import NotificationMixin, WARNINGS, STAFF_NOTICES, STAFF_AUDITS
from .rules import State, evaluate, months_after, primary_link, record_deduction, reduced_balance

if TYPE_CHECKING:
    from services.bot import DCSServerBot  # annotations only: the tests load this module without the bot


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class PilotEligibilityLost(RuntimeError):
    """Roll back a scan if Pilot disappears during a transaction."""


class InactivityDecay(NotificationMixin, Plugin[InactivityDecayListener]):
    inactivity = Group(name='inactivity', description='Manage inactivity credit decay')

    def __init__(self, bot: DCSServerBot, eventlistener=None):
        super().__init__(bot, eventlistener)
        self.lock = asyncio.Lock()
        self.connections = {}
        self.ineligible = set()

    async def cog_load(self):
        await super().cog_load()
        utils.safe_start(self.reconcile)

    async def cog_unload(self):
        await utils.safe_cancel(self.reconcile)
        await super().cog_unload()

    def connected(self, ucid):
        self.connections[ucid] = utcnow()

    def settings(self):
        c = self.get_config()
        return dict(campaign_id=int(c.get('campaign_id', 1)),
                    percent=int(c.get('deduction_percent', 10)),
                    rollout_days=int(c.get('rollout_notice_days', 7)),
                    warning_days=int(c.get('warning_days', 7)),
                    final_months=int(c.get('removal_months', 6)))

    def role_ids(self):
        c = self.get_config()
        return ({int(x) for x in c.get('enlisted_role_ids', [])},
                {int(x) for x in c.get('officer_role_ids', [])})

    def configuration_error(self, guild):
        c = self.get_config()
        enlisted, officers = self.role_ids()
        pilot = int(c.get('pilot_role_id', 0))
        entry = {int(x) for x in c.get('e1_role_ids', [])}
        all_roles = enlisted | officers | entry | {pilot}
        if not pilot or not enlisted or not officers or not entry:
            return 'Configure pilot_role_id, e1_role_ids, enlisted_role_ids and officer_role_ids first.'
        if enlisted & officers or entry & (enlisted | officers) or pilot in enlisted | officers | entry:
            return 'Pilot and rank role IDs must be distinct; rank groups cannot overlap.'
        if any(not guild.get_role(r) for r in all_roles):
            return 'One or more configured Pilot/rank role IDs do not exist in this guild.'
        if any(not guild.get_role(int(r)) for r in c.get('exempt_role_ids', [])):
            return 'An exempt_role_id does not exist in this guild.'
        if any(guild.get_role(r).managed or guild.get_role(r).is_default() for r in all_roles):
            return 'Managed roles and @everyone cannot be used as Pilot/rank roles.'
        s = self.settings()
        if s['campaign_id'] < 1 or not 1 <= s['percent'] <= 100:
            return 'Invalid campaign ID or deduction percentage.'
        if s['rollout_days'] < 7 or s['warning_days'] < 1 or s['final_months'] < 1:
            return 'Rollout notice must be at least 7 days; warning/removal intervals must be positive.'
        return None

    def category(self, member):
        enlisted, officers = self.role_ids()
        held = {r.id for r in member.roles}
        # Multiple ranks in one group: one charge. Mixed E/O: skip for staff review.
        e, o = bool(held & enlisted), bool(held & officers)
        if e and o:
            return None
        if not e and not o:
            return ('entry', 1)  # E-1 or no configured rank role.
        return ('officer', 2) if o else ('enlisted', 1)

    def has_pilot(self, member):
        return (not member.bot and member.id not in self.ineligible and
                int(self.get_config().get('pilot_role_id', 0))
                in {r.id for r in member.roles})

    async def clear_tracking(self, cur, member_id, member=None, audit=True):
        cid = self.settings()['campaign_id']
        if audit:
            await cur.execute('''SELECT * FROM inactivitydecay_state
                WHERE campaign_id=%s AND discord_id=%s''', (cid, member_id))
            saved = await cur.fetchone()
            if saved:
                state = State.load(saved['payload'])
                if not state.removed:
                    await self.event(cur, member_id, saved['player_ucid'], state, 'stopped', 0,
                                     'Pilot eligibility ended or member left Discord; inactivity tracking stopped.',
                                     member=member)
        await cur.execute('DELETE FROM inactivitydecay_state WHERE campaign_id=%s AND discord_id=%s',
                          (cid, member_id))
        await cur.execute('DELETE FROM inactivitydecay_leave WHERE campaign_id=%s AND discord_id=%s',
                          (cid, member_id))
        # Stop pilot contact and warnings; preserve staff audit delivery after departure.
        await cur.execute('''UPDATE inactivitydecay_ledger SET dm_done=TRUE,
            staff_done=CASE WHEN kind=ANY(%s) THEN staff_done ELSE TRUE END
            WHERE campaign_id=%s AND discord_id=%s''', (list(STAFF_AUDITS), cid, member_id))

    async def stop_tracking(self, member_id, member=None):
        async with self.apool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                                      (f'inactivitydecay:{self.settings()["campaign_id"]}:{member_id}',))
                    await self.clear_tracking(cur, member_id, member=member)

    async def current_pilot(self, member):
        try:
            current = await member.guild.fetch_member(member.id)
        except discord.NotFound:
            return None
        return current if self.has_pilot(current) else None

    def exempt_role(self, member):
        return bool({r.id for r in member.roles} &
                    {int(x) for x in self.get_config().get('exempt_role_ids', [])})

    def active_time(self, ucid, db_seen):
        seen = max(db_seen, self.connections.get(ucid, db_seen))
        for server in self.bot.servers.values():
            player = server.get_player(ucid=ucid)
            if player and player.active:
                return utcnow()
        return seen

    async def save(self, cursor, member_id, ucid, state):
        await cursor.execute('''
            INSERT INTO inactivitydecay_state (campaign_id, discord_id, player_ucid, payload)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (campaign_id, discord_id) DO UPDATE
            SET player_ucid = EXCLUDED.player_ucid, payload = EXCLUDED.payload,
                updated_at = NOW() AT TIME ZONE 'utc'
        ''', (self.settings()['campaign_id'], member_id, ucid, Jsonb(state.dump())))

    async def event(self, cursor, member_id, ucid, state, kind, period, message,
                    due=None, old=None, new=None, member=None):
        member = member or getattr(self.bot, 'get_user', lambda _: None)(member_id)
        await cursor.execute('''
            INSERT INTO inactivitydecay_ledger
                (campaign_id, discord_id, player_ucid, episode, kind, period, rank_group,
                 activity_at, due_at, old_points, new_points, message,
                 dm_done, staff_done, display_name, username)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (campaign_id, discord_id, episode, kind, period) DO NOTHING
            RETURNING id
        ''', (self.settings()['campaign_id'], member_id, ucid, state.episode, kind, period,
              state.group, state.anchor, due, old, new, message,
              kind not in WARNINGS, kind not in STAFF_NOTICES,
              getattr(member, 'display_name', None), getattr(member, 'name', None)))
        return await cursor.fetchone()

    async def admin_event(self, cursor, member, kind, message):
        now = utcnow()
        state = State(str(uuid4()), now, 'administrative', 0, now)
        await self.event(cursor, member.id, '', state, kind, 0, message, member=member)

    async def process(self, member, apply=False):
        try:
            return await self._process(member, apply)
        except PilotEligibilityLost:
            await self.stop_tracking(member.id)
            return dict(user=member.id, action='stopped: Pilot eligibility lost during scan')

    async def _process(self, member, apply=False):
        s = self.settings()
        cid = s['campaign_id']
        now = utcnow()
        async with self.apool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    # Same lock in scans, leave and reinstatement commands. Works across processes.
                    await cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
                                      (f'inactivitydecay:{cid}:{member.id}',))
                    # Eligibility precedes pending removals and every financial decision.
                    current = await self.current_pilot(member) if apply else member
                    if current is None or not self.has_pilot(current):
                        if apply:
                            await self.clear_tracking(cur, member.id, member=member)
                        return dict(user=member.id, action='stopped: no Pilot role or left Discord')
                    member = current
                    await cur.execute('''SELECT * FROM inactivitydecay_state
                        WHERE campaign_id=%s AND discord_id=%s FOR UPDATE''', (cid, member.id))
                    saved = await cur.fetchone()
                    state = State.load(saved['payload']) if saved else None
                    if state and state.removed:
                        # v1.0 completion locks no longer enforce roles in v1.1.
                        if apply:
                            await self.clear_tracking(cur, member.id)
                        state, saved = None, None
                    if state and state.pending:
                        return dict(user=member.id, action='finish_removal',
                                    ucid=saved['player_ucid'], state=state)
                    # Discard link tokens and unverified links. With several verified
                    # UCIDs, the most recently seen one is the pilot's account.
                    await cur.execute('''SELECT ucid, last_seen, manual FROM players
                        WHERE discord_id=%s AND length(ucid)=32 ORDER BY ucid FOR UPDATE''', (member.id,))
                    links = await cur.fetchall()
                    link = primary_link(links)
                    if not link:
                        return dict(user=member.id, action='skip: no verified UCID with last_seen')
                    ucid = link[0]
                    # Flying on any linked account is activity.
                    last_seen = max(self.active_time(row['ucid'], row['last_seen'])
                                    for row in links if row['manual'] and row['last_seen'] is not None)
                    group = self.category(member)
                    if not state and not group:
                        return dict(user=member.id, action='skip: ambiguous enlisted/officer ranks')
                    await cur.execute('''SELECT * FROM inactivitydecay_leave
                        WHERE campaign_id=%s AND discord_id=%s''', (cid, member.id))
                    leave = await cur.fetchone()
                    protected = (self.exempt_role(member) or not group or
                                 bool(leave and (leave['until_at'] is None or leave['until_at'] > now)))
                    group, grace = group or (state.group, state.grace)
                    points = None
                    if group != 'entry':
                        await cur.execute('''SELECT id FROM campaigns WHERE id=%s AND
                            (NOW() AT TIME ZONE 'utc') BETWEEN start AND
                            COALESCE(stop, NOW() AT TIME ZONE 'utc')''', (cid,))
                        if not await cur.fetchone():
                            return dict(user=member.id, action='skip: configured campaign missing or inactive')
                        await cur.execute('''SELECT points FROM credits
                            WHERE campaign_id=%s AND player_ucid=%s FOR UPDATE''', (cid, ucid))
                        wallet = await cur.fetchone()
                        if not wallet:
                            return dict(user=member.id, action='skip: no campaign wallet')
                        points = int(wallet['points'])
                    d = evaluate(state, last_seen=last_seen, now=now, group=group, grace=grace,
                                 protected=protected, rollout_days=s['rollout_days'],
                                 warning_days=s['warning_days'], final_months=s['final_months'])
                    result = dict(user=member.id, action=d.action, due=str(d.due or ''),
                                  balance=points, ucid=ucid, state=d.state,
                                  last_seen=str(last_seen), group=d.state.group,
                                  first_assessment=str(d.state.first_at or ''),
                                  removal_after=str(d.state.first_due if d.state.group == 'entry' else
                                                    months_after(d.state.first_at, s['final_months'])
                                                    if d.state.first_at else ''),
                                  assessments=d.state.count,
                                  proposed_balance=(reduced_balance(points, s['percent'])
                                                    if d.action == 'deduct' else 0
                                                    if d.action == 'remove' else points))
                    if not apply:
                        return result
                    # Recheck after DB reads; a role-loss event can also cancel in-flight work.
                    current = await self.current_pilot(member)
                    if current is None:
                        await self.clear_tracking(cur, member.id, member=member)
                        return dict(user=member.id, action='stopped: no Pilot role or left Discord')
                    if (self.category(current) != self.category(member) or
                            self.exempt_role(current) != self.exempt_role(member)):
                        return dict(user=member.id, action='skip: roles changed during scan; retry next scan')
                    member = current
                    if leave and leave['until_at'] is not None and leave['until_at'] <= now:
                        await self.admin_event(cur, member, 'leave_end', 'Approved inactivity leave expired.')
                        await cur.execute('DELETE FROM inactivitydecay_leave WHERE campaign_id=%s AND discord_id=%s',
                                          (cid, member.id))
                    if state and state.episode != d.state.episode:
                        await self.event(cur, member.id, ucid, state, 'reset', 0,
                                         'Inactivity cycle reset after activity or protection ended.')
                        # Do not deliver obsolete warnings after a pilot returned.
                        await cur.execute('''UPDATE inactivitydecay_ledger SET dm_done=TRUE, staff_done=TRUE
                            WHERE campaign_id=%s AND discord_id=%s AND episode=%s
                              AND kind IN ('warn_first','warn_removal','warn_entry')''', (cid, member.id, state.episode))
                    state = d.state
                    if d.action in ('protected', 'remove', 'remove_entry'):
                        await cur.execute('''UPDATE inactivitydecay_ledger SET dm_done=TRUE, staff_done=TRUE
                            WHERE campaign_id=%s AND discord_id=%s AND episode=%s
                              AND kind IN ('warn_first','warn_removal','warn_entry')''', (cid, member.id, state.episode))
                    if d.action.startswith('warn_'):
                        message = (f'No server activity recorded since {state.anchor:%Y-%m-%d %H:%M} UTC. '
                                   f'Campaign {cid}: ')
                        if d.action == 'warn_entry':
                            message += (f'E-1/unranked inactivity removal is due {d.due:%Y-%m-%d %H:%M} UTC. '
                                        'Pilot and configured rank roles will be removed; credits will not change. '
                                        'Connect to any of our DCS servers or request approved leave before then.')
                        elif d.action == 'warn_first':
                            message += (f'first {s["percent"]}% credit deduction is due {d.due:%Y-%m-%d %H:%M} UTC. '
                                        'Connect to any of our DCS servers to reset inactivity.')
                        else:
                            message += (f'after {d.due:%Y-%m-%d %H:%M} UTC your campaign credits will be set to 0 '
                                        'and Pilot plus all configured E/O rank roles removed. '
                                        'Connect before then, or request approved leave from staff.')
                        await self.event(cur, member.id, ucid, state, d.action, 0, message, d.due, member=member)
                    elif d.action == 'remove_entry':
                        self.check_removable(member)
                        entry = await self.event(cur, member.id, ucid, state, 'remove_entry', 0,
                                                 'One month of E-1/unranked inactivity: rank and Pilot removal '
                                                 'pending; no credits changed.', d.due, member=member)
                        if not entry:
                            raise RuntimeError('Ledger/state mismatch; staff review needed.')
                        state = replace(state, pending=True)
                    elif d.action in ('deduct', 'remove'):
                        if d.action == 'remove':
                            self.check_removable(member)
                        # Monthly catch-up uses the original first assessment anniversary.
                        # The first assessment itself is dated now, never retroactively.
                        while True:
                            if await self.current_pilot(member) is None:
                                raise PilotEligibilityLost()
                            new = 0 if d.action == 'remove' else reduced_balance(points, s['percent'])
                            period = 0 if d.action == 'remove' else state.count + 1
                            message = (f'Campaign {cid}: {d.action}; credits {points:,} -> {new:,}. '
                                       f'Rank group: {state.group}; last activity {state.anchor:%Y-%m-%d %H:%M} UTC.')
                            if d.action == 'remove':
                                message += ' Pilot and configured E/O rank removal is pending.'
                            entry = await self.event(cur, member.id, ucid, state, d.action,
                                                     period, message, d.due, points, new, member=member)
                            if not entry:
                                raise RuntimeError('Ledger/state mismatch; no balance change committed. Staff review needed.')
                            await cur.execute('''UPDATE credits SET points=%s
                                WHERE campaign_id=%s AND player_ucid=%s''', (new, cid, ucid))
                            await cur.execute('''INSERT INTO credits_log
                                (campaign_id,event,player_ucid,old_points,new_points,remark)
                                VALUES (%s,'inactivity',%s,%s,%s,%s)''', (cid, ucid, points, new, message))
                            self.log.info('%s: %s', member.id, message)
                            if d.action == 'remove':
                                state = replace(state, pending=True)
                                break
                            state = record_deduction(state, now)
                            points = new
                            follow = evaluate(state, last_seen=last_seen, now=now, group=group, grace=grace,
                                              warning_days=s['warning_days'], final_months=s['final_months'])
                            if follow.action != 'deduct':
                                break
                            d = follow
                    if await self.current_pilot(member) is None:
                        raise PilotEligibilityLost()
                    await self.save(cur, member.id, ucid, state)
                    result['state'] = state
                    return result

    def check_removable(self, member):
        guild = member.guild
        me = guild.me
        roles = self.removal_roles(member)
        if not me or not me.guild_permissions.manage_roles:
            raise RuntimeError('Manage Roles permission is required; credits were not zeroed.')
        if member.id == guild.owner_id or member.top_role >= me.top_role:
            raise RuntimeError('Bot role must be above the target member; credits were not zeroed.')
        if any(r.managed or r >= me.top_role for r in roles):
            raise RuntimeError('Bot cannot manage a configured role; credits were not zeroed.')

    def removal_roles(self, member):
        enlisted, officers = self.role_ids()
        ids = enlisted | officers | {int(x) for x in self.get_config().get('e1_role_ids', [])} | {int(self.get_config()['pilot_role_id'])}
        return [r for r in member.roles if r.id in ids]

    async def finish_removal(self, member):
        cid = self.settings()['campaign_id']
        async with self.apool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                                      (f'inactivitydecay:{cid}:{member.id}',))
                    member_id = member.id
                    current = await self.current_pilot(member)
                    if current is None:
                        await self.clear_tracking(cur, member_id, member=member)
                        return
                    member = current
                    await cur.execute('''SELECT * FROM inactivitydecay_state
                        WHERE campaign_id=%s AND discord_id=%s FOR UPDATE''', (cid, member_id))
                    row = await cur.fetchone()
                    if not row:
                        return
                    state = State.load(row['payload'])
                    if state.removed:
                        await self.clear_tracking(cur, member_id)  # Retire old v1.0 locks.
                        return
                    if not state.pending:
                        return
                    pilot = int(self.get_config()['pilot_role_id'])
                    # Remove ranks first and Pilot last. Once Pilot disappears, stop.
                    ranks = [r for r in self.removal_roles(member) if r.id != pilot]
                    for role in ranks:
                        current = await self.current_pilot(member)
                        if current is None:
                            await self.clear_tracking(cur, member_id, member=member)
                            return
                        self.check_removable(current)
                        if role.id in {r.id for r in current.roles}:
                            await current.remove_roles(role, reason='Inactivity rank removal', atomic=True)
                    current = await self.current_pilot(member)
                    if current is None:
                        await self.clear_tracking(cur, member_id, member=member)
                        return
                    self.check_removable(current)
                    pilot_role = next(r for r in current.roles if r.id == pilot)
                    await current.remove_roles(pilot_role, reason='Inactivity Pilot removal', atomic=True)
                    self.ineligible.add(member_id)
                    message = ('Inactivity removal completed. Pilot and configured ranks removed; '
                               + ('credits were not changed.' if state.group == 'entry' else
                                  'campaign credits were reset to 0 when removal was committed.'))
                    await self.event(cur, member_id, row['player_ucid'], state, 'removed', 0, message, member=member)
                    await self.clear_tracking(cur, member_id, audit=False)
                    self.log.info('%s: %s Tracking stopped.', member_id, message)

    async def sync_wallet(self, ucid):
        for server in self.bot.servers.values():
            player = server.get_player(ucid=ucid)
            if player and hasattr(player, 'get_points'):
                points = await player.get_points()
                await server.send_to_dcs(dict(command='updateUserPoints', ucid=ucid, points=points))

    async def scan(self, apply=False, member_id=None):
        async with self.lock:
            guild = self.bot.guilds[0]
            error = self.configuration_error(guild)
            if error:
                raise RuntimeError(error)
            if apply and not self.get_config().get('enabled', False):
                raise RuntimeError('Plugin is disabled. Preview is available; enable it in the YAML to apply.')
            # Full member inventory is required: never infer inactivity from an incomplete cache.
            members = {m.id: m async for m in guild.fetch_members(limit=None)}
            if member_id is not None:
                members = {member_id: members[member_id]} if member_id in members else {}
            async with self.apool.connection() as conn:
                cursor = await conn.execute('SELECT discord_id FROM inactivitydecay_state WHERE campaign_id=%s',
                                            (self.settings()['campaign_id'],))
                tracked = {r[0] for r in await cursor.fetchall()}
            if member_id is not None:
                tracked &= {member_id}
            results = []
            # Catch departures missed while the bot was offline. Confirm with REST.
            if apply:
                for missing in tracked - members.keys():
                    try:
                        members[missing] = await guild.fetch_member(missing)
                    except discord.NotFound:
                        self.ineligible.add(missing)
                        await self.stop_tracking(missing)
                        results.append(dict(user=missing, action='stopped: left Discord'))
            pilot = int(self.get_config()['pilot_role_id'])
            for member in members.values():
                if member.bot or (member.id not in tracked and pilot not in {r.id for r in member.roles}):
                    continue
                try:
                    # Refresh roles immediately before applying a destructive policy.
                    if apply:
                        member = await guild.fetch_member(member.id)
                    result = await self.process(member, apply)
                    results.append(result)
                    if apply:
                        state = result.get('state')
                        if result['action'] in ('deduct', 'remove') and await self.current_pilot(member):
                            await self.sync_wallet(result['ucid'])
                        if state and state.pending:
                            await self.finish_removal(member)
                except discord.NotFound:
                    if apply:
                        self.ineligible.add(member.id)
                        await self.stop_tracking(member.id)
                    results.append(dict(user=member.id, action='stopped: left Discord'))
                except Exception as ex:
                    self.log.exception('InactivityDecay processing failed for %s', member.id)
                    results.append(dict(user=member.id, action=f'error: {ex}'))
            if apply:
                await self.deliver_notices(guild)
            # Last-seen is persisted by core; bound the event cache to recent events.
            self.connections = {u: t for u, t in self.connections.items()
                                if t > utcnow() - timedelta(days=2)}
            return results


    @tasks.loop(hours=24)
    async def reconcile(self):
        if self.get_config().get('enabled', False):
            try:
                await self.scan(apply=True)
            except Exception:
                self.log.exception('InactivityDecay scan failed; no inferred member eligibility')

    @reconcile.before_loop
    async def before_reconcile(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if after.guild.id != self.bot.guilds[0].id:
            return
        pilot = int(self.get_config().get('pilot_role_id', 0))
        had = pilot in {r.id for r in before.roles}
        has = pilot in {r.id for r in after.roles}
        if had and not has:
            # Set before awaiting a lock so an in-flight scan sees cancellation.
            self.ineligible.add(after.id)
            try:
                await self.stop_tracking(after.id, member=after)
            except Exception:
                self.log.exception('Could not clear tracking for %s; next scan retries', after.id)
        elif has and not had:
            self.ineligible.discard(after.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        if member.guild.id != self.bot.guilds[0].id:
            return
        self.ineligible.add(member.id)
        try:
            await self.stop_tracking(member.id, member=member)
        except Exception:
            self.log.exception('Could not clear departed member %s; next scan retries', member.id)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if member.guild.id == self.bot.guilds[0].id:
            # A new guild membership must never inherit an old absence or retry.
            self.ineligible.add(member.id)
            await self.stop_tracking(member.id)
            self.ineligible.discard(member.id)

    async def report(self, interaction, apply, user):
        await interaction.response.defer(ephemeral=True)
        try:
            rows = await self.scan(apply=apply, member_id=user.id if user else None)
            stream = io.StringIO()
            fields = ['user', 'action', 'group', 'last_seen', 'due', 'balance', 'proposed_balance',
                      'first_assessment', 'removal_after', 'assessments']
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(rows)
            await interaction.followup.send(
                f'{"Applied" if apply else "Preview only"}: {len(rows)} result(s). '
                'Preview shows the next assessment; apply also catches up overdue monthly periods. '
                'All dates are UTC.',
                file=discord.File(io.BytesIO(stream.getvalue().encode()), filename='inactivity-report.csv'),
                ephemeral=True)
        except Exception as ex:
            await interaction.followup.send(f'Inactivity check stopped: {ex}', ephemeral=True)

    @inactivity.command(name='preview', description='Preview inactivity actions without changing records')
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    async def preview(self, interaction: discord.Interaction, user: discord.Member | None = None):
        await self.report(interaction, False, user)

    @inactivity.command(name='scan', description='Apply due inactivity deductions and removals now')
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    async def scan_command(self, interaction: discord.Interaction, user: discord.Member | None = None):
        await self.report(interaction, True, user)

    @inactivity.command(name='leave', description='Protect a pilot; days=0 means indefinite exemption')
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    async def leave(self, interaction: discord.Interaction, user: discord.Member,
                    days: app_commands.Range[int, 0, 3650], reason: str):
        await interaction.response.defer(ephemeral=True)
        cid = self.settings()['campaign_id']
        until = utcnow() + timedelta(days=days) if days else None
        async with self.apool.connection() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                                   (f'inactivitydecay:{cid}:{user.id}',))
                if await self.current_pilot(user) is None:
                    await interaction.followup.send('This member has no Pilot role; inactivity tracking is stopped.',
                                                    ephemeral=True)
                    return
                cur = await conn.execute('SELECT payload FROM inactivitydecay_state WHERE campaign_id=%s AND discord_id=%s',
                                         (cid, user.id))
                row = await cur.fetchone()
                if row:
                    state = State.load(row[0])
                    if state.pending or state.removed:
                        await interaction.followup.send('Removal already committed. Use reinstate first.', ephemeral=True)
                        return
                    state.paused = True
                    await conn.execute('UPDATE inactivitydecay_state SET payload=%s WHERE campaign_id=%s AND discord_id=%s',
                                       (Jsonb(state.dump()), cid, user.id))
                await conn.execute('''INSERT INTO inactivitydecay_leave
                    (campaign_id,discord_id,until_at,reason,granted_by) VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT (campaign_id,discord_id) DO UPDATE
                    SET until_at=EXCLUDED.until_at,reason=EXCLUDED.reason,granted_by=EXCLUDED.granted_by''',
                                   (cid, user.id, until, reason[:1000], interaction.user.id))
                await conn.execute('''UPDATE inactivitydecay_ledger SET dm_done=TRUE,staff_done=TRUE
                    WHERE campaign_id=%s AND discord_id=%s AND kind IN ('warn_first','warn_removal','warn_entry')''', (cid,user.id))
                async with conn.cursor() as cur:
                    await self.admin_event(cur, user, 'leave_start',
                                           f'Staff {interaction.user.id} approved leave until {until or "indefinite"}: '
                                           f'{reason[:1000]}')
        await interaction.followup.send(f'Protected until {until or "staff ends the exemption"}. '
                                        'A fresh grace period starts after protection ends.', ephemeral=True)

    @inactivity.command(name='resume', description='End approved leave; a fresh grace period will start')
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    async def resume(self, interaction: discord.Interaction, user: discord.Member):
        await interaction.response.defer(ephemeral=True)
        cid = self.settings()['campaign_id']
        async with self.apool.connection() as conn:
            async with conn.transaction():
                await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                                   (f'inactivitydecay:{cid}:{user.id}',))
                deleted = await conn.execute('''DELETE FROM inactivitydecay_leave
                    WHERE campaign_id=%s AND discord_id=%s RETURNING discord_id''', (cid,user.id))
                if await deleted.fetchone():
                    async with conn.cursor() as cur:
                        await self.admin_event(cur, user, 'leave_end',
                                               f'Staff {interaction.user.id} ended approved inactivity leave.')
        await interaction.followup.send('Leave ended. Exempt Discord roles still protect this member.', ephemeral=True)

    @inactivity.command(name='reinstate', description='Reset inactivity progress; staff assigns roles separately')
    @app_commands.guild_only()
    @utils.app_has_role('DCS Admin')
    async def reinstate(self, interaction: discord.Interaction, user: discord.Member, reason: str):
        await interaction.response.defer(ephemeral=True)
        cid = self.settings()['campaign_id']
        async with self.apool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                                      (f'inactivitydecay:{cid}:{user.id}',))
                    await cur.execute('SELECT * FROM inactivitydecay_state WHERE campaign_id=%s AND discord_id=%s', (cid,user.id))
                    row = await cur.fetchone()
                    if row:
                        state = State.load(row['payload'])
                        await self.event(cur, user.id, row['player_ucid'], state, 'reinstate', 0,
                                         f'Staff {interaction.user.id} reinstated/reset inactivity: {reason[:1000]}')
                        await cur.execute('DELETE FROM inactivitydecay_state WHERE campaign_id=%s AND discord_id=%s', (cid,user.id))
                    await cur.execute('DELETE FROM inactivitydecay_leave WHERE campaign_id=%s AND discord_id=%s', (cid,user.id))
                    await cur.execute('''UPDATE inactivitydecay_ledger SET dm_done=TRUE,staff_done=TRUE
                        WHERE campaign_id=%s AND discord_id=%s AND kind IN ('warn_first','warn_removal','warn_entry')''', (cid,user.id))
        await self.bot.audit(f'Inactivity reinstatement for {user.id}: {reason}', user=interaction.user)
        await interaction.followup.send('Inactivity tracking cleared. Credits are not refunded. Tracking only runs '
                                        'while the Pilot role is held; re-enrolment receives at least the configured '
                                        'rollout notice period.', ephemeral=True)


async def setup(bot: DCSServerBot):
    for dependency in ('mission', 'creditsystem'):
        if dependency not in bot.plugins:
            raise PluginRequiredError(dependency)
    await bot.add_cog(InactivityDecay(bot, InactivityDecayListener))
