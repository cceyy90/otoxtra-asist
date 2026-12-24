"""OTX-112: posted_news durum kaydi ve state_manager karakterizasyon testleri.

Korunan davranis (B-05, B-12, B-15, B-16):
  - `posted_news.json` semasi: posts / daily_counts / last_check_time / stats /
    shared_variant_cooldowns alanlari ve kayit alanlari.
  - `stats.daily_actions` sayaci ve haftalik raporun haftada bir kez gitmesi.
  - Paylasim varyanti bekleme suresi (cooldown) kaydi ve temizligi.
  - `PERSIST_STATE=false` (--kayit-yok) durumunda hicbir sey yazilmamasi.
  - `save_json` yazma kesilirse ESKI dosyanin bozulmamasi (atomik temp + replace).
  - Pipeline asama gecisleri (waiting -> running -> done/error) ve durum ozeti.

Testler urun kodunu degistirmez.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import config_loader, helpers, orchestrator, state_manager
from tests.fakes.sinir import sabit_saat


class _GeciciKok(unittest.TestCase):
    """get_project_root'u gecici dizine yonlendiren temel sinif."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.kok = Path(self._tmp.name)
        (self.kok / "data").mkdir()
        (self.kok / "queue").mkdir()
        self._root_yamalari = [
            mock.patch.object(config_loader, "get_project_root", return_value=str(self.kok)),
            mock.patch.object(helpers, "get_project_root", return_value=str(self.kok)),
            mock.patch("core.state_manager._PIPELINE_PATH", str(self.kok / "queue" / "pipeline.json")),
        ]
        self.saat = sabit_saat(2026, 1, 5, 9, 30)  # Pazartesi
        # Orchestrator fonksiyonlari get_turkey_now'u kendi modulunde tutar;
        # ikisi de sabitlenmeli (aksi halde gercek gun kullanilir).
        self._root_yamalari.append(mock.patch.object(helpers, "get_turkey_now", return_value=self.saat))
        self._root_yamalari.append(mock.patch.object(orchestrator, "get_turkey_now", return_value=self.saat))
        for yama in self._root_yamalari:
            yama.start()
            self.addCleanup(yama.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def _posted(self):
        yol = self.kok / "data" / "posted_news.json"
        return json.loads(yol.read_text(encoding="utf-8")) if yol.exists() else None


class PostedNewsSemasiTestleri(_GeciciKok):
    """B-05: kayit semasi ve varsayilanlari."""

    def test_dosya_yoksa_varsayilan_sema_doner(self):
        veri = helpers.get_posted_news()
        for alan in ("posts", "daily_counts", "last_check_time", "stats"):
            self.assertIn(alan, veri)
        self.assertEqual(veri["posts"], [])
        self.assertEqual(veri["daily_counts"], {})
        self.assertIsNone(veri["last_check_time"])
        self.assertIsInstance(veri["stats"], dict)

    def test_bozuk_alanlar_duzeltilir(self):
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps({"posts": "liste-degil", "daily_counts": [1, 2], "stats": "sozluk-degil"}),
            encoding="utf-8",
        )
        veri = helpers.get_posted_news()
        self.assertEqual(veri["posts"], [])
        # Bozuk daily_counts geçerli boş sözlüğe çevrilmez: "henüz paylaşım yok"
        # (0) ile "sayaç okunamadı" (fallback) ayrımı korunur.
        self.assertIsNone(helpers.get_today_post_count(veri, default=None))
        self.assertEqual(helpers.get_today_post_count(veri, default=0), 0)
        self.assertIsInstance(veri["stats"], dict)
        self.assertIn("daily_actions", veri["stats"])
        self.assertIn("weekly", veri["stats"])

    def test_kayit_alanlari_korunur(self):
        kayit = {
            "title": "Baslik",
            "url": "https://ornek.test/haber",
            "topic_fingerprint": "fp1",
            "source": "Kaynak",
            "score": 85,
            "trend_count": 2,
            "posted_at": "2026-01-05T09:00:00+03:00",
            "fb_post_id": "123_456",
            "image_source": "news",
            "image_count": 3,
            "hook": "Kisa kanca",
        }
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps({"posts": [kayit], "daily_counts": {"2026-01-05": 1}, "stats": {}}),
            encoding="utf-8",
        )
        veri = helpers.get_posted_news()
        self.assertEqual(veri["posts"], [kayit], "kayit alanlari degistirilmeden donmeli")
        self.assertEqual(helpers.get_today_post_count(veri), 1)

    def test_belirsiz_kayit_son_paylasim_zamani_olusturmaz(self):
        """Belirsiz yayin kaydi kesin bir paylasim gibi son zaman olarak kullanilmaz."""
        veri = helpers.get_posted_news()
        veri["posts"] = [
            {"ambiguous": True, "posted_at": "2026-01-05T10:00:00+03:00"},
            {"posted_at": "2026-01-05T09:00:00+03:00"},
        ]
        son = helpers.get_last_post_time(veri)
        self.assertIsNotNone(son)
        self.assertEqual(son.isoformat(), "2026-01-05T09:00:00+03:00")

    def test_belirsiz_kayit_tekrar_paylasimi_engeller(self):
        veri = helpers.get_posted_news()
        veri["posts"] = [{
            "title": "Ayni baslik",
            "url": "https://ornek.test/a",
            "ambiguous": True,
        }]
        self.assertTrue(helpers.is_already_posted("https://ornek.test/a", "Ayni baslik", veri))
        self.assertEqual(helpers.get_today_post_count(veri), 0)

    def test_gunluk_sayac_gun_degisince_sifirlanir(self):
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps({"posts": [], "daily_counts": {"2026-01-04": 7}, "stats": {}}),
            encoding="utf-8",
        )
        self.assertEqual(helpers.get_today_post_count(helpers.get_posted_news()), 0)


