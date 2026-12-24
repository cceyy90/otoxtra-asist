"""O1: Ayni haber grubunda kaynak/varyant koruma testleri.

Kapsam (yalnizca bu degisiklik):
  1. Dedup sonrasi temsilcide farkli kaynaklarin URL'leri korunur.
  2. Ayni URL'ler varyant listesinde tekrarlanmaz.
  3. Temsilci secimi ve mevcut skor alanlari degismez.
  4. Gercek FB ana gonderi ID'siyle basarili yayinda varyantlar
     `posts[].variants` icine yazilir.
  5. Kayitli varyant URL'si sonraki calismada `is_already_posted` ile engellenir.
  6. `variants` alani olmayan eski kayitlar calismaya devam eder.
  7. Test modu, gercek ID yoklugu ve yalnizca Threads/Story basarisi
     yayin gecmisi (varyant kaydi dahil) olusturmaz.

Urun kodu bu dosyada degistirilmez; platformlar ve dosya sistemi sahtedir.
"""
import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from agents import agent_fetcher as fetcher
from agents import agent_publisher as publisher
from core import helpers


def _makale(baslik, link, kaynak, oncelik="medium", **ek):
    makale = {
        "title": baslik,
        "link": link,
        "source_name": kaynak,
        "source_priority": oncelik,
        "topic_fingerprint": helpers.generate_topic_fingerprint(baslik),
        "trend_count": 1,
    }
    makale.update(ek)
    return makale


