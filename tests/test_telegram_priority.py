"""OTX-113: Telegram onceligi ve manuel kuyruk karakterizasyon testleri.

Kart kapsami (B-06): `last_update_id` ilerlemesi, `pending_groups`, medya
indirme + temizleme, oncelik sirasi ve mesaj metni anlik goruntusu.

ONEMLI BULGU (OTX-113 sirasinda tespit edildi, DUZELTILMEDI):
  Plan B-06 "Telegram icerigi haftalik rapordan sonra ve gunluk limitten once
  oncelikli islenir" diyor. Mevcut kodda ise `consume_pending_shareable_content`
  ve `finalize_consumed_shareable_content` **hicbir uretim kodundan cagrilmiyor**
  (`grep` ile dogrulandi). Yani bot Telegram'a gonderilen gorsel+aciklamayi
  otomatik tuketmiyor; orchestrator'da da yalnizca "Telegram yalnizca
  operasyonel bildirimler icindir" yorumu var ve mevcut
  `tests/test_telegram_operational_only.py` bu davranisi koruyor.
  Bu kart o nedenle ONCELIK SIRASINI degil, MEVCUT davranisi kaydeder:
    (a) orchestrator Telegram icerigi tuketmez, kuyruk durumunu degistirmez;
    (b) kuyruk tuketim/kaydetme yardimcilari kendi baslarina dogru calisir.
  B-06 metni ile kod arasindaki fark `docs/baseline/...otx113` notunda ve
  raporlarda kayitli; duzeltme bu kartin kapsami disinda.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import helpers, orchestrator
from platforms import telegram
from tests.fakes.sinir import sabit_saat


class _TelegramTemel(unittest.TestCase):
    """Telegram state dosyasini gecici proje kokune tasir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.kok = Path(self._tmp.name)
        (self.kok / "data").mkdir()
        (self.kok / "queue").mkdir()
        self.state_yolu = self.kok / "data" / "telegram_updates_state.json"
        self._yamalar = [
            mock.patch.object(telegram, "get_project_root", return_value=str(self.kok)),
            # Gercek ag yok: API cagrilari varsayilan olarak bos doner.
            mock.patch.object(telegram, "_telegram_api_get", return_value=None),
            mock.patch.object(telegram, "_telegram_api_post", return_value=None),
            mock.patch.object(telegram, "_download_telegram_file", return_value=""),
        ]
        for yama in self._yamalar:
            yama.start()
            self.addCleanup(yama.stop)
        self._ortam = mock.patch.dict(
            os.environ,
            {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "4242"},
            clear=True,
        )
        self._ortam.start()
        self.addCleanup(self._ortam.stop)

    def tearDown(self):
        self._tmp.cleanup()

    # ── yardimcilar ────────────────────────────────────────────────────────
    def _state_yaz(self, last_update_id=0, pending_groups=None):
        self.state_yolu.write_text(
            json.dumps({"last_update_id": last_update_id, "pending_groups": pending_groups or []}),
            encoding="utf-8",
        )

    def _state_oku(self):
        return json.loads(self.state_yolu.read_text(encoding="utf-8"))

    @staticmethod
    def _update(update_id, file_id="file-1", caption="", media_group_id="", chat_id=4242, text=""):
        message = {
            "message_id": update_id * 10,
            "chat": {"id": chat_id},
            "photo": [{"file_id": file_id}],
        }
        if caption:
            message["caption"] = caption
        if media_group_id:
            message["media_group_id"] = media_group_id
        if text:
            message["text"] = text
        return {"update_id": update_id, "message": message}

    def _get_updates_doner(self, updates):
        return mock.patch.object(
            telegram, "_telegram_api_get", return_value={"ok": True, "result": updates}
        )


