import json
import unittest
from pathlib import Path
from unittest.mock import patch

from agents import agent_fetcher, scorer_engine
from agents.scorer_helpers import (
    _ensure_article_id,
    _match_ai_results_to_articles,
    _validate_score_result,
)


class ScorerPr2Tests(unittest.TestCase):
    def setUp(self):
        self.article = {
            "title": "Epic Games Store ücretsiz oyun duyurdu",
            "summary": "Epic Games Store bu hafta ücretsiz oyun veriyor.",
            "link": "https://example.test/epic-free-game",
        }
        _ensure_article_id(self.article)

    def test_epic_games_promo_is_negative_gate_regression_and_never_scored(self):
        self.article["manual_priority"] = True
        response = [{
            "id": self.article["editorial_id"], "sira": 1,
            "decision": "ineligible", "reason": "Oyun mağazası duyurusu otomotiv dışı.",
            "evidence": "Epic Games Store bu hafta ücretsiz oyun veriyor.",
        }]
        with patch.object(scorer_engine, "load_config", return_value={"automotive_eligibility": "gate"}), \
             patch.object(scorer_engine, "ask_ai", return_value="response"), \
             patch.object(scorer_engine, "parse_ai_json", return_value=response), \
             patch.object(scorer_engine, "run_viral_scoring") as scoring:
            eligible, decisions = scorer_engine.evaluate_editorial_eligibility([self.article])
        self.assertEqual(eligible, [])
        self.assertEqual(decisions[0]["decision"], "ineligible")
        scoring.assert_not_called()

    def test_eligibility_requires_evidence_in_both_existing_fields(self):
        result = [{
            "id": self.article["editorial_id"], "sira": 1,
            "decision": "eligible", "reason": "Automotive", "evidence": "Tesla",
        }]
        with patch.object(scorer_engine, "load_config", return_value={"automotive_eligibility": "gate"}), \
             patch.object(scorer_engine, "ask_ai", return_value="response"), \
             patch.object(scorer_engine, "parse_ai_json", return_value=result):
            eligible, decisions = scorer_engine.evaluate_editorial_eligibility([self.article])
        self.assertEqual(eligible, [])
        self.assertEqual(decisions[0]["decision"], "uncertain")

    def test_missing_eligibility_result_fails_closed_after_bounded_retry(self):
        with patch.object(scorer_engine, "load_config", return_value={"automotive_eligibility": "gate"}), \
             patch.object(scorer_engine, "ask_ai", return_value="response") as ask, \
             patch.object(scorer_engine, "parse_ai_json", return_value=[]):
            eligible, decisions = scorer_engine.evaluate_editorial_eligibility([self.article])
        self.assertEqual(eligible, [])
        self.assertEqual(decisions[0]["decision"], "uncertain")
        self.assertEqual(ask.call_count, 2)

    def test_missing_or_duplicate_eligibility_result_fails_closed(self):
        duplicate = [{
            "id": self.article["editorial_id"], "sira": 1,
            "decision": "eligible", "reason": "ok", "evidence": "Epic Games Store",
        }] * 2
        with patch.object(scorer_engine, "load_config", return_value={"automotive_eligibility": "gate"}), \
             patch.object(scorer_engine, "ask_ai", return_value="response"), \
             patch.object(scorer_engine, "parse_ai_json", return_value=duplicate):
            eligible, decisions = scorer_engine.evaluate_editorial_eligibility([self.article])
        self.assertEqual(eligible, [])
        self.assertEqual(decisions[0]["decision"], "uncertain")
        self.assertEqual(decisions[0]["reason"], "eligibility_duplicate_id")

    def test_quality_score_requires_exact_id_and_valid_components(self):
        row = {
            "id": self.article["editorial_id"], "sira": 1,
            "baslik": self.article["title"], "puan": 90, "gerekce": "Yüksek değer.",
            "detay": {
                "okur_faydasi": 30, "haber_degeri": 25, "kanit_acikligi": 20,
                "yeni_bilgi": 10, "zaman_duyarliligi": 5,
            },
        }
        self.assertTrue(_validate_score_result(row, self.article)[0])
        low_but_valid = dict(row, puan=9, detay={
            "okur_faydasi": 3, "haber_degeri": 2, "kanit_acikligi": 2,
            "yeni_bilgi": 1, "zaman_duyarliligi": 1,
        })
        self.assertTrue(_validate_score_result(low_but_valid, self.article)[0])
        row["detay"]["haber_degeri"] = 26
        self.assertFalse(_validate_score_result(row, self.article)[0])

    def test_wrong_or_repeated_ai_ids_are_not_fuzzy_matched(self):
        wrong = {"id": "unrelated-id", "sira": 1, "baslik": self.article["title"]}
        self.assertEqual(_match_ai_results_to_articles([wrong], [self.article]), [])
        matching = {"id": self.article["editorial_id"], "sira": 1}
        self.assertEqual(_match_ai_results_to_articles([matching, matching], [self.article]), [])
        article = dict(self.article)
        unexpected = {"id": "unexpected-news-id", "sira": 2}
        self.assertEqual(_match_ai_results_to_articles([matching, unexpected], [article]), [])
        self.assertEqual(article["scoring_error"], "ai_unexpected_id")

    def test_invalid_score_has_no_fallback_or_bonus_path(self):
        broken = dict(self.article, score=99, base_ai_score=99)
        scorer_engine._mark_unscored(broken, "invalid")
        self.assertNotIn("score", broken)
        self.assertNotIn("base_ai_score", broken)
        self.assertEqual(scorer_engine.apply_freshness_bonus([broken])[0].get("freshness_bonus"), 0)

    def test_invalid_ai_score_cannot_be_published_with_default_or_bonus(self):
        article = {
            "title": "EV üreticisi yeni batarya yatırımını açıkladı",
            "summary": "Otomobil bataryası için yeni üretim hattı kurulacak.",
            "link": "https://example.test/ev-battery",
        }
        _ensure_article_id(article)
        eligibility = [{
            "id": article["editorial_id"], "sira": 1,
            "decision": "eligible", "reason": "Araç haberi.",
            "evidence": "Otomobil bataryası için yeni üretim hattı kurulacak.",
        }]
        invalid_score = [{
            "id": article["editorial_id"], "sira": 1,
            "baslik": article["title"], "puan": "48", "gerekce": "Bad type.",
            "detay": {"okur_faydasi": 20, "haber_degeri": 10, "kanit_acikligi": 10,
                      "yeni_bilgi": 5, "zaman_duyarliligi": 3},
        }]
        prompts = {
            "automotive_eligibility": "gate", "viral_scorer": "score",
            "thresholds": {"publish_score": 40, "slow_day_score": 30},
        }
        with patch.object(scorer_engine, "load_config", return_value=prompts), \
             patch.object(scorer_engine, "ask_ai", side_effect=["gate", "score1", "score2"]), \
             patch.object(scorer_engine, "parse_ai_json", side_effect=[eligibility, invalid_score, invalid_score]), \
             patch.object(scorer_engine, "get_posted_news", return_value={}), \
             patch.object(scorer_engine, "get_today_post_count", return_value=0):
            chosen, meta = scorer_engine.filter_and_score([article])
        self.assertIsNone(chosen)
        self.assertEqual(meta["decision_stage"], "scoring_validation")
        self.assertEqual(article["scoring_status"], "invalid")
        self.assertNotIn("score", article)
        self.assertNotIn("base_ai_score", article)

    def test_general_technology_and_non_automotive_entities_are_rejected(self):
        cases = [
            ("Nokia and BMW announced a new 5G network", "Telecom infrastructure update; no vehicle product or automotive deployment is described."),
            ("Starship launches another test flight", "Spaceflight test results."),
            ("Neuralink presents brain-computer interface update", "Medical technology announcement."),
            ("Epic Games Store offers a free game", "A free game is available this week."),
            ("Nvidia opens a new AI data center", "General technology investment."),
        ]
        for title, summary in cases:
            with self.subTest(title=title):
                article = {"title": title, "summary": summary, "link": "https://example.test/" + str(len(title))}
                _ensure_article_id(article)
                if title.startswith("Nokia"):
                    # Candidate recall may find an incidental automaker mention;
                    # only the semantic gate decides automotive eligibility.
                    self.assertEqual(agent_fetcher.apply_keyword_filter([article]), [article])
                answer = [{
                    "id": article["editorial_id"], "sira": 1, "decision": "ineligible",
                    "reason": "Ana konu otomotiv dışı.", "evidence": title,
                }]
                with patch.object(scorer_engine, "load_config", return_value={"automotive_eligibility": "gate"}), \
                     patch.object(scorer_engine, "ask_ai", return_value="response"), \
                     patch.object(scorer_engine, "parse_ai_json", return_value=answer):
                    eligible, decisions = scorer_engine.evaluate_editorial_eligibility([article])
                self.assertEqual(eligible, [])
                self.assertEqual(decisions[0]["decision"], "ineligible")

    def test_automotive_edge_cases_can_pass_only_with_title_summary_evidence(self):
        cases = [
            ("EV maker announces a new battery", "The vehicle battery will enter production in 2027."),
            ("Charging network expands", "The network adds 400 kW EV charging stations."),
            ("Automaker tests cabin AI", "The in-car assistant controls navigation and climate."),
            ("Tesla FSD update reaches Europe", "The update changes the car's assisted-driving features."),
            ("Formula E team reveals its new car", "The electric racing car will compete this season."),
            ("New vehicle safety rule approved", "The regulation applies to passenger cars from July."),
        ]
        for title, summary in cases:
            with self.subTest(title=title):
                article = {"title": title, "summary": summary, "link": "https://example.test/" + str(len(title))}
                _ensure_article_id(article)
                evidence = summary.split(".")[0]
                answer = [{
                    "id": article["editorial_id"], "sira": 1, "decision": "eligible",
                    "reason": "Başlık ve özet doğrudan otomotiv gelişmesini açıklıyor.", "evidence": evidence,
                }]
                with patch.object(scorer_engine, "load_config", return_value={"automotive_eligibility": "gate"}), \
                     patch.object(scorer_engine, "ask_ai", return_value="response"), \
                     patch.object(scorer_engine, "parse_ai_json", return_value=answer):
                    eligible, decisions = scorer_engine.evaluate_editorial_eligibility([article])
                self.assertEqual(len(eligible), 1)
                self.assertEqual(decisions[0]["decision"], "eligible")

    def test_uncertain_never_reaches_quality_scoring(self):
        answer = [{
            "id": self.article["editorial_id"], "sira": 1, "decision": "uncertain",
            "reason": "Araç bağlantısı kanıtlanmadı.", "evidence": "",
        }]
        with patch.object(scorer_engine, "load_config", return_value={"automotive_eligibility": "gate"}), \
             patch.object(scorer_engine, "ask_ai", return_value="response"), \
             patch.object(scorer_engine, "parse_ai_json", return_value=answer), \
             patch.object(scorer_engine, "run_viral_scoring") as scoring:
            chosen, _meta = scorer_engine.filter_and_score([self.article])
        self.assertIsNone(chosen)
        scoring.assert_not_called()

    def test_scoring_retries_once_without_changing_provider_stage(self):
        valid_row = {
            "id": self.article["editorial_id"], "sira": 1,
            "baslik": self.article["title"], "puan": 80, "gerekce": "Somut haber değeri.",
            "detay": {"okur_faydasi": 25, "haber_degeri": 20, "kanit_acikligi": 15,
                      "yeni_bilgi": 12, "zaman_duyarliligi": 8},
        }
        with patch.object(scorer_engine, "ask_ai", side_effect=["bad", "good"]) as call_ai, \
             patch.object(scorer_engine, "parse_ai_json", side_effect=[None, [valid_row]]):
            pairs, error = scorer_engine._score_batch_once([self.article], "prompt", 1)
        self.assertEqual(error, "")
        self.assertEqual(len(pairs), 1)
        self.assertEqual(call_ai.call_count, 2)
        self.assertEqual([call.kwargs["stage"] for call in call_ai.call_args_list], ["scoring", "scoring"])

    def test_active_threshold_uses_30_for_slow_day_and_40_normally(self):
        with patch.object(scorer_engine, "load_config", return_value={"thresholds": {"publish_score": 40, "slow_day_score": 30}}), \
             patch.object(scorer_engine, "get_posted_news", return_value={}), \
             patch.object(scorer_engine, "get_today_post_count", side_effect=[2, 3]):
            self.assertEqual(scorer_engine._get_active_threshold(), 30)
            self.assertEqual(scorer_engine._get_active_threshold(), 40)

    def test_trend_is_tiebreak_only_and_threshold_config_stays_30_40(self):
        articles = [
            {"score": 45, "trend_count": 1},
            {"score": 45, "trend_count": 5},
        ]
        ranked = scorer_engine.apply_trend_bonus(articles)
        self.assertEqual(ranked[0]["trend_count"], 5)
        self.assertEqual([item["score"] for item in ranked], [45, 45])
        self.assertEqual(json.loads(Path("config/scoring.json").read_text()), {
            "thresholds": {"publish_score": 40, "slow_day_score": 30}
        })

    def test_keyword_recall_contains_automotive_signals_but_gate_remains_separate(self):
        cfg = json.loads(Path("config/keywords.json").read_text())
        normalized = {word.casefold() for word in cfg["include_keywords"]}
        for term in ("batarya", "şarj", "otonom sürüş", "araç içi yapay zeka", "Formula E", "ralli", "FSD"):
            self.assertIn(term.casefold(), normalized)
        excluded = {word.casefold() for word in cfg["exclude_keywords"]}
        self.assertIn("gpu", excluded)
        for term in ("nvidia", "veri merkezi", "iş birliği", "işbirliği", "yapay zeka çipi"):
            self.assertNotIn(term, excluded)
        prompt = json.loads(Path("config/prompts.json").read_text())
        self.assertIn("oyun", prompt["automotive_eligibility"].casefold())
        self.assertIn("Viral etkileşim", prompt["viral_scorer"])


if __name__ == "__main__":
    unittest.main()
