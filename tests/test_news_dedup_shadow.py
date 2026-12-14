import itertools
import json
import subprocess
import sys
from unittest import mock

import pytest

from agents import agent_fetcher as fetcher
from core import news_matcher as matcher
from core.helpers import generate_topic_fingerprint, _cooldown_key
from tools.news_dedup_replay import replay


PAIRS = [
    ('Renault, 2027 yılı için neler planlıyor?', 'Volkswagen, 2027 yılı için neler planlıyor?'),
    ('Mazda, 2027 yılı için neler planlıyor?', 'Volkswagen, 2027 yılı için neler planlıyor?'),
    ('Jeep, 2027 yılı için neler planlıyor?', 'Volkswagen, 2027 yılı için neler planlıyor?'),
    ('Yeni Audi Q7, Türkiye’de satışa sunuldu', 'Dacia Striker Türkiye’de 1.999.000 TL’den Satışa Çıktı'),
    ("Nissan'dan Qashqai ve X-Trail sahiplerine bakım kampanyası!", 'Nissan Qashqai 20 Yaşında: Kasım Kampanyası 2.269.000 TL'),
    ('Maserati, “Tridente” konseptini görücüye çıkardı', 'Maserati Levante officially revealed'),
    ('Maserati, “Tridente” konseptini görücüye çıkardı', 'Volkswagen ID. Polo GTI concept announced'),
    ('Audi Q7 tanıtıldı', 'Audi Q7 fiyatı açıklandı'),
]


@pytest.mark.parametrize('a,b', PAIRS)
@pytest.mark.parametrize('policy', ['history', 'batch'])
def test_no_uncalibrated_fuzzy_merge(a, b, policy):
    result = matcher.compare({'title': a, 'url': 'a'}, {'title': b, 'url': 'b'}, policy)
    assert result['decision'] in ('different', 'uncertain')


def test_url_variants_and_legacy_semantics():
    a = {'title': 'new', 'url': 'b'}
    assert matcher.compare(a, {'url': 'a', 'original_url': 'b'}, 'history')['decision'] == 'uncertain'
    assert matcher.compare(a, {'original_url': 'b'}, 'history')['reason'] == 'url'
    assert matcher.compare(a, {'url': 'a', 'variants': [{'url': 'b'}]}, 'history')['reason'] == 'variant_url'
    assert matcher.compare(a, {'url': 'b', 'title': 'updated content'}, 'history')['decision'] == 'same'
    assert matcher.compare(a, {'title': 'new', 'topic_fingerprint': 'legacy'}, 'history')['decision'] == 'uncertain'


def test_cross_site_positive_is_not_claimed_without_calibration():
    a = {'url': 'a', 'title': 'Tesla Semi, resmi olarak Avrupa’ya getiriliyor!'}
    b = {'url': 'b', 'title': 'Tesla Semi Avrupa Yollarına Çıkıyor'}
    assert matcher.compare(a, b, 'history')['decision'] == 'uncertain'
    assert matcher.compare(a, b, 'batch')['decision'] == 'uncertain'


def test_turkish_and_short_model():
    assert 'q7' in matcher.tokens('YENİ AUDİ Q7')
    assert matcher.tokens('İstanbul IĞDIR') == {'istanbul', 'igdir'}
    assert matcher.compare({'title': 'Audi Q7'}, {'title': 'Dacia Striker'})['decision'] == 'different'
    assert _cooldown_key('', 'İstanbul Q7') == 'fp:' + generate_topic_fingerprint('İstanbul Q7')


def test_complete_link_and_permutations():
    items = [{'title': x, 'url': x} for x in 'ABC']
    def comparison(a, b, policy):
        return {'decision': 'different' if set((a['title'], b['title'])) == {'B', 'C'} else 'same'}
    results = [matcher.group_articles(p, comparison) for p in itertools.permutations(items)]
    assert all(r == results[0] for r in results)
    assert sorted(len(g) for g in results[0]) == [1, 2]


def test_replay_variant_counts():
    cache = {'items': {'a': {'url': 'v', 'title': 'Audi Q7 haberi'}}}
    history = {'posts': [{'url': 'x', 'title': 'Dacia Striker haberi', 'variants': [{'url': 'v', 'title': 'Audi Q7 haberi'}]}]}
    result = replay(cache, history)
    assert result['legacy_variants']['legacy_blocked_by_variant_url'] == 1
    assert result['legacy_variants']['clear_title_entity_conflict'] == 1
    assert result['history']['counts']['proposed_blocked'] == 1


