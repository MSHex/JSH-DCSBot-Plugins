"""Quiet notification routing and durable, single-attempt pilot warnings."""
from datetime import datetime, timezone

import discord
from psycopg.rows import dict_row

from .rules import State, evaluate, primary_link

WARNINGS = ('warn_first', 'warn_removal', 'warn_entry')
STAFF_AUDITS = ('deduct', 'removed', 'stopped', 'leave_start', 'leave_end')
STAFF_NOTICES = WARNINGS + STAFF_AUDITS


class NotificationMixin:
    @staticmethod
    def notice_text(member, row):
        def label(value):
            return discord.utils.escape_markdown(discord.utils.escape_mentions(' '.join(value.splitlines())))

        display = getattr(member, 'display_name', None) or row.get('display_name') or 'Unknown pilot'
        username = getattr(member, 'name', None) or row.get('username')
        who = f'**{label(display)}**' + (f' (@{label(username)})' if username else '')
        return (f'Inactivity notice #{row["id"]}\nPilot: {who}\n'
                f'Discord ID: {row["discord_id"]}\n\n{row["message"]}')

    async def warning_current(self, cur, row, member):
        if not member or not self.has_pilot(member) or self.exempt_role(member):
            return False
        group = self.category(member)
        if not group:
            return False
        await cur.execute('''SELECT * FROM inactivitydecay_state
            WHERE campaign_id=%s AND discord_id=%s''', (row['campaign_id'], row['discord_id']))
        saved = await cur.fetchone()
        if not saved or saved['player_ucid'] != row['player_ucid']:
            return False
        state = State.load(saved['payload'])
        if state.episode != row['episode']:
            return False
        await cur.execute('''SELECT ucid, last_seen, manual FROM players
            WHERE discord_id=%s AND length(ucid)=32 ORDER BY ucid''', (row['discord_id'],))
        links = await cur.fetchall()
        link = primary_link(links)
        if not link or link[0] != row['player_ucid']:
            return False
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        await cur.execute('''SELECT * FROM inactivitydecay_leave
            WHERE campaign_id=%s AND discord_id=%s''', (row['campaign_id'], row['discord_id']))
        leave = await cur.fetchone()
        if leave and (leave['until_at'] is None or leave['until_at'] > now):
            return False
        s = self.settings()
        last_seen = max(self.active_time(x['ucid'], x['last_seen'])
                        for x in links if x['manual'] and x['last_seen'] is not None)
        decision = evaluate(state, last_seen=last_seen,
                            now=now, group=group[0], grace=group[1], rollout_days=s['rollout_days'],
                            warning_days=s['warning_days'], final_months=s['final_months'])
        return decision.state.episode == row['episode'] and decision.action == row['kind']

    async def claim_notice(self, guild, queued, destination):
        """Commit the claim before sending; stale queue snapshots cannot resend it."""
        async with self.apool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                                      (f'inactivitydecay:{queued["campaign_id"]}:{queued["discord_id"]}',))
                    await cur.execute('SELECT * FROM inactivitydecay_ledger WHERE id=%s FOR UPDATE',
                                      (queued['id'],))
                    row = await cur.fetchone()
                    if not row or row[destination + '_done']:
                        return None
                    kinds = WARNINGS if destination == 'dm' else STAFF_NOTICES
                    allowed = row['kind'] in kinds
                    member = None
                    if allowed:
                        try:
                            member = await guild.fetch_member(row['discord_id'])
                        except discord.NotFound:
                            pass
                        if row['kind'] in WARNINGS:
                            allowed = await self.warning_current(cur, row, member)
                    if destination == 'dm':
                        allowed = allowed and self.get_config().get('notify_pilot', True)
                        status = 'attempted' if allowed else 'suppressed'
                        await cur.execute('''UPDATE inactivitydecay_ledger
                            SET dm_done=TRUE, dm_status=%s WHERE id=%s''', (status, row['id']))
                    else:
                        await cur.execute('UPDATE inactivitydecay_ledger SET staff_done=TRUE WHERE id=%s',
                                          (row['id'],))
                    return (row, member) if allowed else None

    async def record_delivery(self, notice_id, destination, status):
        async with self.apool.connection() as conn:
            if destination == 'dm':
                await conn.execute('UPDATE inactivitydecay_ledger SET dm_status=%s WHERE id=%s',
                                   (status, notice_id))
            elif status == 'failed':
                await conn.execute('UPDATE inactivitydecay_ledger SET staff_done=FALSE WHERE id=%s',
                                   (notice_id,))

    async def deliver_notices(self, guild):
        cid = self.settings()['campaign_id']
        async with self.apool.connection() as conn:
            # Includes backlog from older versions; silent events never occupy the send queue.
            await conn.execute('''UPDATE inactivitydecay_ledger SET dm_done=TRUE,
                dm_status=COALESCE(dm_status,'suppressed')
                WHERE campaign_id=%s AND NOT dm_done AND NOT (kind=ANY(%s))''', (cid, list(WARNINGS)))
            await conn.execute('''UPDATE inactivitydecay_ledger SET staff_done=TRUE
                WHERE campaign_id=%s AND NOT staff_done AND NOT (kind=ANY(%s))''', (cid, list(STAFF_NOTICES)))
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute('''SELECT * FROM inactivitydecay_ledger
                    WHERE campaign_id=%s AND (NOT dm_done OR NOT staff_done) ORDER BY id LIMIT 200''', (cid,))
                rows = await cur.fetchall()
        for queued in rows:
            for destination in ('dm', 'staff'):
                try:
                    claimed = await self.claim_notice(guild, queued, destination)
                except Exception:
                    self.log.exception('Could not claim notice #%s for %s', queued['id'], destination)
                    continue
                if not claimed:
                    continue
                row, member = claimed
                status = 'sent'
                try:
                    text = self.notice_text(member, row)
                    if destination == 'dm':
                        await member.send(text, allowed_mentions=discord.AllowedMentions.none())
                    else:
                        c = self.get_config()
                        channel = (self.bot.get_channel(int(c['notify_channel'])) if c.get('notify_channel') else
                                   getattr(self.bot, 'audit_channel', None) or
                                   self.bot.get_channel(self.bot.locals.get('channels', {}).get('audit', -1)))
                        if not channel or getattr(channel, 'guild', None) != guild:
                            raise RuntimeError('Staff channel unavailable or belongs to another guild')
                        if row.get('dm_status') in ('blocked', 'failed', 'attempted'):
                            text += f'\n\nPilot DM: {row["dm_status"]}; no automatic retry.'
                        await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
                except (discord.Forbidden, discord.NotFound):
                    status = 'blocked' if destination == 'dm' else 'failed'
                    self.log.warning('Notice #%s %s delivery %s', row['id'], destination, status)
                except Exception:
                    status = 'failed'
                    self.log.exception('Notice #%s %s delivery failed', row['id'], destination)
                try:
                    await self.record_delivery(row['id'], destination, status)
                except Exception:
                    self.log.exception('Could not record delivery status for notice #%s', row['id'])