class DedupVaryantKorumaTestleri(unittest.TestCase):
    """1-3: remove_duplicates davranisi."""

    BASLIK = "Yeni Toyota RAV4 Hybrid Turkiye'de satisa sunuldu"

    def test_temsilci_farkli_kaynaklarin_url_ve_bilgilerini_korur(self):
        a1 = _makale(self.BASLIK, "https://a.test/rav4", "Kaynak A", "medium")
        a2 = _makale(self.BASLIK, "https://b.test/rav4", "Kaynak B", "low")
        a3 = _makale(self.BASLIK, "https://c.test/rav4", "Kaynak C", "high")

        sonuc = fetcher.remove_duplicates([a1, a2, a3])

        self.assertEqual(len(sonuc), 1, "ayni haber grubu tek temsilciye inmeli")
        temsilci = sonuc[0]
        self.assertIs(temsilci, a3, "oncelikli kayit temsilci olmali (nesne korunur)")
        self.assertEqual(
            [v["url"] for v in temsilci["source_variants"]],
            ["https://a.test/rav4", "https://b.test/rav4"],
        )
        self.assertEqual(
            [(v["title"], v["source"]) for v in temsilci["source_variants"]],
            [(self.BASLIK, "Kaynak A"), (self.BASLIK, "Kaynak B")],
        )
        self.assertTrue(
            all(set(v) == {"url", "title", "source"} for v in temsilci["source_variants"]),
            "varyantlarda yalnizca url/title/source tasinmali",
        )

    def test_gruptaki_tum_mevcut_varyantlar_ve_dogrudan_urller_korunur(self):
        a1 = _makale(self.BASLIK, "https://a.test/rav4", "Kaynak A", "medium")
        a1["source_variants"] = [
            {"url": "https://archive.test/old", "title": "Arşiv başlığı", "source": "Arşiv Kaynağı"},
            {"url": "https://shared.test/rav4", "title": "Saklanan başlık", "source": "Saklanan kaynak"},
        ]
        a2 = _makale(self.BASLIK, "https://b.test/rav4", "Kaynak B", "low")
        a2["source_variants"] = [
            {"url": "https://shared.test/rav4", "title": "Tekrar başlığı", "source": "Tekrar kaynağı"},
            {"url": "https://extra.test/rav4", "title": "Ek başlık", "source": "Ek kaynak"},
        ]
        best = _makale(self.BASLIK, "https://c.test/rav4", "Kaynak C", "high")
        best["source_variants"] = [
            {"url": "https://winner-history.test/rav4", "title": "Temsilci geçmişi", "source": "Temsilci kaynağı"},
        ]

        representative = fetcher.remove_duplicates([a1, a2, best])[0]
        variants = representative["source_variants"]
        by_url = {variant["url"]: variant for variant in variants}

        self.assertIs(representative, best)
        self.assertEqual(len(by_url), len(variants), "URL bazında tekrarsız olmalı")
        self.assertEqual(set(by_url), {
            "https://archive.test/old", "https://shared.test/rav4",
            "https://extra.test/rav4", "https://winner-history.test/rav4",
            "https://a.test/rav4", "https://b.test/rav4",
        })
        self.assertEqual(by_url["https://archive.test/old"]["title"], "Arşiv başlığı")
        self.assertEqual(by_url["https://archive.test/old"]["source"], "Arşiv Kaynağı")
        self.assertEqual(by_url["https://shared.test/rav4"]["title"], "Saklanan başlık")
        self.assertEqual(by_url["https://shared.test/rav4"]["source"], "Saklanan kaynak")
        self.assertEqual(by_url["https://a.test/rav4"]["source"], "Kaynak A")
        self.assertEqual(by_url["https://b.test/rav4"]["source"], "Kaynak B")
        self.assertNotIn("https://c.test/rav4", by_url, "temsilcinin doğrudan URL'si ana linktir")

    def test_ayni_urller_tekrarlanmaz(self):
        a1 = _makale(self.BASLIK, "https://a.test/rav4", "Kaynak A", "medium")
        a2 = _makale(self.BASLIK, "https://b.test/rav4", "Kaynak B", "low")
        a3 = _makale(self.BASLIK, "https://b.test/rav4", "Kaynak B kopya", "low")
        a4 = _makale(self.BASLIK, "https://a.test/rav4", "Kaynak A kopya", "low")

        temsilci = fetcher.remove_duplicates([a1, a2, a3, a4])[0]

        self.assertIs(temsilci, a1)
        self.assertEqual([v["url"] for v in temsilci["source_variants"]], ["https://b.test/rav4"])
        self.assertNotIn(
            "https://a.test/rav4",
            [v["url"] for v in temsilci["source_variants"]],
            "temsilcinin kendi URL'si varyant olarak eklenmemeli",
        )

    def test_temsilci_secimi_ve_skor_alanlari_degismez(self):
        a1 = _makale(self.BASLIK, "https://a.test/rav4", "Kaynak A", "medium", score=71, trend_count=2)
        a2 = _makale(self.BASLIK, "https://b.test/rav4", "Kaynak B", "medium", score=55, trend_count=1)
        farkli = _makale("Baska bir haber basligi", "https://d.test/baska", "Kaynak D", "low", score=40)

        sonuc = fetcher.remove_duplicates([a1, a2, farkli])

        self.assertEqual(len(sonuc), 2)
        self.assertIs(sonuc[0], a1, "esit oncelikte ilk kayit temsilci kalmali (mevcut davranis)")
        self.assertEqual(sonuc[0]["score"], 71, "skor alanina dokunulmamali")
        self.assertEqual(sonuc[0]["trend_count"], 2, "trend alani degismemeli")
        self.assertIs(sonuc[1], farkli)
        self.assertNotIn("source_variants", farkli, "tek kayitli grupta varyant alani olusmamali")


class YayinKaydiVaryantTestleri(unittest.TestCase):
    """4, 6: _build_new_post_record ve gercek yayin akisi."""

    def test_varyantlar_post_kaydina_yazilir(self):
        makale = _makale("Test basligi", "https://a.test/haber", "Kaynak A", score=90)
        makale["source_variants"] = [
            {"url": "https://b.test/haber", "title": "Test basligi", "source": "Kaynak B"},
            {"url": "https://b.test/haber", "title": "Test basligi", "source": "Kaynak B"},
        ]

        kayit = publisher._build_new_post_record(makale, "fb-1", "rss", 1, hook="kanca")

        self.assertEqual(
            kayit["variants"],
            [{"url": "https://b.test/haber", "title": "Test basligi", "source": "Kaynak B"}],
        )
        self.assertEqual(kayit["url"], "https://a.test/haber")
        self.assertEqual(kayit["fb_post_id"], "fb-1")

    def test_varyantsiz_kayit_eski_bicimde_kalir(self):
        makale = _makale("Test basligi", "https://a.test/haber", "Kaynak A", score=90)

        kayit = publisher._build_new_post_record(makale, "fb-1", "rss", 1)

        self.assertNotIn("variants", kayit)
        self.assertEqual(
            set(kayit),
            {
                "title", "url", "topic_fingerprint", "source", "score", "trend_count",
                "posted_at", "fb_post_id", "image_source", "image_count", "hook",
            },
            "varyant yokken kayit bicimi degismemeli",
        )