def test_replay_does_not_touch_input_on_bad_json_or_output_collision(tmp_path):
    cache = tmp_path / 'cache.json'; history = tmp_path / 'history.json'
    cache.write_text('{broken', encoding='utf8'); history.write_text('{"posts": []}', encoding='utf8')
    cmd = [sys.executable, '-m', 'tools.news_dedup_replay', '--cache', str(cache), '--history', str(history)]
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode != 0 and cache.read_text() == '{broken'
    result = subprocess.run(cmd + ['--output', str(cache)], capture_output=True)
    assert result.returncode != 0 and cache.read_text() == '{broken'


def test_cooldown_fallback_only_uses_posted_and_time_survivors():
    records = [{'title': 'old time', 'url': 'old'}, {'title': 'posted', 'url': 'posted'},
               {'title': 'keep1', 'url': ''}, {'title': 'keep2', 'url': ''}]
    calls = []
    def cooldown(url, title, data, hours):
        calls.append((title, hours))
        return hours != 24
    with mock.patch.object(fetcher, 'read_articles', return_value=records), \
         mock.patch.object(fetcher, 'latest_source_health', return_value={}), \
         mock.patch.object(fetcher, '_is_test_mode', return_value=False), \
         mock.patch.object(fetcher, 'apply_keyword_filter', side_effect=lambda a: a), \
         mock.patch.object(fetcher, 'apply_time_filter', side_effect=lambda a: a[1:]), \
         mock.patch.object(fetcher, 'remove_already_posted', side_effect=lambda a: a[1:]), \
         mock.patch.object(fetcher, 'get_posted_news', return_value={}), \
         mock.patch.object(fetcher, 'load_config', return_value={'news': {'shared_variant_cooldown_hours': 72}}), \
         mock.patch.dict('os.environ', {}, clear=True), \
         mock.patch.object(fetcher, 'is_shared_variant_in_cooldown', side_effect=cooldown), \
         mock.patch.object(fetcher, 'remove_duplicates', side_effect=lambda a: a), \
         mock.patch.object(fetcher, '_detect_trends', side_effect=lambda a: a):
        output, health = fetcher.fetch_and_filter_news()
    assert [x['title'] for x in output] == ['keep1', 'keep2']
    assert set(calls) == {(name, hour) for name in ('keep1', 'keep2') for hour in (72, 36, 24)}
    metrics = health['_metrics']
    assert metrics['after_posted'] == 2
    assert metrics['after_shared_variant_cooldown'] == 2
    assert metrics['cooldown']['normal_out'] == 0
    assert metrics['cooldown']['internal_relaxed']['hours'] == 36
    assert metrics['cooldown']['outer_relaxed']['hours'] == 24
    assert metrics['cooldown']['final_out'] == 2


def test_early_stage_status():
    with mock.patch.object(fetcher, 'read_articles', return_value=[]), mock.patch.object(fetcher, 'latest_source_health', return_value={}):
        _, health = fetcher.fetch_and_filter_news()
    assert health['_metrics']['stage_status']['posted'] == 'skipped'


def test_replay_never_loads_implicit_config_and_accepts_explicit_settings():
    cache = {'items': {'1': {'url': 'a', 'title': 'Renault, 2027 yılı için neler planlıyor?'}}}
    history = {'posts': [{'url': 'b', 'title': 'Volkswagen, 2027 yılı için neler planlıyor?'}]}
    strict = {'duplicate_detection': {'posted_title_similarity_threshold': 0.99,
                                       'posted_fingerprint_similarity_threshold': 0.99}}
    with mock.patch('core.helpers.load_config', side_effect=AssertionError('implicit config access')):
        default = replay(cache, history)
        configured = replay(cache, history, strict)
    assert default['history']['candidates'][0]['legacy_blocked'] is True
    assert configured['history']['candidates'][0]['legacy_blocked'] is False
    assert default['legacy_thresholds']['posted_title_similarity_threshold'] == 0.62
    assert configured['legacy_thresholds']['posted_title_similarity_threshold'] == 0.99


def test_replay_cli_explicit_settings_is_readonly_and_cannot_be_output(tmp_path):
    cache = tmp_path / 'cache.json'
    history = tmp_path / 'history.json'
    settings = tmp_path / 'settings.json'
    cache.write_text(json.dumps({'items': {}}), encoding='utf8')
    history.write_text(json.dumps({'posts': []}), encoding='utf8')
    settings.write_text(json.dumps({'duplicate_detection': {'title_similarity_threshold': 0.73}}), encoding='utf8')
    before = [p.read_bytes() for p in (cache, history, settings)]
    cmd = [sys.executable, '-m', 'tools.news_dedup_replay', '--cache', str(cache),
           '--history', str(history), '--settings', str(settings)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['legacy_thresholds']['title_similarity_threshold'] == 0.73
    collision = subprocess.run(cmd + ['--output', str(settings)], capture_output=True)
    assert collision.returncode != 0
    assert [p.read_bytes() for p in (cache, history, settings)] == before
