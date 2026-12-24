"""Shared 40/30 threshold policy and sanitizer boundary tests."""
import unittest
from unittest import mock

from agents import agent_publisher, scorer_engine
from core import config_loader, helpers
from core.scoring_policy import threshold_for_post_count


class ScoringPolicyTests(unittest.TestCase):
    def test_missing_empty_partial_and_invalid_config_defaults(self):
        cases = (
            None,
            {},
            {"thresholds": {}},
            {"thresholds": {"publish_score": 40}},
            {"thresholds": {"slow_day_score": 30}},
            {"thresholds": {"publish_score": "invalid", "slow_day_score": 30}},
            {"thresholds": {"publish_score": 40, "slow_day_score": float("nan")}},
        )
        for config in cases:
            with self.subTest(config=config):
                self.assertEqual(config_loader._sanitize_scoring(config), {
                    "thresholds": {"publish_score": 40, "slow_day_score": 30}
                })
                self.assertEqual(threshold_for_post_count(0, config), 30)
                self.assertEqual(threshold_for_post_count(3, config), 40)

    def test_slow_day_cannot_exceed_publish_threshold(self):
        config = {"thresholds": {"publish_score": 40, "slow_day_score": 50}}
        self.assertEqual(config_loader._sanitize_scoring(config), {
            "thresholds": {"publish_score": 40, "slow_day_score": 40}
        })
        self.assertEqual(threshold_for_post_count(2, config), 40)
        self.assertEqual(threshold_for_post_count(3, config), 40)

    def test_daily_count_boundaries_are_zero_to_two_then_three_plus(self):
        config = {"thresholds": {"publish_score": 40, "slow_day_score": 30}}
        self.assertEqual([threshold_for_post_count(n, config) for n in (0, 1, 2, 3, 4)], [30, 30, 30, 40, 40])

    def test_invalid_or_unavailable_daily_count_uses_full_threshold(self):
        config = {"thresholds": {"publish_score": 40, "slow_day_score": 30}}
        for count in (None, "0", True, 2.5, -1):
            with self.subTest(count=count):
                self.assertEqual(threshold_for_post_count(count, config), 40)
        with (mock.patch.object(config_loader, "load_config", return_value=config),
              mock.patch.object(agent_publisher, "get_today_post_count", return_value=None),
              mock.patch.object(agent_publisher, "get_posted_news", return_value={}),
              mock.patch.object(scorer_engine, "get_today_post_count", return_value=None),
              mock.patch.object(scorer_engine, "get_posted_news", return_value={})):
            self.assertEqual(agent_publisher._get_publish_threshold(), 40)
            self.assertEqual(scorer_engine._get_active_threshold(), 40)

    def test_missing_today_key_is_zero_posts_and_uses_slow_day_threshold(self):
        # Günlük sayaç sözlüğü geçerli ama bugünün anahtarı yoksa henüz paylaşım
        # yapılmamıştır: sayı 0 kabul edilir ve ilk paylaşım slow-day eşiğini
        # (varsayılan 30) kullanır.
        config = {"thresholds": {"publish_score": 40, "slow_day_score": 30}}
        today = "2026-12-21"
        with mock.patch.object(helpers, "get_today_str", return_value=today), \
             mock.patch.object(config_loader, "load_config", return_value=config):
            self.assertEqual(helpers.get_today_post_count({"daily_counts": {}}, default=None), 0)
            self.assertEqual(helpers.get_today_post_count({"daily_counts": {}}, default=0), 0)
            self.assertEqual(helpers.get_today_post_count({"daily_counts": {today: 0}}, default=None), 0)

            # Geçerli sözlük + bugünün anahtarı yok = henüz paylaşım yok (0).
            # Alanın hiç olmaması ("{}") bu duruma dahil DEĞİLDİR; bkz.
            # test_missing_daily_counts_key_is_unreadable_not_zero.
            for posted_data in ({"daily_counts": {}}, {"daily_counts": {"2026-01-04": 7}}):
                with self.subTest(posted_data=posted_data), \
                     mock.patch.object(scorer_engine, "get_posted_news", return_value=posted_data), \
                     mock.patch.object(agent_publisher, "get_posted_news", return_value=posted_data):
                    self.assertEqual(scorer_engine._get_active_threshold(), 30)
                    self.assertEqual(agent_publisher._get_publish_threshold(), 30)

    def test_unreadable_or_corrupt_daily_count_keeps_publish_score_fallback(self):
        config = {"thresholds": {"publish_score": 40, "slow_day_score": 30}}
        today = "2026-12-21"
        with mock.patch.object(helpers, "get_today_str", return_value=today), \
             mock.patch.object(config_loader, "load_config", return_value=config):
            self.assertIsNone(helpers.get_today_post_count({"daily_counts": None}, default=None))

            for posted_data in (
                {},                       # alan hiç yok: okunamadı
                {"posts": [], "stats": {}},  # alan hiç yok: okunamadı
                {"daily_counts": None},
                {"daily_counts": [1, 2]},
                {"daily_counts": {today: "0"}},
                {"daily_counts": {today: True}},
                {"daily_counts": {today: -1}},
                {"daily_counts": {today: 2.5}},
            ):
                with self.subTest(posted_data=posted_data), \
                     mock.patch.object(scorer_engine, "get_posted_news", return_value=posted_data), \
                     mock.patch.object(agent_publisher, "get_posted_news", return_value=posted_data):
                    self.assertEqual(scorer_engine._get_active_threshold(), 40)
                    self.assertEqual(agent_publisher._get_publish_threshold(), 40)

    def test_missing_daily_counts_key_is_unreadable_not_zero(self):
        """Alan yoksa veri okunamaz sayılır ve fallback değeri kullanılır.

        "Henüz paylaşım yok" (geçerli sözlükte bugünün anahtarı yok) ile
        "sayaç okunamadı" ayrı tutulmalıdır; aksi halde bozuk veri sessizce
        slow-day eşiğine (30) düşer.
        """
        config = {"thresholds": {"publish_score": 40, "slow_day_score": 30}}
        today = "2026-12-21"
        with mock.patch.object(helpers, "get_today_str", return_value=today), \
             mock.patch.object(config_loader, "load_config", return_value=config):
            self.assertIsNone(helpers.get_today_post_count({}, default=None))
            self.assertEqual(helpers.get_today_post_count({}, default=0), 0)
            self.assertIsNone(helpers.get_today_post_count({"posts": [], "stats": {}}, default=None))
            # Geçerli sözlük ve bugünün anahtarı yok -> 0 (slow-day)
            self.assertEqual(helpers.get_today_post_count({"daily_counts": {}}, default=None), 0)

            for posted_data in ({}, {"posts": []}):
                with self.subTest(posted_data=posted_data), \
                     mock.patch.object(scorer_engine, "get_posted_news", return_value=posted_data), \
                     mock.patch.object(agent_publisher, "get_posted_news", return_value=posted_data):
                    self.assertEqual(scorer_engine._get_active_threshold(), 40)
                    self.assertEqual(agent_publisher._get_publish_threshold(), 40)

            for posted_data in ({"daily_counts": {}}, {"daily_counts": {"2026-01-04": 2}}):
                with self.subTest(posted_data=posted_data), \
                     mock.patch.object(scorer_engine, "get_posted_news", return_value=posted_data), \
                     mock.patch.object(agent_publisher, "get_posted_news", return_value=posted_data):
                    self.assertEqual(scorer_engine._get_active_threshold(), 30)
                    self.assertEqual(agent_publisher._get_publish_threshold(), 30)

    def test_get_posted_news_preserves_daily_counts_distinction(self):
        """get_posted_news() eksik/bozuk/geçerli-boş ayrımını ortadan kaldırmamalı."""
        import json
        import pathlib
        import tempfile

        today = "2026-12-21"
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(helpers, "get_project_root", return_value=tmp), \
             mock.patch.object(helpers, "get_today_str", return_value=today):
            yol = pathlib.Path(tmp, "data", "posted_news.json")
            yol.parent.mkdir(parents=True, exist_ok=True)

            def yaz(veri):
                yol.write_text(json.dumps(veri), encoding="utf-8")

            # 1) İlk kurulum: geçerli boş sözlük -> 0 (davranış korunur)
            yaz({"posts": [], "daily_counts": {}, "stats": {}})
            self.assertEqual(helpers.get_today_post_count(helpers.get_posted_news(), default=None), 0)
            # 2) Alan eksik -> okunamadı (fallback None)
            yaz({"posts": [], "stats": {}})
            self.assertIsNone(helpers.get_today_post_count(helpers.get_posted_news(), default=None))
            # 3) Alan bozuk -> okunamadı (fallback None)
            yaz({"posts": [], "daily_counts": [1, 2], "stats": {}})
            self.assertIsNone(helpers.get_today_post_count(helpers.get_posted_news(), default=None))
            # 4) Geçerli sözlük, bugünün anahtarı yok -> 0
            yaz({"posts": [], "daily_counts": {"2026-01-04": 7}, "stats": {}})
            self.assertEqual(helpers.get_today_post_count(helpers.get_posted_news(), default=None), 0)
            # 5) Kayıt sırasında eksik/bozuk alan "geçerli boş" haline getirilmez
            yaz({"posts": [], "stats": {}})
            helpers.save_posted_news(helpers.get_posted_news())
            self.assertIsNone(helpers.get_today_post_count(helpers.get_posted_news(), default=None),
                              "kayıt, okunamayan sayacı geçerli boş sözlüğe çevirmemeli")
            # 6) Geçerli sözlük kayıtta korunur
            yaz({"posts": [], "daily_counts": {today: 2}, "stats": {}})
            helpers.save_posted_news(helpers.get_posted_news())
            self.assertEqual(helpers.get_today_post_count(helpers.get_posted_news(), default=None), 2)

    def test_missing_today_key_respects_custom_thresholds(self):
        config = {"thresholds": {"publish_score": 57, "slow_day_score": 36}}
        with mock.patch.object(config_loader, "load_config", return_value=config), \
             mock.patch.object(scorer_engine, "get_posted_news", return_value={"daily_counts": {}}), \
             mock.patch.object(agent_publisher, "get_posted_news", return_value={"daily_counts": {}}):
            self.assertEqual(scorer_engine._get_active_threshold(), 36)
            self.assertEqual(agent_publisher._get_publish_threshold(), 36)

    def test_both_threshold_callers_use_configured_publish_score_when_count_read_fails(self):
        config = {"thresholds": {"publish_score": 57, "slow_day_score": 36}}
        with mock.patch.object(config_loader, "load_config", return_value=config), \
             mock.patch.object(agent_publisher, "get_posted_news", side_effect=OSError("read failed")), \
             mock.patch.object(scorer_engine, "get_posted_news", side_effect=OSError("read failed")):
            self.assertEqual(agent_publisher._get_publish_threshold(), 57)
            self.assertEqual(scorer_engine._get_active_threshold(), 57)

    def test_scorer_and_publisher_use_same_resolved_default_and_custom_thresholds(self):
        policies = (
            ({"thresholds": {"publish_score": 40, "slow_day_score": 30}},
             ((0, 30), (1, 30), (2, 30), (3, 40), (4, 40))),
            ({"thresholds": {"publish_score": 67, "slow_day_score": 38}},
             ((0, 38), (1, 38), (2, 38), (3, 67), (4, 67))),
        )
        for config, cases in policies:
            with mock.patch.object(config_loader, "load_config", return_value=config):
                for count, expected in cases:
                    with self.subTest(config=config, count=count), \
                         mock.patch.object(scorer_engine, "get_today_post_count", return_value=count), \
                         mock.patch.object(scorer_engine, "get_posted_news", return_value={}), \
                         mock.patch.object(agent_publisher, "get_today_post_count", return_value=count), \
                         mock.patch.object(agent_publisher, "get_posted_news", return_value={}):
                        self.assertEqual(scorer_engine._get_active_threshold(), expected)
                        self.assertEqual(agent_publisher._get_publish_threshold(), expected)


if __name__ == "__main__":
    unittest.main()