class LastUpdateIdTestleri(_TelegramTemel):
    """B-06: last_update_id ilerlemesi ve kuyruk kaydi."""

    def test_ilk_calismada_eski_guncellemeler_temizlenir(self):
        """State dosyasi yoksa: yalnizca yeni mesajlar beklenir, icerik alinmaz."""
        updates = [self._update(100, caption="eski gonderi"), self._update(101, caption="eski 2")]
        with self._get_updates_doner(updates):
            sonuc = telegram.consume_pending_shareable_content()

        self.assertIsNone(sonuc, "ilk calismada eski guncellemeler islenmemeli")
        state = self._state_oku()
        self.assertEqual(state["last_update_id"], 101)
        self.assertEqual(state["pending_groups"], [], "eski gruplar kuyruga alinmamali")

    def test_offset_son_update_id_artı_bir(self):
        """getUpdates cagrisi offset = last_update_id + 1 ile yapilir."""
        self._state_yaz(last_update_id=500)
        with mock.patch.object(telegram, "_telegram_api_get", return_value=None) as api:
            telegram.consume_pending_shareable_content()

        self.assertEqual(api.call_args.args[0], "getUpdates")
        self.assertEqual(api.call_args.args[1]["offset"], 501)
        self.assertEqual(api.call_args.args[1]["limit"], 50)
        self.assertEqual(api.call_args.args[1]["allowed_updates"], ["message"])

    def test_update_id_ileri_sarar_ve_kuyruk_korunur(self):
        """Yeni guncellemeler geldiginde last_update_id ilerler, grup kuyrukta kalir."""
        self._state_yaz(last_update_id=100)
        updates = [self._update(101, caption="birinci gonderi", media_group_id="g1")]
        with self._get_updates_doner(updates), mock.patch.object(
            telegram, "_download_telegram_file", return_value=""
        ):
            sonuc = telegram.consume_pending_shareable_content()

        self.assertIsNone(sonuc, "gorsel indirilemezse icerik secilmez")
        state = self._state_oku()
        self.assertEqual(state["last_update_id"], 101)
        self.assertEqual(len(state["pending_groups"]), 1, "grup kuyrukta beklemeli")
        self.assertEqual(state["pending_groups"][0]["caption"], "birinci gonderi")

    def test_baska_sohbet_ve_gorselsiz_mesaj_yok_sayilir(self):
        """Farkli chat_id ve gorselsiz mesaj kuyruga girmez."""
        self._state_yaz(last_update_id=10)
        updates = [
            self._update(11, caption="baska sohbet", chat_id=9999),
            {"update_id": 12, "message": {"message_id": 120, "chat": {"id": 4242}, "text": "sadece metin"}},
        ]
        with self._get_updates_doner(updates):
            telegram.consume_pending_shareable_content()

        state = self._state_oku()
        self.assertEqual(state["last_update_id"], 12)
        self.assertEqual(state["pending_groups"], [])

    def test_grup_birlestirme_ayni_anahtari_tekrarlamaz(self):
        """Ayni group_key iki kez gelirse eski kayit korunur, kopya eklenmez."""
        mevcut = {"group_key": "g1", "caption": "ilk", "max_update_id": 5, "items": [{"update_id": 5, "message_id": 50, "file_id": "f"}]}
        self._state_yaz(last_update_id=5, pending_groups=[mevcut])
        gelen = [self._update(6, caption="ikinci", media_group_id="g1")]

        birlesik = telegram._merge_pending_groups([mevcut], telegram._build_grouped_candidates(gelen, "4242"))

        self.assertEqual(len(birlesik), 1)
        self.assertEqual(birlesik[0]["caption"], "ilk")

    def test_bozuk_state_dosyasi_guvenli_sifirlanir(self):
        self.state_yolu.write_text("{bozuk json", encoding="utf-8")
        state = telegram._load_state()
        self.assertEqual(state["last_update_id"], 0)
        self.assertEqual(state["pending_groups"], [])


