"""
tests/test_shadow_nitter_health.py — O1: golge toplayicinin BAGIMSIZ Nitter
saglik/onceliklendirme sistemi regresyonlari.

Kapsam (O1 madde 7):
  1. Basarili instance sonraki turda oncelik kazanir.
  2. 429 alan instance gecici bekletilir (kalici olarak silinmez).
  3. 403 ve 404 durumlari AYRI kaydedilir / ayri degerlendirilir.
  4. Zaman asimi siniflandirilir (429 gibi gecici).
  5. Bekleme suresi bitince instance yeniden denenir.
  6. Yeni instance tamamen dislanmaz (kontrollu deneme firsati).
  7. Bozuk saglik JSON dosyasindan guvenli kurtarma.
  8. Saglik dosyasina yazma hatasinda haber toplama DEVAM eder.
  9. Golge toplama normal data/nitter_health.json dosyasini DEGISTIRMEZ.
 10. Normal yayin sisteminin davranisi degismez (fetcher fonksiyonlari HIC degistirilmez).
 11. Thread ve lazy-import senaryolarinda normal saglik kaydina sizinti olmaz.

Ilke: testler gercek data/ dizinine, .env'e, Telegram'a ve aga dokunmaz;
saglik/olcum/onbellek dosyalari gecici dizinlere yonlendirilir.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from netguard import forbid_imports as _forbid_imports, no_network as _no_network
except ModuleNotFoundError:  # `python -m unittest tests.test_x` (kokten) cagrisi
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from netguard import forbid_imports as _forbid_imports, no_network as _no_network

import requests

from core import news_cache, shadow_collector, shadow_metrics, shadow_nitter_health as snh
from agents import agent_fetcher, fetcher_utils

NOW = time.time()


class _GeciciDizin(unittest.TestCase):
    """Her test icin ayri gecici dizin + saglik/olcum/onbellek dosyasi izolasyonu."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.kok = Path(self.tmpdir.name)
        self.health_path = str(self.kok / "shadow_nitter_health.json")
        # Gercek data/shadow_nitter_health.json'a ASLA yazilmaz: saglik dosyasi
        # baglama ozel (contextvar) gecici yola yonlendirilir.
        self._saglik_token = snh.use_health_file(self.health_path)
        self.addCleanup(lambda: snh.reset_health_file(self._saglik_token))
        self._yamalar = [
            patch.object(shadow_metrics, "METRICS_FILE", str(self.kok / "shadow_metrics.json")),
            patch.object(news_cache, "CACHE_FILE", str(self.kok / "news_cache.json")),
            patch.object(shadow_collector, "LOCK_FILE", str(self.kok / ".calisiyor.lock")),
            patch.dict(os.environ, {"SHADOW_NITTER_PRIORITY": "true"}),
        ]
        for yama in self._yamalar:
            yama.start()
            self.addCleanup(yama.stop)
        snh.reset_health()
        self.addCleanup(snh.reset_health)
        fetcher_utils.reset_nitter_health_state()
        self.addCleanup(fetcher_utils.reset_nitter_health_state)

    def health_data(self):
        return json.loads(Path(self.health_path).read_text(encoding="utf-8"))


# ── 1. Basarili instance oncelik kazanir ─────────────────────────────────────

class OncelikSirasi(_GeciciDizin):
    def test_basarili_instance_sonraki_turda_one_gecer(self):
        hosts = ["yavas.example", "hizli.example", "diger.example"]
        # Ilk tur: hizli.example basarisiz (bekletme), digerleri hakkinda gecmis yok.
        snh.record_result("hizli.example", False, reason="http_500", status_code=500)
        # Ikinci tur: yavas.example basarili olur -> kayit birikir.
        snh.record_result("yavas.example", True, article_count=4)
        snh.record_result("diger.example", False, reason="empty_feed")

        plan = snh.plan_hosts(hosts)
        # Basarili instance en onde; hala bekletmede olan en sonda degil, tamamen disarida.
        self.assertEqual(plan["order"][0], "yavas.example")
        self.assertNotIn("hizli.example", plan["order"])
        self.assertIn("hizli.example", plan["deferred"])
        self.assertEqual(plan["reason"], "shadow_health")

    def test_bekletmedeki_instance_onday_degilse_one_gore_siralanir(self):
        """Gecmisi olan basarili instance, gecmisi olmayan yeni instance'tan once gelir."""
        snh.record_result("eski-basarili.example", True, article_count=2)
        snh.record_result("eski-basarili.example", False, reason="timeout")
        snh.record_result("eski-basarili.example", True, article_count=1)
        plan = snh.plan_hosts(["yeni.example", "eski-basarili.example"])
        self.assertEqual(plan["order"][0], "eski-basarili.example")
        self.assertEqual(plan["tiers"]["yeni.example"], 1)

    def test_tek_instance_a_yuk_bindirilmez(self):
        """Oncelik sirasi diger instance'lari listeden cikarmaz."""
        for i in range(5):
            snh.record_result("super.example", True, article_count=10)
        hosts = [f"inst{i}.example" for i in range(4)] + ["super.example"]
        plan = snh.plan_hosts(hosts)
        self.assertEqual(plan["order"][0], "super.example")
        self.assertEqual(sorted(plan["order"]), sorted(hosts))


# ── 2. 429 gecici bekletme ───────────────────────────────────────────────────

