"""
tests/test_ops_bot.py — core/ops_bot.py: Telegram operasyon komutları (tek getUpdates tüketicisi).

Doğrulanan davranış:
  - Yalnızca sabit komutlar tanınır; bilinmeyen/kabuk benzeri metin hiçbir şey çalıştırmaz.
  - Yetkisiz sohbetten gelen komut yok sayılır.
  - Komut, poll'dan gelen (zaten onaylanmış) güncelleme başına bir kez çalışır.
  - Güncelleme/geri alma başarılıysa yeniden başlatma sinyali verir; "zaten güncel" vermez.
  - Yeniden başlatmadan sonra aynı toplu mesajdaki kalan komutlar iptal edilir ve bildirilir.
  - ops_bot kendi getUpdates çağrısını yapmaz; tek poll platforms.telegram.ops_poll_once'tır.

Ağ, gerçek Telegram ve gerçek betik çalıştırma yoktur: Telegram ve betik çağrıları sahtelenir.
Gerçek Telegram davranışı için bkz. tests/test_telegram_tuketim.py (yerel taklit; gerçek değil).
"""

import inspect
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import ops_bot
from platforms import telegram as tg

CHAT = "111222"


def _mesaj(uid: int, metin: str, chat: str = CHAT) -> dict:
    return {"update_id": uid, "message": {"message_id": uid, "chat": {"id": int(chat)}, "text": metin}}


def _foto(uid: int, chat: str = CHAT) -> dict:
    return {"update_id": uid, "message": {"message_id": uid, "chat": {"id": int(chat)}, "photo": [{"file_id": "x"}]}}


class KomutCozumuTestleri(unittest.TestCase):
    def test_sabit_komutlar_taninir(self):
        self.assertEqual(ops_bot.komut_coz("/guncelle"), "guncelle")
        self.assertEqual(ops_bot.komut_coz("/GUNCELLE"), "guncelle")
        self.assertEqual(ops_bot.komut_coz("/guncelle@OtoBot"), "guncelle")
        self.assertEqual(ops_bot.komut_coz("  /geri_al  "), "geri_al")
        self.assertEqual(ops_bot.komut_coz("/surum"), "surum")
        self.assertEqual(ops_bot.komut_coz("/yardim"), "yardim")

    def test_bilinmeyen_metin_komut_degildir(self):
        for metin in ["", "   ", "merhaba", "/rm -rf /", "/shell", "/kuyruk", "guncelle"]:
            self.assertIsNone(ops_bot.komut_coz(metin), msg=metin)


class GuvenlikTestleri(unittest.TestCase):
    def test_yetkisiz_sohbet_yok_sayilir(self):
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            yeniden = ops_bot.isle([_mesaj(5, "/guncelle", chat="999")], CHAT, lambda m: None)
        calistir.assert_not_called()
        self.assertFalse(yeniden)

    def test_fotograf_ve_metin_olmayan_guncellemeler_atlanir(self):
        bildirilen = []
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            yeniden = ops_bot.isle([_foto(3), {"update_id": 4, "callback_query": {}}], CHAT, bildirilen.append)
        calistir.assert_not_called()
        self.assertFalse(yeniden)
        self.assertEqual(bildirilen, [])

    def test_bilinmeyen_komut_hicbir_sey_calistirmaz(self):
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            ops_bot.isle([_mesaj(7, "/rm -rf /home/otoxtra"), _mesaj(8, "/shell reboot")], CHAT, lambda m: None)
        calistir.assert_not_called()

    def test_betik_yalnizca_sabit_argumanlarla_calisir(self):
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            calistir.return_value = mock.Mock(returncode=0, stdout="SONUC: ZATEN_GUNCEL\n", stderr="")
            ops_bot.komutu_calistir("guncelle", lambda m: None)
            ops_bot.komutu_calistir("geri_al", lambda m: None)
        cagrilar = [c.args[0] for c in calistir.call_args_list]
        from sunucu.islem_agaci import YURUTUCU
        for call in calistir.call_args_list:
            self.assertFalse(call.kwargs.get('shell', False))
            self.assertNotIn('timeout', call.kwargs)  # doğrudan çocuğu öldüren dış timeout yok
            self.assertTrue(call.kwargs['start_new_session'])
        for args in cagrilar:
            self.assertEqual(args[:3], ['/usr/bin/python3', '-c', YURUTUCU])
            self.assertEqual(args[3:8], [str(ops_bot.GUNCELLEME_ZAMAN_ASIMI), '3',
                                       '--kilit-yolu', str(ops_bot._ROOT / 'data/.calisiyor.lock'), 'bash'])
            self.assertTrue(args[8].endswith('sunucu/guncelle.sh'))
        self.assertEqual(cagrilar[0][9:], [])
        self.assertEqual(cagrilar[1][9:], ['--geri-al'])
        self.assertEqual(len(cagrilar), 2)


