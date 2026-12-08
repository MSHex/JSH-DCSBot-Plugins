import unittest
from datetime import datetime as D, timedelta
from dataclasses import replace
from ..rules import State, fresh, evaluate, months_after, reduced_balance, record_deduction


class PolicyTests(unittest.TestCase):
    def plan(self, state, now, **kw):
        return evaluate(state, last_seen=kw.pop('last_seen', D(2026,1,10)), now=now,
                        group=kw.pop('group','enlisted'), grace=kw.pop('grace',1), **kw)

    def test_calendar_months_clamp_without_drifting(self):
        self.assertEqual(months_after(D(2026,1,31),1),D(2026,2,28))
        self.assertEqual(months_after(D(2026,1,31),2),D(2026,3,31))
        self.assertEqual(months_after(D(2028,1,31),1),D(2028,2,29))
        self.assertEqual(months_after(D(2026,12,31),2),D(2027,2,28))

    def test_compounding_floor_and_negative_balances(self):
        x=10000
        for expected in (9000,8100,7290):
            x=reduced_balance(x)
            self.assertEqual(x,expected)
        self.assertEqual(reduced_balance(109),99)
        self.assertEqual(reduced_balance(9),9)
        self.assertEqual(reduced_balance(0),0)
        self.assertEqual(reduced_balance(-3),-3)

    def test_old_inactivity_never_backcharges_on_enrolment(self):
        d=self.plan(None,D(2026,10,15))
        self.assertEqual(d.action,'warn_first')
        self.assertEqual(d.state.first_due,D(2026,10,22))
        self.assertIsNone(d.state.first_at)

    def test_enlisted_and_officer_grace(self):
        e=fresh(D(2026,1,10),D(2026,1,10),'enlisted',1)
        o=fresh(D(2026,1,10),D(2026,1,10),'officer',2)
        self.assertEqual(self.plan(e,D(2026,2,10)).action,'deduct')
        self.assertEqual(self.plan(o,D(2026,2,10),group='officer',grace=2).action,'waiting')
        self.assertEqual(self.plan(o,D(2026,3,10),group='officer',grace=2).action,'deduct')

    def test_first_date_is_actual_assessment_not_historical_due(self):
        st=fresh(D(2026,1,10),D(2026,1,10),'enlisted',1)
        st=record_deduction(st,D(2026,2,15))
        self.assertEqual(st.first_at,D(2026,2,15))
        self.assertEqual(self.plan(st,D(2026,3,14)).action,'waiting')
        self.assertEqual(self.plan(st,D(2026,3,15)).action,'deduct')

    def test_repeat_scan_does_not_reassess_same_month(self):
        st=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        self.assertEqual(self.plan(st,D(2026,2,10)).action,'waiting')
        st=record_deduction(st,D(2026,3,10))
        self.assertEqual(self.plan(st,D(2026,3,10)).action,'waiting')

    def test_downtime_catches_up_only_post_first_assessment(self):
        st=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        actions=0
        while self.plan(st,D(2026,5,15)).action=='deduct':
            st=record_deduction(st,D(2026,5,15)); actions+=1
        self.assertEqual(actions,3)
        self.assertEqual(st.first_at,D(2026,2,10))

    def test_six_months_strict_boundary_and_final_priority(self):
        st=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        self.assertEqual(self.plan(replace(st,count=6),D(2026,8,10)).action,'warn_removal')
        self.assertEqual(self.plan(st,D(2026,8,10,0,0,1)).action,'remove')
        self.assertEqual(self.plan(st,D(2026,12,10)).action,'remove')

    def test_final_warning_seven_days_early(self):
        st=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        self.assertEqual(self.plan(replace(st,count=6),D(2026,8,3)).action,'warn_removal')

    def test_connection_resets_full_episode_even_if_old_removal_is_due(self):
        st=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        d=self.plan(st,D(2026,9,10),last_seen=D(2026,9,9))
        self.assertEqual(d.action,'waiting')
        self.assertNotEqual(d.state.episode,st.episode)
        self.assertIsNone(d.state.first_at)
        self.assertEqual(d.state.first_due,D(2026,10,9))

    def test_rank_category_frozen_until_return(self):
        st=fresh(D(2026,1,10),D(2026,1,10),'officer',2)
        d=self.plan(st,D(2026,2,10),group='enlisted',grace=1)
        self.assertEqual(d.state.grace,2)
        self.assertEqual(d.action,'waiting')
        d=self.plan(st,D(2026,2,10),last_seen=D(2026,2,9),group='enlisted',grace=1)
        self.assertEqual(d.state.grace,1)

    def test_leave_protects_final_and_resume_gives_fresh_grace(self):
        st=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        d=self.plan(st,D(2026,9,10),protected=True)
        self.assertEqual(d.action,'protected')
        d=self.plan(d.state,D(2026,10,10))
        self.assertEqual(d.action,'waiting')
        self.assertIsNone(d.state.first_at)
        self.assertEqual(d.state.first_due,D(2026,11,10))

    def test_committed_removal_not_reversed_by_return_or_exemption(self):
        st=fresh(D(2026,1,10),D(2026,1,10),'enlisted',1)
        for flag,action in [('pending','finish_removal'),('removed','removed')]:
            d=self.plan(replace(st,**{flag:True}),D(2026,9,10),last_seen=D(2026,9,10),protected=True)
            self.assertEqual(d.action,action)

    def test_state_round_trip(self):
        st=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        self.assertEqual(State.load(st.dump()),st)

    def test_evaluate_does_not_mutate_preview_input(self):
        st=fresh(D(2026,1,10),D(2026,1,10),'enlisted',1)
        self.plan(st,D(2026,5,10),protected=True)
        self.assertFalse(st.paused)

    def test_entry_warns_and_removes_at_one_month_without_assessments(self):
        state=fresh(D(2026,1,10),D(2026,1,10),'entry',1)
        self.assertEqual(self.plan(state,D(2026,2,3),group='entry').action,'warn_entry')
        d=self.plan(state,D(2026,2,10),group='entry')
        self.assertEqual(d.action,'remove_entry')
        self.assertEqual(d.state.count,0)
        self.assertIsNone(d.state.first_at)

    def test_entry_return_resets_one_month(self):
        state=fresh(D(2026,1,10),D(2026,1,10),'entry',1)
        d=self.plan(state,D(2026,2,10),last_seen=D(2026,2,9),group='entry')
        self.assertEqual(d.action,'waiting')
        self.assertEqual(d.state.first_due,D(2026,3,9))

    def test_demoted_entry_switches_to_no_deductions_with_notice(self):
        state=record_deduction(fresh(D(2026,1,10),D(2026,1,10),'enlisted',1),D(2026,2,10))
        d=self.plan(state,D(2026,3,10),group='entry')
        self.assertEqual(d.action,'warn_entry')
        self.assertEqual(d.state.first_due,D(2026,3,17))
        self.assertEqual(d.state.count,0)

    def test_promoted_entry_switches_to_officer_grace(self):
        state=fresh(D(2026,1,10),D(2026,1,10),'entry',1)
        d=self.plan(state,D(2026,2,10),group='officer',grace=2)
        self.assertEqual(d.action,'waiting')
        self.assertEqual(d.state.first_due,D(2026,3,10))

    def test_entry_leave_prevents_due_removal(self):
        state=fresh(D(2026,1,10),D(2026,1,10),'entry',1)
        self.assertEqual(self.plan(state,D(2026,4,10),group='entry',protected=True).action,'protected')


class PrimaryLinkTest(unittest.TestCase):
    def test_most_recent_verified_wins(self):
        from datetime import datetime as D
        from plugins.inactivitydecay.rules import primary_link
        links = [dict(ucid='a', last_seen=D(2026, 1, 1), manual=True),
                 dict(ucid='b', last_seen=D(2026, 2, 1), manual=True),
                 dict(ucid='c', last_seen=D(2026, 3, 1), manual=False),   # unverified: ignored
                 dict(ucid='d', last_seen=None, manual=True)]             # never seen: ignored
        self.assertEqual(primary_link(links), ('b', D(2026, 2, 1)))
        self.assertIsNone(primary_link([dict(ucid='c', last_seen=D(2026, 3, 1), manual=False)]))
