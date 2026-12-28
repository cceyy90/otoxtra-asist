"""Offline scorer-engine, gate-isolation and historical-math regressions."""
import json
import unittest
from contextlib import ExitStack
from datetime import timedelta
from unittest import mock

from agents import agent_scorer, scorer_engine


PRODUCT_TEXT = "Toyota announced the new model after publishing its official price for buyers."
BREAKDOWN_72 = {
    "guncellik": 12,
    "etkilesim_potansiyeli": 14,
    "benzersizlik": 18,
    "gundem_gucu": 20,
    "paylasilabilirlik": 8,
}


def _article(index=1, **extra):
    item = {
        "title": f"Toyota model update {index}",
        "summary": PRODUCT_TEXT,
        "text": PRODUCT_TEXT,
        "link": f"https://example.invalid/auto/{index}",
        "published": "2026-12-21T11:30:00+03:00",
        "source_priority": "medium",
        "trend_count": 3,
        "trend_bonus": 0,
    }
    item.update(extra)
    return item


def _gate_row(index, decision="eligible", quote=PRODUCT_TEXT):
    return {
        "request_id": f"pr2-{index:06d}",
        "sira": index,
        "karar": decision,
        "basis": "vehicle_product" if decision == "eligible" else None,
        "evidence_quote": quote if decision == "eligible" else None,
    }


def _scorer_row(order, title, score=72, breakdown=None, request_id=None):
    return {
        "request_id": request_id if request_id is not None else f"gate-{order}",
        "sira": order,
        "baslik": title,
        "puan": score,
        "gerekce": "mocked offline result",
        "detay": breakdown if breakdown is not None else BREAKDOWN_72,
    }


def _config(name):
    if name == "settings":
        return {"news": {"min_summary_length": 30}}
    if name == "prompts":
        return {
            "automotive_eligibility_gate": "mock gate",
            "viral_scorer": "mock scorer",
        }
    if name == "scoring":
        return {"thresholds": {"publish_score": 40, "slow_day_score": 35}}
    return {}


