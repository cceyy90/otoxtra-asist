import copy
import fcntl
import json
import multiprocessing
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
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


# ── Gözlem: muhafazakâr eşleştirme ve filtre bağımsızlığı ────────────────────

def _match_article(title, url, source):
    return {'title': title, 'url': url, 'source': source}


@pytest.mark.parametrize('left,right', [
    ("Maserati CEO'su GranCabrio elektrikli 2026'da geliyor",
     "Maserati'nin CEO'su GranCabrio elektrikli 2026'da satışta"),
    ("Tesla FSD v13 güncellemesi Avrupa'da dağıtıldı",
     "Tesla FSD v13 güncellemesi Avrupa'da kullanıma açıldı"),
])
def test_observation_matcher_accepts_true_story_pairs(left, right):
    assert fetcher.is_observation_match(
        _match_article(left, 'https://a.test/1', 'A'),
        _match_article(right, 'https://b.test/2', 'B'))


@pytest.mark.parametrize('left,right', [
    ("Mercedes-AMG GLC 53 fiyatı belli oldu", "Nissan Skyline fiyatı belli oldu"),
    ("Fiat Topolino fiyatı açıklandı", "Lucid Air fiyatı açıklandı"),
    ("Yeni otomobil modeli tanıtıldı", "Yeni elektrikli modeli tanıtıldı"),
])
def test_observation_matcher_rejects_false_pairs(left, right):
    first = _match_article(left, 'https://a.test/1', 'A')
    second = _match_article(right, 'https://b.test/2', 'B')
    assert not fetcher.is_observation_match(first, second)
    # Bu çiftler yayın dedup'unu (is_duplicate_article) geçer; gözlem daha katı.
    assert fetcher.is_duplicate_article(first, second)


def test_observation_matcher_requires_different_source_and_canonical_url():
    title = "Tesla FSD v13 güncellemesi Avrupa'da dağıtıldı"
    left = _match_article(title, 'https://a.test/story', 'A')
    assert fetcher.is_observation_match(
        left, _match_article(title, 'https://b.test/story', 'B'))
    # Aynı kaynak eşleşmez.
    assert not fetcher.is_observation_match(
        left, _match_article(title, 'https://b.test/story', 'A'))
    # Aynı canonical URL (sondaki "/" farkı dahil) eşleşmez.
    assert not fetcher.is_observation_match(
        left, _match_article(title, 'https://a.test/story/', 'B'))
    # Kaynak bilgisi doğrulanamazsa eşleşmez.
    assert not fetcher.is_observation_match(
        left, _match_article(title, 'https://b.test/story', ''))


def test_observation_retention_uses_cache_max_age():
    now = datetime.now(timezone.utc)
    assert fetcher._observation_within_retention(
        {'published_at': now.isoformat()})
    assert not fetcher._observation_within_retention(
        {'published_at': (now - timedelta(hours=news_cache.MAX_AGE_HOURS + 1)).isoformat()})
    # Doğrulanabilir zaman damgası yoksa gözleme alınmaz.
    assert not fetcher._observation_within_retention({'title': 'Zaman yok'})
    # fetched_at yayın tarihi yokluğunda referans olur.
    assert fetcher._observation_within_retention(
        {'fetched_at': now.isoformat()})


def _run_pipeline(time_filter=None, *, disable_write=False, relaxed_empty=False,
                  test_mode=True, posted_drop_url=None, cooldown_drop_url=None):
    """Gözlem boru hattı; zaman filtresi, yayın geçmişi ve yazma durumu ayarlanabilir."""
    time_filter = time_filter or (lambda articles: articles)
    with ExitStack() as stack:
        stack.enter_context(patch.object(fetcher, 'latest_source_health', return_value={}))
        stack.enter_context(patch.object(fetcher, 'apply_keyword_filter', side_effect=lambda x: x))
        stack.enter_context(patch.object(fetcher, 'apply_time_filter', side_effect=time_filter))
        stack.enter_context(patch.object(fetcher, '_is_test_mode', return_value=test_mode))
        stack.enter_context(patch.object(fetcher, '_detect_trends', side_effect=lambda x: x))
        if relaxed_empty:
            stack.enter_context(patch.object(fetcher, '_apply_time_filter_with_hours',
                                             return_value=([], None)))
        if not test_mode:
            stack.enter_context(patch.object(fetcher, 'get_posted_news',
                                             return_value={'posts': [{'url': 'https://history.test/old'}]}))
            stack.enter_context(patch.object(
                fetcher, 'is_already_posted',
                side_effect=lambda url, title, posted, **kwargs: url == posted_drop_url))
            stack.enter_context(patch.object(
                fetcher, 'apply_shared_variant_cooldown_filter',
                side_effect=lambda articles, metrics=None:
                    [a for a in articles if a.get('link') != cooldown_drop_url]))
        if disable_write:
            stack.enter_context(patch.object(fetcher, 'write_observed_variants', return_value=0))
        return fetcher.fetch_and_filter_news()


