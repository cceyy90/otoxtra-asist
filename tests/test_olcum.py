"""OTX-102: `olcum` olcum araci testleri.

Kapsam:
  - Gercek semali ornekte dogru sayilar (fixture'lar anonimlestirilmis gercek
    kayit/log bicimlerinden turetilmistir).
  - **Log satir kaliplarinin sabitlenmesi** (baz koddan cikarilmis kaliplar).
  - K-6: kaynak yoksa `OLCULEMIYOR`; **sifir yazilmaz**.
  - Her metrikte `kaynak:` etiketi.
  - Eksik/bozuk veride cokme yok.
  - Hicbir dosya yazilmaz.
  - `--son`, `--json`, `--baz` secenekleri.
"""
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tools import olcum


FIXTURE_KOK = Path(__file__).resolve().parent / "fixtures"


class _Temel(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.kok = Path(self._tmp.name)
        (self.kok / "data").mkdir()
        (self.kok / "logs").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _fixture_kopyala(self):
        (self.kok / "data" / "posted_news.json").write_text(
            (FIXTURE_KOK / "posted_news_ornek.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
        (self.kok / "logs" / "otoxtra.log").write_text(
            (FIXTURE_KOK / "log_ornek.log").read_text(encoding="utf-8"), encoding="utf-8"
        )

    def _metrik(self, ad, son=None):
        for m in olcum.olcumle(self.kok, son=son):
            if m.ad == ad:
                return m
        self.fail(f"metrik yok: {ad}")

    def _cikti(self):
        akis = io.StringIO()
        olcum.rapor_yaz(olcum.olcumle(self.kok), akis)
        return akis.getvalue()


class FixtureSayilariTestleri(_Temel):
    """Gercek semali ornekte dogru sayilar."""

    def setUp(self):
        super().setUp()
        self._fixture_kopyala()

    def test_gunluk_calisma_log_kaynagindan(self):
        metrik = self._metrik("gunluk_calisma")
        # Fixture'da 7 adet "Calisma basladi" satiri var.
        self.assertEqual(metrik.deger, 7)
        self.assertEqual(metrik.kaynak, "log")

    def test_saat_disi_atlandi(self):
        self.assertEqual(self._metrik("saat_disi_atlandi").deger, 2)

    def test_kilit_atlandi(self):
        self.assertEqual(self._metrik("kilit_atlandi").deger, 1)

    def test_tamamlanan_calisma(self):
        # 7 baslayan - (2 saat disi + 1 kilit) = 4
        self.assertEqual(self._metrik("tamamlanan_calisma").deger, 4)

    def test_zaman_asimi(self):
        self.assertEqual(self._metrik("zaman_asimi").deger, 1)

    def test_hatali_calisma(self):
        # 1 "Critical orchestrator error" (fixture'da "Beklenmeyen hata" yok)
        self.assertEqual(self._metrik("hatali_calisma").deger, 1)

    def test_atlama_nedenleri_posted_news_oncelikli(self):
        metrik = self._metrik("atlama_nedenleri")
        self.assertEqual(metrik.kaynak, "posted_news")
        self.assertEqual(metrik.deger, {"no_article_found": 3, "score_based": 2})

    def test_haber_paylasimi(self):
        metrik = self._metrik("haber_paylasimi")
        self.assertEqual(metrik.deger, 3)
        self.assertEqual(metrik.kaynak, "posted_news")

    def test_story_sayisi(self):
        metrik = self._metrik("story_sayisi")
        self.assertEqual(metrik.deger, {"instagram": 1, "facebook": 1})
        self.assertEqual(metrik.kaynak, "log")

    def test_platform_basari(self):
        metrik = self._metrik("platform_basari")
        self.assertEqual(metrik.deger["facebook_basarili"], 1)
        self.assertEqual(metrik.deger["facebook_basarisiz"], 1)
        self.assertEqual(metrik.deger["threads_hata"], 1)

    def test_image_source_dagilimi_no_image_ve_headline_ayri(self):
        metrik = self._metrik("image_source_dagilimi")
        self.assertEqual(metrik.deger, {"news": 1, "headline_card": 1, "no_image": 1})

    def test_mukerrer_paylasim_alarmi(self):
        # Fixture'da 2 numarali url iki kez gecmis.
        metrik = self._metrik("mukerrer_paylasim")
        self.assertEqual(metrik.deger, 1)
        self.assertIn("ayni url=1", metrik.not_)

    def test_telegram_paylasimi_sifir_ama_kaynak_var(self):
        metrik = self._metrik("telegram_paylasimi")
        self.assertEqual(metrik.deger, 0)
        self.assertNotEqual(metrik.kaynak, "yok")

    def test_her_metrikte_kaynak_etiketi(self):
        for metrik in olcum.olcumle(self.kok):
            with self.subTest(metrik=metrik.ad):
                self.assertIn(metrik.kaynak, ("posted_news", "log", "posted_news+log", "olay", "yok"))

    def test_kaynak_etiketi_dogru_kaynak_adi(self):
        """Her metrik kaynagini DOGRU soylemeli (hepsi 'yok' olamaz)."""
        beklenen = {
            "gunluk_calisma": "log",
            "zaman_asimi": "log",
            "story_sayisi": "log",
            "haber_paylasimi": "posted_news",
            "mukerrer_paylasim": "posted_news",
            "atlama_nedenleri": "posted_news",
        }
        for ad, kaynak in beklenen.items():
            with self.subTest(metrik=ad):
                self.assertEqual(self._metrik(ad).kaynak, kaynak)

    def test_ciktida_kaynak_etiketi_gorunur(self):
        cikti = self._cikti()
        self.assertIn("kaynak: posted_news", cikti)
        self.assertIn("kaynak: log", cikti)


class OlculemiyorTestleri(_Temel):
    """K-6: kaynak yoksa OLCULEMIYOR, sifir YAZILMAZ."""

    def test_hic_veri_yoksa_hicbir_metrik_sifir_degil(self):
        metrikler = olcum.olcumle(self.kok)
        for metrik in metrikler:
            if metrik.ad in ("token_gun",):
                continue
            with self.subTest(metrik=metrik.ad):
                self.assertEqual(metrik.deger, olcum.OLCULEMIYOR)
                self.assertEqual(metrik.kaynak, "yok")

    def test_ciktida_olculemiyor_yazar_sifir_yazmaz(self):
        cikti = self._cikti()
        self.assertIn(olcum.OLCULEMIYOR, cikti)
        # Sayisal metriklerde cifir "0" gorunmemeli
        for satir in cikti.splitlines():
            if satir.startswith(("gunluk_calisma", "haber_paylasimi", "story_sayisi", "zaman_asimi",
                                 "telegram_paylasimi", "mukerrer_paylasim", "platform_basari")):
                self.assertNotRegex(satir, r"\s0\s+kaynak:", f"kaynak yokken sifir yazilmamali: {satir}")

    def test_veri_kaynagi_uyarisi_eklenir(self):
        adlar = [m.ad for m in olcum.olcumle(self.kok)]
        self.assertIn("veri_kaynagi", adlar)

    def test_sadece_posted_news_varsa_log_metrikleri_olculemiyor(self):
        (self.kok / "data" / "posted_news.json").write_text(
            (FIXTURE_KOK / "posted_news_ornek.json").read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.assertEqual(self._metrik("zaman_asimi").deger, olcum.OLCULEMIYOR)
        self.assertEqual(self._metrik("story_sayisi").deger, olcum.OLCULEMIYOR)
        self.assertEqual(self._metrik("haber_paylasimi").deger, 3, "posted_news kaynagi calismali")

    def test_sadece_log_varsa_kayit_metrikleri_olculemiyor(self):
        (self.kok / "logs" / "otoxtra.log").write_text(
            (FIXTURE_KOK / "log_ornek.log").read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.assertEqual(self._metrik("mukerrer_paylasim").deger, olcum.OLCULEMIYOR)
        self.assertEqual(self._metrik("zaman_asimi").deger, 1, "log kaynagi calismali")


class LogKalipTestleri(unittest.TestCase):
    """Log kaliplarinin sabitlenmesi: kaliplar baz koddan cikarilmistir."""

    ORNEKLER = {
        "saat_disi": "[2026-01-05 06:00:02] [INFO] Saat 06: hedef saatlerde degil, calisma atlandi",
        "kilit_atlandi": "[2026-01-05 08:00:02] [INFO] Onceki calisma hala suruyor, bu calisma atlandi",
        "calisma_basladi": "[2026-01-05 07:00:01] [INFO] Calisma basladi: tetikleme #3",
        "zaman_asimi": "[2026-01-05 10:00:40] [ERROR] Calisma 35 dakikayi asti, durduruldu",
        "ig_story_ok": "[2026-01-05 07:04:52] [INFO] IG Story paylasim basarili: 111",
        "fb_story_ok": "[2026-01-05 07:04:53] [INFO] FB Story paylasim basarili: 222",
        "image_summary": "[2026-01-05 07:04:05] [INFO] Image summary: source=news, count=1, primary=/tmp/x.jpg",
        "fb_paylasim_ok": "[2026-01-05 07:04:54] [INFO] BASARIYLA PAYLASILDI (FB/Threads/Story akislari tamamlandi)",
        "fb_paylasim_fail": "[2026-01-05 12:00:55] [ERROR] [PUBLISH] Facebook paylasimi basarisiz!",
        "threads_hata": "[2026-01-05 12:00:56] [WARNING] Threads paylasimi hata: zaman asimi",
        "beklenmeyen_hata": "[2026-01-05 12:00:57] [ERROR] Beklenmeyen hata: bir sey",
        "orchestrator_kritik": "[2026-01-05 14:00:01] [ERROR] Critical orchestrator error: deneme",
        "haftalik_rapor": "[2026-01-05 09:00:00] [INFO] Haftalik rapor gonderildi: 2026-W01",
    }

    def test_tum_kaliplar_ornek_satiriyla_eslesir(self):
        for ad, satir in self.ORNEKLER.items():
            with self.subTest(kalp=ad):
                self.assertIsNotNone(olcum.KALIPLAR[ad].search(satir), f"{ad} kalibi eslesmedi")

    def test_facebook_sayaci_yeni_ana_gonderi_logunu_tanir(self):
        kalip = olcum.KALIPLAR["fb_paylasim_ok"]
        self.assertIsNotNone(kalip.search("[INFO] [PUBLISH] Facebook ana gonderisi yayinlandi"))
        self.assertIsNone(kalip.search("[WARNING] Kısmi yayın başarısı; platform sonuçlarını kontrol edin"))

    def test_kaliplar_tam_metni_ister(self):
        """Kalip gevsetilirse (metnin bir kismi yeterli olursa) yakalanir."""
        eksik_metinler = {
            "saat_disi": "[2026-01-05 06:00:02] [INFO] Saat 06: hedef saatlerde degil",
            "kilit_atlandi": "[2026-01-05 08:00:02] [INFO] Onceki calisma hala suruyor",
            "zaman_asimi": "[2026-01-05 10:00:40] [ERROR] Calisma 35 dakikayi asti",
            "calisma_basladi": "[2026-01-05 07:00:01] [INFO] Calisma basladi",
            "ig_story_ok": "[2026-01-05 07:04:52] [INFO] IG Story paylasim",
            "fb_paylasim_ok": "[2026-01-05 07:04:54] [INFO] BASARIYLA PAYLASILDI",
            "image_summary": "[2026-01-05 07:04:05] [INFO] Image summary: source=news",
        }
        for ad, metin in eksik_metinler.items():
            with self.subTest(kalp=ad):
                self.assertIsNone(
                    olcum.KALIPLAR[ad].search(metin),
                    f"{ad} kalibi eksik metinle eslesmemeli (kalip cok gevsek)",
                )

    def test_kaliplar_alakasiz_satirla_eslesmez(self):
        alakasiz = "[2026-01-05 09:00:00] [INFO] Yedek alindi: otoxtra-yedek-20260106.tar.gz.enc"
        for ad, kalip in olcum.KALIPLAR.items():
            with self.subTest(kalp=ad):
                self.assertIsNone(kalip.search(alakasiz), f"{ad} alakasiz satirla eslesti")

    def test_log_satir_bicimi_baz_kodla_uyumlu(self):
        """core/logger.py bicimi: [YYYY-MM-DD HH:MM:SS] [SEVIYE] mesaj"""
        satir = "[2026-01-05 07:00:01] [INFO] Calisma basladi: tetikleme #1"
        eslesme = olcum.LOG_SATIR.match(satir)
        self.assertIsNotNone(eslesme)
        self.assertEqual(eslesme.group("seviye"), "INFO")
        self.assertEqual(eslesme.group("zman") if "zman" in eslesme.groupdict() else eslesme.group("zaman"),
                         "2026-01-05 07:00:01")

    def test_gercek_runner_log_satirlari_kaliplarla_uyumlu(self):
        """core/runner.py'deki f-string'lerin urettigi metinler kaliplarla eslesir."""
        kaynak = (Path(__file__).resolve().parent.parent / "core" / "runner.py").read_text(encoding="utf-8")
        self.assertIn("hedef saatlerde degil, calisma atlandi", kaynak)
        self.assertIn("Onceki calisma hala suruyor, bu calisma atlandi", kaynak)
        self.assertIn("dakikayi asti, durduruldu", kaynak)

    def test_orchestrator_log_satirlari_kaliplarla_uyumlu(self):
        kaynak = (Path(__file__).resolve().parent.parent / "core" / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("Calisma basladi: tetikleme #", kaynak)
        self.assertIn("Publish skip:", kaynak)
        self.assertIn("Score skip:", kaynak)
        self.assertIn("Image summary: source=", kaynak)


class DayaniklilikTestleri(_Temel):
    def test_bozuk_json_cokertmez(self):
        (self.kok / "data" / "posted_news.json").write_text("{bozuk", encoding="utf-8")
        metrikler = olcum.olcumle(self.kok)
        self.assertTrue(metrikler)
        self.assertEqual(self._metrik("mukerrer_paylasim").deger, olcum.OLCULEMIYOR)

    def test_posts_liste_degilse_cokertmez(self):
        (self.kok / "data" / "posted_news.json").write_text('{"posts": "liste-degil"}', encoding="utf-8")
        self.assertEqual(self._metrik("haber_paylasimi").deger, olcum.OLCULEMIYOR)

    def test_bozuk_log_satirlari_atlanir(self):
        (self.kok / "logs" / "otoxtra.log").write_text(
            "tamamen bozuk satir\n\x00ikili veri\n[2026-01-05 07:00:01] [INFO] Calisma basladi: tetikleme #1\n",
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(self._metrik("gunluk_calisma").deger, 1)

    def test_bos_dosyalar_cokertmez(self):
        (self.kok / "data" / "posted_news.json").write_text("{}", encoding="utf-8")
        (self.kok / "logs" / "otoxtra.log").write_text("", encoding="utf-8")
        self.assertTrue(olcum.olcumle(self.kok))

    def test_story_satiri_yoksa_olculemiyor_doner(self):
        (self.kok / "logs" / "otoxtra.log").write_text(
            "[2026-01-05 07:00:01] [INFO] Calisma basladi: tetikleme #1\n", encoding="utf-8"
        )
        self.assertEqual(self._metrik("story_sayisi").deger, olcum.OLCULEMIYOR)

    def test_yalniz_story_hata_satiri_varsa_sifir_raporlanir(self):
        """Basarisiz story satiri varsa 'kaynak var, sayi 0' denir (sifir YAZILIR)."""
        (self.kok / "logs" / "otoxtra.log").write_text(
            "[2026-01-05 07:04:52] [ERROR] IG Story: Paylasim basarisiz (post_story None).\n",
            encoding="utf-8",
        )
        metrik = self._metrik("story_sayisi")
        self.assertEqual(metrik.deger, {"instagram": 0, "facebook": 0})
        self.assertEqual(metrik.kaynak, "log")
        self.assertIn("yalniz hata satiri var", metrik.not_)

    def test_weekly_skips_dict_degilse_cokertmez(self):
        (self.kok / "data" / "posted_news.json").write_text(
            '{"stats": {"weekly": {"2026-W02": {"skips": "bozuk"}}}}', encoding="utf-8"
        )
        self.assertEqual(self._metrik("atlama_nedenleri").deger, olcum.OLCULEMIYOR)


class SaltOkunurTestleri(_Temel):
    def _anlik(self):
        return {
            str(p.relative_to(self.kok)): (p.stat().st_size, int(p.stat().st_mtime))
            for p in self.kok.rglob("*")
            if p.is_file()
        }

    def test_olcum_hicbir_dosya_yazmaz(self):
        self._fixture_kopyala()
        once = self._anlik()
        with mock.patch("sys.stdout", new_callable=io.StringIO):
            olcum.main(["--kok", str(self.kok)])
            olcum.main(["--kok", str(self.kok), "--json"])
        self.assertEqual(once, self._anlik())

    def test_ciktilar_stdout_a_gider(self):
        self._fixture_kopyala()
        akis = io.StringIO()
        with redirect_stdout(akis):
            kod = olcum.main(["--kok", str(self.kok)])
        self.assertEqual(kod, 0)
        self.assertIn("gunluk_calisma", akis.getvalue())


class SecenekTestleri(_Temel):
    def setUp(self):
        super().setUp()
        self._fixture_kopyala()

    def test_son_n_log_satiri(self):
        tam = self._metrik("gunluk_calisma").deger
        # Son 5 satirda "Calisma basladi" yok -> OLCULEMIYOR degil, 0 (log var ama satir yok)
        kirpik = self._metrik("gunluk_calisma", son=5)
        self.assertEqual(tam, 7)
        self.assertNotEqual(kirpik.deger, 7)

    def test_json_cikti_gecerli(self):
        akis = io.StringIO()
        with redirect_stdout(akis):
            kod = olcum.main(["--kok", str(self.kok), "--json"])
        self.assertEqual(kod, 0)
        veri = json.loads(akis.getvalue())
        self.assertIsInstance(veri, list)
        adlar = {k["metrik"] for k in veri}
        self.assertIn("gunluk_calisma", adlar)
        for kayit in veri:
            self.assertIn("kaynak", kayit)
            self.assertIn("olculemiyor", kayit)

    def test_json_olculemiyor_bayragi(self):
        bos = Path(self._tmp.name) / "bos"
        (bos / "data").mkdir(parents=True)
        (bos / "logs").mkdir()
        akis = io.StringIO()
        with redirect_stdout(akis):
            olcum.main(["--kok", str(bos), "--json"])
        veri = json.loads(akis.getvalue())
        for kayit in veri:
            if kayit["metrik"] not in ("token_gun", "veri_kaynagi"):
                self.assertTrue(kayit["olculemiyor"], kayit["metrik"])

    def test_baz_karsilastirma(self):
        baz = self.kok / "baz.json"
        akis = io.StringIO()
        with redirect_stdout(akis):
            olcum.main(["--kok", str(self.kok), "--json"])
        baz.write_text(akis.getvalue(), encoding="utf-8")

        akis2 = io.StringIO()
        with redirect_stdout(akis2):
            olcum.main(["--kok", str(self.kok), "--baz", str(baz)])
        cikti = akis2.getvalue()
        self.assertIn("Baz karsilastirmasi:", cikti)
        self.assertIn("degismedi", cikti)

    def test_baz_dosyasi_bozuksa_cokertmez(self):
        baz = self.kok / "baz.json"
        baz.write_text("{bozuk", encoding="utf-8")
        akis = io.StringIO()
        with redirect_stdout(akis):
            kod = olcum.main(["--kok", str(self.kok), "--baz", str(baz)])
        self.assertEqual(kod, 0)
        self.assertIn("baz okunamadi", akis.getvalue())

    def test_baz_deger_degisimi_gosterilir(self):
        metrikler = [olcum.Metrik("gunluk_calisma", 99, "log")]
        baz = self.kok / "baz.json"
        baz.write_text(json.dumps([{"metrik": "gunluk_calisma", "deger": 7}]), encoding="utf-8")
        satirlar = olcum.baz_karsilastir(metrikler, baz)
        self.assertEqual(satirlar, ["gunluk_calisma             7 -> 99"])


class TokenGunTestleri(_Temel):
    def test_token_tarihi_yoksa_olculemiyor(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self._metrik("token_gun").deger, olcum.OLCULEMIYOR)

    def test_token_tarihi_varsa_gun_doner(self):
        with mock.patch.dict(
            os.environ, {"FACEBOOK_TOKEN_EXPIRES_AT": "2030-01-01T00:00:00+03:00"}, clear=True
        ):
            metrik = self._metrik("token_gun")
        self.assertIsInstance(metrik.deger, int)
        self.assertGreater(metrik.deger, 0)


if __name__ == "__main__":
    unittest.main()