class KuyrukTuketimTestleri(_TelegramTemel):
    """B-06: hazir grubun secilmesi, indirilmesi ve kuyruktan dusmesi."""

    def _hazir_grup(self, caption="Manuel gonderi", grup="g1", update_id=7, file_ids=("f1",)):
        return {
            "group_key": grup,
            "media_group_id": grup if not grup.startswith("single") else "",
            "caption": caption,
            "max_update_id": update_id,
            "items": [
                {"update_id": update_id, "message_id": update_id * 10 + i, "file_id": fid}
                for i, fid in enumerate(file_ids)
            ],
        }

    def test_hazir_grup_secildi_payload_ve_kuyruk_guncellenir(self):
        self._state_yaz(last_update_id=7, pending_groups=[self._hazir_grup()])
        indirilen = []

        def _indir(file_id, update_id, message_id):
            indirilen.append(file_id)
            yol = self.kok / "data" / f"{file_id}.jpg"
            yol.write_bytes(b"x")
            return str(yol)

        with mock.patch.object(telegram, "_download_telegram_file", side_effect=_indir):
            payload = telegram.consume_pending_shareable_content()

        self.assertIsNotNone(payload)
        self.assertEqual(payload["post_text"], "Manuel gonderi")
        self.assertEqual(payload["image_source"], "telegram")
        self.assertEqual(payload["image_count"], 1)
        self.assertTrue(payload["article"]["manual_priority"], "manuel icerik oncelikli isaretlenmeli")
        self.assertEqual(payload["article"]["source_name"], "Telegram")
        self.assertEqual(payload["article"]["title"], "Manuel gonderi")
        self.assertEqual(indirilen, ["f1"])
        self.assertEqual(self._state_oku()["pending_groups"], [], "secilen grup kuyruktan dusmeli")

    def test_basligi_olmayan_grup_atlanir(self):
        """Aciklamasi bos grup tuketilmez, kuyrukta kalir."""
        self._state_yaz(last_update_id=8, pending_groups=[self._hazir_grup(caption="")])
        with mock.patch.object(telegram, "_download_telegram_file", return_value="/yok.jpg"):
            payload = telegram.consume_pending_shareable_content()

        self.assertIsNone(payload)
        self.assertEqual(len(self._state_oku()["pending_groups"]), 1)

    def test_gorsel_indirilemezse_grup_tuketilmez(self):
        self._state_yaz(last_update_id=9, pending_groups=[self._hazir_grup()])
        with mock.patch.object(telegram, "_download_telegram_file", return_value=""):
            payload = telegram.consume_pending_shareable_content()

        self.assertIsNone(payload)
        self.assertEqual(len(self._state_oku()["pending_groups"]), 1, "indirilemeyen grup kuyrukta kalmali")

    def test_cok_gorselli_grup_hepsini_indirir_ilki_ana_gorsel(self):
        self._state_yaz(last_update_id=11, pending_groups=[self._hazir_grup(file_ids=("a", "b", "c"))])
        with mock.patch.object(
            telegram, "_download_telegram_file", side_effect=lambda *, file_id, **_k: f"/tmp/{file_id}.jpg"
        ):
            payload = telegram.consume_pending_shareable_content()

        self.assertEqual(payload["image_count"], 3)
        self.assertEqual(payload["image_path"], "/tmp/a.jpg")
        self.assertEqual(payload["image_paths"], ["/tmp/a.jpg", "/tmp/b.jpg", "/tmp/c.jpg"])

    def test_ayni_file_id_iki_kez_indirilmez(self):
        self._state_yaz(last_update_id=12, pending_groups=[self._hazir_grup(file_ids=("a", "a"))])
        with mock.patch.object(telegram, "_download_telegram_file", return_value="/tmp/a.jpg") as indir:
            telegram.consume_pending_shareable_content()

        self.assertEqual(indir.call_count, 1)

    def test_kuyruk_komutu_yanitlanir(self):
        """/kuyruk komutu kuyruk ozeti gonderir ve kuyrugu degistirmez."""
        self._state_yaz(last_update_id=20, pending_groups=[self._hazir_grup()])
        updates = [self._update(21, text="/kuyruk")]
        with self._get_updates_doner(updates), \
             mock.patch.object(telegram, "send_message", return_value=True) as gonder:
            telegram.consume_pending_shareable_content()

        gonder.assert_called_once()
        self.assertIn("Telegram Manuel Kuyruk", gonder.call_args.args[0])
        self.assertIn("Paylasima hazir: 1", gonder.call_args.args[0])

    def test_kuyruk_ozeti_metni_snapshot(self):
        """Kuyruk ozeti metni (B-06) sabit bicimde."""
        self._state_yaz(
            last_update_id=30,
            pending_groups=[self._hazir_grup(caption="Baslik\nikinci satir", file_ids=("a", "b"))],
        )
        metin = telegram.get_pending_shareable_queue_text(max_items=5)

        self.assertEqual(
            metin,
            "Telegram Manuel Kuyruk\n"
            "Toplam grup: 1\n"
            "Paylasima hazir: 1\n"
            "Aciklama bekleyen: 0\n"
            "Toplam gorsel: 2\n"
            "Ilk bekleyenler:\n"
            "- (2 gorsel) Baslik",
        )

    def test_kuyruk_bos_metni_snapshot(self):
        self._state_yaz(last_update_id=0)
        self.assertIn("Bekleyen manuel paylasim yok.", telegram.get_pending_shareable_queue_text())

    def test_aciklamasiz_grup_bekleyen_sayilir(self):
        self._state_yaz(last_update_id=31, pending_groups=[self._hazir_grup(caption="")])
        metin = telegram.get_pending_shareable_queue_text()
        self.assertIn("Paylasima hazir: 0", metin)
        self.assertIn("Aciklama bekleyen: 1", metin)


