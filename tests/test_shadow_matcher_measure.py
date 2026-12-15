import json

import pytest

from core import shadow_matcher_measure as measure


@pytest.mark.parametrize('target', ['cache', 'symlink', 'hardlink'])
def test_output_cannot_replace_real_cache_with_other_input(tmp_path, monkeypatch, target):
    cache = tmp_path / 'news_cache.json'
    original = b'{"items": {"preserved": {"url": "https://example.test/a"}}}'
    cache.write_bytes(original)
    other = tmp_path / 'other.json'
    other.write_text('{"items": {}}', encoding='utf-8')
    monkeypatch.setattr(measure, 'CACHE_FILE', str(cache))

    if target == 'symlink':
        output = tmp_path / 'alias.json'
        output.symlink_to(cache)
    elif target == 'hardlink':
        output = tmp_path / 'hardlink.json'
        output.hardlink_to(cache)
    else:
        output = cache
    with pytest.raises(measure.CiktiCacheCakismasi):
        measure.measure(str(other), str(output))
    assert cache.read_bytes() == original
    assert other.read_text(encoding='utf-8') == '{"items": {}}'
    if target == 'symlink':
        assert output.is_symlink()


def test_missing_real_cache_symlink_target_still_protected(tmp_path, monkeypatch):
    cache = tmp_path / 'news_cache.json'
    alias = tmp_path / 'alias.json'
    alias.symlink_to(cache)
    other = tmp_path / 'other.json'
    other.write_text('{"items": {}}', encoding='utf-8')
    monkeypatch.setattr(measure, 'CACHE_FILE', str(cache))
    with pytest.raises(measure.CiktiCacheCakismasi):
        measure.measure(str(other), str(alias))
    assert not cache.exists()
    assert alias.is_symlink()


def test_separate_output_still_works_and_chosen_input_is_protected(tmp_path, monkeypatch):
    cache = tmp_path / 'news_cache.json'
    other = tmp_path / 'other.json'
    output = tmp_path / 'measure.json'
    cache.write_text('{"items": {}}', encoding='utf-8')
    other.write_text('{"items": {}}', encoding='utf-8')
    monkeypatch.setattr(measure, 'CACHE_FILE', str(cache))
    result = measure.measure(str(other), str(output))
    assert json.loads(output.read_text(encoding='utf-8')) == result
    assert cache.read_text(encoding='utf-8') == '{"items": {}}'
    with pytest.raises(measure.CiktiCacheCakismasi):
        measure.measure(str(other), str(other))