class IsleTestleri(unittest.TestCase):
    def setUp(self):
        self.gecici = Path(tempfile.mkdtemp(prefix="ops-kok-"))
        self.addCleanup(shutil.rmtree, self.gecici, True)
        (self.gecici / "data").mkdir()
        patch = mock.patch.object(ops_bot, "_ROOT", self.gecici)
        patch.start()
        self.addCleanup(patch.stop)

    def test_komut_bir_kez_calisir(self):
        bildirilen = []
        with mock.patch.object(ops_bot, "_betik_calistir", return_value=(0, "SONUC: ZATEN_GUNCEL\n")) as betik:
            ops_bot.isle([_mesaj(10, "/guncelle")], CHAT, bildirilen.append)
        self.assertEqual(betik.call_count, 1)
        self.assertTrue(any("Zaten güncel" in m for m in bildirilen))

    def test_guncelleme_sonrasi_yeniden_baslatma_ve_kalanlar_iptal(self):
        bildirilen = []
        with mock.patch.object(ops_bot, "_betik_calistir",
                               return_value=(0, "SURUM: aaaaaaa -> bbbbbbb\nSONUC: GUNCELLENDI\n")) as betik:
            yeniden = ops_bot.isle([_mesaj(20, "/guncelle"), _mesaj(21, "/surum")], CHAT, bildirilen.append)
        self.assertTrue(yeniden)
        self.assertEqual(betik.call_count, 1)
        self.assertTrue(any("1 komut iptal" in m for m in bildirilen))

    def test_zaten_guncel_yeniden_baslatmaz(self):
        with mock.patch.object(ops_bot, "_betik_calistir", return_value=(0, "SONUC: ZATEN_GUNCEL\n")):
            yeniden = ops_bot.isle([_mesaj(30, "/guncelle")], CHAT, lambda m: None)
        self.assertFalse(yeniden)

    def test_testler_basarisiz_eski_surumde_kalinir(self):
        bildirilen = []
        cikti = "SONUC: TESTLER_BASARISIZ\n"
        with mock.patch.object(ops_bot, "_betik_calistir", return_value=(2, cikti)):
            yeniden = ops_bot.isle([_mesaj(50, "/guncelle")], CHAT, bildirilen.append)
        self.assertTrue(yeniden)
        self.assertTrue(any("ESKİ sürüme" in m for m in bildirilen))

    def test_etiketsiz_kesintide_bekleyen_gunluk_servisi_yeniden_baslatir(self):
        state = self.gecici / 'update-state'
        state.mkdir()
        (state / 'islem.json').write_text('{}')
        with mock.patch.dict(os.environ, {'OTOXTRA_GUNCELLEME_DURUMU': str(state)}), \
                mock.patch.object(ops_bot, '_betik_calistir', return_value=(-9, '')):
            self.assertTrue(ops_bot.isle([_mesaj(51, '/guncelle')], CHAT, lambda m: None))

    def test_zaman_asimi_guvenli(self):
        with mock.patch.object(ops_bot.subprocess, "run",
                               side_effect=ops_bot.subprocess.TimeoutExpired(cmd="x", timeout=1)):
            kod, cikti = ops_bot._betik_calistir([])
        self.assertNotEqual(kod, 0)
        self.assertIn("SONUC: ZAMAN_ASIMI", cikti)

    def test_geri_al_basarili_yeniden_baslatir(self):
        with mock.patch.object(ops_bot, "_betik_calistir",
                               return_value=(0, "SURUM: bbbbbbb -> aaaaaaa\nSONUC: GERI_ALINDI\n")):
            yeniden = ops_bot.isle([_mesaj(60, "/geri_al")], CHAT, lambda m: None)
        self.assertTrue(yeniden)

    def test_surum_metni_salt_okunur(self):
        with mock.patch.object(ops_bot, "_git", return_value="abc1234"), \
                mock.patch.object(ops_bot.subprocess, "run") as calistir:
            metin = ops_bot.surum_metni()
        calistir.assert_not_called()
        self.assertIn("abc1234", metin)


