"""Historical integrity checks for the frozen O1 baseline artifacts.

These tests deliberately do not call the current matcher. Current behavior is
covered by the targeted regression tests; the oracle remains a historical record.
"""
from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE_PATH = FIXTURE_DIR / "o1-shadow-matcher-baseline.json"
EXPECTED_PATH = FIXTURE_DIR / "o1-shadow-matcher-baseline-expected.json"
# Frozen integrity anchors: update only after an explicitly reviewed rebaseline.
FIXTURE_SHA256 = "23e3a3ca9ee3608e3bf09e477d5aa80ce13547ef0e4e6cd2025a79b6faae87cd"
EXPECTED_SHA256 = "aa191175e41f29ee612ed9c9404f43569a53a9fecd317f9144f69c5e6fa42de9"
SOURCE_RECORD_FIELDS = (
    "canonical_key", "title", "url", "source", "published_at", "fetched_at", "text"
)
EXPECTED_LABELS = {
    2: "AYNI KONU, FARKLI HABER",
    3: "AYNI KONU, FARKLI HABER",
    5: "AYNI KONU, FARKLI HABER",
    6: "AYNI KONU, FARKLI HABER",
    7: "AYNI KONU, FARKLI HABER",
    10: "AYNI KONU, FARKLI HABER",
    14: "FARKLI KAYNAKLARDA AYNI HABER",
    16: "FARKLI KAYNAKLARDA AYNI HABER",
    23: "FARKLI KAYNAKLARDA AYNI HABER",
    36: "FARKLI KAYNAKLARDA AYNI HABER",
    40: "FARKLI KAYNAKLARDA AYNI HABER",
    41: "FARKLI KAYNAKLARDA AYNI HABER",
    42: "FARKLI KAYNAKLARDA AYNI HABER",
    46: "FARKLI KAYNAKLARDA AYNI HABER",
}
# Historical total scores and classes, frozen separately from current matcher outputs.
HISTORICAL_RESULTS = {
    2: (0.636063, "medium"), 3: (0.556301, "medium"),
    5: (0.518134, "medium"), 6: (0.519750, "medium"),
    7: (0.509439, "medium"), 10: (0.466816, "medium"),
    14: (0.486779, "low"), 16: (0.438091, "low"),
    23: (0.323850, "low"), 36: (0.396771, "low"),
    40: (0.381293, "low"), 41: (0.498385, "low"),
    42: (0.378930, "low"), 46: (0.348028, "low"),
}


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture_and_oracle():
    if _file_sha256(FIXTURE_PATH) != FIXTURE_SHA256:
        raise AssertionError("Historical full-source fixture digest changed")
    if _file_sha256(EXPECTED_PATH) != EXPECTED_SHA256:
        raise AssertionError("Historical oracle digest changed")
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    oracle = json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))
    return fixture["cases"], oracle["cases"]