class GeciciBekletme(_GeciciDizin):
    def test_429_alan_instance_gecici_bekletilir_ama_silinmez(self):
        entry = snh.record_result("rate.example", False, reason="http_429", status_code=429)
        self.assertEqual(entry["state"], snh.STATE_COOLDOWN)
        self.assertEqual(entry["cooldown_reason"], "http_429")
        self.assertEqual(entry["last_status_code"], 429)
        remaining_dk = (entry["cooldown_until"] - time.time()) / 60.0
        # Kisa/gecici bekletme: 1 saatten az, ama 0'dan buyuk.
        self.assertGreater(remaining_dk, 0)
        self.assertLessEqual(remaining_dk, 60)

        plan = snh.plan_hosts(["rate.example", "temiz.example"])
        self.assertIn("rate.example", plan["deferred"])
        self.assertEqual(plan["order"], ["temiz.example"])
        # Kayit dosyada duruyor (silinmedi / kalici devre disi kalmadi)
        self.assertIn("rate.example", self.health_data()["instances"])
        self.assertNotEqual(snh.host_status(entry), "disabled")

    def test_gecici_hata_kalici_basarisizlik_gibi_ele_alinmaz(self):
        """429 / zaman asimi / baglanti hatalari 'gecici' sayilir."""
        for sinif in (snh.CLASS_HTTP_429, snh.CLASS_TIMEOUT, snh.CLASS_CONNECTION,
                      snh.CLASS_DNS, snh.CLASS_SSL, snh.CLASS_RATE_LIMITED):
            self.assertTrue(snh.is_transient(sinif), sinif)
        for sinif in (snh.CLASS_HTTP_403, snh.CLASS_HTTP_404, snh.CLASS_RSS_DISABLED):
            self.assertFalse(snh.is_transient(sinif), sinif)
        # 429 bekletmesi, 403 bekletmesinden kisa; ikisi de sinirli.
        self.assertLess(snh.cooldown_minutes_for(snh.CLASS_HTTP_429),
                        snh.cooldown_minutes_for(snh.CLASS_HTTP_403))
        self.assertLessEqual(snh.cooldown_minutes_for(snh.CLASS_HTTP_404, 10),
                             snh._COOLDOWN_MAX_MINUTES)

    # ── 2b/5b. Gercek cekis akisinda 429 davranisi (uctan uca) ───────────────
    def test_failover_429_alan_instance_i_atlar_ve_bekletir(self):
        """Gercek `fetch_all_feeds` yolu: 429 alan instance bekletilir, siradaki denenir."""
        import feedparser

        os.environ_backup = {k: os.environ.get(k) for k in
                             ("NITTER_INSTANCES", "NITTER_INSTANCE_ROTATION")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in os.environ_backup.items()])
        os.environ["NITTER_INSTANCES"] = "kotu.example,iyi.example"
        os.environ["NITTER_INSTANCE_ROTATION"] = "sticky"

        cagrilan = []

        def sahte_istek(url, **kwargs):
            cagrilan.append(url)
            if "kotu.example" in url:
                hata = requests.exceptions.HTTPError("429 Too Many Requests")
                hata.response = type("Yanit", (), {"status_code": 429, "text": "too many requests"})()
                raise hata
            return type("Yanit", (), {
                "status_code": 200,
                "content": b"<rss><channel><item><title>Haber</title>"
                           b"<link>https://iyi.example/kullanici/status/1</link></item></channel></rss>",
                "text": "<rss></rss>",
                "raise_for_status": lambda self=None: None,
            })()

        sahte_feed = feedparser.parse(
            b"<rss><channel><item><title>Haber</title>"
            b"<link>https://iyi.example/kullanici/status/1</link></item></channel></rss>")

        with patch.object(agent_fetcher, "fetch_all_feeds", wraps=agent_fetcher.fetch_all_feeds), \
             patch.object(fetcher_utils, "requests") as sahte_requests, \
             patch.object(agent_fetcher, "feedparser") as sahte_feedparser, \
             patch.object(agent_fetcher, "load_config",
                          side_effect=lambda ad: {"feeds": [{"name": "N", "url": "https://kotu.example/u/rss",
                                                             "enabled": True}]} if ad == "sources" else {}), \
             patch.object(agent_fetcher, "_sleep_between_feeds", lambda *a, **k: None), \
             patch.object(agent_fetcher, "_sleep_between_instances", lambda *a, **k: None):
            sahte_requests.exceptions = requests.exceptions
            sahte_requests.get = sahte_istek
            sahte_feedparser.parse = lambda *a, **k: sahte_feed
            with shadow_collector._ShadowNitterBackend():
                makaleler, saglik = agent_fetcher.fetch_all_feeds()

        self.assertEqual(len(makaleler), 1, msg="iyi instance'tan haber gelmeli")
        self.assertTrue(any("iyi.example" in u for u in cagrilan))
        veri = self.health_data()["instances"]
        self.assertEqual(veri["kotu.example"]["last_error_class"], snh.CLASS_HTTP_429)
        self.assertEqual(veri["kotu.example"]["state"], snh.STATE_COOLDOWN)
        self.assertLessEqual(
            (veri["kotu.example"]["cooldown_until"] - time.time()) / 60.0, 60,
            msg="429 kalici degil, kisa bekletme olmali")
        self.assertEqual(veri["iyi.example"]["successes"], 1)

        # SONRAKI TUR: beklemedeki instance aday listesine hic girmez (saglik
        # kaydi ayni dosyadan okunur; bellek sifirlanip diskten yuklenir).
        snh.reset_health()
        with shadow_collector._ShadowNitterBackend():
            adaylar = fetcher_utils._nitter_candidate_urls("https://kotu.example/u/rss")
        aday_hostlar = [__import__("urllib.parse", fromlist=["urlparse"]).urlparse(u).netloc
                        for u in adaylar]
        self.assertNotIn("kotu.example", aday_hostlar,
                         msg="429 alan instance sonraki turda denenmemeli")
        self.assertEqual(aday_hostlar[0], "iyi.example",
                         msg="basarili instance sonraki turda one gecmeli")


# ── 3. 403 / 404 ayrimi ──────────────────────────────────────────────────────