class GunlukAksiyonVeHaftalikRaporTestleri(_GeciciKok):
    """B-05/B-12: stats.daily_actions ve haftada bir haftalik rapor."""

    def test_tetikleme_sayaci_her_cagrida_artar(self):
        veri = helpers.get_posted_news()
        self.assertEqual(helpers.increment_action_trigger(veri), 1)
        self.assertEqual(helpers.increment_action_trigger(veri), 2)
        self.assertEqual(helpers.get_today_action_count(veri), 2)
        self.assertEqual(veri["stats"]["weekly"]["2026-W02"]["actions"], 2)

    def test_haftalik_rapor_bir_kez_isaretlenir(self):
        veri = helpers.get_posted_news()
        hafta = "2026-W01"
        self.assertFalse(helpers.is_weekly_report_sent(veri, hafta))

        helpers.mark_weekly_report_sent(veri, hafta)
        self.assertTrue(helpers.is_weekly_report_sent(veri, hafta))
        self.assertIsNotNone(veri["stats"]["weekly"][hafta]["report_sent_at"])

    def test_haftalik_istatistik_hata_ve_skip_dagilimini_tutar(self):
        veri = helpers.get_posted_news()
        helpers.record_weekly_error(veri, "fetch_failed", "zaman asimi")
        helpers.record_weekly_error(veri, "fetch_failed", "zaman asimi")
        helpers.record_weekly_skip(veri, "no_article_found")
        helpers.increment_weekly_share(veri)

        istatistik = helpers.get_weekly_stats(veri, "2026-W02")
        self.assertEqual(istatistik["error_total"], 2)
        self.assertEqual(istatistik["errors"]["FETCH_FAILED: zaman asimi"], 2)
        self.assertEqual(istatistik["skip_total"], 1)
        self.assertEqual(istatistik["skips"]["no_article_found"], 1)
        self.assertEqual(istatistik["shares"], 1)

    def test_haftalik_rapor_gercekten_pazartesi_bir_kez_gonderilir(self):
        """Orchestrator'un haftalik rapor akisi: iki kosuda tek mesaj."""
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps({"posts": [], "daily_counts": {}, "stats": {}}),
            encoding="utf-8",
        )
        gonderilen = []
        with mock.patch.object(orchestrator.tg_platform, "send_message", side_effect=lambda m: gonderilen.append(m) or True):
            veri = helpers.get_posted_news()
            orchestrator._send_weekly_report_if_needed(veri)
            veri = helpers.get_posted_news()
            orchestrator._send_weekly_report_if_needed(veri)

        self.assertEqual(len(gonderilen), 1, "haftalik rapor haftada yalnizca bir kez gitmeli")
        self.assertIn("Haftalik Rapor", gonderilen[0])
        self.assertIn("Hafta: 2026-W01", gonderilen[0])

    def test_haftalik_rapor_token_satiri_icerir(self):
        """B-12: raporda token kalan sure satiri bulunur."""
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps({"posts": [], "daily_counts": {}, "stats": {}}), encoding="utf-8"
        )
        gonderilen = []
        with mock.patch.dict(os.environ, {"FACEBOOK_TOKEN_EXPIRES_AT": "2026-02-04T09:30:00+03:00"}, clear=False), \
             mock.patch.object(orchestrator.tg_platform, "send_message", side_effect=lambda m: gonderilen.append(m) or True):
            orchestrator._send_weekly_report_if_needed(helpers.get_posted_news())

        self.assertIn("Token kalan sure: 30 gun", gonderilen[0])

    def test_token_suresi_dolmus_negatif_yazilir(self):
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps({"posts": [], "daily_counts": {}, "stats": {}}), encoding="utf-8"
        )
        gonderilen = []
        with mock.patch.dict(os.environ, {"FACEBOOK_TOKEN_EXPIRES_AT": "2026-01-02T09:30:00+03:00"}, clear=False), \
             mock.patch.object(orchestrator.tg_platform, "send_message", side_effect=lambda m: gonderilen.append(m) or True):
            orchestrator._send_weekly_report_if_needed(helpers.get_posted_news())

        self.assertIn("Token suresi dolmus (3 gun gecmis)", gonderilen[0])

    def test_haftalik_rapor_gonderilemezse_isaretlenmez(self):
        """Gonderim basarisizsa tekrar denenebilmesi icin isaret konmaz."""
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps({"posts": [], "daily_counts": {}, "stats": {}}), encoding="utf-8"
        )
        with mock.patch.object(orchestrator.tg_platform, "send_message", return_value=False):
            orchestrator._send_weekly_report_if_needed(helpers.get_posted_news())

        self.assertFalse(helpers.is_weekly_report_sent(helpers.get_posted_news(), "2026-W01"))


