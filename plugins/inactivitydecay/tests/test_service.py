"""Adapter tests with real discord.py command decorators and a transactional DB double.
Run outside a live bot: PYTHONPATH=. python -m unittest plugins.inactivitydecay.tests.test_service
"""
import copy
import importlib
import logging
import sys
import types
import unittest
from datetime import datetime as D
from unittest.mock import AsyncMock, patch

import discord
from discord import app_commands
from discord.ext import commands

# The bot bootstrap requires its live node environment. Replace only that boundary.
core = types.ModuleType('core')
class Plugin(commands.Cog):
    def __class_getitem__(cls, item):
        return cls
class EventListener:
    def __class_getitem__(cls, item):
        return cls
core.Plugin = Plugin
core.Group = app_commands.Group
core.PluginRequiredError = RuntimeError
core.EventListener = EventListener
core.Server = object
core.event = lambda **kw: lambda f: f
core.utils = types.SimpleNamespace(app_has_role=lambda *a: lambda f: f)
with patch.dict(sys.modules, {'core': core}):
    service = importlib.import_module('plugins.inactivitydecay.commands')
from ..rules import fresh, record_deduction, State

UCID = 'a' * 32

class DB:
    def __init__(self):
        self.state = None
        self.points = 10000
        self.links = [dict(ucid=UCID, last_seen=D(2026,1,10), manual=True)]
        self.entries = []
        self.logs = []
        self.fail_log = False
        self.leave = None
        self.active = True
        self.notices_cancelled = False
    def connection(self):
        return Conn(self)

class Conn:
    def __init__(self, db): self.db = db
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    def transaction(self): return Tx(self.db)
    def cursor(self, **kw): return Cursor(self.db)

class Tx:
    def __init__(self, db): self.db=db
    async def __aenter__(self): self.snapshot=copy.deepcopy(self.db.__dict__)
    async def __aexit__(self, kind, value, tb):
        if kind: self.db.__dict__.update(self.snapshot)

class Cursor:
    def __init__(self, db): self.db=db; self.rows=[]
    async def __aenter__(self): return self
    async def __aexit__(self, *args): pass
    async def fetchone(self): return self.rows[0] if self.rows else None
    async def fetchall(self): return self.rows
    async def execute(self, sql, p=()):
        sql=' '.join(sql.split()); self.rows=[]
        if 'pg_advisory_xact_lock' in sql: return
        if sql.startswith('SELECT * FROM inactivitydecay_state'):
            self.rows=[copy.deepcopy(self.db.state)] if self.db.state else []
        elif sql.startswith('SELECT ucid, last_seen, manual FROM players'):
            self.rows=copy.deepcopy(self.db.links)
        elif sql.startswith('SELECT * FROM inactivitydecay_leave'):
            self.rows=[self.db.leave] if self.db.leave else []
        elif sql.startswith('SELECT id FROM campaigns'):
            self.rows=[dict(id=1)] if self.db.active else []
        elif sql.startswith('SELECT points FROM credits'):
            self.rows=[dict(points=self.db.points)] if self.db.points is not None else []
        elif sql.startswith('INSERT INTO inactivitydecay_ledger'):
            key=tuple(p[:2])+tuple(p[3:6])
            if not any(e['key']==key for e in self.db.entries):
                self.db.entries.append(dict(key=key, params=p))
                self.rows=[dict(id=len(self.db.entries))]
        elif sql.startswith('UPDATE credits SET points='):
            self.db.points=p[0]
        elif sql.startswith('INSERT INTO credits_log'):
            if self.db.fail_log: raise RuntimeError('injected credits_log failure')
            self.db.logs.append(p)
        elif sql.startswith('INSERT INTO inactivitydecay_state'):
            self.db.state=dict(campaign_id=p[0],discord_id=p[1],player_ucid=p[2],payload=p[3].obj)
        elif sql.startswith('UPDATE inactivitydecay_ledger SET dm_done=TRUE'):
            self.db.notices_cancelled = True
        elif sql.startswith('DELETE FROM inactivitydecay_state'):
            self.db.state = None
        elif sql.startswith('DELETE FROM inactivitydecay_leave'):
            self.db.leave = None
        else: raise AssertionError(f'Unexpected SQL: {sql}')

