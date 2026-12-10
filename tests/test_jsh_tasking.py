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
    t = model.Tasking(title='BLACK HORSE 02', fixed_wing=['A-4C', 'F-5', 'F-100D'],
                      taskings=['SEAD', 'CAP'], **kw)
    pilots = [
        model.Pilot(1, 'Curse', {'A-4C': ['SEAD'], 'GCI': []}, unsure=True),
        model.Pilot(2, 'Papa', {'A-4C': ['CAP']}),
        model.Pilot(3, 'Kite', {}, declined=True),
    ]
    return t, pilots


def as_dict(flds):
    return {n: v for n, v, _ in flds}


class TestEmbed:
    def test_markers_and_winglead(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {'SEAD': 1}, {}, []))
        assert f['A-4C (2)'] == '• Curse [SEAD★] * +\n• Papa [CAP]'
        assert f['GCI (1)'] == '• Curse * +'               # no tasking is flown as GCI
        assert 'SEAD: Curse' in f['Taskings / Winglead ★'] and 'CAP: —' in f['Taskings / Winglead ★']

    def test_taskings_belong_to_each_aircraft(self):
        t = model.Tasking(fixed_wing=['F/A-18C'], rotary_wing=['Ka-50'], taskings=['CAS', 'DEAD', 'Strike'])
        p = model.Pilot(1, 'Curse', {'F/A-18C': ['DEAD', 'Strike'], 'Ka-50': ['CAS']})
        f = as_dict(model.fields(t, [p], {'DEAD': 1}, {}, []))
        assert f['F/A-18C (1)'] == '• Curse [DEAD★/Strike] +'
        assert f['Ka-50 (1)'] == '• Curse [CAS] +'
        assert f['Taskings / Winglead ★'] == 'CAS: —\nDEAD: Curse\nStrike: —'
        assert p.taskings == ['DEAD', 'Strike', 'CAS']

    def test_fixed_and_rotary_wing_on_their_own_rows(self):
        t = model.Tasking(fixed_wing=['F-16C'], rotary_wing=['Ka-50'])
        pilots = [model.Pilot(1, 'A', {'F-16C': []}), model.Pilot(2, 'B', {'Ka-50': [], 'GCI': []})]
        names = [n for n, _, _ in model.fields(t, pilots, {}, {}, [])]
        assert names[:5] == ['F-16C (1)', '\u200b', 'Ka-50 (1)', '\u200b', 'GCI (1)']
        only_rw = [n for n, _, _ in model.fields(t, pilots[1:], {}, {}, [])]
        assert only_rw[:3] == ['Ka-50 (1)', '\u200b', 'GCI (1)']       # no empty fixed-wing row

    def test_support_roles_start_their_own_row(self):
        t, pilots = board()
        flds = model.fields(t, pilots, {}, {}, [])
        names = [n for n, _, _ in flds]
        gci = names.index('GCI (1)')
        assert flds[gci - 1] == model.BREAK and names[gci - 2] == 'A-4C (2)'
        empty = model.fields(model.Tasking(fixed_wing=['F-5']), [], {}, {}, [])
        assert model.BREAK not in empty

    def test_unsure_replaces_tentative(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {}, {}, []))
        assert f['Unsure'] == 'Curse' and 'Tentative' not in f
        assert f['\u200b'].startswith('* = Unsure')
        # A pre-1.2 `tentative` marker setting still applies, as `unsure`.
        assert model.markers_of({'tentative': '⏳'})['unsure'] == '⏳'
        assert model.markers_of({'tentative': '⏳'}, {'unsure': '?'})['unsure'] == '?'

    def test_no_mods_or_host(self):
        t, pilots = board(map='Syria')
        f = as_dict(model.fields(t, pilots, {}, {}, []))
        assert 'Required Mods' not in f and 'Host' not in f and f['Map'] == 'Syria'
        legacy = model.Tasking.from_dict({'mods': 'x', 'host': 'y', 'map': ''})
        assert 'Map' not in as_dict(model.fields(legacy, [], {}, {}, []))

    def test_time_links_the_discord_event(self):
        t, pilots = board(time=1765998000, event_url='https://discord.com/events/1/2')
        f = as_dict(model.fields(t, pilots, {}, {}, []))
        assert f['Time'] == '<t:1765998000:F> (<t:1765998000:R>) — [Event](https://discord.com/events/1/2)'

    def test_legacy_modules_become_fixed_wing(self):
        t = model.Tasking.from_dict({'modules': ['A-4C', 'F-5']})
        assert t.fixed_wing == ['A-4C', 'F-5'] and t.rotary_wing == [] and t.aircraft == ['A-4C', 'F-5']

    def test_signup_checked_against_the_event(self):
        t = model.Tasking(fixed_wing=['F-16C'], rotary_wing=['Ka-50'], taskings=['CAS'])
        assert model.unknown_aircraft_taskings({'Ka-50': ['CAS']}, t) == []
        assert model.unknown_aircraft_taskings({'Mi-8': ['CAS'], 'F-16C': ['AAR']}, t) == ['Mi-8', 'AAR']

    def test_capabilities_filter_each_aircraft(self):
        t = model.Tasking(fixed_wing=['F-15C', 'F-16C'], rotary_wing=['Mi-24P'],
                          taskings=['SEAD', 'CAP', 'CAS', 'Logistics'])
        caps = {'Mi-24P': ['CAS', 'Logistics', 'CSAR'], 'F-15C': ['cap']}
        assert model.taskings_for('Mi-24P', t, caps) == ['CAS', 'Logistics']   # event order, CSAR not offered
        assert model.taskings_for('F-15C', t, caps) == ['CAP']                 # case-insensitive
        assert model.taskings_for('F-16C', t, caps) == t.taskings             # unlisted: everything
        assert model.unknown_aircraft_taskings({'Mi-24P': ['CAP', 'CAS']}, t, caps) == ['Mi-24P: CAP']
        assert model.unknown_aircraft_taskings({'Mi-24P': ['CAP']}, t) == []   # no table, no limit

    def test_mission_briefing_in_discord_markdown(self):
        m = {'name': 'Black Horse 02', 'subtitle': 'Fulda Gap, 1972',
             'sections': [model.parse_section('SITUATION\nFor twenty years...\n\n- *Meiningen*'),
                          model.parse_section('NOTES\nPersistent campaign.')]}
        assert model.description(model.Tasking(), [m]) == (
            '**Fulda Gap, 1972**\n\n**SITUATION**\nFor twenty years...\n\n- *Meiningen*\n\n'
            '**NOTES**\nPersistent campaign.')
        two = model.description(model.Tasking(), [m, {'name': 'Egypt', 'sections': []}])
        assert two.startswith('__**Black Horse 02**__') and two.endswith('__**Egypt**__')

    def test_section_boxes(self):
        assert model.parse_section('  \n ') is None
        assert model.parse_section('NOTES') == {'heading': 'NOTES', 'text': ''}
        sec = {'heading': 'NOTES', 'text': 'a\nb'}
        assert model.parse_section(model.section_box(sec)) == sec

    def test_legacy_briefing_moves_to_a_mission(self):
        assert model.legacy_briefing({'title': 'T'}) is None
        assert model.legacy_briefing({'subtitle': 'S', 'situation': 'x', 'notes': 'y'}) == {
            'subtitle': 'S', 'sections': [{'heading': 'SITUATION', 'text': 'x'}, {'heading': 'NOTES', 'text': 'y'}]}

    def test_briefing_capped_at_discord_limit(self):
        m = {'name': 'Long', 'sections': [{'heading': 'X', 'text': 'y' * 5000}]}
        assert len(model.description(model.Tasking(), [m])) == model.DESCRIPTION_MAX

    def test_custom_markers(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {}, {'unsure': '⏳', 'multiple': '➕'}, []))
        assert f['A-4C (2)'].startswith('• Curse [SEAD] ⏳ ➕')
        assert f['\u200b'].startswith('⏳ = Unsure, ➕ = Multiple roles')

    def test_declined_not_in_slots(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {}, {}, []))
        assert f['Declined'] == 'Kite'
        assert 'Kite' not in f['A-4C (2)'] and f['Unsure'] == 'Curse'

    def test_empty_modules_hidden_support_shown(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, {}, {}, []))
        assert 'F-5 (0)' not in f
        assert f['Game Master (0)'] == 'No signups yet'

    def test_missions_and_intel(self):
        t, pilots = board(missions=['Black Horse 02', 'Egypt Went Rogue'])
        f = as_dict(model.fields(t, pilots, {}, {}, [('Intel', 'https://x')]))
        assert f['Missions'] == 'Black Horse 02 • Egypt Went Rogue'
        assert f['Intel'] == '[Intel](https://x)'

    def test_never_more_than_25_fields(self):
        t = model.Tasking(fixed_wing=[f'M{i}' for i in range(25)], taskings=['SEAD'], missions=['x'], time=1)
        pilots = [model.Pilot(i, f'p{i}', {f'M{i}': []}, unsure=True) for i in range(25)]
        pilots.append(model.Pilot(99, 'd', {}, declined=True))
        flds = model.fields(t, pilots, {}, {}, [('a', 'b')])
        assert len(flds) <= 25
        assert flds[-1][0] == '\u200b'                 # the legend survives the trim

    def test_long_column_clipped(self):
        t = model.Tasking(fixed_wing=['A-4C'])
        pilots = [model.Pilot(i, 'x' * 60, {'A-4C': []}) for i in range(40)]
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