class ScorerEngineGateTests(unittest.TestCase):
    def test_only_verified_eligible_reaches_scorer_and_math_golden_is_unchanged(self):
        fixed_now = scorer_engine.get_turkey_now()
        first = _article(1, title="Toyota model update 1", published=(fixed_now - timedelta(minutes=30)).isoformat())
        second = _article(2, title="Epic Games Store giveaway", summary="Epic Games Store announced a new game giveaway for PC players this week.", text="Epic Games Store announced a new game giveaway for PC players this week.")
        gate_json = json.dumps([_gate_row(1), _gate_row(2, "ineligible")])
        score_json = json.dumps([_scorer_row(1, first["title"], request_id="pr2-000001")])

        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[gate_json, score_json]) as ask, \
             mock.patch.object(scorer_engine.time, "sleep"), \
             mock.patch.object(scorer_engine, "get_today_post_count", return_value=0), \
             mock.patch.object(scorer_engine, "get_posted_news", return_value={}), \
             mock.patch.object(scorer_engine, "get_turkey_now", return_value=fixed_now):
            selected, meta = scorer_engine.filter_and_score([first, second])

        self.assertIs(selected, first)
        self.assertEqual(selected["base_ai_score"], 72)
        self.assertEqual(selected["score"], 80)
        self.assertEqual(selected["freshness_bonus"], 4)
        self.assertEqual(selected["freshness_bonus_applied"], 3)
        self.assertEqual(selected["trend_bonus"], 7)
        self.assertEqual(selected["trend_bonus_applied"], 5)
        self.assertTrue(selected["gate_passed"] is True)
        self.assertEqual(meta["gate_summary"]["eligible"], 1)
        self.assertEqual(meta["gate_summary"]["ineligible"], 1)
        self.assertEqual(ask.call_count, 2)
        self.assertIn(first["title"], ask.call_args_list[1].kwargs["prompt"])
        self.assertNotIn(second["title"], ask.call_args_list[1].kwargs["prompt"])

    def test_gate_provider_failure_does_not_erase_valid_eligible_from_other_batch(self):
        articles = [_article(i) for i in range(1, 10)]
        first_batch = json.dumps([
            _gate_row(i, "eligible" if i == 1 else "ineligible") for i in range(1, 9)
        ])
        score_json = json.dumps([_scorer_row(1, articles[0]["title"], request_id="pr2-000001")])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[first_batch, TimeoutError(), score_json]) as ask, \
             mock.patch.object(scorer_engine.time, "sleep"), \
             mock.patch.object(scorer_engine, "get_today_post_count", return_value=0), \
             mock.patch.object(scorer_engine, "get_posted_news", return_value={}):
            selected, meta = scorer_engine.filter_and_score(articles)

        self.assertIs(selected, articles[0])
        self.assertEqual(meta["gate_summary"]["successful_batches"], 1)
        self.assertEqual(meta["gate_summary"]["failed_batches"], 1)
        self.assertEqual(meta["gate_summary"]["eligible"], 1)
        self.assertEqual(ask.call_count, 3)
        self.assertFalse(articles[8].get("gate_passed", False))

    def test_all_valid_quality_rejections_use_skip_not_operational_error(self):
        article = _article(1)
        gate_json = json.dumps([_gate_row(1, "uncertain")])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", return_value=gate_json), \
             mock.patch.object(scorer_engine.time, "sleep"):
            selected, meta = scorer_engine.filter_and_score([article])
        self.assertIsNone(selected)
        self.assertTrue(meta["skipped"])
        self.assertFalse(meta.get("operational_error", False))
        self.assertEqual(meta["gate_summary"]["uncertain"], 1)

    def test_no_eligible_with_row_or_provider_error_is_operational_error(self):
        article = _article(1)
        for response in ("not json", TimeoutError()):
            with self.subTest(response=response), \
                 mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
                 mock.patch.object(scorer_engine, "ask_ai", side_effect=response), \
                 mock.patch.object(scorer_engine.time, "sleep"):
                selected, meta = scorer_engine.filter_and_score([dict(article)])
                self.assertIsNone(selected)
                self.assertTrue(meta["operational_error"])
                self.assertFalse(meta.get("skipped", False))
                self.assertIn("automotive_gate_operational_error", meta["operational_error_reason"])

    def test_invalid_score_never_receives_freshness_trend_top_or_cooldown(self):
        article = _article(1)
        gate_json = json.dumps([_gate_row(1)])
        invalid_score = json.dumps([{"request_id": "pr2-000001", "sira": 1, "baslik": article["title"], "puan": "72"}])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[gate_json, invalid_score]), \
             mock.patch.object(scorer_engine.time, "sleep"):
            selected, meta = scorer_engine.filter_and_score([article])
        self.assertIsNone(selected)
        self.assertTrue(meta["operational_error"])
        self.assertFalse(article["score_valid"])
        self.assertNotIn("score", article)
        self.assertNotIn("freshness_bonus", article)
        self.assertNotIn("trend_bonus_raw", article)
        self.assertNotIn("cooldown_candidates", meta)

    def test_freshness_and_trend_helpers_filter_invalid_candidates(self):
        invalid = _article(1, gate_passed=True, gate_request_id="x", score_valid=False, score=99)
        no_gate_identity = _article(2, gate_passed=True, gate_request_id=" ", score_valid=True, score=99)
        with mock.patch.object(scorer_engine, "get_turkey_now") as now:
            self.assertEqual(scorer_engine.apply_freshness_bonus([invalid, no_gate_identity]), [])
            self.assertEqual(scorer_engine.apply_trend_bonus([invalid, no_gate_identity]), [])
        self.assertNotIn("freshness_bonus", invalid)
        self.assertNotIn("trend_bonus_raw", invalid)
        self.assertNotIn("freshness_bonus", no_gate_identity)
        self.assertNotIn("trend_bonus_raw", no_gate_identity)

    def test_cache_gate_markers_are_cleared_before_gate_and_replaced_only_after_validation(self):
        article = _article(
            1, gate_passed=True, gate_request_id="stale", gate_basis="vehicle_product",
            gate_evidence_quote="stale evidence", score=100, score_valid=True,
        )
        gate_json = json.dumps([_gate_row(1, "ineligible")])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", return_value=gate_json), \
             mock.patch.object(scorer_engine.time, "sleep"):
            selected, meta = scorer_engine.filter_and_score([article])
        self.assertIsNone(selected)
        self.assertNotIn("gate_passed", article)
        self.assertNotIn("gate_request_id", article)
        self.assertNotIn("score", article)
        self.assertEqual(meta["gate_summary"]["ineligible"], 1)

    def test_valid_initial_zero_score_is_not_overwritten_by_strict_scale_retry(self):
        first = _article(1, title="First preserved article", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Second retry article", gate_passed=True, gate_request_id="gate-2")
        zero_breakdown = {key: 0 for key in BREAKDOWN_72}
        five_breakdown = {
            "guncellik": 1, "etkilesim_potansiyeli": 1, "benzersizlik": 1,
            "gundem_gucu": 1, "paylasilabilirlik": 1,
        }
        initial = json.dumps([
            _scorer_row(1, first["title"], 0, zero_breakdown, request_id="gate-1"),
            _scorer_row(2, second["title"], 5, five_breakdown, request_id="gate-2"),
        ])
        strict = json.dumps([_scorer_row(1, second["title"], 80, {
            "guncellik": 15, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
            "gundem_gucu": 20, "paylasilabilirlik": 10,
        }, request_id="gate-2")])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[initial, strict]) as ask, \
             mock.patch.object(scorer_engine.time, "sleep"):
            scored = scorer_engine.run_viral_scoring([first, second])

        self.assertEqual(first["base_ai_score"], 0)
        self.assertEqual(first["score"], 0)
        self.assertTrue(first["score_valid"])
        self.assertEqual(second["base_ai_score"], 80)
        self.assertTrue(second["score_valid"])
        self.assertEqual(len(scored), 2)
        self.assertEqual(ask.call_count, 2)
        strict_prompt = ask.call_args_list[1].kwargs["prompt"]
        self.assertIn("Second retry article", strict_prompt)
        self.assertNotIn("First preserved article", strict_prompt)
        self.assertIn('request_id: "gate-2"', strict_prompt)
        self.assertNotIn('request_id: "gate-1"', strict_prompt)

    def test_strict_scale_retry_rejects_another_articles_request_id(self):
        first = _article(1, title="Preserved zero article", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Retry identity article", gate_passed=True, gate_request_id="gate-2")
        zero_breakdown = {key: 0 for key in BREAKDOWN_72}
        five_breakdown = {
            "guncellik": 1, "etkilesim_potansiyeli": 1, "benzersizlik": 1,
            "gundem_gucu": 1, "paylasilabilirlik": 1,
        }
        initial = json.dumps([
            _scorer_row(1, first["title"], 0, zero_breakdown, request_id="gate-1"),
            _scorer_row(2, second["title"], 5, five_breakdown, request_id="gate-2"),
        ])
        wrong_id_retry = json.dumps([_scorer_row(
            1,
            second["title"],
            80,
            {
                "guncellik": 15, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
                "gundem_gucu": 20, "paylasilabilirlik": 10,
            },
            request_id="gate-1",
        )])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[initial, wrong_id_retry, wrong_id_retry]) as ask, \
             mock.patch.object(scorer_engine.time, "sleep"):
            scored = scorer_engine.run_viral_scoring([first, second])

        self.assertEqual(scored, [first])
        self.assertTrue(first["score_valid"])
        self.assertEqual(first["score"], 0)
        self.assertFalse(second["score_valid"])
        self.assertNotIn("score", second)
        self.assertEqual(ask.call_count, 3)
        strict_retry_prompt = ask.call_args_list[1].kwargs["prompt"]
        repair_prompt = ask.call_args_list[2].kwargs["prompt"]
        for prompt in (strict_retry_prompt, repair_prompt):
            self.assertIn('request_id: "gate-2"', prompt)
            self.assertNotIn('request_id: "gate-1"', prompt)

    def test_mixed_scale_strict_retry_keeps_only_full_scale_rows(self):
        first = _article(1, title="Full scale article", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Still ten scale article", gate_passed=True, gate_request_id="gate-2")
        ten_scale_breakdown = {
            "guncellik": 1, "etkilesim_potansiyeli": 1, "benzersizlik": 1,
            "gundem_gucu": 1, "paylasilabilirlik": 1,
        }
        full_scale_breakdown = {
            "guncellik": 15, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
            "gundem_gucu": 20, "paylasilabilirlik": 10,
        }
        initial = json.dumps([
            _scorer_row(1, first["title"], 8, ten_scale_breakdown, request_id="gate-1"),
            _scorer_row(2, second["title"], 7, ten_scale_breakdown, request_id="gate-2"),
        ])
        mixed_retry = json.dumps([
            _scorer_row(1, first["title"], 80, full_scale_breakdown, request_id="gate-1"),
            _scorer_row(2, second["title"], 7, ten_scale_breakdown, request_id="gate-2"),
        ])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[initial, mixed_retry]), \
             mock.patch.object(scorer_engine.time, "sleep"):
            scored = scorer_engine.run_viral_scoring([first, second])

        # 80 geçerli; 7 hâlâ 10 ölçeğinde olduğu için geçersiz sayılır.
        self.assertEqual(scored, [first])
        self.assertTrue(first["score_valid"])
        self.assertEqual(first["base_ai_score"], 80)
        self.assertFalse(second["score_valid"])
        self.assertNotIn("score", second)
        self.assertEqual(second["score_reason"], "ai_invalid_scale_10")

    def test_mixed_scale_retry_does_not_reject_zero_rows(self):
        first = _article(1, title="Zero retry article", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Full retry article", gate_passed=True, gate_request_id="gate-2")
        zero_breakdown = {key: 0 for key in BREAKDOWN_72}
        full_scale_breakdown = {
            "guncellik": 15, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
            "gundem_gucu": 20, "paylasilabilirlik": 10,
        }
        ten_scale_breakdown = {
            "guncellik": 1, "etkilesim_potansiyeli": 1, "benzersizlik": 1,
            "gundem_gucu": 1, "paylasilabilirlik": 1,
        }
        initial = json.dumps([
            _scorer_row(1, first["title"], 6, ten_scale_breakdown, request_id="gate-1"),
            _scorer_row(2, second["title"], 7, ten_scale_breakdown, request_id="gate-2"),
        ])
        mixed_retry = json.dumps([
            _scorer_row(1, first["title"], 0, zero_breakdown, request_id="gate-1"),
            _scorer_row(2, second["title"], 80, full_scale_breakdown, request_id="gate-2"),
        ])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[initial, mixed_retry]), \
             mock.patch.object(scorer_engine.time, "sleep"):
            scored = scorer_engine.run_viral_scoring([first, second])

        # 0 mevcut sözleşmede geçerlidir; karışık ölçek kuralı onu düşürmez.
        self.assertEqual(len(scored), 2)
        self.assertTrue(first["score_valid"])
        self.assertEqual(first["score"], 0)
        self.assertTrue(second["score_valid"])
        self.assertEqual(second["base_ai_score"], 80)

    def test_scorer_matching_requires_request_id_unique_integer_order_and_exact_title(self):
        articles = [
            _article(1, title="İlk  başlık", gate_request_id="gate-1"),
            _article(2, title="İkinci başlık", gate_request_id="gate-2"),
        ]
        rows = [
            {"request_id": "gate-1", "sira": 1, "baslik": "ilk başlık", "puan": 72},
            {"request_id": "gate-2", "sira": 2.0, "baslik": "İkinci başlık", "puan": 72},
        ]
        matched = scorer_engine._match_strict_scorer_results_to_articles(rows, articles)
        self.assertEqual([(row["request_id"], row["sira"], article["title"]) for row, article in matched], [
            ("gate-1", 1, "İlk  başlık"),
        ])

        for bad_identity_row in (
            {"sira": 1, "baslik": "İlk  başlık", "puan": 72},
            {"request_id": "wrong-id", "sira": 1, "baslik": "İlk  başlık", "puan": 72},
        ):
            with self.subTest(row=bad_identity_row):
                self.assertEqual(scorer_engine._match_strict_scorer_results_to_articles(
                    [bad_identity_row], articles
                ), [])

        swapped = [
            {"request_id": "gate-2", "sira": 1, "baslik": "İkinci başlık", "puan": 72},
            {"request_id": "gate-1", "sira": 2, "baslik": "İlk  başlık", "puan": 72},
        ]
        self.assertEqual(scorer_engine._match_strict_scorer_results_to_articles(swapped, articles), [])

        duplicate = [
            {"request_id": "gate-1", "sira": 1, "baslik": "İlk başlık", "puan": 72},
            {"request_id": "gate-1", "sira": 1, "baslik": "İlk  başlık", "puan": 73},
        ]
        self.assertEqual(scorer_engine._match_strict_scorer_results_to_articles(duplicate, articles), [])

        duplicate_articles = [
            _article(1, title="First duplicate identity", gate_request_id="shared-id"),
            _article(2, title="Second duplicate identity", gate_request_id="shared-id"),
        ]
        duplicate_article_rows = [
            {"request_id": "shared-id", "sira": 1, "baslik": "First duplicate identity"},
            {"request_id": "shared-id", "sira": 2, "baslik": "Second duplicate identity"},
        ]
        self.assertEqual(scorer_engine._match_strict_scorer_results_to_articles(
            duplicate_article_rows, duplicate_articles
        ), [])

    def test_primary_scorer_response_rejects_string_order_and_wrong_title(self):
        first = _article(1, title="First response article", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Second response article", gate_passed=True, gate_request_id="gate-2")
        third = _article(3, title="Third response article", gate_passed=True, gate_request_id="gate-3")
        response = json.dumps([
            _scorer_row(1, first["title"]),
            _scorer_row("2", second["title"]),
            _scorer_row(3, "A different and unrelated title"),
        ])
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(scorer_engine, "load_config", side_effect=_config))
            ask = stack.enter_context(mock.patch.object(scorer_engine, "ask_ai", return_value=response))
            stack.enter_context(mock.patch.object(scorer_engine.time, "sleep"))
            scored = scorer_engine.run_viral_scoring([first, second, third])

        self.assertEqual(scored, [first])
        self.assertTrue(first["score_valid"])
        for article in (second, third):
            self.assertFalse(article["score_valid"])
            self.assertNotIn("score", article)
        self.assertEqual(ask.call_count, 1)

    def test_primary_scorer_response_requires_request_id_even_with_matching_order_and_title(self):
        first = _article(1, title="Exact identity article", gate_passed=True, gate_request_id="gate-1")
        missing_id = _article(2, title="Missing identity article", gate_passed=True, gate_request_id="gate-2")
        wrong_id = _article(3, title="Wrong identity article", gate_passed=True, gate_request_id="gate-3")
        response = json.dumps([
            _scorer_row(1, first["title"], request_id="gate-1"),
            {"sira": 2, "baslik": missing_id["title"], "puan": 72,
             "gerekce": "missing request id", "detay": BREAKDOWN_72},
            _scorer_row(3, wrong_id["title"], request_id="another-article"),
        ])
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(scorer_engine, "load_config", side_effect=_config))
            ask = stack.enter_context(mock.patch.object(scorer_engine, "ask_ai", return_value=response))
            stack.enter_context(mock.patch.object(scorer_engine.time, "sleep"))
            scored = scorer_engine.run_viral_scoring([first, missing_id, wrong_id])

        self.assertEqual(scored, [first])
        self.assertTrue(first["score_valid"])
        for article in (missing_id, wrong_id):
            self.assertFalse(article["score_valid"])
            self.assertNotIn("score", article)
        self.assertEqual(ask.call_count, 1)
        prompt = ask.call_args.kwargs["prompt"]
        self.assertIn('1. request_id: "gate-1"', prompt)
        self.assertIn('2. request_id: "gate-2"', prompt)
        self.assertIn('3. request_id: "gate-3"', prompt)

    def test_repair_wrong_order_and_title_cannot_be_attached_to_another_article(self):
        first = _article(1, title="First repair article", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Second repair article", gate_passed=True, gate_request_id="gate-2")
        unmatched = json.dumps([{"sira": 99, "baslik": "unrelated", "puan": 80}])
        wrong_repair = json.dumps([_scorer_row(1, second["title"], 80, {
            "guncellik": 15, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
            "gundem_gucu": 20, "paylasilabilirlik": 10,
        })])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[unmatched, wrong_repair]) as ask, \
             mock.patch.object(scorer_engine.time, "sleep"):
            scored = scorer_engine.run_viral_scoring([first, second])
        self.assertEqual(scored, [])
        self.assertFalse(first["score_valid"])
        self.assertFalse(second["score_valid"])
        self.assertNotIn("score", first)
        self.assertNotIn("score", second)
        self.assertEqual(ask.call_count, 2)

    def test_repair_response_with_wrong_request_id_is_rejected_despite_matching_title(self):
        first = _article(1, title="Repair identity article", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Other identity article", gate_passed=True, gate_request_id="gate-2")
        wrong_identity = json.dumps([{
            "request_id": "unknown-id",
            "sira": 1,
            "baslik": first["title"],
            "puan": 72,
            "gerekce": "wrong identity",
            "detay": BREAKDOWN_72,
        }])
        repair_wrong_identity = json.dumps([_scorer_row(
            1,
            first["title"],
            80,
            {
                "guncellik": 15, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
                "gundem_gucu": 20, "paylasilabilirlik": 10,
            },
            request_id="gate-2",
        )])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[wrong_identity, repair_wrong_identity]) as ask, \
             mock.patch.object(scorer_engine.time, "sleep"):
            scored = scorer_engine.run_viral_scoring([first, second])

        self.assertEqual(scored, [])
        self.assertFalse(first["score_valid"])
        self.assertFalse(second["score_valid"])
        self.assertNotIn("score", first)
        self.assertNotIn("score", second)
        self.assertEqual(ask.call_count, 2)
        self.assertIn('request_id: "gate-1"', ask.call_args_list[1].kwargs["prompt"])
        self.assertIn('request_id: "gate-2"', ask.call_args_list[1].kwargs["prompt"])

    def test_partial_scorer_response_preserves_valid_row_without_fallback(self):
        first = _article(1, title="Valid row", gate_passed=True, gate_request_id="gate-1")
        second = _article(2, title="Invalid row", gate_passed=True, gate_request_id="gate-2")
        response = json.dumps([
            _scorer_row(1, first["title"]),
            _scorer_row(2, second["title"], 72, {
                "guncellik": 12, "etkilesim_potansiyeli": 14,
            }),
        ])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", return_value=response), \
             mock.patch.object(scorer_engine.time, "sleep"):
            scored = scorer_engine.run_viral_scoring([first, second])
        self.assertEqual(scored, [first])
        self.assertTrue(first["score_valid"])
        self.assertFalse(second["score_valid"])
        self.assertNotIn("score", second)

    def test_top_articles_cap_and_cooldown_exclude_selected_and_invalid_records(self):
        scored = []
        for index, score in enumerate((90, 80, 70, 60), start=1):
            item = _article(index, gate_passed=True, gate_request_id=f"g{index}", score_valid=True, score=score)
            item["score_breakdown"] = scorer_engine.validate_scorer_result({"puan": score})[1]
            item["base_ai_score"] = score
            scored.append(item)
        invalid = _article(9, gate_passed=False, score_valid=False, score=100)
        self.assertEqual(len(scorer_engine._valid_scored_articles(scored + [invalid])), 4)
        self.assertEqual(len(scored[:3]), 3)
        candidates = scorer_engine._build_cooldown_candidates(scored, scored[0])
        self.assertEqual(len(candidates), 3)
        self.assertNotIn(scored[0]["title"], [candidate["title"] for candidate in candidates])


    def test_single_json_fence_response_from_provider_is_accepted(self):
        article = _article(1)
        body = json.dumps([_gate_row(1)])
        fenced = f"```json\n{body}\n```"
        score_json = json.dumps([_scorer_row(1, article["title"], request_id="pr2-000001")])
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=[fenced, score_json]), \
             mock.patch.object(scorer_engine.time, "sleep"), \
             mock.patch.object(scorer_engine, "get_posted_news", return_value={"daily_counts": {}}):
            passed, summary = scorer_engine.run_automotive_gate([article])
        self.assertEqual(passed, [article])
        self.assertEqual(summary["eligible"], 1)
        self.assertEqual(summary["failed_batches"], 0)

    def test_all_insufficient_source_is_quality_skip_with_distinct_reason(self):
        articles = [
            _article(1, summary="kısa", text="kısa"),
            _article(2, summary="", text=""),
        ]
        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai") as ask:
            selected, meta = scorer_engine.filter_and_score(articles)

        self.assertIsNone(selected)
        self.assertTrue(meta["skipped"])
        self.assertFalse(meta.get("operational_error", False))
        self.assertIn("source evidence insufficient", meta["skip_reason"])
        self.assertEqual(meta["gate_summary"]["source_insufficient"], 2)
        self.assertEqual(meta["gate_summary"]["failed_batches"], 0)
        ask.assert_not_called()


