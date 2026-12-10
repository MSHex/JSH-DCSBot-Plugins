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
    def test_markers(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, [], {}, []))
        assert f['A-4C (2)'] == '• Curse [SEAD] * +\n• Papa [CAP]'
        assert f['GCI (1)'] == '• Curse * +'               # no tasking is flown as GCI
        assert 'Taskings / Winglead ★' not in f              # flights replace the per-tasking winglead
        assert f['Packages'] == 'No flights yet: **Create flight** to start one.'
        assert f['\u200b'].endswith('★ = Flight lead')

    def test_taskings_belong_to_each_aircraft(self):
        t = model.Tasking(fixed_wing=['F/A-18C'], rotary_wing=['Ka-50'], taskings=['CAS', 'DEAD', 'Strike'])
        p = model.Pilot(1, 'Curse', {'F/A-18C': ['DEAD', 'Strike'], 'Ka-50': ['CAS']})
        f = as_dict(model.fields(t, [p], [], {}, []))
        assert f['F/A-18C (1)'] == '• Curse [DEAD/Strike] +'
        assert f['Ka-50 (1)'] == '• Curse [CAS] +'
        assert p.taskings == ['DEAD', 'Strike', 'CAS']

    def test_fixed_and_rotary_wing_on_their_own_rows(self):
        t = model.Tasking(fixed_wing=['F-16C'], rotary_wing=['Ka-50'])
        pilots = [model.Pilot(1, 'A', {'F-16C': []}), model.Pilot(2, 'B', {'Ka-50': [], 'GCI': []})]
        names = [n for n, _, _ in model.fields(t, pilots, [], {}, [])]
        assert names[:5] == ['F-16C (1)', '\u200b', 'Ka-50 (1)', '\u200b', 'GCI (1)']
        only_rw = [n for n, _, _ in model.fields(t, pilots[1:], [], {}, [])]
        assert only_rw[:3] == ['Ka-50 (1)', '\u200b', 'GCI (1)']       # no empty fixed-wing row

    def test_support_roles_start_their_own_row(self):
        t, pilots = board()
        flds = model.fields(t, pilots, [], {}, [])
        names = [n for n, _, _ in flds]
        gci = names.index('GCI (1)')
        assert flds[gci - 1] == model.BREAK and names[gci - 2] == 'A-4C (2)'
        empty = model.fields(model.Tasking(fixed_wing=['F-5']), [], [], {}, [])
        assert model.BREAK not in empty

    def test_unsure_replaces_tentative(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, [], {}, []))
        assert f['Unsure'] == 'Curse' and 'Tentative' not in f
        assert f['\u200b'].startswith('* = Unsure')
        # A pre-1.2 `tentative` marker setting still applies, as `unsure`.
        assert model.markers_of({'tentative': '⏳'})['unsure'] == '⏳'
        assert model.markers_of({'tentative': '⏳'}, {'unsure': '?'})['unsure'] == '?'

    def test_no_mods_or_host(self):
        t, pilots = board(map='Syria')
        f = as_dict(model.fields(t, pilots, [], {}, []))
        assert 'Required Mods' not in f and 'Host' not in f and f['Map'].removesuffix('\n\u200b') == 'Syria'
        legacy = model.Tasking.from_dict({'mods': 'x', 'host': 'y', 'map': ''})
        assert 'Map' not in as_dict(model.fields(legacy, [], [], {}, []))

    def test_time_links_the_discord_event(self):
        t, pilots = board(time=1765998000, event_url='https://discord.com/events/1/2')
        f = as_dict(model.fields(t, pilots, [], {}, []))
        assert f['Time'].removesuffix('\n\u200b') == '<t:1765998000:F> (<t:1765998000:R>) — [Event](https://discord.com/events/1/2)'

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
        f = as_dict(model.fields(t, pilots, [], {'unsure': '⏳', 'multiple': '➕'}, []))
        assert f['A-4C (2)'].startswith('• Curse [SEAD] ⏳ ➕')
        assert f['\u200b'].startswith('⏳ = Unsure, ➕ = Multiple roles')

    def test_declined_not_in_slots(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, [], {}, []))
        assert f['Declined'] == 'Kite'
        assert 'Kite' not in f['A-4C (2)'] and f['Unsure'] == 'Curse'

    def test_empty_modules_hidden_support_shown(self):
        t, pilots = board()
        f = as_dict(model.fields(t, pilots, [], {}, []))
        assert 'F-5 (0)' not in f
        assert f['Game Master (0)'] == 'No signups yet'

    def test_missions_and_intel(self):
        t, pilots = board(missions=['Black Horse 02', 'Egypt Went Rogue'])
        f = as_dict(model.fields(t, pilots, [], {}, [('Intel', 'https://x')]))
        assert f['Missions'].removesuffix('\n\u200b') == 'Black Horse 02 • Egypt Went Rogue'
        assert f['Intel'] == '[Intel](https://x)'

    def test_never_more_than_25_fields(self):
        t = model.Tasking(fixed_wing=[f'M{i}' for i in range(25)], taskings=['SEAD'], missions=['x'], time=1)
        pilots = [model.Pilot(i, f'p{i}', {f'M{i}': []}, unsure=True) for i in range(25)]
        pilots.append(model.Pilot(99, 'd', {}, declined=True))
        flds = model.fields(t, pilots, [], {}, [('a', 'b')])
        assert len(flds) <= 25
        assert flds[-1][0] == '\u200b'                 # the legend survives the trim

    def test_long_column_clipped(self):
        t = model.Tasking(fixed_wing=['A-4C'])
        pilots = [model.Pilot(i, 'x' * 60, {'A-4C': []}) for i in range(40)]
        assert all(len(v) <= 1024 for _, v, _ in model.fields(t, pilots, [], {}, []))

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


