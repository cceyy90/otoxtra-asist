"""
tests/test_ops_bot.py — core/ops_bot.py: Telegram operasyon komutları.

Doğrulanan davranış:
  - Yalnızca sabit komutlar tanınır; bilinmeyen/kabuk benzeri metin hiçbir şey çalıştırmaz.
  - Yetkisiz sohbetten gelen komut yok sayılır.
  - Komut en fazla bir kez çalışır (son update_id durumu komuttan ÖNCE kaydedilir).
  - İlk başlatmada bekleyen eski komutlar yok sayılır.
  - Güncelleme başarılıysa süreç yeniden başlatma sinyali verir; "zaten güncel" vermez.
  - Bozuk durum dosyası ilk başlatma gibi davranır (eski komut çalışmaz).
  - Telegram getUpdates çağrısında offset gönderilmez (runner kuyruğu onaylanmaz).

Ağ, gerçek Telegram ve gerçek güncelleme yoktur: Telegram ve betik çağrıları sahtelenir.
Durum dosyası geçici bir dizine yönlendirilir.
"""

import json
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
        for metin in ["", "   ", "merhaba", "/rm -rf /", "/guncelle; rm -rf /", "/bash", "/shell ls",
                      "/guncelle_sil", "$(reboot)"]:
            self.assertIsNone(ops_bot.komut_coz(metin), msg=metin)


class GuvenlikTestleri(unittest.TestCase):
    def setUp(self):
        self.gecici = Path(tempfile.mkdtemp(prefix="ops-test-"))
        self.addCleanup(shutil.rmtree, self.gecici, True)
        patcher = mock.patch.object(ops_bot, "_ROOT", self.gecici)
        patcher.start()
        self.addCleanup(patcher.stop)
        (self.gecici / "data").mkdir()

    def test_yetkisiz_sohbet_yok_sayilir(self):
        updates = [_mesaj(5, "/guncelle", chat="999")]
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            son, yeniden = ops_bot.isle(updates, 0, CHAT, lambda m: None)
        calistir.assert_not_called()
        self.assertFalse(yeniden)

    def test_fotograf_ve_metin_olmayan_guncellemeler_atlanir(self):
        updates = [_foto(3), {"update_id": 4, "callback_query": {}}]
        bildirilen = []
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            son, yeniden = ops_bot.isle(updates, 0, CHAT, bildirilen.append)
        calistir.assert_not_called()
        self.assertEqual(bildirilen, [])
        self.assertEqual(son, 4)

    def test_bilinmeyen_komut_hicbir_sey_calistirmaz(self):
        updates = [_mesaj(7, "/rm -rf /home/otoxtra"), _mesaj(8, "/shell reboot")]
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            ops_bot.isle(updates, 0, CHAT, lambda m: None)
        calistir.assert_not_called()

    def test_betik_yalnizca_sabit_argumanlarla_calisir(self):
        """/guncelle ve /geri_al yalnızca sunucu/guncelle.sh'ı sabit argümanlarla çağırır."""
        with mock.patch.object(ops_bot.subprocess, "run") as calistir:
            calistir.return_value = mock.Mock(returncode=0, stdout="SONUC: ZATEN_GUNCEL\n", stderr="")
            ops_bot.komutu_calistir("guncelle", lambda m: None)
            ops_bot.komutu_calistir("geri_al", lambda m: None)
        cagrilar = [c.args[0] for c in calistir.call_args_list]
        self.assertEqual(cagrilar[0][0], "bash")
        self.assertTrue(cagrilar[0][1].endswith("sunucu/guncelle.sh"))
        self.assertEqual(cagrilar[0][2:], [])
        self.assertEqual(cagrilar[1][2:], ["--geri-al"])
        self.assertEqual(len(cagrilar), 2)


class DurumTestleri(unittest.TestCase):
    def setUp(self):
        self.gecici = Path(tempfile.mkdtemp(prefix="ops-durum-"))
        self.addCleanup(shutil.rmtree, self.gecici, True)
        patcher = mock.patch.object(ops_bot, "_ROOT", self.gecici)
        patcher.start()
        self.addCleanup(patcher.stop)
        (self.gecici / "data").mkdir()

    def test_durum_yoksa_none(self):
        self.assertIsNone(ops_bot.load_state())

    def test_bozuk_durum_none_doner(self):
        (self.gecici / "data" / "ops_telegram_state.json").write_text("{bozuk")
        self.assertIsNone(ops_bot.load_state())

    def test_durum_kaydedilir_ve_okunur(self):
        ops_bot.save_state(42)
        self.assertEqual(ops_bot.load_state(), 42)
        self.assertEqual(json.loads((self.gecici / "data" / "ops_telegram_state.json").read_text()),
                         {"son_update_id": 42})