class HataSiniflandirma(_GeciciDizin):
    def test_403_ve_404_ayri_kaydedilir(self):
        snh.record_result("a.example", False, reason="http_403", status_code=403)
        snh.record_result("b.example", False, status_code=404)
        veri = self.health_data()["instances"]
        self.assertEqual(veri["a.example"]["last_error_class"], snh.CLASS_HTTP_403)
        self.assertEqual(veri["a.example"]["last_status_code"], 403)
        self.assertEqual(veri["b.example"]["last_error_class"], snh.CLASS_HTTP_404)
        self.assertEqual(veri["b.example"]["last_status_code"], 404)
        self.assertEqual(veri["a.example"]["error_classes"], {"http_403": 1})
        self.assertEqual(veri["b.example"]["error_classes"], {"http_404": 1})
        self.assertEqual(snh.classify_result(reason="", status_code=403), snh.CLASS_HTTP_403)
        self.assertEqual(snh.classify_result(reason="", status_code=404), snh.CLASS_HTTP_404)

    def test_tum_hata_turleri_ayri_siniflara_duser(self):
        beklenen = {
            "http_403": snh.CLASS_HTTP_403,
            "http_404": snh.CLASS_HTTP_404,
            "http_429": snh.CLASS_HTTP_429,
            "http_502": snh.CLASS_HTTP_OTHER,
            "connection_error": snh.CLASS_CONNECTION,
            "dns_error": snh.CLASS_DNS,
            "ssl_error": snh.CLASS_SSL,
            "timeout": snh.CLASS_TIMEOUT,
            "bot_challenge": snh.CLASS_BOT_CHALLENGE,
            "rate_limited": snh.CLASS_RATE_LIMITED,
            "rss_disabled": snh.CLASS_RSS_DISABLED,
            "empty_feed": snh.CLASS_EMPTY,
        }
        for reason, sinif in beklenen.items():
            self.assertEqual(snh.classify_result(reason=reason), sinif, reason)

    # ── 4. zaman asimi siniflandirmasi ───────────────────────────────────────
    def test_zaman_asimi_siniflandirilir(self):
        self.assertEqual(snh.classify_exception(requests.exceptions.Timeout()), snh.CLASS_TIMEOUT)
        self.assertEqual(snh.classify_exception(requests.exceptions.ReadTimeout()), snh.CLASS_TIMEOUT)
        self.assertEqual(snh.classify_exception(TimeoutError("timed out")), snh.CLASS_TIMEOUT)
        entry = snh.record_result("t.example", False,
                                  error=requests.exceptions.Timeout())
        self.assertEqual(entry["last_error_class"], snh.CLASS_TIMEOUT)
        self.assertTrue(snh.is_transient(entry["last_error_class"]))
        self.assertLessEqual((entry["cooldown_until"] - time.time()) / 60.0, 60)
        # Genel `except` dalinda reason=type(exc).__name__.lower() gelir; bu
        # adlar 'unknown_error' (30 dk) degil, gercek sinif/cooldown olmali.
        self.assertEqual(snh.classify_result(reason="readtimeout"), snh.CLASS_TIMEOUT)
        self.assertEqual(snh.classify_result(reason="connecttimeouterror"), snh.CLASS_TIMEOUT)
        self.assertEqual(snh.cooldown_minutes_for(snh.CLASS_TIMEOUT),
                         snh.cooldown_minutes_for(snh.classify_result(reason="readtimeout")),
                         msg="istisna adi gecici hatayi 30 dk beklemeye dusurmemeli")
        self.assertLess(snh.cooldown_minutes_for(snh.CLASS_TIMEOUT), 30)

    def test_ag_istisnalari_dogru_sinifa_duser(self):
        self.assertEqual(snh.classify_exception(requests.exceptions.SSLError()), snh.CLASS_SSL)
        self.assertEqual(snh.classify_exception(requests.exceptions.ConnectionError()), snh.CLASS_CONNECTION)
        dns = requests.exceptions.ConnectionError(
            "HTTPSConnectionPool: Max retries exceeded (Name or service not known)")
        self.assertEqual(snh.classify_exception(dns), snh.CLASS_DNS)
        self.assertEqual(snh.classify_result(reason="", status_code=200, article_count=3), snh.CLASS_SUCCESS)
        # Istisna ADINDAN gelen reason'lar da ayni sinifa dusmeli (R4).
        self.assertEqual(snh.classify_result(reason="connectionerror"), snh.CLASS_CONNECTION)
        self.assertEqual(snh.classify_result(reason="sslerror"), snh.CLASS_SSL)
        self.assertEqual(snh.classify_result(reason="proxyerror"), snh.CLASS_CONNECTION)
        self.assertEqual(snh.classify_result(reason="gaierror"), snh.CLASS_DNS)
        self.assertEqual(snh.classify_result(reason="readtimeout", error=requests.exceptions.ReadTimeout()),
                         snh.CLASS_TIMEOUT)
        # Bilinmeyen adlar eskisi gibi 'unknown_error' olarak kalir.
        self.assertEqual(snh.classify_result(reason="no_images"), snh.CLASS_UNKNOWN)


# ── 5. Bekletme bitince yeniden deneme ───────────────────────────────────────

class BekletmeSonrasi(_GeciciDizin):
    def test_bekleme_suresi_bitince_instance_yeniden_denenir(self):
        snh.record_result("c.example", False, reason="http_429", status_code=429, persist=False)
        plan = snh.plan_hosts(["c.example", "d.example"])
        self.assertIn("c.example", plan["deferred"])

        # Bekletme suresi gecti (kayit bozulmadan, zamani ileri alarak).
        entry = snh.load_health()["instances"]["c.example"]
        entry["cooldown_until"] = time.time() - 1
        plan = snh.plan_hosts(["c.example", "d.example"])
        self.assertIn("c.example", plan["order"],
                      msg="bekleme bitince instance tekrar denenmeli")
        self.assertNotIn("c.example", plan["deferred"])
        self.assertEqual(plan["tiers"]["c.example"], 3, msg="sirasi sonda ama dislanmis degil")

    def test_tum_havuz_bekletmedeyse_yine_denenir(self):
        for host in ("x.example", "y.example"):
            snh.record_result(host, False, reason="http_429", status_code=429)
        plan = snh.plan_hosts(["x.example", "y.example"])
        self.assertEqual(sorted(plan["order"]), ["x.example", "y.example"])
        self.assertTrue(plan["all_in_cooldown_fallback"])

    def test_basarili_deneme_bekletmeyi_temizler(self):
        snh.record_result("e.example", False, reason="timeout")
        entry = snh.record_result("e.example", True, article_count=2)
        self.assertEqual(entry["state"], snh.STATE_HEALTHY)
        self.assertEqual(entry["cooldown_until"], 0.0)
        self.assertEqual(entry["consecutive_failures"], 0)
        self.assertEqual(entry["last_article_count"], 2)


# ── 6. Yeni instance dislanmaz ───────────────────────────────────────────────

class YeniInstance(_GeciciDizin):
    def test_yeni_instance_tamamen_dislanmaz(self):
        for i in range(6):
            snh.record_result(f"eski{i}.example", True, article_count=1)
        plan = snh.plan_hosts([f"eski{i}.example" for i in range(6)] + ["yepyeni.example"])
        self.assertIn("yepyeni.example", plan["order"])
        self.assertNotIn("yepyeni.example", plan["deferred"])
        # Ust uste hata alan instance da listede kalir (uzun bekletme ile).
        for i in range(5):
            snh.record_result("bozuk.example", False, reason="http_403", status_code=403)
        bozuk = snh.load_health()["instances"]["bozuk.example"]
        self.assertGreater(bozuk["cooldown_until"], time.time())
        self.assertLessEqual((bozuk["cooldown_until"] - time.time()) / 60.0,
                             snh._COOLDOWN_MAX_MINUTES + 1)
        self.assertIn("bozuk.example", self.health_data()["instances"])