class MedyaTemizlemeTestleri(_TelegramTemel):
    """B-06: basarili paylasim sonrasi mesaj silme + yerel dosya temizligi."""

    def test_mesajlar_silinir_ve_dosyalar_temizlenir(self):
        birinci = self.kok / "data" / "a.jpg"
        ikinci = self.kok / "data" / "b.jpg"
        for yol in (birinci, ikinci):
            yol.write_bytes(b"x")
        payload = {
            "telegram_message_ids": [101, 102],
            "image_path": str(birinci),
            "image_paths": [str(birinci), str(ikinci)],
        }
        with mock.patch.object(telegram, "_telegram_api_post") as post:
            telegram.finalize_consumed_shareable_content(payload)

        silinen = [c.kwargs["payload"]["message_id"] for c in post.call_args_list if c.args[0] == "deleteMessage"]
        self.assertEqual(silinen, [101, 102])
        self.assertFalse(birinci.exists(), "ana gorsel silinmeli")
        self.assertFalse(ikinci.exists(), "diger gorsel silinmeli")

    def test_ayni_dosya_iki_kez_silinmeye_calisilmaz(self):
        yol = self.kok / "data" / "a.jpg"
        yol.write_bytes(b"x")
        payload = {"image_path": str(yol), "image_paths": [str(yol)]}

        with mock.patch.object(telegram.os, "remove") as sil:
            telegram.finalize_consumed_shareable_content(payload)
        self.assertEqual(sil.call_count, 1)

    def test_olmayan_dosya_hata_vermez(self):
        payload = {"telegram_message_ids": [], "image_path": "/yok/boyle.jpg", "image_paths": []}
        telegram.finalize_consumed_shareable_content(payload)  # istisna atmamali

    def test_bozuk_payload_cokme_yerine_sessiz_doner(self):
        for payload in (None, [], "metin", {}):
            with self.subTest(payload=payload):
                telegram.finalize_consumed_shareable_content(payload)


class OncelikSirasiTestleri(_TelegramTemel):
    """B-06 (mevcut davranis): orchestrator Telegram icerigini TUKETMEZ."""

    def test_orchestrator_telegram_tuketimini_cagirmaz(self):
        """Mac: consume_pending_shareable_content hic cagrilmamali."""
        saat = sabit_saat(2026, 1, 5, 9, 30)
        with mock.patch.dict(os.environ, {"PERSIST_STATE": "false"}, clear=True), \
             mock.patch.object(orchestrator, "load_config", return_value={"posting": {"max_daily_posts": 9}}), \
             mock.patch.object(helpers, "get_turkey_now", return_value=saat), \
             mock.patch.object(orchestrator, "get_turkey_now", return_value=saat), \
             mock.patch.object(orchestrator, "get_posted_news", return_value={"posts": [], "daily_counts": {}, "stats": {}}), \
             mock.patch.object(orchestrator, "_save_posted_data_if_enabled"), \
             mock.patch.object(orchestrator, "_log_run_start_context"), \
             mock.patch.object(orchestrator, "_send_weekly_report_if_needed"), \
             mock.patch.object(orchestrator, "_check_daily_limit", return_value=False), \
             mock.patch.object(orchestrator, "_record_skip_stat"), \
             mock.patch.object(orchestrator, "tg_platform") as tg, \
             mock.patch.object(telegram, "consume_pending_shareable_content") as tuket:
            tg.send_message.return_value = True
            orchestrator.main()

        self.assertEqual(tuket.call_count, 0, "orchestrator Telegram icerigini tuketmemeli (mevcut davranis)")
        self.assertEqual(tg.consume_pending_shareable_content.call_count, 0)

    def test_orchestrator_kuyruk_durumunu_degistirmez(self):
        """Kosu oncesi/sonrasi telegram state dosyasi bayt bayt ayni kalir."""
        self._state_yaz(
            last_update_id=77,
            pending_groups=[
                {"group_key": "g1", "caption": "bekleyen", "max_update_id": 7, "items": [{"update_id": 7, "message_id": 70, "file_id": "f"}]}
            ],
        )
        once = self.state_yolu.read_bytes()
        saat = sabit_saat(2026, 1, 5, 9, 30)

        with mock.patch.dict(os.environ, {"PERSIST_STATE": "false"}, clear=True), \
             mock.patch.object(orchestrator, "load_config", return_value={"posting": {"max_daily_posts": 9}}), \
             mock.patch.object(helpers, "get_turkey_now", return_value=saat), \
             mock.patch.object(orchestrator, "get_turkey_now", return_value=saat), \
             mock.patch.object(orchestrator, "get_posted_news", return_value={"posts": [], "daily_counts": {}, "stats": {}}), \
             mock.patch.object(orchestrator, "_save_posted_data_if_enabled"), \
             mock.patch.object(orchestrator, "_log_run_start_context"), \
             mock.patch.object(orchestrator, "_send_weekly_report_if_needed"), \
             mock.patch.object(orchestrator, "_check_daily_limit", return_value=False), \
             mock.patch.object(orchestrator, "_record_skip_stat"), \
             mock.patch.object(orchestrator.tg_platform, "send_message", return_value=True):
            orchestrator.main()

        self.assertEqual(self.state_yolu.read_bytes(), once)


if __name__ == "__main__":
    unittest.main()
