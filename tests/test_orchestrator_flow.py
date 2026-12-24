"""OTX-111: orchestrator akisinin karakterizasyon testleri.

Korunan davranis (B-05, B-06, B-07):
  - Gunluk limit ve minimum paylasim araligi kapilari.
  - Fetch/puanlama "yumusak atlama" (soft skip) nedenleri.
  - Yayin atlamasi (score_based / publish skip_reason) nedenleri.
  - `_send_no_share_report` mesajinda yer alan sayilar ve sebep.
  - Karar sirasi: haftalik rapor -> gunluk limit -> minimum aralik -> pipeline.

Testler urun kodunu degistirmez; yalnizca dis sinirlari (dosya sistemi, ag,
saat) sahteler. Akis icin gercek `orchestrator.main()` cagrilir; agir ajanlar
`_run_agent` uzerinden sahte cevap dondurur, boylece aga hic cikilmaz.
"""
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from core import helpers, orchestrator
from tests.fakes.sinir import SahteSaat, SahteTelegram, sabit_saat


class _Temel(unittest.TestCase):
    """Gercek main() akisini izole bir gecici proje kokunde calistirir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.kok = Path(self._tmp.name)
        for alt in ("data", "queue", "config"):
            (self.kok / alt).mkdir()
        (self.kok / "config" / "settings.json").write_text(
            json.dumps(
                {
                    "posting": {
                        "max_daily_posts": 9,
                        "min_post_interval_hours": 0,
                        "min_post_interval_minutes": 0,
                    },
                    "threads": {"enabled": False},
                    "instagram": {"enabled": False},
                    "facebook": {"enabled": True},
                }
            ),
            encoding="utf-8",
        )
        self.saat = SahteSaat(sabit_saat(2026, 1, 5, 9, 30))  # Pazartesi 09:30 TR
        self.tg = SahteTelegram()

    def tearDown(self):
        self._tmp.cleanup()

    # ── altyapi ────────────────────────────────────────────────────────────
    def _posted_news(self):
        """Diskten okur; boylece orchestrator'un yazdigi durum gorunur."""
        yol = self.kok / "data" / "posted_news.json"
        if not yol.exists():
            return {"posts": [], "daily_counts": {}, "last_check_time": None, "stats": {}}
        return json.loads(yol.read_text(encoding="utf-8"))

    def _ayarlar(self):
        return json.loads((self.kok / "config" / "settings.json").read_text(encoding="utf-8"))

    def _akis_yamalari(self, ayarlar=None, dis_sinir=True, **ek):
        """main() akisi icin ortak yama seti.

        Anahtarlar gercek fonksiyon/ozellik adlaridir; `ek` ile verilen ayni adli
        yama varsayilani ezer. Degerler: mock.patch nesnesi, mock.MagicMock ya da
        dogrudan cagrilabilir (side-effect/return_value olarak).
        """
        secili = {
            "load_config": mock.MagicMock(return_value=self._ayarlar() if ayarlar is None else ayarlar),
            "get_turkey_now": self.saat,
            "_log_run_start_context": mock.MagicMock(),
            "init_pipeline": mock.MagicMock(return_value=True),
            "_log_source_health": mock.MagicMock(),
            "_log_image_summary": mock.MagicMock(),
            # Haftalik rapor kendi testinde ele alinir; akis testlerinde varsayilan
            # olarak devre disi (aksi halde her Pazartesi kosusunda mesaj ekler).
            "_send_weekly_report_if_needed": mock.MagicMock(),
            # Agir ajanlar varsayilan olarak HIC calismaz: kapi yanlislikla
            # acilirsa test gercek aga cikmak yerine hizli basarisiz olur.
            "_run_agent": mock.MagicMock(return_value=False),
            "_log_stage_error": mock.MagicMock(return_value="test: agir ajanlar kapali"),
        }
        if dis_sinir:
            secili["get_posted_news"] = self._posted_news

        secili.update(ek)

        yamalar = [
            mock.patch.dict(
                os.environ,
                {"PERSIST_STATE": "false", "RUN_STARTED_AT_TR": "2026-01-05 09:30:00"},
                clear=True,
            ),
            mock.patch.object(helpers, "get_turkey_now", lambda: self.saat()),
            mock.patch.object(orchestrator.tg_platform, "send_message", side_effect=self.tg.send_message),
        ]
        for ad, deger in secili.items():
            # Gecirilen deger hazir bir patch nesnesiyse dogrudan kullan; aksi
            # halde (mock/callable) ilgili alani onunla degistir.
            hazir_patch = isinstance(deger, type(mock.patch.object(orchestrator, ad)))
            yamalar.append(deger if hazir_patch else mock.patch.object(orchestrator, ad, deger))
        return yamalar

    def _calistir(self, *yamalar):
        with ExitStack() as yigin:
            for yama in yamalar:
                yigin.enter_context(yama)
            orchestrator.main()

    def _calistir_akis(self, ayarlar=None, **ek):
        self._calistir(*self._akis_yamalari(ayarlar=ayarlar, **ek))

    def _sinirlarla(self, *ek_yamalar):
        """main() disinda bir fonksiyonu yalnizca dis sinirlar sahteyken calistirir."""
        yigin = ExitStack()
        yigin.enter_context(mock.patch.object(orchestrator, "get_posted_news", side_effect=self._posted_news))
        yigin.enter_context(
            mock.patch.object(orchestrator.tg_platform, "send_message", side_effect=self.tg.send_message)
        )
        for yama in ek_yamalar:
            yigin.enter_context(yama)
        return yigin

    def _posted_yaz(self, posts=None, daily_counts=None):
        (self.kok / "data" / "posted_news.json").write_text(
            json.dumps(
                {
                    "posts": posts or [],
                    "daily_counts": daily_counts or {},
                    "last_check_time": None,
                    "stats": {},
                }
            ),
            encoding="utf-8",
        )


