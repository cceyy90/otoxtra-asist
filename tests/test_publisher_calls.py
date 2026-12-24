"""OTX-114: agent_publisher cagri sirasi ve argumanlari (B-11).

Kapsam:
  - Facebook -> Threads -> Story card -> Instagram story -> Facebook story -> Telegram
    bildirimi sirasi.
  - `_publish_to_facebook` gorsel yukleme yedek zinciri:
    coklu gorsel -> tek gorsel -> yalniz metin.
  - Threads modlari (text_only / text_and_image / text_image_carousel).
  - Story akislari icin kimlik bilgisi eksikligi ve `all_test`/`fb_test`/`threads_test`
    bayraklarinin etkisi.
  - Paylasim kaydinin (posted_news) ve story gorselinin temizlenmesi.

Urun kodu degistirilmez; tum platformlar ve dosya sistemi sahtedir.
"""
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from agents import agent_publisher as publisher
from tests.fakes.sinir import CagriKaydi, SahteFacebook, SahteInstagram, SahteThreads


class _PublisherTemel(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.kok = Path(self._tmp.name)
        self.gorsel1 = self.kok / "bir.jpg"
        self.gorsel2 = self.kok / "iki.jpg"
        self.gorsel1.write_bytes(b"a")
        self.gorsel2.write_bytes(b"b")
        self.story_karti = str(self.kok / "story.jpg")

        self.article = {
            "title": "Test basligi",
            "link": "https://ornek.test/haber",
            "source_name": "Kaynak",
            "score": 95,
            "score_valid": True,
            "topic_fingerprint": "fp-1",
            "gate_passed": True,
            "gate_request_id": "pr2-test-1",
            "gate_decision": "eligible",
        }
        self.image_output = {
            "article": self.article,
            "post_text": "Paylasim metni",
            "image_source": "news",
            "image_path": str(self.gorsel1),
            "image_paths": [str(self.gorsel1), str(self.gorsel2)],
            "story_card_title": "",
            "story_card_subtitle": "",
        }
        self.kayit = CagriKaydi()
        self._gercek_bildirim = publisher._send_telegram_notification
        self._yamalar = [
            mock.patch.object(publisher, "get_stage", side_effect=self._asama),
            mock.patch.object(publisher, "get_pipeline", side_effect=self._pipeline),
            mock.patch.object(publisher, "set_stage", side_effect=self._set_stage),
            mock.patch.object(publisher, "load_config", side_effect=self._ayarlar),
            mock.patch.object(publisher, "get_posted_news", return_value={"posts": [], "daily_counts": {}, "stats": {}}),
            mock.patch.object(publisher, "_record_posted"),
            mock.patch.object(publisher, "_record_shared_variant_cooldowns"),
            mock.patch.object(publisher, "_send_telegram_notification"),
            mock.patch.object(publisher, "_build_health_report", return_value="saglik"),
            mock.patch.object(publisher, "_build_story_card", side_effect=self._story_uret),
            mock.patch.object(publisher, "_extract_hook", return_value="kanca"),
            mock.patch.object(publisher, "_check_daily_limit", return_value=True),
            mock.patch.object(publisher, "_check_skip_probability", return_value=(True, "")),
        ]
        for yama in self._yamalar:
            yama.start()
            self.addCleanup(yama.stop)

        self._ortam = mock.patch.dict(
            os.environ,
            {"FB_PAGE_ID": "page-1", "FB_ACCESS_TOKEN": "tok", "IG_USER_ID": "ig-1", "IG_ACCESS_TOKEN": "igtok"},
            clear=True,
        )
        self._ortam.start()
        self.addCleanup(self._ortam.stop)

    def tearDown(self):
        Path(self.story_karti).unlink(missing_ok=True)
        self._tmp.cleanup()

    # ── sahteler ───────────────────────────────────────────────────────────
    def _story_uret(self, *_a, **_k):
        """Gercek dosya uretir: kod os.path.exists ile kontrol ediyor."""
        Path(self.story_karti).write_bytes(b"story")
        return self.story_karti

    def _asama(self, ad):
        if ad == "image":
            return {"status": "done", "output": self.image_output}
        return {"status": "waiting", "output": None}

    def _pipeline(self):
        now = datetime.now(timezone.utc).isoformat()
        image_article = self.image_output.get("article", {})
        scorer_article = dict(image_article) if isinstance(image_article, dict) else {}
        return {
            "run_id": "publisher-test-run",
            "status": "running",
            "started_at": now,
            "updated_at": now,
            "stages": {
                "fetch": {"status": "done", "output": {"articles": [scorer_article]}, "updated_at": now},
                "score": {"status": "done", "output": {"selected_article": scorer_article, "skipped": False}, "updated_at": now},
                "write": {"status": "done", "output": {"article": dict(scorer_article)}, "updated_at": now},
                "image": {"status": "done", "output": self.image_output, "updated_at": now},
                "publish": {"status": "waiting", "output": None, "updated_at": now},
            },
        }

    def _set_stage(self, ad, status, output=None, error=None):
        self.kayit.ekle("set_stage", ad, status, output, error)
        return True

    def _stage_cagrilari(self):
        return [c for c in self.kayit.calls if c[0] == "set_stage"]

    def _ayarlar(self, _ad=None):
        return {
            "posting": {"max_daily_posts": 9},
            # FB story kapisi da bu anahtara bagli; zincir testlerinde story
            # karismasin diye varsayilan kapali tutulur.
            "facebook": {"enabled": False},
            "instagram": {"enabled": False},
            "threads": {"enabled": False},
        }

    def _fb(self):
        return mock.patch.object(publisher, "fb_platform")

    def _threads(self):
        return mock.patch.object(publisher, "threads_platform")

    def _ig(self):
        return mock.patch.object(publisher, "ig_platform")

    def _bildirim_cagrisi(self):
        self.assertTrue(publisher._send_telegram_notification.called, "bildirim gonderilmeli")
        return publisher._send_telegram_notification.call_args

    def _bildirim_mesaji(self) -> str:
        """Gercek bildirim fonksiyonunu yakalani cagriyla calistirir ve mesaji doner."""
        cagri = self._bildirim_cagrisi()
        with mock.patch.object(publisher.tg_platform, "send_message", return_value=True) as send:
            self._gercek_bildirim(**cagri.kwargs)
        return send.call_args.args[0]


class FacebookZinciriTestleri(_PublisherTemel):
    """B-11: gorsel yukleme yedek zinciri (coklu -> tek -> yalniz metin)."""

    def test_iki_gorsel_coklu_fonksiyonla_gonderilir(self):
        """Gorsel >= 2 ise yalnizca post_photos cagrilir."""
        fb = SahteFacebook(coklu="post-1", tek="olmamali", metin="olmamali")

        with mock.patch.object(publisher, "fb_platform", fb):
            self.assertTrue(publisher.run())

        self.assertEqual(
            fb.kayit.calls,
            [("post_photos", ([str(self.gorsel1), str(self.gorsel2)], "Paylasim metni"), {})],
            "coklu gorsel icin yalnizca post_photos cagrilmali",
        )

    def test_coklu_basarisizsa_tek_gorsel_denenir(self):
        fb = SahteFacebook(coklu=None, tek="post-2")

        with mock.patch.object(publisher, "fb_platform", fb):
            self.assertTrue(publisher.run())

        # MEVCUT DAVRANIS: coklu gorsel adayi basarisiz olunca ayni fonksiyon
        # uc farkli cagri imzasiyla denenir (bkz. `_try_call_multi_fn`), sonra
        # tek gorsel akisina dusulur.
        self.assertEqual(
            fb.kayit.adlar(), ["post_photos", "post_photos", "post_photos", "post_photo"]
        )
        self.assertEqual(fb.kayit.calls[-1][1], (str(self.gorsel1), "Paylasim metni"))

    def test_gorseller_basarisizsa_yalniz_metin_gonderilir(self):
        fb = SahteFacebook(coklu=None, tek=None, metin="post-3")

        with mock.patch.object(publisher, "fb_platform", fb):
            self.assertTrue(publisher.run())

        self.assertEqual(
            fb.kayit.adlar(),
            ["post_photos", "post_photos", "post_photos", "post_photo", "post_text"],
        )
        self.assertEqual(fb.kayit.calls[-1][1], ("Paylasim metni",), "yedek zincirin sonu yalniz metin")

    def test_gorsel_yoksa_dogrudan_yalniz_metin(self):
        fb = SahteFacebook(metin="post-4")
        self.image_output["image_paths"] = []
        self.image_output["image_path"] = ""

        with mock.patch.object(publisher, "fb_platform", fb):
            publisher.run()

        self.assertEqual(fb.kayit.adlar(), ["post_text"])

    def test_var_olmayan_gorsel_yolu_elinde_edilir(self):
        fb = SahteFacebook(tek="post-5")
        self.image_output["image_paths"] = [str(self.kok / "yok.jpg"), str(self.gorsel2)]
        self.image_output["image_path"] = str(self.kok / "yok2.jpg")

        with mock.patch.object(publisher, "fb_platform", fb):
            publisher.run()

        self.assertEqual(fb.kayit.adlar(), ["post_photo"])
        self.assertEqual(fb.kayit.calls[0][1][0], str(self.gorsel2))

    def test_no_image_kaynagi_metne_zorlar(self):
        """image_source 'no_image'/'fallback' ise gorseller yok sayilir."""
        fb = SahteFacebook(metin="post-6")
        self.image_output["image_source"] = "fallback"

        with mock.patch.object(publisher, "fb_platform", fb):
            publisher.run()

        self.assertEqual(fb.kayit.adlar(), ["post_text"])

    def test_ayni_gorsel_iki_kez_gonderilmez(self):
        fb = SahteFacebook(tek="post-7")
        self.image_output["image_paths"] = [str(self.gorsel1)]
        self.image_output["image_path"] = str(self.gorsel1)

        with mock.patch.object(publisher, "fb_platform", fb):
            publisher.run()

        self.assertEqual(fb.kayit.sayi("post_photo"), 1, "ayni yol tekillestirilmeli")


class FacebookBelirsizSonucTestleri(_PublisherTemel):
    """OTX-210: belirsiz Facebook sonucunda yedek zincir ve kayit davranisi."""

    def test_coklu_belirsiz_sonuc_tek_gorsel_ve_metin_yedegini_calistirmaz(self):
        class _FakeFacebook:
            AMBIGUOUS_PUBLISH = publisher.fb_platform.AMBIGUOUS_PUBLISH

            def __init__(self):
                self.calls = []

            def post_photos(self, *_args, **_kwargs):
                self.calls.append("post_photos")
                return self.AMBIGUOUS_PUBLISH

            def post_photo(self, *_args, **_kwargs):
                self.calls.append("post_photo")
                return "olmamali"

            def post_text(self, *_args, **_kwargs):
                self.calls.append("post_text")
                return "olmamali"

        fake = _FakeFacebook()
        with mock.patch.object(publisher, "fb_platform", fake), \
             mock.patch.object(publisher, "save_posted_news") as save:
            self.assertTrue(publisher.run(), "belirsiz sonuc hata degil; calisma tamamlandi")

        self.assertEqual(fake.calls, ["post_photos"], "coklu belirsiz sonuctan sonra tek gorsel/metin denenmemeli")
        output = self._stage_cagrilari()[-1][1][2]
        self.assertEqual(output["outcome"], "ambiguous")
        self.assertTrue(output["platform_results"]["facebook"]["ambiguous"])
        save.assert_called_once()
        saved = save.call_args.args[0]
        self.assertEqual(len(saved["posts"]), 1)
        self.assertTrue(saved["posts"][0]["ambiguous"])
        self.assertEqual(saved["posts"][0]["outcome"], "ambiguous")
        self.assertEqual(saved["daily_counts"], {}, "belirsiz yayin gunluk basari sayacina eklenmemeli")

    def test_tek_gorsel_belirsiz_sonuc_metin_yedegini_calistirmaz(self):
        self.image_output["image_paths"] = [str(self.gorsel1)]
        self.image_output["image_path"] = str(self.gorsel1)

        class _FakeFacebook:
            AMBIGUOUS_PUBLISH = publisher.fb_platform.AMBIGUOUS_PUBLISH

            def __init__(self):
                self.calls = []

            def post_photo(self, *_args, **_kwargs):
                self.calls.append("post_photo")
                return self.AMBIGUOUS_PUBLISH

            def post_text(self, *_args, **_kwargs):
                self.calls.append("post_text")
                return "olmamali"

        fake = _FakeFacebook()
        with mock.patch.object(publisher, "fb_platform", fake), \
             mock.patch.object(publisher, "save_posted_news") as save:
            self.assertTrue(publisher.run())

        self.assertEqual(fake.calls, ["post_photo"], "tek gorsel belirsiz; metin yedegi denenmemeli")
        output = self._stage_cagrilari()[-1][1][2]
        self.assertEqual(output["outcome"], "ambiguous")
        save.assert_called_once()
        self.assertTrue(save.call_args.args[0]["posts"][0]["ambiguous"])

    def test_belirsiz_kayit_ayni_haber_için_ikinci_kez_eklenmez(self):
        existing = {
            "posts": [{
                "title": "Test basligi",
                "url": "https://ornek.test/haber",
                "topic_fingerprint": "fp-1",
                "ambiguous": True,
            }],
            "daily_counts": {},
            "stats": {},
        }

        class _FakeFacebook:
            AMBIGUOUS_PUBLISH = publisher.fb_platform.AMBIGUOUS_PUBLISH

            def post_photos(self, *_args, **_kwargs):
                return self.AMBIGUOUS_PUBLISH

        with mock.patch.object(publisher, "get_posted_news", return_value=existing), \
             mock.patch.object(publisher, "fb_platform", _FakeFacebook()), \
             mock.patch.object(publisher, "save_posted_news") as save:
            self.assertTrue(publisher.run())

        self.assertFalse(save.called, "ayni belirsiz haber icin tekrar kayit olusturulmamali")

    def test_belirsiz_bilgilendirme_ayri_satir_ile_gosterilir(self):
        platform_results = {
            "facebook": {"enabled": True, "attempted": True, "success": False,
                         "id": "", "error": "ambiguous_result", "ambiguous": True},
            "threads": {"enabled": False, "attempted": False, "success": False,
                        "id": "", "error": ""},
            "facebook_story": {"enabled": False, "attempted": False, "success": False,
                               "id": "", "error": ""},
            "instagram_story": {"enabled": False, "attempted": False, "success": False,
                                "id": "", "error": ""},
        }

        with mock.patch.object(publisher.tg_platform, "send_message", return_value=True) as send:
            self.assertTrue(self._gercek_bildirim(
                article=self.article,
                action_count=1,
                share_count=0,
                health_report="saglikli",
                image_source="news",
                image_count=1,
                platform_results=platform_results,
                outcome="ambiguous",
                story_status={},
                result_saved=True,
            ))

        mesaj = send.call_args.args[0]
        self.assertIn("Sonucu belirsiz", mesaj)
        self.assertIn("Facebook yayın sonucu belirsiz", mesaj)
        self.assertIn("tekrar gönderilmeyecek", mesaj)


    def test_story_belirsiz_sonuc_kaydedilir_ve_bildirilir(self):
        self.image_output["image_paths"] = [str(self.gorsel1)]
        self.image_output["image_path"] = str(self.gorsel1)

        class _FakeFacebook:
            AMBIGUOUS_PUBLISH = publisher.fb_platform.AMBIGUOUS_PUBLISH

            def __init__(self):
                self.calls = []

            def post_photo(self, *_args, **_kwargs):
                self.calls.append("post_photo")
                return None

            def post_text(self, *_args, **_kwargs):
                self.calls.append("post_text")
                return None

            def post_story(self, *_args, **_kwargs):
                self.calls.append("post_story")
                return self.AMBIGUOUS_PUBLISH

        fake = _FakeFacebook()
        ayarlar = {
            "posting": {"max_daily_posts": 9},
            "facebook": {"enabled": True},
            "instagram": {"enabled": False},
            "threads": {"enabled": False},
        }
        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fake), \
             mock.patch.object(publisher, "save_posted_news") as save:
            self.assertTrue(publisher.run(), "belirsiz sonuc calisma hatasi degil")

        self.assertEqual(fake.calls, ["post_photo", "post_text", "post_story"])
        output = self._stage_cagrilari()[-1][1][2]
        self.assertEqual(output["outcome"], "ambiguous")
        story = output["story_status"]["facebook"]
        self.assertTrue(story["ambiguous"], "story belirsiz olarak isaretlenmeli")
        self.assertEqual(story["error"], "ambiguous_result")
        self.assertFalse(story["success"], "kesin basarisi olarak gosterilmemeli")
        save.assert_called_once()
        kayit = save.call_args.args[0]
        self.assertEqual(len(kayit["posts"]), 1)
        self.assertTrue(kayit["posts"][0]["ambiguous"])
        self.assertEqual(kayit["posts"][0]["outcome"], "ambiguous")
        self.assertEqual(kayit["daily_counts"], {}, "günlük başarı sayısına eklenmemeli")
        mesaj = self._bildirim_mesaji()
        self.assertIn("Sonucu belirsiz", mesaj)
        self.assertIn("FB Story", mesaj)
        self.assertIn("belirsiz", mesaj)
        self.assertIn("⚠️", mesaj)

    def test_story_belirsiz_kayit_yazilamadiginda_hata_gorunur(self):
        self.image_output["image_paths"] = [str(self.gorsel1)]
        self.image_output["image_path"] = str(self.gorsel1)

        class _FakeFacebook:
            AMBIGUOUS_PUBLISH = publisher.fb_platform.AMBIGUOUS_PUBLISH

            def post_photo(self, *_args, **_kwargs):
                return None

            def post_text(self, *_args, **_kwargs):
                return None

            def post_story(self, *_args, **_kwargs):
                return self.AMBIGUOUS_PUBLISH

        ayarlar = {
            "posting": {"max_daily_posts": 9},
            "facebook": {"enabled": True},
            "instagram": {"enabled": False},
            "threads": {"enabled": False},
        }
        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", _FakeFacebook()), \
             mock.patch.object(publisher, "save_posted_news", return_value=False):
            self.assertTrue(publisher.run())

        output = self._stage_cagrilari()[-1][1][2]
        story = output["story_status"]["facebook"]
        self.assertTrue(story["ambiguous"])
        self.assertEqual(story["error"], "ambiguous_result_unrecorded")
        self.assertTrue(output["ambiguous_record_failed"])
        self.assertIn("kaydı yazılamadı", self._bildirim_mesaji())

    def test_belirsiz_kayit_yazilamadiginda_hata_gorunur(self):
        class _FakeFacebook:
            AMBIGUOUS_PUBLISH = publisher.fb_platform.AMBIGUOUS_PUBLISH

            def post_photos(self, *_args, **_kwargs):
                return self.AMBIGUOUS_PUBLISH

            def post_photo(self, *_args, **_kwargs):
                return "olmamali"

            def post_text(self, *_args, **_kwargs):
                return "olmamali"

        with mock.patch.object(publisher, "fb_platform", _FakeFacebook()), \
             mock.patch.object(publisher, "save_posted_news", return_value=False), \
             mock.patch.object(publisher, "log") as log:
            self.assertTrue(publisher.run())

        output = self._stage_cagrilari()[-1][1][2]
        self.assertEqual(output["outcome"], "ambiguous")
        self.assertTrue(output["platform_results"]["facebook"]["ambiguous"])
        self.assertEqual(output["platform_results"]["facebook"]["error"], "ambiguous_result_unrecorded")
        self.assertTrue(output["ambiguous_record_failed"])
        mesajlar = [str(c.args[0]) for c in log.call_args_list if c.args]
        self.assertTrue(
            any("kaydı yazılamadı" in m or "kaydedilemedi" in m for m in mesajlar),
            "kayit yazma hatasi ERROR seviyesinde loglanmali",
        )
        self.assertIn("kaydı yazılamadı", self._bildirim_mesaji())

    def test_belirsiz_kayit_persist_devre_disinda_hata_gorunur(self):
        class _FakeFacebook:
            AMBIGUOUS_PUBLISH = publisher.fb_platform.AMBIGUOUS_PUBLISH

            def post_photos(self, *_args, **_kwargs):
                return self.AMBIGUOUS_PUBLISH

            def post_photo(self, *_args, **_kwargs):
                return "olmamali"

            def post_text(self, *_args, **_kwargs):
                return "olmamali"

        with mock.patch.object(publisher, "fb_platform", _FakeFacebook()), \
             mock.patch.object(publisher, "_is_persist_state_enabled", return_value=False), \
             mock.patch.object(publisher, "save_posted_news") as save:
            self.assertTrue(publisher.run())

        output = self._stage_cagrilari()[-1][1][2]
        self.assertTrue(output["platform_results"]["facebook"]["ambiguous"])
        self.assertEqual(output["platform_results"]["facebook"]["error"], "ambiguous_result_unrecorded")
        self.assertTrue(output["ambiguous_record_failed"])
        self.assertFalse(save.called, "PERSIST_STATE=false iken kayit dosyasi yazilmamali")
        self.assertIn("kaydı yazılamadı", self._bildirim_mesaji())