class VaryantCooldownTestleri(_GeciciKok):
    """B-05: paylasilan varyantlarin tekrar paylasilmamasi."""

    def test_cooldown_kaydi_eklenir(self):
        veri = helpers.get_posted_news()
        helpers.record_shared_variant_cooldown(
            veri,
            {"title": "Ana haber"},
            {"title": "Varyant haber", "link": "https://ornek.test/a"},
            reason="shared_variant",
        )
        self.assertIn("shared_variant_cooldowns", veri)
        self.assertTrue(veri["shared_variant_cooldowns"], "cooldown kaydi yazilmali")

    def test_eski_cooldown_temizlenir(self):
        from datetime import timedelta

        veri = helpers.get_posted_news()
        eski = (self.saat - timedelta(hours=100)).isoformat()
        veri["shared_variant_cooldowns"] = {
            "fp:eski": {"cooldown_at": eski, "reason": "shared_variant"},
            "fp:yeni": {"cooldown_at": self.saat.isoformat(), "reason": "shared_variant"},
        }
        helpers.cleanup_shared_variant_cooldowns(veri, keep_hours=72)

        self.assertNotIn("fp:eski", veri["shared_variant_cooldowns"])
        self.assertIn("fp:yeni", veri["shared_variant_cooldowns"])

    def test_cooldown_kaydi_save_ile_kalici_olur(self):
        veri = helpers.get_posted_news()
        helpers.record_shared_variant_cooldown(
            veri, {"title": "Ana"}, {"title": "Varyant", "link": "https://ornek.test/v"}
        )
        helpers.save_posted_news(veri)
        self.assertTrue(self._posted().get("shared_variant_cooldowns"))


