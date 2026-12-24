"""
Support Store rank gates: requirements and pilots as ladder positions.
Pure module, no DCSServerBot or discord needed.

    python3 -B -m pytest -q tests/test_jsh_ranks_support.py
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / 'plugins' / 'jsh_ranks'))
import support as S  # noqa: E402

LADDER = [
    'Airman Basic (E-1)', 'Airman (E-2)', 'Airman First Class (E-3)', 'Senior Airman (E-4)',
    'Staff Sergeant (E-5)', 'Technical Sergeant (E-6)', 'Master Sergeant (E-7)',
    'Senior Master Sergeant (E-8)', 'Chief Master Sergeant (E-9)',
    'Command Chief Master Sergeant (E-9S)', 'Second Lieutenant (O-1)', 'First Lieutenant (O-2)',
    'Captain (O-3)', 'Major (O-4)', 'Lieutenant Colonel (O-5)', 'Colonel (O-6)',
    'General (O-10)',                                   # granted-only, after the earned ladder
]
TABLE = {
    'Request Recon': 'E-5', 'Request Drone': 'E-9', 'Request Artillery': 'O-1',
    'Request GMLRS': 'O-2', 'Request ATACMS': 'O-2', 'Request Repair/Resupply': 'O-3',
    'Request FOB': 'O-3', 'Request 2 crates': 'O-4', 'Request Cruise Missile': 'O-5',
}


def allowed(rank, item):
    reqs, _ = S.requirements(LADDER, TABLE)
    return S.position(LADDER, rank) >= reqs[item]['pos']


def test_codes_resolve_to_the_exact_rank():
    reqs, unknown = S.requirements(LADDER, TABLE)
    assert unknown == []
    assert reqs['Request Drone']['rank'] == 'Chief Master Sergeant (E-9)'     # not E-9S
    assert reqs['Request Artillery']['rank'] == 'Second Lieutenant (O-1)'
    assert reqs['Request Cruise Missile']['rank'] == 'Lieutenant Colonel (O-5)'


def test_the_table():
    assert not allowed('Senior Airman (E-4)', 'Request Recon')
    assert allowed('Staff Sergeant (E-5)', 'Request Recon')
    assert not allowed('Staff Sergeant (E-5)', 'Request Drone')
    assert allowed('Command Chief Master Sergeant (E-9S)', 'Request Drone')   # above E-9
    assert not allowed('Command Chief Master Sergeant (E-9S)', 'Request Artillery')
    assert allowed('Second Lieutenant (O-1)', 'Request Artillery')
    assert not allowed('Major (O-4)', 'Request Cruise Missile')
    assert allowed('Lieutenant Colonel (O-5)', 'Request Cruise Missile')
    assert allowed('General (O-10)', 'Request Cruise Missile')                # granted ranks count


def test_no_rank_is_position_zero():
    assert S.position(LADDER, None) == 0
    assert S.position(LADDER, 'Not A Rank') == 0


def test_full_names_and_bad_codes():
    reqs, unknown = S.requirements(LADDER, {'A': 'Captain (O-3)', 'B': 'o-2', 'C': 'X-9'})
    assert reqs['A']['pos'] == 13 and reqs['B']['rank'] == 'First Lieutenant (O-2)'
    assert unknown == ['C']
