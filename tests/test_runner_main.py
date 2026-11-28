"""
tests/test_runner_main.py — OTX-115 (1/2): `core.runner.main()` yolu.

Kapsam (kart OTX-115): saat kapısı, kilit, zaman aşımı yolu, `--bildir`.
Korunan: B-01..B-04 (çalışma kapısı, kilit, zaman aşımı, bildirim).

İlke (plan §10.2): ÜRÜN kodu olduğu gibi çalışır. Yalnızca şu sınırlar sahtelenir:
  - AĞ: `send_telegram` (gerçek Telegram çağrısı yok)
  - SAAT: `core.helpers.get_turkey_now` (hedef saat kapısı)
  - BOT: `core.orchestrator.main` (gerçek yayın/içerik akışı çalışmaz)
  - DOSYA: kilit yolu ve log yolu geçici dizine alınır (gerçek data/ ve logs/ kullanılmaz)
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import runner


class RunnerMainTests(unittest.TestCase):
    def setUp(self):
        self.gecici = tempfile.TemporaryDirectory()
        self.addCleanup(self.gecici.cleanup)
        self.dizin = Path(self.gecici.name)
        # Kilit ve log gerçek kuruluma yazılmasın
        self.yamalar = [
            mock.patch.object(runner, "_LOCK_PATH", self.dizin / "data" / ".calisiyor.lock"),
            mock.patch.object(runner, "_LOG_PATH", self.dizin / "logs" / "otoxtra.log"),
            mock.patch.object(runner, "_setup_file_logging", lambda: None),
        ]
        for y in self.yamalar:
            y.start()
            self.addCleanup(y.stop)
        # Ortamı kirletme
        eski = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(eski)))

    def _sahte_saat(self, saat: int):
        import datetime
        return mock.patch("core.helpers.get_turkey_now",
                          return_value=datetime.datetime(2026, 11, 28, saat, 0, 0))

    def _config(self, saatler):
        return mock.patch("core.config_loader.load_config",
                          return_value={"posting": {"target_hours_tr": saatler}})

    # ------------------------------------------------------------------ #
    def test_hedef_saat_degilse_calismaz_ve_kilit_alinmaz(self):
        """B-01: hedef saat dışında çalışma atlanır; bot hiç çağrılmaz, kilit alınmaz."""
        bot = mock.Mock()
        with self._sahte_saat(10), self._config([6, 9, 21]), \
                mock.patch("core.orchestrator.main", bot):
            kod = runner.main(["--tum-test"])
        self.assertEqual(kod, 0)
        bot.assert_not_called()
        self.assertFalse((self.dizin / "data" / ".calisiyor.lock").exists(),
                         msg="hedef saat dışında kilit dosyası bile oluşmamalı")

    def test_hedef_saatte_bot_calisir(self):
        """B-01: hedef saatte bot çağrılır, kilit alınır, çıkış 0."""
        bot = mock.Mock()
        with self._sahte_saat(9), self._config([6, 9, 21]), \
                mock.patch("core.orchestrator.main", bot):
            kod = runner.main(["--tum-test"])
        self.assertEqual(kod, 0)
        bot.assert_called_once()
        self.assertTrue((self.dizin / "data" / ".calisiyor.lock").exists())

    def test_simdi_bayragi_saat_kapisini_atlar(self):
        """--simdi: hedef saat olmasa da çalışır (elle deneme)."""
        bot = mock.Mock()
        with self._sahte_saat(3), self._config([9]), \
                mock.patch("core.orchestrator.main", bot):
            kod = runner.main(["--simdi", "--tum-test"])
        self.assertEqual(kod, 0)
        bot.assert_called_once()

    def test_kilit_doluysa_calisma_atlanir_kod_0(self):
        """B-02: kilit doluysa bot çağrılmaz ve çıkış 0 (cron hatası görünmemeli)."""
        (self.dizin / "data").mkdir(parents=True, exist_ok=True)
        import fcntl
        tutamac = open(self.dizin / "data" / ".calisiyor.lock", "a+")
        self.addCleanup(tutamac.close)
        fcntl.flock(tutamac, fcntl.LOCK_EX | fcntl.LOCK_NB)

        bot = mock.Mock()
        with self._sahte_saat(9), \
                mock.patch("core.orchestrator.main", bot):
            kod = runner.main(["--simdi", "--tum-test"])
        self.assertEqual(kod, 0)
        bot.assert_not_called()

    def test_zaman_asimi_kodu_124_ve_bildirim(self):
        """B-03: BotTimeout -> çıkış 124 + bildirim; istisna yutulmaz."""
        def patlat():
            raise runner.BotTimeout("timeout")

        bildirim = mock.Mock()
        with mock.patch("core.orchestrator.main", patlat), \
                mock.patch.object(runner, "notify_failure", bildirim), \
                mock.patch.object(runner, "_DEFAULT_TIMEOUT_MINUTES", 1):
            kod = runner.main(["--simdi", "--tum-test"])
        self.assertEqual(kod, 124)
        bildirim.assert_called_once()
        self.assertIn("timeout", bildirim.call_args[0][0])

    def test_beklenmeyen_hata_kodu_1_ve_bildirim(self):
        """B-03: genel istisna -> çıkış 1 + bildirim; kilit bırakılır."""
        def patlat():
            raise ValueError("beklenmedik")

        bildirim = mock.Mock()
        with mock.patch("core.orchestrator.main", patlat), \
                mock.patch.object(runner, "notify_failure", bildirim):
            kod = runner.main(["--simdi", "--tum-test"])
        self.assertEqual(kod, 1)
        bildirim.assert_called_once()
        # Kilit bırakıldı: yeniden alınabilmeli
        yeniden = runner.acquire_lock()
        self.assertIsNotNone(yeniden, msg="hata sonrası kilit serbest kalmamış")
        yeniden.close()

    def test_cikis_kodu_bildirimi(self):
        """SystemExit(3) -> bildirim gönderilir, kod korunur."""
        def cik():
            raise SystemExit(3)

        bildirim = mock.Mock()
        with mock.patch("core.orchestrator.main", cik), \
                mock.patch.object(runner, "notify_failure", bildirim):
            kod = runner.main(["--simdi", "--tum-test"])
        self.assertEqual(kod, 3)
        bildirim.assert_called_once()
        self.assertIn("cikis_kodu_3", bildirim.call_args[0][0])

    def test_bildir_bayragi_telegram_yoksa_1_doner(self):
        """B-04: --bildir; Telegram ayarı yoksa sessizce 1 (betikler buna göre karar verir)."""
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}):
            self.assertEqual(runner.main(["--bildir", "deneme"]), 1)

    def test_bildir_bayragi_gonderilirse_0_doner(self):
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "sahte", "TELEGRAM_CHAT_ID": "sahte"}), \
                mock.patch.object(runner, "send_telegram", return_value=True) as gonder:
            self.assertEqual(runner.main(["--bildir", "deneme"]), 0)
        gonder.assert_called_once_with("deneme")

    def test_bildir_ile_bot_calismaz(self):
        """--bildir verildiğinde orchestrator hiç çağrılmaz (yalnız mesaj)."""
        bot = mock.Mock()
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "sahte", "TELEGRAM_CHAT_ID": "sahte"}), \
                mock.patch.object(runner, "send_telegram", return_value=True), \
                mock.patch("core.orchestrator.main", bot):
            runner.main(["--bildir", "deneme"])
        bot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
