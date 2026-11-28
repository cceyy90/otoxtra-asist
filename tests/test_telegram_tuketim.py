"""
tests/test_telegram_tuketim.py — getUpdates tek tüketici / offset-onay sözleşmesi.

ÖNEMLİ DÜRÜST NOT:
  Bu testler GERÇEK Telegram'a bağlanmaz. Geliştirme ortamının Telegram API'sine erişimi yoktur.
  Yerelde, Telegram Bot API'nin belgelenmiş getUpdates semantiğini taklit eden küçük bir HTTP
  sunucusu (TELEGRAM_API_BASE ile yönlendirilir) kullanılır:
    - offset = N: update_id < N olan güncellemeler onaylanır ve bir daha dönmez.
    - offset verilmezse onaylanmamış tüm güncellemeler döner.
  Bu, kodun gerçek HTTP/JSON yolunu (requests, parametreler, hata dalları) sınar; Telegram'ın
  kendi davranışını kanıtlamaz. Gerçek doğrulama (VPS + gerçek bot) elle yapılmalıdır.

Doğrulananlar:
  - Aynı güncelleme iki kez işlenmez; offset ile onaylanır.
  - İlk başlatmada eski güncellemeler yok sayılır (onaylanır, döndürülmez).
  - Yetkisiz sohbet güncellemesi onaylanır ama döndürülmez/işlenmez.
  - Ops modunda runner getUpdates ÇAĞIRMAZ; kuyruğu (state dosyası) tüketir.
  - Fotoğraf adayı ops poll'da kuyruğa yazılır; runner aynı dosyadan görür.
  - HTTP hatasında durum değişmez (güncellemeler kaybolmaz).
"""
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from platforms import telegram as tg

TOKEN = "123456:TEST-TOKEN-NOT-REAL"
CHAT = "111222"
YABANCI = "999000"


class SahteTelegramApi:
    """Telegram getUpdates semantiğini taklit eder (gerçek Telegram DEĞİL)."""

    def __init__(self):
        self.guncellemeler: list[dict] = []
        self.getupdates_cagrilari: list[dict] = []
        self.hata_modu = False
        self.ack_yok = False  # True: sunucu offset onayını yok sayar (tekrar teslim senaryosu)

    def ekle(self, uid: int, metin: str = "", chat: str = CHAT, foto: bool = False, caption: str = ""):
        mesaj: dict = {"message_id": uid, "chat": {"id": int(chat)}}
        if foto:
            mesaj["photo"] = [{"file_id": f"fid-{uid}", "file_unique_id": f"u-{uid}", "width": 10, "height": 10}]
            if caption:
                mesaj["caption"] = caption
        else:
            mesaj["text"] = metin
        self.guncellemeler.append({"update_id": uid, "message": mesaj})

    def getupdates(self, params: dict) -> list[dict]:
        self.getupdates_cagrilari.append(dict(params))
        if "offset" in params and not self.ack_yok:
            onay = int(params["offset"])
            self.guncellemeler = [u for u in self.guncellemeler if u["update_id"] >= onay]
        limit = int(params.get("limit", 100))
        return [u for u in self.guncellemeler][:limit]


def _sunucu_baslat(api: SahteTelegramApi):
    class Isleyici(BaseHTTPRequestHandler):
        def log_message(self, *args):  # sessiz
            pass

        def do_GET(self):
            yol = urlparse(self.path)
            params = {k: v[0] for k, v in parse_qs(yol.query).items()}
            if api.hata_modu:
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":false,"error_code":500,"description":"sahte hata"}')
                return
            if yol.path.endswith("/getUpdates"):
                sonuc = api.getupdates(params)
                govde = {"ok": True, "result": sonuc}
            else:
                self.send_response(404)
                self.end_headers()
                return
            veri = json.dumps(govde).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(veri)))
            self.end_headers()
            self.wfile.write(veri)

    sunucu = HTTPServer(("127.0.0.1", 0), Isleyici)
    t = threading.Thread(target=sunucu.serve_forever, daemon=True)
    t.start()
    return sunucu