class _YayinKosucu(unittest.TestCase):
    """agent_publisher.run icin dar kapsamli sahte kosucu."""

    def setUp(self):
        self._env = mock.patch.dict(
            os.environ,
            {"FB_PAGE_ID": "page-1", "FB_ACCESS_TOKEN": "tok"},
            clear=True,
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def _makale(self):
        makale = _makale("Yayin basligi", "https://a.test/haber", "Kaynak A", score=90)
        makale["source_variants"] = [
            {"url": "https://b.test/haber", "title": "Yayin basligi", "source": "Kaynak B"},
        ]
        return makale

    def _calistir(self, fb_sonuc, ayarlar=None, threads_id=None):
        posted = {"posts": [], "daily_counts": {}, "stats": {}}
        yazilan = []
        ayarlar = ayarlar or {
            "posting": {"max_daily_posts": 10},
            "facebook": {"enabled": False},
            "instagram": {"enabled": False},
            "threads": {"enabled": False},
        }
        article = self._makale()
        article["score_valid"] = True
        article["gate_passed"] = True
        article["gate_request_id"] = "pr2-test-variant"
        article["gate_decision"] = "eligible"
        image_stage = {
            "status": "done",
            "output": {
                "article": article,
                "post_text": "Paylasim metni",
                "image_source": "no_image",
                "image_paths": [],
                "story_card_title": "",
                "story_card_subtitle": "",
            },
        }

        def _asama(ad):
            return image_stage if ad == "image" else {"status": "done", "output": {}}

        now = datetime.now(timezone.utc).isoformat()
        pipeline = {
            "run_id": "variant-test-run", "status": "running", "started_at": now,
            "stages": {
                "fetch": {"status": "done", "output": {"articles": [article]}, "updated_at": now},
                "score": {"status": "done", "output": {"selected_article": dict(article), "skipped": False}, "updated_at": now},
                "write": {"status": "done", "output": {"article": dict(article)}, "updated_at": now},
                "image": {"status": "done", "output": image_stage["output"], "updated_at": now},
                "publish": {"status": "waiting", "output": None, "updated_at": now},
            },
        }

        threads = mock.MagicMock()
        threads.post_text.return_value = threads_id
        threads.post_with_image.return_value = threads_id
        threads.post_carousel.return_value = threads_id

        with mock.patch.object(publisher, "get_stage", side_effect=_asama), \
             mock.patch.object(publisher, "get_pipeline", return_value=pipeline), \
             mock.patch.object(publisher, "set_stage", return_value=True), \
             mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "get_posted_news", return_value=posted), \
             mock.patch.object(publisher, "save_posted_news", side_effect=yazilan.append), \
             mock.patch.object(publisher, "_publish_to_facebook", return_value=fb_sonuc), \
             mock.patch.object(publisher, "_record_shared_variant_cooldowns"), \
             mock.patch.object(publisher, "_send_telegram_notification"), \
             mock.patch.object(publisher, "_build_health_report", return_value="saglik"), \
             mock.patch.object(publisher, "_check_daily_limit", return_value=True), \
             mock.patch.object(publisher, "_check_skip_probability", return_value=(True, "")), \
             mock.patch.object(publisher, "threads_platform", threads):
            sonuc = publisher.run()

        return sonuc, posted, yazilan

    def test_gercek_fb_id_ile_varyantlar_gecmise_yazilir(self):
        sonuc, posted, yazilan = self._calistir("fb-42")

        self.assertTrue(sonuc)
        self.assertEqual(len(posted["posts"]), 1)
        kayit = posted["posts"][0]
        self.assertEqual(kayit["fb_post_id"], "fb-42")
        self.assertEqual([v["url"] for v in kayit["variants"]], ["https://b.test/haber"])
        self.assertTrue(yazilan, "kayit diske yazilmali")
        self.assertEqual(yazilan[-1]["posts"][0]["variants"], kayit["variants"])

    def test_gecerli_id_yoksa_gecmis_yazilmaz(self):
        for cevap in (None, "test_mode_skip", "story_success_no_id"):
            with self.subTest(cevap=cevap):
                _, posted, yazilan = self._calistir(cevap)
                self.assertEqual(posted["posts"], [])
                self.assertEqual(yazilan, [])

    def test_test_modunda_gecmis_yazilmaz(self):
        with mock.patch.dict(os.environ, {"TUM_PLATFORMLAR_TEST": "true"}):
            _, posted, yazilan = self._calistir("fb-42")

        self.assertEqual(posted["posts"], [])
        self.assertEqual(yazilan, [])

    def test_yalniz_threads_basarisi_gecmis_yazmaz(self):
        ayarlar = {
            "posting": {"max_daily_posts": 10},
            "facebook": {"enabled": False},
            "instagram": {"enabled": False},
            "threads": {"enabled": True, "mode": "text_only"},
        }
        sonuc, posted, yazilan = self._calistir(None, ayarlar=ayarlar, threads_id="threads-9")

        self.assertTrue(sonuc, "kismi basari yayin hatasi degildir")
        self.assertEqual(posted["posts"], [])
        self.assertEqual(yazilan, [])


