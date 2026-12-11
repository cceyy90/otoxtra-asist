"""O1 - Haber havuzunun uretime hazirlanmasi: haber nesnesi + guvenli birlestirme.

Kapsam (yalnizca haber havuzu / news_cache):
  1. Tekrar gelen haber kaydi atilmaz; bos alanlar dolu alanlari ezmeden zenginlesir.
  2. Gorsel adaylari ve kaynak varyantlari birlestirmede kaybolmaz/tekrarlanmaz.
  3. fetched_at yeni alim zamanini, published_at gercek yayin zamanini temsil eder.
  4. Eski (dar) cache kayitlari gucsuzce okunur; zorunlu goc/sifirlama yapilmaz.
  5. Canonical duplicate ve 36 saatlik budama davranisi korunur.
  6. Bozuk dosya karantinasi ve golge collector davranisi bozulmaz.
  7. image_url + image_source cifti TUTARLI birlestirilir (`none` gorsel kaynagi
     degildir; `article` > `rss` > `none`).
  8. Gorsel URL'lerinin sorgu parametreleri silinmez; farkli gorsel surumleri
     (?width=640 / ?width=1280) ayni sayilmaz, ayni gorselin tekrari engellenir.
  9. Tuketici uyumlulugu: `unknown` gercek bir gorsel kaynagi gibi
     degerlendirilmez; `none`/bos/`unknown` davranislari tutarlidir ve
     yayinlama/olcum tuketicileri gorsel varligina gore karar verir.
 10. Eski kayit gorsel cifti: `image_url` dolu iken `image_source`
     "none"/bos kalmis kayitlar birlestirme sonrasi tutarli hale gelir
     (kayitli `rss_image_url`'den gercek `rss`/`article` kaynagi turetilir);
     `no_image`/`fallback` EZILMEZ (yayinci text-only anlami korunur).

Testler gercek ag/dosya sistemine dokunmaz: cache yolu gecici dizine yamalanir.
"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

try:
    from netguard import no_network as _no_network
except ModuleNotFoundError:  # `python -m unittest tests.test_x` (kokten) cagrisi
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from netguard import no_network as _no_network

from core import news_cache, shadow_collector, shadow_metrics


def _iso(hours_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def _full_article(**overrides) -> dict:
    """agent_fetcher.fetch_all_feeds ciktisiyla ayni sekilde tam haber nesnesi."""
    article = {
        "title": "Yeni Elektrikli Model Turkiye'de satisa sunuldu",
        "link": "https://www.ornek.com/haber-1/",
        "nitter_url": "",
        "source_instance": "",
        "published": _iso(1),
        "summary": "Uretici yeni modelin fiyatini ve menzilini acikladi.",
        "image_url": "https://cdn.ornek.com/gorsel-1.jpg",
        "rss_image_url": "https://cdn.ornek.com/gorsel-1.jpg",
        "image_candidates": [
            "https://cdn.ornek.com/gorsel-1.jpg",
            "https://cdn.ornek.com/gorsel-1.jpg",  # ayni URL tekrar
        ],
        "image_source": "rss",
        "source_name": "Ornek Kaynak",
        "source_priority": "high",
        "language": "tr",
        "can_scrape_image": True,
        "trend_count": 3,
        "trend_bonus": 12,
        "topic_fingerprint": "yeni elektrikli model turkiyede satisa sunuldu",
    }
    article.update(overrides)
    return article


class _GeciciCache(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        kok = Path(self.tmpdir.name)
        self.cache_path = str(kok / "news_cache.json")
        self.metrics_path = str(kok / "shadow_metrics.json")
        stack = [
            patch.object(news_cache, "CACHE_FILE", self.cache_path),
            patch.object(shadow_collector, "LOCK_FILE", str(kok / ".calisiyor.lock")),
            patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path),
        ]
        for enter in stack:
            enter.start()
            self.addCleanup(enter.stop)

    def _kayit(self) -> dict:
        items = news_cache.load_cache()["items"]
        self.assertEqual(len(items), 1, msg=f"beklenen tek kayit: {list(items)}")
        return next(iter(items.values()))


class TamNesneSaklamaTestleri(_GeciciCache):
    """Gereksinim 2: haber nesnesindeki alanlar kaybolmadan saklanir."""

    def test_yeni_kayit_tum_gerekli_alanlari_saklar(self):
        haber = _full_article(
            status_id="1876543210123456789",
            x_account="OrnekXHesabi",
            source_instance="nitter.ornek.example",
            nitter_url="https://nitter.ornek.example/OrnekXHesabi/status/1876543210123456789",
        )
        haber["source_variants"] = [
            {"url": "https://baska.ornek.com/haber-1", "title": haber["title"], "source": "Baska Kaynak"},
        ]
        res = news_cache.upsert_articles([haber])
        self.assertEqual(res["added"], 1)

        kayit = self._kayit()
        # Cekirdek alanlar (eski sozlesme) aynen durur
        self.assertEqual(kayit["title"], haber["title"])
        self.assertEqual(kayit["url"], "https://www.ornek.com/haber-1/")
        self.assertEqual(kayit["source"], "Ornek Kaynak")
        self.assertEqual(kayit["text"], haber["summary"])
        self.assertEqual(kayit["source_name"], "Ornek Kaynak")
        # Zengin alanlar
        self.assertEqual(kayit["image_url"], haber["image_url"])
        self.assertEqual(kayit["rss_image_url"], haber["rss_image_url"])
        self.assertEqual(kayit["image_source"], "rss")
        self.assertEqual(kayit["source_priority"], "high")
        self.assertEqual(kayit["source_instance"], "nitter.ornek.example")
        self.assertEqual(kayit["nitter_url"], haber["nitter_url"])
        self.assertEqual(kayit["language"], "tr")
        self.assertTrue(kayit["can_scrape_image"])
        self.assertEqual(kayit["trend_count"], 3)
        self.assertEqual(kayit["trend_bonus"], 12)
        self.assertEqual(kayit["topic_fingerprint"], haber["topic_fingerprint"])
        self.assertEqual(kayit["status_id"], "1876543210123456789")
        self.assertEqual(kayit["x_account"], "OrnekXHesabi")
        self.assertEqual(kayit["published_at"], haber["published"])
        # Liste alanlari tekrarsiz saklanir
        self.assertEqual(kayit["image_candidates"], ["https://cdn.ornek.com/gorsel-1.jpg"])
        self.assertEqual(len(kayit["source_variants"]), 1)
        self.assertEqual(kayit["source_variants"][0]["source"], "Baska Kaynak")

    def test_alan_sozlesmesi_eski_cekirdegi_korur(self):
        # Eski kayit bicimi (ve diger modullerin okudugu) alanlar semada kalici.
        for alan in ("canonical_key", "title", "url", "source", "published_at", "fetched_at", "text"):
            self.assertIn(alan, news_cache.ITEM_FIELDS)
        self.assertEqual(
            news_cache.ITEM_FIELDS[:7],
            ("canonical_key", "title", "url", "source", "published_at", "fetched_at", "text"),
        )


class BirlestirmeTestleri(_GeciciCache):
    """Gereksinim 3-5: tekrar gelen haber atilmaz, guvenli birlestirme yapilir."""

    def test_tekrar_gelen_haber_zenginlesir_ve_atilmaz(self):
        ilk = _full_article()
        res1 = news_cache.upsert_articles([ilk])
        self.assertEqual(res1["added"], 1)
        onceki = self._kayit()

        # Ikinci tur: ayni URL (canonical), bazi alanlar bos, bazi alanlar yeni
        ikinci = _full_article(
            title="Yeni Elektrikli Model Turkiye'de satisa sunuldu (guncellendi)",
            summary="",                       # bos -> dolu text ezilmemeli
            image_url="",                     # bos -> dolu gorsel ezilmemeli
            source_instance="nitter.b.example",
            status_id="1876543210123456789",
            x_account="OrnekXHesabi",
            trend_count=7,
            language="",                      # bos
            source_priority="",               # bos
            published="",
        )
        ikinci["link"] = "https://ornek.com/haber-1"  # www/sondaki slash farki
        res2 = news_cache.upsert_articles([ikinci])

        self.assertEqual(res2["added"], 0)
        self.assertEqual(res2["merged"], 1)
        self.assertEqual(res2["skipped_duplicate"], 1)
        self.assertEqual(res2["total_cached"], 1)

        kayit = self._kayit()
        # Dolu alanlar korunur
        self.assertEqual(kayit["text"], onceki["text"])
        self.assertEqual(kayit["image_url"], onceki["image_url"])
        self.assertEqual(kayit["language"], "tr")
        self.assertEqual(kayit["source_priority"], "high")
        self.assertEqual(kayit["published_at"], onceki["published_at"])
        # Yeni dolu alanlar eklenir
        self.assertEqual(kayit["source_instance"], "nitter.b.example")
        self.assertEqual(kayit["status_id"], "1876543210123456789")
        self.assertEqual(kayit["x_account"], "OrnekXHesabi")
        # Zenginlik: trend_count en buyuk deger
        self.assertEqual(kayit["trend_count"], 7)
        # Baslik kimlik alanidir: dolu mevcut deger korunur (bos ise doldurulur)
        self.assertEqual(kayit["title"], onceki["title"])

    def test_bos_alan_dolu_alani_ezmez(self):
        news_cache.upsert_articles([_full_article()])
        onceki = self._kayit()

        bos_haber = {
            "title": "",
            "link": "https://ornek.com/haber-1",
            "summary": "   ",
            "source_name": "",
            "source_priority": "",
            "language": "",
            "image_url": "",
            "rss_image_url": None,
            "image_candidates": [],
            "source_variants": [],
            "topic_fingerprint": "",
            "nitter_url": "",
            "published": "",
            "trend_count": 0,
        }
        news_cache.upsert_articles([bos_haber])
        kayit = self._kayit()

        for alan in ("title", "text", "source", "source_name", "source_priority", "language",
                     "image_url", "rss_image_url", "topic_fingerprint", "published_at",
                     "image_candidates"):
            with self.subTest(alan=alan):
                self.assertEqual(kayit[alan], onceki[alan])
        # can_scrape_image politika bayragi: bool oldugu icin korunur
        self.assertTrue(kayit["can_scrape_image"])
        # trend_count: 0 daha zengin degil, mevcut deger korunur
        self.assertEqual(kayit["trend_count"], onceki["trend_count"])

    def test_icerik_daha_zengin_gelen_degerle_guncellenir(self):
        haber = _full_article(summary="Kisa ozet.")
        news_cache.upsert_articles([haber])
        self.assertEqual(self._kayit()["text"], "Kisa ozet.")

        # Gelen icerik daha uzun/zengin: text ve summary guncellenir.
        uzun = ("Uretici yeni modelin fiyatini, menzilini ve satis tarihini acikladi. "
                "Ayrica batarya garantisi ve sarj sureleri de paylasildi.")
        news_cache.upsert_articles([_full_article(summary=uzun)])
        kayit = self._kayit()
        self.assertEqual(kayit["text"], uzun)
        self.assertEqual(kayit["summary"], uzun)

        # Daha kisa gelen icerik mevcut zengin degeri ezmez.
        news_cache.upsert_articles([_full_article(summary="Kisa.")])
        self.assertEqual(self._kayit()["text"], uzun)

    def test_yapisal_alanlar_ve_x_hesap_bilgisi_korunur(self):
        ilk = _full_article(can_scrape_image=False)
        ilk["x_account_info"] = {"handle": "OrnekX", "followers": 1000}
        news_cache.upsert_articles([ilk])

        ikinci = _full_article(can_scrape_image=True)  # ayar farkli gelse de ezilmez
        ikinci["x_account_info"] = {"handle": "OrnekX", "verified": True}
        news_cache.upsert_articles([ikinci])

        kayit = self._kayit()
        self.assertFalse(kayit["can_scrape_image"], msg="kaynak ayari korunmali")
        self.assertEqual(
            kayit["x_account_info"],
            {"handle": "OrnekX", "verified": True, "followers": 1000},
        )

    def test_liste_birlestirme_tekrarsiz_ve_kayipsiz(self):
        ilk = _full_article(image_candidates=[
            "https://cdn.ornek.com/a.jpg",
            "https://cdn.ornek.com/b.jpg",
        ])
        ilk["source_variants"] = [
            {"url": "https://kaynak-b.example/haber", "title": ilk["title"], "source": "Kaynak B"},
        ]
        news_cache.upsert_articles([ilk])

        ikinci = _full_article(image_candidates=[
            "https://cdn.ornek.com/b.jpg",        # mevcut aday tekrar
            "https://cdn.ornek.com/c.jpg",        # yeni aday
            "https://cdn.ornek.com/c.jpg",        # ayni turda tekrar
        ])
        ikinci["source_variants"] = [
            {"url": "https://kaynak-b.example/haber", "title": ilk["title"], "source": "Kaynak B"},
            {"url": "https://kaynak-c.example/haber", "title": ilk["title"], "source": "Kaynak C"},
        ]
        news_cache.upsert_articles([ikinci])
        kayit = self._kayit()

        self.assertEqual(
            kayit["image_candidates"],
            ["https://cdn.ornek.com/a.jpg", "https://cdn.ornek.com/b.jpg", "https://cdn.ornek.com/c.jpg"],
            msg="mevcut adaylar oncelik sirasiyla korunur, yeni adaylar sona eklenir",
        )
        self.assertEqual(
            [v["url"] for v in kayit["source_variants"]],
            ["https://kaynak-b.example/haber", "https://kaynak-c.example/haber"],
        )
        self.assertTrue(
            all(set(v) == {"url", "title", "source"} for v in kayit["source_variants"]),
            msg="varyant sozlesmesi (url/title/source) korunmali",
        )

    def test_source_variants_fetch_sozlesmesiyle_uyumlu(self):
        ilk = _full_article()
        # agent_fetcher.remove_duplicates cikitisi: temsilcinin kendi URL'si
        # varyant listesinde yer almaz.
        ilk["source_variants"] = [
            {"url": "https://kaynak-b.example/haber", "title": ilk["title"], "source": "Kaynak B"},
        ]
        news_cache.upsert_articles([ilk])
        kayit = self._kayit()
        self.assertNotIn(
            "https://www.ornek.com/haber-1/",
            [v["url"] for v in kayit["source_variants"]],
        )



class GorselKaynakCiftiTestleri(_GeciciCache):
    """Duzeltme 1: image_url + image_source tutarli birlestirilir.

    `none` gercek bir gorsel kaynagi degildir; `article` kaynagi `rss`'ten
    daha iyidir ve gorsel URL'si ile kaynagi BIRLIKTE guncellenir.
    """

    def test_none_kaynagi_gercek_kaynak_gibi_ele_alinmaz(self):
        # Ilk kayit: gorsel yok -> image_url bos, kaynak "none"
        news_cache.upsert_articles([_full_article(
            image_url="", rss_image_url="", image_source="none", image_candidates=[],
        )])
        ilk = self._kayit()
        self.assertEqual(ilk["image_url"], "")
        self.assertEqual(ilk["image_source"], "none")

        # Ayni haber tekrar gelir: gorsel + kaynak "rss" -> CIFT birlikte guncellenir
        res = news_cache.upsert_articles([_full_article(image_source="rss")])
        self.assertEqual(res["merged"], 1)
        kayit = self._kayit()
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/gorsel-1.jpg")
        self.assertEqual(kayit["image_source"], "rss")

    def test_article_kaynagi_rss_uzerine_yukseltilir(self):
        news_cache.upsert_articles([_full_article(
            image_url="https://cdn.ornek.com/rss.jpg",
            image_source="rss",
            image_candidates=["https://cdn.ornek.com/rss.jpg"],
        )])
        news_cache.upsert_articles([_full_article(
            image_url="https://cdn.ornek.com/makale.jpg",
            image_source="article",
            image_candidates=[
                "https://cdn.ornek.com/makale.jpg",
                "https://cdn.ornek.com/rss.jpg",
            ],
        )])
        kayit = self._kayit()
        self.assertEqual(kayit["image_source"], "article")
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/makale.jpg")

    def test_daha_zayif_kaynak_daha_iyisini_ezmez(self):
        news_cache.upsert_articles([_full_article(
            image_url="https://cdn.ornek.com/makale.jpg", image_source="article",
        )])
        # Sonraki tur yalnizca RSS gorseli getirir (donusum/tutarsizlik senaryosu)
        news_cache.upsert_articles([_full_article(
            image_url="https://cdn.ornek.com/rss.jpg", image_source="rss",
        )])
        kayit = self._kayit()
        self.assertEqual(kayit["image_source"], "article")
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/makale.jpg")

    def test_ayni_kaynakta_bos_url_dolu_urlu_ezmez(self):
        news_cache.upsert_articles([_full_article(image_source="rss")])
        news_cache.upsert_articles([_full_article(
            image_url="", image_source="rss", image_candidates=[],
        )])
        kayit = self._kayit()
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/gorsel-1.jpg")
        self.assertEqual(kayit["image_source"], "rss")

    def test_gorsel_varken_kaynak_none_olamaz(self):
        # Tutarsiz girdi: gorsel var ama kaynak "none" / bos
        for kaynak in ("none", ""):
            with self.subTest(kaynak=kaynak):
                news_cache.upsert_articles([_full_article(image_source=kaynak)])
                kayit = self._kayit()
                self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/gorsel-1.jpg")
                self.assertNotEqual(kayit["image_source"], "none")
                self.assertEqual(kayit["image_source"], "unknown")

    def test_gorsel_yokken_kaynak_none_kalir(self):
        haber = _full_article(image_url="", image_source="rss", image_candidates=[],
                             rss_image_url="")
        news_cache.upsert_articles([haber])
        kayit = self._kayit()
        self.assertEqual(kayit["image_url"], "")
        self.assertEqual(kayit["image_source"], "none")

    def test_gorsel_kaynagi_kalite_sirasi(self):
        # Acik kural: article > rss > none (bos)
        self.assertGreater(
            news_cache._image_source_quality("article"),
            news_cache._image_source_quality("rss"),
        )
        self.assertGreater(news_cache._image_source_quality("rss"),
                           news_cache._image_source_quality("none"))
        self.assertEqual(news_cache._image_source_quality("none"), 0)
        self.assertEqual(news_cache._image_source_quality(""), 0)


class GorselAdayiTekrarTestleri(_GeciciCache):
    """Duzeltme 2: gorsel URL'lerinde sorgu parametreleri silinmez."""

    def test_farkli_width_surumleri_ayni_sayilmaz(self):
        news_cache.upsert_articles([_full_article(image_candidates=[
            "https://cdn.ornek.com/gorsel.jpg?width=640",
            "https://cdn.ornek.com/gorsel.jpg?width=1280",
        ])])
        kayit = self._kayit()
        self.assertEqual(
            kayit["image_candidates"],
            ["https://cdn.ornek.com/gorsel.jpg?width=640",
             "https://cdn.ornek.com/gorsel.jpg?width=1280"],
            msg="farkli gorsel surumleri korunmali",
        )

    def test_sorgu_parametreleri_birlestirmede_korunur(self):
        news_cache.upsert_articles([_full_article(
            image_candidates=["https://cdn.ornek.com/gorsel.jpg?width=640"],
        )])
        news_cache.upsert_articles([_full_article(
            image_candidates=["https://cdn.ornek.com/gorsel.jpg?width=1280"],
        )])
        kayit = self._kayit()
        self.assertEqual(
            kayit["image_candidates"],
            ["https://cdn.ornek.com/gorsel.jpg?width=640",
             "https://cdn.ornek.com/gorsel.jpg?width=1280"],
        )

    def test_ayni_gorselin_gercek_tekrarlari_engellenir(self):
        news_cache.upsert_articles([_full_article(image_candidates=[
            "https://www.cdn.ornek.com/gorsel.jpg?width=640",
            "https://cdn.ornek.com/gorsel.jpg?width=640",     # www farki: ayni gorsel
            "https://cdn.ornek.com/gorsel.jpg?width=640#bolum",  # fragment: ayni gorsel
            "https://cdn.ornek.com/gorsel.jpg?width=640",     # birebir tekrar
        ])])
        kayit = self._kayit()
        self.assertEqual(len(kayit["image_candidates"]), 1)
        self.assertEqual(
            kayit["image_candidates"][0],
            "https://www.cdn.ornek.com/gorsel.jpg?width=640",
            msg="ilk (oncelikli) bicim korunur",
        )

    def test_mevcut_aday_yeniden_gelince_tekrar_eklenmez(self):
        news_cache.upsert_articles([_full_article(image_candidates=[
            "https://cdn.ornek.com/a.jpg", "https://cdn.ornek.com/b.jpg",
        ])])
        news_cache.upsert_articles([_full_article(image_candidates=[
            "https://cdn.ornek.com/b.jpg",                    # zaten var
            "https://cdn.ornek.com/b.jpg?width=1280",         # farkli surum: yeni
        ])])
        self.assertEqual(
            self._kayit()["image_candidates"],
            ["https://cdn.ornek.com/a.jpg", "https://cdn.ornek.com/b.jpg",
             "https://cdn.ornek.com/b.jpg?width=1280"],
        )

    def test_haber_url_kanoniklestirmesi_gorsel_adaylarina_uygulanmaz(self):
        # Haber URL'si icin sorgu atilir (mevcut davranis) ...
        self.assertEqual(
            news_cache.canonicalize_url("https://ornek.com/haber?utm_source=x"),
            "https://ornek.com/haber",
        )
        # ... gorsel adayinda ise sorgu korunur.
        self.assertEqual(
            news_cache._image_candidate_marker("https://cdn.ornek.com/g.jpg?width=640&q=70"),
            "https://cdn.ornek.com/g.jpg?width=640&q=70",
        )
        self.assertNotEqual(
            news_cache._image_candidate_marker("https://cdn.ornek.com/g.jpg?width=640"),
            news_cache._image_candidate_marker("https://cdn.ornek.com/g.jpg?width=1280"),
        )
        # Sema/host buyuk-kucuk harf ve varsayilan port farki normalize edilir.
        self.assertEqual(
            news_cache._image_candidate_marker("HTTPS://CDN.ornek.com:443/g.jpg?width=640"),
            "https://cdn.ornek.com/g.jpg?width=640",
        )



