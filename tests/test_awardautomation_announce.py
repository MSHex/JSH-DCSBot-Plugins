import importlib.util
import pathlib
from datetime import datetime, timedelta

_p = pathlib.Path(__file__).resolve().parents[1] / 'plugins/awardautomation/announce.py'
_spec = importlib.util.spec_from_file_location('aa_announce', _p)
announce = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(announce)


def test_award_card_has_ribbon_medal_citation_and_granter():
    c = announce.award_card(pilot='Ace', mention='<@1>', award='Air Force Cross', citation='For valour',
                            credits=1500, granted_by='Admin', image_url='https://x/m.png',
                            ribbon_colors=['#f00'], ping_hint=True)
    assert c.title == '🏅 Awarded the Air Force Cross'
    assert '<@1>' in c.description and '*For valour*' in c.description
    assert ('Credits', '+1,500') in c.fields and ('Awarded by', 'Admin') in c.fields
    assert c.ribbon == ('Air Force Cross', ['#f00']) and c.thumbnail == 'https://x/m.png'
    assert c.footer == announce.PING_HINT


def test_award_card_repeat_and_no_ribbon():
    c = announce.award_card(pilot='Ace', mention=None, award='CAM', repeat=3)
    assert '**Ace**' in c.description and '3rd time' in c.description
    assert c.ribbon is None and c.footer is None


def test_ordinals():
    assert [announce.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 111)] == \
        ['1st', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', '111th']


def test_qualification_card():
    c = announce.qualification_card(pilot='Q', mention='<@2>', qualification='AAR',
                                    expires_at=datetime(2027, 4, 21), aircraft='F-14B', renewed=True)
    assert 'AAR' in c.title
    assert any('21 Apr 27' in v for _, v in c.fields)


def test_too_old():
    now = datetime(2026, 12, 10, 12)
    assert announce.too_old(now - timedelta(hours=73), now, 72)
    assert not announce.too_old(now - timedelta(hours=1), now, 72)