class Member:
    id=42
    bot=False
    def __init__(self):
        self.roles=[types.SimpleNamespace(id=x) for x in (1,2,999)]
        self.guild=types.SimpleNamespace(id=77, fetch_member=AsyncMock(return_value=self))
        self.fail_remove=False
        self.remove_history=[]
    async def remove_roles(self,*roles,**kw):
        if self.fail_remove: raise RuntimeError('Discord outage')
        ids={r.id for r in roles}
        self.remove_history.extend(r.id for r in roles)
        self.roles=[r for r in self.roles if r.id not in ids]

class ServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db=DB(); self.member=Member()
        self.plugin=object.__new__(service.InactivityDecay)
        self.plugin.apool=self.db
        self.plugin.bot=types.SimpleNamespace(servers={},guilds=[self.member.guild])
        self.plugin.log=logging.getLogger('test')
        self.plugin.connections={}
        self.plugin.ineligible=set()
        self.plugin.get_config=lambda: dict(campaign_id=1,pilot_role_id=1,enlisted_role_ids=[2],
                                           officer_role_ids=[3],e1_role_ids=[4],enabled=True)
        self.plugin.check_removable=lambda member: None
        self.now=patch.object(service,'utcnow',return_value=D(2026,2,10))
        self.now.start()
        self.addCleanup(self.now.stop)
        st=fresh(D(2026,1,10),D(2026,1,10),'enlisted',1)
        self.db.state=dict(campaign_id=1,discord_id=42,player_ucid=UCID,payload=st.dump())

    async def test_actual_decorators_register_admin_commands(self):
        self.assertEqual({c.name for c in service.InactivityDecay.inactivity.commands},
                         {'preview','scan','leave','resume','reinstate'})

    async def test_preview_has_no_db_writes(self):
        before=copy.deepcopy(self.db.__dict__)
        result=await self.plugin.process(self.member,False)
        self.assertEqual(result['proposed_balance'],9000)
        self.assertEqual(self.db.__dict__,before)

    async def test_repeat_apply_one_ledger_and_one_deduction(self):
        await self.plugin.process(self.member,True)
        await self.plugin.process(self.member,True)
        self.assertEqual(self.db.points,9000)
        self.assertEqual(len(self.db.logs),1)
        self.assertEqual(State.load(self.db.state['payload']).count,1)

    async def test_failure_rolls_back_balance_ledger_and_state(self):
        self.db.fail_log=True
        before=copy.deepcopy(self.db.__dict__)
        with self.assertRaisesRegex(RuntimeError,'injected'):
            await self.plugin.process(self.member,True)
        self.assertEqual(self.db.__dict__,before)

    async def test_return_after_prior_deduction_starts_new_episode(self):
        await self.plugin.process(self.member,True)
        first=self.db.state['payload']['episode']
        self.db.links[0]['last_seen']=D(2026,2,10)
        await self.plugin.process(self.member,True)
        state=State.load(self.db.state['payload'])
        self.assertNotEqual(state.episode,first)
        self.assertIsNone(state.first_at)
        self.assertEqual(self.db.points,9000)

    async def test_live_connection_wins_over_stale_database(self):
        self.plugin.connected(UCID)
        await self.plugin.process(self.member,True)
        self.assertEqual(self.db.points,10000)
        self.assertEqual(State.load(self.db.state['payload']).anchor,D(2026,2,10))

    async def test_ambiguous_links_are_skipped(self):
        self.db.links.append(dict(ucid='b'*32,last_seen=D(2026,1,1),manual=True))
        result=await self.plugin.process(self.member,True)
        self.assertTrue(result['action'].startswith('skip:'))
        self.assertEqual(self.db.points,10000)

    async def test_no_wallet_or_inactive_campaign_is_skipped(self):
        for attr,value in [('points',None),('active',False)]:
            with self.subTest(attr=attr):
                old=getattr(self.db,attr); setattr(self.db,attr,value)
                result=await self.plugin.process(self.member,True)
                self.assertTrue(result['action'].startswith('skip:'))
                setattr(self.db,attr,old)

    async def test_mixed_rank_groups_are_protected(self):
        self.member.roles.append(types.SimpleNamespace(id=3))
        result=await self.plugin.process(self.member,True)
        self.assertEqual(result['action'],'protected')
        self.assertEqual(self.db.points,10000)

    async def test_final_removal_retry_never_zeros_twice_and_preserves_other_roles(self):
        st=record_deduction(fresh(D(2025,1,10),D(2025,1,10),'enlisted',1),D(2025,2,10))
        self.db.links[0]['last_seen']=D(2025,1,10)
        self.db.state['payload']=st.dump()
        await self.plugin.process(self.member,True)
        self.assertEqual(self.db.points,0)
        self.assertTrue(State.load(self.db.state['payload']).pending)
        self.member.fail_remove=True
        with self.assertRaisesRegex(RuntimeError,'Discord outage'):
            await self.plugin.finish_removal(self.member)
        self.assertTrue(State.load(self.db.state['payload']).pending)
        self.db.points=25  # A later independent reward is not repeatedly wiped on retry.
        self.member.fail_remove=False
        await self.plugin.process(self.member,True)
        await self.plugin.finish_removal(self.member)
        await self.plugin.finish_removal(self.member)
        self.assertEqual(self.db.points,25)
        self.assertEqual([r.id for r in self.member.roles],[999])
        self.assertIsNone(self.db.state)
        self.assertEqual(self.member.remove_history,[2,1])
        self.assertEqual(len(self.db.logs),1)

    async def test_permission_failure_prevents_zeroing(self):
        st=record_deduction(fresh(D(2025,1,10),D(2025,1,10),'enlisted',1),D(2025,2,10))
        self.db.state['payload']=st.dump(); self.db.links[0]['last_seen']=D(2025,1,10)
        def fail(member): raise RuntimeError('permission')
        self.plugin.check_removable=fail
        with self.assertRaisesRegex(RuntimeError,'permission'):
            await self.plugin.process(self.member,True)
        self.assertEqual(self.db.points,10000)
        self.assertEqual(self.db.logs,[])

    async def test_e1_and_unranked_remove_without_reading_or_changing_wallet(self):
        for roles in ((1,4,999),(1,999)):
            with self.subTest(roles=roles):
                self.plugin.ineligible.clear()
                self.member.roles=[types.SimpleNamespace(id=x) for x in roles]
                self.member.remove_history=[]
                self.db.state=dict(campaign_id=1,discord_id=42,player_ucid=UCID,
                                   payload=fresh(D(2026,1,10),D(2026,1,10),'entry',1).dump())
                self.db.points=None  # No wallet is normal for entry pilots.
                self.db.active=False  # Role-only cleanup does not need an active credit campaign.
                result=await self.plugin.process(self.member,True)
                self.assertEqual(result['action'],'remove_entry')
                self.assertEqual(self.db.logs,[])
                await self.plugin.finish_removal(self.member)
                self.assertEqual([r.id for r in self.member.roles],[999])
                self.assertEqual(self.member.remove_history[-1],1)
                self.assertIsNone(self.db.state)
                self.assertIsNone(self.db.points)

    async def test_e1_unexpected_positive_balance_is_untouched(self):
        self.member.roles=[types.SimpleNamespace(id=x) for x in (1,4,999)]
        self.db.state['payload']=fresh(D(2026,1,10),D(2026,1,10),'entry',1).dump()
        await self.plugin.process(self.member,True)
        await self.plugin.finish_removal(self.member)
        self.assertEqual(self.db.points,10000)
        self.assertEqual(self.db.logs,[])

    async def test_no_pilot_stops_before_due_deduction_or_pending_removal(self):
        for pending in (False,True):
            self.db.state=dict(campaign_id=1,discord_id=42,player_ucid=UCID,
                               payload=fresh(D(2026,1,10),D(2026,1,10),'enlisted',1).dump())
            self.db.state['payload']['pending']=pending
            self.member.roles=[r for r in self.member.roles if r.id!=1]
            result=await self.plugin.process(self.member,True)
            self.assertTrue(result['action'].startswith('stopped:'))
            self.assertIsNone(self.db.state)
            self.assertTrue(self.db.notices_cancelled)
            self.assertEqual(self.db.points,10000)
            self.assertEqual(self.member.remove_history,[])

    async def test_pilot_loss_between_reads_and_mutation_cancels_deduction(self):
        calls=0
        async def fetch(member_id):
            nonlocal calls
            calls+=1
            if calls==2:
                self.member.roles=[r for r in self.member.roles if r.id!=1]
            return self.member
        self.member.guild.fetch_member.side_effect=fetch
        result=await self.plugin.process(self.member,True)
        self.assertTrue(result['action'].startswith('stopped:'))
        self.assertIsNone(self.db.state)
        self.assertEqual(self.db.points,10000)

    async def test_role_loss_event_clears_tracking_leave_and_notices(self):
        before=Member()
        self.member.roles=[r for r in self.member.roles if r.id!=1]
        self.db.leave=dict(until_at=None)
        await self.plugin.on_member_update(before,self.member)
        self.assertIsNone(self.db.state)
        self.assertIsNone(self.db.leave)
        self.assertTrue(self.db.notices_cancelled)
        self.assertEqual(self.db.points,10000)

    async def test_guild_departure_cancels_pending_work(self):
        self.db.state['payload']['pending']=True
        await self.plugin.on_member_remove(self.member)
        self.assertIsNone(self.db.state)
        self.assertTrue(self.db.notices_cancelled)
        self.assertEqual(self.db.points,10000)
        self.assertEqual(self.member.remove_history,[])

    async def test_pending_removal_stops_if_pilot_removed_by_admin(self):
        self.db.state['payload']['pending']=True
        self.member.roles=[r for r in self.member.roles if r.id!=1]
        await self.plugin.finish_removal(self.member)
        self.assertIsNone(self.db.state)
        self.assertEqual([r.id for r in self.member.roles],[2,999])

    async def test_rank_only_change_after_removal_never_enforces_roles(self):
        before=Member(); before.roles=[]
        self.member.roles=[types.SimpleNamespace(id=2)]
        self.db.state['payload']['removed']=True  # Old 1.0 completion lock.
        await self.plugin.on_member_update(before,self.member)
        self.assertEqual(self.member.remove_history,[])
        await self.plugin.process(self.member,True)
        self.assertIsNone(self.db.state)

    async def test_pilot_regrant_starts_new_cycle_without_reinstatement_command(self):
        before=Member()
        self.member.roles=[r for r in self.member.roles if r.id!=1]
        await self.plugin.on_member_update(before,self.member)
        without=copy.copy(self.member)
        self.member.roles=[types.SimpleNamespace(id=x) for x in (1,2,999)]
        await self.plugin.on_member_update(without,self.member)
        result=await self.plugin.process(self.member,True)
        self.assertEqual(result['action'],'warn_first')
        state=State.load(self.db.state['payload'])
        self.assertEqual(state.first_due,D(2026,2,17))
        self.assertEqual(state.count,0)
        self.assertEqual(self.db.points,10000)

    async def test_departed_member_rest_check_stops_without_mutation(self):
        self.member.guild.fetch_member.side_effect=discord.NotFound(
            types.SimpleNamespace(status=404,reason='Not Found'), 'Unknown Member')
        result=await self.plugin.process(self.member,True)
        self.assertTrue(result['action'].startswith('stopped:'))
        self.assertIsNone(self.db.state)
        self.assertEqual(self.db.points,10000)

    async def test_pilot_loss_after_wallet_write_rolls_back_assessment(self):
        calls=0
        async def fetch(member_id):
            nonlocal calls
            calls+=1
            if calls==4:  # Final eligibility check, after the wallet/log writes.
                self.member.roles=[r for r in self.member.roles if r.id!=1]
            return self.member
        self.member.guild.fetch_member.side_effect=fetch
        result=await self.plugin.process(self.member,True)
        self.assertTrue(result['action'].startswith('stopped:'))
        self.assertEqual(self.db.points,10000)
        self.assertEqual(self.db.logs,[])
        self.assertIsNone(self.db.state)

    async def test_external_pilot_loss_during_rank_removal_stops_remaining_roles(self):
        self.db.state['payload']['pending']=True
        self.member.roles=[types.SimpleNamespace(id=x) for x in (1,2,3,999)]
        original=self.member.remove_roles
        async def remove(*roles,**kwargs):
            await original(*roles,**kwargs)
            self.member.roles=[r for r in self.member.roles if r.id!=1]  # Administrator removes Pilot.
        self.member.remove_roles=remove
        await self.plugin.finish_removal(self.member)
        self.assertEqual(self.member.remove_history,[2])
        self.assertEqual([r.id for r in self.member.roles],[3,999])
        self.assertIsNone(self.db.state)
