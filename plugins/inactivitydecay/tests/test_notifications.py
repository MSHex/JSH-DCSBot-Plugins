"""Exercise the real delivery/claim path with an in-memory transactional adapter."""
import asyncio
import copy
import logging
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import discord

from ..notifications import NotificationMixin
from ..rules import State, months_after


class Database:
    def __init__(self):
        self.rows = {}
        self.lock = asyncio.Lock()
        self.now = datetime.now(timezone.utc).replace(tzinfo=None)
        self.last_seen = self.now - timedelta(days=60)
        self.state = State('episode', self.last_seen, 'enlisted', 1, self.now + timedelta(days=7))
        self.leave = None

    def connection(self):
        return Connection(self)


class Connection:
    def __init__(self, db): self.db = db
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    def transaction(self): return Transaction(self.db)
    def cursor(self, **kwargs): return Cursor(self.db)
    async def execute(self, sql, args=()):
        cur = Cursor(self.db)
        await cur.execute(sql, args)
        return cur


class Transaction:
    def __init__(self, db): self.db = db
    async def __aenter__(self):
        await self.db.lock.acquire()
        self.before = copy.deepcopy(self.db.rows)
    async def __aexit__(self, kind, value, tb):
        if kind: self.db.rows = self.before
        self.db.lock.release()


class Cursor:
    def __init__(self, db): self.db = db; self.result = []
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetchone(self): return copy.deepcopy(self.result[0]) if self.result else None
    async def fetchall(self): return copy.deepcopy(self.result)
    async def execute(self, sql, args=()):
        sql = ' '.join(sql.split()); self.result = []
        if 'pg_advisory_xact_lock' in sql: return
        if sql.startswith('SELECT * FROM inactivitydecay_ledger WHERE id='):
            row = self.db.rows.get(args[0]); self.result = [row] if row else []
        elif sql.startswith('SELECT * FROM inactivitydecay_ledger'):
            self.result = [r for r in self.db.rows.values() if not r['dm_done'] or not r['staff_done']][:200]
        elif sql.startswith('SELECT * FROM inactivitydecay_state'):
            self.result = [dict(player_ucid='a'*32,payload=self.db.state.dump())] if self.db.state else []
        elif sql.startswith('SELECT ucid, last_seen, manual FROM players'):
            self.result = [dict(ucid='a'*32,last_seen=self.db.last_seen,manual=True)]
        elif sql.startswith('SELECT * FROM inactivitydecay_leave'):
            self.result = [self.db.leave] if self.db.leave else []
        elif 'NOT (kind=ANY(' in sql:
            for row in self.db.rows.values():
                if row['kind'] not in args[1]:
                    if 'SET dm_done=TRUE' in sql:
                        row.update(dm_done=True,dm_status=row.get('dm_status') or 'suppressed')
                    else:
                        row['staff_done'] = True
        elif 'SET dm_done=TRUE, dm_status=%s' in sql:
            self.db.rows[args[1]].update(dm_done=True,dm_status=args[0])
        elif 'SET dm_status=%s' in sql:
            self.db.rows[args[1]]['dm_status'] = args[0]
        elif 'SET staff_done=TRUE WHERE id=' in sql:
            self.db.rows[args[0]]['staff_done'] = True
        elif 'SET staff_done=FALSE WHERE id=' in sql:
            self.db.rows[args[0]]['staff_done'] = False
        else:
            raise AssertionError(sql)


