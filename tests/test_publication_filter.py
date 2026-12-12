"""Yayın filtresi ile shadow önbelleğinin ayrımı için çevrimdışı regresyonlar."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from agents import agent_fetcher
from core import news_cache, shadow_collector, shadow_metrics


def article(title, summary=""):
    return {"title": title, "summary": summary, "link": "https://example.com/test"}


class TestPublicationKeywordFilter(unittest.TestCase):
    def passes(self, title, summary=""):
        item = article(title, summary)
        return bool(agent_fetcher.apply_keyword_filter([item]))

    def test_reply_prefixes_are_rejected_in_title_or_summary(self):
        for title, summary in [
            ("R to @ornek Kia fiyatını açıkladı", ""),
            ("  r TO @Test_123: Fiat fiyatını açıkladı", ""),
            ("In reply to @ornek: otomobil haberi", ""),
            ("Kia otomobil haberi", "R to @ornek araç fiyatı"),
        ]:
            with self.subTest(title=title, summary=summary):
                self.assertFalse(self.passes(title, summary))

    def test_mentions_and_ordinary_quotations_are_not_reply_prefixes(self):
        for title in [
            "Kia fiyatını @ornek duyurdu",
            "Fiat yöneticisi: 'Yeni otomobil fiyatı açıklandı'",
            "Kia fiyatı hakkında R to @ornek ifadesi tartışıldı",
            "R to otomobil fiyatları açıklandı",
        ]:
            with self.subTest(title=title):
                self.assertTrue(self.passes(title))

    def test_insurance_ads_with_explicit_calls_to_action_are_rejected(self):
        for title, summary in [
            ("Araç sigortası için hemen teklif alın", ""),
            ("KASKO fırsatı", "Aracınız için fiyat teklifi al"),
            ("SİGORTA kampanyası", "Otomobil poliçesi için hemen başvurun"),
            ("Araç sigortası", "Hemen satın alın"),
            ("Kasko için araç fiyatları", "Detaylar için tıklayın"),
            ("Fiat otomobil kampanyası", "Sponsorlu reklam içeriği"),
        ]:
            with self.subTest(title=title, summary=summary):
                self.assertFalse(self.passes(title, summary))

    def test_insurance_and_car_campaign_news_are_not_banned(self):
        for title, summary in [
            ("Araç sigortası primleri bu yıl arttı", ""),
            ("Kasko fiyatlarında artış otomobil sahiplerini etkiliyor", ""),
            ("Kia araç fiyatları ve kampanyası açıklandı", ""),
            ("Fiat otomobil kampanya programı açıklandı", ""),
            ("Fiat otomobil kampanyası", "Araç fiyat programı duyuruldu"),
            ("Kia otomobil kampanyası", "Markanın teklifleri açıklandı"),
        ]:
            with self.subTest(title=title, summary=summary):
                self.assertTrue(self.passes(title, summary))

    def test_short_exclusions_match_whole_tokens_not_inside_words(self):
        for keyword in ("RAM", "GPU", "CPU", "RTX", "RX"):
            for title, summary in [(f"Otomobil {keyword} performansı", ""),
                                   ("Otomobil haberi", f"Donanım: {keyword}'in kapasitesi")]:
                with self.subTest(title=title, summary=summary):
                    self.assertFalse(self.passes(title, summary))
        for title in ("Fiat programı açıklandı", "Kia program güncellemesi"):
            with self.subTest(title=title):
                self.assertTrue(self.passes(title))
        # Diğer dışlama köklerinin ekleri önceki gibi eşleşmeye devam eder.
        self.assertFalse(self.passes("Kia kazasında araç hasar gördü"))

    def test_reply_and_ad_rules_do_not_depend_on_keyword_configuration(self):
        with patch.object(agent_fetcher, "load_config", return_value={}):
            self.assertFalse(self.passes("R to @ornek Kia"))
            self.assertFalse(self.passes("Sigorta için teklif al"))
            self.assertTrue(self.passes("Kia kampanya programı"))


class TestShadowPublicationSeparation(unittest.TestCase):
    def test_same_fetched_records_are_cached_unfiltered_and_publication_is_filtered(self):
        now = datetime.now(timezone.utc).isoformat()
        records = [
            {"title": "R to @ornek Kia fiyatını açıkladı", "summary": "Yanıt metni",
             "link": "https://example.com/reply", "source_name": "S", "published": now},
            {"title": "Araç sigortası için teklif alın", "summary": "Sigorta reklam metni",
             "link": "https://example.com/ad", "source_name": "S", "published": now},
            {"title": "Fiat otomobil kampanya programı açıklandı", "summary": "Fiyat haberi",
             "link": "https://example.com/news", "source_name": "S", "published": now},
        ]
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(news_cache, "CACHE_FILE", str(Path(tmp) / "cache.json")), \
             patch.object(shadow_collector, "LOCK_FILE", str(Path(tmp) / "lock")), \
             patch.object(shadow_metrics, "METRICS_FILE", str(Path(tmp) / "shadow_metrics.json")), \
             patch.object(agent_fetcher, "fetch_all_feeds", return_value=(records, {})) as fetch, \
             patch.object(agent_fetcher, "_is_test_mode", return_value=True):
            result = shadow_collector.run_shadow_collect()
            self.assertEqual(result["added"], 3)
            cached = news_cache.load_cache()["items"]
            self.assertEqual({item["title"] for item in cached.values()}, {a["title"] for a in records})
            self.assertEqual(cached["url:https://example.com/ad"]["text"], "Sigorta reklam metni")
            published_candidates, health = agent_fetcher.fetch_and_filter_news()
            # One call belongs to the scheduled collector; publisher consumes
            # the resulting cache and must not fetch the sources a second time.
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(health["_metrics"]["after_keyword"], 1)
            self.assertEqual([a["title"] for a in published_candidates], [records[2]["title"]])


if __name__ == "__main__":
    unittest.main()
