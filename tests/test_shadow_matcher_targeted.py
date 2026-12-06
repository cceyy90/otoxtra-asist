"""Targeted regressions for the conservative shared-price review signal."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from core import shadow_matcher as matcher

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURE_DIR / "o1-shadow-matcher-baseline.json"
ORACLE = FIXTURE_DIR / "o1-shadow-matcher-baseline-expected.json"


class TestShadowMatcherTargetedPriceEvidence(unittest.TestCase):
    @staticmethod
    def _baseline_results():
        cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
        return {
            case["source_pair"]: matcher.match_articles(case["articles"])["pairs"][0]
            for case in cases
        }

    @staticmethod
    def _article(source: str, title: str, text: str, published: str):
        return {
            "source_name": source,
            "title": title,
            "summary": text,
            "published_at": published,
        }

    def test_all_fourteen_real_pairs_keep_review_classes_after_symmetric_scoring(self):
        pairs = self._baseline_results()
        self.assertEqual(set(pairs), {2, 3, 5, 6, 7, 10, 14, 16, 23, 36, 40, 41, 42, 46})
        # Exact historical scores remain frozen in the oracle, but the symmetric
        # SequenceMatcher correction intentionally changes some live scores.
        historical_misses = {14, 16, 23, 36, 40, 41, 42, 46}
        historical_false_mediums = {2, 3, 5, 6, 7, 10}
        self.assertEqual({p for p in historical_misses if pairs[p]["confidence"] == "medium"},
                         {14, 16, 23, 40, 41, 42, 46})
        self.assertEqual(pairs[36]["confidence"], "low")
        for pair_id in historical_false_mediums:
            with self.subTest(pair=pair_id):
                self.assertEqual(pairs[pair_id]["confidence"], "medium")
                self.assertNotIn("shared_price_product_event", pairs[pair_id]["signals"])
        for pair_id in (14, 16, 23, 40, 41, 42, 46):
            with self.subTest(pair=pair_id):
                self.assertIn("shared_price_product_event", pairs[pair_id]["signals"])
                self.assertEqual(pairs[pair_id]["confidence"], "medium")
                self.assertFalse(pairs[pair_id]["auto_merge"])

    def test_price_parser_normalizes_common_turkish_amount_formats(self):
        examples = {
            "1.600.000 TL": 1_600_000,
            "1.6 milyon TL": 1_600_000,
            "1 milyon 600 bin TL": 1_600_000,
            "3,2 milyon TL": 3_200_000,
            "1.999.000 TL’den başlayan fiyatlarla": 1_999_000,
        }
        for text, expected in examples.items():
            with self.subTest(text=text):
                self.assertIn(expected, matcher._explicit_large_prices(text))

    def test_review_signal_requires_shared_product_price_event_and_close_dates(self):
        a = self._article("A", "Citroen Berlingo fiyat alfa beta gamma delta epsilon zeta eta theta", "Başlangıç fiyatı 1.600.000 TL.", "2026-12-01T10:00:00Z")
        matching = self._article("B", "Citroen Berlingo fiyat iota kappa lambda mu nu xi omicron pi", "Başlangıç fiyatı 1.6 milyon TL.", "2026-12-02T10:00:00Z")
        match = matcher.match_articles([a, matching])["pairs"][0]
        self.assertEqual(match["confidence"], matcher.CONFIDENCE_MEDIUM)
        self.assertIn("shared_price_product_event", match["signals"])
        self.assertFalse(match["auto_merge"])

        different_product = self._article("C", "Peugeot Rifter fiyatı açıklandı", "Başlangıç fiyatı 1.600.000 TL.", "2026-12-01T11:00:00Z")
        far_later = self._article("D", "Citroen Berlingo satışa sunuldu", "Başlangıç fiyatı 1.600.000 TL.", "2026-12-04T11:00:00Z")
        different_amount = self._article("E", "Citroen Berlingo fiyatı açıklandı", "Başlangıç fiyatı 1.900.000 TL.", "2026-12-01T11:00:00Z")
        for other in (different_product, far_later, different_amount):
            with self.subTest(title=other["title"]):
                pair = matcher.match_articles([a, other])["pairs"][0]
                self.assertNotIn("shared_price_product_event", pair["signals"])

    def test_shared_price_review_signal_never_auto_merges(self):
        a = self._article("A", "Dacia Striker fiyat alfa beta gamma delta epsilon zeta eta theta", "1.999.000 TL.", "2026-12-01T10:00:00Z")
        b = self._article("B", "Dacia Striker fiyat iota kappa lambda mu nu xi omicron pi", "Fiyat 1.999.000 TL.", "2026-12-01T12:00:00Z")
        pair = matcher.match_articles([a, b])["pairs"][0]
        self.assertIn("shared_price_product_event", pair["signals"])
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_MEDIUM)
        self.assertFalse(pair["auto_merge"])


if __name__ == "__main__":
    unittest.main()
