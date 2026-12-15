import copy
import fcntl
import json
import multiprocessing
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from agents import agent_fetcher as fetcher
from core import news_cache


def _cache(tmp_path, monkeypatch):
    path = tmp_path / 'news_cache.json'
    monkeypatch.setattr(news_cache, 'CACHE_FILE', str(path))
    now = datetime.now(timezone.utc).isoformat()
    item = {'canonical_key': 'different-inner-key', 'url': 'https://a.test/a',
            'title': 'Otomobil duyurusu', 'source': 'A', 'published_at': now,
            'fetched_at': now, 'text': 'A', 'source_variants': [{'url': 'https://existing.test/', 'title': 'Old', 'source': 'Old'}]}
    other = {'url': 'https://b.test/b', 'title': 'Otomobil duyurusu',
             'source': 'B', 'published_at': now, 'fetched_at': now, 'text': 'B'}
    data = {'version': 1, 'updated_at': now, 'items': {'legacy-key': item, 'other': other}}
    path.write_text(json.dumps(data), encoding='utf8')
    return path, data


def _update(data, variants):
    return [('legacy-key', copy.deepcopy(data['items']['legacy-key']), variants)]


def _variant(url='https://b.test/b', title='B', source='B'):
    return {'url': url, 'title': title, 'source': source}


