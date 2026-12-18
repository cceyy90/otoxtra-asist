"""Editoryal uygunluk kapısı, doğrulanmış puanlama ve eşik seçimi."""
from __future__ import annotations

import json
import time
import unicodedata
from typing import Optional, Tuple

from agents.scorer_helpers import (
    BATCH_DELAY_SECONDS,
    _ELIGIBILITY_MAX_TOKENS,
    _SCORER_MAX_TOKENS,
    _ensure_article_id,
    _format_articles_numbered,
    _is_score_breakdown_enabled,
    _mark_unscored,
    _match_ai_results_to_articles,
    _normalize_ai_results,
    _safe_int,
    _split_into_batches,
    _strict_int,
    _validate_score_result,
)
from core.ai_client import ask_ai, parse_ai_json
from core.config_loader import load_config
from core.helpers import get_posted_news, get_today_post_count
from core.logger import log


_ELIGIBILITY_DECISIONS = {"eligible", "ineligible", "uncertain"}


def _normalize_evidence_text(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold().strip()


def _eligibility_prompt() -> str:
    prompts = load_config("prompts")
    return str(prompts.get("automotive_eligibility", "") or "").strip() if isinstance(prompts, dict) else ""


def _eligibility_request_text(batch: list[dict]) -> str:
    rows = []
    for index, article in enumerate(batch, start=1):
        rows.append({
            "id": _ensure_article_id(article),
            "sira": index,
            "baslik": str(article.get("title") or "").strip(),
            "ozet": str(article.get("summary") or "").strip(),
        })
    return json.dumps(rows, ensure_ascii=False)


def _validate_eligibility_batch(batch: list[dict], parsed: object) -> list[dict]:
    """Eksik, bozuk veya mükerrer kararları güvenli biçimde uncertain yap."""
    expected = {_ensure_article_id(article): article for article in batch}
    rows = parsed if isinstance(parsed, list) else None
    counts: dict[str, int] = {}
    if rows is not None:
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                counts[row["id"]] = counts.get(row["id"], 0) + 1

    unexpected_ids = set(counts) - set(expected)
    if unexpected_ids:
        return [
            {
                "id": _ensure_article_id(article),
                "title": str(article.get("title") or "")[:180],
                "decision": "uncertain",
                "reason": "eligibility_unexpected_id",
                "evidence": "",
            }
            for article in batch
        ]

    validated: list[dict] = []
    for index, article in enumerate(batch, start=1):
        article_id = _ensure_article_id(article)
        row_list = [
            row for row in (rows or [])
            if isinstance(row, dict) and row.get("id") == article_id
        ]
        decision = "uncertain"
        reason = "eligibility_missing_or_invalid_result"
        evidence = ""
        if len(row_list) == 1 and counts.get(article_id) == 1:
            row = row_list[0]
            required = {"id", "sira", "decision", "reason", "evidence"}
            if (
                set(row) == required
                and _strict_int(row.get("sira"))
                and row["sira"] == index
                and row.get("decision") in _ELIGIBILITY_DECISIONS
                and isinstance(row.get("reason"), str)
                and row["reason"].strip()
                and isinstance(row.get("evidence"), str)
            ):
                decision = row["decision"]
                reason = row["reason"].strip()[:240]
                evidence = row["evidence"].strip()[:240]
                if decision == "eligible":
                    source_text = " ".join((
                        str(article.get("title") or ""),
                        str(article.get("summary") or ""),
                    ))
                    evidence_found = bool(evidence) and _normalize_evidence_text(evidence) in _normalize_evidence_text(source_text)
                    if not article.get("title") or not article.get("summary") or not evidence_found:
                        decision = "uncertain"
                        reason = "eligibility_evidence_missing_or_not_in_title_summary"
                        evidence = ""
            else:
                reason = "eligibility_schema_or_order_invalid"
        elif counts.get(article_id, 0) > 1:
            reason = "eligibility_duplicate_id"

        article["eligibility"] = decision
        article["eligibility_reason"] = reason
        if evidence:
            article["eligibility_evidence"] = evidence
        else:
            article.pop("eligibility_evidence", None)
        validated.append({
            "id": article_id,
            "title": str(article.get("title") or "")[:180],
            "decision": decision,
            "reason": reason,
            "evidence": evidence,
        })
    return validated


def evaluate_editorial_eligibility(articles: list[dict]) -> tuple[list[dict], list[dict]]:
    """Run the independent topic gate before quality scoring; fail closed."""
    if not articles:
        return [], []
    prompt = _eligibility_prompt()
    if not prompt:
        decisions = []
        for article in articles:
            article["eligibility"] = "uncertain"
            article["eligibility_reason"] = "eligibility_prompt_missing"
            decisions.append({
                "id": _ensure_article_id(article),
                "title": str(article.get("title") or "")[:180],
                "decision": "uncertain",
                "reason": "eligibility_prompt_missing",
                "evidence": "",
            })
        log("[EDITORIAL] Eligibility prompt missing; all candidates fail closed", "ERROR")
        return [], decisions

    eligible: list[dict] = []
    all_decisions: list[dict] = []
    batches = _split_into_batches(articles)
    for batch_num, batch in enumerate(batches, start=1):
        # Empty title/summary cannot support an evidence-based positive decision.
        evaluable = []
        pre_rejected = []
        input_id_counts: dict[str, int] = {}
        for article in batch:
            article_id = _ensure_article_id(article)
            input_id_counts[article_id] = input_id_counts.get(article_id, 0) + 1
        for article in batch:
            article_id = _ensure_article_id(article)
            if input_id_counts[article_id] > 1:
                article["eligibility"] = "uncertain"
                article["eligibility_reason"] = "eligibility_duplicate_input_id"
                pre_rejected.append({
                    "id": article_id,
                    "title": str(article.get("title") or "")[:180],
                    "decision": "uncertain",
                    "reason": "eligibility_duplicate_input_id",
                    "evidence": "",
                })
                continue
            if not str(article.get("title") or "").strip() or not str(article.get("summary") or "").strip():
                article["eligibility"] = "uncertain"
                article["eligibility_reason"] = "eligibility_title_or_summary_missing"
                pre_rejected.append({
                    "id": article["editorial_id"],
                    "title": str(article.get("title") or "")[:180],
                    "decision": "uncertain",
                    "reason": "eligibility_title_or_summary_missing",
                    "evidence": "",
                })
            else:
                evaluable.append(article)
        all_decisions.extend(pre_rejected)
        if not evaluable:
            continue
        log(f"[EDITORIAL] Eligibility batch {batch_num}: candidates={len(evaluable)}", "INFO")
        decisions = []
        for attempt in range(2):
            try:
                response = ask_ai(
                    prompt=f"{prompt}\n\nHABERLER (JSON):\n{_eligibility_request_text(evaluable)}",
                    stage="scoring_eligibility",
                    max_tokens=_ELIGIBILITY_MAX_TOKENS,
                )
                parsed = parse_ai_json(response) if response else None
            except Exception as exc:
                parsed = None
                log(f"[EDITORIAL] Eligibility batch {batch_num} attempt {attempt + 1} failed: {exc}", "ERROR")
            decisions = _validate_eligibility_batch(evaluable, parsed)
            structural_failure = any(
                row["reason"] in {
                    "eligibility_missing_or_invalid_result",
                    "eligibility_schema_or_order_invalid",
                    "eligibility_duplicate_id",
                }
                for row in decisions
            )
            if not structural_failure or attempt == 1:
                break
            log(f"[EDITORIAL] Eligibility batch {batch_num}: retrying invalid response", "WARNING")
        all_decisions.extend(decisions)
        eligible_ids = {row["id"] for row in decisions if row["decision"] == "eligible"}
        for article in evaluable:
            if article["editorial_id"] in eligible_ids:
                eligible.append(article)
            else:
                log(
                    f"[EDITORIAL] Rejected before scoring: {article.get('eligibility_reason')} | "
                    f"{str(article.get('title') or '')[:100]}",
                    "INFO" if article.get("eligibility") == "ineligible" else "WARNING",
                )
        if batch_num < len(batches):
            time.sleep(BATCH_DELAY_SECONDS)
    return eligible, all_decisions


def _score_batch_once(batch: list, prompt: str, batch_num: int) -> tuple[Optional[list], str]:
    """En fazla bir retry; provider fallback chain aynen ask_ai içinde kalır."""
    last_pairs = None
    last_error = "ai_invalid_response"
    for attempt in range(2):
        log(
            f"[SCORER] Batch {batch_num}: AI attempt {attempt + 1}/2 "
            f"(articles={len(batch)}, max_tokens={_SCORER_MAX_TOKENS})",
            "INFO",
        )
        try:
            ai_response = ask_ai(
                prompt=f"{prompt}\n\nHABERLER:\n{_format_articles_numbered(batch)}",
                stage="scoring",
                max_tokens=_SCORER_MAX_TOKENS,
            )
            parsed = parse_ai_json(ai_response) if ai_response else None
        except Exception as exc:
            parsed = None
            last_error = "ai_request_or_parse_failed"
            log(f"[SCORER] Batch {batch_num}: AI attempt {attempt + 1} failed: {exc}", "ERROR")
        ai_results = _normalize_ai_results(parsed)
        if ai_results is None or any(not isinstance(row, dict) for row in ai_results):
            last_error = "ai_parse_or_shape_failed"
            log(f"[SCORER] Batch {batch_num}: invalid JSON array/object response", "WARNING")
            if attempt == 0:
                continue
            return None, last_error
        pairs = _match_ai_results_to_articles(ai_results, batch)
        last_pairs = pairs
        structurally_valid = len(pairs) == len(batch)
        if structurally_valid:
            for result, article in pairs:
                valid, _, _, _ = _validate_score_result(result, article)
                if not valid:
                    structurally_valid = False
                    break
        if structurally_valid:
            log(f"[SCORER] Batch {batch_num}: exact ID matches={len(pairs)}/{len(batch)}", "INFO")
            return pairs, ""
        last_error = "ai_invalid_or_incomplete_score_result"
        if attempt == 0:
            log(f"[SCORER] Batch {batch_num}: invalid result; retrying once", "WARNING")
    return last_pairs, last_error


def run_viral_scoring(articles: list) -> list:
    """Score only valid AI rows. No heuristic/default score is ever synthesized."""
    if not articles:
        return []
    scorer_prompt = load_config("prompts").get("viral_scorer", "")
    if not scorer_prompt:
        for article in articles:
            _mark_unscored(article, "scoring_prompt_missing")
        log("[SCORER] viral_scorer prompt missing; candidates excluded", "ERROR")
        return []

    batches = _split_into_batches(articles)
    all_scored: list[dict] = []
    log(f"[SCORER] Starting validated scoring: {len(articles)} articles in {len(batches)} batches", "INFO")
    for batch_num, batch in enumerate(batches, start=1):
        pairs, batch_error = _score_batch_once(batch, scorer_prompt, batch_num)
        if pairs is None:
            for article in batch:
                _mark_unscored(article, batch_error or "ai_invalid_response")
            continue

        matched_ids = {article["editorial_id"] for _, article in pairs}
        for index, (result, article) in enumerate(pairs, start=1):
            valid, reason, breakdown, score = _validate_score_result(result, article)
            if not valid:
                _mark_unscored(article, reason)
                log(f"[SCORER] Excluded invalid score: {reason} | {article.get('editorial_id')}", "WARNING")
                continue
            if not _strict_int(result.get("sira")) or result["sira"] != index:
                _mark_unscored(article, "ai_score_order_mismatch")
                log(f"[SCORER] Excluded score/order mismatch | {article.get('editorial_id')}", "WARNING")
                continue
            article["base_ai_score"] = score
            article["score"] = score
            article["score_breakdown"] = breakdown
            article["score_reason"] = "ai_scored"
            article["score_explanation"] = result["gerekce"].strip()
            article["scoring_status"] = "valid"
            article.pop("scoring_error", None)
            all_scored.append(article)

        for article in batch:
            if article.get("editorial_id") not in matched_ids:
                reason = article.get("scoring_error", "ai_missing_result")
                _mark_unscored(article, reason)
                log(f"[SCORER] Excluded unmatched article: {reason} | {article.get('editorial_id')}", "WARNING")
        if batch_num < len(batches):
            time.sleep(BATCH_DELAY_SECONDS)

    all_scored.sort(key=lambda item: (-item.get("score", 0), -_safe_int(item.get("trend_count", 1), 1)))
    log(f"[SCORER] Scoring complete: valid={len(all_scored)}, excluded={len(articles) - len(all_scored)}", "INFO")
    return all_scored


def apply_freshness_bonus(scored_articles: list) -> list:
    """Compatibility hook: freshness is a scored component, never an add-on."""
    for article in scored_articles or []:
        article["freshness_bonus"] = 0
    return scored_articles or []


def apply_trend_bonus(scored_articles: list) -> list:
    """Trend count is only a tie-breaker; source priority/trend add no points."""
    for article in scored_articles or []:
        article["trend_bonus"] = 0
        article["trend_bonus_raw"] = 0
    return sorted(
        scored_articles or [],
        key=lambda item: (-item.get("score", 0), -_safe_int(item.get("trend_count", 1), 1)),
    )


def _get_active_threshold() -> int:
    scoring_config = load_config("scoring")
    thresholds = scoring_config.get("thresholds", {}) if isinstance(scoring_config, dict) else {}
    publish_score = _safe_int(thresholds.get("publish_score", 40), 40)
    slow_day_score = _safe_int(thresholds.get("slow_day_score", 30), 30)
    today_post_count = get_today_post_count(get_posted_news())
    # Preserve existing scorer rule: first three daily posts use slow_day_score.
    return slow_day_score if today_post_count < 3 else publish_score


def _log_score_breakdown(scored_articles: list, threshold: int) -> None:
    if not _is_score_breakdown_enabled():
        return
    for index, article in enumerate(scored_articles[:5], start=1):
        log(
            f"[SCORER] {index}) score={article.get('score')} "
            f"components={article.get('score_breakdown')} threshold={threshold} | "
            f"{str(article.get('title') or '')[:90]}",
            "INFO",
        )


def _build_cooldown_candidates(scored: list, selected_article: Optional[dict] = None, limit: int = 50) -> list[dict]:
    selected_id = id(selected_article) if selected_article is not None else None
    candidates: list[dict] = []
    for article in scored:
        if selected_id is not None and id(article) == selected_id:
            continue
        candidates.append({
            "title": article.get("title", ""),
            "link": article.get("link", ""),
            "score": article.get("score", 0),
            "score_reason": article.get("score_reason", ""),
            "source_name": article.get("source_name", ""),
            "topic_fingerprint": article.get("topic_fingerprint", ""),
        })
        if len(candidates) >= limit:
            break
    return candidates


def _decision_summary(decisions: list[dict]) -> dict:
    counts = {decision: 0 for decision in _ELIGIBILITY_DECISIONS}
    for row in decisions:
        value = row.get("decision")
        if value in counts:
            counts[value] += 1
    return counts


def _score_error_summary(articles: list[dict]) -> list[dict]:
    return [
        {
            "id": article.get("editorial_id", ""),
            "title": str(article.get("title") or "")[:180],
            "reason": article.get("scoring_error", ""),
        }
        for article in articles
        if article.get("scoring_status") == "invalid"
    ]


def filter_and_score(articles: list) -> Tuple[Optional[dict], dict]:
    if not articles:
        return None, {"skipped": True, "skip_reason": "no_articles"}

    for article in articles:
        _ensure_article_id(article)
    eligible, eligibility_decisions = evaluate_editorial_eligibility(articles)
    decision_meta = {
        "eligibility_decisions": eligibility_decisions,
        "eligibility_summary": _decision_summary(eligibility_decisions),
    }
    if not eligible:
        log(f"[EDITORIAL] No eligible article; summary={decision_meta['eligibility_summary']}", "INFO")
        return None, {
            **decision_meta,
            "skipped": True,
            "skip_reason": "No article above threshold",
            "decision_stage": "eligibility",
            "threshold": _get_active_threshold(),
            "scored_count": 0,
            "scoring_errors": [],
        }

    scored = run_viral_scoring(eligible)
    score_errors = _score_error_summary(eligible)
    if not scored:
        log(f"[SCORER] No valid scores; excluded={len(score_errors)}", "WARNING")
        return None, {
            **decision_meta,
            "skipped": True,
            "skip_reason": "No article above threshold",
            "decision_stage": "scoring_validation",
            "threshold": _get_active_threshold(),
            "scored_count": 0,
            "scoring_errors": score_errors,
        }

    # Timeliness is already one of the five model-scored components. Trend is
    # only a deterministic tie-breaker; neither signal changes the score.
    scored = apply_freshness_bonus(scored)
    scored = apply_trend_bonus(scored)
    threshold = _get_active_threshold()
    _log_score_breakdown(scored, threshold)
    top_summary = [
        {
            "title": article.get("title", ""),
            "score": article.get("score", 0),
            "score_breakdown": article.get("score_breakdown", {}),
            "score_reason": article.get("score_reason", ""),
        }
        for article in scored[:3]
    ]
    above_threshold = [article for article in scored if article.get("score", -1) >= threshold]
    base_meta = {
        **decision_meta,
        "threshold": threshold,
        "top_articles": top_summary,
        "scored_count": len(scored),
        "scoring_errors": score_errors,
    }
    if not above_threshold:
        top = scored[0] if scored else {}
        return None, {
            **base_meta,
            "skipped": True,
            "skip_reason": "No article above threshold",
            "decision_stage": "quality_threshold",
            "top_score": _safe_int(top.get("score", 0), 0),
            "top_title": top.get("title", ""),
            "cooldown_candidates": _build_cooldown_candidates(scored),
        }
    selected = above_threshold[0]
    log(
        f"[EDITORIAL] Final decision=selected stage=quality_threshold "
        f"eligible=true score={selected['score']} threshold={threshold} id={selected['editorial_id']}",
        "INFO",
    )
    return selected, {
        **base_meta,
        "skipped": False,
        "decision_stage": "quality_threshold",
        "cooldown_candidates": _build_cooldown_candidates(scored, selected),
    }
