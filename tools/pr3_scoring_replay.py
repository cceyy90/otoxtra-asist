"""Offline PR-3 A/B/C summary preparation and evidence comparison; never calls AI.

Usage: python -m tools.pr3_scoring_replay --input FILE [--source scored|cache|all]
       [--results FILE] [--output FILE]

A = current runtime summary (150); B = offline-cleaned summary (150);
C = offline-cleaned summary (300). All variants use the same current scorer prompt.
model_input is a list of exact production batch prompts; model_input_text is only
an aggregate preview. Optional offline results: {"A": [...], "B": [...], "C": [...]}.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from statistics import mean
from typing import Any

from agents.scorer_contract import (
    BATCH_SIZE, SCORE_COMPONENTS, _format_articles_numbered, _match_strict_scorer_results_to_articles,
    _normalize_scorer_title, _split_into_batches,
)


C_MAXIMA = dict(SCORE_COMPONENTS)
VARIANTS = {"A": (150, False), "B": (150, True), "C": (300, True)}
QUALITY_PATTERNS = {
    "Togg": r"togg", "Sahibinden": r"sahibinden", "Nissan": r"nissan",
    "Leapmotor": r"leapmotor", "Porsche": r"porsche", "Ferrari": r"ferrari",
    "AB-Made in EU": r"made in eu",
}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "div", "li", "h1", "h2", "h3", "blockquote"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"p", "div", "li", "h1", "h2", "h3", "blockquote"}:
            self.parts.append(" ")


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def raw_summary(article: dict) -> str:
    """Mirror the runtime formatter: no HTML cleanup, only strip and fallback if absent."""
    return _text(article.get("summary", "No summary")).strip()


def clean_summary(summary: str, title: str = "") -> str:
    """Offline-only cleanup: HTML/whitespace and exact-title publisher footer."""
    parser = _TextExtractor()
    parser.feed(summary)
    parser.close()
    text = " ".join("".join(parser.parts).split())
    if title:
        title_pattern = r"\s+".join(re.escape(part) for part in title.split())
        footer = re.compile(
            r"\s*" + title_pattern + r"\s+yazısı ilk (?:önce|olarak)\s+.+?"
            r"(?:ortaya çıktı|yayınlandı)\.?\s*$", re.IGNORECASE,
        )
        text = footer.sub("", text).rstrip()
    return text


def truncate_summary(summary: str, limit: int) -> str:
    summary = summary.strip()
    return summary if len(summary) <= limit else summary[:limit - 3] + "..."


def _records(data: Any, source: str) -> list[dict]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if not isinstance(data, dict):
        raise ValueError("input must be an evidence object or an article list")
    scored = data.get("scored_records", [])
    cache = data.get("current_cache_context", [])
    if not isinstance(scored, list) or not isinstance(cache, list):
        raise ValueError("scored_records and current_cache_context must be lists")
    if source == "scored":
        return [row for row in scored if isinstance(row, dict)]
    if source == "cache":
        return [row for row in cache if isinstance(row, dict)]
    combined = []
    seen = set()
    for row in [*scored, *cache]:
        if not isinstance(row, dict):
            continue
        key = row.get("title_id") or row.get("title")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        combined.append(row)
    return combined


def _prompt(path: str | None = None) -> str:
    if path:
        return Path(path).read_text(encoding="utf-8")
    config = Path(__file__).resolve().parents[1] / "config" / "prompts.json"
    value = json.loads(config.read_text(encoding="utf-8")).get("viral_scorer")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("viral_scorer prompt missing")
    return value


def _model_input(prompt: str, articles: list[dict], summary_limit: int = 150) -> str:
    production_articles = [{**a, "gate_request_id": a.get("gate_request_id", a.get("request_id", ""))}
                           for a in articles]
    return prompt + "\n\n" + _format_articles_numbered(production_articles, summary_limit)


def _strict_int(value: Any) -> bool:
    return type(value) is int


def _historical_row(row: dict) -> dict:
    breakdown = row.get("score_breakdown")
    complete = (isinstance(breakdown, dict) and set(breakdown) == set(C_MAXIMA)
                and all(_strict_int(breakdown.get(k)) for k in C_MAXIMA))
    base, score = row.get("base_ai_score"), row.get("score")
    fresh, trend = row.get("freshness_bonus"), row.get("trend_bonus")
    nominal_known = all(_strict_int(v) for v in (base, fresh, trend))
    return {
        "title": row.get("title", ""), "run_id": row.get("run_id"), "roles": row.get("roles", []),
        "base_ai_score": base, "score": score, "score_valid": row.get("score_valid"),
        "score_breakdown": breakdown, "breakdown_complete": complete,
        "breakdown_sum": sum(breakdown[k] for k in C_MAXIMA) if complete else None,
        "score_matches_breakdown": (sum(breakdown[k] for k in C_MAXIMA) == score)
            if complete and _strict_int(score) else None,
        "freshness_bonus": fresh, "trend_bonus": trend, "trend_bonus_raw": row.get("trend_bonus_raw"),
        "base_plus_nominal_bonuses": base + fresh + trend if nominal_known else None,
        "base_plus_nominal_matches_score": base + fresh + trend == score
            if nominal_known and _strict_int(score) else None,
        "c_component_over_max": [k for k in C_MAXIMA if complete and breakdown[k] > C_MAXIMA[k]],
        "trend_bonus_applied": row.get("trend_bonus_applied"),
        "f2_status": "unknown_missing_applied" if not _strict_int(row.get("trend_bonus_applied")) else "available",
    }


def _timestamp_groups(data: Any) -> list[dict]:
    if not isinstance(data, dict):
        return []
    groups = defaultdict(dict)
    scored = data.get("scored_records")
    cache = data.get("current_cache_context")
    for row in [*(scored if isinstance(scored, list) else []), *(cache if isinstance(cache, list) else [])]:
        if not isinstance(row, dict):
            continue
        stamp = row.get("published") or row.get("published_at")
        source = row.get("source_id_hash") or row.get("source_id")
        title = row.get("title_id") or row.get("title")
        if stamp and source and title:
            groups[(source, stamp)][title] = row
    result = []
    for (source, stamp), rows in groups.items():
        if len(rows) < 2:
            continue
        try:
            parsed = datetime.fromisoformat(stamp)
            suspect = parsed.utcoffset() is not None and parsed.utcoffset().total_seconds() == 10800 and parsed.microsecond != 0
        except (ValueError, TypeError):
            suspect = False
        result.append({"source_id": source, "published": stamp, "distinct_titles": len(rows),
                       "titles": [row.get("title", "") for row in rows.values()],
                       "fetched_at": sorted({row.get("fetched_at", "") for row in rows.values() if row.get("fetched_at")}),
                       "suspected_now_iso": suspect,
                       "provenance": "not supplied; repeated timestamp is evidence, not proof"})
    return sorted(result, key=lambda row: (-row["distinct_titles"], row["published"]))


def prepare(data: Any, *, source: str = "scored", prompt: str | None = None) -> dict:
    records = _records(data, source)
    if not records:
        raise ValueError("no records for selected source")
    prompt = _prompt() if prompt is None else prompt
    variants = {key: [] for key in VARIANTS}
    details = []
    for index, row in enumerate(records, start=1):
        title = _text(row.get("title")).strip()
        raw = raw_summary(row)
        cleaned = clean_summary(raw, title)
        request_id = _text(row.get("gate_request_id")) or f"pr3-{index:06d}"
        summaries = {}
        for key, (limit, clean) in VARIANTS.items():
            value = cleaned if clean else raw
            summary = truncate_summary(value, limit)
            summaries[key] = summary
            variants[key].append({"request_id": request_id, "gate_request_id": request_id,
                                  "global_index": index, "title": title, "summary": summary})
        details.append({"request_id": request_id, "title": title, "title_id": row.get("title_id"),
                        "run_id": row.get("run_id"), "raw_length": len(raw), "cleaned_length": len(cleaned),
                        "declared_summary_length": row.get("summary_length"),
                        "declared_matches_available": (row.get("summary_length") == len(raw))
                            if _strict_int(row.get("summary_length")) else None,
                        "cleaning_changed": raw != cleaned, "summaries": summaries,
                        "variant_lengths": {k: len(v) for k, v in summaries.items()},
                        "truncated": {k: len(cleaned if VARIANTS[k][1] else raw) > VARIANTS[k][0]
                                      for k in VARIANTS}})
    historical = [_historical_row(row) for row in records if "score" in row]
    quality = {}
    for label, pattern in QUALITY_PATTERNS.items():
        matches = []
        for index, row in enumerate(records):
            if re.search(pattern, _text(row.get("title")), re.IGNORECASE):
                matches.append({**details[index], "historical": _historical_row(row) if "score" in row else None})
        if matches:
            quality[label] = matches
    variant_data = {}
    for key, rows in variants.items():
        limit = VARIANTS[key][0]
        batches = []
        for batch_index, batch in enumerate(_split_into_batches(rows), start=1):
            for local_index, article in enumerate(batch, start=1):
                article.update(batch=batch_index, sira=local_index)
            batches.append({"batch": batch_index, "articles": batch,
                            "model_input": _model_input(prompt, batch, limit)})
        model_inputs = [batch["model_input"] for batch in batches]
        variant_data[key] = {
            "limit": limit, "cleaned": VARIANTS[key][1], "batch_size": BATCH_SIZE,
            "batch_count": len(batches), "articles": rows, "batches": batches,
            "model_inputs": model_inputs, "model_input": model_inputs,
            "model_input_text": "\n\n".join(model_inputs),
        }
    return {
        "mode": "offline_only", "model_api_called": False, "model_results": None,
        "source": source, "record_count": len(records),
        "scoring_scheme": "C: 15/20/25/25/15 (same prompt for all summary variants)",
        "variant_definitions": {"A": "current runtime: raw summary, 150", "B": "offline cleaned, 150",
                               "C": "offline cleaned, 300"},
        "variants": variant_data, "details": details, "quality_examples": quality, "historical": historical,
        "timestamp_groups": _timestamp_groups(data),
        "limitations": data.get("limitations", []) if isinstance(data, dict) else [],
        "api_gap": "No model/API evaluation was run; paired score deltas require approved model results.",
    }


def _validate_row(row: Any, expected: dict) -> tuple[bool, str]:
    if not isinstance(row, dict):
        return False, "row_not_object"
    if row.get("request_id") != expected["request_id"]:
        return False, "request_id_mismatch"
    if type(row.get("sira")) is not int or row.get("sira") != expected["sira"]:
        return False, "order_mismatch"
    returned, title = row.get("baslik"), expected.get("title")
    if not isinstance(returned, str) or not isinstance(title, str) or _normalize_scorer_title(returned) != _normalize_scorer_title(title):
        return False, "title_mismatch"
    score = row.get("puan")
    if not _strict_int(score) or not 0 <= score <= 100:
        return False, "invalid_base_score"
    detail = row.get("detay")
    if not isinstance(detail, dict) or set(detail) != set(C_MAXIMA):
        return False, "missing_or_extra_components"
    if any(not _strict_int(detail[k]) or not 0 <= detail[k] <= C_MAXIMA[k] for k in C_MAXIMA):
        return False, "invalid_component"
    if sum(detail.values()) != score:
        return False, "breakdown_total_mismatch"
    return True, "valid"


def _variant_batches(variant_data: dict) -> list[dict]:
    if variant_data.get("batches"):
        return variant_data["batches"]
    return [{"batch": index, "articles": [{**article, "sira": order, "batch": index}
                                          for order, article in enumerate(batch, start=1)]}
            for index, batch in enumerate(_split_into_batches(variant_data["articles"]), start=1)]


def _result_rows(value: Any, variant: str) -> list[tuple[Any, Any]]:
    if isinstance(value, dict) and "batches" in value:
        value = value["batches"]
    if not isinstance(value, list):
        raise ValueError(f"results.{variant} must be a list (flat or per-batch)")
    if value and all(isinstance(item, list) for item in value):
        return [(index, row) for index, batch in enumerate(value, start=1) for row in batch]
    if value and all(isinstance(item, dict) and "rows" in item and "batch" in item for item in value):
        return [(item["batch"], row) for item in value if isinstance(item["rows"], list) for row in item["rows"]]
    return [(row.get("batch") if isinstance(row, dict) else None, row) for row in value]


def compare_results(prepared: dict, results: Any) -> dict:
    if not isinstance(results, dict):
        raise ValueError("results must be an object keyed by A, B, C")
    valid = {}
    summaries = {}
    for variant, variant_data in prepared["variants"].items():
        batches = _variant_batches(variant_data)
        batch_numbers = {batch["batch"] for batch in batches}
        expected = defaultdict(list)
        for batch in batches:
            for article in batch["articles"]:
                expected[article["request_id"]].append((batch["batch"], article))
        rows = _result_rows(results.get(variant, []), variant)
        by_id = defaultdict(list)
        batch_rows = defaultdict(list)
        invalid = []
        for declared_batch, row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("request_id"), str) or not row["request_id"].strip():
                invalid.append({"request_id": None, "reason": "missing_request_id_or_row"})
                if isinstance(row, dict) and type(declared_batch) is int and declared_batch in batch_numbers:
                    batch_rows[declared_batch].append(row)
                elif isinstance(row, dict) and len(batches) == 1:
                    batch_rows[batches[0]["batch"]].append(row)
                continue
            request_id = row["request_id"]
            by_id[request_id].append((declared_batch, row))
            if type(declared_batch) is int and declared_batch in batch_numbers:
                batch_rows[declared_batch].append(row)
            elif len(expected.get(request_id, [])) == 1:
                batch_rows[expected[request_id][0][0]].append(row)
            elif len(batches) == 1:
                batch_rows[batches[0]["batch"]].append(row)

        matched = set()
        for batch in batches:
            articles = [{**article, "gate_request_id": article.get("gate_request_id", article.get("request_id", ""))}
                        for article in batch["articles"]]
            for row, _ in _match_strict_scorer_results_to_articles(batch_rows[batch["batch"]], articles):
                matched.add(id(row))

        valid[variant] = {}
        for request_id, entries in expected.items():
            if len(entries) != 1:
                invalid.append({"request_id": request_id, "reason": "duplicate_expected_request_id"})
                continue
            batch_number, article = entries[0]
            candidates = by_id.get(request_id, [])
            if not candidates:
                invalid.append({"request_id": request_id, "reason": "missing"})
                continue
            if len(candidates) != 1:
                invalid.append({"request_id": request_id, "reason": "duplicate_request_id"})
                continue
            declared_batch, row = candidates[0]
            if declared_batch is not None and (type(declared_batch) is not int or declared_batch != batch_number):
                invalid.append({"request_id": request_id, "reason": "batch_mismatch"})
                continue
            ok, reason = _validate_row(row, article)
            if not ok:
                invalid.append({"request_id": request_id, "reason": reason})
            elif id(row) not in matched:
                invalid.append({"request_id": request_id, "reason": "order_conflict"})
            else:
                valid[variant][request_id] = row["puan"]
        unknown = sorted(set(by_id) - set(expected))
        summaries[variant] = {"valid": len(valid[variant]), "invalid": len(invalid),
                              "unknown_request_ids": unknown, "invalid_rows": invalid}
    deltas = {}
    for left, right in (("A", "B"), ("A", "C"), ("B", "C")):
        paired = sorted(set(valid[left]) & set(valid[right]))
        values = [valid[right][key] - valid[left][key] for key in paired]
        deltas[f"{right}-{left}"] = {"paired": len(paired), "mean": mean(values) if values else None,
                                      "values": dict(zip(paired, values))}
    return {"variants": summaries, "paired_deltas": deltas, "model_api_called": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="read-only JSON evidence or article list")
    parser.add_argument("--source", choices=("scored", "cache", "all"), default="scored")
    parser.add_argument("--results", help="optional offline model results JSON; no provider is called")
    parser.add_argument("--prompt", help="optional prompt text file; default: current viral_scorer")
    parser.add_argument("--output", help="exclusive new JSON file; default stdout")
    args = parser.parse_args()
    if args.output:
        output = Path(args.output)
        for filename in (args.input, args.results, args.prompt):
            if filename and (output.resolve() == Path(filename).resolve() or
                              (output.exists() and Path(filename).exists() and os.path.samefile(output, filename))):
                parser.error("output must not refer to an input")
    try:
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
        report = prepare(data, source=args.source, prompt=_prompt(args.prompt) if args.prompt else None)
        if args.results:
            results = json.loads(Path(args.results).read_text(encoding="utf-8"))
            report["model_results"] = compare_results(report, results)
            report["api_gap"] = "Supplied offline results compared; this utility made no model/API calls."
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        try:
            with open(args.output, "x", encoding="utf-8") as handle:
                handle.write(text)
        except FileExistsError:
            parser.error("output already exists; refusing to overwrite")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
