"""PR-3 offline scoring regressions: C, F1, F2 and base/final invariants."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import unittest
from unittest import mock

from agents import agent_scorer, scorer_engine
from agents.scorer_helpers import validate_scorer_result


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone(timedelta(hours=3)))
LONG_SUMMARY = "Toyota announced a new model and its official price for buyers this week."


def _article(index, base, *, published="invalid", priority="medium", count=1, incoming=0,
             summary=LONG_SUMMARY, breakdown=None):
    if breakdown is None:
        breakdown = validate_scorer_result({"puan": base})[1]
    return {
        "title": f"PR-3 article {index}", "summary": summary, "link": f"https://example.invalid/{index}",
        "published": published, "source_priority": priority, "trend_count": count,
        "trend_bonus": incoming, "gate_passed": True, "gate_request_id": f"gate-{index}",
        "score_valid": True, "score_reason": "ai_scored", "base_ai_score": base,
        "score": base, "score_breakdown": breakdown,
    }


def _run_filter(articles, count=3):
    gate = {"failed_batches": 0, "row_error_batches": 0, "eligible": len(articles)}
    with mock.patch.object(scorer_engine, "run_automotive_gate", return_value=(articles, gate)), \
         mock.patch.object(scorer_engine, "run_viral_scoring", return_value=articles), \
         mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW), \
         mock.patch.object(scorer_engine, "get_posted_news", return_value={}), \
         mock.patch.object(scorer_engine, "get_today_post_count", return_value=count), \
         mock.patch("core.config_loader.load_config", return_value={}):
        return scorer_engine.filter_and_score(articles)


class FreshnessAndTrendTests(unittest.TestCase):
    def test_f1_boundaries_invalid_and_future_dates(self):
        cases = ((0, 4), (0.999, 4), (1, 4), (2.999, 4), (3, 4), (5.999, 4),
                 (6, 1), (11.999, 1), (12, -4), (13, -4))
        with mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW):
            for age, expected in cases:
                with self.subTest(age=age):
                    self.assertEqual(scorer_engine._calculate_freshness_bonus(
                        (NOW - timedelta(hours=age)).isoformat()), expected)
            for invalid in (None, "", "invalid", (NOW + timedelta(seconds=1)).isoformat()):
                with self.subTest(invalid=invalid):
                    self.assertEqual(scorer_engine._calculate_freshness_bonus(invalid), 0)

    def test_f1_nominal_cap_and_actual_component_cap(self):
        article = _article(1, 68, published=(NOW - timedelta(minutes=30)).isoformat(),
                           breakdown={"guncellik": 14, "etkilesim_potansiyeli": 13,
                                      "benzersizlik": 15, "gundem_gucu": 16, "paylasilabilirlik": 10})
        with mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW):
            scorer_engine.apply_freshness_bonus([article])
        self.assertEqual(article["freshness_bonus"], 4)
        self.assertEqual(article["freshness_bonus_applied"], 1)
        self.assertEqual(article["score_breakdown"]["guncellik"], 15)
        self.assertEqual(article["score"], 69)
        self.assertEqual(article["base_ai_score"], 68)

    def test_negative_freshness_lowers_final_and_reports_real_component_delta(self):
        for freshness_component, expected in ((8, -4), (2, -2), (0, 0)):
            with self.subTest(component=freshness_component):
                breakdown = {"guncellik": freshness_component, "etkilesim_potansiyeli": 10,
                             "benzersizlik": 10, "gundem_gucu": 10, "paylasilabilirlik": 10}
                article = _article(1, sum(breakdown.values()),
                                   published=(NOW - timedelta(hours=12)).isoformat(), breakdown=breakdown)
                with mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW):
                    scorer_engine.apply_freshness_bonus([article])
                self.assertEqual(article["freshness_bonus"], -4)
                self.assertEqual(article["freshness_bonus_applied"], expected)
                self.assertEqual(article["score"], article["base_ai_score"] + expected)

    def test_trend_mapping_priority_confidence_short_summary_and_raw_cap(self):
        self.assertEqual([scorer_engine._trend_count_bonus(n) for n in (0, 1, 2, 3, 4, 5, 6, 7)],
                         [0, 0, 3, 6, 8, 10, 12, 12])
        cases = (
            (60, 5, 0, "medium", LONG_SUMMARY, 11, 11),
            (19, 5, 0, "medium", LONG_SUMMARY, 11, 7),
            (20, 5, 0, "medium", LONG_SUMMARY, 11, 9),
            (54, 5, 0, "medium", LONG_SUMMARY, 11, 9),
            (55, 5, 0, "medium", LONG_SUMMARY, 11, 11),
            (60, 2, 15, "high", LONG_SUMMARY, 17, 17),
            (60, 4, 2, "high", LONG_SUMMARY, 10, 10),
            (60, 6, 18, "high", LONG_SUMMARY, 18, 18),
            (60, 1, 0, "medium", "short", 1, 0),
            (60, 1, 0, "unknown", LONG_SUMMARY, 0, 0),
        )
        for base, count, incoming, priority, summary, raw, effective in cases:
            with self.subTest(base=base, count=count, priority=priority, summary=summary):
                breakdown = {"guncellik": 0, "etkilesim_potansiyeli": 0,
                             "benzersizlik": 0, "gundem_gucu": 0, "paylasilabilirlik": 0}
                for key, maximum in (("guncellik", 15), ("etkilesim_potansiyeli", 20),
                                      ("benzersizlik", 25), ("paylasilabilirlik", 15)):
                    breakdown[key] = min(maximum, base - sum(breakdown.values()))
                article = _article(1, base, count=count, incoming=incoming, priority=priority,
                                   summary=summary, breakdown=breakdown)
                scorer_engine.apply_trend_bonus([article])
                self.assertEqual(article["trend_bonus_raw"], raw)
                self.assertEqual(article["trend_bonus"], effective)
                self.assertEqual(article["trend_bonus_applied"], effective)

    def test_trend_actual_is_agenda_increase_not_nominal(self):
        article = _article(1, 80, count=3, breakdown={
            "guncellik": 15, "etkilesim_potansiyeli": 20, "benzersizlik": 15,
            "gundem_gucu": 24, "paylasilabilirlik": 6,
        })
        scorer_engine.apply_trend_bonus([article])
        self.assertEqual(article["trend_bonus"], 7)
        self.assertEqual(article["trend_bonus_applied"], 1)
        self.assertEqual(article["score"], 81)
        self.assertEqual(article["base_ai_score"], 80)

    def test_repeated_bonuses_are_idempotent_with_component_headroom(self):
        for published, expected in (((NOW - timedelta(minutes=30)).isoformat(), 4),
                                    ((NOW - timedelta(hours=12)).isoformat(), -4)):
            with self.subTest(published=published):
                article = _article(1, 60, published=published, incoming=8, breakdown={
                    "guncellik": 10, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
                    "gundem_gucu": 0, "paylasilabilirlik": 15,
                })
                with mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW):
                    scorer_engine.apply_freshness_bonus([article])
                    scorer_engine.apply_freshness_bonus([article])
                scorer_engine.apply_trend_bonus([article])
                scorer_engine.apply_trend_bonus([article])
                self.assertEqual(article["freshness_bonus_applied"], expected)
                self.assertEqual(article["score_breakdown"]["guncellik"], 10 + expected)
                self.assertEqual(article["trend_bonus"], 9)
                self.assertEqual(article["trend_bonus_raw"], 9)
                self.assertEqual(article["trend_bonus_applied"], 9)
                self.assertEqual(article["score_breakdown"]["gundem_gucu"], 9)
                self.assertEqual(article["base_ai_score"], 60)
                self.assertEqual(article["score"], 60 + expected + 9)
                self.assertEqual(article["score"], sum(article["score_breakdown"].values()))

    def test_repeated_legacy_no_breakdown_bonuses_do_not_double_apply(self):
        article = _article(1, 60, published=(NOW - timedelta(minutes=30)).isoformat(), incoming=8)
        article.pop("score_breakdown")
        with mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW):
            scorer_engine.apply_freshness_bonus([article])
            scorer_engine.apply_freshness_bonus([article])
        scorer_engine.apply_trend_bonus([article])
        scorer_engine.apply_trend_bonus([article])
        self.assertIsNone(article["freshness_bonus_applied"])
        self.assertIsNone(article["trend_bonus_applied"])
        self.assertEqual(article["score"], 73)
        self.assertEqual(article["base_ai_score"], 60)

    def test_new_scoring_run_restores_incoming_trend_and_allows_explicit_update(self):
        article = _article(1, 60, published=(NOW - timedelta(minutes=30)).isoformat(), incoming=8,
                           breakdown={"guncellik": 10, "etkilesim_potansiyeli": 15, "benzersizlik": 20,
                                      "gundem_gucu": 0, "paylasilabilirlik": 15})
        def response():
            return json.dumps([{"request_id": article["gate_request_id"], "sira": 1, "baslik": article["title"],
                                 "puan": 60, "detay": {"guncellik": 10, "etkilesim_potansiyeli": 15,
                                                      "benzersizlik": 20, "gundem_gucu": 0, "paylasilabilirlik": 15}}])
        with mock.patch.object(scorer_engine, "load_config", return_value={"viral_scorer": "offline"}), \
             mock.patch.object(scorer_engine, "ask_ai", side_effect=lambda **kwargs: response()) as ask, \
             mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW), \
             mock.patch.object(scorer_engine.time, "sleep"):
            scorer_engine.run_viral_scoring([article])
            self.assertEqual(article["base_ai_score"], 60)
            scorer_engine.apply_freshness_bonus([article])
            scorer_engine.apply_trend_bonus([article])
            self.assertEqual(article["trend_bonus"], 9)
            scorer_engine.run_viral_scoring([article])
            self.assertEqual(article["trend_bonus"], 8)
            self.assertNotIn("freshness_bonus_applied", article)
            self.assertNotIn("trend_bonus_applied", article)
            scorer_engine.apply_freshness_bonus([article])
            scorer_engine.apply_trend_bonus([article])
            self.assertEqual(article["trend_bonus"], 9)
            self.assertEqual(article["score"], 73)
            article["trend_bonus"] = 12
            scorer_engine.run_viral_scoring([article])
            self.assertEqual(article["trend_bonus"], 12)
            scorer_engine.apply_freshness_bonus([article])
            scorer_engine.apply_trend_bonus([article])
            self.assertEqual(article["trend_bonus"], 13)
            self.assertEqual(article["score"], 77)
        self.assertEqual(ask.call_count, 3)


class F2Tests(unittest.TestCase):
    def test_strict_predicate_equality_and_fail_closed_values(self):
        self.assertTrue(scorer_engine._is_threshold_eligible({"score": 40, "base_ai_score": 39,
                                                               "trend_bonus_applied": 1}, 40))
        self.assertTrue(scorer_engine._is_threshold_eligible({"score": 35, "base_ai_score": 35,
                                                               "trend_bonus_applied": 0}, 35))
        self.assertFalse(scorer_engine._is_threshold_eligible({"score": 43, "base_ai_score": 38,
                                                                "trend_bonus_applied": 1}, 40))
        self.assertFalse(scorer_engine._is_threshold_eligible({"score": 39, "base_ai_score": 40,
                                                                "trend_bonus_applied": 0}, 40))
        for field, invalids in (("base_ai_score", (None, "39", True, -1, 101)),
                                ("trend_bonus_applied", (None, "1", True, -1, 19)),
                                ("score", (None, "40", True, -1, 101))):
            for invalid in invalids:
                with self.subTest(field=field, invalid=invalid):
                    row = {"score": 40, "base_ai_score": 39, "trend_bonus_applied": 1}
                    row[field] = invalid
                    self.assertFalse(scorer_engine._is_threshold_eligible(row, 40))
            row = {"score": 40, "base_ai_score": 39, "trend_bonus_applied": 1}
            row.pop(field)
            self.assertFalse(scorer_engine._is_threshold_eligible(row, 40))

    def test_next_eligible_selected_top3_and_cooldown_still_use_all_valid(self):
        first = _article(1, 38, published=(NOW - timedelta(minutes=30)).isoformat())
        second = _article(2, 39)
        third = _article(3, 35, published=(NOW - timedelta(hours=12)).isoformat())
        fourth = _article(4, 37)
        selected, meta = _run_filter([first, second, third, fourth])
        self.assertIs(selected, second)
        self.assertEqual(first["score"], 43)
        self.assertEqual(first["freshness_bonus_applied"], 4)
        self.assertEqual(first["trend_bonus_applied"], 1)
        self.assertEqual(second["score"], 40)
        self.assertEqual(third["score"], 32)
        self.assertEqual([row["title"] for row in meta["top_articles"]],
                         [first["title"], second["title"], fourth["title"]])
        self.assertEqual([row["title"] for row in meta["cooldown_candidates"]],
                         [first["title"], fourth["title"], third["title"]])
        self.assertTrue(all(a["score_valid"] for a in (first, second, third, fourth)))
        self.assertEqual(meta["scored_count"], 4)
        self.assertEqual(meta["f2_rejected_count"], 1)
        self.assertIsNone(meta["f2_skip_reason"])
        self.assertEqual(agent_scorer._build_success_output(selected, meta)["f2_rejected_count"], 1)
        self.assertTrue(meta["top_articles"][0]["f2_rejected"])
        self.assertFalse(meta["top_articles"][0]["f2_eligible"])
        self.assertFalse(meta["top_articles"][1]["f2_rejected"])
        self.assertTrue(meta["top_articles"][1]["f2_eligible"])
        self.assertTrue(meta["cooldown_candidates"][0]["f2_rejected"])
        for row, article in zip(meta["top_articles"], (first, second, fourth)):
            for field in ("base_ai_score", "freshness_bonus", "freshness_bonus_applied",
                          "trend_bonus", "trend_bonus_raw", "trend_bonus_applied"):
                self.assertEqual(row[field], article[field])
        for row, article in zip(meta["cooldown_candidates"], (first, fourth, third)):
            for field in ("base_ai_score", "freshness_bonus", "freshness_bonus_applied",
                          "trend_bonus", "trend_bonus_raw", "trend_bonus_applied"):
                self.assertEqual(row[field], article[field])

    def test_all_f2_blocked_is_soft_skip_with_top3_and_all_cooldown(self):
        first = _article(1, 38, published=(NOW - timedelta(minutes=30)).isoformat())
        second = _article(2, 35, published=(NOW - timedelta(minutes=30)).isoformat())
        selected, meta = _run_filter([first, second])
        self.assertIsNone(selected)
        self.assertTrue(meta["skipped"])
        self.assertEqual(meta["skip_reason"], "No article above threshold")
        self.assertNotIn("operational_error", meta)
        self.assertEqual(meta["top_score"], 43)
        self.assertEqual([row["score"] for row in meta["top_articles"]], [43, 40])
        self.assertEqual(len(meta["cooldown_candidates"]), 2)
        self.assertEqual(meta["f2_rejected_count"], 2)
        self.assertEqual(meta["f2_skip_reason"], "f2_rejected")
        with mock.patch.object(agent_scorer, "_get_active_threshold", return_value=40):
            output = agent_scorer._build_skip_output(meta)
        self.assertEqual(output["top_score"], 43)
        self.assertEqual(output["top_articles"], meta["top_articles"])
        self.assertEqual(output["f2_rejected_count"], 2)
        self.assertEqual(output["f2_skip_reason"], "f2_rejected")
        self.assertIsNone(output["base_ai_score"])
        self.assertIsNone(output["freshness_bonus_applied"])
        self.assertIsNone(output["trend_bonus_applied"])
        self.assertIsNone(output["trend_bonus_raw"])
        self.assertEqual(output["freshness_bonus"], 0)
        self.assertEqual(output["trend_bonus"], 0)

    def test_f2_logs_only_final_threshold_candidates_without_changing_scores(self):
        blocked = _article(1, 38, published=(NOW - timedelta(minutes=30)).isoformat())
        low = _article(2, 30)
        with mock.patch.object(scorer_engine, "log") as log:
            selected, meta = _run_filter([blocked, low])
        self.assertIsNone(selected)
        self.assertEqual(meta["f2_rejected_count"], 1)
        self.assertFalse(meta["top_articles"][1]["f2_rejected"])
        self.assertFalse(meta["top_articles"][1]["f2_eligible"])
        events = [json.loads(call.args[0].removeprefix("[SCORER] ")) for call in log.call_args_list
                  if call.args[0].startswith("[SCORER] {\"event\":\"f2_rejected\"")]
        self.assertEqual(events, [{"event": "f2_rejected", "request_id": "gate-1", "score": 43,
                                   "base_ai_score": 38, "trend_bonus_applied": 1, "threshold": 40}])
        self.assertTrue(blocked["score_valid"])
        self.assertEqual(blocked["score"], 43)
        self.assertEqual(blocked["score_reason"], "ai_scored")
        invalid = _article(3, 38, published=(NOW - timedelta(minutes=30)).isoformat())
        invalid["base_ai_score"] = object()
        with mock.patch.object(scorer_engine, "log") as log:
            selected, meta = _run_filter([invalid])
        self.assertIsNone(selected)
        self.assertEqual(meta["f2_rejected_count"], 1)
        event = next(json.loads(call.args[0].removeprefix("[SCORER] ")) for call in log.call_args_list
                     if call.args[0].startswith("[SCORER] {\"event\":\"f2_rejected\""))
        self.assertIsNone(event["base_ai_score"])

    def test_slow_threshold_equality_and_negative_final(self):
        for base, expected in ((34, False), (35, True)):
            with self.subTest(base=base):
                article = _article(1, base, published=(NOW - timedelta(minutes=30)).isoformat(),
                                   priority="low")
                selected, _ = _run_filter([article], count=2)
                self.assertEqual(selected is article, expected)
        article = _article(1, 40, published=(NOW - timedelta(hours=12)).isoformat(), priority="low")
        selected, meta = _run_filter([article], count=3)
        self.assertIsNone(selected)
        self.assertEqual(article["score"], 36)
        self.assertTrue(meta["skipped"])
        self.assertEqual(meta["f2_rejected_count"], 0)
        self.assertIsNone(meta["f2_skip_reason"])

    def test_nominal_trend_cannot_substitute_for_real_agenda_increase(self):
        article = _article(1, 39, published=(NOW - timedelta(minutes=30)).isoformat(), count=3,
                           breakdown={"guncellik": 5, "etkilesim_potansiyeli": 5,
                                      "benzersizlik": 3, "gundem_gucu": 25, "paylasilabilirlik": 1})
        selected, meta = _run_filter([article])
        self.assertIsNone(selected)
        self.assertEqual(article["trend_bonus"], 6)
        self.assertEqual(article["trend_bonus_applied"], 0)
        self.assertEqual(article["score"], 43)
        self.assertTrue(meta["skipped"])

    def test_unused_threshold_helper_uses_same_strict_predicate(self):
        blocked = _article(1, 38)
        blocked.update(score=43, trend_bonus_applied=1)
        passed = _article(2, 39)
        passed.update(score=40, trend_bonus_applied=1)
        with mock.patch.object(scorer_engine, "_get_active_threshold", return_value=40):
            self.assertEqual(scorer_engine.apply_thresholds([blocked, passed]), [passed])


class PorscheInvariantTests(unittest.TestCase):
    def test_prompt_example_and_validator_share_c_maxima(self):
        prompt = json.loads((Path(__file__).resolve().parents[1] / "config" / "prompts.json")
                            .read_text(encoding="utf-8"))["viral_scorer"]
        maxima = {"guncellik": 15, "etkilesim_potansiyeli": 20, "benzersizlik": 25,
                  "gundem_gucu": 25, "paylasilabilirlik": 15}
        for key, maximum in maxima.items():
            self.assertIn(f'"{key}": <0-{maximum} arası tam sayı>', prompt)
        self.assertIn("Tazelik ve trend bonuslarını kendin ekleme", prompt)
        example = re.search(r"=== DOĞRU ÖRNEK ===\n(\[.*?\])\n\n", prompt, re.S)
        self.assertIsNotNone(example)
        row = json.loads(example.group(1))[0]
        self.assertEqual(validate_scorer_result(row), (72, row["detay"]))

    def test_base_breakdown_final_and_bonus_invariant(self):
        article = _article(1, 68, published=(NOW - timedelta(hours=2)).isoformat(),
                           breakdown={"guncellik": 12, "etkilesim_potansiyeli": 14,
                                      "benzersizlik": 17, "gundem_gucu": 17, "paylasilabilirlik": 8})
        selected, _ = _run_filter([article])
        self.assertIs(selected, article)
        self.assertEqual(article["base_ai_score"], 68)
        self.assertEqual(article["freshness_bonus_applied"], 3)
        self.assertEqual(article["trend_bonus_applied"], 1)
        self.assertEqual(article["score"], 72)
        self.assertEqual(article["score"], sum(article["score_breakdown"].values()))
        self.assertEqual(article["score"], article["base_ai_score"] + article["freshness_bonus_applied"]
                         + article["trend_bonus_applied"])
        self.assertTrue(article["score_valid"])
        output = agent_scorer._build_success_output(article, {"threshold": 40})
        self.assertEqual(output["base_ai_score"], 68)
        self.assertEqual(output["score"], 72)
        self.assertEqual(output["freshness_bonus_applied"], 3)
        self.assertEqual(output["trend_bonus_applied"], 1)

    def test_pipeline_copy_strips_only_internal_trend_state_and_exposes_bonus_fields(self):
        article = _article(1, 68, published=(NOW - timedelta(hours=2)).isoformat(),
                           incoming=8, breakdown={"guncellik": 12, "etkilesim_potansiyeli": 14,
                                                  "benzersizlik": 17, "gundem_gucu": 17, "paylasilabilirlik": 8})
        article["_other_private"] = "preserved"
        with mock.patch.object(scorer_engine, "get_turkey_now", return_value=NOW):
            scorer_engine.apply_freshness_bonus([article])
        scorer_engine.apply_trend_bonus([article])
        state = article[scorer_engine._TREND_BONUS_INPUT_FIELD]
        self.assertEqual(state, {"incoming": 8, "effective": 9})
        output = agent_scorer._build_success_output(article, {"threshold": 40})
        self.assertIsNot(output["selected_article"], article)
        self.assertNotIn(scorer_engine._TREND_BONUS_INPUT_FIELD, output["selected_article"])
        self.assertIn(scorer_engine._TREND_BONUS_INPUT_FIELD, article)
        self.assertIs(article[scorer_engine._TREND_BONUS_INPUT_FIELD], state)
        self.assertEqual(output["selected_article"]["_other_private"], "preserved")
        for field in ("base_ai_score", "freshness_bonus", "freshness_bonus_applied", "trend_bonus",
                      "trend_bonus_raw", "trend_bonus_applied", "score_breakdown"):
            self.assertEqual(output[field], article[field])
            self.assertEqual(output["selected_article"][field], article[field])
        self.assertEqual(output["trend_bonus_raw"], 9)
        self.assertNotIn(scorer_engine._TREND_BONUS_INPUT_FIELD, json.dumps(output))

    def test_historical_a_final_breakdown_is_not_silently_converted_to_c(self):
        # Exported Porsche final breakdown; this is not an AI raw response.
        historical = {"guncellik": 20, "etkilesim_potansiyeli": 22, "benzersizlik": 17,
                      "gundem_gucu": 16, "paylasilabilirlik": 8}
        self.assertEqual(sum(historical.values()), 83)
        with self.assertRaisesRegex(ValueError, "invalid_breakdown_component"):
            validate_scorer_result({"puan": 68, "detay": historical})


if __name__ == "__main__":
    unittest.main()