class GunlukLimitVeAralikTestleri(_Temel):
    """B-06/B-07: limit ve aralik kapilari pipeline'a girmeden durdurur."""

    def test_gunluk_limit_dolunca_pipeline_baslamaz(self):
        """Gunluk limit dolduysa: pipeline yok, no-share raporu var."""
        self._posted_yaz(daily_counts={"2026-01-05": 9})
        init_pipeline = mock.MagicMock(return_value=True)

        self._calistir_akis(init_pipeline=init_pipeline)

        self.assertEqual(init_pipeline.call_count, 0, "limit doluyken pipeline baslatilmamali")
        self.assertEqual(len(self.tg.mesajlar), 1)
        self.assertIn("daily_limit_reached", self.tg.mesajlar[0])

    def test_minimum_aralik_dolmadan_paylasim_yok(self):
        """Son paylasimdan 30 dk gecti, gereken 60 dk -> durur."""
        ayarlar = self._ayarlar()
        ayarlar["posting"]["min_post_interval_minutes"] = 60
        self._posted_yaz(
            posts=[{"title": "eski", "posted_at": sabit_saat(2026, 1, 5, 9, 0).isoformat()}],
            daily_counts={"2026-01-05": 1},
        )
        init_pipeline = mock.MagicMock(return_value=True)

        self._calistir_akis(ayarlar=ayarlar, init_pipeline=init_pipeline)

        self.assertEqual(init_pipeline.call_count, 0)
        self.assertIn("min_post_interval_not_reached", self.tg.mesajlar[0])

    def test_aralik_dolduysa_pipeline_baslar(self):
        """Son paylasimdan 90 dk gecti, gereken 60 dk -> pipeline sirayla calisir."""
        ayarlar = self._ayarlar()
        ayarlar["posting"]["min_post_interval_minutes"] = 60
        self._posted_yaz(
            posts=[{"title": "eski", "posted_at": sabit_saat(2026, 1, 5, 8, 0).isoformat()}],
            daily_counts={"2026-01-05": 1},
        )
        init_pipeline = mock.MagicMock(return_value=True)
        adlar = []

        def _ajan(ad, _fn):
            adlar.append(ad)
            return True

        self._calistir_akis(
            ayarlar=ayarlar,
            init_pipeline=init_pipeline,
            _run_agent=_ajan,
            _is_score_skipped=mock.MagicMock(return_value=(False, "")),
            _is_publish_skipped=mock.MagicMock(return_value=(False, "")),
        )

        self.assertEqual(init_pipeline.call_count, 1)
        self.assertEqual(
            adlar,
            ["agent_fetcher", "agent_scorer", "agent_writer", "agent_image", "agent_publisher"],
            "pipeline asama sirasi degismemeli (B-07)",
        )

    def test_karar_sirasi_haftalik_rapor_once_limit_sonra(self):
        """Haftalik rapor gunluk limitten once gonderilir (B-06)."""
        kayit = []

        def _haftalik(_posted_data):
            kayit.append("haftalik_rapor")
            self.tg.send_message("Haftalik Rapor\n\nHafta: 2025-W53")

        def _limit(*_a, **_k):
            kayit.append("gunluk_limit")
            return False

        self._calistir_akis(_send_weekly_report_if_needed=_haftalik, _check_daily_limit=_limit)

        self.assertEqual(kayit[:2], ["haftalik_rapor", "gunluk_limit"])

    def test_haftalik_rapor_pazartesi_disarida_gonderilmez(self):
        """Gercek haftalik rapor Sali gunu gonderilmez (pazartesi kapisi)."""
        self.saat.an = sabit_saat(2026, 1, 6, 9, 30)  # Sali
        self._calistir(
            *self._akis_yamalari(
                _send_weekly_report_if_needed=orchestrator._send_weekly_report_if_needed,
                _check_daily_limit=mock.MagicMock(return_value=False),
            )
        )

        self.assertEqual(len(self.tg.mesajlar), 1)
        self.assertIn("daily_limit_reached", self.tg.mesajlar[0])
        self.assertNotIn("Haftalik Rapor", self.tg.mesajlar[0])