class CagriSirasiTestleri(_PublisherTemel):
    """B-11: platform cagri sirasi."""

    def test_sira_fb_threads_story_instagram_fb_story(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        fb.post_story.return_value = "fb-story"
        threads = mock.MagicMock()
        threads.post_carousel.return_value = "threads-1"
        ig = mock.MagicMock()
        ig.post_story.return_value = "ig-story"

        ayarlar = self._ayarlar()
        ayarlar["facebook"] = {"enabled": True}
        ayarlar["threads"] = {"enabled": True, "mode": "text_image_carousel"}
        ayarlar["instagram"] = {"enabled": True}

        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "threads_platform", threads), \
             mock.patch.object(publisher, "ig_platform", ig):
            publisher.run()

        self.assertEqual(fb.mock_calls[0][0], "post_photos")
        threads.post_carousel.assert_called_once()
        ig.post_story.assert_called_once_with(self.story_karti)
        fb.post_story.assert_called_once_with(self.story_karti)

    def test_threads_text_only_modu_metin_gonderir(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        threads = mock.MagicMock()
        threads.post_text.return_value = "t-1"
        ayarlar = self._ayarlar()
        ayarlar["threads"] = {"enabled": True, "mode": "text_only"}

        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "threads_platform", threads):
            publisher.run()

        threads.post_text.assert_called_once_with("Paylasim metni")
        self.assertEqual(threads.post_with_image.call_count, 0)

    def test_threads_text_and_image_modu_tek_gorsel(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        threads = mock.MagicMock()
        threads.post_with_image.return_value = "t-2"
        ayarlar = self._ayarlar()
        ayarlar["threads"] = {"enabled": True, "mode": "text_and_image"}

        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "threads_platform", threads):
            publisher.run()

        args = threads.post_with_image.call_args.args
        self.assertEqual(args[0], "Paylasim metni")
        self.assertEqual(args[1], str(self.gorsel1))

    def test_threads_carousel_tek_gorselde_gorsel_moduna_duser(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        threads = mock.MagicMock()
        threads.post_with_image.return_value = "t-3"
        self.image_output["image_paths"] = [str(self.gorsel1)]
        ayarlar = self._ayarlar()
        ayarlar["threads"] = {"enabled": True, "mode": "text_image_carousel"}

        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "threads_platform", threads):
            publisher.run()

        self.assertEqual(threads.post_carousel.call_count, 0)
        threads.post_with_image.assert_called_once()

    def test_threads_kapaliysa_cagrilmaz(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        threads = mock.MagicMock()

        with mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "threads_platform", threads):
            publisher.run()

        self.assertEqual(threads.mock_calls, [])

    def test_threads_istisnasi_yayini_durdurmaz(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        threads = mock.MagicMock()
        threads.post_text.side_effect = RuntimeError("threads coktu")
        ayarlar = self._ayarlar()
        ayarlar["threads"] = {"enabled": True, "mode": "text_only"}

        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "threads_platform", threads):
            self.assertTrue(publisher.run(), "threads hatasi akisi bozmamali")
        fb.post_photos.assert_called_once()

    def test_telegram_bildirimi_her_zaman_en_sonda(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        bildirim = mock.MagicMock()
        with mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "_send_telegram_notification", bildirim):
            publisher.run()

        bildirim.assert_called_once()
        kwargs = bildirim.call_args.kwargs
        self.assertTrue(kwargs["platform_results"]["facebook"]["success"])
        self.assertEqual(kwargs["article"], self.article)