def test_true_story_pairs_observed_end_to_end(tmp_path, monkeypatch):
    path = tmp_path / 'news_cache.json'
    monkeypatch.setattr(news_cache, 'CACHE_FILE', str(path))
    now = datetime.now(timezone.utc).isoformat()

    def item(url, title, source):
        return {'url': url, 'title': title, 'source': source,
                'published_at': now, 'fetched_at': now, 'text': title}

    data = {'version': 1, 'updated_at': now, 'items': {
        'maserati-a': item('https://a.test/maserati',
                           "Maserati CEO'su GranCabrio elektrikli 2026'da geliyor", 'A'),
        'maserati-b': item('https://b.test/maserati',
                           "Maserati'nin CEO'su GranCabrio elektrikli 2026'da satışta", 'B'),
        'tesla-a': item('https://a.test/tesla',
                        "Tesla FSD v13 güncellemesi Avrupa'da dağıtıldı", 'C'),
        'tesla-b': item('https://b.test/tesla',
                        "Tesla FSD v13 güncellemesi Avrupa'da kullanıma açıldı", 'D'),
    }}
    path.write_text(json.dumps(data), encoding='utf8')

    articles, _ = _run_pipeline()

    saved = json.loads(path.read_text())
    assert saved['items']['maserati-a']['observed_source_variants'] == [{
        'url': 'https://b.test/maserati',
        'title': "Maserati'nin CEO'su GranCabrio elektrikli 2026'da satışta",
        'source': 'B'}]
    assert saved['items']['tesla-a']['observed_source_variants'] == [{
        'url': 'https://b.test/tesla',
        'title': "Tesla FSD v13 güncellemesi Avrupa'da kullanıma açıldı",
        'source': 'D'}]
    assert 'observed_source_variants' not in saved['items']['maserati-b']
    assert 'observed_source_variants' not in saved['items']['tesla-b']
    # Gözlem verisi yayın akışına geri verilmez.
    assert all('observed_source_variants' not in article for article in articles)


