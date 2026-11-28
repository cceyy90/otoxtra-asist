"""OTX-101: `kontrol` saglik denetimi testleri.

Kapsam:
  - S1 yerel saglik: Python, paketler, dizinler, .env izinleri ve ZORUNLU
    anahtarlarin dolu/bos olmasi (DEGER YAZILMAZ), zamanlayici (cift -> UYARI),
    disk, saat dilimi, kod surumu, son yedek yasi, telegram_media, kilit.
  - S2 ag: yalnizca erisilebilirlik.
  - S3 kimlik: salt okunur getMe + token suresi.
  - S4 yayin kaniti: YALNIZCA kayitlardan; kayit yoksa BILINMIYOR.
  - Seviyeler KARISMAZ (S2/S3 atlandiginda S1/S4 sonucu degismez).
  - Secret sizinti testi: sahte anahtar degerleri ciktida YOK.
  - Cikis kodlari 0/1/2.

Testler gecici dizinler ve sahte sinirlar kullanir; gercek aga cikilmaz.
"""
import io
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from core import kontrol

GERCEK_ANAHTARLAR = {
    "GEMINI_API_KEY": "AIza-SAHTE-GEMINI-DEGERI",
    "GROQ_API_KEY": "gsk_SAHTE_GROQ_DEGERI",
    "OPENROUTER_API_KEY": "sk-or-SAHTE-OPENROUTER",
    "HF_API_KEY": "hf_SAHTE_HF_DEGERI",
    "FB_PAGE_ID": "100000000000001",
    "FB_ACCESS_TOKEN": "EAAB-SAHTE-FB-TOKEN",
    "THREADS_USER_ID": "200000000000002",
    "THREADS_ACCESS_TOKEN": "TH-SAHTE-THREADS-TOKEN",
    "TELEGRAM_BOT_TOKEN": "770000001:SAHTE-TELEGRAM-TOKEN",
    "TELEGRAM_CHAT_ID": "-1000000000003",
    "YEDEK_SIFRESI": "sahte-yedek-sifresi-123",
}

SAHTE_DEGERLER = [v for v in GERCEK_ANAHTARLAR.values()]