class GecmisVaryantEngeliTestleri(unittest.TestCase):
    """5, 6: is_already_posted varyant URL kontrolu."""

    def _gecmis(self, kayit):
        return {"posts": [kayit], "daily_counts": {}, "stats": {}}

    def test_kayitli_varyant_urlsi_engellenir(self):
        makale = _makale("Yayin basligi", "https://a.test/haber", "Kaynak A", score=90)
        makale["source_variants"] = [
            {"url": "https://b.test/farkli-baslik", "title": "Tamamen farkli varyant basligi", "source": "Kaynak B"},
        ]
        kayit = publisher._build_new_post_record(makale, "fb-1", "rss", 1)
        gecmis = self._gecmis(kayit)

        self.assertTrue(
            helpers.is_already_posted("https://b.test/farkli-baslik", "Yeni bir baslik", gecmis),
            "varyant URL'si tekrar aday olmamali",
        )
        self.assertFalse(
            helpers.is_already_posted("https://c.test/baska-haber", "Yeni bir baslik", gecmis),
            "ilgisiz URL engellenmemeli",
        )

    def test_varyantsiz_eski_kayitlar_calismaya_devam_eder(self):
        eski_kayit = {
            "title": "Eski kayit basligi",
            "url": "https://a.test/eski",
            "topic_fingerprint": helpers.generate_topic_fingerprint("Eski kayit basligi"),
            "posted_at": "2026-01-05T09:00:00+03:00",
            "fb_post_id": "100_200",
        }
        gecmis = self._gecmis(eski_kayit)

        self.assertTrue(helpers.is_already_posted("https://a.test/eski", "Eski kayit basligi", gecmis))
        self.assertFalse(helpers.is_already_posted("https://z.test/yeni", "Baska bir haber", gecmis))
        self.assertFalse(helpers.is_already_posted("https://z.test/yeni", "Baska bir haber", {"posts": []}))
        self.assertFalse(helpers.is_already_posted("https://z.test/yeni", "Baska bir haber", {}))