class NoShareRaporuTestleri(_Temel):
    """B-07: paylasim yoksa gonderilen raporun icerigi."""

    def test_rapor_sayilari_ve_sebebi_icerir(self):
        """fetch/score ciktisindaki sayilar raporda gorunur."""
        with self._sinirlarla(
            mock.patch.object(
                orchestrator,
                "_stage_output",
                side_effect=lambda ad: {
                    "fetch": {"metrics": {"found": 42, "after_duplicate": 17}, "count": 42},
                    "score": {
                        "top_articles": [{"title": "Birinci", "score": 88}],
                        "scored_count": 17,
                        "top_score": 88,
                    },
                }.get(ad, {}),
            )
        ):
            orchestrator._send_no_share_report("no_article_above_threshold", action_no=3)

        rapor = self.tg.mesajlar[0]
        self.assertIn("no_article_above_threshold", rapor)
        self.assertIn("Bulunan haber sayısı: 42", rapor)
        self.assertIn("Filtre sonrası kalan haber sayısı: 17", rapor)
        self.assertIn("AI değerlendirmesine giren haber sayısı: 17", rapor)
        self.assertIn("En yüksek skor: 88", rapor)
        self.assertIn("#1 Birinci", rapor)
        self.assertIn("Paylaşım durumu: Yapılmadı", rapor)

    def test_rapor_gonderilemezse_calisma_durmaz(self):
        """Telegram kapaliysa rapor hatasi akisi bozmaz."""
        self.tg.gonderilsin = False
        with self._sinirlarla(mock.patch.object(orchestrator, "_stage_output", return_value={})):
            orchestrator._send_no_share_report("test", action_no=1)  # istisna atmamali

        self.assertEqual(self.tg.kayit.sayi("send_message"), 1)

    def test_eksik_veriyle_rapor_sifir_gosterir(self):
        """Asama ciktisi yoksa rapor varsayilanlarla uretilir."""
        with self._sinirlarla(mock.patch.object(orchestrator, "_stage_output", return_value={})):
            orchestrator._send_no_share_report("bilinmeyen", action_no=0)

        rapor = self.tg.mesajlar[0]
        self.assertIn("AI değerlendirmesine giren haber sayısı: 0", rapor)
        self.assertIn("İlk 3 haber:\nYok", rapor)
        self.assertIn("bilinmeyen. tetiklemesi", rapor)

    def test_top3_en_fazla_uc_haber(self):
        """Rapor ilk 3 haberi gosterir; fazlasi kirpilir."""
        top = [{"title": f"Haber {i}", "score": 90 - i} for i in range(6)]
        with self._sinirlarla(mock.patch.object(orchestrator, "_stage_output", return_value={})):
            satirlar = orchestrator._format_top3(top)

        self.assertIn("#1 Haber 0", satirlar)
        self.assertIn("#3 Haber 2", satirlar)
        self.assertNotIn("#4", satirlar)