# ------------------------------------------------------------------ flights
def flight(fid=1, seats=(), similar=False, taskings=('SEAD', 'DEAD'), primary='SEAD', callsign='Weasel', number=1):
    return model.Flight(fid, list(taskings), primary, callsign, number, similar,
                        [model.Seat(n, uid, name, ac, model.crew_of(ac)[1]) for n, uid, name, ac in seats])


EVENT = model.Tasking(fixed_wing=['F-16C', 'F/A-18C', 'F-15C', 'JF-17', 'F-14 Pilot', 'F-14 RIO'],
                      rotary_wing=['Ka-50', 'Mi-24P', 'AH-64D Pilot', 'AH-64D CPG'],
                      taskings=['CAP', 'SEAD', 'DEAD', 'Strike', 'CAS', 'CSAR', 'LOGI'])
CAPS = {'AH-64D Pilot': ['CAS', 'DEAD'], 'AH-64D CPG': ['CAS', 'DEAD'], 'F-15C': ['CAP'], 'JF-17': ['CAP', 'SEAD', 'DEAD', 'Strike', 'CAS'], 'Ka-50': ['CAS', 'DEAD'],
        'Mi-24P': ['CAS', 'CSAR', 'LOGI']}


class TestCallsigns:
    def test_pools_by_primary_role(self):
        pools = model.pools_of(None)
        assert model.pool_for('SEAD', False, pools)[0] == 'Weasel'
        assert model.pool_for('cas', True, pools)[0] == 'Apache'        # a helicopter flying CAS
        assert model.pool_for('CSAR', True, pools)[0] == 'Jolly'        # CSAR keeps its own pool
        assert model.pool_for('LOGI', False, pools)[0] == 'Herky'       # alias of Logistics
        assert model.pool_for('Unknown', False, pools) == []

    def test_yaml_replaces_a_role_and_keeps_the_rest(self):
        pools = model.pools_of({'sead': ['Fox Hound'], 'CAP': []})
        assert pools['SEAD'] == ['Fox Hound'] and pools['CAP'] == model.DEFAULT_POOLS['CAP']

    def test_no_ai_awacs_or_tanker_names(self):
        every = {n.casefold() for names in model.DEFAULT_POOLS.values() for n in names}
        assert not every & {'overlord', 'magic', 'wizard', 'focus', 'darkstar', 'texaco', 'arco', 'shell'}

    def test_draw_prefers_unused_names_then_numbers_on(self):
        import random
        rng = random.Random(7)
        pool = ['Weasel', 'Wild']
        first = model.draw_callsign(pool, [], rng)
        assert first[1] == 1 and first[0] in pool
        second = model.draw_callsign(pool, [first], rng)
        assert second[1] == 1 and second[0] != first[0]                # an unused name first
        third = model.draw_callsign(pool, [first, second], rng)
        assert third[1] == 2                                            # all used: next number
        assert model.draw_callsign([], [], rng) is None

    def test_next_number(self):
        assert model.next_number('Weasel', [('Weasel', 1), ('weasel', 3)]) == 2