# ── 7. Bozuk saglik dosyasi ──────────────────────────────────────────────────

class BozukDosya(_GeciciDizin):
    def test_bozuk_saglik_json_guvenli_kurtarilir(self):
        Path(self.health_path).write_text("{bozuk-json", encoding="utf-8")
        snh.reset_health()
        health = snh.load_health()
        self.assertEqual(health["instances"], {})
        self.assertTrue(list(self.kok.glob("shadow_nitter_health.json.corrupt.*")))
        # Kurtarma sonrasi yazma calisiyor
        snh.record_result("yeni.example", False, reason="timeout")
        self.assertIn("yeni.example", self.health_data()["instances"])

    def test_eksik_ve_eski_sema_alanlari_tolere_edilir(self):
        Path(self.health_path).write_text(json.dumps({
            "instances": {
                "eski.example": {"successes": "4", "failures": "1", "state": "bilinmeyen-durum",
                                 "cooldown_until": "gecersiz", "error_classes": {"http_429": "2"}},
                "bozuk-kayit": "bu bir sozluk degil",
                "https://BuyukHarfli.Example/": {"successes": 1},
            }
        }), encoding="utf-8")
        snh.reset_health()
        health = snh.load_health()
        eski = health["instances"]["eski.example"]
        self.assertEqual(eski["successes"], 4)
        self.assertEqual(eski["failures"], 1)
        self.assertEqual(eski["state"], snh.STATE_HEALTHY)
        self.assertEqual(eski["cooldown_until"], 0.0)
        self.assertEqual(eski["error_classes"], {"http_429": 2})
        # Sozluk olmayan bozuk kayit guvenle atlanir, dosya okunmaya devam eder.
        self.assertNotIn("bozuk-kayit", health["instances"])
        self.assertIn("buyukharfli.example", health["instances"])

    def test_rapor_snapshot_dosyaya_dokunmaz(self):
        Path(self.health_path).write_text("{bozuk", encoding="utf-8")
        snh.reset_health()
        onceki = Path(self.health_path).read_bytes()
        anlik = snh.snapshot_for_report()
        self.assertEqual(anlik["instances_tracked"], 0)
        self.assertEqual(Path(self.health_path).read_bytes(), onceki)


# ── 8. Yazma hatasi toplamayi durdurmaz ──────────────────────────────────────

class YazmaHatasi(_GeciciDizin):
    def test_saglik_dosyasina_yazma_hatasi_toplamayi_durdurmaz(self):
        makaleler = [{"title": "H1", "link": "https://ex.com/1", "source_name": "S"}]
        saglik = {"S": {"status": "ok", "count": 1, "detail": "", "attempts": 1}}

        def saglayici():
            # Cekis sirasinda saglik yazimi patlasa bile sonuc donmeli.
            snh.record_result("patlak.example", False, reason="timeout")
            return makaleler, saglik

        with patch.object(snh, "save_health", side_effect=OSError("disk dolu")):
            sonuc = shadow_collector.run_shadow_collect(articles_provider=saglayici)

        self.assertEqual(sonuc["status"], "ok")
        self.assertEqual(sonuc["added"], 1)
        self.assertEqual(shadow_metrics.load_metrics()["totals"]["runs_ok"], 1)

    def test_kayit_fonksiyonu_hic_hata_firlatmaz(self):
        """Yazma patlasa bile exception sizmaz; donen kayit 'yazildi' iddiasinda olmaz."""
        with patch.object(snh, "save_health", side_effect=PermissionError("izin yok")):
            kayit = snh.record_result("x.example", False, reason="http_403", status_code=403)
        # Hata sizmaz; "yazildi" iddiasinda bos kayit doner ve bellek kaydi da
        # geri alinir (dosya ile bellek tutarli kalir).
        self.assertEqual(kayit, snh._empty_entry())
        self.assertNotIn("x.example", snh.load_health()["instances"])

    def test_persist_state_false_iken_diske_yazilmaz(self):
        with patch.dict(os.environ, {"PERSIST_STATE": "false"}):
            snh.record_result("sessiz.example", False, reason="timeout")
        self.assertFalse(Path(self.health_path).exists())
        # Bellekte kayit yine tutuluyor (toplama icinde oncelik calisir)
        self.assertEqual(snh.host_status(snh.load_health()["instances"]["sessiz.example"]),
                         snh.STATE_COOLDOWN)


# ── 9. Golge toplama normal nitter_health.json'a dokunmaz ────────────────────