class AdayVaryantEngeliTestleri(unittest.TestCase):
    """Adayın source_variants kaynak URL'leri geçmişte exact kontrol edilir."""

    def _gecmis(self, variants):
        kayit = {
            "title": "Yayin basligi",
            "url": "https://a.test/haber",
            "topic_fingerprint": helpers.generate_topic_fingerprint("Yayin basligi"),
            "posted_at": "2026-01-05T09:00:00+03:00",
            "fb_post_id": "100_200",
        }
        if variants:
            kayit["variants"] = variants
        return {"posts": [kayit], "daily_counts": {}, "stats": {}}

    def test_ana_url_farkli_ama_varyant_url_eslesirse_engellenir(self):
        gecmis = self._gecmis([{"url": "https://b.test/farkli-baslik", "title": "Varyant", "source": "Kaynak B"}])
        self.assertTrue(
            helpers.is_already_posted(
                "https://c.test/yeni", "Yeni bir baslik", gecmis,
                variant_urls=["https://b.test/farkli-baslik"],
            ),
            "adayin varyant URL'si geçmiste yayinlanmissa engellenmeli",
        )

    def test_variant_urls_verilmezse_eski_davranis_korunur(self):
        gecmis = self._gecmis([{"url": "https://b.test/farkli-baslik", "title": "Varyant", "source": "Kaynak B"}])
        self.assertFalse(
            helpers.is_already_posted("https://c.test/yeni", "Yeni bir baslik", gecmis),
            "variant_urls verilmediginde varyant tek basina engelleme olmamali",
        )

    def test_farkli_haber_url_yanlislikla_engellenmez(self):
        gecmis = self._gecmis([{"url": "https://b.test/farkli-baslik", "title": "Varyant", "source": "Kaynak B"}])
        self.assertFalse(
            helpers.is_already_posted(
                "https://c.test/yeni", "Baska bir haber", gecmis,
                variant_urls=["https://d.test/baska-haber"],
            ),
            "ilgisiz URL engellenmemeli",
        )

    def test_variant_urls_bozuk_tip_guvenle_yok_sayilir(self):
        self.assertEqual(fetcher._article_variant_urls({"source_variants": None}), [])
        self.assertEqual(fetcher._article_variant_urls({}), [])
        self.assertEqual(fetcher._article_variant_urls({"source_variants": "https://x.test/a"}), [])
        self.assertEqual(fetcher._article_variant_urls({"source_variants": {"url": "https://x.test/a"}}), [])
        self.assertEqual(
            fetcher._article_variant_urls({"source_variants": [1, None, {"url": "https://x.test/a"}, {"link": "https://x.test/b"}, "https://x.test/c"]}),
            ["https://x.test/a", "https://x.test/b", "https://x.test/c"],
        )

    def test_remove_already_posted_varyant_url_engeller(self):
        gecmis = self._gecmis([{"url": "https://b.test/farkli-baslik", "title": "Varyant", "source": "Kaynak B"}])
        engelleyen = _makale(
            "Yeni bir baslik", "https://c.test/yeni", "Kaynak C",
            source_variants=[{"url": "https://b.test/farkli-baslik", "title": "Varyant", "source": "Kaynak B"}],
        )
        gecen = _makale(
            "Baska bir haber", "https://d.test/baska", "Kaynak D",
            source_variants=[{"url": "https://e.test/baska-haber", "title": "Baska", "source": "Kaynak E"}],
        )
        with mock.patch.object(fetcher, "get_posted_news", return_value=gecmis):
            sonuc = fetcher.remove_already_posted([engelleyen, gecen])
        self.assertEqual(sonuc, [gecen], "varyant URL eşleşmesi engellenmeli, ilgisiz aday geçmeli")

    def test_remove_already_posted_bozuk_source_variants_hata_vermez(self):
        gecmis = self._gecmis([])
        bozuklar = [
            _makale("Bos varyant", "https://d.test/1", "Kaynak", source_variants=None),
            _makale("Sozluk tip", "https://d.test/2", "Kaynak", source_variants={"url": "https://x.test/a"}),
            _makale("Dizi tip", "https://d.test/3", "Kaynak", source_variants=[1, None, {}]),
        ]
        bozuklar.append(_makale("Dizi tip", "https://d.test/3", "Kaynak", source_variants=[1, None, {}]))
        with mock.patch.object(fetcher, "get_posted_news", return_value=gecmis):
            sonuc = fetcher.remove_already_posted(bozuklar)
        self.assertEqual(len(sonuc), len(bozuklar), "bozuk varyant alanı akışı durdurmamalı")


if __name__ == "__main__":
    unittest.main()
