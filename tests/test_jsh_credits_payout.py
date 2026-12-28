"""
death_payout and its per-ending override death_payouts.

    python3 -B -m pytest -q tests/test_jsh_credits_payout.py
"""
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location(
    'payout', pathlib.Path(__file__).resolve().parent.parent / 'plugins' / 'jsh_credits' / 'payout.py')
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)


def test_default_applies_to_every_ending():
    cfg = {'death_payout': 0.25}
    assert all(P.keep_fraction(cfg, e) == 0.25 for e in P.ENDINGS)
    assert P.keep_fraction({}, 'crash') == 0.25          # the plugin's default


def test_per_ending_override():
    cfg = {'death_payout': 0.25, 'death_payouts': {'self_kill': 0, 'eject': 0.5, 'slot_change': 1}}
    assert P.keep_fraction(cfg, 'self_kill') == 0
    assert P.keep_fraction(cfg, 'eject') == 0.5
    assert P.keep_fraction(cfg, 'slot change') == 1.0     # the listener's spelling
    assert P.keep_fraction(cfg, 'crash') == 0.25          # not listed: death_payout


def test_bad_values_are_clamped():
    assert P.keep_fraction({'death_payouts': {'crash': 3}}, 'crash') == 1.0
    assert P.keep_fraction({'death_payouts': {'crash': -1}}, 'crash') == 0.0
    assert P.keep_fraction({'death_payouts': {'crash': 'x'}}, 'crash') == 0.0


def test_a_death_settles_under_the_most_specific_ending():
    cfg = {'death_payout': 0.25, 'death_payouts': {'self_kill': 0, 'eject': 0.5}}
    # CFIT: crash arrives first, then self_kill -- still a self-kill.
    assert P.settle(cfg, ['crash', 'pilot_death', 'self_kill']) == 'self_kill'
    # Ejected: the abandoned jet's crash does not turn it into a crash.
    assert P.settle(cfg, ['eject', 'crash']) == 'eject'
    assert P.settle(cfg, ['crash', 'eject']) == 'eject'
    # Killed in the cockpit.
    assert P.settle(cfg, ['crash', 'pilot_death']) == 'pilot_death'
    # A slot change during the wait does not hide the death.
    assert P.settle(cfg, ['crash', 'slot change']) == 'crash'