class TestFlights:
    def test_similar_takes_the_leads_type_only(self):
        f = flight(seats=[(1, 1, 'Red', 'F-16C')], similar=True)
        assert model.joinable_aircraft(f, ['F/A-18C', 'F-16C'], EVENT, CAPS) == ['F-16C']

    def test_dissimilar_takes_any_aircraft_flying_one_tasking(self):
        f = flight(seats=[(1, 1, 'Red', 'F-16C')], taskings=('CAP', 'Strike'), primary='CAP')
        assert model.joinable_aircraft(f, ['F-15C', 'Mi-24P', 'F/A-18C'], EVENT, CAPS) == ['F-15C', 'F/A-18C']

    def test_one_type_per_element(self):
        f = flight(seats=[(1, 1, 'A', 'F/A-18C')])
        assert model.seat_for(f, 'F-16C') == 3                          # its own element
        f.seats.append(model.Seat(3, 2, 'B', 'F-16C'))
        assert model.seat_for(f, 'F-16C') == 4                          # beside the other F-16
        assert model.seat_for(f, 'F/A-18C') == 2
        same = flight(seats=[(1, 1, 'A', 'F-16C')], similar=True)
        assert model.seat_for(same, 'F-16C') == 2
        full = flight(seats=[(n, n, 'x', 'F-16C') for n in range(1, 5)])
        assert model.seat_for(full, 'F-16C') is None

    def test_flight_column(self):
        f = flight(seats=[(1, 1, 'Dragon 1-1 | Goku', 'F/A-18C'), (2, 2, 'Dagger 1-2 | Wraith', 'F-15C')],
                   taskings=('CAP', 'Strike'), primary='Strike', callsign='Iron')
        assert f.title() == 'Iron 1 · Strike/CAP · mixed'
        assert model.flight_text(f, EVENT, CAPS, model.markers_of(None)) == (
            '1-1 ★ Dragon 1-1 | Goku — F/A-18C\n1-2 Dagger 1-2 | Wraith — F-15C [CAP]\n*2 open*')
        same = flight(seats=[(1, 1, 'Red', 'F-16C')], similar=True, callsign='Viper', number=2)
        assert same.title() == 'Viper 2 · SEAD/DEAD · F-16C only'
        assert model.flight_text(same, EVENT, CAPS, model.markers_of(None)) == '2-1 ★ Red\n*3 open*'

    def test_packages_on_the_post(self):
        flights = [flight(1, [(1, 1, 'Red', 'F-16C'), (2, 2, 'Curse', 'F/A-18C')]),
                   flight(2, [(1, 3, 'Goku', 'Ka-50')], taskings=('CAS',), primary='CAS', callsign='Apache')]
        names = [n for n, _, _ in model.fields(EVENT, [], flights, {}, [])]
        assert names[:4] == ['Packages', 'Weasel 1 · SEAD/DEAD · mixed', 'Apache 1 · CAS · mixed', '\u200b']
        # A blank line between the details above and Packages.
        spaced = as_dict(model.fields(model.Tasking(taskings=['CAP'], missions=['Egypt Went Rogue']), [], flights, {}, []))
        assert spaced['Missions'] == 'Egypt Went Rogue\n\u200b'
        # The count is the heading's text: no blank placeholder line under it.
        assert model.fields(EVENT, [], flights, {}, [])[0][1] == '2 flights · 3 aircraft · 5 open'

    def test_many_flights_fold_into_lines_within_25_fields(self):
        t = model.Tasking(fixed_wing=[f'M{i}' for i in range(10)], taskings=['CAP'], time=1)
        pilots = [model.Pilot(i, f'p{i}', {f'M{i}': ['CAP']}) for i in range(10)]
        flights = [flight(i, [(1, i, f'p{i}', f'M{i}')], taskings=('CAP',), primary='CAP',
                          callsign='Eagle', number=i) for i in range(1, 13)]
        flds = model.fields(t, pilots, flights, {}, [('Intel', 'https://x')])
        names = [n for n, _, _ in flds]
        assert len(flds) <= 25 and 'More flights' in names and 'Intel' in names
        more = dict((n, v) for n, v, _ in flds)['More flights']
        assert more.splitlines()[-1].startswith('**Eagle 12 · CAP · mixed** · ★ p12')