class TelegramOrtamMixin:
    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix="tgtuk-"))
        self.addCleanup(shutil.rmtree, self.kok, True)
        (self.kok / "data").mkdir()
        self.api = SahteTelegramApi()
        self.sunucu = _sunucu_baslat(self.api)
        self.addCleanup(self.sunucu.shutdown)
        self.addCleanup(self.sunucu.server_close)
        ortam = {
            "TELEGRAM_BOT_TOKEN": TOKEN,
            "TELEGRAM_CHAT_ID": CHAT,
            "TELEGRAM_API_BASE": f"http://127.0.0.1:{self.sunucu.server_port}",
        }
        patch_env = mock.patch.dict(os.environ, ortam)
        patch_env.start()
        self.addCleanup(patch_env.stop)
        patch_root = mock.patch.object(tg, "get_project_root", return_value=str(self.kok))
        patch_root.start()
        self.addCleanup(patch_root.stop)
        patch_log = mock.patch.object(tg, "log")
        patch_log.start()
        self.addCleanup(patch_log.stop)

    def _durum(self) -> dict:
        return json.loads((self.kok / "data" / "telegram_updates_state.json").read_text(encoding="utf-8"))


class TelegramTuketimTestleri(TelegramOrtamMixin, unittest.TestCase):
    def test_ilk_baslatma_eski_guncellemeleri_onaylar_ve_yok_sayar(self):
        self.api.ekle(10, "/guncelle")
        self.api.ekle(11, "/geri_al")
        self.assertEqual(tg.ops_poll_once(long_poll_seconds=0), [])
        self.assertEqual(self._durum()["last_update_id"], 11)
        self.assertEqual(tg.ops_poll_once(long_poll_seconds=0), [], msg="eski güncellemeler dönmemeli")
        self.assertEqual(self.api.getupdates_cagrilari[-1]["offset"], "12")
        self.assertEqual(self.api.guncellemeler, [], msg="eski güncellemeler sonraki offset ile onaylanmalı")

    def test_yeni_guncelleme_bir_kez_dondurulur_ve_onaylanir(self):
        self.api.ekle(10, "/surum")
        tg.ops_poll_once(long_poll_seconds=0)  # ilk başlatma: 10 onaylanır
        self.api.ekle(12, "/surum")
        ilk = tg.ops_poll_once(long_poll_seconds=0)
        self.assertEqual([u["update_id"] for u in ilk], [12])
        self.assertEqual(self._durum()["last_update_id"], 12)
        ikinci = tg.ops_poll_once(long_poll_seconds=0)
        self.assertEqual(ikinci, [], msg="onaylanan güncelleme tekrar gelmemeli")
        self.assertEqual(self.api.getupdates_cagrilari[-1]["offset"], "13")

    def test_offset_her_zaman_son_onayli_plus_bir(self):
        tg.ops_poll_once(long_poll_seconds=0)  # ilk başlatma
        for uid in (20, 21, 22):
            self.api.ekle(uid, "/yardim")
        tg.ops_poll_once(long_poll_seconds=0)
        self.assertEqual(self._durum()["last_update_id"], 22)
        self.assertEqual(self.api.getupdates_cagrilari[-1]["offset"], "1")  # son onaylı (0) + 1
        tg.ops_poll_once(long_poll_seconds=0)  # onay bir sonraki çağrının offset'iyle yapılır
        self.assertEqual(self.api.getupdates_cagrilari[-1]["offset"], "23")
        self.assertEqual(self.api.guncellemeler, [])

    def test_yetkisiz_sohbet_onaylanir_ama_dondurulmez(self):
        tg.ops_poll_once(long_poll_seconds=0)
        self.api.ekle(30, "/guncelle", chat=YABANCI)
        self.api.ekle(31, "/yardim")
        sonuc = tg.ops_poll_once(long_poll_seconds=0)
        self.assertEqual([u["update_id"] for u in sonuc], [31])
        self.assertEqual(self._durum()["last_update_id"], 31)
        self.assertEqual(tg.ops_poll_once(long_poll_seconds=0), [])
        self.assertEqual(self.api.guncellemeler, [], msg="yetkisiz de onaylanmalı")

    def test_http_hatasinda_durum_degismez(self):
        tg.ops_poll_once(long_poll_seconds=0)
        self.api.ekle(40, "/yardim")
        self.api.hata_modu = True
        onceki = self._durum()["last_update_id"]
        self.assertIsNone(tg.ops_poll_once(long_poll_seconds=0))
        self.assertEqual(self._durum()["last_update_id"], onceki, msg="hata durumunda ack yapılmamalı")
        self.api.hata_modu = False
        sonuc = tg.ops_poll_once(long_poll_seconds=0)
        self.assertEqual([u["update_id"] for u in sonuc], [40], msg="güncelleme kaybolmamalı")

    def test_ops_modunda_runner_getupdates_cagirmaz(self):
        tg.ops_poll_once(long_poll_seconds=0)  # ilk başlatma
        self.api.ekle(50, "foto yok")
        cagri_oncesi = len(self.api.getupdates_cagrilari)
        with mock.patch.dict(os.environ, {"TELEGRAM_TUKETICI": "ops"}), \
                mock.patch.object(tg, "_download_telegram_file", return_value="") as indir:
            sonuc = tg.consume_pending_shareable_content()
        self.assertIsNone(sonuc)
        self.assertEqual(len(self.api.getupdates_cagrilari), cagri_oncesi, msg="runner getUpdates çağırmamalı")
        indir.assert_not_called()

    def test_foto_adayi_ops_pollda_kuyruga_yazilir_runner_gorur(self):
        tg.ops_poll_once(long_poll_seconds=0)  # ilk başlatma
        self.api.ekle(60, foto=True, caption="Haber başlığı deneme")
        tg.ops_poll_once(long_poll_seconds=0)
        durum = self._durum()
        self.assertEqual(len(durum["pending_groups"]), 1)
        self.assertEqual(durum["pending_groups"][0]["caption"], "Haber başlığı deneme")
        self.assertEqual(durum["last_update_id"], 60)

        seen = []

        def indir(file_id, update_id, message_id):
            seen.append(file_id)
            return ""  # gerçek dosya indirme yok; yalnızca kuyruk okunduğu doğrulanır

        with mock.patch.dict(os.environ, {"TELEGRAM_TUKETICI": "ops"}), \
                mock.patch.object(tg, "_download_telegram_file", side_effect=indir), \
                mock.patch.object(tg, "_telegram_api_post", return_value=None):
            tg.consume_pending_shareable_content()
        self.assertEqual(seen, ["fid-60"], msg="runner kuyruktaki fotoğrafı görmeli")

    def test_kuyruk_komutu_ops_pollda_yanitlanir(self):
        tg.ops_poll_once(long_poll_seconds=0)  # ilk başlatma
        self.api.ekle(70, "/kuyruk")
        with mock.patch.object(tg, "send_message", return_value=True) as gonder:
            tg.ops_poll_once(long_poll_seconds=0)
        gonder.assert_called_once()

    def test_eski_offset_sozlesmesi_ops_tarafinda_kullanilir(self):
        """Ops poll, offset'siz çağrıyı yalnızca ilk başlatmada yapar."""
        self.api.ekle(80, "/yardim")
        tg.ops_poll_once(long_poll_seconds=0)
        self.assertNotIn("offset", self.api.getupdates_cagrilari[0])
        self.api.ekle(81, "/yardim")
        tg.ops_poll_once(long_poll_seconds=0)
        self.assertIn("offset", self.api.getupdates_cagrilari[1])