class Harness(NotificationMixin):
    def __init__(self, db, guild, channel):
        self.apool = db
        self.bot = types.SimpleNamespace(get_channel=lambda _: channel, locals={})
        self.log = logging.getLogger('notification-test'); self.log.disabled = True
        self.notify = True
        self.active = False
        self.exempt = False
    def get_config(self): return dict(notify_pilot=self.notify,notify_channel=10)
    def settings(self): return dict(campaign_id=1,rollout_days=7,warning_days=7,final_months=6)
    def has_pilot(self, member): return member.pilot
    def exempt_role(self, member): return self.exempt
    def category(self, member): return (member.group,1)
    def active_time(self, ucid, seen): return self.apool.now if self.active else seen


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = Database()
        self.member = types.SimpleNamespace(id=42,display_name='Falcon',name='falcon',
                                            pilot=True,group='enlisted',send=AsyncMock())
        self.guild = types.SimpleNamespace(fetch_member=AsyncMock(return_value=self.member))
        self.channel = types.SimpleNamespace(guild=self.guild,send=AsyncMock())
        self.plugin = Harness(self.db,self.guild,self.channel)

    def queue(self, kind, number=1):
        row = dict(id=number,campaign_id=1,discord_id=42,player_ucid='a'*32,
                   episode='episode',kind=kind,dm_done=False,staff_done=False,dm_status=None,
                   display_name='Falcon',username='falcon',message=kind)
        self.db.rows[number] = row
        return copy.deepcopy(row)

    async def deliver(self):
        await self.plugin.deliver_notices(self.guild)

    async def test_old_reset_backlog_is_silent_and_does_not_block_warning(self):
        for number in range(1,301): self.queue('reset',number)
        self.queue('warn_first',301)
        await self.deliver()
        self.member.send.assert_awaited_once()
        self.channel.send.assert_awaited_once()
        self.assertIn('warn_first',self.member.send.call_args.args[0])

    async def test_unknown_routine_events_fail_closed(self):
        for n,kind in enumerate(('reset','enrollment','rank_change','remove','remove_entry','reinstate'),1):
            self.queue(kind,n)
        await self.deliver()
        self.member.send.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_deductions_and_administrative_events_are_staff_only(self):
        for n,kind in enumerate(('deduct','leave_start','leave_end','removed','stopped'),1):
            self.queue(kind,n)
        await self.deliver()
        self.member.send.assert_not_awaited()
        self.assertEqual(self.channel.send.await_count,5)

    async def test_repeated_scan_and_new_worker_do_not_resend(self):
        self.queue('warn_first')
        await self.deliver()
        self.plugin = Harness(self.db,self.guild,self.channel)
        await self.deliver()
        self.member.send.assert_awaited_once()
        self.channel.send.assert_awaited_once()

    async def test_concurrent_claims_send_once(self):
        self.queue('warn_first')
        other = Harness(self.db,self.guild,self.channel)
        await asyncio.gather(self.deliver(),other.deliver_notices(self.guild))
        self.member.send.assert_awaited_once()
        self.channel.send.assert_awaited_once()

    async def test_claim_survives_crash_before_send(self):
        row = self.queue('warn_first')
        self.assertIsNotNone(await self.plugin.claim_notice(self.guild,row,'dm'))
        self.plugin = Harness(self.db,self.guild,self.channel)
        await self.deliver()
        self.member.send.assert_not_awaited()
        self.assertEqual(self.db.rows[1]['dm_status'],'attempted')

    async def test_blocked_dm_is_not_retried_and_staff_sees_result(self):
        self.queue('warn_first')
        self.member.send.side_effect = discord.Forbidden(types.SimpleNamespace(status=403,reason='Forbidden'),'Blocked')
        await self.deliver(); await self.deliver()
        self.member.send.assert_awaited_once()
        self.assertEqual(self.db.rows[1]['dm_status'],'blocked')
        self.assertIn('Pilot DM: blocked',self.channel.send.call_args.args[0])

    async def test_failed_dm_not_retried_when_staff_retries(self):
        self.queue('warn_first')
        self.member.send.side_effect = RuntimeError('network failure')
        self.channel.send.side_effect = [RuntimeError('staff outage'),None]
        await self.deliver(); await self.deliver()
        self.member.send.assert_awaited_once()
        self.assertEqual(self.channel.send.await_count,2)

    async def test_live_connection_cancels_queued_warning(self):
        self.queue('warn_first'); self.plugin.active = True
        await self.deliver()
        self.member.send.assert_not_awaited(); self.channel.send.assert_not_awaited()

    async def test_recorded_connection_cancels_queued_warning(self):
        self.queue('warn_first'); self.db.last_seen = self.db.now
        await self.deliver()
        self.member.send.assert_not_awaited(); self.channel.send.assert_not_awaited()

    async def test_new_episode_cancels_stale_warning(self):
        self.queue('warn_first'); self.db.state.episode = 'new'
        await self.deliver()
        self.member.send.assert_not_awaited()

    async def test_overdue_warning_is_not_sent(self):
        self.queue('warn_first'); self.db.state.first_due = self.db.now-timedelta(days=1)
        await self.deliver()
        self.member.send.assert_not_awaited(); self.channel.send.assert_not_awaited()

    async def test_leave_and_exemption_cancel_warnings(self):
        self.queue('warn_first'); self.db.leave = dict(until_at=None)
        await self.deliver()
        self.queue('warn_first',2); self.db.leave=None; self.plugin.exempt=True
        await self.deliver()
        self.member.send.assert_not_awaited()

    async def test_no_pilot_suppresses_warnings_but_keeps_staff_audit(self):
        self.queue('warn_first'); self.queue('removed',2); self.member.pilot=False
        await self.deliver()
        self.member.send.assert_not_awaited(); self.channel.send.assert_awaited_once()
        self.assertIn('removed',self.channel.send.call_args.args[0])

    async def test_departed_member_audit_uses_saved_name(self):
        self.queue('stopped')
        self.guild.fetch_member.side_effect=discord.NotFound(types.SimpleNamespace(status=404,reason='Not Found'),'Gone')
        await self.deliver()
        self.member.send.assert_not_awaited()
        self.assertIn('Falcon',self.channel.send.call_args.args[0])

    async def test_notify_pilot_false_still_sends_staff_warning(self):
        self.queue('warn_first'); self.plugin.notify=False
        await self.deliver()
        self.member.send.assert_not_awaited(); self.channel.send.assert_awaited_once()

    async def test_entry_removal_warning_once(self):
        self.db.state.group='entry'; self.member.group='entry'; self.queue('warn_entry')
        await self.deliver(); await self.deliver()
        self.member.send.assert_awaited_once()

    async def test_ranked_removal_warning_once(self):
        self.db.state.first_at=months_after(self.db.now+timedelta(days=3),-6)
        self.db.state.count=6
        self.queue('warn_removal')
        await self.deliver(); await self.deliver()
        self.member.send.assert_awaited_once()
