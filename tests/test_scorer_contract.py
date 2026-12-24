"""Strict offline scorer response contract tests."""
import math
import unittest

from agents.scorer_helpers import (
    _extract_score_breakdown,
    _normalize_detail_key,
    _normalize_ai_score,
    validate_scorer_result,
)


VALID_BREAKDOWN = {
    "guncellik": 18,
    "etkilesim_potansiyeli": 20,
    "benzersizlik": 14,
    "gundem_gucu": 12,
    "paylasilabilirlik": 8,
}


class StrictScoreTests(unittest.TestCase):
    def test_only_json_integer_inclusive_zero_to_100_is_valid(self):
        for invalid in (True, False, "72", 72.0, None, math.nan, math.inf, -1, 101):
            with self.subTest(value=invalid):
                with self.assertRaises(ValueError):
                    _normalize_ai_score({"puan": invalid})

        self.assertEqual(_normalize_ai_score({"puan": 0}), 0)
        self.assertEqual(_normalize_ai_score({"puan": 100}), 100)

    def test_score_alias_precedence_first_present_alias_is_authoritative(self):
        self.assertEqual(_normalize_ai_score({"puan": 72, "score": 91, "skor": 88}), 72)
        self.assertEqual(_normalize_ai_score({"score": 72, "skor": 88}), 72)
        with self.assertRaisesRegex(ValueError, "invalid_score"):
            _normalize_ai_score({"puan": None, "score": 72})
        with self.assertRaisesRegex(ValueError, "invalid_score"):
            _normalize_ai_score({"puan": "invalid", "skor": 72})
        with self.assertRaisesRegex(ValueError, "invalid_score"):
            _normalize_ai_score({})

    def test_missing_null_and_empty_breakdown_use_historical_distribution(self):
        expected = {
            "guncellik": 14,
            "etkilesim_potansiyeli": 18,
            "benzersizlik": 14,
            "gundem_gucu": 14,
            "paylasilabilirlik": 12,
        }
        for result in (
            {"puan": 72},
            {"puan": 72, "detay": None},
            {"puan": 72, "detay": {}},
        ):
            with self.subTest(result=result):
                self.assertEqual(validate_scorer_result(result), (72, expected))

    def test_first_nonempty_object_alias_is_authoritative(self):
        result = {"puan": 72, "detay": {}, "alt_skorlar": VALID_BREAKDOWN}
        self.assertEqual(validate_scorer_result(result), (72, VALID_BREAKDOWN))
        result = {"puan": 72, "detay": {"unknown": 1}, "alt_skorlar": VALID_BREAKDOWN}
        with self.assertRaisesRegex(ValueError, "unknown_breakdown_component"):
            validate_scorer_result(result)

    def test_nonempty_unknown_or_wrong_shape_breakdown_is_invalid(self):
        for detail in ({"unknown": 100}, [VALID_BREAKDOWN], "not an object"):
            with self.subTest(detail=detail):
                with self.assertRaises(ValueError):
                    validate_scorer_result({"puan": 72, "detay": detail})
        with self.assertRaisesRegex(ValueError, "invalid_breakdown_shape"):
            validate_scorer_result({"puan": 72, "detay": [], "alt_skorlar": VALID_BREAKDOWN})

    def test_complete_breakdown_requires_five_strict_integer_components_and_exact_total(self):
        self.assertEqual(validate_scorer_result({"puan": 72, "detay": VALID_BREAKDOWN}), (72, VALID_BREAKDOWN))
        partial = dict(VALID_BREAKDOWN)
        partial.pop("paylasilabilirlik")
        with self.assertRaisesRegex(ValueError, "partial_breakdown"):
            validate_scorer_result({"puan": 64, "detay": partial})

        for invalid in (True, "18", 18.0, None, math.nan, math.inf, -1, 21):
            with self.subTest(value=invalid):
                breakdown = dict(VALID_BREAKDOWN)
                breakdown["guncellik"] = invalid
                with self.assertRaises(ValueError):
                    validate_scorer_result({"puan": 72, "detay": breakdown})

        wrong_total = dict(VALID_BREAKDOWN)
        wrong_total["guncellik"] = 17
        with self.assertRaisesRegex(ValueError, "breakdown_total_mismatch"):
            validate_scorer_result({"puan": 72, "detay": wrong_total})

    def test_duplicate_turkish_normalized_component_keys_are_rejected(self):
        breakdown = dict(VALID_BREAKDOWN)
        breakdown["GÜNCELLİK"] = 18
        with self.assertRaisesRegex(ValueError, "duplicate_normalized_component"):
            validate_scorer_result({"puan": 72, "detay": breakdown})

    def test_turkish_i_variants_normalize_to_same_component(self):
        for raw in ("GÜNCELLİK", "Güncellik", "Guncellik", "GUNCELLİK"):
            self.assertEqual(_normalize_detail_key(raw), "guncellik")

    def test_historical_distribution_preserves_python_rounding_and_legacy_total(self):
        self.assertEqual(sum(_extract_score_breakdown({"puan": 72}, 72).values()), 72)
        self.assertEqual(_extract_score_breakdown({"puan": 72}, 72), {
            "guncellik": 14,
            "etkilesim_potansiyeli": 18,
            "benzersizlik": 14,
            "gundem_gucu": 14,
            "paylasilabilirlik": 12,
        })
        legacy_97 = _extract_score_breakdown({"puan": 97}, 97)
        self.assertEqual(legacy_97, {
            "guncellik": 19,
            "etkilesim_potansiyeli": 24,
            "benzersizlik": 19,
            "gundem_gucu": 19,
            "paylasilabilirlik": 15,
        })
        self.assertEqual(sum(legacy_97.values()), 96)


if __name__ == "__main__":
    unittest.main()