class TekTuketiciTestleri(unittest.TestCase):
    def setUp(self):
        self.gecici = Path(tempfile.mkdtemp(prefix="ops-kok-"))
        self.addCleanup(shutil.rmtree, self.gecici, True)
        (self.gecici / "data").mkdir()
        patch = mock.patch.object(ops_bot, "_ROOT", self.gecici)
        patch.start()
        self.addCleanup(patch.stop)

    def test_ops_bot_kendi_getupdates_cagrisini_yapmaz(self):
        """Tek getUpdates tüketicisi kuralı: ops_bot doğrudan getUpdates çağırmaz."""
        kaynak = inspect.getsource(ops_bot)
        self.assertNotIn('"getUpdates"', kaynak)
        self.assertNotIn("ops_telegram_state", kaynak)

    def test_dongu_ops_poll_once_kullanir(self):
        """Döngü platforms.telegram.ops_poll_once'ı kullanır; yeniden başlatmada 0 döner."""
        with mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": CHAT}), \
                mock.patch.object(tg, "ops_poll_once", return_value=[_mesaj(70, "/geri_al")]) as poll, \
                mock.patch.object(tg, "send_message", return_value=True), \
                mock.patch.object(ops_bot, "_betik_calistir",
                                  return_value=(0, "SONUC: GERI_ALINDI\n")):
            kod = ops_bot.dongu()
        self.assertEqual(kod, 0)
        poll.assert_called_once()

    def test_hata_bildirimi_birim_adini_icerir(self):
        with mock.patch.object(tg, "send_message", return_value=True) as gonder:
            ops_bot.hata_bildir("otoxtra-ops.service")
        metin = gonder.call_args.args[0]
        self.assertIn("otoxtra-ops.service", metin)
        self.assertIn("journalctl", metin)

    def test_main_hata_bildir_modu(self):
        with mock.patch("core.env_loader.load_env"), \
                mock.patch.object(ops_bot, "hata_bildir") as hb:
            kod = ops_bot.main(["--hata-bildir", "otoxtra-ops.service"])
        self.assertEqual(kod, 0)
        hb.assert_called_once_with("otoxtra-ops.service")


