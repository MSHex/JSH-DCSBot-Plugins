"""
The Liquids sheet of a level workbook. Pure: nothing here imports DCSServerBot.

DCS numbers an airbase's liquids 0-3. `/airbase info`'s export names them as
DCSServerBot's LIQUIDS table does, so the sheet says "Jet Fuel", not 0.
"""
from typing import Optional

#: DCS liquid type by the name DCSServerBot's export writes (plugins/mission/const.py).
LIQUID_TYPES = {'jet fuel': 0, 'aviation gasoline': 1, 'mw-50': 2, 'diesel': 3}
LIQUID_NAMES = {v: k.title().replace('Mw-50', 'MW-50') for k, v in LIQUID_TYPES.items()}


def liquid_type(name) -> Optional[int]:
    """'Jet Fuel', 'jet_fuel', 'JET FUEL' or 0..3 -> 0..3; None if unknown."""
    if isinstance(name, (int, float)) and int(name) in LIQUID_NAMES:
        return int(name)
    text = str(name).strip().lower().replace('_', ' ')
    if text.isdigit() and int(text) in LIQUID_NAMES:
        return int(text)
    return LIQUID_TYPES.get(text)


def parse_rows(rows) -> tuple[dict[int, int], list[str]]:
    """(Name, Count) rows -> ({liquid type: amount}, [names not recognised])."""
    liquids, unknown = {}, []
    for row in rows:
        if not row or row[0] is None or len(row) < 2 or row[1] is None:
            continue
        kind = liquid_type(row[0])
        if kind is None:
            unknown.append(str(row[0]))
            continue
        liquids[kind] = max(0, int(float(row[1])))
    return liquids, unknown