class StoryKosullariTestleri(_PublisherTemel):
    """B-11: story akislari icin kosullar."""

    def test_kimlik_yoksa_story_denenmez(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        ig = mock.MagicMock()
        ayarlar = self._ayarlar()
        ayarlar["facebook"] = {"enabled": True}
        ayarlar["instagram"] = {"enabled": True}

        with mock.patch.dict(os.environ, {"IG_USER_ID": "", "IG_ACCESS_TOKEN": ""}, clear=False), \
             mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "ig_platform", ig):
            publisher.run()

        self.assertEqual(ig.post_story.call_count, 0, "kimlik yoksa IG story denenmemeli")

    def test_story_karti_yoksa_story_denenmez(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        ig = mock.MagicMock()
        ayarlar = self._ayarlar()
        ayarlar["facebook"] = {"enabled": True}
        ayarlar["instagram"] = {"enabled": True}

        with mock.patch.object(publisher, "_build_story_card", return_value=None), \
             mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "ig_platform", ig):
            publisher.run()

        self.assertEqual(ig.post_story.call_count, 0)

    def test_fb_test_modu_story_gonderilmez_ama_notification_gider(self):
        fb = mock.MagicMock()
        bildirim = mock.MagicMock()
        ayarlar = self._ayarlar()
        ayarlar["facebook"] = {"enabled": True}
        ayarlar["instagram"] = {"enabled": True}
        ig = mock.MagicMock()
        ig.post_story.return_value = "ig-live"

        with mock.patch.dict(os.environ, {"SADECE_FACEBOOK_TEST": "true"}, clear=False), \
             mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "fb_platform", fb), \
             mock.patch.object(publisher, "ig_platform", ig), \
             mock.patch.object(publisher, "_send_telegram_notification", bildirim):
            self.assertTrue(publisher.run())

        self.assertEqual(fb.post_photos.call_count, 0, "fb test modunda gercek paylasim yok")
        self.assertEqual(fb.post_story.call_count, 0)
        bildirim.assert_called_once()
        output = self._stage_cagrilari()[-1][1][2]
        self.assertIsNone(output["post_id"])
        self.assertFalse(output["platform_results"]["facebook"]["attempted"])
        self.assertEqual(output["platform_results"]["instagram_story"]["id"], "ig-live")
        publisher._record_posted.assert_not_called()

    def test_story_karti_kosu_sonunda_silinir(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        Path(self.story_karti).write_bytes(b"story")

        with mock.patch.object(publisher, "fb_platform", fb):
            publisher.run()

        self.assertFalse(Path(self.story_karti).exists(), "gecici story karti silinmeli")


class KararKapilariTestleri(_PublisherTemel):
    """B-11: yayin oncesi kapilar ve durum gecisleri."""

    def test_image_asamasi_tamamlanmamis_sa_paylasim_yok(self):
        fb = mock.MagicMock()
        pipeline = self._pipeline()
        pipeline["stages"]["image"]["status"] = "error"
        with mock.patch.object(publisher, "get_pipeline", return_value=pipeline), \
             mock.patch.object(publisher, "fb_platform", fb):
            self.assertFalse(publisher.run())
        self.assertEqual(fb.mock_calls, [], "image asamasi bitmeden platforma cikilmamali")

    def test_metin_yoksa_paylasim_yok(self):
        self.image_output["post_text"] = ""
        fb = mock.MagicMock()
        with mock.patch.object(publisher, "fb_platform", fb):
            self.assertFalse(publisher.run())
        self.assertEqual(fb.mock_calls, [])

    def test_gorsel_test_modu_paylasmaz_skip_isaretler(self):
        with mock.patch.dict(os.environ, {"IMAGE_TEST_MODE": "true"}, clear=False), \
             mock.patch.object(publisher, "fb_platform") as fb:
            self.assertTrue(publisher.run())

        self.assertEqual(fb.mock_calls, [])
        adlar = [c[1][0] for c in self._stage_cagrilari()]
        self.assertIn("publish", adlar)
        cikti = self._stage_cagrilari()[-1][1][2]
        self.assertEqual(cikti["skip_reason"], "image_test_mode")

    def test_gunluk_limit_dolunca_paylasim_yok(self):
        fb = mock.MagicMock()
        with mock.patch.object(publisher, "_check_daily_limit", return_value=False), \
             mock.patch.object(publisher, "fb_platform", fb):
            self.assertFalse(publisher.run())
        self.assertEqual(fb.mock_calls, [])

    def test_manuel_oncelik_gunluk_limiti_atlar(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-1"
        self.image_output["article"] = dict(self.article, manual_priority=True)

        with mock.patch.object(publisher, "_check_daily_limit", return_value=False), \
             mock.patch.object(publisher, "fb_platform", fb):
            self.assertTrue(publisher.run())
        fb.post_photos.assert_called_once()

    def test_skor_bazli_atlama_paylasmaz(self):
        fb = mock.MagicMock()
        with mock.patch.object(publisher, "_check_skip_probability", return_value=(False, "")), \
             mock.patch.object(publisher, "fb_platform", fb):
            self.assertTrue(publisher.run())
        self.assertEqual(fb.mock_calls, [])
        self.assertEqual(self._stage_cagrilari()[-1][1][2]["skip_reason"], "score_based")

    def test_basarili_paylasim_yayin_durumunu_done_yapar(self):
        fb = mock.MagicMock()
        fb.post_photos.return_value = "post-42"
        with mock.patch.object(publisher, "fb_platform", fb):
            publisher.run()

        son = self._stage_cagrilari()[-1][1]
        self.assertEqual(son[1], "done")
        self.assertEqual(son[2]["post_id"], "post-42")
        self.assertEqual(son[2]["outcome"], "success")
        publisher._record_posted.assert_called_once()
        publisher._record_shared_variant_cooldowns.assert_called_once()

    def test_gercek_id_yoksa_yayin_hatasi_ve_gecmis_yok(self):
        for response in (None, "test_mode_skip"):
            with self.subTest(response=response), mock.patch.object(
                publisher, "_publish_to_facebook", return_value=response
            ):
                self.assertFalse(publisher.run())
                _, status, output, _ = self._stage_cagrilari()[-1][1]
                self.assertEqual(status, "error")
                self.assertFalse(output["success"])
                self.assertIsNone(output["post_id"])
        publisher._record_posted.assert_not_called()
        publisher._record_shared_variant_cooldowns.assert_not_called()

    def test_tum_platformlar_test_modu_sahte_id_kaydetmez(self):
        with mock.patch.dict(os.environ, {"TUM_PLATFORMLAR_TEST": "true"}), \
             mock.patch.object(publisher, "_publish_to_facebook") as fb:
            self.assertTrue(publisher.run())
        fb.assert_not_called()
        _, status, output, _ = self._stage_cagrilari()[-1][1]
        self.assertEqual(status, "done")
        self.assertEqual(output["outcome"], "test")
        self.assertFalse(output["success"])
        self.assertTrue(output["skipped"])
        self.assertIsNone(output["post_id"])
        publisher._record_posted.assert_not_called()
        publisher._record_shared_variant_cooldowns.assert_not_called()

    def test_platform_sonuclari_bagimsiz_ve_kismi_basari_idleri_korunur(self):
        ayarlar = self._ayarlar()
        for platform in ("facebook", "instagram", "threads"):
            ayarlar[platform]["enabled"] = True
        with mock.patch.object(publisher, "load_config", return_value=ayarlar), \
             mock.patch.object(publisher, "_publish_to_facebook", side_effect=RuntimeError("FB hata")), \
             self._fb() as fb, self._threads() as threads, self._ig() as ig:
            fb.post_story.return_value = "story_success_no_id"
            threads.post_text.return_value = "threads-42"
            ig.post_story.return_value = "ig-42"
            self.assertTrue(publisher.run())
        _, status, output, _ = self._stage_cagrilari()[-1][1]
        self.assertEqual(status, "done")
        self.assertEqual(output["outcome"], "partial_success")
        self.assertIsNone(output["post_id"])
        results = output["platform_results"]
        self.assertFalse(results["facebook"]["success"])
        self.assertEqual(results["facebook_story"]["error"], "success_without_id")
        self.assertEqual(results["facebook_story"]["id"], "")
        self.assertEqual(results["threads"]["id"], "threads-42")
        self.assertEqual(results["instagram_story"]["id"], "ig-42")
        publisher._record_posted.assert_not_called()
        publisher._record_shared_variant_cooldowns.assert_not_called()

    def test_gercek_bildirim_sozlesmesi_ve_kayit_hatasi(self):
        for fb_id, threads_id, saved, heading in (
            ("fb-live-42", "threads-live-42", True, "Paylaşım yapıldı!"),
            (None, "threads-live-42", True, "Kısmi yayın başarısı"),
            (None, None, True, "Doğrulanmış yayın yok"),
            ("fb-live-42", "threads-live-42", False, "Paylaşım yapıldı!"),
        ):
            with self.subTest(fb_id=fb_id, threads_id=threads_id, saved=saved):
                ayarlar = self._ayarlar()
                ayarlar["threads"]["enabled"] = True
                with mock.patch.object(publisher, "set_stage", return_value=saved), \
                     mock.patch.object(publisher, "load_config", return_value=ayarlar), \
                     mock.patch.object(publisher, "_publish_to_facebook", return_value=fb_id) as fb, \
                     self._threads() as threads, \
                     mock.patch.object(publisher, "_send_telegram_notification", self._gercek_bildirim), \
                     mock.patch.object(publisher.tg_platform, "send_message", return_value=True) as send, \
                     mock.patch.object(publisher, "log") as log:
                    threads.post_text.return_value = threads_id
                    self.assertEqual(publisher.run(), bool(fb_id or threads_id))

                fb.assert_called_once()
                threads.post_text.assert_called_once()
                send.assert_called_once()
                message = send.call_args.args[0]
                self.assertIn(heading, message)
                self.assertEqual("pipeline.json dosyasına kaydedilemedi" in message, not saved)
                for post_id in (fb_id, threads_id):
                    if post_id:
                        self.assertIn(post_id, message)
                self.assertEqual(log.call_args_list.count(mock.call("[PUBLISH] Facebook ana gonderisi yayinlandi")), int(bool(fb_id)))
                if not saved:
                    errors = [call.args[0] for call in log.call_args_list if call.args[1:] == ("ERROR",)]
                    self.assertTrue(any("kaydedilemedi" in line and fb_id in line and threads_id in line for line in errors))
                    self.assertNotIn(mock.call("Paylaşım yapıldı"), log.call_args_list)

    def test_kritik_istisna_yakalanir_ve_hata_durumu_yazilir(self):
        with mock.patch.object(publisher, "load_config", side_effect=RuntimeError("config bozuk")):
            self.assertFalse(publisher.run())

        son = self._stage_cagrilari()[-1][1]
        self.assertEqual(son[1], "error")
        self.assertIn("config bozuk", son[3])


if __name__ == "__main__":
    unittest.main()