class NormalSaglikDosyasiKorunur(_GeciciDizin):
    def test_golge_toplama_normal_nitter_sagligini_degistirmez(self):
        normal_yol = self.kok / "data" / "nitter_health.json"
        normal_yol.parent.mkdir(parents=True, exist_ok=True)
        normal_yol.write_text(json.dumps({"instances": {"nitter.test": {
            "state": "ok", "failures": 0, "successes": 2}}}), encoding="utf-8")
        onceki = normal_yol.read_bytes()

        makaleler = [{"title": "T", "link": "https://ex.com/t", "source_name": "S",
                      "source_instance": "diger.example"}]

        def sahte_fetch_all_feeds():
            # Golge cekisi icinde fetcher'in GERCEK kayit fonksiyonu cagrilir:
            # normal dosyaya yazmamali, golge kaydina yazmali.
            agent_fetcher._record_nitter_instance_result(
                "basarili.example", success=False, reason="http_403", status_code=403, blocked=True)
            agent_fetcher._record_nitter_instance_result("diger.example", success=True)
            fetcher_utils._record_nitter_instance_result(
                "baska.example", success=False, reason="http_429", status_code=429)
            return makaleler, {"S": {"status": "ok", "count": 1, "detail": "", "attempts": 1,
                                     "instance": "diger.example"}}

        with patch.dict(os.environ, {"NITTER_HEALTH_STATE": "true"}), \
             patch.object(fetcher_utils, "_NITTER_HEALTH_PATH", str(normal_yol)), \
             patch.object(fetcher_utils, "_nitter_health_cache", None), \
             patch.object(agent_fetcher, "fetch_all_feeds", side_effect=sahte_fetch_all_feeds):
            sonuc = shadow_collector.run_shadow_collect()

        self.assertEqual(sonuc["status"], "ok")
        self.assertEqual(normal_yol.read_bytes(), onceki,
                         msg="golge toplama normal nitter_health.json'u degistirmemeli")
        # Golge kaydi ise gercekten yazildi
        veri = self.health_data()["instances"]
        self.assertEqual(veri["basarili.example"]["last_error_class"], snh.CLASS_HTTP_403)
        self.assertEqual(veri["baska.example"]["last_error_class"], snh.CLASS_HTTP_429)
        # Cekis bitince modul fonksiyonlari eski (normal) hallerine dondu
        import inspect
        self.assertIn("def _record_nitter_instance_result",
                      inspect.getsource(agent_fetcher._record_nitter_instance_result),
                      msg="cekis sonrasi normal nitter kayit fonksiyonu geri gelmeli")
        self.assertIn("entry[\"failures\"]",
                      inspect.getsource(agent_fetcher._record_nitter_instance_result))
        # Normal kayit fonksiyonu hicbir zaman degistirilmedi (yamalanmadi)
        self.assertIsNone(fetcher_utils._NITTER_RESULT_RECORDER.get())

    def test_gercek_varsayilan_yol_normal_dosyaya_yazmaz(self):
        """Gercek _default_fetch_articles yolu (fetch_all_feeds sahtelenmis) da guvenli."""
        normal_yol = self.kok / "data" / "nitter_health.json"
        normal_yol.parent.mkdir(parents=True, exist_ok=True)
        normal_yol.write_text(json.dumps({"instances": {}}), encoding="utf-8")
        onceki = normal_yol.read_bytes()

        def sahte_fetch_all_feeds():
            agent_fetcher._record_nitter_instance_result(
                "sahte.example", success=False, reason="bot_challenge", blocked=True)
            return ([{"title": "T", "link": "https://ex.com/t", "source_name": "S"}],
                    {"S": {"status": "ok", "count": 1, "instance": "sahte.example"}})

        with patch.dict(os.environ, {"NITTER_HEALTH_STATE": "true"}), \
             patch.object(fetcher_utils, "_NITTER_HEALTH_PATH", str(normal_yol)), \
             patch.object(fetcher_utils, "_nitter_health_cache", None), \
             patch.object(agent_fetcher, "fetch_all_feeds", side_effect=sahte_fetch_all_feeds):
            with _no_network():
                sonuc = shadow_collector.run_shadow_collect()

        self.assertEqual(sonuc["status"], "ok")
        self.assertEqual(normal_yol.read_bytes(), onceki)
        self.assertEqual(self.health_data()["instances"]["sahte.example"]["last_error_class"],
                         snh.CLASS_BOT_CHALLENGE)


# ── 10. Normal yayin sistemi etkilenmez ──────────────────────────────────────

class NormalSistemEtkilenmez(_GeciciDizin):
    def test_golge_boyunca_normal_fonksiyonlar_hic_degismez(self):
        """Monkey-patch YOK: cekis sirasinda modul fonksiyonlari ayni nesne kalir."""
        onceki_af = agent_fetcher._record_nitter_instance_result
        onceki_fu = fetcher_utils._record_nitter_instance_result
        onceki_adaylar = fetcher_utils._nitter_candidate_urls
        with shadow_collector._ShadowNitterBackend() as backend:
            self.assertTrue(backend)
            self.assertIs(agent_fetcher._record_nitter_instance_result, onceki_af)
            self.assertIs(fetcher_utils._nitter_candidate_urls, onceki_adaylar)
        self.assertIs(agent_fetcher._record_nitter_instance_result, onceki_af)
        self.assertIs(fetcher_utils._record_nitter_instance_result, onceki_fu)
        self.assertIs(fetcher_utils._nitter_candidate_urls, onceki_adaylar)

    def test_normal_yolda_nitter_health_dosyasi_yazilir(self):
        """Golge calismadiginda normal sistem aynen eskisi gibi yazar (davranis korunur)."""
        normal_yol = self.kok / "nitter_health.json"
        with patch.dict(os.environ, {"NITTER_HEALTH_STATE": "true"}), \
             patch.object(fetcher_utils, "_NITTER_HEALTH_PATH", str(normal_yol)), \
             patch.object(fetcher_utils, "_nitter_health_cache", None):
            fetcher_utils._record_nitter_instance_result(
                "normal.example", success=False, reason="http_429", status_code=429, blocked=True)
            self.assertTrue(normal_yol.exists())
            veri = json.loads(normal_yol.read_text(encoding="utf-8"))
            self.assertEqual(veri["instances"]["normal.example"]["state"], "blocked")
        # Golge kaydi bu islemden etkilenmedi
        self.assertFalse(Path(self.health_path).exists())

    def test_golge_kapaliyken_hicbir_kanca_ayarlanmaz(self):
        """SHADOW_NITTER_PRIORITY=false -> backend devre disi, kanca yok."""
        with patch.dict(os.environ, {"SHADOW_NITTER_PRIORITY": "false"}):
            with shadow_collector._ShadowNitterBackend() as backend:
                self.assertFalse(backend)
                self.assertIsNone(fetcher_utils._NITTER_RESULT_RECORDER.get())
                self.assertIsNone(fetcher_utils._NITTER_CANDIDATE_PROVIDER.get())

    def test_filtreler_ve_yayin_akisina_dokunulmaz(self):
        """Golge provider cikti sekli (2'li tuple) hala kabul edilir; filtre calismaz."""
        makaleler = [{"title": "A", "link": "https://ex.com/a", "source_name": "S"}]
        # Cekis sirasinda yayin/kuyruk/Telegram modulleri import EDILMEZ.
        with _forbid_imports():
            sonuc = shadow_collector.run_shadow_collect(
                articles_provider=lambda: (makaleler, {"S": {"status": "ok", "count": 1}}))
        self.assertEqual(sonuc["status"], "ok")
        # Onbellekte HAM veri var (filtre uygulanmaz)
        self.assertEqual(len(news_cache.load_cache()["items"]), 1)


# ── Onceliklendirme gercek aday uretimine baglanir ──────────────────────────