def test_real_key_only_observation_and_idempotency(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    assert news_cache.write_observed_variants(_update(data, [_variant()])) == 1
    after = json.loads(path.read_text())
    expected = copy.deepcopy(data)
    expected['items']['legacy-key']['observed_source_variants'] = [_variant()]
    assert after == expected
    before = path.read_bytes()
    assert news_cache.write_observed_variants(_update(data, [_variant()])) == 0
    assert path.read_bytes() == before


def test_metadata_preserved_and_filled(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    item = data['items']['legacy-key']
    item['observed_source_variants'] = [_variant(title='Original', source='') | {'extra': 'keep'}]
    path.write_text(json.dumps(data))
    assert news_cache.write_observed_variants(_update(data, [_variant(title='New', source='Filled')])) == 1
    assert json.loads(path.read_text())['items']['legacy-key']['observed_source_variants'] == [
        _variant(title='Original', source='Filled') | {'extra': 'keep'}]


@pytest.mark.parametrize('bad', [None, {}, 'bad', [None], [{'url': ''}], [{'url': 'u', 'title': []}], [_variant(), _variant()]])
def test_malformed_observations_are_not_modified(tmp_path, monkeypatch, bad):
    path, data = _cache(tmp_path, monkeypatch)
    data['items']['legacy-key']['observed_source_variants'] = bad
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    assert news_cache.write_observed_variants(_update(data, [_variant()])) == 0
    assert path.read_bytes() == before


@pytest.mark.parametrize('change', ['missing', 'changed'])
def test_stale_or_missing_record_is_skipped(tmp_path, monkeypatch, change):
    path, data = _cache(tmp_path, monkeypatch)
    modified = copy.deepcopy(data)
    if change == 'missing':
        del modified['items']['legacy-key']
    else:
        modified['items']['legacy-key']['title'] = 'Changed'
    path.write_text(json.dumps(modified))
    before = path.read_bytes()
    assert news_cache.write_observed_variants(_update(data, [_variant()])) == 0
    assert path.read_bytes() == before


def test_corrupt_cache_strict_for_both_writers(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    path.write_text('{broken')
    with pytest.raises(ValueError):
        news_cache.write_observed_variants(_update(data, [_variant()]))
    with pytest.raises(ValueError):
        news_cache.upsert_articles([])
    assert path.read_text() == '{broken'
    assert not list(tmp_path.glob('*.corrupt.*'))


def test_publisher_never_receives_observations():
    item = {'url': 'https://a.test', 'observed_source_variants': [_variant()]}
    assert 'observed_source_variants' not in fetcher._publisher_article_from_cache(item)


def _pipeline():
    with patch.object(fetcher, 'latest_source_health', return_value={}), \
         patch.object(fetcher, 'apply_keyword_filter', side_effect=lambda x: x), \
         patch.object(fetcher, 'apply_time_filter', side_effect=lambda x: x), \
         patch.object(fetcher, '_is_test_mode', return_value=True), \
         patch.object(fetcher, 'is_duplicate_article', return_value=True), \
         patch.object(fetcher, '_detect_trends', side_effect=lambda x: x):
        return fetcher.fetch_and_filter_news()


def test_pipeline_equivalence_and_real_key(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    # Identical baseline with the persistence side effect disabled.
    with patch.object(fetcher, 'write_observed_variants', return_value=0):
        expected = _pipeline()
    result = _pipeline()
    assert result == expected
    saved = json.loads(path.read_text())
    expected_cache = copy.deepcopy(data)
    expected_cache['items']['legacy-key']['observed_source_variants'] = [
        _variant(title='Otomobil duyurusu', source='B')]
    assert saved == expected_cache
    assert _pipeline() == expected
    assert json.loads(path.read_text()) == saved
    assert all('observed_source_variants' not in article for article in result[0])


@pytest.mark.parametrize('failure', ['write', 'lock'])
def test_publisher_continues_when_write_unavailable(tmp_path, monkeypatch, failure):
    path, data = _cache(tmp_path, monkeypatch)
    with patch.object(fetcher, 'write_observed_variants', return_value=0):
        baseline = _pipeline()
    if failure == 'write':
        with patch.object(news_cache, '_atomic_write_json', side_effect=OSError('disk')):
            actual = _pipeline()
    else:
        with open(str(path) + '.lock', 'a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            actual = _pipeline()
    assert actual == baseline
    assert json.loads(path.read_text()) == data


def _observation_process(path, snapshot, entered, release, result):
    news_cache.CACHE_FILE = path
    original = news_cache._atomic_write_json
    def delayed_write(*args):
        entered.set()
        if not release.wait(10):
            raise RuntimeError('timeout')
        original(*args)
    try:
        with patch.object(news_cache, '_atomic_write_json', side_effect=delayed_write):
            result.put(('observed', news_cache.write_observed_variants(_update(snapshot, [_variant()]))))
    except Exception as exc:
        result.put(('error', repr(exc)))


def _upsert_process(path, started, result):
    news_cache.CACHE_FILE = path
    started.set()
    try:
        result.put(('upsert', news_cache.upsert_articles([{'url': 'https://a.test/a', 'title': 'Otomobil duyurusu', 'text': 'A much longer text'}])))
    except Exception as exc:
        result.put(('error', repr(exc)))


def test_process_concurrent_upsert_and_observation_no_lost_update(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    ctx = multiprocessing.get_context('fork')
    entered, release, started = ctx.Event(), ctx.Event(), ctx.Event()
    result = ctx.Queue()
    writer = ctx.Process(target=_observation_process, args=(str(path), data, entered, release, result))
    collector = ctx.Process(target=_upsert_process, args=(str(path), started, result))
    writer.start()
    try:
        assert entered.wait(10)
        collector.start()
        assert started.wait(10)
    finally:
        release.set()
    writer.join(15)
    collector.join(15)
    assert writer.exitcode == collector.exitcode == 0
    outcomes = [result.get(timeout=5), result.get(timeout=5)]
    assert {o[0] for o in outcomes} == {'observed', 'upsert'}
    saved = json.loads(path.read_text())['items']['legacy-key']
    assert saved['observed_source_variants'] == [_variant()]
    assert saved['text'] == 'A much longer text'


def test_observation_does_not_change_posted_filter_or_metrics(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    data['items']['legacy-key']['observed_source_variants'] = [_variant(url='https://posted.test/a')]
    path.write_text(json.dumps(data))
    calls = []
    def history(url, title, posted, **kwargs):
        calls.append((url, tuple(kwargs.get('variant_urls', []))))
        return 'https://posted.test/a' in kwargs.get('variant_urls', [])
    def run():
        calls.clear()
        with patch.object(fetcher, 'latest_source_health', return_value={}), \
             patch.object(fetcher, 'apply_keyword_filter', side_effect=lambda x: x), \
             patch.object(fetcher, 'apply_time_filter', side_effect=lambda x: x), \
             patch.object(fetcher, '_is_test_mode', return_value=False), \
             patch.object(fetcher, 'get_posted_news', return_value={'posts': [{'url': 'https://posted.test/a'}]}), \
             patch.object(fetcher, 'is_already_posted', side_effect=history), \
             patch.object(fetcher, 'apply_shared_variant_cooldown_filter', side_effect=lambda x, metrics: x), \
             patch.object(fetcher, 'is_duplicate_article', return_value=True), \
             patch.object(fetcher, '_detect_trends', side_effect=lambda x: x), \
             patch.object(fetcher, 'write_observed_variants', return_value=0):
            output = fetcher.fetch_and_filter_news()
        return output, list(calls)
    with_observation = run()
    del data['items']['legacy-key']['observed_source_variants']
    path.write_text(json.dumps(data))
    assert run() == with_observation
    assert with_observation[1][0][1] == ('https://existing.test/',)


def test_singleton_and_same_representative_url_not_observed(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    del data['items']['other']
    path.write_text(json.dumps(data))
    _pipeline()
    assert json.loads(path.read_text()) == data
    data['items']['other'] = dict(data['items']['legacy-key'])
    path.write_text(json.dumps(data))
    _pipeline()
    assert json.loads(path.read_text()) == data