class PersistKapaliTestleri(_GeciciKok):
    """B-16: --kayit-yok (PERSIST_STATE=false) hicbir sey yazmaz."""

    def setUp(self):
        super().setUp()
        self._ortam = mock.patch.dict(os.environ, {"PERSIST_STATE": "false"}, clear=False)
        self._ortam.start()
        self.addCleanup(self._ortam.stop)

    def test_orchestrator_yardimcilari_veri_yazmaz(self):
        veri = helpers.get_posted_news()
        orchestrator._save_posted_data_if_enabled(veri)
        orchestrator._record_error_stat("TEST", "hata")
        orchestrator._record_skip_stat("skip")
        orchestrator._save_check_time()

        self.assertFalse((self.kok / "data" / "posted_news.json").exists(), "kayit yok modunda dosya olusmamali")

    def test_state_manager_bellek_ici_calisir(self):
        self.assertTrue(state_manager.init_pipeline("run-1"))
        self.assertTrue(state_manager.set_stage("fetch", "done", output={"count": 3}))
        self.assertEqual(state_manager.get_stage("fetch")["status"], "done")
        self.assertFalse(
            (self.kok / "queue" / "pipeline.json").exists(),
            "kayit yok modunda pipeline.json diske yazilmamali",
        )


class AtomikYazmaTestleri(_GeciciKok):
    """B-15: save_json atomik yazar; kesilirse eski dosya bozulmaz."""

    def test_yazma_kesilirse_eski_dosya_korunur(self):
        yol = self.kok / "data" / "posted_news.json"
        eski = json.dumps({"posts": [{"title": "eski"}], "daily_counts": {"2026-01-05": 1}})
        yol.write_text(eski, encoding="utf-8")

        with mock.patch("os.replace", side_effect=OSError("disk doldu")):
            sonuc = config_loader.save_json(str(yol), {"posts": [], "daily_counts": {}})

        self.assertFalse(sonuc, "yazma basarisizsa False donmeli")
        self.assertEqual(yol.read_text(encoding="utf-8"), eski, "eski dosya bozulmamali")
        kalan = [p.name for p in (self.kok / "data").iterdir() if p.name != "posted_news.json"]
        self.assertEqual(kalan, [], "gecici dosya temizlenmeli")

    def test_save_json_gecerli_ve_unicode_yazar(self):
        yol = self.kok / "data" / "deneme.json"
        self.assertTrue(config_loader.save_json(str(yol), {"baslik": "ÇĞİÖŞÜ ıöşü"}))
        self.assertEqual(json.loads(yol.read_text(encoding="utf-8")), {"baslik": "ÇĞİÖŞÜ ıöşü"})
        self.assertIn("ÇĞİÖŞÜ", yol.read_text(encoding="utf-8"), "ensure_ascii=False olmali")

    def test_bozuk_json_okuma_bos_doner(self):
        yol = self.kok / "data" / "posted_news.json"
        yol.write_text("{bozuk json", encoding="utf-8")
        self.assertEqual(config_loader.load_json(str(yol)), {})
        self.assertEqual(helpers.get_posted_news()["posts"], [])

    def test_yazarken_yarim_dosya_okunmaz(self):
        """Yazma sirasinda (replace oncesi) okuma ESKI veriyi gorur."""
        yol = self.kok / "data" / "posted_news.json"
        yol.write_text(json.dumps({"posts": [{"title": "eski"}]}), encoding="utf-8")

        gorulen = {}
        gercek_replace = os.replace

        def _gozlemle(src, dst):
            # replace aninda hedef dosya hala ESKI icerigi tasimali.
            gorulen["okunan"] = json.loads(Path(dst).read_text(encoding="utf-8"))
            gercek_replace(src, dst)

        with mock.patch("os.replace", side_effect=_gozlemle):
            config_loader.save_json(str(yol), {"posts": [{"title": "yeni"}]})

        self.assertEqual(gorulen["okunan"], {"posts": [{"title": "eski"}]})
        self.assertEqual(json.loads(yol.read_text(encoding="utf-8")), {"posts": [{"title": "yeni"}]})


