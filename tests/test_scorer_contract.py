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
    "guncellik": 12,
    "etkilesim_potansiyeli": 14,
    "benzersizlik": 18,
    "gundem_gucu": 20,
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
            "guncellik": 11,
            "etkilesim_potansiyeli": 14,
            "benzersizlik": 18,
            "gundem_gucu": 18,
            "paylasilabilirlik": 11,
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

        for invalid in (True, "12", 12.0, None, math.nan, math.inf, -1, 16, 21):
            with self.subTest(value=invalid):
                breakdown = dict(VALID_BREAKDOWN)
                breakdown["guncellik"] = invalid
                with self.assertRaises(ValueError):
                    validate_scorer_result({"puan": 72, "detay": breakdown})

        wrong_total = dict(VALID_BREAKDOWN)
        wrong_total["guncellik"] = 11
        with self.assertRaisesRegex(ValueError, "breakdown_total_mismatch"):
            validate_scorer_result({"puan": 72, "detay": wrong_total})

    def test_duplicate_turkish_normalized_component_keys_are_rejected(self):
        breakdown = dict(VALID_BREAKDOWN)
        breakdown["GÜNCELLİK"] = 12
        with self.assertRaisesRegex(ValueError, "duplicate_normalized_component"):
            validate_scorer_result({"puan": 72, "detay": breakdown})

    def test_turkish_i_variants_normalize_to_same_component(self):
        for raw in ("GÜNCELLİK", "Güncellik", "Guncellik", "GUNCELLİK"):
            self.assertEqual(_normalize_detail_key(raw), "guncellik")

    def test_historical_distribution_preserves_python_rounding_and_exact_total(self):
        self.assertEqual(sum(_extract_score_breakdown({"puan": 72}, 72).values()), 72)
        self.assertEqual(_extract_score_breakdown({"puan": 72}, 72), {
            "guncellik": 11,
            "etkilesim_potansiyeli": 14,
            "benzersizlik": 18,
            "gundem_gucu": 18,
            "paylasilabilirlik": 11,
        })
        fallback_97 = _extract_score_breakdown({"puan": 97}, 97)
        self.assertEqual(fallback_97, {
            "guncellik": 15,
            "etkilesim_potansiyeli": 19,
            "benzersizlik": 24,
            "gundem_gucu": 24,
            "paylasilabilirlik": 15,
        })
        self.assertEqual(sum(fallback_97.values()), 97)

    def test_all_fallback_bases_match_c_limits_and_exact_totals(self):
        maxima = {"guncellik": 15, "etkilesim_potansiyeli": 20, "benzersizlik": 25,
                  "gundem_gucu": 25, "paylasilabilirlik": 15}
        for base in range(101):
            with self.subTest(base=base):
                score, breakdown = validate_scorer_result({"puan": base})
                self.assertEqual(score, base)
                self.assertEqual(sum(breakdown.values()), base)
                self.assertEqual(set(breakdown), set(maxima))
                self.assertTrue(all(type(value) is int and 0 <= value <= maxima[key]
                                    for key, value in breakdown.items()))
        self.assertEqual(validate_scorer_result({"puan": 100, "detay": maxima}), (100, maxima))
        for key, maximum in maxima.items():
            with self.subTest(key=key):
                invalid = dict(maxima, **{key: maximum + 1})
                with self.assertRaisesRegex(ValueError, "invalid_breakdown_component"):
                    validate_scorer_result({"puan": 100, "detay": invalid})


if __name__ == "__main__":
    unittest.main()
