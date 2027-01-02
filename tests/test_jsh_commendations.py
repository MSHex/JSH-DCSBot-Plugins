"""
jsh_commendations: unanimous votes and the three-strike, 30-day run.

    python3 -B -m pytest -q tests/test_jsh_commendations.py
"""
import importlib.util
import pathlib
from datetime import datetime, timedelta

spec = importlib.util.spec_from_file_location(
    'logic', pathlib.Path(__file__).resolve().parent.parent / 'plugins' / 'jsh_commendations' / 'logic.py')
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)

GENERALS = {1, 2, 3, 4}          # eligible: nominator (5) and nominee already left out
T0 = datetime(2027, 1, 2, 12)


def test_one_nay_rejects_at_once():
    assert L.outcome({1: True, 2: False}, GENERALS, closed=False) == L.REJECTED


def test_all_yays_pass_at_once():
    assert L.outcome({1: True, 2: True, 3: True, 4: True}, GENERALS, closed=False) == L.PASSED
    assert L.outcome({1: True, 2: True}, GENERALS, closed=False) == L.OPEN


def test_time_up():
    assert L.outcome({1: True, 2: True}, GENERALS, closed=True, min_votes=2) == L.PASSED
    assert L.outcome({1: True}, GENERALS, closed=True, min_votes=2) == L.EXPIRED
    assert L.outcome({1: True, 2: True}, GENERALS, closed=True, require_all=True) == L.EXPIRED


def test_votes_from_non_generals_do_not_count():
    # 5 is the nominator: a nay from them, had it been recorded, changes nothing.
    assert L.outcome({5: False, 1: True, 2: True, 3: True, 4: True}, GENERALS, closed=False) == L.PASSED


def test_three_strikes_within_the_window():
    s1 = L.add_strike(None, 0, T0)
    assert (s1.count, s1.complete) == (1, False)
    s2 = L.add_strike(s1.started_at, s1.count, T0 + timedelta(days=10))
    s3 = L.add_strike(s2.started_at, s2.count, T0 + timedelta(days=29))
    assert (s3.count, s3.complete, s3.started_at) == (3, True, T0)


def test_missing_the_window_resets():
    s2 = L.add_strike(T0, 2, T0 + timedelta(days=31))
    assert (s2.count, s2.complete, s2.reset, s2.started_at) == (1, False, True, T0 + timedelta(days=31))
    assert L.lapsed(T0, T0 + timedelta(days=30, seconds=1)) and not L.lapsed(T0, T0 + timedelta(days=30))