class IsleTestleri(unittest.TestCase):
    def setUp(self):
        self.gecici = Path(tempfile.mkdtemp(prefix="ops-isle-"))
        self.addCleanup(shutil.rmtree, self.gecici, True)
        patcher = mock.patch.object(ops_bot, "_ROOT", self.gecici)
        patcher.start()
        self.addCleanup(patcher.stop)
        (self.gecici / "data").mkdir()

    def test_komut_bir_kez_calisir(self):
        """Aynı güncelleme ikinci kez gelirse (son_id ilerlemiş) tekrar çalışmaz."""
        updates = [_mesaj(10, "/surum")]
        bildir = mock.Mock()
        son, _ = ops_bot.isle(updates, 0, CHAT, bildir)
        self.assertEqual(son, 10)
        bildir.reset_mock()
        son2, _ = ops_bot.isle(updates, son, CHAT, bildir)
        self.assertEqual(son2, 10)
        bildir.assert_not_called()

    def test_durum_komut_oncesi_kaydedilir(self):
        """Komut çalışırken çökme olursa son_update_id zaten ilerlemiş olmalı (tekrar çalışmaz)."""
        durumlar = []

        def bildir(metin):
            durumlar.append(ops_bot.load_state())

        updates = [_mesaj(20, "/yardim")]
        ops_bot.isle(updates, 0, CHAT, bildir)
        self.assertEqual(durumlar[0], 20)

    def test_guncelleme_sonrasi_yeniden_baslatma_ve_kalanlar(self):
        """GUNCELLENDI: yeniden başlatma sinyali; kalan komut durumda işaretlenmez (yeni süreç işler)."""
        bildirilen = []
        updates = [_mesaj(30, "/guncelle"), _mesaj(31, "/surum")]
        with mock.patch.object(ops_bot, "_betik_calistir",
                               return_value=(0, "Güncellendi\nSURUM: aaaaaaa -> bbbbbbb\nSONUC: GUNCELLENDI\n")):
            son, yeniden = ops_bot.isle(updates, 0, CHAT, bildirilen.append)
        self.assertTrue(yeniden)
        self.assertEqual(son, 30)
        self.assertEqual(ops_bot.load_state(), 30)
        self.assertTrue(any("bbbbbbb" in m for m in bildirilen))
        self.assertFalse(any("Çalışan sürüm" in m for m in bildirilen), msg="/surum çalışmamalı")

    def test_zaten_guncel_yeniden_baslatmaz(self):
        bildirilen = []
        with mock.patch.object(ops_bot, "_betik_calistir", return_value=(0, "Yeni sürüm yok\nSONUC: ZATEN_GUNCEL\n")):
            son, yeniden = ops_bot.isle([_mesaj(40, "/guncelle")], 0, CHAT, bildirilen.append)
        self.assertFalse(yeniden)
        self.assertEqual(son, 40)
        self.assertTrue(any("Zaten güncel" in m for m in bildirilen))

    def test_testler_basarisiz_eski_surumde_kalinir(self):
        bildirilen = []
        cikti = "Testler başarısız\nFAILED (failures=1)\nSONUC: TESTLER_BASARISIZ\n"
        with mock.patch.object(ops_bot, "_betik_calistir", return_value=(2, cikti)):
            _, yeniden = ops_bot.isle([_mesaj(50, "/guncelle")], 0, CHAT, bildirilen.append)
        self.assertFalse(yeniden)
        self.assertTrue(any("ESKİ sürümde" in m for m in bildirilen))

    def test_zaman_asimi_guvenli(self):
        with mock.patch.object(ops_bot.subprocess, "run",
                               side_effect=ops_bot.subprocess.TimeoutExpired(cmd="x", timeout=1)):
            kod, cikti = ops_bot._betik_calistir([])
        self.assertNotEqual(kod, 0)
        self.assertIn("SONUC: ZAMAN_ASIMI", cikti)

    def test_geri_al_basarili_yeniden_baslatir(self):
        bildirilen = []
        with mock.patch.object(ops_bot, "_betik_calistir",
                               return_value=(0, "SURUM: bbbbbbb -> aaaaaaa\nSONUC: GERI_ALINDI\n")):
            _, yeniden = ops_bot.isle([_mesaj(60, "/geri_al")], 0, CHAT, bildirilen.append)
        self.assertTrue(yeniden)

    def test_surum_metni_salt_okunur(self):
        with mock.patch.object(ops_bot, "_git", return_value="abc1234"), \
                mock.patch.object(ops_bot.subprocess, "run") as calistir:
            metin = ops_bot.surum_metni()
        calistir.assert_not_called()
        self.assertIn("abc1234", metin)


class SecimTestleri(unittest.TestCase):
    def test_getupdates_offset_gondermez(self):
        """Offset gönderilmezse bu süreç Telegram güncellemelerini onaylamaz (runner kuyruğu güvende)."""
        with mock.patch.object(tg, "_telegram_api_get", return_value={"ok": True, "result": []}) as api:
            ops_bot._bekleyen_guncellemeler()
        args, kwargs = api.call_args
        self.assertEqual(args[0], "getUpdates")
        self.assertNotIn("offset", args[1])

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


if __name__ == "__main__":
    unittest.main()