class TuketiciUyumluluguTestleri(_GeciciCache):
    """Denetim: `unknown` gercek gorsel kaynagi degildir; none/bos/unknown tutarli.

    Tuketiciler (agents/agent_publisher._prefer_text_only_on_fallback,
    agents/image_utils._SOURCE_SCORE_BONUS, agents/agent_image, tools/olcum)
    yalnizca `no_image`/`fallback` degerlerinde gorseli atar; kaynak bilgisi
    eksik oldugunda (`unknown`) gorsel yine kullanilir. Bu testler haber
    havuzunun bu sozlesmeyi bozmadigini dogrular.
    """

    def test_unknown_gercek_kaynak_gibi_degerlendirilmez(self):
        # `unknown` kaynak bilgisinin eksik oldugunu gosterir: kalite 0 (none/bos gibi).
        self.assertEqual(news_cache._image_source_quality("unknown"), 0)
        self.assertEqual(news_cache._image_source_quality("UNKNOWN"), 0)
        self.assertEqual(news_cache._image_source_quality("none"), 0)
        self.assertEqual(news_cache._image_source_quality(""), 0)
        # Bilinen gercek kaynaklar `unknown`'dan kesinlikle daha iyidir.
        self.assertGreater(news_cache._image_source_quality("rss"),
                           news_cache._image_source_quality("unknown"))
        self.assertGreater(news_cache._image_source_quality("article"),
                           news_cache._image_source_quality("unknown"))

    def test_unknown_kaynagi_rss_ile_zenginlesir(self):
        # Kaynak bilinmiyor (unknown) -> bos/none gibi ele alinir, gorsel korunur.
        news_cache.upsert_articles([_full_article(
            image_url="https://cdn.ornek.com/bilinmeyen.jpg", image_source="unknown",
        )])
        ilk = self._kayit()
        self.assertEqual(ilk["image_url"], "https://cdn.ornek.com/bilinmeyen.jpg")
        self.assertEqual(ilk["image_source"], "unknown")

        # Gercek kaynak bilgisi gelince cift birlikte guncellenir (mevcut cod'ta
        # unknown "rss" kademesinde oldugu icin bu guncelleme YAPILMIYORDU).
        news_cache.upsert_articles([_full_article(image_source="rss")])
        kayit = self._kayit()
        self.assertEqual(kayit["image_source"], "rss")
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/gorsel-1.jpg")

    def test_none_bos_unknown_karsilastirmasi(self):
        # none (gorsel yok) / bos / unknown ayni sekilde "gercek kaynak yok" demektir
        # ve gelen gercek kaynak karsisinda ezilir. Her durum ayri haberde test
        # edilir ki kayitlar birbirini etkilemesin.
        durumlar = (
            ("none", "", "https://ornek.com/a", "none"),
            ("", "", "https://ornek.com/b", "none"),          # gorsel yok -> "none"
            ("unknown", "https://cdn.ornek.com/x.jpg", "https://ornek.com/c", "unknown"),
        )
        for kaynak, url, link, beklenen_kaynak in durumlar:
            with self.subTest(kaynak=kaynak, url=url):
                news_cache.upsert_articles([_full_article(
                    link=link, image_url=url, image_source=kaynak,
                    image_candidates=[], rss_image_url="",
                )])
                kayit = news_cache.load_cache()["items"][news_cache.make_canonical_key({"link": link})]
                self.assertEqual(kayit["image_source"], beklenen_kaynak)

                # Gercek kaynak + gorsel gelince cift birlikte guncellenir.
                news_cache.upsert_articles([_full_article(link=link, image_source="rss")])
                kayit = news_cache.load_cache()["items"][news_cache.make_canonical_key({"link": link})]
                self.assertEqual(kayit["image_source"], "rss")
                self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/gorsel-1.jpg")

    def test_gercek_kaynak_unknown_ile_ezilmez(self):
        news_cache.upsert_articles([_full_article(image_source="rss")])
        # Sonraki tur kaynak bilgisi kaybolur (unknown) ve farkli gorsel gelir:
        # dolu/gercek kaynak korunur, cift celismez.
        news_cache.upsert_articles([_full_article(
            image_url="https://cdn.ornek.com/baska.jpg", image_source="unknown",
        )])
        kayit = self._kayit()
        self.assertEqual(kayit["image_source"], "rss")
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/gorsel-1.jpg")

    def test_gorsel_yok_degerleri_anlamini_korur(self):
        """`no_image`/`fallback` yayinlama kararini tasir; havuz bunlari 'none'a cevirmez."""
        from agents.agent_publisher import _prefer_text_only_on_fallback

        for gorsel_yok in ("no_image", "fallback"):
            with self.subTest(kaynak=gorsel_yok):
                haber = _full_article(
                    link=f"https://ornek.com/{gorsel_yok}",
                    image_url="", image_source=gorsel_yok,
                    image_candidates=[], rss_image_url="",
                )
                news_cache.upsert_articles([haber])
                kayit = list(news_cache.load_cache()["items"].values())[-1]
                self.assertEqual(kayit["image_source"], gorsel_yok)
                self.assertEqual(kayit["image_url"], "")
                # Havuz kaydi yayinlamada text-only kararini korur.
                self.assertEqual(
                    _prefer_text_only_on_fallback(kayit["image_source"], ["gorsel.jpg"]), [],
                )

        # `none` (havuzun "gorsel yok" degeri) yayinlamayi kilitlemez.
        news_cache.upsert_articles([_full_article(
            link="https://ornek.com/none", image_url="", image_source="none",
            image_candidates=[], rss_image_url="",
        )])
        none_kayit = list(news_cache.load_cache()["items"].values())[-1]
        self.assertEqual(none_kayit["image_source"], "none")
        self.assertEqual(
            _prefer_text_only_on_fallback(none_kayit["image_source"], ["gorsel.jpg"]),
            ["gorsel.jpg"],
        )

    def test_unknown_gorseli_yayinlama_tuketicisinde_engellenmez(self):
        """Haber havuzu kaydinin `image_source`'u yayin tuketicisini kilitlememeli."""
        from agents.agent_publisher import _prefer_text_only_on_fallback

        news_cache.upsert_articles([_full_article(
            image_url="https://cdn.ornek.com/gorsel-1.jpg", image_source="unknown",
        )])
        kayit = self._kayit()
        # Yayinlama yalnizca gercek "gorsel yok" degerlerinde gorseli atar.
        self.assertEqual(
            _prefer_text_only_on_fallback(kayit["image_source"], ["gorsel.jpg"]),
            ["gorsel.jpg"],
        )
        for gorsel_yok in ("no_image", "fallback"):
            self.assertEqual(_prefer_text_only_on_fallback(gorsel_yok, ["gorsel.jpg"]), [])

    def test_unknown_gorsel_puanlamasinda_kaynak_bonusu_almaz(self):
        """Gorsel puanlama `source_type` bazlidir; `unknown` bonus 0'dir (gercek kaynak degil)."""
        from agents.image_utils import _score_image_quality

        baz, baz_detay = _score_image_quality(1200, 800, 300, "unknown", 1.5)
        bos, _ = _score_image_quality(1200, 800, 300, "", 1.5)
        gercek, gercek_detay = _score_image_quality(1200, 800, 300, "rss_field", 1.5)
        self.assertEqual(baz, bos, msg="unknown ile bos kaynak ayni puanlanmali")
        self.assertLess(baz, gercek, msg="gercek kaynak bonus almali")
        self.assertIn("src_bonus=0.0", baz_detay)
        self.assertNotIn("src_bonus=0.0", gercek_detay)

    def test_olcum_kaynagi_ayri_raporlar(self):
        """tools/olcum image_source degerlerini ayri sayar (unknown/none ayrimi kaybolmaz)."""
        from tools import olcum

        loglar = [
            "Image summary: source=unknown, count=1, primary=/tmp/a.jpg",
            "Image summary: source=none, count=0, primary=",
            "Image summary: source=rss, count=2, primary=/tmp/b.jpg",
        ]
        metrik = olcum._image_source_dagilimi(loglar)
        self.assertEqual(
            metrik.deger, {"unknown": 1, "none": 1, "rss": 1},
            msg="unknown ile none ayni kovaya dusmemeli",
        )

    def test_gorsel_adaylari_tuketiciye_aynen_gecer(self):
        """Havuzdaki gorsel adaylari/URL'leri agent_image'e kayipsiz gecer."""
        from agents.image_scraper import _collect_article_candidates

        news_cache.upsert_articles([_full_article(
            image_candidates=[
                "https://cdn.ornek.com/gorsel.jpg?width=640",
                "https://cdn.ornek.com/gorsel.jpg?width=1280",
            ],
        )])
        kayit = self._kayit()
        self.assertEqual(len(kayit["image_candidates"]), 2)
        self.assertEqual(kayit["image_candidates"][0], "https://cdn.ornek.com/gorsel.jpg?width=640")

        # agent_image tarafi bu kayittan aday uretir; ilk (oncelikli) aday korunur.
        article = {
            "link": kayit["url"],
            "image_candidates": kayit["image_candidates"],
            "image_url": kayit["image_url"],
            "rss_image_url": kayit["rss_image_url"],
        }
        adaylar = _collect_article_candidates(article, 20)
        self.assertTrue(adaylar, msg="havuz kaydi gorsel adayi uretmeli")
        self.assertIn(
            "https://cdn.ornek.com/gorsel.jpg?width=640",
            [a["url"] for a in adaylar],
        )


