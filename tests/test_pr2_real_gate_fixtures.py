"""Offline tests for provenance-backed PR-2 gate fixtures."""
import json
import unittest
from pathlib import Path
from unittest import mock

from agents import scorer_engine
from agents.scorer_helpers import GATE_BASES, prepare_gate_article, validate_gate_evidence


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "pr2_automotive_gate.real.json"


class RealSourceAutomotiveGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.cases = cls.fixture["cases"]

    def test_fixture_provenance_and_positive_basis_evidence(self):
        self.assertEqual(self.fixture["kind"], "real_source")
        self.assertEqual(len(self.cases), 2)
        self.assertEqual(
            {case["expected_decision"] for case in self.cases},
            {"eligible", "ineligible"},
        )

        for case in self.cases:
            with self.subTest(case=case["name"]):
                self.assertTrue(case["source_url"].startswith("https://"))
                self.assertTrue(case["original_title"])
                self.assertTrue(case["source_text"])
                self.assertTrue(case["evidence_section"])
                prepared = prepare_gate_article({
                    "title": case["original_title"],
                    "summary": case["source_text"],
                })
                self.assertEqual(prepared["title"], case["original_title"])
                self.assertEqual(prepared["source_text"], case["source_text"])

        positive = next(case for case in self.cases if case["expected_decision"] == "eligible")
        self.assertIn(positive["expected_basis"], GATE_BASES)
        self.assertTrue(validate_gate_evidence(
            positive["expected_basis"],
            positive["evidence_quote"],
            positive["source_text"],
        ))
        negative = next(case for case in self.cases if case["expected_decision"] == "ineligible")
        self.assertIsNone(negative["expected_basis"])
        self.assertIsNone(negative["evidence_quote"])

    def test_fixed_responses_validate_real_fixture_decisions_without_provider_calls(self):
        articles = []
        fixed_rows = []
        for index, case in enumerate(self.cases, start=1):
            articles.append({
                "title": case["original_title"],
                "summary": case["source_text"],
                "link": case["source_url"],
            })
            fixed_rows.append({
                "request_id": f"pr2-{index:06d}",
                "sira": index,
                "karar": case["expected_decision"],
                "basis": case["expected_basis"],
                "evidence_quote": case["evidence_quote"],
            })
        fixed_response = json.dumps(fixed_rows, ensure_ascii=False)

        def config(name):
            if name == "settings":
                return {"news": {"min_summary_length": 30}}
            if name == "prompts":
                return {"automotive_eligibility_gate": "Fixed-response fixture test"}
            return {}

        with mock.patch.object(scorer_engine, "load_config", side_effect=config), \
             mock.patch.object(scorer_engine, "ask_ai", return_value=fixed_response) as ask:
            passed, summary = scorer_engine.run_automotive_gate(articles)

        self.assertEqual(ask.call_count, 1)
        self.assertEqual(ask.call_args.kwargs["stage"], "scoring")
        self.assertEqual(summary["successful_batches"], 1)
        self.assertEqual(summary["failed_batches"], 0)
        self.assertEqual(summary["row_error_batches"], 0)
        self.assertEqual(summary["eligible"], 1)
        self.assertEqual(summary["ineligible"], 1)
        self.assertEqual(summary["uncertain"], 0)
        self.assertEqual(passed, [articles[0]])
        self.assertIs(articles[0]["gate_passed"], True)
        self.assertEqual(articles[0]["gate_request_id"], "pr2-000001")
        self.assertEqual(articles[0]["gate_basis"], self.cases[0]["expected_basis"])
        self.assertEqual(articles[0]["gate_evidence_quote"], self.cases[0]["evidence_quote"])
        self.assertNotIn("gate_passed", articles[1])
        prompt = ask.call_args.kwargs["prompt"]
        self.assertIn(self.cases[0]["source_text"], prompt)
        self.assertIn(self.cases[1]["source_text"], prompt)


if __name__ == "__main__":
    unittest.main()