class _Temel(unittest.TestCase):
    """Gecici proje koku; tum dis sinirlar sahte."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.kok = Path(self._tmp.name)
        for alt in kontrol.GEREKLI_DIZINLER:
            (self.kok / alt).mkdir()
        self._env_yaz(GERCEK_ANAHTARLAR)
        self._ortam = mock.patch.dict(os.environ, {}, clear=True)
        self._ortam.start()
        self.addCleanup(self._ortam.stop)
        # Yerel makinenin cron/timer/git durumu testi etkilemesin.
        self._yamalar = [
            mock.patch.object(kontrol, "_CRON_YOLU", self.kok / "yok-cron"),
            mock.patch.object(kontrol, "_TIMER_YOLU", self.kok / "yok-timer"),
            mock.patch.object(kontrol, "_git_bilgi", return_value=("abc1234", False)),
        ]
        for yama in self._yamalar:
            yama.start()
            self.addCleanup(yama.stop)

    def tearDown(self):
        self._tmp.cleanup()

    # ── yardimcilar ────────────────────────────────────────────────────────
    def _env_yaz(self, anahtarlar, mod=0o600):
        yol = self.kok / ".env"
        satirlar = [f"{ad}={deger}" for ad, deger in anahtarlar.items()]
        yol.write_text("\n".join(satirlar) + "\n", encoding="utf-8")
        os.chmod(yol, mod)

    def _bul(self, satirlar, ad):
        for s in satirlar:
            if s.ad == ad:
                return s
        self.fail(f"satir bulunamadi: {ad}")

    def _etiket(self, satirlar, ad):
        return self._bul(satirlar, ad).etiket

    def _cikti(self, satirlar):
        akis = io.StringIO()
        kontrol.rapor_yaz(satirlar, akis)
        return akis.getvalue()

    def _s1(self):
        return kontrol.seviye1_yerel(self.kok, env=dict(GERCEK_ANAHTARLAR))


class Seviye1Testleri(_Temel):
    def test_saglikli_kurulumda_s1_temiz(self):
        satirlar = self._s1()
        for ad in ("python", "paketler", "dizinler", "env_izinleri", "env_anahtarlari", "kod_surumu"):
            with self.subTest(ad=ad):
                self.assertEqual(self._etiket(satirlar, ad), kontrol.OK, self._bul(satirlar, ad).mesaj)

    def test_env_izinleri_640_kabul_edilir(self):
        self._env_yaz(GERCEK_ANAHTARLAR, mod=0o640)
        satirlar = kontrol.seviye1_yerel(self.kok)
        self.assertEqual(self._etiket(satirlar, "env_izinleri"), kontrol.OK)

    def test_env_izinleri_644_hata(self):
        self._env_yaz(GERCEK_ANAHTARLAR, mod=0o644)
        satirlar = kontrol.seviye1_yerel(self.kok)
        satir = self._bul(satirlar, "env_izinleri")
        self.assertEqual(satir.etiket, kontrol.HATA)
        self.assertIn("600 veya 640", satir.mesaj)

    def test_env_izinleri_777_hata(self):
        self._env_yaz(GERCEK_ANAHTARLAR, mod=0o777)
        self.assertEqual(self._etiket(kontrol.seviye1_yerel(self.kok), "env_izinleri"), kontrol.HATA)

    def test_eksik_anahtar_adi_yazilir_degeri_yazilmaz(self):
        eksik = dict(GERCEK_ANAHTARLAR)
        eksik["TELEGRAM_BOT_TOKEN"] = ""
        eksik["YEDEK_SIFRESI"] = "   "
        self._env_yaz(eksik)
        satir = self._bul(kontrol.seviye1_yerel(self.kok), "env_anahtarlari")
        self.assertEqual(satir.etiket, kontrol.HATA)
        self.assertIn("TELEGRAM_BOT_TOKEN", satir.mesaj)
        self.assertIn("YEDEK_SIFRESI", satir.mesaj)
        for deger in SAHTE_DEGERLER:
            self.assertNotIn(deger, satir.mesaj, "anahtar DEGERI ciktiya yazilmamali")

    def test_env_dosyasi_yoksa_hata_ve_atlandi(self):
        (self.kok / ".env").unlink()
        satirlar = kontrol.seviye1_yerel(self.kok)
        self.assertEqual(self._etiket(satirlar, "env_dosyasi"), kontrol.HATA)
        self.assertEqual(self._etiket(satirlar, "env_anahtarlari"), kontrol.ATLANDI)

    def test_eksik_dizin_hata(self):
        (self.kok / "backups").rmdir()
        satir = self._bul(kontrol.seviye1_yerel(self.kok), "dizinler")
        self.assertEqual(satir.etiket, kontrol.HATA)
        self.assertIn("backups", satir.mesaj)

    def test_cift_zamanlayici_uyari(self):
        cron = self.kok / "cron"
        timer = self.kok / "timer"
        cron.write_text("", encoding="utf-8")
        timer.write_text("", encoding="utf-8")
        with mock.patch.object(kontrol, "_CRON_YOLU", cron), \
             mock.patch.object(kontrol, "_TIMER_YOLU", timer):
            satir = self._bul(kontrol.seviye1_yerel(self.kok), "zamanlayici")
        self.assertEqual(satir.etiket, kontrol.UYARI)
        self.assertIn("IKISI DE", satir.mesaj)

    def test_tek_zamanlayici_ok(self):
        cron = self.kok / "cron"
        cron.write_text("", encoding="utf-8")
        with mock.patch.object(kontrol, "_CRON_YOLU", cron):
            satir = self._bul(kontrol.seviye1_yerel(self.kok), "zamanlayici")
        self.assertEqual(satir.etiket, kontrol.OK)
        self.assertIn("cron", satir.mesaj)

    def test_zamanlayici_yoksa_uyari(self):
        self.assertEqual(self._etiket(self._s1(), "zamanlayici"), kontrol.UYARI)

    def test_disk_dusukse_hata(self):
        with mock.patch.object(kontrol.shutil, "disk_usage", return_value=mock.Mock(free=50 * 1024 ** 2)):
            satir = self._bul(kontrol.seviye1_yerel(self.kok), "disk")
        self.assertEqual(satir.etiket, kontrol.HATA)

    def test_disk_azsa_uyari(self):
        with mock.patch.object(kontrol.shutil, "disk_usage", return_value=mock.Mock(free=500 * 1024 ** 2)):
            satir = self._bul(kontrol.seviye1_yerel(self.kok), "disk")
        self.assertEqual(satir.etiket, kontrol.UYARI)

    def test_disk_bolsa_ok(self):
        with mock.patch.object(kontrol.shutil, "disk_usage", return_value=mock.Mock(free=10 * 1024 ** 3)):
            satirlar = kontrol.seviye1_yerel(self.kok, env=dict(GERCEK_ANAHTARLAR))
        self.assertEqual(self._etiket(satirlar, "disk"), kontrol.OK)

    def test_kirli_git_uyari_temiz_git_ok(self):
        with mock.patch.object(kontrol, "_git_bilgi", return_value=("abc1234", True)):
            self.assertEqual(self._etiket(kontrol.seviye1_yerel(self.kok), "kod_surumu"), kontrol.UYARI)
        with mock.patch.object(kontrol, "_git_bilgi", return_value=("abc1234", False)):
            self.assertEqual(self._etiket(kontrol.seviye1_yerel(self.kok), "kod_surumu"), kontrol.OK)
        with mock.patch.object(kontrol, "_git_bilgi", return_value=(None, None)):
            self.assertEqual(
                self._etiket(kontrol.seviye1_yerel(self.kok), "kod_surumu"), kontrol.BILINMIYOR
            )

    def test_yedek_yasi_esikleri(self):
        yedek = self.kok / "backups" / "otoxtra-yedek-20260101.tar.gz.enc"
        yedek.write_bytes(b"x")
        simdi = kontrol._simdi().timestamp()
        gercek_stat = Path.stat

        def _stat(yol, *a, **k):
            gercek = gercek_stat(yol, *a, **k)
            if Path(yol).name.endswith(".enc"):
                return mock.Mock(st_mtime=simdi - self._yas_saat * 3600, st_size=gercek.st_size)
            return gercek

        for yas, beklenen in ((1, kontrol.OK), (35, kontrol.OK), (37, kontrol.UYARI), (100, kontrol.UYARI)):
            with self.subTest(yas=yas):
                self._yas_saat = yas
                with mock.patch.object(Path, "stat", _stat):
                    satir = self._bul(kontrol.seviye1_yerel(self.kok), "son_yedek")
                self.assertEqual(satir.etiket, beklenen, satir.mesaj)

    def test_yedek_yoksa_bilinmiyor(self):
        self.assertEqual(self._etiket(self._s1(), "son_yedek"), kontrol.BILINMIYOR)

    def test_telegram_media_buyukse_uyari(self):
        medya = self.kok / "data" / "telegram_media"
        medya.mkdir(exist_ok=True)
        (medya / "buyuk.jpg").write_bytes(b"0" * (501 * 1024 * 1024))
        satir = self._bul(kontrol.seviye1_yerel(self.kok), "telegram_media")
        self.assertEqual(satir.etiket, kontrol.UYARI)
        self.assertIn("MB", satir.mesaj)

    def test_telegram_media_normal_boyutta_ok(self):
        medya = self.kok / "data" / "telegram_media"
        medya.mkdir(exist_ok=True)
        (medya / "kucuk.jpg").write_bytes(b"0" * (2 * 1024))
        self.assertEqual(self._etiket(self._s1(), "telegram_media"), kontrol.OK)

    def test_kilit_dosyasi_yoksa_olusturulmaz_ve_bilinmiyor(self):
        yol = self.kok / "data" / ".calisiyor.lock"
        self.assertFalse(yol.exists())
        satir = self._bul(kontrol.seviye1_yerel(self.kok), "kilit")
        self.assertEqual(satir.etiket, kontrol.BILINMIYOR)
        self.assertFalse(yol.exists(), "kontrol kilit dosyasi OLUSTURMAMALI")

    def test_kilit_tutuluyorsa_uyari(self):
        import fcntl

        yol = self.kok / "data" / ".calisiyor.lock"
        with open(yol, "w", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                satir = self._bul(kontrol.seviye1_yerel(self.kok), "kilit")
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        self.assertEqual(satir.etiket, kontrol.UYARI)
        self.assertIn("TUTULUYOR", satir.mesaj)

    def test_kilit_serbestse_ok(self):
        yol = self.kok / "data" / ".calisiyor.lock"
        yol.write_text("", encoding="utf-8")
        self.assertEqual(self._etiket(self._s1(), "kilit"), kontrol.OK)


class Seviye2Testleri(_Temel):
    def test_erisilebilir_hedefler_ok(self):
        satirlar = kontrol.seviye2_ag(self.kok, tls_fn=lambda h, p: (True, f"TCP+TLS OK ({h})"))
        self.assertTrue(satirlar)
        for satir in satirlar:
            self.assertEqual(satir.seviye, kontrol.S2)
            self.assertEqual(satir.etiket, kontrol.OK)
        adlar = [s.ad for s in satirlar]
        for beklenen in ("telegram", "facebook_graph", "threads", "gemini", "groq", "openrouter"):
            self.assertIn(beklenen, adlar)

    def test_erisilemeyen_hedef_hata(self):
        satirlar = kontrol.seviye2_ag(self.kok, tls_fn=lambda h, p: (False, "TCP baglanamadi"))
        self.assertEqual({s.etiket for s in satirlar}, {kontrol.HATA})

    def test_nitter_ornekleri_hedef_listesine_eklenir(self):
        import json

        (self.kok / "config" / "settings.json").write_text(
            json.dumps({"posting": {"nitter_instances": ["nitter.a", "nitter.b"]}}), encoding="utf-8"
        )
        hedefler = kontrol._nitter_hedefleri(self.kok)
        self.assertEqual([h[0] for h in hedefler], ["nitter:nitter.a", "nitter:nitter.b"])

    def test_bozuk_settings_ag_denetimini_cokertmez(self):
        (self.kok / "config" / "settings.json").write_text("{bozuk", encoding="utf-8")
        self.assertEqual(kontrol._nitter_hedefleri(self.kok), [])

    def test_gercek_tls_fonksiyonu_dns_hatasini_yakalar(self):
        ok, mesaj = kontrol._tls_erisim("boyle-bir-host-yok.invalid", 443, timeout=1)
        self.assertFalse(ok)
        self.assertIn("DNS", mesaj)


class Seviye3Testleri(_Temel):
    def test_getme_basarili(self):
        satirlar = kontrol.seviye3_kimlik(self.kok, getme_fn=lambda: (True, "getMe OK (bot=@ornek)"))
        satir = self._bul(satirlar, "telegram_getme")
        self.assertEqual(satir.etiket, kontrol.OK)
        self.assertEqual(satir.seviye, kontrol.S3)

    def test_getme_basarisiz_hata(self):
        satirlar = kontrol.seviye3_kimlik(self.kok, getme_fn=lambda: (False, "getMe basarisiz (HTTP 401)"))
        self.assertEqual(self._etiket(satirlar, "telegram_getme"), kontrol.HATA)

    def test_token_yoksa_bilinmiyor(self):
        satirlar = kontrol.seviye3_kimlik(self.kok, getme_fn=lambda: (None, "TELEGRAM_BOT_TOKEN bos"))
        self.assertEqual(self._etiket(satirlar, "telegram_getme"), kontrol.BILINMIYOR)

    def test_token_suresi_esikleri(self):
        durumlar = {
            30: kontrol.OK,
            7: kontrol.UYARI,
            -3: kontrol.HATA,
            None: kontrol.BILINMIYOR,
        }
        for gun, beklenen in durumlar.items():
            with self.subTest(gun=gun):
                with mock.patch.object(kontrol, "seviye3_kimlik", kontrol.seviye3_kimlik), \
                     mock.patch("core.helpers.get_token_remaining_days", return_value=gun):
                    satirlar = kontrol.seviye3_kimlik(self.kok, getme_fn=lambda: (True, "getMe OK"))
                self.assertEqual(self._etiket(satirlar, "fb_token_suresi"), beklenen)

    def test_getme_istisna_metni_token_sizdirmaz(self):
        """requests istisnasi URL (ve token) icerse de ciktiya yazilmaz."""
        import requests

        token = "770000001:COK-GIZLI-TOKEN"
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": token}, clear=False), \
             mock.patch.object(requests, "get", side_effect=requests.exceptions.ConnectionError(
                 f"Max retries exceeded with url: /bot{token}/getMe")):
            ok, mesaj = kontrol._telegram_getme()
        self.assertIsNone(ok)
        self.assertNotIn(token, mesaj)
        self.assertNotIn("COK-GIZLI", mesaj)


class Seviye4Testleri(_Temel):
    def test_yayin_kaydi_varsa_ok(self):
        (self.kok / "data" / "posted_news.json").write_text(
            '{"posts":[{"posted_at":"2026-01-05T09:00:00+03:00"},'
            '{"posted_at":"2026-01-06T10:00:00+03:00"}]}',
            encoding="utf-8",
        )
        satirlar = kontrol.seviye4_yayin_kaniti(self.kok)
        satir = self._bul(satirlar, "son_basarili_yayin")
        self.assertEqual(satir.etiket, kontrol.OK)
        self.assertIn("2026-01-06T10:00:00", satir.mesaj, "EN SON kayit gosterilmeli")

    def test_kayit_yoksa_bilinmiyor_sifir_yazilmaz(self):
        satirlar = kontrol.seviye4_yayin_kaniti(self.kok)
        satir = self._bul(satirlar, "son_basarili_yayin")
        self.assertEqual(satir.etiket, kontrol.BILINMIYOR)
        self.assertNotIn("0", satir.mesaj)

    def test_bos_posts_bilinmiyor(self):
        (self.kok / "data" / "posted_news.json").write_text('{"posts":[]}', encoding="utf-8")
        self.assertEqual(
            self._etiket(kontrol.seviye4_yayin_kaniti(self.kok), "son_basarili_yayin"), kontrol.BILINMIYOR
        )

    def test_bozuk_json_cokertmez(self):
        (self.kok / "data" / "posted_news.json").write_text("{bozuk", encoding="utf-8")
        satir = self._bul(kontrol.seviye4_yayin_kaniti(self.kok), "son_basarili_yayin")
        self.assertEqual(satir.etiket, kontrol.BILINMIYOR)
        self.assertIn("okunamadi", satir.mesaj)

    def test_yayin_dogrulama_uyarisi_her_zaman_yazilir(self):
        satirlar = kontrol.seviye4_yayin_kaniti(self.kok)
        not_satiri = self._bul(satirlar, "yayin_dogrulama_notu")
        self.assertEqual(not_satiri.seviye, kontrol.S4)
        self.assertIn("ANLAMINA GELMEZ", not_satiri.mesaj)


class SeviyeKarsimamaTestleri(_Temel):
    """Bir seviyenin sonucu digerini degistirmemeli."""

    def _ozet(self, satirlar, seviye):
        return [(s.ad, s.etiket) for s in satirlar if s.seviye == seviye]

    def test_ag_ve_kimlik_atlandiginda_isaretlenir(self):
        satirlar = kontrol.denetle(self.kok)
        self.assertEqual(self._etiket(satirlar, "ag"), kontrol.ATLANDI)
        self.assertEqual(self._etiket(satirlar, "kimlik"), kontrol.ATLANDI)

    def test_ag_kapaliyken_s1_ve_s4_ayni(self):
        kapali = kontrol.denetle(self.kok)
        acik = kontrol.denetle(self.kok, ag=True, kimlik=True) if False else None
        with mock.patch.object(kontrol, "seviye2_ag", return_value=[
            kontrol.Satir(kontrol.S2, "telegram", kontrol.HATA, "TCP baglanamadi")
        ]), mock.patch.object(kontrol, "seviye3_kimlik", return_value=[
            kontrol.Satir(kontrol.S3, "telegram_getme", kontrol.HATA, "getMe basarisiz")
        ]):
            acik = kontrol.denetle(self.kok, ag=True, kimlik=True)

        self.assertEqual(self._ozet(kapali, kontrol.S1), self._ozet(acik, kontrol.S1))
        self.assertEqual(self._ozet(kapali, kontrol.S4), self._ozet(acik, kontrol.S4))

    def test_s4_ag_sonucundan_bagimsiz(self):
        """Ag OK olsa bile yayin kaydi yoksa S4 BILINMIYOR kalir."""
        with mock.patch.object(kontrol, "seviye2_ag", return_value=[
            kontrol.Satir(kontrol.S2, "telegram", kontrol.OK, "TCP+TLS OK")
        ]), mock.patch.object(kontrol, "seviye3_kimlik", return_value=[
            kontrol.Satir(kontrol.S3, "telegram_getme", kontrol.OK, "getMe OK")
        ]):
            satirlar = kontrol.denetle(self.kok, ag=True, kimlik=True)
        self.assertEqual(self._etiket(satirlar, "son_basarili_yayin"), kontrol.BILINMIYOR)

    def test_ag_ok_token_gecersiz_ayri_raporlanir(self):
        """Kartin basari kriteri: 'ag OK + token gecersiz' dogru raporlanir."""
        with mock.patch.object(kontrol, "seviye2_ag", return_value=[
            kontrol.Satir(kontrol.S2, "telegram", kontrol.OK, "TCP+TLS OK")
        ]), mock.patch.object(kontrol, "seviye3_kimlik", return_value=[
            kontrol.Satir(kontrol.S3, "telegram_getme", kontrol.HATA, "getMe basarisiz (HTTP 401)")
        ]):
            satirlar = kontrol.denetle(self.kok, ag=True, kimlik=True)
        self.assertEqual(self._etiket(satirlar, "telegram"), kontrol.OK)
        self.assertEqual(self._etiket(satirlar, "telegram_getme"), kontrol.HATA)
        self.assertEqual(kontrol.cikis_kodu(satirlar), kontrol.CIKIS_HATA)

    def test_token_ok_yayin_kaydi_yok_ayri_raporlanir(self):
        """Kartin basari kriteri: 'token OK + yayin kaydi yok' dogru raporlanir."""
        with mock.patch.object(kontrol, "seviye3_kimlik", return_value=[
            kontrol.Satir(kontrol.S3, "telegram_getme", kontrol.OK, "getMe OK")
        ]):
            satirlar = kontrol.denetle(self.kok, kimlik=True)
        self.assertEqual(self._etiket(satirlar, "telegram_getme"), kontrol.OK)
        self.assertEqual(self._etiket(satirlar, "son_basarili_yayin"), kontrol.BILINMIYOR)


class CikisKoduTestleri(_Temel):
    def test_temiz_cikis_0(self):
        satirlar = [kontrol.Satir(kontrol.S1, "x", kontrol.OK, "y")]
        self.assertEqual(kontrol.cikis_kodu(satirlar), 0)

    def test_uyari_cikis_1(self):
        satirlar = [
            kontrol.Satir(kontrol.S1, "x", kontrol.OK, "y"),
            kontrol.Satir(kontrol.S1, "z", kontrol.UYARI, "w"),
        ]
        self.assertEqual(kontrol.cikis_kodu(satirlar), 1)

    def test_bilinmiyor_cikis_1(self):
        satirlar = [kontrol.Satir(kontrol.S4, "x", kontrol.BILINMIYOR, "y")]
        self.assertEqual(kontrol.cikis_kodu(satirlar), 1)

    def test_hata_cikis_2_baskin(self):
        satirlar = [
            kontrol.Satir(kontrol.S1, "x", kontrol.UYARI, "y"),
            kontrol.Satir(kontrol.S1, "z", kontrol.HATA, "w"),
            kontrol.Satir(kontrol.S4, "q", kontrol.BILINMIYOR, "r"),
        ]
        self.assertEqual(kontrol.cikis_kodu(satirlar), 2)

    def test_atlandi_cikisi_etkilemez(self):
        satirlar = [
            kontrol.Satir(kontrol.S2, "ag", kontrol.ATLANDI, "verilmedi"),
            kontrol.Satir(kontrol.S1, "x", kontrol.OK, "y"),
        ]
        self.assertEqual(kontrol.cikis_kodu(satirlar), 0)


class SecretSizintiTestleri(_Temel):
    def test_tam_cikti_hicbir_anahtar_degeri_icermez(self):
        """En onemli test: saglikli kurulumun TUM ciktisinda sahte deger yok."""
        satirlar = kontrol.denetle(self.kok)
        cikti = self._cikti(satirlar)
        for deger in SAHTE_DEGERLER:
            with self.subTest(deger=deger[:6] + "..."):
                self.assertNotIn(deger, cikti)
        self.assertNotIn("SAHTE", cikti)

    def test_anahtar_adi_gorunur_deger_gorunmez(self):
        eksik = dict(GERCEK_ANAHTARLAR)
        eksik["FB_ACCESS_TOKEN"] = ""
        self._env_yaz(eksik)
        cikti = self._cikti(kontrol.denetle(self.kok))
        self.assertIn("FB_ACCESS_TOKEN", cikti)
        self.assertNotIn("EAAB-SAHTE-FB-TOKEN", cikti)

    def test_getme_hata_mesaji_token_icermez(self):
        token = "770000001:GIZLI-GETME-TOKEN"
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": token}, clear=False), \
             mock.patch("requests.get", side_effect=RuntimeError(f"boom {token}")):
            ok, mesaj = kontrol._telegram_getme()
        self.assertIsNone(ok)
        self.assertNotIn(token, mesaj)

    def test_gizli_sozluk_yazdirilmaz(self):
        """env() sozlugu dogrudan repr olarak ciktiya sizmamali."""
        cikti = self._cikti(kontrol.seviye1_yerel(self.kok))
        self.assertNotIn("TELEGRAM_BOT_TOKEN=", cikti)
        self.assertNotIn(GERCEK_ANAHTARLAR["TELEGRAM_BOT_TOKEN"], cikti)


class SaltOkunurTestleri(_Temel):
    """Kart garantisi: arac DOSYA YAZMAZ ve kilit olusturmaz."""

    def _anlik_goruntu(self):
        return {
            str(p.relative_to(self.kok)): (p.stat().st_size, int(p.stat().st_mtime))
            for p in self.kok.rglob("*")
            if p.is_file()
        }

    def test_denetle_dosya_yazmaz(self):
        once = self._anlik_goruntu()
        with mock.patch.object(kontrol, "seviye2_ag", return_value=[]), \
             mock.patch.object(kontrol, "seviye3_kimlik", return_value=[]):
            kontrol.denetle(self.kok, ag=True, kimlik=True)
        sonra = self._anlik_goruntu()
        self.assertEqual(once, sonra, "kontrol hicbir dosya yazmamali/silmemeli")

    def test_kilit_dosyasi_olusturulmaz(self):
        yol = self.kok / "data" / ".calisiyor.lock"
        kontrol.denetle(self.kok)
        self.assertFalse(yol.exists())

    def test_telegram_gonderimi_cagrilmaz(self):
        """send_message / mesaj gonderimi hicbir yoldan cagrilmamali."""
        from platforms import telegram

        with mock.patch.object(telegram, "send_message") as gonder, \
             mock.patch.object(telegram, "_telegram_api_post") as post:
            kontrol.denetle(self.kok, ag=True, kimlik=True)
        self.assertEqual(gonder.call_count, 0)
        self.assertEqual(post.call_count, 0)


class KomutSatiriTestleri(_Temel):
    def test_main_cikis_kodu_ve_cikti(self):
        argv = ["--kok", str(self.kok)]
        akis = io.StringIO()
        with redirect_stdout(akis), \
             mock.patch.object(kontrol, "_CRON_YOLU", self.kok / "yok-cron"), \
             mock.patch.object(kontrol, "_TIMER_YOLU", self.kok / "yok-timer"):
            kod = kontrol.main(argv)
        cikti = akis.getvalue()
        self.assertIn("[", cikti)
        self.assertIn("S1", cikti)
        self.assertIn("S4", cikti)
        self.assertIn(kod, (0, 1, 2))

    def test_ag_ve_kimlik_bayraklari_seviye_calistirir(self):
        with mock.patch.object(kontrol, "seviye2_ag", return_value=[
            kontrol.Satir(kontrol.S2, "telegram", kontrol.OK, "ok")
        ]) as ag, mock.patch.object(kontrol, "seviye3_kimlik", return_value=[
            kontrol.Satir(kontrol.S3, "telegram_getme", kontrol.OK, "ok")
        ]) as kimlik:
            kontrol.denetle(self.kok, ag=True, kimlik=True)
        self.assertEqual(ag.call_count, 1)
        self.assertEqual(kimlik.call_count, 1)

    def test_sarmalayici_betik_calistirilabilir(self):
        """sunucu/kontrol.sh gercekten calisir ve 0/1/2 dondurur."""
        betik = Path(__file__).resolve().parent.parent / "sunucu" / "kontrol.sh"
        self.assertTrue(betik.is_file())
        sonuc = subprocess.run(
            ["bash", str(betik), "--kok", str(self.kok)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertIn(sonuc.returncode, (0, 1, 2), sonuc.stderr)
        self.assertIn("S1", sonuc.stdout)
        for deger in SAHTE_DEGERLER:
            self.assertNotIn(deger, sonuc.stdout + sonuc.stderr)

    def test_bayat_env_gizli_deger_sizdirmaz(self):
        """`--kok` disindaki gercek .env okunmamali (yalniz verilen kok)."""
        baska = self.kok / "baska" / ".env"
        baska.parent.mkdir()
        baska.write_text("TELEGRAM_BOT_TOKEN=BASKA-KOK-GIZLI\n", encoding="utf-8")
        akis = io.StringIO()
        with redirect_stdout(akis):
            kontrol.main(["--kok", str(self.kok)])
        self.assertNotIn("BASKA-KOK-GIZLI", akis.getvalue())


if __name__ == "__main__":
    unittest.main()