class AdayUretimi(_GeciciDizin):
    def setUp(self):
        super().setUp()
        self._env = patch.dict(os.environ, {
            "NITTER_INSTANCES": "a.example,b.example,c.example",
            "NITTER_INSTANCE_ROTATION": "sticky",
        })
        self._env.start()
        self.addCleanup(self._env.stop)
        fetcher_utils.reset_nitter_health_state()
        self.addCleanup(fetcher_utils.reset_nitter_health_state)

    def _hosts(self, plan_call):
        if hasattr(fetcher_utils, "_normalize_instance_host"):
            from urllib.parse import urlparse
            return [urlparse(u).netloc for u in plan_call]
        return plan_call

    def test_golge_aday_sirasi_saglik_kaydindan_uretilir(self):
        snh.record_result("c.example", True, article_count=5)
        snh.record_result("a.example", False, reason="http_403", status_code=403)
        with shadow_collector._ShadowNitterBackend():
            urls = fetcher_utils._nitter_candidate_urls("https://a.example/u/rss")
        hostlar = self._hosts(urls)
        self.assertEqual(hostlar[0], "c.example",
                         msg="basarili instance ilk aday olmali")
        self.assertNotIn("a.example", hostlar,
                         msg="bekletmedeki instance adaylardan dusmeli")
        self.assertTrue(all(u.endswith("/u/rss") for u in urls),
                        msg="yol/sorgu normal mantikla aynen korunmali")

    def test_kanca_dogrudan_import_edilen_referansta_da_aktif(self):
        """Modul fonksiyonu yerinde kalir; kanca (contextvar) etkisi her referansta
        ayni sekilde gorulur (lazy import edilen ad dahil)."""
        from agents.fetcher_utils import _record_nitter_instance_result as erken_referans
        normal = agent_fetcher._record_nitter_instance_result
        with shadow_collector._ShadowNitterBackend() as backend:
            self.assertTrue(backend)
            self.assertIs(agent_fetcher._record_nitter_instance_result, normal)
            self.assertEqual(fetcher_utils._NITTER_RESULT_RECORDER.get(), backend.record)
            erken_referans("kanca.example", success=True)
        self.assertEqual(backend.stats["attempted_hosts"], ["kanca.example"])
        self.assertIsNone(fetcher_utils._NITTER_RESULT_RECORDER.get())

    def test_bekleyen_adaylar_limiti_doldurunca_sonraki_saglikli_secenek_secinir(self):
        """Regresyon: aday limiti SIRALAMADAN ONCE uygulanmamali.

        Havuzun ilk 5 adayi (limit) beklemedeyken, siralama tum havuz uzerinde
        yapilmali ve sonraki adaylardaki saglikli instance'lar secilmeli.
        """
        havuz = [f"inst{i}.example" for i in range(7)]
        with patch.dict(os.environ, {"NITTER_INSTANCES": ",".join(havuz)}):
            fetcher_utils.reset_nitter_health_state()
            # Ilk 5 aday beklemede (429), 6. aday gecmiste basarili, 7. aday yeni.
            for host in havuz[:5]:
                snh.record_result(host, False, reason="http_429", status_code=429)
            snh.record_result(havuz[5], True, article_count=4)
            # Kaynak host havuzun uyesi -> self-host kurali devreye girmez.
            with shadow_collector._ShadowNitterBackend():
                hostlar = self._hosts(
                    fetcher_utils._nitter_candidate_urls(f"https://{havuz[0]}/u/rss"))
        self.assertIn(havuz[5], hostlar,
                      msg="ilk 5 aday beklemedeyken sonraki saglikli aday secilmeli")
        self.assertEqual(hostlar[0], havuz[5],
                         msg="saglikli instance ilk aday olmali")
        for host in havuz[:5]:
            self.assertNotIn(host, hostlar, msg="beklemedeki instance denenmemeli")
        self.assertLessEqual(len(hostlar), 5, msg="aday limiti korunmali")

    def test_self_host_cooldown_ve_tum_havuz_bekletmede_de_ilk_kalir(self):
        """Self-host cooldown/siralama disidir; aday limiti self-host'a uygulanmaz.

        Iki durum: (1) self-host beklemede + havuz saglikli, (2) havuzun TAMAMI
        beklemede (son care). Her iki durumda self-host ilk aday ve self-host
        disinda en fazla `limit` (5) havuz adayi donmeli.
        """
        havuz = [f"p{i}.example" for i in range(7)]
        kaynak = "https://kendi-sunucum.example:8080/u/rss"
        with patch.dict(os.environ, {
            "NITTER_INSTANCES": ",".join(havuz),
            "NITTER_MAX_INSTANCES_PER_FEED": "5",
        }):
            fetcher_utils.reset_nitter_health_state()
            # (1) self-host beklemede, havuzda saglikli bir instance var.
            snh.record_result("kendi-sunucum.example", False,
                              reason="http_429", status_code=429)
            snh.record_result("p6.example", True, article_count=4)
            with shadow_collector._ShadowNitterBackend():
                urls = fetcher_utils._nitter_candidate_urls(kaynak)
            self.assertEqual(urls[0], kaynak,
                             msg="self-host beklemede olsa da ilk aday kalmali")
            self.assertEqual(len(urls) - 1, 5,
                             msg="self-host disinda tam 5 havuz adayi donmeli")
            self.assertEqual(self._hosts(urls)[1], "p6.example",
                             msg="havuz adaylari saglik sirasina gore gelmeli")

            # (2) Havuzun tamami beklemede -> son care olarak yine denenir.
            for host in havuz:
                snh.record_result(host, False, reason="http_429", status_code=429)
            with shadow_collector._ShadowNitterBackend():
                urls = fetcher_utils._nitter_candidate_urls(kaynak)
            self.assertEqual(urls[0], kaynak,
                             msg="son care durumunda da self-host ilk aday kalmali")
            self.assertEqual(len(urls) - 1, 5,
                             msg="son care durumunda limit korunmali")
            self.assertTrue(all(u.startswith("https://p") for u in urls[1:]),
                            msg="son care yalnizca havuz adaylarini dondurmeli")

    def test_self_host_instance_golgede_de_ilk_aday_kalir(self):
        """R1 + R2: self-host onceligi korunur; URL yeniden kurulmaz (port/http korunur)."""
        snh.record_result("b.example", True, article_count=5)
        kaynak = "http://kendi-sunucum.example:8080/u/rss"
        with shadow_collector._ShadowNitterBackend():
            urls = fetcher_utils._nitter_candidate_urls(kaynak)
        self.assertEqual(urls[0], kaynak,
                         msg="self-host ilk aday kalmali; sema/port aynen korunmali")
        self.assertEqual(self._hosts(urls)[1], "b.example",
                         msg="kalan adaylar saglik kaydina gore siralanmali")

    def test_golge_disinda_normal_aday_uretimi_degismez(self):
        snh.record_result("c.example", True, article_count=5)
        snh.record_result("a.example", False, reason="http_403", status_code=403)
        normal = fetcher_utils._nitter_candidate_urls("https://a.example/u/rss")
        self.assertEqual(self._hosts(normal)[0], "a.example",
                         msg="normal akista golge kaydi okunmamali")
        # Golge calismasi normal saglik dosyasini (disk + bellek) okumaz/degistirmez.
        normal_yol = self.kok / "nitter_health.json"
        normal_yol.write_text(json.dumps({"instances": {
            "b.example": {"state": "blocked", "blocked_until": time.time() + 9e9,
                          "failures": 3, "successes": 0},
        }}), encoding="utf-8")
        onceki = normal_yol.read_bytes()
        with patch.dict(os.environ, {"NITTER_HEALTH_STATE": "true"}), \
             patch.object(fetcher_utils, "_NITTER_HEALTH_PATH", str(normal_yol)), \
             patch.object(fetcher_utils, "_nitter_health_cache", None):
            with shadow_collector._ShadowNitterBackend():
                golge = fetcher_utils._nitter_candidate_urls("https://a.example/u/rss")
                self.assertIsNone(fetcher_utils._nitter_health_cache,
                                  msg="golge sirasinda normal bellek onbellegi dolmamali")
            self.assertEqual(normal_yol.read_bytes(), onceki,
                             msg="normal saglik dosyasi degismemeli")
            self.assertIn("b.example", self._hosts(golge),
                          msg="golge siralamasi normal nitter_health.json'u okumamali")
            # a.example golge kaydinda bekletmede (403) -> elenir; b.example
            # normal dosyada 'blocked' ama golge kaydinda gecmisi yok -> kalir.
            self.assertEqual(self._hosts(golge), ["c.example", "b.example"],
                             msg="golge sirasi yalnizca golge saglik kaydindan uretilmeli")
            # Golge bitince normal akis normal saglik kaydina doner.
            self.assertEqual(self._hosts(fetcher_utils._nitter_candidate_urls("https://a.example/u/rss")),
                             ["a.example", "c.example"],
                             msg="normal akis normal saglik kaydini kullanmaya devam etmeli")


