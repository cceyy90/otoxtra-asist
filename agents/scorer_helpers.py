"""Skorer için katı AI yanıtı doğrulama ve eşleştirme yardımcıları."""
from __future__ import annotations

import hashlib
import os
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from core.helpers import _safe_int
from core.logger import log

BATCH_SIZE = 8
BATCH_DELAY_SECONDS = 3
_SCORER_MAX_TOKENS = 4000
_ELIGIBILITY_MAX_TOKENS = 2400

# Tek puan kaynağı: AI breakdown. Bonuslar bu toplamı değiştirmez.
_SCORE_COMPONENTS: Dict[str, int] = {
    "okur_faydasi": 30,
    "haber_degeri": 25,
    "kanit_acikligi": 20,
    "yeni_bilgi": 15,
    "zaman_duyarliligi": 10,
}


def _is_score_breakdown_enabled() -> bool:
    value = os.environ.get("DEBUG_SCORE_BREAKDOWN", "false").strip().lower()
    return value in ("1", "true", "yes", "on")


def _allow_skip_as_success() -> bool:
    # Mevcut orchestrator skip/error davranışını koru.
    return False


def _strict_int(value: Any) -> bool:
    return type(value) is int


def _ensure_article_id(article: Dict[str, Any]) -> str:
    """Haber URL'si ve başlığından çağrılar arasında kararlı, opak ID üret."""
    current = article.get("editorial_id")
    if isinstance(current, str) and current.startswith("news-"):
        return current
    identity = "\x1f".join((str(article.get("link") or article.get("url") or ""),
                            str(article.get("title") or "")))
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    article["editorial_id"] = f"news-{digest}"
    return article["editorial_id"]


def _normalize_ai_results(parsed: Any) -> Optional[List[Any]]:
    """Scorer sözleşmesi JSON dizisidir; tek nesne/dict yanıtını kabul etme."""
    return parsed if isinstance(parsed, list) else None


def _split_into_batches(articles: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    return [articles[i:i + BATCH_SIZE] for i in range(0, len(articles), BATCH_SIZE)]


def _format_articles_numbered(articles: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for index, article in enumerate(articles, start=1):
        title = str(article.get("title") or "Başlık yok").strip()
        summary = str(article.get("summary") or "").strip()
        if len(summary) > 900:
            summary = summary[:897] + "..."
        lines.append(
            f"ID: {_ensure_article_id(article)} | sira: {index} | "
            f"Baslik: {title} | Ozet: {summary}"
        )
    return "\n".join(lines)


def _match_ai_results_to_articles(
    ai_results: List[Dict[str, Any]], articles: List[Dict[str, Any]],
) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Yalnız tam ID + sıra eşleşmesi; başlık/fuzzy eşleşmesi puan taşıyamaz."""
    article_by_id: Dict[str, Dict[str, Any]] = {}
    duplicate_article_ids: Set[str] = set()
    for article in articles:
        article_id = _ensure_article_id(article)
        if article_id in article_by_id:
            duplicate_article_ids.add(article_id)
        article_by_id[article_id] = article

    results_by_id: Dict[str, List[Dict[str, Any]]] = {}
    for result in ai_results:
        if not isinstance(result, dict):
            log("[SCORER] AI result is not an object; rejected", "WARNING")
            continue
        article_id = result.get("id")
        if not isinstance(article_id, str) or not article_id:
            log("[SCORER] AI result missing stable id; rejected", "WARNING")
            continue
        results_by_id.setdefault(article_id, []).append(result)

    unexpected_ids = set(results_by_id) - set(article_by_id)
    if unexpected_ids:
        log("[SCORER] AI returned unexpected article IDs; rejecting entire batch", "WARNING")
        for article in articles:
            article["scoring_error"] = "ai_unexpected_id"
        return []

    matched: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for index, article in enumerate(articles, start=1):
        article_id = _ensure_article_id(article)
        rows = results_by_id.get(article_id, [])
        if article_id in duplicate_article_ids:
            article["scoring_error"] = "duplicate_input_id"
            continue
        if len(rows) != 1:
            article["scoring_error"] = "ai_missing_result" if not rows else "ai_duplicate_id"
            log(f"[SCORER] {article_id}: {article['scoring_error']}", "WARNING")
            continue
        result = rows[0]
        if not _strict_int(result.get("sira")) or result["sira"] != index:
            article["scoring_error"] = "ai_order_id_mismatch"
            log(f"[SCORER] {article_id}: sira/id mismatch", "WARNING")
            continue
        matched.append((result, article))
    return matched


def _normalize_title(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip())


def _validate_score_result(
    result: Dict[str, Any], article: Dict[str, Any],
) -> Tuple[bool, str, Optional[Dict[str, int]], Optional[int]]:
    expected_fields = {"id", "sira", "baslik", "puan", "gerekce", "detay"}
    if set(result) != expected_fields:
        return False, "ai_score_schema_invalid", None, None
    if result.get("id") != _ensure_article_id(article):
        return False, "ai_score_id_mismatch", None, None
    title = result.get("baslik")
    if not isinstance(title, str) or _normalize_title(title) != _normalize_title(str(article.get("title") or "")):
        return False, "ai_score_title_mismatch", None, None
    score = result.get("puan")
    if not _strict_int(score) or not 0 <= score <= 100:
        return False, "ai_score_out_of_range_or_type", None, None
    reason = result.get("gerekce")
    if not isinstance(reason, str) or not reason.strip():
        return False, "ai_score_reason_missing", None, None
    detail = result.get("detay")
    if not isinstance(detail, dict) or set(detail) != set(_SCORE_COMPONENTS):
        return False, "ai_score_breakdown_invalid", None, None
    normalized: Dict[str, int] = {}
    for key, maximum in _SCORE_COMPONENTS.items():
        value = detail.get(key)
        if not _strict_int(value) or not 0 <= value <= maximum:
            return False, f"ai_component_invalid:{key}", None, None
        normalized[key] = value
    component_total = sum(normalized.values())
    if component_total != score:
        return False, "ai_score_component_total_mismatch", None, None
    return True, "", normalized, score


def _mark_unscored(article: Dict[str, Any], reason: str) -> None:
    """Hata metadata'sı; hiçbir puan/fallback değeri üretmez."""
    article.pop("score", None)
    article.pop("base_ai_score", None)
    article.pop("score_breakdown", None)
    article["scoring_status"] = "invalid"
    article["scoring_error"] = reason
    article["score_reason"] = reason
