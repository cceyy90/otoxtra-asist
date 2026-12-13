"""Compare live legacy logic with the conservative offline proposal; never publish.

Usage: python -m tools.news_dedup_replay --cache FILE --history FILE [--output FILE]
Inputs are read directly, never passed to the cache loader (which can quarantine).
Without --settings, pinned repository baseline thresholds are used, not runtime
settings. Supply an explicit settings snapshot to replay another configuration.
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path

from core.config_loader import _sanitize_settings
from core.helpers import is_already_posted, is_duplicate_article
from core.news_matcher import compare, group_articles


# Thresholds from the base repository settings; these are replay-only defaults.
DEFAULT_SETTINGS = {"duplicate_detection": {
    "title_similarity_threshold": 0.45, "keyword_overlap_threshold": 0.40,
    "posted_title_similarity_threshold": 0.62, "posted_fingerprint_similarity_threshold": 0.60,
}}


def replay(cache, history, settings=None):
    settings = _sanitize_settings(DEFAULT_SETTINGS if settings is None else settings)
    items = cache.get('items')
    posts = history.get('posts')
    if not isinstance(items, dict) or not isinstance(posts, list):
        raise ValueError('expected cache.items object and history.posts list')
    articles = [dict(x) for x in items.values() if isinstance(x, dict)]
    posts = [p for p in posts if isinstance(p, dict)]
    history_counts, variants = Counter(), Counter()
    history_results = []
    for article in articles:
        url = article.get('url') or article.get('link') or ''
        title = article.get('title') or ''
        legacy = is_already_posted(url, title, {'posts': posts}, settings)
        decisions = [compare(article, post, 'history') for post in posts]
        proposed = any(d['decision'] == 'same' for d in decisions)
        history_counts[f'legacy_{"blocked" if legacy else "passed"}'] += 1
        history_counts[f'proposed_{"blocked" if proposed else "passed"}'] += 1
        history_counts[f'transition_{int(legacy)}_to_{int(proposed)}'] += 1
        history_results.append({'url': url, 'title': title, 'legacy_blocked': legacy,
                                'proposed_blocked': proposed,
                                'proposed_reasons': dict(Counter(d['reason'] for d in decisions))})
        hits = [p for p in posts if any(isinstance(v, dict) and url and v.get('url') == url for v in p.get('variants') or [])]
        if hits:
            variants['candidates_with_variant_url'] += 1
            # Distinguish a variant URL that actually caused the short-circuit
            # from a matching variant on a later record.
            for p in posts:
                if is_already_posted(url, title, {'posts': [p]}, settings):
                    if p in hits and not (url and (p.get('url') or p.get('original_url') or '') == url):
                        variants['legacy_blocked_by_variant_url'] += 1
                    break
            conflict = any(compare({'title': title}, {'title': v.get('title', '')}, 'batch')['decision'] == 'different'
                           for p in hits for v in p.get('variants') or [] if isinstance(v, dict) and v.get('url') == url)
            # Compare candidate with the main story too: a matching variant title
            # is not evidence that it belongs to the main story.
            conflict = conflict or any(compare({'title': title}, {'title': p.get('title', '')}, 'batch')['decision'] == 'different' for p in hits)
            variants['clear_title_entity_conflict' if conflict else 'unverified_insufficient_evidence'] += 1
    groups = group_articles(articles)
    # Reproduce legacy greedy batch grouping on the same inputs without mutation.
    used, legacy_groups = set(), []
    for i, a in enumerate(articles):
        if i in used: continue
        used.add(i); group = [a]
        for j in range(i + 1, len(articles)):
            if j not in used and is_duplicate_article(a, articles[j], settings):
                used.add(j); group.append(articles[j])
        legacy_groups.append(group)
    return {'note': 'Unlabeled comparison; counts are not accuracy metrics. Proposed fuzzy same is disabled.',
            'legacy_thresholds': settings['duplicate_detection'],
            'history': {'counts': dict(history_counts), 'candidates': history_results}, 'legacy_variants': dict(variants),
            'batch': {'input': len(articles), 'legacy_groups': len(legacy_groups), 'proposed_groups': len(groups),
                      'legacy_members': [[a.get('url') or a.get('link') or a.get('title') for a in g] for g in legacy_groups],
                      'proposed_members': [[a.get('url') or a.get('link') or a.get('title') for a in g] for g in groups]}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache', required=True)
    parser.add_argument('--history', required=True)
    parser.add_argument('--output')
    parser.add_argument('--settings', help='explicit read-only settings JSON snapshot (optional)')
    args = parser.parse_args()
    if args.output:
        output = Path(args.output)
        for filename in (args.cache, args.history, *([args.settings] if args.settings else [])):
            if output.resolve() == Path(filename).resolve() or (output.exists() and os.path.samefile(output, filename)):
                parser.error('output must not refer to an input')
    with open(args.cache, encoding='utf-8') as f: cache = json.load(f)
    with open(args.history, encoding='utf-8') as f: history = json.load(f)
    settings = None
    if args.settings:
        with open(args.settings, encoding='utf-8') as f: settings = json.load(f)
        if not isinstance(settings, dict):
            parser.error('settings must be a JSON object')
    text = json.dumps(replay(cache, history, settings), ensure_ascii=False, indent=2) + '\n'
    if args.output:
        # Exclusive create prevents overwriting any existing file, including races.
        with open(args.output, 'x', encoding='utf-8') as f: f.write(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
