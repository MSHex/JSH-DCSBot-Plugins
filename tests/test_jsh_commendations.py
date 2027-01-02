"""
jsh_commendations: the vote, the veto, the medal ladder and the strike window.

    python3 -B -m pytest -q tests/test_jsh_commendations.py
"""
import importlib.util
import pathlib
from datetime import date, datetime, timedelta

spec = importlib.util.spec_from_file_location(
    'logic', pathlib.Path(__file__).resolve().parent.parent / 'plugins' / 'jsh_commendations' / 'logic.py')
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

GENERALS = {1, 2, 3, 4}          # General Officers, less the nominee
Y, N, A = L.YAY, L.NAY, L.ABSTAIN
T0 = datetime(2027, 1, 2, 12)


def test_veto_rejects_whatever_the_votes():
    assert L.outcome({1: Y, 2: Y, 3: Y, 4: Y}, GENERALS, closed=False, vetoed=True) == L.VETOED


def test_not_unanimous_more_yays_than_nays():
    assert L.outcome({1: Y, 2: Y, 3: N, 4: A}, GENERALS, closed=False) == L.PASSED     # everyone voted
    assert L.outcome({1: Y, 2: N, 3: A, 4: A}, GENERALS, closed=False) == L.REJECTED   # a tie fails


def test_open_until_everyone_votes_or_time_is_up():
    assert L.outcome({1: Y, 2: Y}, GENERALS, closed=False) == L.OPEN
    assert L.outcome({1: Y, 2: Y}, GENERALS, closed=True) == L.PASSED
    assert L.outcome({1: Y}, GENERALS, closed=True, min_votes=2) == L.REJECTED
    assert L.outcome({}, GENERALS, closed=True) == L.EXPIRED
    assert L.outcome({1: A, 2: A}, GENERALS, closed=True) == L.EXPIRED


def test_only_general_officers_count():
    # 9 is a Senior Officer nominator: not eligible, so their "vote" is ignored.
    assert L.outcome({9: Y, 1: Y}, GENERALS, closed=True, min_votes=2) == L.REJECTED


def test_medal_ladder_needs_the_one_before():
    ladder = L.DEFAULT_LADDER
    assert L.available(ladder, []) == ['Air Medal']
    assert L.available(ladder, ['Air Medal']) == ['Air Medal', 'Bronze Star Medal']
    assert L.available(ladder, ['air medal', 'Bronze Star Medal']) == ladder[:3]
    # A Silver Star without the Distinguished Flying Cross still stops at the DFC.
    assert L.available(ladder, ['Air Medal', 'Bronze Star Medal', 'Silver Star']) == ladder[:3]
    assert L.available(ladder, ladder) == ladder


def test_event_days():
    assert L.event_day(date(2027, 1, 1)) == 'Friday' and L.event_day(date(2027, 1, 3)) == 'Sunday'
    assert L.event_day(date(2027, 1, 2)) is None
    assert L.last_event_date(date(2027, 1, 2), 'Friday') == date(2027, 1, 1)
    assert L.last_event_date(date(2027, 1, 2), 'Sunday') == date(2026, 12, 27)
    assert L.last_event_date(date(2027, 1, 3), 'Sunday') == date(2027, 1, 3)


def test_three_strikes_within_30_days_is_the_default():
    first = L.add_strike(None, 0, T0)
    assert (first.count, first.complete) == (1, False)
    assert L.add_strike(None, 0, T0, strikes=1).complete
    s = L.add_strike(None, 0, T0, strikes=3)
    s = L.add_strike(s.started_at, s.count, T0 + timedelta(days=10), strikes=3)
    s = L.add_strike(s.started_at, s.count, T0 + timedelta(days=29), strikes=3)
    assert (s.count, s.complete) == (3, True)
    late = L.add_strike(T0, 2, T0 + timedelta(days=31), strikes=3)
    assert (late.count, late.reset, late.complete) == (1, True, False)


def test_ladder_matches_the_hand_granted_rewards_less_the_dsm():
    # awardautomation.yaml's manual_rewards, as JSH runs it.
    manual = {'Medal of Honor': 5000, 'Distinguished Service Medal': 4000, 'Silver Star': 3500,
              'Distinguished Flying Cross': 2500, 'Bronze Star Medal': 2000, 'Air Medal': 1500}
    assert set(L.DEFAULT_LADDER) == set(manual) - {'Distinguished Service Medal'}
    # Lowest to highest, as the ladder must run.
    assert L.DEFAULT_LADDER == sorted(L.DEFAULT_LADDER, key=manual.get)