class TestShadowMatcherO1HistoricalBaseline(unittest.TestCase):
    """Protect historical inputs/labels/measurements without asserting live decisions."""

    def test_fixture_and_oracle_hashes_and_pair_inventory_are_frozen(self):
        fixture, oracle = _fixture_and_oracle()
        self.assertEqual({case["source_pair"] for case in fixture}, set(EXPECTED_LABELS))
        self.assertEqual({case["source_pair"] for case in oracle}, set(EXPECTED_LABELS))
        self.assertEqual(len(fixture), 14)
        self.assertEqual(len(oracle), 14)

    def test_full_source_record_fields_and_original_key_order_are_preserved(self):
        fixture, _ = _fixture_and_oracle()
        for case in fixture:
            with self.subTest(pair=case["source_pair"]):
                self.assertEqual(len(case["articles"]), 2)
                for article in case["articles"]:
                    self.assertEqual(tuple(article), SOURCE_RECORD_FIELDS)
                    self.assertTrue(article["url"])
                    self.assertTrue(article["title"])
                    self.assertTrue(article["text"])

    def test_pair_urls_remain_in_independent_review_ab_order(self):
        fixture, _ = _fixture_and_oracle()
        for case in fixture:
            with self.subTest(pair=case["source_pair"]):
                a, b = case["articles"]
                self.assertNotEqual(a["url"], b["url"])
                self.assertEqual(case["independent_label"], EXPECTED_LABELS[case["source_pair"]])

    def test_independent_label_map_is_unchanged_and_matches_oracle(self):
        fixture, oracle = _fixture_and_oracle()
        oracle_by_pair = {case["source_pair"]: case for case in oracle}
        for case in fixture:
            pair_id = case["source_pair"]
            with self.subTest(pair=pair_id):
                self.assertEqual(case["independent_label"], EXPECTED_LABELS[pair_id])
                self.assertEqual(oracle_by_pair[pair_id]["independent_label"], EXPECTED_LABELS[pair_id])

    def test_historical_oracle_has_complete_measurement_schema(self):
        _, oracle = _fixture_and_oracle()
        required = {
            "title_similarity", "content_similarity", "content_evidence_similarity",
            "content_informative", "score", "time_delta_hours", "conflicts",
            "confidence", "source_id_match", "auto_merge",
        }
        for case in oracle:
            with self.subTest(pair=case["source_pair"]):
                self.assertEqual(set(case["expected"]), required)
                self.assertIsInstance(case["expected"]["conflicts"], list)
                self.assertIsInstance(case["expected"]["content_informative"], bool)

    def test_historical_scores_and_classes_are_unchanged_for_all_fourteen(self):
        _, oracle = _fixture_and_oracle()
        for case in oracle:
            pair_id = case["source_pair"]
            with self.subTest(pair=pair_id):
                score, confidence = HISTORICAL_RESULTS[pair_id]
                self.assertEqual(case["expected"]["score"], score)
                self.assertEqual(case["expected"]["confidence"], confidence)
                self.assertFalse(case["expected"]["auto_merge"])
                self.assertFalse(case["expected"]["source_id_match"])

    def test_eight_historical_same_story_misses_remain_recorded_as_low(self):
        _, oracle = _fixture_and_oracle()
        missed = {14, 16, 23, 36, 40, 41, 42, 46}
        by_pair = {case["source_pair"]: case for case in oracle}
        self.assertEqual(set(EXPECTED_LABELS[p] for p in missed), {"FARKLI KAYNAKLARDA AYNI HABER"})
        for pair_id in missed:
            with self.subTest(pair=pair_id):
                self.assertEqual(by_pair[pair_id]["expected"]["confidence"], "low")

    def test_six_historical_false_mediums_remain_recorded_as_medium(self):
        _, oracle = _fixture_and_oracle()
        false_candidates = {2, 3, 5, 6, 7, 10}
        by_pair = {case["source_pair"]: case for case in oracle}
        self.assertEqual(set(EXPECTED_LABELS[p] for p in false_candidates), {"AYNI KONU, FARKLI HABER"})
        for pair_id in false_candidates:
            with self.subTest(pair=pair_id):
                self.assertEqual(by_pair[pair_id]["expected"]["confidence"], "medium")

    def test_historical_short_text_campaign_footer_and_measurements_are_preserved(self):
        fixture, oracle = _fixture_and_oracle()
        fixture_by_pair = {case["source_pair"]: case for case in fixture}
        oracle_by_pair = {case["source_pair"]: case for case in oracle}
        for pair_id in (14, 16, 23):
            with self.subTest(pair=pair_id):
                texts = [article["text"] for article in fixture_by_pair[pair_id]["articles"]]
                self.assertIn(46, [len(text) for text in texts])
                self.assertTrue(any("1.6 milyon TL" in text for text in texts))
        for pair_id in (3, 5, 6, 7):
            with self.subTest(pair=pair_id):
                case = fixture_by_pair[pair_id]
                self.assertEqual(case["articles"][0]["source"], case["articles"][1]["source"])
                self.assertTrue(all("yazısı ilk önce otomobilkolik üzerinde ortaya çıktı" in article["text"]
                                    for article in case["articles"]))
                self.assertEqual(oracle_by_pair[pair_id]["expected"]["confidence"], "medium")


if __name__ == "__main__":
    unittest.main()
