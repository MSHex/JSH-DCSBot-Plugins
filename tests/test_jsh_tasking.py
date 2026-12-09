"""
jsh_tasking's schedule and embed text (model.py has no Discord imports).

    python3 -B -m pytest -q tests/test_jsh_tasking.py
"""
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'plugins' / 'jsh_tasking'))

import model  # noqa: E402

UTC = timezone.utc
H6 = timedelta(hours=6)


class TestSchedule:
    def test_parse(self):
        assert model.Slot.parse('thu 19:00') == model.Slot(3, datetime(2026, 1, 1, 19).time())
        with pytest.raises(ValueError):
            model.Slot.parse('Thursday')

    def test_week_starts_monday(self):
        assert model.week_of(datetime(2026, 12, 9, 12, tzinfo=UTC)) == date(2026, 12, 7)
        assert model.week_of(datetime(2026, 12, 7, 0, 0, tzinfo=UTC)) == date(2026, 12, 7)
        assert model.week_of(datetime(2026, 12, 6, 23, 59, tzinfo=UTC)) == date(2026, 11, 30)

    def test_monday_ping_due_at_1900z_once(self):
        slot = model.Slot.parse('MON 19:00')
        assert not model.due(datetime(2026, 12, 7, 18, 59, tzinfo=UTC), slot, False, H6)
        assert model.due(datetime(2026, 12, 7, 19, 0, tzinfo=UTC), slot, False, H6)
        assert not model.due(datetime(2026, 12, 7, 19, 1, tzinfo=UTC), slot, True, H6)

    def test_late_reminder_is_skipped_after_grace(self):
        slot = model.Slot.parse('THU 19:00')
        assert model.due(datetime(2026, 12, 10, 23, 0, tzinfo=UTC), slot, False, H6)
        assert not model.due(datetime(2026, 12, 12, 10, 0, tzinfo=UTC), slot, False, H6)


def board(**kw):
    t = model.Tasking(title='BLACK HORSE 02', modules=['A-4C', 'F-5', 'F-100D'],
                      taskings=['SEAD', 'CAP'], **kw)
    pilots = [
        model.Pilot(1, 'Curse', ['A-4C', 'GCI'], ['SEAD'], tentative=True),
        model.Pilot(2, 'Papa', ['A-4C'], ['CAP']),
        model.Pilot(3, 'Kite', [], declined=True),
    ]
    return t, pilots


def as_dict(flds):
    return {n: v for n, v, _ in flds}


class TestEmbed:
    def test_markers_and_winglead(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {'SEAD': 1}, {}, []))
        assert f['A-4C (2)'] == 'Curse [SEAD★] * +\nPapa [CAP]'
        assert f['GCI (1)'] == 'Curse [SEAD★] * +'
        assert 'SEAD: Curse' in f['Taskings / Winglead ★'] and 'CAP: —' in f['Taskings / Winglead ★']

    def test_several_taskings_and_aircraft(self):
        t = model.Tasking(modules=['F-16C', 'F/A-18C'], taskings=['SEAD', 'DEAD', 'LOGI'])
        p = model.Pilot(1, 'Curse', ['F-16C', 'F/A-18C'], ['SEAD', 'DEAD'])
        f = as_dict(model.fields(t, [p], {'DEAD': 1}, {}, []))
        assert f['F-16C (1)'] == 'Curse [SEAD/DEAD★] +'
        assert f['F/A-18C (1)'] == 'Curse [SEAD/DEAD★] +'
        assert f['Taskings / Winglead ★'] == 'SEAD: —\nDEAD: Curse\nLOGI: —'

    def test_custom_markers(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {}, {'tentative': '⏳', 'multiple': '➕'}, []))
        assert f['A-4C (2)'].startswith('Curse [SEAD] ⏳ ➕')
        assert f['​'].startswith('⏳ = Tentative, ➕ = Multiple roles')

    def test_declined_not_in_slots(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {}, {}, []))
        assert f['Declined'] == 'Kite'
        assert 'Kite' not in f['A-4C (2)'] and f['Tentative'] == 'Curse'

    def test_empty_modules_hidden_support_shown(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {}, {}, []))
        assert 'F-5 (0)' not in f
        assert f['Package Planner (0)'] == 'No signups yet'

    def test_support_roles_start_their_own_row(self):
        t, pilots = board()
        flds = model.fields(t, pilots, {}, {}, [])
        names = [n for n, _, _ in flds]
        gci = names.index('GCI (1)')
        assert flds[gci - 1] == ('\u200b', '\u200b', False)     # full-width break before GCI
        assert names[gci - 2] == 'A-4C (2)'                       # after the last aircraft
        empty = model.fields(model.Tasking(modules=['F-5']), [], {}, {}, [])
        assert ('\u200b', '\u200b', False) not in empty         # no aircraft row, no break

    def test_missions_and_intel(self):
        t, pilots = board(missions=['Black Horse 02', 'Egypt Went Rogue'])
        f = as_dict(model.fields(t, pilots, {}, {}, [('Intel', 'https://x')]))
        assert f['Missions'] == 'Black Horse 02 • Egypt Went Rogue'
        assert f['Intel'] == '[Intel](https://x)'

    def test_never_more_than_25_fields(self):
        t = model.Tasking(modules=[f'M{i}' for i in range(25)], taskings=['SEAD'], missions=['x'], time=1)
        pilots = [model.Pilot(i, f'p{i}', [f'M{i}'], tentative=True) for i in range(25)]
        pilots.append(model.Pilot(99, 'd', [], declined=True))
        flds = model.fields(t, pilots, {}, {}, [('a', 'b')])
        assert len(flds) <= 25
        assert flds[-1][0] == '​'                  # the legend survives the trim

    def test_long_column_clipped(self):
        t = model.Tasking(modules=['A-4C'])
        pilots = [model.Pilot(i, 'x' * 60, ['A-4C']) for i in range(40)]
        assert all(len(v) <= 1024 for _, v, _ in model.fields(t, pilots, {}, {}, []))

    def test_body_carries_unknown_keys_safely(self):
        t = model.Tasking.from_dict({'title': 'T', 'situation': 'S', 'stale_key': 1})
        assert t.title == 'T' and 'SITUATION' in model.description(t)

    def test_parse_when(self):
        assert model.parse_when('2026-12-15 19:00') == int(datetime(2026, 12, 15, 19, tzinfo=UTC).timestamp())


class TestRoleMentions:
    def test_mentions_ids_and_mix(self):
        assert model.role_ids('<@&111111111111111111> <@&222222222222222222>') == [111111111111111111, 222222222222222222]
        assert model.role_ids('111111111111111111, 333333333333333333 <@&111111111111111111>') == \
            [111111111111111111, 333333333333333333]

    def test_nothing_usable(self):
        assert model.role_ids('') == [] and model.role_ids(None) == [] and model.role_ids('@Pilots 42') == []

    def test_render(self):
        assert model.role_mentions([1, 2]) == '<@&1> <@&2>'
