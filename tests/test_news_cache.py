import fcntl
import glob
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

try:
    from netguard import no_network as _no_network, forbid_imports as _forbid_imports
except ModuleNotFoundError:  # `python -m unittest tests.test_x` (kokten) cagrisi
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from netguard import no_network as _no_network, forbid_imports as _forbid_imports

from core import news_cache, shadow_collector, shadow_metrics


class TestNewsCacheAndShadowCollector(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self.tmpdir.name, "news_cache.json")
        self.lock_path = os.path.join(self.tmpdir.name, ".calisiyor.lock")
        self.metrics_path = os.path.join(self.tmpdir.name, "shadow_metrics.json")
        self.p1 = patch.object(news_cache, "CACHE_FILE", self.cache_path)
        self.p2 = patch.object(shadow_collector, "LOCK_FILE", self.lock_path)
        self.p3 = patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path)
        self.p1.start()
        self.p2.start()
        self.p3.start()

    def tearDown(self):
        self.p1.stop()
        self.p2.stop()
        self.p3.stop()
        self.tmpdir.cleanup()

    def test_upsert_deduplicates_by_canonical_key_and_keeps_real_text(self):
        articles = [
            {
                "title": "Yeni Elektrikli Model",
                "url": "https://www.example.com/haber-1/",
                "source": "TestSource",
                "published_at": datetime.now(timezone.utc).isoformat(),
                "summary": "Gercek ozet metni.",
            },
            {
                "title": "Yeni Elektrikli Model (Tekrar)",
                "url": "https://example.com/haber-1",
                "source": "TestSource",
                "published_at": datetime.now(timezone.utc).isoformat(),
                "summary": "Farkli ozet.",
            },
        ]
        res = news_cache.upsert_articles(articles)
        self.assertEqual(res["added"], 1)
        self.assertEqual(res["skipped_duplicate"], 1)
        self.assertEqual(res["total_cached"], 1)

        loaded = news_cache.load_cache()
        item = next(iter(loaded["items"].values()))
        self.assertEqual(item["text"], "Gercek ozet metni.")

    def test_corrupt_cache_creates_unique_corrupt_backups(self):
        with open(self.cache_path, "w", encoding="utf-8") as f:
            f.write("{corrupt-1")
        news_cache.load_cache()

        with open(self.cache_path, "w", encoding="utf-8") as f:
            f.write("{corrupt-2")
        news_cache.load_cache()

        corrupt_files = glob.glob(f"{self.cache_path}.corrupt.*")
        self.assertEqual(len(corrupt_files), 2)

    def test_prune_36_hours_only_affects_cache(self):
        old_ts = (datetime.now(timezone.utc) - timedelta(hours=40)).isoformat()
        fresh_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        res = news_cache.upsert_articles([
            {"title": "Eski", "url": "https://ex.com/old", "source": "S", "published_at": old_ts, "text": "eski"},
            {"title": "Yeni", "url": "https://ex.com/new", "source": "S", "published_at": fresh_ts, "text": "yeni"},
        ])
        self.assertEqual(res["pruned"], 1)
        self.assertEqual(res["total_cached"], 1)

    def test_shadow_collector_skips_when_lock_busy(self):
        with open(self.lock_path, "a+", encoding="utf-8") as fd:
            fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                res = shadow_collector.run_shadow_collect(articles_provider=lambda: [{"title": "X", "url": "https://ex.com/x"}])
                self.assertTrue(res["skipped"])
                self.assertEqual(res["reason"], "lock_busy")
            finally:
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)

    def test_shadow_collector_has_no_publish_or_telegram_side_effects(self):
        # Modul onceden yuklenmis olsa bile shadow calisirken yasakli
        # modul import denemesini builtins.__import__ uzerinden dogrudan
        # yakala. Boylece keşif sirasi ne olursa olsun shadow canli/AI/
        # yayin tarafina sizamaz.
        with _no_network(), _forbid_imports():
            res = shadow_collector.run_shadow_collect(
                articles_provider=lambda: [
                    {"title": "Golge Haber", "url": "https://ex.com/golge", "source": "S", "text": "icerik"}
                ]
            )
        self.assertFalse(res["skipped"])
        self.assertEqual(res["added"], 1)


    def test_source_name_mapping_and_fallback(self):
        res = news_cache.upsert_articles([
            {
                "title": "Fetcher Semasi",
                "link": "https://www.electrek.co/2026/12/02/test",
                "source_name": "Electrek",
                "published": datetime.now(timezone.utc).isoformat(),
                "summary": "Ozet",
            },
            {
                "title": "Kaynak Adi Bos",
                "link": "https://insideevs.com/news/123",
                "source_name": "",
                "published": datetime.now(timezone.utc).isoformat(),
                "summary": "Ozet 2",
            },
            {
                "id": "only-id-1",
                "title": "URL ve Kaynak Yok",
                "summary": "Ozet 3",
            },
        ])
        self.assertEqual(res["added"], 3)
        items = news_cache.load_cache()["items"]
        self.assertEqual(items["url:https://electrek.co/2026/12/02/test"]["source"], "Electrek")
        self.assertEqual(items["url:https://insideevs.com/news/123"]["source"], "insideevs.com")
        self.assertEqual(items["id:only-id-1"]["source"], "unknown")

    def test_make_canonical_key_uses_feed_name_when_no_url_or_id(self):
        res = news_cache.upsert_articles([
            {"title": "Ayni Baslik", "feed_name": "FeedA", "summary": "bir"},
            {"title": "Ayni Baslik", "feed_name": "FeedB", "summary": "iki"},
        ])
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["total_cached"], 2)
        items = news_cache.load_cache()["items"]
        self.assertIn("ts:feeda:ayni baslik", items)
        self.assertIn("ts:feedb:ayni baslik", items)

    def test_default_fetch_articles_uses_fetch_all_feeds_and_redirects_nitter_write(self):
        import sys
        import types

        recorded_calls = []
        fake_fu = types.SimpleNamespace(
            _record_nitter_instance_result=lambda *a, **kw: recorded_calls.append((a, kw))
        )
        fake_af = types.SimpleNamespace(
            _record_nitter_instance_result=fake_fu._record_nitter_instance_result,
            fetch_all_feeds=lambda: (
                fake_fu._record_nitter_instance_result("nitter.net", True)
                or [{"title": "T", "url": "https://ex.com/t"}],
                {"ok": 1},
            ),
        )
        # `import agents.agent_fetcher as ...` önce paket uzerindeki
        # attribute'a bakar; discovery sirasinda gercek modul zaten
        # ice aktarildiysa yalnizca sys.modules taklidi yok sayilir ve
        # test gercek fetch'e dusebilir. Paket attribute'unu da
        # taklit ederek keşif sırasından bağımsız yapıyoruz.
        import agents as agents_pkg

        with _no_network(), \
                patch.object(agents_pkg, "agent_fetcher", fake_af, create=True), \
                patch.object(agents_pkg, "fetcher_utils", fake_fu, create=True), \
                patch.dict(sys.modules, {"agents.agent_fetcher": fake_af, "agents.fetcher_utils": fake_fu}):
            articles, source_health = shadow_collector._default_fetch_articles()

        self.assertEqual(len(articles), 1)
        # source_health artik atilmiyor: fetch_all_feeds'in kaynak saglik
        # ciktisi birebir tasinmali.
        self.assertEqual(source_health, {"ok": 1})
        # Normal modul fonksiyonu ARTIK yamalanmaz (taklit modul oldugu gibi
        # kalir); gercek fetcher'da kayit gölge backend'ine yonlendirilir
        # (bkz. tests/test_shadow_nitter_health.py).
        self.assertIsNotNone(fake_af._record_nitter_instance_result)


if __name__ == "__main__":
    unittest.main()
