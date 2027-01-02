"""
jsh_airport's Liquids sheet, as /airbase info exports it.

    python3 -B -m pytest -q tests/test_jsh_airport_liquids.py
"""
import importlib.util
import pathlib

spec = importlib.util.spec_from_file_location(
    'liquids', pathlib.Path(__file__).resolve().parent.parent / 'plugins' / 'jsh_airport' / 'liquids.py')
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)


def test_export_names_map_to_dcs_types():
    rows = [('Aviation Gasoline', 500000), ('Diesel', 250000.0), ('Jet Fuel', 1000000), ('MW-50', 0)]
    liquids, unknown = L.parse_rows(rows)
    assert liquids == {0: 1000000, 1: 500000, 2: 0, 3: 250000} and unknown == []


def test_spellings_numbers_and_junk():
    liquids, unknown = L.parse_rows([('jet_fuel', 5), (3, 7), ('Kerosene', 9), (None, 1), ('Diesel', None), ('MW-50', -4)])
    assert liquids == {0: 5, 3: 7, 2: 0} and unknown == ['Kerosene']


def test_names_for_the_reply():
    assert [L.LIQUID_NAMES[i] for i in range(4)] == ['Jet Fuel', 'Aviation Gasoline', 'MW-50', 'Diesel']
