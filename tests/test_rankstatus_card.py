"""rankstatus: last activity and logbook qualifications on /pilot status."""
from datetime import datetime, timedelta

from plugins.rankstatus.ranks import format_ago, last_seen_text, qualification_line, short_date

NOW = datetime(2026, 12, 11, 12, 0)


def ago(**delta):
    return format_ago(NOW - timedelta(**delta), NOW)


def test_ago_in_days_weeks_months_years():
    assert ago(seconds=20) == 'just now'
    assert ago(minutes=1) == '1 minute ago'
    assert ago(minutes=25) == '25 minutes ago'
    assert ago(hours=5) == '5 hours ago'
    assert ago(days=1) == '1 day ago'
    assert ago(days=13) == '13 days ago'            # not "1 week"
    assert ago(days=14) == '2 weeks ago'
    assert ago(days=59) == '8 weeks ago'
    assert ago(days=60) == '1 month ago'
    assert ago(days=200) == '6 months ago'
    assert ago(days=365) == '1 year ago'
    assert ago(days=800) == '2 years ago'


def test_future_is_just_now():
    assert format_ago(NOW + timedelta(minutes=5), NOW) == 'just now'


def test_last_seen_shows_the_moment_and_the_age():
    text = last_seen_text(NOW - timedelta(days=21), NOW)
    stamp = int((NOW - timedelta(days=21)).replace(tzinfo=__import__('datetime').timezone.utc).timestamp())
    assert text == f"<t:{stamp}:f>\n3 weeks ago"
    assert last_seen_text(None) == 'Never seen on our servers.'


def test_qualification_dates_as_the_logbook_writes_them():
    assert short_date(datetime(2026, 7, 1)) == '01 Jul 26'
    assert qualification_line('VFR', datetime(2026, 7, 1), None, NOW) == '**VFR** (01 Jul 26)'
    assert qualification_line('AAR', datetime(2026, 10, 23), datetime(2027, 4, 21), NOW) == \
        '**AAR** (23 Oct 26 – 21 Apr 27)'
    assert qualification_line('BVR', datetime(2026, 1, 1), datetime(2026, 6, 1), NOW) == \
        '~~**BVR**~~ (expired 01 Jun 26)'


def test_airframes_add_up_to_flight_time():
    from plugins.rankstatus.ranks import airframe_lines
    top = [{'slot': 'JF-17', 'playtime': 24 * 3600 + 120}, {'slot': 'C-130J-30', 'playtime': 15 * 3600 + 23 * 60},
           {'slot': 'F-16C_50', 'playtime': 5 * 3600 + 38 * 60}]
    lines = airframe_lines(top, 65 * 3600 + 50 * 60)
    assert lines[-1] == 'Other — 20h 47m'
    assert len(airframe_lines(top, sum(r['playtime'] for r in top))) == 3     # nothing else: no Other line