class ZamanAlanlariTestleri(_GeciciCache):
    """Gereksinim 6: fetched_at yeni alim, published_at gercek yayin zamani."""

    def test_fetched_at_yeni_alim_published_at_yayin_zamani(self):
        yayin = _iso(9)
        news_cache.upsert_articles([_full_article(published=yayin)])
        onceki = self._kayit()
        self.assertEqual(onceki["published_at"], yayin)
        ilk_fetch = news_cache._parse_iso(onceki["fetched_at"])
        self.assertIsNotNone(ilk_fetch)

        news_cache.upsert_articles([_full_article(published=yayin)])
        kayit = self._kayit()

        self.assertEqual(kayit["published_at"], yayin, msg="yayin zamani degismemeli")
        yeni_fetch = news_cache._parse_iso(kayit["fetched_at"])
        self.assertIsNotNone(yeni_fetch)
        self.assertGreaterEqual(yeni_fetch, ilk_fetch)
        # Iki farkli islem degeri temsil eder: yayin > 8 saat once, alim simdiye yakin
        self.assertLess((datetime.now(timezone.utc) - yeni_fetch).total_seconds(), 120)

    def test_bos_yayin_tarihi_mevcut_degeri_silmez(self):
        yayin = _iso(5)
        news_cache.upsert_articles([_full_article(published=yayin)])
        news_cache.upsert_articles([_full_article(published="no-date")])
        self.assertEqual(self._kayit()["published_at"], yayin)

    def test_yayin_tarihi_yoksa_yenisi_yazilir(self):
        haber = _full_article()
        haber.pop("published")
        news_cache.upsert_articles([haber])
        self.assertEqual(self._kayit()["published_at"], "")
        yayin = _iso(2)
        news_cache.upsert_articles([_full_article(published=yayin)])
        self.assertEqual(self._kayit()["published_at"], yayin)