class YumusakAtlamaTestleri(_Temel):
    """B-07: fetch/score hatalarinda yumusak atlama nedenleri."""

    def test_yumusak_skip_metinleri_taninir(self):
        durumlar = {
            "No article found in sources": "no_article_found",
            "no article above threshold": "no_article_above_threshold",
            "AI returned invalid 10-scale score": "ai_invalid_scale_10",
            "invalid_scale_10": "ai_invalid_scale_10",
        }
        for metin, beklenen in durumlar.items():
            with self.subTest(metin=metin):
                self.assertEqual(orchestrator._is_soft_skip_error(metin), (True, beklenen))

    def test_gercek_hata_yumusak_skip_sayilmaz(self):
        for metin in ("HTTP 500", "auth failed", ""):
            with self.subTest(metin=metin):
                self.assertEqual(orchestrator._is_soft_skip_error(metin), (False, ""))

    def test_fetch_yumusak_skip_skip_istatistigi_yazar(self):
        """Fetch soft-skip: skip istatistigi yazilir, hata istatistigi yazilmaz."""
        skip_stat = mock.MagicMock()
        hata_stat = mock.MagicMock()

        self._calistir_akis(
            _run_agent=lambda ad, _fn: ad != "agent_fetcher",
            _log_stage_error=mock.MagicMock(return_value="No article found in sources"),
            _record_skip_stat=skip_stat,
            _record_error_stat=hata_stat,
        )

        skip_stat.assert_called_once_with("no_article_found")
        self.assertEqual(hata_stat.call_count, 0)
        self.assertIn("no_article_found", self.tg.mesajlar[-1])

    def test_fetch_gercek_hata_error_istatistigi_yazar(self):
        """Fetch hard error: FETCH_FAILED hata istatistigi yazilir, skip yazilmaz."""
        skip_stat = mock.MagicMock()
        hata_stat = mock.MagicMock()

        self._calistir_akis(
            _run_agent=lambda ad, _fn: ad != "agent_fetcher",
            _log_stage_error=mock.MagicMock(return_value="HTTP 500"),
            _record_skip_stat=skip_stat,
            _record_error_stat=hata_stat,
        )

        hata_stat.assert_called_once_with("FETCH_FAILED", "HTTP 500")
        self.assertEqual(skip_stat.call_count, 0)

    def test_score_skip_ciktisi_paylasimi_durdurur(self):
        """Scorer basarili ama output.skipped=true -> writer hic calismaz."""
        adlar = []

        def _ajan(ad, _fn):
            adlar.append(ad)
            return True

        self._calistir_akis(
            _run_agent=_ajan,
            _is_score_skipped=mock.MagicMock(return_value=(True, "no_article_above_threshold")),
        )

        self.assertEqual(adlar, ["agent_fetcher", "agent_scorer"])
        self.assertIn("no_article_above_threshold", self.tg.mesajlar[-1])

    def test_publish_skip_ciktisi_raporlanir(self):
        """Publisher basarili ama output.skipped -> skip_reason raporda."""
        self._calistir_akis(
            _run_agent=mock.MagicMock(return_value=True),
            _is_score_skipped=mock.MagicMock(return_value=(False, "")),
            _is_publish_skipped=mock.MagicMock(return_value=(True, "score_based")),
        )

        self.assertIn("score_based", self.tg.mesajlar[-1])

    def test_publisher_preflight_error_is_publish_failed_not_soft_skip(self):
        error = "publisher_preflight_error:scorer_gate_not_verified"
        skip_stat = mock.MagicMock()
        error_stat = mock.MagicMock()
        run_agent = mock.MagicMock(side_effect=lambda name, _fn: name != "agent_publisher")

        self._calistir_akis(
            _run_agent=run_agent,
            _is_score_skipped=mock.MagicMock(return_value=(False, "")),
            _log_stage_error=mock.MagicMock(return_value=error),
            _record_skip_stat=skip_stat,
            _record_error_stat=error_stat,
        )

        run_agent.assert_called()
        self.assertEqual(run_agent.call_args_list[-1].args[0], "agent_publisher")
        error_stat.assert_called_once_with("PUBLISH_FAILED", error)
        skip_stat.assert_not_called()
        self.assertIn(error, self.tg.mesajlar[-1])

    def test_writer_hatasi_pipeline_i_durdurur(self):
        """Writer basarisizsa image/publisher hic cagrilmaz."""
        adlar = []

        def _ajan(ad, _fn):
            adlar.append(ad)
            return ad != "agent_writer"

        hata_stat = mock.MagicMock()
        self._calistir_akis(
            _run_agent=_ajan,
            _log_stage_error=mock.MagicMock(return_value="writer coktu"),
            _record_error_stat=hata_stat,
        )

        self.assertEqual(adlar, ["agent_fetcher", "agent_scorer", "agent_writer"])
        hata_stat.assert_called_once_with("WRITER_FAILED", "writer coktu")

    def test_basarili_akis_no_share_raporu_uretmez(self):
        """Tum asamalar basariliysa no-share raporu uretilmez."""
        self._calistir_akis(
            _run_agent=mock.MagicMock(return_value=True),
            _is_score_skipped=mock.MagicMock(return_value=(False, "")),
            _is_publish_skipped=mock.MagicMock(return_value=(False, "")),
        )

        self.assertEqual(self.tg.mesajlar, [], "basarili akista no-share raporu gitmemeli")