class ScorerEngineGateErrorCodeTests(unittest.TestCase):
    """Gate hata kodları engine summary/log'una güvenli biçimde taşınır."""

    SECRET_NEWS = "Toyota announced gizli haber metni ile ilgili sızdırılmamalı bir ifade burada."

    def _run(self, response, article=None):
        article = article if article is not None else _article(1, summary=self.SECRET_NEWS, text=self.SECRET_NEWS)
        logs = []

        def capture(message, level="INFO"):
            logs.append((level, str(message)))

        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", return_value=response), \
             mock.patch.object(scorer_engine, "log", side_effect=capture), \
             mock.patch.object(scorer_engine.time, "sleep"):
            passed, summary = scorer_engine.run_automotive_gate([article])
            gate_logs = list(logs)
            selected, meta = scorer_engine.filter_and_score([dict(article)])
        return passed, summary, gate_logs, selected, meta, logs

    def test_known_row_codes_reach_summary_and_operational_reason_without_raw_text(self):
        # Kısa ama kaynaktan birebir alıntı -> evidence_quote_too_short.
        response = json.dumps([_gate_row(1, quote="Toyota announced")])
        passed, summary, logs, selected, meta, all_logs = self._run(response)

        self.assertEqual(passed, [])
        self.assertEqual(summary["row_error_batches"], 1)
        self.assertEqual(summary["error_reasons"], ["row_validation_error:evidence_quote_too_short"])
        self.assertIsNone(selected)
        self.assertTrue(meta["operational_error"])
        self.assertEqual(
            meta["operational_error_reason"],
            "automotive_gate_operational_error:row_validation_error:evidence_quote_too_short",
        )

        warnings = [message for level, message in logs if level == "WARNING" and "invalid rows" in message]
        self.assertEqual(len(warnings), 1)
        self.assertIn("row_validation_error:evidence_quote_too_short", warnings[0])

        # Ham haber metni/alıntı ne summary'de ne de log'da olmamalı.
        blob = json.dumps(summary, ensure_ascii=False) + json.dumps(meta, ensure_ascii=False, default=str)
        blob += "\n".join(message for _, message in all_logs)
        self.assertNotIn(self.SECRET_NEWS, blob)
        self.assertNotIn("gizli haber metni", blob)
        self.assertNotIn("Toyota announced", blob)

    def test_unknown_or_malformed_row_codes_are_sanitized_to_unknown(self):
        self.assertEqual(scorer_engine._safe_gate_error_code("evidence_quote_too_short"), "evidence_quote_too_short")
        for bad in (
            "Toyota gizli haber metni",
            "Has Upper",
            "with-dash",
            "x" * 80,
            "",
            None,
            42,
            ["evidence_basis_invalid"],
        ):
            with self.subTest(code=bad):
                self.assertEqual(scorer_engine._safe_gate_error_code(bad), "unknown")

    def test_allowlist_keeps_every_producer_code_and_maps_unknown_wellformed_codes(self):
        # Üretici tarafın tüm kodları allowlist'te aynen korunur.
        producer_codes = [
            "non_object_row", "unknown_request_id", "missing_row", "duplicate_request_id",
            "sira_mismatch", "invalid_decision", "unexpected_evidence",
        ] + [
            f"evidence_{code}" for code in (
                "basis_invalid", "quote_invalid", "quote_empty", "quote_not_verbatim",
                "quote_too_short", "basis_evidence_mismatch",
            )
        ]
        for code in producer_codes:
            with self.subTest(code=code):
                self.assertEqual(scorer_engine._safe_gate_error_code(code), code)

        # Biçimce geçerli ama tanımsız kodlar allowlist dışında kalır.
        for code in ("evidence_quote_maybe_new", "quote_too_short", "some_future_code", "toyota_only"):
            with self.subTest(code=code):
                self.assertEqual(scorer_engine._safe_gate_error_code(code), "unknown")

    def test_allowlist_rejects_text_like_values_and_non_strings(self):
        for value in (
            "Toyota announced the new model",
            "Yeni model araçlarında tanıtıldı",
            "evidence_quote_too_short\n",
            " missing_row",
            "MISSING_ROW",
            "",
            None,
            0,
            ["missing_row"],
            {"code": "missing_row"},
        ):
            with self.subTest(value=value):
                self.assertEqual(scorer_engine._safe_gate_error_code(value), "unknown")

    def test_engine_uses_sanitized_codes_when_validator_returns_unexpected_code(self):
        fake_validation = {
            "batch_valid": False,
            "top_level_error": None,
            "eligible": [],
            "ineligible": 0,
            "uncertain": 0,
            "rejected_rows": 1,
            "row_errors": 1,
            "row_error_codes": ["Toyota gizli haber metni", "evidence_quote_too_short"],
        }
        article = _article(1, summary=self.SECRET_NEWS, text=self.SECRET_NEWS)
        logs = []

        def capture(message, level="INFO"):
            logs.append((level, str(message)))

        with mock.patch.object(scorer_engine, "load_config", side_effect=_config), \
             mock.patch.object(scorer_engine, "ask_ai", return_value="[]"), \
             mock.patch.object(scorer_engine, "validate_gate_batch_response", return_value=fake_validation), \
             mock.patch.object(scorer_engine, "log", side_effect=capture), \
             mock.patch.object(scorer_engine.time, "sleep"):
            _, summary = scorer_engine.run_automotive_gate([article])

        self.assertEqual(
            summary["error_reasons"],
            ["row_validation_error:unknown", "row_validation_error:evidence_quote_too_short"],
        )
        blob = json.dumps(summary, ensure_ascii=False) + "\n".join(message for _, message in logs)
        self.assertNotIn("gizli haber metni", blob)
        self.assertNotIn("Toyota gizli", blob)