class EskiKayitGorselCiftiTestleri(_GeciciCache):
    """Geriye donuk uyumluluk: eski kayitlarda gorsel cifti celiskisi.

    Eski kayitlarda `image_url` dolu iken `image_source` "none"/bos kalmis
    olabilir (alan hic yazilmamis veya birlestirme disi yazilmis). Boyle bir
    kayit yeni gorselsiz kayitla birlestirilince celiski kalici hale
    gelmemeli; `no_image`/`fallback` ise yayinci text-only anlamini korumali.
    """

    def _eski_kayit_yaz(self, **alanlar) -> str:
        """Verilen alanlarla eski (dar) bir cache kaydi yazar; key dondurur."""
        kayit = {
            "canonical_key": "url:https://ornek.com/eski",
            "title": "Eski kayit",
            "url": "https://ornek.com/eski",
            "source": "Eski Kaynak",
            "published_at": _iso(3),
            "fetched_at": _iso(2),
            "text": "Eski metin",
        }
        kayit.update(alanlar)
        veri = {"version": 1, "updated_at": kayit["fetched_at"],
                "items": {kayit["canonical_key"]: kayit}}
        Path(self.cache_path).write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")
        return kayit["canonical_key"]

    @staticmethod
    def _gorselsiz_gelen(link: str = "https://ornek.com/eski") -> dict:
        """Ayni haber, yeni turda GORSELSIZ geliyor."""
        return {
            "title": "Eski kayit", "link": link, "source_name": "Eski Kaynak",
            "published": _iso(3), "summary": "Eski metin",
            "image_url": "", "image_source": "none", "image_candidates": [],
        }

    def _birlestir(self, key: str, gelen: dict) -> dict:
        res = news_cache.upsert_articles([gelen])
        self.assertEqual(res["added"], 0)
        self.assertEqual(res["merged"], 1)
        return news_cache.load_cache()["items"][key]

    def test_eski_kayitta_image_url_dolu_image_source_none_iken_tutarli_olur(self):
        # image_source "none" / bos / alan hic yok: ucu de ayni sonucu vermeli.
        for kaynak in ("none", "", None):
            with self.subTest(image_source=kaynak):
                alanlar = {"image_url": "https://cdn.ornek.com/eski.jpg"}
                if kaynak is not None:
                    alanlar["image_source"] = kaynak
                key = self._eski_kayit_yaz(**alanlar)

                kayit = self._birlestir(key, self._gorselsiz_gelen())
                self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/eski.jpg")
                self.assertNotIn(
                    kayit["image_source"], ("none", "", "no_image", "fallback"),
                    msg="gorsel varken 'gorsel yok' degeri kalmamali",
                )
                self.assertEqual(kayit["image_source"], "unknown")

    def test_eski_kayitta_no_image_ve_fallback_text_only_anlamini_korur(self):
        """`image_url` dolu olsa bile bu degerler EZILMEZ (yayinci text-only karari)."""
        from agents.agent_publisher import _prefer_text_only_on_fallback

        for gorsel_yok in ("no_image", "fallback"):
            with self.subTest(image_source=gorsel_yok):
                link = f"https://ornek.com/eski-{gorsel_yok}"
                key = self._eski_kayit_yaz(
                    canonical_key=f"url:{link}", url=link,
                    image_url="https://cdn.ornek.com/eski.jpg", image_source=gorsel_yok,
                )
                kayit = self._birlestir(key, self._gorselsiz_gelen(link))
                # Yayinci karari korunur: gorsel yayinlanmaz (text-only).
                self.assertEqual(kayit["image_source"], gorsel_yok)
                self.assertEqual(
                    _prefer_text_only_on_fallback(kayit["image_source"], ["g.jpg"]), [],
                )
                # Havuz verisi kaybolmaz: URL kayitta kalir (aday/teshis amacli).
                self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/eski.jpg")

    def test_gorsel_yokken_no_image_ve_fallback_anlami_korunur(self):
        """Yayinci text-only karari bu degerlere bagli: bozulmamali."""
        from agents.agent_publisher import _prefer_text_only_on_fallback

        for gorsel_yok in ("no_image", "fallback"):
            with self.subTest(image_source=gorsel_yok):
                link = f"https://ornek.com/{gorsel_yok}"
                key = self._eski_kayit_yaz(
                    canonical_key=f"url:{link}", url=link,
                    image_url="", image_source=gorsel_yok,
                )
                kayit = self._birlestir(key, self._gorselsiz_gelen(link))
                self.assertEqual(kayit["image_source"], gorsel_yok)
                self.assertEqual(kayit["image_url"], "")
                self.assertEqual(
                    _prefer_text_only_on_fallback(kayit["image_source"], ["g.jpg"]), [],
                    msg="gorsel yok degeri text-only kararini korumali",
                )

    def test_eski_kayitta_rss_image_url_gercek_kaynagi_turetir(self):
        # image_url == rss_image_url -> gercek kaynak `rss`
        key = self._eski_kayit_yaz(
            image_url="https://cdn.ornek.com/a.jpg",
            rss_image_url="https://cdn.ornek.com/a.jpg",
        )
        kayit = self._birlestir(key, self._gorselsiz_gelen())
        self.assertEqual(kayit["image_source"], "rss")
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/a.jpg")

        # image_url != rss_image_url -> gercek kaynak `article`
        link2 = "https://ornek.com/eski-2"
        key2 = self._eski_kayit_yaz(
            canonical_key=f"url:{link2}", url=link2,
            image_url="https://cdn.ornek.com/makale.jpg",
            rss_image_url="https://cdn.ornek.com/rss.jpg",
        )
        kayit2 = self._birlestir(key2, self._gorselsiz_gelen(link2))
        self.assertEqual(kayit2["image_source"], "article")
        self.assertEqual(kayit2["image_url"], "https://cdn.ornek.com/makale.jpg")

    def test_eski_kayitta_gercek_kaynak_varsa_korunur(self):
        # Eski kayitta gercek kaynak + gelen gorselsiz: kaynak/URL degismemeli.
        for gercek in ("rss", "article"):
            with self.subTest(kaynak=gercek):
                link = f"https://ornek.com/{gercek}"
                key = self._eski_kayit_yaz(
                    canonical_key=f"url:{link}", url=link,
                    image_url="https://cdn.ornek.com/gercek.jpg", image_source=gercek,
                    rss_image_url="https://cdn.ornek.com/gercek.jpg",
                )
                kayit = self._birlestir(key, self._gorselsiz_gelen(link))
                self.assertEqual(kayit["image_source"], gercek)
                self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/gercek.jpg")

    def test_eski_kayit_celiskisi_gelen_article_ile_duzelir(self):
        # Eski kayit: URL var, kaynak "none". Gelen: daha iyi kaynak (article).
        key = self._eski_kayit_yaz(
            image_url="https://cdn.ornek.com/eski.jpg", image_source="none",
        )
        gelen = self._gorselsiz_gelen()
        gelen.update({
            "image_url": "https://cdn.ornek.com/makale.jpg",
            "image_source": "article",
        })
        kayit = self._birlestir(key, gelen)
        self.assertEqual(kayit["image_source"], "article")
        self.assertEqual(kayit["image_url"], "https://cdn.ornek.com/makale.jpg")


