"""Stdlib-only scorer input and identity rules shared with offline replay."""
from __future__ import annotations

import json
import unicodedata
from typing import Any


BATCH_SIZE = 8
SCORE_COMPONENTS = {
    "guncellik": 15,
    "etkilesim_potansiyeli": 20,
    "benzersizlik": 25,
    "gundem_gucu": 25,
    "paylasilabilirlik": 15,
}


def _normalize_scorer_title(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value)
    normalized = normalized.replace("I", "ı").replace("İ", "i").lower().replace("i\u0307", "i")
    return " ".join(normalized.split())


def _format_articles_numbered(articles: list[dict[str, Any]], summary_limit: int = 150) -> str:
    """Format exactly one scorer batch; production's default stays 150."""
    if type(summary_limit) is not int or summary_limit < 3:
        raise ValueError("summary_limit must be an integer of at least 3")
    lines = []
    for i, article in enumerate(articles, start=1):
        request_id = article.get("gate_request_id", "")
        if not isinstance(request_id, str):
            request_id = ""
        title = article.get("title", "No title").strip()
        summary = article.get("summary", "No summary").strip()
        if len(summary) > summary_limit:
            summary = summary[:summary_limit - 3] + "..."
        lines.append(f"{i}. request_id: {json.dumps(request_id, ensure_ascii=False)} | Baslik: {title} | Ozet: {summary}")
    return "\n".join(lines)


def _split_into_batches(articles: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    return [articles[i:i + BATCH_SIZE] for i in range(0, len(articles), BATCH_SIZE)]


def _match_strict_scorer_results_to_articles(ai_results: list, articles: list) -> list:
    """Match exact request IDs, then enforce unique batch order and exact titles."""
    expected_by_id = {}
    duplicate_expected_ids = set()
    for expected_order, article in enumerate(articles, start=1):
        if not isinstance(article, dict):
            continue
        request_id = article.get("gate_request_id")
        if not isinstance(request_id, str) or not request_id.strip():
            continue
        if request_id in expected_by_id:
            duplicate_expected_ids.add(request_id)
        else:
            expected_by_id[request_id] = (expected_order, article)
    for request_id in duplicate_expected_ids:
        expected_by_id.pop(request_id, None)

    rows_by_id = {}
    rows_by_order = {}
    for result in ai_results:
        if not isinstance(result, dict):
            continue
        order = result.get("sira")
        if type(order) is int and 1 <= order <= len(articles):
            rows_by_order.setdefault(order, []).append(result)
        request_id = result.get("request_id")
        if isinstance(request_id, str) and request_id in expected_by_id:
            rows_by_id.setdefault(request_id, []).append(result)

    matched = []
    for request_id, (expected_order, article) in expected_by_id.items():
        rows = rows_by_id.get(request_id, [])
        if len(rows) != 1 or len(rows_by_order.get(expected_order, [])) != 1:
            continue
        result = rows[0]
        order = result.get("sira")
        if type(order) is not int or order != expected_order:
            continue
        returned_title = result.get("baslik")
        expected_title = article.get("title", "")
        if not isinstance(returned_title, str) or not isinstance(expected_title, str):
            continue
        if _normalize_scorer_title(returned_title) != _normalize_scorer_title(expected_title):
            continue
        matched.append((result, article))
    return matched
