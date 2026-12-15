"""Publisher reads the scheduled collector's pool without re-fetching sources."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from agents import agent_fetcher, fetcher_x_html
from core import news_cache, orchestrator, shadow_metrics


class PublisherPoolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cache_path = str(root / "news_cache.json")
        self.metrics_path = str(root / "shadow_metrics.json")
        self.alert_path = str(root / "x_html_alerts.json")
        self.patches = [
            patch.object(news_cache, "CACHE_FILE", self.cache_path),
            patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path),
        ]
        for item in self.patches:
            item.start()
        self.now = datetime.now(timezone.utc)

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        fetcher_x_html._memory_alert_state.pop(self.alert_path, None)
        self.tmp.cleanup()

    def article(self, title="Otomobil fiyatı açıklandı", **fields):
        base = {
            "title": title,
            "url": "https://x.com/ornek/status/1876543210123456789",
            "source": "X Test",
            "source_name": "X Test",
            "published_at": self.now.isoformat(),
            "fetched_at": self.now.isoformat(),
            "text": "Uzun ve ayrıntılı haber metni.",
            "summary": "Özet metni.",
        }
        base.update(fields)
        return base

    def publisher_config(self, section):
        if section == "keywords":
            return {"include_keywords": ["otomobil"], "exclude_keywords": ["reklam"]}
        if section == "settings":
            return {"news": {"max_article_age_hours": 36, "shared_variant_cooldown_hours": 48}}
        return {}

    def test_publisher_reads_pool_and_maps_rich_record_without_source_requests_or_writes(self):
        rich = self.article(
            image_url="https://cdn.example/image.jpg",
            rss_image_url="https://cdn.example/rss.jpg",
            image_candidates=["https://cdn.example/image.jpg", "https://cdn.example/alt.jpg"],
            image_source="article",
            source_variants=[{"url": "https://nitter.example/ornek/status/1876543210123456789",
                             "title": "Otomobil fiyatı açıklandı", "source": "Nitter"}],
            status_id="1876543210123456789", x_account="ornek",
            x_account_info={"handle": "ornek", "verified": True},
            source_priority="high", trend_count=4, trend_bonus=12,
            topic_fingerprint="otomobil fiyatı", can_scrape_image=False,
        )
        news_cache.upsert_articles([rich])
        before = Path(self.cache_path).read_bytes()
        mapped = agent_fetcher._publisher_article_from_cache(news_cache.read_articles()[0])
        self.assertEqual(mapped["trend_count"], 4)
        self.assertEqual(mapped["trend_bonus"], 12)
        with patch.dict(os.environ, {"TEST_MODE": "true"}), \
             patch.object(agent_fetcher, "fetch_all_feeds", side_effect=AssertionError("source fetch called")), \
             patch.object(agent_fetcher, "load_config", side_effect=self.publisher_config):
            articles, health = agent_fetcher.fetch_and_filter_news()

        self.assertEqual(len(articles), 1)
        item = articles[0]
        for key, value in {
            "link": rich["url"], "published": rich["published_at"],
            "source": "X Test", "source_name": "X Test", "text": rich["text"],
            "summary": rich["summary"], "image_url": rich["image_url"],
            "rss_image_url": rich["rss_image_url"], "image_candidates": rich["image_candidates"],
            "image_source": "article", "source_variants": rich["source_variants"],
            "status_id": rich["status_id"], "x_account": "ornek",
            "x_account_info": rich["x_account_info"], "source_priority": "high",
            "topic_fingerprint": "otomobil fiyatı",
            "can_scrape_image": False,
        }.items():
            with self.subTest(field=key):
                self.assertEqual(item[key], value)
        self.assertEqual(Path(self.cache_path).read_bytes(), before)
        self.assertEqual(health["_metrics"]["found"], 1)

    def test_keyword_time_posted_shared_variant_duplicate_and_trend_pipeline_remains(self):
        records = [
            self.article("Otomobil model fiyatı Türkiye'de açıklandı", url="https://news.example/a"),
            self.article("Otomobil model fiyatı Türkiye'de açıklandı", url="https://news.example/b",
                         source="Other", source_name="Other"),
            self.article("Reklam otomobil kampanyası", url="https://news.example/ad"),
            self.article("Elektronik ürün haberi", url="https://news.example/keyword"),
            self.article("Otomobil model fiyatı Türkiye'de açıklandı", url="https://news.example/posted"),
            self.article("Otomobil model fiyatı Türkiye'de açıklandı", url="https://news.example/cooldown"),
        ]
        news_cache.upsert_articles(records)
        posted_check = lambda url, title, data, *args, **kwargs: url.endswith("/posted")
        cooldown_check = lambda url, title, data, hours: url.endswith("/cooldown")
        with patch.dict(os.environ, {"TEST_MODE": "false"}), \
             patch.object(agent_fetcher, "load_config", side_effect=self.publisher_config), \
             patch.object(agent_fetcher, "get_posted_news", return_value={"posts": [{"title": "prior post"}]}), \
             patch.object(agent_fetcher, "get_last_post_time", return_value=None), \
             patch.object(agent_fetcher, "get_last_check_time", return_value=self.now - timedelta(hours=2)), \
             patch.object(agent_fetcher, "is_already_posted", side_effect=posted_check) as posted, \
             patch.object(agent_fetcher, "is_shared_variant_in_cooldown", side_effect=cooldown_check) as cooldown, \
             patch.object(agent_fetcher, "fetch_all_feeds", side_effect=AssertionError("source fetch called")):
            result, health = agent_fetcher.fetch_and_filter_news()

        self.assertTrue(posted.called)
        self.assertTrue(cooldown.called)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["trend_count"], 1)
        self.assertEqual({v["url"] for v in result[0]["source_variants"]}, {"https://news.example/b"})
        metrics = health["_metrics"]
        self.assertEqual(metrics["after_keyword"], 4)
        self.assertEqual(metrics["after_time"], 4)
        self.assertEqual(metrics["after_posted"], 3)
        self.assertEqual(metrics["after_shared_variant_cooldown"], 2)
        self.assertEqual(metrics["after_duplicate"], 1)

    def test_x_status_id_replay_enriches_existing_item_not_second_record(self):
        short = self.article("Otomobil model duyurusu", text="Kısa", summary="Kısa",
                             url="https://x.com/ornek/status/1876543210123456789",
                             status_id="1876543210123456789", x_account="ornek")
        news_cache.upsert_articles([short])
        richer = self.article(
            "Otomobil model duyurusu", text="Uzun ve daha zengin tam gönderi metni ve ayrıntıları.",
            summary="Uzun ve daha zengin tam gönderi metni ve ayrıntıları.",
            url="https://nitter.example/ornek/status/1876543210123456789",
            status_id="1876543210123456789", x_account="ornek",
            image_url="https://cdn.example/photo.jpg", image_source="article",
            image_candidates=["https://cdn.example/photo.jpg"],
            source_name="Nitter fallback", source="Nitter fallback",
        )
        news_cache.upsert_articles([richer])
        items = news_cache.load_cache()["items"]
        self.assertEqual(len(items), 1)
        saved = next(iter(items.values()))
        self.assertIn("daha zengin", saved["text"])
        self.assertEqual(saved["image_url"], richer["image_url"])
        self.assertEqual(saved["status_id"], "1876543210123456789")
        self.assertEqual(saved["x_account"], "ornek")
        self.assertEqual(saved["source_variants"][0]["url"], richer["url"])

    def test_empty_corrupt_and_legacy_cache_reads_are_safe(self):
        self.assertEqual(agent_fetcher.fetch_and_filter_news()[0], [])
        self.assertFalse(Path(self.cache_path).exists())

        legacy = {"version": 1, "items": {"url:https://legacy.example/story": {
            "title": "Otomobil haberi", "url": "https://legacy.example/story",
            "source": "Legacy", "published_at": self.now.isoformat(),
            "text": "Eski metin", "fetched_at": self.now.isoformat(),
        }}}
        Path(self.cache_path).write_text(json.dumps(legacy), encoding="utf-8")
        before = Path(self.cache_path).read_bytes()
        with patch.dict(os.environ, {"TEST_MODE": "true"}), \
             patch.object(agent_fetcher, "load_config", side_effect=self.publisher_config):
            articles, _ = agent_fetcher.fetch_and_filter_news()
        self.assertEqual(articles[0]["link"], legacy["items"]["url:https://legacy.example/story"]["url"])
        self.assertEqual(articles[0]["summary"], "Eski metin")
        self.assertEqual(Path(self.cache_path).read_bytes(), before)

        Path(self.cache_path).write_text("{broken", encoding="utf-8")
        with patch.dict(os.environ, {"TEST_MODE": "true"}), \
             patch.object(agent_fetcher, "load_config", side_effect=self.publisher_config):
            self.assertEqual(agent_fetcher.fetch_and_filter_news()[0], [])
        self.assertEqual(Path(self.cache_path).read_text(encoding="utf-8"), "{broken")
        self.assertEqual(list(Path(self.tmp.name).glob("news_cache.json.corrupt.*")), [])

    def test_collector_health_reaches_publisher_telegram_alert_with_existing_dedup(self):
        health = {"X account": {"status": "error", "html": {
            "status": "structure_suspected", "detail": "missing_markers",
            "handle": "@ornek", "fallback": "nitter_success",
        }}}
        shadow_metrics.record_run({"status": "ok", "source_health": health})
        with patch.dict(os.environ, {"TEST_MODE": "true"}), \
             patch.object(agent_fetcher, "load_config", side_effect=self.publisher_config):
            _articles, publisher_health = agent_fetcher.fetch_and_filter_news()
        self.assertEqual(publisher_health["X account"]["html"]["detail"], "missing_markers")

        messages = []
        stage = {"output": {"source_health": publisher_health}}
        with patch.object(orchestrator, "get_stage", return_value=stage), \
             patch.object(fetcher_x_html, "_alert_state_path", return_value=self.alert_path), \
             patch.object(fetcher_x_html, "dispatch_structure_alerts",
                          wraps=fetcher_x_html.dispatch_structure_alerts) as dispatch, \
             patch("platforms.telegram.send_message", side_effect=lambda text: messages.append(text) or True):
            orchestrator._send_x_html_alerts()
            orchestrator._send_x_html_alerts()
        self.assertEqual(dispatch.call_count, 2)
        self.assertEqual(len(messages), 1)
        self.assertIn("X HTML yapı uyarısı", messages[0])


if __name__ == "__main__":
    unittest.main()