class TestMulticrew:
    def test_crew_positions_from_module_names(self):
        assert model.crew_of('AH-64D CPG') == ('AH-64D', 'CPG')
        assert model.crew_of('F-14 RIO') == ('F-14', 'RIO')
        assert model.crew_of('F-16C') == ('F-16C', '')
        assert model.crew_of('Mi-24P') == ('Mi-24P', '')
        # The yaml can name any other pair.
        assert model.crew_of('Huey Door', {'UH-1H': ['UH-1H', 'Huey Door']}) == ('UH-1H', 'Huey Door')
        assert model.crew_positions('AH-64D', EVENT) == ['Pilot', 'CPG']

    def test_a_crew_shares_one_aircraft_seat(self):
        f = flight(seats=[(1, 1, 'Curse', 'AH-64D Pilot')], taskings=('CAS',), primary='CAS', callsign='Apache')
        assert model.seat_for(f, 'AH-64D CPG') == 1                     # into the lead's AH-64D
        f.seats.append(model.Seat(1, 2, 'Fred', 'AH-64D CPG', 'CPG'))
        assert model.seat_for(f, 'AH-64D CPG') == 2                     # that one is full: a second AH-64D
        f.seats += [model.Seat(2, 3, 'A', 'AH-64D Pilot', 'Pilot'), model.Seat(2, 4, 'B', 'AH-64D CPG', 'CPG')]
        assert len(f.seats) == 4 and f.open == 2                        # 4 people, 2 aircraft, 2 seats left
        assert model.joinable_aircraft(f, ['AH-64D CPG', 'Ka-50'], EVENT, CAPS) == ['AH-64D CPG', 'Ka-50']

    def test_crewed_flight_on_the_post(self):
        f = flight(seats=[(1, 1, 'Curse', 'AH-64D Pilot'), (1, 2, 'Fred', 'AH-64D CPG'),
                          (2, 3, 'Goku', 'AH-64D CPG')], taskings=('CAS',), primary='CAS', callsign='Apache')
        assert f.lead.name == 'Curse'
        assert model.flight_text(f, EVENT, CAPS, model.markers_of(None)) == (
            '1-1 ★ Curse (Pilot) · Fred (CPG) — AH-64D\n'
            '1-2 Goku (CPG) · *Pilot open* — AH-64D\n*2 open*')
        assert model.fields(EVENT, [], [f], {}, [])[0][1] == '1 flight · 2 aircraft (3 crew) · 2 open'

    def test_the_pilot_leads_a_crewed_lead_aircraft(self):
        f = flight(seats=[(1, 2, 'Fred', 'AH-64D CPG'), (1, 1, 'Curse', 'AH-64D Pilot')], similar=True)
        assert f.lead.name == 'Curse' and f.aircraft == 'AH-64D'
        assert model.flight_text(f, EVENT, CAPS, model.markers_of(None)).startswith(
            '1-1 ★ Curse (Pilot) · Fred (CPG)')                          # the event's crew order, pilot first
        assert model.joinable_aircraft(f, ['Ka-50', 'AH-64D CPG'], EVENT, CAPS) == ['AH-64D CPG']   # Similar by type

    def test_full_at_four_aircraft(self):
        f = flight(seats=[(n, n, 'x', 'F-16C') for n in range(1, 5)])
        assert model.joinable_aircraft(f, ['F-16C'], EVENT, CAPS) == []

    def test_a_closed_aircraft_takes_no_crew(self):
        f = flight(seats=[(1, 1, 'Curse', 'AH-64D Pilot')], taskings=('CAS',), primary='CAS', callsign='Apache')
        f.seats[0].closed = True
        assert model.seat_for(f, 'AH-64D CPG') == 2                     # not into Curse's closed AH-64D
        assert model.flight_text(f, EVENT, CAPS, model.markers_of(None)).startswith(
            '1-1 ★ Curse (Pilot) · *crew closed*')                       # instead of "CPG open"


class TestRadio:
    def test_formats(self):
        assert model.parse_radio('251') == '251.000 MHz'                 # above 126: a frequency
        assert model.parse_radio('38.5mhz') == '38.500 MHz'
        assert model.parse_radio('251,5') == '251.500 MHz'                # a decimal comma
        assert model.parse_radio('251.000 MHz') == '251.000 MHz'
        assert model.parse_radio('121.5') == '121.500 MHz'                # a decimal: a frequency
        assert model.parse_radio('CH 12') == 'CH 12' and model.parse_radio('12 ch') == 'CH 12'
        assert model.parse_radio('121') == 'CH 121'                       # 1-126 bare: a channel
        assert model.parse_radio('CH 126') == 'CH 126'
        assert model.parse_radio('251.000 MHz CH 12') == '251.000 MHz · CH 12'   # both
        assert model.parse_radio('251 / ch 7') == '251.000 MHz · CH 7'
        assert model.parse_radio('  ') == ''                               # clears it
        assert len('251.000 MHz CH 126') <= model.RADIO_MAX
        for bad in ('251.0000', '500 MHz', 'CH 0', 'CH 127', '127 ch', 'Texaco', '251.000 MHz!', 'x' * 21):
            with pytest.raises(ValueError):
                model.parse_radio(bad)

    def test_on_the_post(self):
        f = flight(seats=[(1, 1, 'Red', 'F-16C')])
        f.radio = '251.000 MHz'
        assert model.flight_text(f, EVENT, CAPS, model.markers_of(None)).startswith('Radio: **251.000 MHz**\n1-1 ★ Red')
        assert model.flight_line(f, model.markers_of(None)).endswith(' · 251.000 MHz')