# ── Rapor / olcum uyumlulugu ────────────────────────────────────────────────

class RaporUyumlulugu(_GeciciDizin):
    def test_rapor_instance_ve_hata_istatistiklerini_icerir(self):
        makaleler = [
            {"title": "A", "link": "https://ex.com/a", "source_name": "N", "source_instance": "iyi.example"},
            {"title": "B", "link": "https://ex.com/b", "source_name": "N", "source_instance": "iyi.example"},
        ]

        def saglayici():
            import agents.agent_fetcher as af
            with shadow_collector._ShadowNitterBackend() as backend:
                af._record_nitter_instance_result("iyi.example", True)
                af._record_nitter_instance_result("kotu.example", False, reason="http_429", status_code=429)
                af._record_nitter_instance_result("yasak.example", False, reason="http_403", status_code=403)
                stats = backend.stats
            return makaleler, {"N": {"status": "ok", "count": 2, "instance": "iyi.example"}}, \
                shadow_collector._shadow_nitter_report(stats, makaleler)

        sonuc = shadow_collector.run_shadow_collect(articles_provider=saglayici)
        nitter = sonuc["nitter"]
        self.assertEqual(nitter["attempted_instances"], 3)
        self.assertEqual(nitter["successful_instances"], 1)
        self.assertEqual(nitter["failed_instances"], 2)
        self.assertEqual(nitter["articles_per_instance"], {"iyi.example": 2})
        self.assertEqual(nitter["top_instance"], "iyi.example")
        self.assertEqual(nitter["error_counts"],
                         {snh.CLASS_HTTP_429: 1, snh.CLASS_HTTP_403: 1})
        self.assertIn("iyi.example", nitter["attempted"])

        # shadow_metrics.json'a aynen islendi ve eski alanlar korunuyor
        kayit = shadow_metrics.load_metrics()["runs"][0]
        self.assertEqual(kayit["nitter"]["attempted_instances"], 3)
        for alan in ("fetched", "added", "sources", "source_health", "started_at"):
            self.assertIn(alan, kayit)
        self.assertEqual(kayit["sources"]["ok"], 1)

    def test_rapor_eski_kayitlarla_uyumlu(self):
        shadow_metrics.record_run({"status": "ok", "fetched": 1, "added": 1,
                                   "sources": {"ok": 1}, "source_health": {}})
        kayit = shadow_metrics.load_metrics()["runs"][0]
        self.assertNotIn("nitter", kayit)
        # --rapor nitter blogu olmayan eski kayitla da calisir
        import contextlib
        import io
        cikti = io.StringIO()
        with contextlib.redirect_stdout(cikti):
            kod = shadow_collector.main(["--rapor"])
        self.assertEqual(kod, 0)
        self.assertNotIn("nitter (golge onceligi)", cikti.getvalue())

    def test_rapor_ciktisinda_nitter_blogu_gorunur(self):
        makaleler = [{"title": "A", "link": "https://ex.com/a", "source_name": "N",
                      "source_instance": "rapor.example"}]

        def saglayici():
            import agents.agent_fetcher as af
            with shadow_collector._ShadowNitterBackend() as backend:
                af._record_nitter_instance_result("rapor.example", True)
                stats = backend.stats
            return (makaleler,
                    {"N": {"status": "ok", "count": 1, "instance": "rapor.example"}},
                    shadow_collector._shadow_nitter_report(stats, makaleler))

        shadow_collector.run_shadow_collect(articles_provider=saglayici)
        import contextlib
        import io
        cikti = io.StringIO()
        with contextlib.redirect_stdout(cikti):
            kod = shadow_collector.main(["--rapor"])
        metin = cikti.getvalue()
        self.assertEqual(kod, 0)
        self.assertIn("nitter (golge onceligi)", metin)
        self.assertIn("denenen=1", metin)
        self.assertIn("en_verimli=rapor.example", metin)