class GuvenlikRegresyonTestleri(TelegramOrtamMixin, unittest.TestCase):
    """Durum yazımı, bozuk durum, tekrar teslim ve yayın-yok garantileri."""

    def test_kayit_basarisizsa_komut_donmez_ve_onay_ilerlemez(self):
        tg.ops_poll_once(long_poll_seconds=0)  # ilk başlatma
        self.api.ekle(90, "/geri_al")
        with mock.patch.object(tg, "save_json", return_value=False):
            self.assertIsNone(tg.ops_poll_once(long_poll_seconds=0))
        self.assertEqual(self.api.guncellemeler[0]["update_id"], 90, msg="sunucu onaylamamalı")
        sonuc = tg.ops_poll_once(long_poll_seconds=0)  # kayıt düzelince aynı güncelleme gelir
        self.assertEqual([u["update_id"] for u in sonuc], [90])
        self.assertEqual(self.api.getupdates_cagrilari[-2]["offset"], "1")
        self.assertEqual(self.api.getupdates_cagrilari[-1]["offset"], "1")

    def test_bozuk_durum_dosyasinda_poll_yapilmaz(self):
        tg.ops_poll_once(long_poll_seconds=0)
        (self.kok / "data" / "telegram_updates_state.json").write_text("{bozuk", encoding="utf-8")
        self.api.ekle(95, "/geri_al")
        cagri = len(self.api.getupdates_cagrilari)
        self.assertIsNone(tg.ops_poll_once(long_poll_seconds=0))
        self.assertEqual(len(self.api.getupdates_cagrilari), cagri,
                         msg="bozuk durumda getUpdates çağrılmamalı (eski komutlar yeniden gelmesin)")

    def test_son_onayli_id_tekrari_yok_sayilir(self):
        tg.ops_poll_once(long_poll_seconds=0)
        self.api.ekle(100, "/yardim")
        self.assertEqual([u["update_id"] for u in tg.ops_poll_once(long_poll_seconds=0)], [100])
        self.api.ack_yok = True
        self.api.ekle(50, "/geri_al")  # eski id tekrar teslim edildi
        self.assertEqual(tg.ops_poll_once(long_poll_seconds=0), [], msg="tekrar teslim işlenmemeli")
        self.assertEqual(self._durum()["last_update_id"], 100)

    def test_foto_poll_sirasinda_yayinlanmaz(self):
        tg.ops_poll_once(long_poll_seconds=0)
        self.api.ekle(110, foto=True, caption="Deneme haberi")
        with mock.patch.object(tg, "_telegram_api_post") as post, \
                mock.patch.object(tg, "_download_telegram_file") as indir, \
                mock.patch.object(tg, "send_message") as gonder:
            tg.ops_poll_once(long_poll_seconds=0)
        post.assert_not_called()
        indir.assert_not_called()
        gonder.assert_not_called()
        self.assertEqual(len(self._durum()["pending_groups"]), 1, msg="aday kuyrukta beklemeli, yayınlanmamalı")

    def test_kuyruk_yeni_servis_oturumunda_korunur(self):
        tg.ops_poll_once(long_poll_seconds=0)
        self.api.ekle(120, foto=True, caption="Kalıcı aday")
        tg.ops_poll_once(long_poll_seconds=0)
        # "Yeniden başlatma": bellekte hiçbir şey kalmadan yeni poll/okuma
        yeni = tg._load_state()
        self.assertEqual([g["caption"] for g in yeni["pending_groups"]], ["Kalıcı aday"])
        self.assertEqual(yeni["last_update_id"], 120)
        self.assertEqual(tg.ops_poll_once(long_poll_seconds=0), [])
        self.assertEqual(len(tg._load_state()["pending_groups"]), 1)

    def test_orkestrator_ve_ajanlar_tuketici_fonksiyonlarini_cagirmaz(self):
        """Telegram'dan otomatik yayın eklenmedi (B-06): üretim yolları kuyruk tüketicisini çağırmaz."""
        kok = Path(__file__).resolve().parent.parent
        dosyalar = list((kok / "core").glob("*.py")) + list((kok / "agents").glob("*.py")) + \
            list((kok / "platforms").glob("*.py"))
        yasak = ("consume_pending_shareable_content", "finalize_consumed_shareable_content",
                 "ops_poll_once", "_consume_pending_icerik")
        for dosya in dosyalar:
            if dosya.name in ("telegram.py", "ops_bot.py"):
                continue
            metin = dosya.read_text(encoding="utf-8")
            for ad in yasak:
                self.assertNotIn(ad, metin, msg=f"{dosya.name} içinde {ad}")


if __name__ == "__main__":
    unittest.main()