def test_observation_recorded_before_time_filter_and_candidates_unchanged(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    # Zaman filtresi temsilciyi (ilk haberi) düşürür.
    drop_first = lambda articles: articles[1:]
    baseline = _run_pipeline(drop_first, disable_write=True)
    result = _run_pipeline(drop_first)
    assert result == baseline
    assert len(result[0]) == 1
    saved = json.loads(path.read_text())
    expected = copy.deepcopy(data)
    expected['items']['legacy-key']['observed_source_variants'] = [
        _variant(title='Otomobil duyurusu', source='B')]
    assert saved == expected
    assert all('observed_source_variants' not in article for article in result[0])


def test_observation_persists_when_time_filter_empties_pipeline(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    baseline = _run_pipeline(lambda articles: [], relaxed_empty=True, disable_write=True)
    result = _run_pipeline(lambda articles: [], relaxed_empty=True)
    assert baseline[0] == []
    assert result == baseline
    saved = json.loads(path.read_text())
    expected = copy.deepcopy(data)
    expected['items']['legacy-key']['observed_source_variants'] = [
        _variant(title='Otomobil duyurusu', source='B')]
    assert saved == expected


@pytest.mark.parametrize('stage', ['posted', 'cooldown'])
def test_observation_independent_of_posted_history_and_cooldown(tmp_path, monkeypatch, stage):
    path, data = _cache(tmp_path, monkeypatch)
    # Temsilci (a.test) yayın geçmişi veya cooldown tarafından elenir.
    kwargs = {'test_mode': False}
    if stage == 'posted':
        kwargs['posted_drop_url'] = 'https://a.test/a'
    else:
        kwargs['cooldown_drop_url'] = 'https://a.test/a'
    articles, _ = _run_pipeline(**kwargs)
    assert [a['link'] for a in articles] == ['https://b.test/b']
    saved = json.loads(path.read_text())
    expected = copy.deepcopy(data)
    expected['items']['legacy-key']['observed_source_variants'] = [
        _variant(title='Otomobil duyurusu', source='B')]
    assert saved == expected
    assert all('observed_source_variants' not in article for article in articles)


def test_observation_independent_of_is_duplicate_article(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    # Yayın dedup'u hiçbir şeyi gruplamasa bile gözlem yazılır.
    with patch.object(fetcher, 'is_duplicate_article', return_value=False):
        articles, _ = _run_pipeline()
    assert len(articles) == 2
    saved = json.loads(path.read_text())
    expected = copy.deepcopy(data)
    expected['items']['legacy-key']['observed_source_variants'] = [
        _variant(title='Otomobil duyurusu', source='B')]
    assert saved == expected
    assert all('observed_source_variants' not in article for article in articles)


def test_stale_articles_beyond_cache_retention_are_not_observed(tmp_path, monkeypatch):
    path, data = _cache(tmp_path, monkeypatch)
    stale = (datetime.now(timezone.utc) - timedelta(hours=news_cache.MAX_AGE_HOURS + 2)).isoformat()
    for item in data['items'].values():
        item['published_at'] = stale
        item['fetched_at'] = stale
    path.write_text(json.dumps(data), encoding='utf8')
    _run_pipeline()
    assert 'observed_source_variants' not in path.read_text()


# ── Üretimde görülen gerçek başlık çiftleri ───────────────────────────────────

_REAL_MASERATI = (
    "Maserati'nin yeni CEO'su Enrico Galliera oldu!",
    "Stellantis, Maserati’nin CEO’luğuna Enrico Galliera’yı atadı",
)

_REAL_TESLA_APPROVED = (
    "Tesla Assisted Driving AB Genelinde Onay Aldı",
    "Tesla FSD AB genelinde onay aldı",
)

_REAL_TESLA_LONG = (
    "Avrupa Birliği ülkeleri, Tesla’nın FSD sisteminin birlik genelinde "
    "kullanılmasını onayladı"
)


def test_real_production_pairs_are_accepted():
    """Gerçek aynı-haber çiftleri gözlem eşleştiricisinden geçer."""
    for left, right in (_REAL_MASERATI, _REAL_TESLA_APPROVED):
        assert fetcher.is_observation_match(
            _match_article(left, 'https://a.test/1', 'A'),
            _match_article(right, 'https://b.test/2', 'B'))


def test_real_long_tesla_title_not_matched_under_current_spec():
    """Bilinçli mevcut davranış: uzun üçüncü Tesla başlığı spec'e göre eşleşmez.

    Onaylı gözlem spec'i Jaccard >= 0.50 (ve >= 2 ortak anlamlı kelime)
    şart koşar. Uzun başlık Jaccard'ı düşürür: kısa↔uzun = 0.143 / 0.250
    (ortak: tesla+genelinde / tesla+fsd+genelinde) < 0.50. Üretim kodu
    değiştirilmediği için bu çiftler eşleşme sayılmaz.
    """
    for short in _REAL_TESLA_APPROVED:
        assert not fetcher.is_observation_match(
            _match_article(short, 'https://a.test/1', 'A'),
            _match_article(_REAL_TESLA_LONG, 'https://b.test/2', 'B'))


def test_real_pairs_observed_end_to_end(tmp_path, monkeypatch):
    """Gerçek başlıklarla uçtan uca gözlem: eşleşenler yazılır, eşleşmeyen yazılmaz."""
    path = tmp_path / 'news_cache.json'
    monkeypatch.setattr(news_cache, 'CACHE_FILE', str(path))
    now = datetime.now(timezone.utc).isoformat()

    def item(url, title, source):
        return {'url': url, 'title': title, 'source': source,
                'published_at': now, 'fetched_at': now, 'text': title}

    data = {'version': 1, 'updated_at': now, 'items': {
        'm1': item('https://prod.test/m1', _REAL_MASERATI[0], 'A'),
        'm2': item('https://prod.test/m2', _REAL_MASERATI[1], 'B'),
        't1': item('https://prod.test/t1', _REAL_TESLA_APPROVED[0], 'C'),
        't2': item('https://prod.test/t2', _REAL_TESLA_APPROVED[1], 'D'),
        't3': item('https://prod.test/t3', _REAL_TESLA_LONG, 'E'),
    }}
    path.write_text(json.dumps(data), encoding='utf8')

    articles, _ = _run_pipeline()

    saved = json.loads(path.read_text())
    assert saved['items']['m1']['observed_source_variants'] == [
        {'url': 'https://prod.test/m2', 'title': _REAL_MASERATI[1], 'source': 'B'}]
    assert saved['items']['t1']['observed_source_variants'] == [
        {'url': 'https://prod.test/t2', 'title': _REAL_TESLA_APPROVED[1], 'source': 'D'}]
    # Eşleşmeyen uzun başlık gözlem üretmez; diğer kayıtlar değişmez.
    for key in ('m2', 't2', 't3'):
        assert 'observed_source_variants' not in saved['items'][key]
    # Yayın akışı değişmez: mevcut yayın dedup'u (is_duplicate_article) uzun
    # başlığı Tesla temsilcisine katar (5 -> 2 aday); gözlem verisi akışa
    # geri verilmez.
    assert len(articles) == 2
    assert all('observed_source_variants' not in article for article in articles)


@pytest.mark.parametrize('mode', ['same_source', 'same_canonical_url'])
def test_pipeline_never_observes_same_source_or_same_canonical_url(tmp_path, monkeypatch, mode):
    path, data = _cache(tmp_path, monkeypatch)
    other = data['items']['other']
    if mode == 'same_source':
        other['source'] = 'A'
    else:
        other['url'] = 'https://a.test/a/'
    path.write_text(json.dumps(data), encoding='utf8')
    _run_pipeline()
    assert 'observed_source_variants' not in path.read_text()