class PipelineGecisTestleri(_GeciciKok):
    """B-05: pipeline asama gecisleri ve durum ozeti."""

    def test_init_pipeline_tum_asamalari_beklemeye_alir(self):
        self.assertTrue(state_manager.init_pipeline("2026-01-05-09:30"))
        pipeline = state_manager.get_pipeline()
        self.assertEqual(pipeline["run_id"], "2026-01-05-09:30")
        self.assertEqual(pipeline["status"], "running", "baslatilan pipeline 'running' olur")
        for asama in state_manager.VALID_STAGES:
            self.assertEqual(pipeline["stages"][asama]["status"], "waiting")

    def test_bos_run_id_reddedilir(self):
        for deger in ("", "   ", None):
            with self.subTest(deger=deger):
                self.assertFalse(state_manager.init_pipeline(deger))

    def test_asama_done_ve_error_gecisleri(self):
        state_manager.init_pipeline("run-1")
        self.assertTrue(state_manager.set_stage("fetch", "done", output={"count": 5}))
        self.assertTrue(state_manager.is_stage_done("fetch"))
        self.assertEqual(state_manager.get_stage("fetch")["output"], {"count": 5})

        self.assertTrue(state_manager.set_stage("score", "error", error="AI coktu"))
        self.assertEqual(state_manager.get_stage("score")["error"], "AI coktu")
        self.assertEqual(state_manager.get_status(), "error")

    def test_gecersiz_asama_ve_durum_reddedilir(self):
        state_manager.init_pipeline("run-1")
        self.assertFalse(state_manager.set_stage("olmayan", "done"))
        self.assertFalse(state_manager.set_stage("fetch", "bitmis"))
        self.assertEqual(state_manager.get_stage("olmayan")["status"], "error")

    def test_hata_bos_ise_varsayilan_mesaj_yazilir(self):
        state_manager.init_pipeline("run-1")
        state_manager.set_stage("write", "error")
        self.assertEqual(state_manager.get_stage("write")["error"], "write asamasinda hata")

    def test_durum_ozeti_dogru_hesaplanir(self):
        from core.state_manager import _compute_pipeline_status

        durumlar = {
            ("waiting", "waiting", "waiting", "waiting", "waiting"): "idle",
            ("running", "waiting", "waiting", "waiting", "waiting"): "running",
            ("done", "done", "done", "done", "done"): "completed",
            ("done", "error", "waiting", "waiting", "waiting"): "error",
        }
        for statuler, beklenen in durumlar.items():
            with self.subTest(statuler=statuler):
                pipeline = {
                    "stages": {
                        ad: {"status": durum} for ad, durum in zip(state_manager.VALID_STAGES, statuler)
                    }
                }
                self.assertEqual(_compute_pipeline_status(pipeline), beklenen)

    def test_bozuk_pipeline_dosyasi_bos_semaya_doner(self):
        (self.kok / "queue" / "pipeline.json").write_text("{bozuk", encoding="utf-8")
        pipeline = state_manager.get_pipeline()
        self.assertEqual(pipeline["status"], "idle")
        self.assertEqual(len(pipeline["stages"]), len(state_manager.VALID_STAGES))


if __name__ == "__main__":
    unittest.main()