class PipelineBaslatmaHatasiTestleri(_Temel):
    def test_init_pipeline_basarisizsa_hata_istatistigi_ve_rapor(self):
        hata_stat = mock.MagicMock()
        self._calistir_akis(init_pipeline=mock.MagicMock(return_value=False), _record_error_stat=hata_stat)

        hata_stat.assert_called_once()
        self.assertEqual(hata_stat.call_args.args[0], "PIPELINE_INIT_FAILED")
        self.assertIn("Pipeline init failed", self.tg.mesajlar[-1])

    def test_beklenmeyen_istisna_yakalanir_ve_raporlanir(self):
        """main() ic istisnayi yutar, ORCHESTRATOR_CRITICAL yazar, coker degil."""
        hata_stat = mock.MagicMock()
        yamalar = self._akis_yamalari(
            increment_action_trigger=mock.MagicMock(side_effect=RuntimeError("sayac bozuk")),
            _record_error_stat=hata_stat,
        )

        self._calistir(*yamalar)

        kodlar = [c.args[0] for c in hata_stat.call_args_list]
        self.assertIn("ORCHESTRATOR_CRITICAL", kodlar)
        self.assertTrue(any("sayac bozuk" in m for m in self.tg.mesajlar))

    def test_kayit_okunamazsa_no_share_raporu_da_gonderilemez(self):
        """[MEVCUT DAVRANIS, kayit] Durum dosyasi okunamazsa rapor da uretilemez.

        main() istisnayi yakalar ve ORCHESTRATOR_CRITICAL yazar, ancak
        `_send_no_share_report` icinde `get_posted_news()` yeniden cagrildigi
        ve yine hata verdigi icin Telegram'a no-share raporu GITMEZ; bu hata
        ic try/except ile sessizce yutulur. Duzeltme bu kartin kapsami disinda;
        davranis burada oldugu gibi kaydedilir.
        """
        hata_stat = mock.MagicMock()
        yamalar = self._akis_yamalari(
            get_posted_news=mock.MagicMock(side_effect=RuntimeError("veri bozuk")),
            _record_error_stat=hata_stat,
        )

        self._calistir(*yamalar)

        kodlar = [c.args[0] for c in hata_stat.call_args_list]
        self.assertIn("ORCHESTRATOR_CRITICAL", kodlar)
        self.assertEqual(self.tg.mesajlar, [], "durum okunamazsa no-share raporu gitmez (mevcut davranis)")

if __name__ == "__main__":
    unittest.main()