class EskiKayitUyumluluguTestleri(_GeciciCache):
    """Gereksinim 7: eski kayitlar okunur, zorunlu goc/sifirlama yapilmaz."""

    def _eski_cache_yaz(self) -> dict:
        eski_kayit = {
            "canonical_key": "url:https://ornek.com/haber-1",
            "title": "Eski kayit basligi",
            "url": "https://ornek.com/haber-1",
            "source": "Eski Kaynak",
            "published_at": _iso(3),
            "fetched_at": _iso(2),
            "text": "Eski ozet metni uzun ve dolu.",
        }
        veri = {
            "version": 1,
            "updated_at": _iso(2),
            "items": {"url:https://ornek.com/haber-1": eski_kayit},
        }
        Path(self.cache_path).write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")
        return veri

    def test_eski_kayitlar_okunur_ve_dosya_kendiliginden_yeniden_yazilmaz(self):
        veri = self._eski_cache_yaz()
        onceki_icerik = Path(self.cache_path).read_text(encoding="utf-8")

        okunan = news_cache.load_cache()
        self.assertEqual(okunan["items"], veri["items"])
        self.assertEqual(
            Path(self.cache_path).read_text(encoding="utf-8"), onceki_icerik,
            msg="okuma dosyayi yeniden yazmamali (zorunlu goc yok)",
        )
        self.assertEqual(
            list(Path(self.tmpdir.name).glob("news_cache.json.corrupt.*")), [],
            msg="gecerli eski dosya karantinaya alinmamali",
        )

    def test_eski_kayit_tekrar_geldiginde_goc_eder_ve_veri_kaybi_olmaz(self):
        self._eski_cache_yaz()
        res = news_cache.upsert_articles([_full_article(
            link="https://ornek.com/haber-1",
            summary="",                       # bos: eski text korunmali
            title="Eski kayit basligi",       # ayni baslik
            published=_iso(3),
            status_id="999",
        )])
        self.assertEqual(res["added"], 0)
        kayit = self._kayit()
        # Eski veri korunur
        self.assertEqual(kayit["text"], "Eski ozet metni uzun ve dolu.")
        self.assertEqual(kayit["source"], "Eski Kaynak")
        # Yeni alanlar kademeli eklenir (tek yonlu, kayipsiz goc)
        self.assertEqual(kayit["status_id"], "999")
        self.assertEqual(kayit["image_url"], _full_article()["image_url"])

    def test_bilinmeyen_eski_alanlar_korunur(self):
        veri = self._eski_cache_yaz()
        kayit = veri["items"]["url:https://ornek.com/haber-1"]
        kayit["gelecek_alani"] = {"k": [1, 2]}
        Path(self.cache_path).write_text(json.dumps(veri, ensure_ascii=False), encoding="utf-8")

        news_cache.upsert_articles([_full_article(link="https://ornek.com/haber-1", published=_iso(3))])
        self.assertEqual(self._kayit()["gelecek_alani"], {"k": [1, 2]})


