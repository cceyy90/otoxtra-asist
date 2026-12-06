import unittest
from unittest.mock import patch

from core import shadow_matcher as matcher


class TestShadowMatcher(unittest.TestCase):
    def pair_result(self, result, source_a, source_b):
        source_by_id = {
            observation_id: article.get("source_name")
            for cluster in result["clusters"]
            for observation_id, article in zip(cluster["observation_ids"], cluster["observations"])
        }
        for pair in result["pairs"]:
            if {source_by_id[pair["left_id"]], source_by_id[pair["right_id"]]} == {source_a, source_b}:
                return pair
        self.fail(f"Pair not found: {source_a}, {source_b}")

    @staticmethod
    def article(source, title, url="", text="", published="2026-12-01T10:00:00Z", **extra):
        item = {
            "source_name": source,
            "title": title,
            "url": url,
            "summary": text,
            "published_at": published,
        }
        item.update(extra)
        return item

    def test_different_urls_and_rewritten_headlines_match_on_content_and_time(self):
        shared_text = (
            "Tesla Model Y için Türkiye satış fiyatı açıklandı. Modelin yeni fiyatı "
            "ve donanım bilgileri duyuruldu."
        )
        result = matcher.match_articles([
            self.article("RSS-A", "Tesla Model Y Türkiye fiyatı açıklandı", "https://news-a.example/y-fiyat", shared_text),
            self.article("RSS-B", "Türkiye'de Tesla Model Y fiyatı belli oldu", "https://news-b.example/otomobil/model-y", shared_text,
                         "2026-12-01T14:00:00+03:00"),
        ])
        pair = self.pair_result(result, "RSS-A", "RSS-B")
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertTrue(pair["auto_merge"])
        merged = [cluster for cluster in result["clusters"] if cluster["auto_merged"]]
        self.assertEqual(len(merged), 1)
        self.assertEqual({article["source_name"] for article in merged[0]["observations"]}, {"RSS-A", "RSS-B"})

    def test_same_nitter_tweet_from_different_instances_is_strong_identity(self):
        articles = [
            self.article("Nitter-1", "İlk başlık", "https://nitter.kareem.one/account/status/1880000123",
                         "The same original post describes the battery range and charging update."),
            self.article("Nitter-2", "A differently rendered post heading", "https://nitter.meowing.monster/account/status/1880000123",
                         "The same original post describes the battery range and charging update.",
                         "2025-01-01T00:00:00Z"),
        ]
        result = matcher.match_articles(articles)
        pair = self.pair_result(result, "Nitter-1", "Nitter-2")
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertIn("tweet:1880000123", pair["signals"])
        self.assertTrue(pair["auto_merge"])

    def test_tweet_ids_require_explicitly_supported_hosts(self):
        accepted = {
            "https://x.com/user/status/12345": "12345",
            "https://twitter.com/user/status/12345": "12345",
            "https://nitter.kareem.one/user/status/12345": "12345",
            "https://x.n0g.xyz/user/status/12345": "12345",
        }
        for url, expected in accepted.items():
            with self.subTest(url=url):
                self.assertEqual(matcher.nitter_tweet_id(url), expected)

        rejected = [
            "/user/status/12345",
            "user/status/12345",
            "https://news.example/user/status/12345",
            "https://nitter.unknown.example/user/status/12345",
            "https://x.com.evil.example/user/status/12345",
            "ftp://x.com/user/status/12345",
            "https://x.com:99999/user/status/12345",
        ]
        for url in rejected:
            with self.subTest(url=url):
                self.assertEqual(matcher.nitter_tweet_id(url), "")

        # An ordinary article path cannot create the shared strong identity
        # that previously forced unrelated observations into one cluster.
        result = matcher.match_articles([
            self.article("RSS", "First unrelated story", "https://news.example/author/status/12345", "alpha"),
            self.article("X", "Second unrelated story", "https://x.com/author/status/12345", "beta"),
        ])
        self.assertNotEqual(self.pair_result(result, "RSS", "X")["confidence"], matcher.CONFIDENCE_HIGH)

    def test_tracking_url_variants_are_strong_but_meaningful_query_is_preserved(self):
        a = "https://www.example.com/story/42/?utm_source=rss&fbclid=abc#top"
        b = "https://example.com/story/42/"
        self.assertEqual(matcher.canonicalize_url(a), matcher.canonicalize_url(b))
        self.assertNotEqual(
            matcher.canonicalize_url("https://example.com/story?id=1"),
            matcher.canonicalize_url("https://example.com/story?id=2"),
        )
        self.assertNotEqual(
            matcher.canonicalize_url("https://example.com/story?source=one"),
            matcher.canonicalize_url("https://example.com/story?source=two"),
        )
        self.assertNotEqual(
            matcher.canonicalize_url("https://example.com/story?ref=one"),
            matcher.canonicalize_url("https://example.com/story?ref=two"),
        )
        self.assertNotEqual(
            matcher.canonicalize_url("http://example.com/story"),
            matcher.canonicalize_url("https://example.com/story"),
        )
        self.assertEqual(
            matcher.canonicalize_url("http://example.com:80/story"),
            matcher.canonicalize_url("http://example.com/story"),
        )
        self.assertEqual(
            matcher.canonicalize_url("https://example.com:443/story"),
            matcher.canonicalize_url("https://example.com/story"),
        )
        self.assertNotEqual(
            matcher.canonicalize_url("https://example.com:80/story"),
            matcher.canonicalize_url("https://example.com/story"),
        )
        self.assertEqual(matcher.canonicalize_url("https://example.com:99999/story"), "")
        result = matcher.match_articles([
            self.article("A", "Bir", a),
            self.article("B", "Başka", b),
        ])
        self.assertFalse(result["pairs"][0]["auto_merge"])

        shared_summary = (
            "Tesla Model Y'nin Türkiye fiyat listesi, teslimat takvimi ve donanım seçenekleri açıklandı."
        )
        corroborated = matcher.match_articles([
            self.article("A", "Tesla Model Y Türkiye fiyatı açıklandı", a, shared_summary),
            self.article("B", "Türkiye'de Model Y fiyatı ve donanım seçenekleri belli oldu", b, shared_summary),
        ])
        self.assertTrue(corroborated["pairs"][0]["auto_merge"])

    def test_same_model_different_story_event_is_not_auto_merged(self):
        result = matcher.match_articles([
            self.article("Fiyat RSS", "Tesla Model Y Türkiye fiyatı açıklandı", "https://one.example/a",
                         "Türkiye satış fiyatı açıklandı ve liste güncellendi."),
            self.article("Satış RSS", "Tesla Model Y satışları rekor kırdı", "https://two.example/b",
                         "Model Y satış adedi pazarda rekor seviyeye ulaştı."),
        ])
        pair = self.pair_result(result, "Fiyat RSS", "Satış RSS")
        self.assertIn("different_event_family", pair["conflicts"])
        self.assertFalse(pair["auto_merge"])
        self.assertEqual(sum(c["auto_merged"] for c in result["clusters"]), 0)

    def test_model_y_price_and_color_news_with_generic_summary_are_not_merged(self):
        generic_summary = (
            "Türkiye için yeni bilgiler paylaşıldı. Modelin özellikleri ve detayları duyuruldu."
        )
        result = matcher.match_articles([
            self.article("Price RSS", "Tesla Model Y Türkiye fiyatı açıklandı",
                         "https://price.example/model-y", generic_summary),
            self.article("Color RSS", "Tesla Model Y Türkiye renk seçenekleri açıklandı",
                         "https://color.example/model-y", generic_summary,
                         "2026-12-01T11:00:00Z"),
        ])
        pair = self.pair_result(result, "Price RSS", "Color RSS")
        self.assertEqual(pair["content_similarity"], 1.0)
        self.assertFalse(pair["content_informative"])
        self.assertIn("different_event_family", pair["conflicts"])
        self.assertNotEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertFalse(pair["auto_merge"])

    def test_generic_content_similarity_alone_is_not_high_confidence(self):
        generic_summary = "Yeni bilgiler ve detaylar paylaşıldı. Model hakkında açıklama yapıldı."
        result = matcher.match_articles([
            self.article("A", "Togg T10F fiyatı açıklandı", "https://a.example/t10f", generic_summary),
            self.article("B", "Togg T10F menzil bilgisi güncellendi", "https://b.example/t10f", generic_summary,
                         "2026-12-01T11:00:00Z"),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertEqual(pair["content_similarity"], 1.0)
        self.assertFalse(pair["content_informative"])
        self.assertFalse(pair["auto_merge"])

    def test_same_source_id_with_different_urls_is_only_auxiliary_evidence(self):
        result = matcher.match_articles([
            self.article("Shared Feed", "Tesla Model Y price list announced", "https://feed.example/a",
                         "Tesla Model Y prices and dealer delivery schedule were reported.", id="reused-guid"),
            self.article("Shared Feed", "Peugeot Rifter production suspended", "https://feed.example/b",
                         "Peugeot Rifter factory output was suspended after a component issue.", id="reused-guid",
                         published="2026-12-01T11:00:00Z"),
        ])
        pair = self.pair_result(result, "Shared Feed", "Shared Feed")
        self.assertTrue(pair["source_id_match"])
        self.assertNotIn("shared_identity", pair["signals"])
        self.assertNotEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertFalse(pair["auto_merge"])

    def test_shared_url_does_not_override_explicit_product_conflict(self):
        shared_url = "https://publisher.example/updated-car-story"
        result = matcher.match_articles([
            self.article("A", "Citroen Berlingo fiyatı güncellendi", shared_url,
                         "Berlingo fiyat listesi ve donanım seçenekleri yenilendi."),
            self.article("B", "Peugeot Rifter fiyatı güncellendi", shared_url,
                         "Rifter fiyat listesi ve donanım seçenekleri yenilendi."),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertIn("shared_identity", pair["signals"])
        self.assertIn("different_product_marker", pair["conflicts"])
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_MEDIUM)
        self.assertFalse(pair["auto_merge"])

    def test_same_tweet_identity_with_topic_conflict_stays_review_candidate(self):
        tweet_url = "https://x.com/account/status/99887766"
        result = matcher.match_articles([
            self.article("A", "Tesla Model Y Türkiye fiyatı açıklandı", tweet_url,
                         "Türkiye satış fiyatı ve liste bilgileri açıklandı."),
            self.article("B", "Tesla Model Y satışları rekor kırdı", tweet_url,
                         "Model Y satış adedi pazarda rekor seviyeye ulaştı."),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertIn("shared_identity", pair["signals"])
        self.assertIn("different_event_family", pair["conflicts"])
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_MEDIUM)
        self.assertFalse(pair["auto_merge"])

    def test_shared_url_with_different_titles_and_empty_content_stays_review_candidate(self):
        shared_url = "https://publisher.example/reused-empty"
        result = matcher.match_articles([
            self.article("A", "Electric vehicle battery range announced", shared_url),
            self.article("B", "National election results and parliament", shared_url),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertIn("insufficient_url_evidence", pair["conflicts"])
        self.assertFalse(pair["auto_merge"])

    def test_shared_url_with_different_titles_and_short_content_stays_review_candidate(self):
        shared_url = "https://publisher.example/reused-short"
        result = matcher.match_articles([
            self.article("A", "Electric vehicle battery range announced", shared_url, "Battery range update."),
            self.article("B", "National election results and parliament", shared_url, "Election result today."),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertIn("insufficient_url_evidence", pair["conflicts"])
        self.assertFalse(pair["auto_merge"])

    def test_shared_url_with_same_title_but_contradictory_content_stays_review_candidate(self):
        shared_url = "https://publisher.example/reused-content"
        result = matcher.match_articles([
            self.article("A", "New update details published", shared_url,
                         "Electric battery charging range improved after software navigation update."),
            self.article("B", "New update details published", shared_url,
                         "Parliament election results changed after minister announced voting schedule."),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertIn("strong_identity_content_disagreement", pair["conflicts"])
        self.assertFalse(pair["auto_merge"])

    def test_shared_url_with_rewritten_headlines_and_shared_story_content_matches(self):
        shared_url = "https://publisher.example/same-story"
        shared_summary = (
            "Tesla Model Y Türkiye satış fiyatı ve teslimat takvimi açıklandı. "
            "Yeni fiyat listesi ile araç donanım seçenekleri birlikte paylaşıldı."
        )
        result = matcher.match_articles([
            self.article("A", "Tesla Model Y Türkiye fiyatı açıklandı", shared_url, shared_summary),
            self.article("B", "Türkiye'de Model Y fiyatı ve teslimat bilgileri belli oldu",
                         shared_url, shared_summary, "2026-12-01T11:00:00Z"),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertTrue(pair["auto_merge"])

    def test_same_tweet_identity_with_contradictory_content_stays_review_candidate(self):
        tweet_url = "https://x.com/account/status/55667788"
        result = matcher.match_articles([
            self.article("X", "New update details published", tweet_url,
                         "Electric battery charging range improved after software navigation update."),
            self.article("Nitter", "New update details published",
                         "https://nitter.kareem.one/account/status/55667788",
                         "Parliament election results changed after minister announced voting schedule."),
        ])
        pair = self.pair_result(result, "X", "Nitter")
        self.assertIn("strong_identity_content_disagreement", pair["conflicts"])
        self.assertFalse(pair["auto_merge"])

    def test_same_url_with_unrelated_title_and_content_stays_review_candidate(self):
        shared_url = "https://publisher.example/recycled-path"
        result = matcher.match_articles([
            self.article("A", "Battery charging specifications and range", shared_url,
                         "battery charging specification and range details."),
            self.article("B", "Political election results and parliament", shared_url,
                         "political election results and parliamentary vote."),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertIn("strong_identity_content_disagreement", pair["conflicts"])
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_MEDIUM)
        self.assertFalse(pair["auto_merge"])

    def test_software_update_phase_conflict_blocks_shared_long_summary_match(self):
        shared_long_summary = (
            "Tesla Model Y yazılım paketi navigasyon multimedya ekran bağlantı performans "
            "özellikleri ve kullanıcı deneyimi güncellemesi hakkında ayrıntılı bilgi. "
            "Batarya yönetimi, menzil, uygulamalar ve sürüş ayarları da metinde yer alıyor."
        )
        result = matcher.match_articles([
            self.article("Announcement", "Tesla Model Y yazılım güncellemesi duyuruldu",
                         "https://a.example/software", shared_long_summary),
            self.article("Rollout", "Tesla Model Y yeni yazılım güncellemesi başladı",
                         "https://b.example/software", shared_long_summary,
                         "2026-12-01T11:00:00Z"),
        ])
        pair = self.pair_result(result, "Announcement", "Rollout")
        self.assertEqual(pair["content_similarity"], 1.0)
        self.assertIn("different_update_phase", pair["conflicts"])
        self.assertNotEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertFalse(pair["auto_merge"])

    def test_same_software_update_with_reworded_headline_still_matches(self):
        shared_text = (
            "Tesla Model Y yazılım paketi sürüm numarası 2026 navigasyon multimedya ekran "
            "bağlantı performans özellikleri kullanıcı deneyimi güncellemesi."
        )
        result = matcher.match_articles([
            self.article("A", "Tesla Model Y yazılım güncellemesi duyuruldu", "https://a.example/update", shared_text),
            self.article("B", "Tesla Model Y için yeni yazılım güncellemesi açıklandı", "https://b.example/update", shared_text,
                         "2026-12-01T11:00:00Z"),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertNotIn("different_update_phase", pair["conflicts"])
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertTrue(pair["auto_merge"])

    def test_different_software_versions_are_review_candidates(self):
        shared_text = (
            "Tesla Model Y yazılım paketi navigasyon multimedya ekran bağlantı performans "
            "özellikleri kullanıcı deneyimi ve güncelleme ayrıntıları."
        )
        result = matcher.match_articles([
            self.article("A", "Tesla Model Y yazılım sürümü v3.2.1 yayımlandı", "https://a.example/v321", shared_text),
            self.article("B", "Tesla Model Y yazılım sürümü v3.4.0 yayımlandı", "https://b.example/v340", shared_text,
                         "2026-12-01T11:00:00Z"),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertIn("different_version_marker", pair["conflicts"])
        self.assertNotEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertFalse(pair["auto_merge"])

    def test_berlingo_and_rifter_are_not_fuzzy_merged(self):
        generic_text = "Türkiye fiyat listesi güncellendi ve araç donanım bilgileri açıklandı."
        result = matcher.match_articles([
            self.article("Citroen", "Citroen Berlingo Türkiye fiyatı açıklandı", "https://a.example/berlingo", generic_text),
            self.article("Peugeot", "Peugeot Rifter Türkiye fiyatı açıklandı", "https://b.example/rifter", generic_text),
        ])
        pair = self.pair_result(result, "Citroen", "Peugeot")
        self.assertIn("different_product_marker", pair["conflicts"])
        self.assertFalse(pair["auto_merge"])

    def test_turkish_diacritics_case_and_punctuation_normalize(self):
        self.assertEqual(matcher.normalize_text("İçten yanmalı: ÇAĞRI, ÖTV!"), "icten yanmali cagri otv")
        result = matcher.match_articles([
            self.article("A", "Citroën ë-C3 Türkiye fiyatı açıklandı!", "https://a.example/c3",
                         "Citroën ë-C3 için Türkiye fiyat listesi açıklandı."),
            self.article("B", "Citroen e C3 Turkiye fiyati aciklandi.", "https://b.example/c3",
                         "Citroen e-C3 icin Turkiye fiyat listesi aciklandi.", "2026-12-01T11:00:00Z"),
        ])
        self.assertTrue(self.pair_result(result, "A", "B")["auto_merge"])

    def test_missing_fields_bad_urls_and_bad_dates_are_safe(self):
        result = matcher.match_articles([
            {"source_name": "A", "title": None, "url": "not a URL", "summary": None, "published_at": "nonsense"},
            {"source_name": "B", "title": [], "url": "https://", "text": {}, "published": "2026-99-99"},
            "not-an-article",
            None,
        ])
        self.assertEqual(result["observation_count"], 2)
        self.assertEqual(len(result["pairs"]), 1)
        pair = result["pairs"][0]
        self.assertEqual(pair["confidence"], matcher.CONFIDENCE_LOW)
        self.assertIsNone(pair["time_delta_hours"])
        self.assertFalse(pair["auto_merge"])
        self.assertEqual(len(result["clusters"]), 2)

    def test_low_confidence_false_negative_example_is_not_auto_merged(self):
        # These could describe the same policy announcement, but both the
        # headlines and supplied summaries are too different for safe merging.
        result = matcher.match_articles([
            self.article("A", "Elektrikli araçlara yeni ÖTV düzenlemesi", "https://a.example/1",
                         "Yeni vergi düzenlemesi açıklandı."),
            self.article("B", "Türkiye elektrikli otomobil vergisinde değişikliğe gitti", "https://b.example/2",
                         "Mevzuat değişikliği yürürlüğe girecek."),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertNotEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertFalse(pair["auto_merge"])

    def test_multiple_candidates_keep_every_source_observation(self):
        url = "https://example.com/story/99"
        shared_story_text = (
            "Türkiye otomotiv pazarında yeni elektrikli araç fiyat listesi ve teslimat takvimi açıklandı. "
            "Modelin batarya kapasitesi, menzil bilgileri ve donanım seçenekleri paylaşıldı."
        )
        result = matcher.match_articles([
            self.article("RSS", "Ana başlık", url, shared_story_text, id="rss-99", extra_info={"edition": 1}),
            self.article("Nitter", "Alıntı başlığı", url, shared_story_text, id="tweet-99", extra_info={"handle": "@x"}),
            self.article("RSS mirror", "Üçüncü başlık", url, shared_story_text, id="mirror-99"),
        ])
        self.assertEqual(result["auto_merged_cluster_count"], 1)
        cluster = next(item for item in result["clusters"] if item["auto_merged"])
        self.assertEqual(len(cluster["observations"]), 3)
        self.assertEqual(
            {item["source_name"] for item in cluster["observations"]},
            {"RSS", "Nitter", "RSS mirror"},
        )
        self.assertEqual(len(result["pairs"]), 3)

    def test_chain_does_not_merge_without_complete_link_support(self):
        articles = [
            self.article("A", "A", "https://a.example"),
            self.article("B", "B", "https://b.example"),
            self.article("C", "C", "https://c.example"),
        ]
        prepared = matcher._prepare_observations(articles)
        ids = {item["article"]["source_name"]: item["id"] for item in prepared}

        def fake_compare(left, right):
            names = {left["article"]["source_name"], right["article"]["source_name"]}
            is_high = names in ({"A", "B"}, {"B", "C"})
            return {
                "left_id": left["id"], "right_id": right["id"],
                "confidence": matcher.CONFIDENCE_HIGH if is_high else matcher.CONFIDENCE_MEDIUM,
                "score": 0.9 if is_high else 0.6,
                "title_similarity": 0.8, "content_similarity": 0.8,
                "time_delta_hours": 1, "signals": [], "conflicts": [],
                "auto_merge": is_high,
            }

        with patch.object(matcher, "_compare", side_effect=fake_compare):
            result = matcher.match_articles(articles)
        groups = [set(item["observation_ids"]) for item in result["clusters"]]
        self.assertEqual(len(groups), 2)
        self.assertEqual(sorted(len(group) for group in groups), [1, 2])
        self.assertNotEqual(next(iter(groups)), {ids["A"], ids["B"], ids["C"]})

    def test_medium_confidence_is_candidate_only_not_automatic_merge(self):
        result = matcher.match_articles([
            self.article("A", "Tesla Model Y fiyatı açıklandı", "https://a.example/x"),
            self.article("B", "Tesla Model Y Türkiye fiyatı belli oldu", "https://b.example/y"),
        ])
        pair = self.pair_result(result, "A", "B")
        self.assertNotEqual(pair["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertFalse(pair["auto_merge"])
        self.assertTrue(all(len(c["observations"]) == 1 for c in result["clusters"]))

    def test_results_are_deterministic_and_independent_of_input_order(self):
        articles = [
            self.article("B", "Togg T10F ön sipariş tarihi belli oldu", "https://b.example", "T10F ön sipariş tarihi açıklandı."),
            self.article("A", "Togg T10F ön sipariş tarihi açıklandı", "https://a.example", "T10F ön sipariş tarihi açıklandı."),
            self.article("C", "Togg T10F satışları eylülde başlayacak", "https://c.example", "Satışların eylül ayında başlaması bekleniyor."),
        ]
        self.assertEqual(matcher.match_articles(articles), matcher.match_articles(list(reversed(articles))))
        self.assertEqual(matcher.match_articles(articles), matcher.match_articles(articles))

    def test_real_scorer_chain_does_not_merge_incompatible_endpoints(self):
        shared_text = (
            "Togg T10F batarya kapasitesi menzil bilgileri Türkiye fiyat listesi "
            "motor seçenekleri teslimat takvimi paylaşıldı."
        )
        articles = [
            self.article("Price", "Togg T10F fiyatı açıklandı", "https://a.example/story", shared_text),
            self.article("Bridge", "Togg T10F fiyatı ve renk seçenekleri açıklandı", "https://b.example/story", shared_text),
            self.article("Color", "Togg T10F renk seçenekleri açıklandı", "https://c.example/story", shared_text),
        ]
        result = matcher.match_articles(articles)
        ab = self.pair_result(result, "Price", "Bridge")
        bc = self.pair_result(result, "Bridge", "Color")
        ac = self.pair_result(result, "Price", "Color")
        self.assertEqual(ab["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertEqual(bc["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertNotEqual(ac["confidence"], matcher.CONFIDENCE_HIGH)
        self.assertIn("different_event_family", ac["conflicts"])
        self.assertEqual(sorted(len(c["observations"]) for c in result["clusters"]), [1, 2])

    def test_real_scorer_multiple_candidates_use_complete_link_clusters(self):
        text = (
            "Togg T10F batarya kapasitesi menzil bilgileri Türkiye fiyat listesi "
            "motor seçenekleri teslimat takvimi paylaşıldı."
        )
        result = matcher.match_articles([
            self.article("Price", "Togg T10F fiyatı açıklandı", "https://price.example/story", text),
            self.article("Bridge", "Togg T10F fiyatı ve renk seçenekleri açıklandı", "https://bridge.example/story", text),
            self.article("Color", "Togg T10F renk seçenekleri açıklandı", "https://color.example/story", text),
        ])
        candidate_pairs = [pair for pair in result["pairs"] if pair["confidence"] == matcher.CONFIDENCE_HIGH]
        self.assertEqual(len(candidate_pairs), 2)
        self.assertEqual(sorted(len(c["observations"]) for c in result["clusters"]), [1, 2])
        self.assertEqual(sum(len(c["observations"]) for c in result["clusters"]), 3)

    def test_invalid_primary_url_falls_back_to_valid_link_or_nitter_url(self):
        article_a = self.article("A", "Same story", "not a url", "", link="https://example.com/story/42")
        article_b = self.article("B", "Same story", "https://www.example.com/story/42/", "")
        result = matcher.match_articles([article_a, article_b])
        self.assertTrue(self.pair_result(result, "A", "B")["auto_merge"])

        nitter_a = self.article(
            "Nitter A", "Tweet one", "not a url", "", nitter_url="https://nitter.kareem.one/user/status/98765"
        )
        nitter_b = self.article("Nitter B", "Tweet two", "https://x.com/user/status/98765", "")
        result = matcher.match_articles([nitter_a, nitter_b])
        pair = self.pair_result(result, "Nitter A", "Nitter B")
        self.assertTrue(pair["auto_merge"])
        self.assertIn("tweet:98765", pair["signals"])

    def test_invalid_priority_date_falls_back_and_huge_numeric_date_is_safe(self):
        a = {
            "source_name": "A", "title": "News", "url": "https://a.example",
            "published_at": "not-a-date", "published": "2026-12-01T10:00:00Z",
        }
        b = {
            "source_name": "B", "title": "Other title", "url": "https://b.example",
            "published_at": "", "published": "2026-12-01T11:00:00Z",
        }
        result = matcher.match_articles([a, b])
        pair = self.pair_result(result, "A", "B")
        self.assertEqual(pair["time_delta_hours"], 1.0)

        self.assertIsNone(matcher._parse_datetime(10 ** 10000))
        huge = self.article("Huge", "Completely unrelated", "https://huge.example", "",
                            10 ** 10000)
        result = matcher.match_articles([huge, b])
        self.assertIsNone(result["pairs"][0]["time_delta_hours"])
        self.assertFalse(result["pairs"][0]["auto_merge"])

    def test_large_input_pair_count_smoke(self):
        count = 120
        articles = [
            self.article(f"Source {i}", f"Unique article title {i}", f"https://site.example/{i}", "")
            for i in range(count)
        ]
        result = matcher.match_articles(articles)
        self.assertEqual(len(result["pairs"]), count * (count - 1) // 2)
        self.assertEqual(result["observation_count"], count)

    def test_source_scoped_ids_do_not_match_across_feeds(self):
        result = matcher.match_articles([
            self.article("Feed A", "Haber A", id="42"),
            self.article("Feed B", "Haber B", id="42"),
        ])
        self.assertFalse(result["pairs"][0]["auto_merge"])


class TestShadowMatcherOrderSymmetry(unittest.TestCase):
    @staticmethod
    def _article(source, title, url, text, published):
        return {
            "source_name": source,
            "title": title,
            "url": url,
            "summary": text,
            "published_at": published,
        }

    def _assert_pair_order_independent(self, articles, expected_confidence):
        forward = matcher.match_articles(articles)["pairs"][0]
        reverse = matcher.match_articles(list(reversed(articles)))["pairs"][0]
        fields = (
            "score", "title_similarity", "content_similarity",
            "content_evidence_similarity", "content_informative", "confidence",
            "signals", "conflicts", "auto_merge",
        )
        self.assertEqual(
            {field: forward[field] for field in fields},
            {field: reverse[field] for field in fields},
        )
        self.assertEqual(forward["confidence"], expected_confidence)
        return forward

    def test_similarity_normalized_is_symmetric_for_boundary_headlines(self):
        a = matcher.normalize_text(
            "Dacia Striker satın alır mıyım? ⬇ https://youtu.be/v78ZhjrXRZk "
            "Müthiş bir zamanlama, tebrikler. Haber, tanıtım."
        )
        b = matcher.normalize_text(
            "TOGG ARALIK KAMPANYASI. Yerli otomobil markamız Togg, hem T10F hem de "
            "T10X Aralık 2026 finansman kampanyasını açıkladı."
        )
        self.assertEqual(
            matcher._similarity_normalized(a, b, set(a.split()), set(b.split())),
            matcher._similarity_normalized(b, a, set(b.split()), set(a.split())),
        )

    def test_togg_dacia_quote_pair_stays_low_in_both_orders(self):
        dacia = self._article(
            "MuratTosun",
            "Dacia Striker satın alır mıyım? ⬇ https://youtu.be/v78ZhjrXRZk "
            "Müthiş bir zamanlama, tebrikler. . Haber, tanıtım.",
            "https://x.com/murattosunMSE/status/2129152672242483604",
            "Dacia Striker satın alır mıyım? ⬇ inv.kareem.one/v78ZhjrXRZk "
            "Müthiş bir zamanlama, tebrikler. . Haber, tanıtım. "
            "Murat Tosun (@murattosunMSE) Dacia Striker satın alır mıyım? "
            "Müthiş bir zamanlama, tebrikler. . Haber, tanıtım. "
            "inv.kareem.one/v78ZhjrXRZk Link Dacia Striker satın alır mıyım? "
            "Müthiş bir zamanlama, tebrikler. #Dacia #DaciaStriker #kampanya "
            "Dacia Striker satın alır mıyım? Müthiş bir zamanlama, tebrikler..... youtube.com "
            "— https://nitter.kareem.one/murattosunMSE/status/2129152083676799437#m",
            "2026-12-05T09:55:29+00:00",
        )
        togg = self._article(
            "MuratTosun",
            "TOGG ARALIK KAMPANYASI . Yerli Otomobil markamız Togg, hem T10F hem de "
            "T10X Aralık 2026 finansman kampanyasını açıkladı. . Haber, tanıtım.",
            "https://x.com/murattosunMSE/status/2129212060684743029",
            "TOGG ARALIK KAMPANYASI . Yerli Otomobil markamız Togg, hem T10F hem de "
            "T10X Aralık 2026 finansman kampanyasını açıkladı. . Haber, tanıtım. "
            "Murat Tosun (@murattosunMSE) Dacia Striker satın alır mıyım? "
            "Müthiş bir zamanlama, tebrikler. . Haber, tanıtım. "
            "inv.kareem.one/v78ZhjrXRZk Link Dacia Striker satın alır mıyım? "
            "Müthiş bir zamanlama, tebrikler. #Dacia #DaciaStriker #kampanya "
            "Dacia Striker satın alır mıyım? Müthiş bir zamanlama, tebrikler..... youtube.com "
            "— https://nitter.kareem.one/murattosunMSE/status/2129152083676799437#m",
            "2026-12-05T13:51:28+00:00",
        )
        pair = self._assert_pair_order_independent(
            [dacia, togg], matcher.CONFIDENCE_LOW
        )
        self.assertFalse(pair["auto_merge"])
        self.assertNotIn("shared_price_product_event", pair["signals"])

    def test_togg_share_transfer_boundary_pair_stays_medium_in_both_orders(self):
        log = self._article(
            "LogDergisi",
            "Togg hisselerinin Türkiye Varlık Fonu’na pay devir süreci tamamlandı",
            "https://www.log.com.tr/togg-hisselerinin-turkiye-varlik-fonuna-pay-devir-sureci-tamamlandi/",
            "Togg hisselerinin Türkiye Varlık Fonu’na pay devir sürecinin resmi olarak "
            "tamamlandığı duyuruldu. Bu konuda yapılan resmi açıklamada, Türkiye Varlık "
            "Fonu tarafından 3 Kasım 2026 tarihinde duyurulan Pay Devir Sözleşmesi imza "
            "sürecinin ardından ilgili yasal ve düzenleyici kurumların gerekli işlemleri "
            "tamamlamasıyla birlikte Anadolu Grubu Holding’in yüzde 12, Vestel Elektronik’in "
            "yüzde 23 oranındaki Togg paylarının Türkiye Varlık Fonu’na devri gerçekleşti. "
            "Togg 2018 yılında kurularak 2023 yılında ilk araçlarını kullanıcılarla buluşturdu.",
            "2026-12-04T13:10:01.949208+03:00",
        )
        shiftdelete = self._article(
            "ShiftDelete Otomobil",
            "Togg hisseleri Türkiye Varlık Fonu'na geçti",
            "https://shiftdelete.net/togg-hisseleri-turkiye-varlik-fonu",
            "Anadolu Grubu ve Vestel'in Togg'daki payları Türkiye Varlık Fonu'na devredildi. "
            "Turkcell de payını artırdı ve Togg'un ortaklık yapısı yeniden şekillendi.",
            "2026-12-04T11:26:28+00:00",
        )
        pair = self._assert_pair_order_independent(
            [log, shiftdelete], matcher.CONFIDENCE_MEDIUM
        )
        self.assertFalse(pair["auto_merge"])
        self.assertNotIn("shared_price_product_event", pair["signals"])

    def test_existing_dacia_repeat_high_pair_remains_high_in_both_orders(self):
        first = self._article(
            "MuratTosun",
            "Dacia Striker satın alır mıyım? Müthiş bir zamanlama, tebrikler. . "
            "Haber, tanıtım. https://youtu.be/v78ZhjrXRZk",
            "https://x.com/murattosunMSE/status/2129152083676799437",
            "Dacia Striker satın alır mıyım? Müthiş bir zamanlama, tebrikler. . "
            "Haber, tanıtım. inv.kareem.one/v78ZhjrXRZk Link Dacia Striker satın alır mıyım? "
            "Müthiş bir zamanlama, tebrikler. #Dacia #DaciaStriker #kampanya "
            "Dacia Striker satın alır mıyım? Müthiş bir zamanlama, tebrikler..... youtube.com",
            "2026-12-05T09:53:09+00:00",
        )
        second = self._article(
            "MuratTosun",
            "Dacia Striker satın alır mıyım? ⬇ https://youtu.be/v78ZhjrXRZk "
            "Müthiş bir zamanlama, tebrikler. . Haber, tanıtım.",
            "https://x.com/murattosunMSE/status/2129152672242483604",
            "Dacia Striker satın alır mıyım? ⬇ inv.kareem.one/v78ZhjrXRZk "
            "Müthiş bir zamanlama, tebrikler. . Haber, tanıtım. "
            "Murat Tosun (@murattosunMSE) Dacia Striker satın alır mıyım? "
            "Müthiş bir zamanlama, tebrikler. . Haber, tanıtım. "
            "inv.kareem.one/v78ZhjrXRZk Link Dacia Striker satın alır mıyım? "
            "Müthiş bir zamanlama, tebrikler. #Dacia #DaciaStriker #kampanya "
            "Dacia Striker satın alır mıyım? Müthiş bir zamanlama, tebrikler..... youtube.com "
            "— https://nitter.kareem.one/murattosunMSE/status/2129152083676799437#m",
            "2026-12-05T09:55:29+00:00",
        )
        pair = self._assert_pair_order_independent(
            [first, second], matcher.CONFIDENCE_HIGH
        )
        self.assertTrue(pair["auto_merge"])
        self.assertEqual(pair["score"], 0.850008)


if __name__ == "__main__":
    unittest.main()
