import importlib.util
import pathlib
from datetime import datetime, timedelta, timezone

_p = pathlib.Path(__file__).resolve().parents[1] / 'plugins/awardautomation/boosts.py'
_spec = importlib.util.spec_from_file_location('aa_boosts', _p)
b = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(b)
T0 = datetime(2026, 11, 6, 21, 16, tzinfo=timezone.utc)


def test_tiers_as_specified():
    tiers = b.parse_tiers(None)
    assert b.tiers_due(1, tiers) == set()
    assert b.tiers_due(2, tiers) == {'boost:2'}
    assert b.tiers_due(3, tiers) == {'boost:2'}
    assert b.tiers_due(4, tiers) == {'boost:2', 'boost:4'}
    assert b.tiers_due(0, tiers) == set()


def test_count_only_the_current_run():
    old = (T0 - timedelta(days=90), 1)            # an earlier run that lapsed
    msgs = [old, (T0, 1), (T0 + timedelta(days=2), 2)]
    assert b.boost_count(msgs, T0) == 3
    assert b.boost_count(msgs, None) == 0         # every boost lapsed
    assert b.boost_count([], T0) == 1             # boosting, message not seen: at least one


def test_message_content():
    assert b.boosts_in_message('') == 1 and b.boosts_in_message('2') == 2 and b.boosts_in_message(None) == 1