class DurumKoruma(unittest.TestCase):
    """Marker (yarıda kalan komut) ve yazım-hatası regresyonları."""

    def setUp(self):
        self.gecici = Path(tempfile.mkdtemp(prefix="ops-marker-"))
        self.addCleanup(shutil.rmtree, self.gecici, True)
        (self.gecici / "data").mkdir()
        patch = mock.patch.object(ops_bot, "_ROOT", self.gecici)
        patch.start()
        self.addCleanup(patch.stop)

    def test_basarili_komut_sonrasi_marker_silinir(self):
        with mock.patch.object(ops_bot, "_betik_calistir", return_value=(0, "SONUC: ZATEN_GUNCEL\n")):
            ops_bot.isle([_mesaj(10, "/guncelle")], CHAT, lambda m: None)
        self.assertFalse((self.gecici / "data" / "ops_komut_durumu.json").exists())

    def test_marker_yazilamazsa_komut_calismaz(self):
        bildirilen = []
        with mock.patch.object(ops_bot, "marker_yaz", return_value=False), \
                mock.patch.object(ops_bot, "_betik_calistir") as betik:
            yeniden = ops_bot.isle([_mesaj(11, "/geri_al")], CHAT, bildirilen.append)
        betik.assert_not_called()
        self.assertFalse(yeniden)
        self.assertTrue(any("başlatılamadı" in m for m in bildirilen))

    def test_yarida_kalan_komut_tekrar_calistirilmaz(self):
        """Servis komut ortasında öldü: marker kalır; yeniden başlayınca komut ÇALIŞTIRILMAZ, bildirilir."""
        with mock.patch.object(ops_bot, "_betik_calistir", side_effect=RuntimeError("olum")):
            with self.assertRaises(RuntimeError):
                ops_bot.isle([_mesaj(12, "/geri_al")], CHAT, lambda m: None)
        self.assertTrue((self.gecici / "data" / "ops_komut_durumu.json").exists())

        bildirilen = []
        with mock.patch.object(ops_bot, "_betik_calistir") as betik:
            bulundu = ops_bot.yarim_kalan_bildir(bildirilen.append)
            ikinci = ops_bot.yarim_kalan_bildir(bildirilen.append)
        betik.assert_not_called()
        self.assertTrue(bulundu)
        self.assertFalse(ikinci)
        self.assertTrue(any("yarıda kalmış" in m and "geri_al" in m for m in bildirilen))

    def test_marker_yokken_yarim_kalan_bildirimi_yok(self):
        bildirilen = []
        self.assertFalse(ops_bot.yarim_kalan_bildir(bildirilen.append))
        self.assertEqual(bildirilen, [])


class BetikCiktisiTestleri(unittest.TestCase):
    """Güncelleme çıktısı dosyaya yazılır (boru değil): servis yeniden başlasa da betik yarıda ölmez."""

    def setUp(self):
        self.gecici = Path(tempfile.mkdtemp(prefix="ops-cikti-"))
        self.addCleanup(shutil.rmtree, self.gecici, True)
        (self.gecici / "sunucu").mkdir()
        (self.gecici / "logs").mkdir()
        (self.gecici / "sunucu" / "guncelle.sh").write_text(
            "#!/usr/bin/env bash\nfor i in $(seq 1 2000); do echo satir-$i; done\necho 'SONUC: ZATEN_GUNCEL'\n")
        patch = mock.patch.object(ops_bot, "_ROOT", self.gecici)
        patch.start()
        self.addCleanup(patch.stop)

    def test_cikti_dosyaya_yazilir_ve_etiket_okunur(self):
        kod, cikti = ops_bot._betik_calistir([])
        self.assertEqual(kod, 0)
        self.assertIn("SONUC: ZATEN_GUNCEL", cikti)
        self.assertTrue((self.gecici / "logs" / "guncelle_cikti.log").exists())

    def test_boru_kullanilmaz(self):
        kaynak = inspect.getsource(ops_bot._betik_calistir)
        self.assertNotIn("capture_output", kaynak)
        self.assertNotIn("subprocess.PIPE", kaynak)

    def test_yarida_kalan_guncelleme_mesaji(self):
        bildirilen = []
        with mock.patch.object(ops_bot, "_betik_calistir", return_value=(2, "SONUC: YARIDA_KALDI\n")):
            yeniden = ops_bot.komutu_calistir("guncelle", bildirilen.append)
        self.assertTrue(yeniden)
        self.assertTrue(any("yarıda" in m for m in bildirilen))

if __name__ == "__main__":
    unittest.main()