class CanonicalVeBudamaTestleri(_GeciciCache):
    """Gereksinim 1, 5: canonical duplicate + 36 saat budama korunur."""

    def test_canonical_duplicate_tek_kayit_ve_birlestirme(self):
        res = news_cache.upsert_articles([
            _full_article(link="https://www.ornek.com/haber-1/"),
            _full_article(link="https://ornek.com/haber-1"),
            _full_article(link="https://ornEK.com/haber-1/"),   # host buyuk/kucuk harf
            _full_article(link="https://ornek.com/baska-haber"),
        ])
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["merged"], 2)
        self.assertEqual(res["total_cached"], 2)
        self.assertEqual(
            set(news_cache.load_cache()["items"]),
            {"url:https://ornek.com/haber-1", "url:https://ornek.com/baska-haber"},
        )

    def test_sema_farki_mevcut_davranista_ayri_anahtar_uretir(self):
        # Mevcut canonical key davranisi korunur: sema (http/https) kanonik
        # URL'ye dahil edilmez, dolayisiyla farkli semalar ayri kayittir.
        self.assertEqual(
            news_cache.make_canonical_key({"link": "http://www.ornek.com/x/"}),
            "url:http://ornek.com/x",
        )
        self.assertNotEqual(
            news_cache.make_canonical_key({"link": "http://ornek.com/x"}),
            news_cache.make_canonical_key({"link": "https://ornek.com/x"}),
        )

    def test_canonical_key_eski_davranisi_korur(self):
        self.assertEqual(
            news_cache.make_canonical_key({"link": "https://www.ornek.com/x/"}),
            "url:https://ornek.com/x",
        )
        self.assertEqual(news_cache.make_canonical_key({"id": "abc"}), "id:abc")
        self.assertEqual(
            news_cache.make_canonical_key({"title": "Ayni  Baslik", "feed_name": "FeedA"}),
            "ts:feeda:ayni baslik",
        )
        self.assertEqual(news_cache.make_canonical_key({"title": "", "summary": "x"}), "ts::")

    def test_36_saat_budama_ve_yenilenen_haber_kalir(self):
        res = news_cache.upsert_articles([
            _full_article(link="https://ornek.com/eski", published=_iso(40)),
            _full_article(link="https://ornek.com/yeni", published=_iso(2)),
        ])
        # `added` mevcut sozlesmede budama oncesi yeni kayit sayisidir.
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["pruned"], 1)
        self.assertEqual(res["total_cached"], 1)

        # 36 saatten eski kayit, yeniden gelse bile budanir (yayin tarihi eski).
        res2 = news_cache.upsert_articles([
            _full_article(link="https://ornek.com/eski", published=_iso(40)),
        ])
        self.assertEqual(res2["pruned"], 1)
        self.assertEqual(res2["total_cached"], 1)

    def test_budama_36_saat_disinda_calismaz(self):
        news_cache.upsert_articles([
            _full_article(link="https://ornek.com/eski", published=_iso(40)),
        ], max_age_hours=10 ** 6)
        self.assertEqual(news_cache.upsert_articles([])["pruned"], 1, msg="varsayilan 36 saat uygulanir")

    def test_okunamayan_kayit_budamayi_cokertmez(self):
        veri = {
            "version": 1,
            "updated_at": _iso(1),
            "items": {
                "url:https://ornek.com/bozuk": "duz-metin-kayit",
                "url:https://ornek.com/saglam": {
                    "canonical_key": "url:https://ornek.com/saglam",
                    "title": "Saglam",
                    "url": "https://ornek.com/saglam",
                    "published_at": _iso(1),
                },
            },
        }
        Path(self.cache_path).write_text(json.dumps(veri), encoding="utf-8")
        res = news_cache.upsert_articles([])
        self.assertEqual(res["pruned"], 1)
        self.assertEqual(res["total_cached"], 1)