class ScorerStageStatusTests(unittest.TestCase):
    def setUp(self):
        self.fetch_stage = {"status": "done", "output": {"articles": [_article()]}}

    def test_operational_failure_is_score_error_not_quality_skip(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(agent_scorer, "get_stage", return_value=self.fetch_stage))
            set_stage = stack.enter_context(mock.patch.object(agent_scorer, "set_stage"))
            stack.enter_context(mock.patch.object(agent_scorer, "filter_and_score", return_value=(None, {
                "operational_error": True,
                "operational_error_reason": "automotive_gate_operational_error:invalid_json",
                "gate_summary": {"failed_batches": 1},
            })))
            self.assertFalse(agent_scorer.run())

        self.assertEqual(set_stage.call_args.args[:2], ("score", "error"))
        self.assertTrue(set_stage.call_args.kwargs["output"]["operational_error"])
        self.assertIn("automotive_gate_operational_error", set_stage.call_args.kwargs["error"])

    def test_valid_quality_rejection_keeps_skip_reason_without_operational_flag(self):
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(agent_scorer, "get_stage", return_value=self.fetch_stage))
            set_stage = stack.enter_context(mock.patch.object(agent_scorer, "set_stage"))
            stack.enter_context(mock.patch.object(agent_scorer, "_get_active_threshold", return_value=35))
            stack.enter_context(mock.patch.object(agent_scorer, "filter_and_score", return_value=(None, {
                "skipped": True,
                "skip_reason": "No article above threshold (automotive eligibility rejected all candidates)",
                "gate_summary": {"successful_batches": 1, "ineligible": 1},
            })))
            self.assertFalse(agent_scorer.run())

        self.assertEqual(set_stage.call_args.args[:2], ("score", "error"))
        output = set_stage.call_args.kwargs["output"]
        self.assertTrue(output["skipped"])
        self.assertNotIn("operational_error", output)
        self.assertIn("automotive eligibility rejected all candidates", output["skip_reason"])


if __name__ == "__main__":
    unittest.main()