# ── 11. Thread ve lazy-import guvenligi + gercek dosya izolasyonu ───────────

class ThreadVeLazyImportGuvenligi(_GeciciDizin):
    """Golge backend'i YALNIZCA kendi baglamini etkiler; normal saglik kaydi
    ne thread'lerde ne de lazy import edilen referanslarda degisir."""

    def setUp(self):
        super().setUp()
        self.normal_yol = self.kok / "nitter_health.json"
        self._normal_yamalari = [
            patch.dict(os.environ, {"NITTER_HEALTH_STATE": "true"}),
            patch.object(fetcher_utils, "_NITTER_HEALTH_PATH", str(self.normal_yol)),
        ]
        for yama in self._normal_yamalari:
            yama.start()
            self.addCleanup(yama.stop)
        fetcher_utils._nitter_health_cache = None
        self.addCleanup(setattr, fetcher_utils, "_nitter_health_cache", None)
        self.addCleanup(fetcher_utils.reset_nitter_health_state)

    def _golge_veri(self) -> dict:
        """Izole gecici saglik dosyasi (yoksa bos) — gercek data/ okunmaz."""
        if not Path(self.health_path).exists():
            return {"instances": {}}
        return json.loads(Path(self.health_path).read_text(encoding="utf-8"))

    def _normal_kayit_sayisi(self) -> int:
        if not self.normal_yol.exists():
            return 0
        veri = json.loads(self.normal_yol.read_text(encoding="utf-8") or "{}")
        return len((veri.get("instances") or {}))

    def test_paralel_thread_normal_kayda_yazmaya_devam_eder(self):
        """Golge backend'i acikken baska thread'de yapilan kayit NORMAL dosyaya gider."""
        import threading

        hatalar: list = []
        basladi = threading.Event()

        def normal_yayin_threadi():
            try:
                basladi.set()
                agent_fetcher._record_nitter_instance_result(
                    "normal-thread.example", success=False, reason="http_429", status_code=429, blocked=True)
            except Exception as exc:  # thread icinde yutulmasin
                hatalar.append(exc)

        with shadow_collector._ShadowNitterBackend() as backend:
            thread = threading.Thread(target=normal_yayin_threadi)
            thread.start()
            self.assertTrue(basladi.wait(5))
            thread.join(5)
            self.assertFalse(thread.is_alive())
            # Golge baglami kendi kaydini ayri tutar
            agent_fetcher._record_nitter_instance_result(
                "golge-thread.example", success=False, reason="http_403", status_code=403)

        self.assertEqual(hatalar, [])
        normal_veri = json.loads(self.normal_yol.read_text(encoding="utf-8"))
        self.assertIn("normal-thread.example", normal_veri["instances"],
                      msg="baska thread'in kaydi normal nitter_health.json'a gitmeli")
        self.assertNotIn("golge-thread.example", normal_veri["instances"],
                         msg="golge kaydi normal dosyaya sizmamali")
        self.assertIn("golge-thread.example", self._golge_veri()["instances"])
        self.assertNotIn("normal-thread.example", self._golge_veri()["instances"])
        self.assertEqual(backend.stats["attempted_hosts"], ["golge-thread.example"])

    def test_lazy_import_edilen_referans_blok_sonrasi_normal_kayda_doner(self):
        """`with` icinde alinan referans blok bitince NORMAL kayda yazar (sizinti yok)."""
        kacak = None
        with shadow_collector._ShadowNitterBackend():
            from agents.fetcher_utils import _record_nitter_instance_result as kacak

        kacak("gec-import.example", success=False, reason="http_429", status_code=429)
        self.assertIn("gec-import.example",
                      json.loads(self.normal_yol.read_text(encoding="utf-8"))["instances"])
        self.assertNotIn("gec-import.example", self._golge_veri()["instances"],
                         msg="blok sonrasi referans golge kaydina yazmamali")

    def test_zaman_asiminda_kanca_birakiliir_ve_normal_kayit_surer(self):
        """ShadowTimeout (BaseException) sonrasi kanca temizlenir."""
        import signal

        sinyal_oncesi = signal.getsignal(signal.SIGALRM)
        self.addCleanup(signal.signal, signal.SIGALRM, sinyal_oncesi)

        def zaman_asimli_cekim():
            with shadow_collector._ShadowNitterBackend():
                signal.setitimer(signal.ITIMER_REAL, 0.05)
                try:
                    time.sleep(2)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)

        signal.signal(signal.SIGALRM, shadow_collector._on_alarm)
        with self.assertRaises(shadow_collector.ShadowTimeout):
            zaman_asimli_cekim()

        self.assertIsNone(fetcher_utils._NITTER_RESULT_RECORDER.get())
        self.assertIsNone(fetcher_utils._NITTER_CANDIDATE_PROVIDER.get())
        # Zaman asimindan sonra normal kayit calismaya devam eder
        agent_fetcher._record_nitter_instance_result(
            "timeout-sonrasi.example", success=False, reason="timeout")
        self.assertIn("timeout-sonrasi.example",
                      json.loads(self.normal_yol.read_text(encoding="utf-8"))["instances"])

    def test_gercek_varsayilan_saglik_dosyasi_testte_kirletilmez(self):
        """Testler gercek data/shadow_nitter_health.json dosyasini olusturmaz/degistirmez."""
        gercek = Path(snh._DATA_DIR) / "shadow_nitter_health.json"
        onceki = gercek.read_bytes() if gercek.exists() else None
        self.assertNotEqual(Path(self.health_path), gercek,
                            msg="testler izole gecici dosya kullanmali")

        def saglayici():
            # Ozellik: golge backend'iyle kaydeden provider kendi izole dosyasina yazar
            with shadow_collector._ShadowNitterBackend():
                agent_fetcher._record_nitter_instance_result(
                    "izolasyon.example", success=False, reason="http_403", status_code=403)
            return ([{"title": "T", "link": "https://ex.com/t", "source_name": "S"}],
                    {"S": {"status": "ok", "count": 1}})

        shadow_collector.run_shadow_collect(articles_provider=saglayici)
        sonraki = gercek.read_bytes() if gercek.exists() else None
        self.assertEqual(sonraki, onceki,
                         msg="gercek data/shadow_nitter_health.json degismemeli")
        self.assertIn("izolasyon.example", self._golge_veri()["instances"])


if __name__ == "__main__":
    unittest.main()