class BozukDosyaVeGolgeTestleri(_GeciciCache):
    """Gereksinim 8: atomik yazma, karantina ve golge collector davranisi."""

    def test_bozuk_dosya_karantinaya_alinir_ve_temiz_baslanir(self):
        Path(self.cache_path).write_text("{bozuk", encoding="utf-8")
        self.assertEqual(news_cache.load_cache()["items"], {})
        karantina = list(Path(self.tmpdir.name).glob("news_cache.json.corrupt.*"))
        self.assertEqual(len(karantina), 1)
        self.assertEqual(karantina[0].read_text(encoding="utf-8"), "{bozuk")

    def test_atomik_yazma_gecici_dosya_birakmaz(self):
        news_cache.upsert_articles([_full_article()])
        self.assertEqual(list(Path(self.tmpdir.name).glob("*.tmp.*")), [])
        json.loads(Path(self.cache_path).read_text(encoding="utf-8"))

    def test_golge_toplama_tekrar_gelen_haberi_zenginlestirir(self):
        with _no_network():
            ilk = shadow_collector.run_shadow_collect(
                articles_provider=lambda: ([_full_article()], {"S": {"status": "ok", "count": 1}})
            )
            self.assertEqual(ilk["added"], 1)

            ikinci = shadow_collector.run_shadow_collect(
                articles_provider=lambda: ([_full_article(
                    status_id="1234567890",
                    source_instance="nitter.c.example",
                    summary="",
                )], {"S": {"status": "ok", "count": 1}})
            )

        self.assertEqual(ikinci["status"], "ok")
        self.assertEqual(ikinci["fetched"], 1)
        self.assertEqual(ikinci["added"], 0)
        self.assertEqual(ikinci["skipped_duplicate"], 1)
        self.assertEqual(ikinci["merged"], 1)
        self.assertEqual(ikinci["total_cached"], 1)
        kayit = self._kayit()
        self.assertEqual(kayit["status_id"], "1234567890")
        self.assertEqual(kayit["source_instance"], "nitter.c.example")
        self.assertEqual(kayit["text"], _full_article()["summary"])
        # Olcum kaydi birlestirmeyi ayri sayac olarak tutmaz (sozlesme korunur)
        metrics = shadow_metrics.load_metrics()
        self.assertEqual(metrics["totals"]["added_total"], 1)
        self.assertEqual(metrics["totals"]["skipped_duplicate_total"], 1)


if __name__ == "__main__":
    unittest.main()
