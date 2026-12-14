"""Offline-only conservative matcher. No calibrated fuzzy-positive rule exists yet.

This module is deliberately not imported by the live publisher. A same decision
is currently possible only for an exact URL (including legacy history variants).
"""
import json
import re
import unicodedata

_BRANDS = {
    'audi', 'bmw', 'citroen', 'cupra', 'dacia', 'fiat', 'ford', 'honda',
    'hyundai', 'jeep', 'kia', 'maserati', 'mazda', 'mercedes', 'nissan',
    'peugeot', 'renault', 'tesla', 'toyota', 'volkswagen', 'volvo',
}
_MODELS = {'q7', 'qashqai', 'xtrail', 'levante', 'tridente', 'striker',
           'rav4', 'berlingo', 'rifter', 'golf', 'semi'}


def tokens(text):
    text = str(text or '').replace('İ', 'i').replace('I', 'ı').lower()
    text = text.replace('ı', 'i').replace('ç', 'c').replace('ğ', 'g').replace('ö', 'o').replace('ş', 's').replace('ü', 'u')
    text = unicodedata.normalize('NFKD', text)
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r'\bx\s*[- ]\s*trail\b', 'xtrail', text)
    return set(re.findall(r'[a-z0-9]+', text))


def compare(left, right, policy='batch'):
    """Return a decision/reason. `policy` is explicit to avoid policy conflation."""
    if policy not in ('batch', 'history'):
        raise ValueError('invalid matcher policy')
    url = left.get('url') or left.get('link') or ''
    if policy == 'history':
        old_url = right.get('url') or right.get('original_url') or ''
        if url and old_url and url == old_url:
            return {'decision': 'same', 'reason': 'url'}
        for v in right.get('variants') or []:
            if isinstance(v, dict) and url and v.get('url') == url:
                return {'decision': 'same', 'reason': 'variant_url'}
    else:
        other = right.get('url') or right.get('link') or ''
        if url and other and url == other:
            return {'decision': 'same', 'reason': 'url'}
    a, b = tokens(left.get('title')), tokens(right.get('title'))
    # Only unambiguous single entities are considered. No fuzzy positive is
    # enabled: neither title nor content has been calibrated on production data.
    for names, reason in ((_BRANDS, 'brand_conflict'), (_MODELS, 'model_conflict')):
        x, y = a & names, b & names
        if len(x) == len(y) == 1 and x != y:
            return {'decision': 'different', 'reason': reason}
    title_union = a | b
    ta = tokens(left.get('text') or left.get('summary'))
    tb = tokens(right.get('text') or right.get('summary'))
    return {'decision': 'uncertain', 'reason': 'insufficient_calibrated_evidence',
            'title_overlap': len(a & b) / len(title_union) if title_union else None,
            'content_overlap': len(ta & tb) / len(ta | tb) if ta and tb else None}


def stable_key(article):
    return json.dumps(article, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)


def group_articles(articles, comparator=compare):
    """Deterministic complete-link grouping, for offline experiments only."""
    groups = []
    for article in sorted(articles, key=stable_key):
        for group in groups:
            if all(comparator(article, member, policy='batch')['decision'] == 'same' and
                   comparator(member, article, policy='batch')['decision'] == 'same'
                   for member in group):
                group.append(article)
                break
        else:
            groups.append([article])
    priority = {'high': 3, 'medium': 2, 'low': 1}
    return [sorted(group, key=lambda a: (-priority.get(a.get('source_priority', 'low'), 0), stable_key(a)))
            for group in groups]
