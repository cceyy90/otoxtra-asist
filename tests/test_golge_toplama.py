"""
tests/test_golge_toplama.py — O1: golge haber toplama sistemi regresyonlari.

Kapsam (O1 gereksinim sirasi):
  1. Golge toplama basarili calisiyor.
  2. Kilit doluyken guvenle atliyor (atlama sayaci olculuyor).
  3. Normal yayin ve Telegram tarafinda hicbir yan etki olusturmuyor.
  4. posted_news.json, pipeline.json ve last_check_time degismiyor.
  5. Kaynak saglik bilgileri dogru kaydediliyor.
  6. Tekrarlanan haberler dogru ayiklaniyor.
  7. Eski onbellek kayitlari dogru budaniyor.
  8. Hatali veya bos kaynak yanitlari butun gorevi cokertmiyor.
  9. Zamanlanmis gorev ust uste binmiyor.
 10. Guncelleme/geri alma mekanizmasiyla uyumlu calisiyor.
 11. Timer/service kurulumu basarisiz olursa normal Otoxtra calismasi bozulmuyor.

Agercek kaynak testleri ZORUNLU DEGILDIR; fetch tarafi uygun
mock'larla sinanir. Yalnizca gecici dizinler; gercek data/, queue/, .env ve Telegram yok.
"""
import configparser
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

try:
    from netguard import no_network as _no_network, forbid_imports as _forbid_imports
except ModuleNotFoundError:  # `python -m unittest tests.test_x` (kokten) cagrisi
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from netguard import no_network as _no_network, forbid_imports as _forbid_imports

from core import kontrol_probes, news_cache, shadow_collector, shadow_metrics
from core import shadow_nitter_health

DEPO = Path(__file__).resolve().parent.parent
SYSTEMD = DEPO / "sunucu" / "systemd"
GOLGE_SH = DEPO / "sunucu" / "golge_topla.sh"
KUR_SH = DEPO / "sunucu" / "kur.sh"
GERI_YUKLE_SH = DEPO / "sunucu" / "geri_yukle.sh"
GUNCELLEME_ISLEMI = DEPO / "sunucu" / "guncelleme_islemi.py"
YEDEK_SH = DEPO / "sunucu" / "yedek.sh"
SURUM_KURTARMA = DEPO / "sunucu" / "surum_kurtarma.py"

NOW_ISO = datetime.now(timezone.utc).isoformat()


def _birim(ad: str) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str  # buyuk/kucuk harf korunur (systemd anahtarlari)
    cp.read_string((SYSTEMD / ad).read_text(encoding="utf-8"))
    return cp


def _systemd_sure_saniye(metin: str) -> float:
    """systemd sure degerini (orn. '24min', '30', '30s', '1h 30min') saniyeye cevirir.

    Birim belirtilmeyen sayisal degerler systemd sozlesmesine gore saniye kabul edilir.
    """
    ham = (metin or "").strip()
    if not ham:
        raise AssertionError("bos systemd sure degeri")
    birimler = {
        "": 1.0,
        "s": 1.0, "sec": 1.0, "second": 1.0, "seconds": 1.0,
        "m": 60.0, "min": 60.0, "minute": 60.0, "minutes": 60.0,
        "h": 3600.0, "hr": 3600.0, "hour": 3600.0, "hours": 3600.0,
    }
    toplam = 0.0
    konum = 0
    for eslesme in re.finditer(r"(\d+(?:\.\d+)?)\s*([a-zA-Z]*)", ham):
        if ham[konum:eslesme.start()].strip():
            raise AssertionError(f"gecersiz systemd suresi: {metin!r}")
        konum = eslesme.end()
        sayi = float(eslesme.group(1))
        birim = eslesme.group(2).lower()
        if birim not in birimler:
            raise AssertionError(f"bilinmeyen systemd sure birimi: {metin!r}")
        toplam += sayi * birimler[birim]
    if ham[konum:].strip() or toplam <= 0:
        raise AssertionError(f"gecersiz systemd suresi: {metin!r}")
    return toplam


def _timer_oncalendar_satirlari(ad: str) -> list[str]:
    """systemd timer dosyasindaki tum OnCalendar= degerlerini sirayla dondurur.

    configparser ayni bolumde tekrarlanan anahtarlari tek degere indirgedigi
    icin cok satirli OnCalendar= tanimlari dogrudan birim metninden okunur.
    """
    degerler: list[str] = []
    timer_bolumu = False
    for ham in (SYSTEMD / ad).read_text(encoding="utf-8").splitlines():
        satir = ham.strip()
        if not satir or satir.startswith(("#", ";")):
            continue
        if satir.startswith("[") and satir.endswith("]"):
            timer_bolumu = satir == "[Timer]"
            continue
        if timer_bolumu and satir.startswith("OnCalendar="):
            deger = satir.split("=", 1)[1].strip()
            if deger:
                degerler.append(deger)
    return degerler


def _systemd_takvim_zamanlari(ifadeler: list[str], baslangic_utc: str,
                              iterasyon: int = 120) -> list[datetime]:
    """systemd-analyze calendar ile birden fazla OnCalendar ifadesinin birlesik
    ve sirali tetiklenme zaman cizelgesini uretir."""
    tum_zamanlar: set[datetime] = set()
    ortam = {**os.environ, "TZ": "UTC", "LC_ALL": "C", "SYSTEMD_COLORS": "0"}
    for ifade in ifadeler:
        sonuc = subprocess.run(
            ["systemd-analyze", "calendar", f"--iterations={iterasyon}",
             f"--base-time={baslangic_utc}", ifade],
            capture_output=True, text=True, timeout=15, env=ortam,
        )
        if sonuc.returncode != 0:
            raise AssertionError(f"systemd-analyze hatasi ({ifade}): {sonuc.stderr}")
        bulunanlar = re.findall(
            r"(?m)^\s*(?:Next elapse|Iter\.\s*#\d+):\s+\w+\s+"
            r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+UTC\b",
            sonuc.stdout,
        )
        if not bulunanlar:
            raise AssertionError(f"systemd-analyze zaman uretmedi ({ifade}): {sonuc.stdout}")
        tum_zamanlar.update(
            datetime.strptime(z, "%Y-%m-%d %H:%M:%S") for z in bulunanlar
        )
    return sorted(tum_zamanlar)


def _dizin_parmak_izi(kok: Path) -> dict:
    """Bir agacin dosya sistemi anlik goruntusu: ad -> (tur, boyut, mtime_ns, icerik ozeti).

    Salt-okunur testlerde komutun ONCE/SONRA ciktisini karsilastirmak icin kullanilir;
    hicbir degisiklik (yeni dosya, tasima, icerik) bu fonksiyonu degistirir.
    """
    iz: dict = {}
    for yol in sorted(kok.rglob("*")):
        rel = str(yol.relative_to(kok))
        if yol.is_symlink():
            iz[rel] = ("bag", os.readlink(yol))
        elif yol.is_file():
            stat = yol.stat()
            iz[rel] = ("dosya", stat.st_size, stat.st_mtime_ns,
                       hashlib.sha256(yol.read_bytes()).hexdigest())
        else:
            iz[rel] = ("dizin",)
    return iz


def _eszamanli_olcum_yazici(metrik_yolu: str, adet: int, etiket: str) -> None:
    """Cocuk surec girisi: kendi METRICS_FILE hedefiyle art arda olcum kaydi yazar."""
    shadow_metrics.METRICS_FILE = metrik_yolu
    for i in range(adet):
        shadow_metrics.record_run({
            "status": "ok", "fetched": 1, "added": 1,
            "started_at": f"{etiket}-{i}",
        })


class GolgeToplamaTemel(unittest.TestCase):
    """Gereksinim 1, 2, 5, 6, 7, 8: cekirdek toplama davranisi."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        kok = Path(self.tmpdir.name)
        self.cache_path = str(kok / "news_cache.json")
        self.lock_path = str(kok / ".calisiyor.lock")
        self.metrics_path = str(kok / "shadow_metrics.json")
        stack = [
            patch.object(news_cache, "CACHE_FILE", self.cache_path),
            patch.object(shadow_collector, "LOCK_FILE", self.lock_path),
            patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path),
        ]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)

    def _son_kayit(self):
        metrics = shadow_metrics.load_metrics()
        self.assertTrue(metrics["runs"], msg="olcum kaydi yok")
        return metrics["runs"][0]

    # -- 1. basarili toplama ------------------------------------------------ #
    def test_golge_toplama_basarili_calisiyor(self):
        makaleler = [
            {"title": "Ham Haber 1", "link": "https://ex.com/1", "source_name": "S1",
             "summary": "Bir ozet", "published": NOW_ISO},
            {"title": "Ham Haber 2", "link": "https://ex.com/2", "source_name": "S1",
             "summary": "Iki ozet", "published": NOW_ISO},
        ]
        saglik = {"S1": {"status": "ok", "count": 2, "detail": "", "attempts": 1}}

        def saglayici():
            return makaleler, saglik

        with _no_network():
            res = shadow_collector.run_shadow_collect(articles_provider=saglayici)

        self.assertFalse(res["skipped"])
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["fetched"], 2)
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["skipped_duplicate"], 0)
        self.assertEqual(res["total_cached"], 2)
        self.assertGreaterEqual(res["duration_seconds"], 0)

        # Onbellek gercekten yazildi (ham veri, filtre uygulanmadan)
        items = news_cache.load_cache()["items"]
        self.assertEqual({i["title"] for i in items.values()}, {"Ham Haber 1", "Ham Haber 2"})

        # Olcum kaydi tam alanlarla duruyor
        kayit = self._son_kayit()
        self.assertEqual(kayit["status"], "ok")
        for alan in ("fetched", "added", "skipped_duplicate", "pruned", "total_cached",
                     "duration_seconds", "sources", "source_health", "started_at"):
            self.assertIn(alan, kayit, msg=alan)
        self.assertEqual(kayit["fetched"], 2)
        self.assertEqual(kayit["added"], 2)

        # Totallar birikir
        totals = shadow_metrics.load_metrics()["totals"]
        self.assertEqual(totals["runs_ok"], 1)
        self.assertEqual(totals["fetched_total"], 2)
        self.assertEqual(totals["added_total"], 2)

    # -- 2. kilit doluyken atlama ------------------------------------------ #
    def test_kilit_doluyken_guvenle_atliyor_ve_atlanma_sayilir(self):
        import fcntl

        cagrildi = []

        def saglayici():
            cagrildi.append(1)
            return [], {}

        with open(self.lock_path, "a+", encoding="utf-8") as fd:
            fcntl.flock(fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with _no_network():
                    res = shadow_collector.run_shadow_collect(articles_provider=saglayici)
            finally:
                fcntl.flock(fd.fileno(), fcntl.LOCK_UN)

        self.assertTrue(res["skipped"])
        self.assertEqual(res["reason"], "lock_busy")
        self.assertEqual(res["status"], "skipped")
        self.assertEqual(cagrildi, [], msg="kilit doluyken fetch CALISMAMALI")

        # "Kilit dolu oldugu icin atlanan calisma sayisi" olculebilmeli
        totals = shadow_metrics.load_metrics()["totals"]
        self.assertEqual(totals["skipped_lock_busy"], 1)
        self.assertEqual(totals["runs_skipped"], 1)
        self.assertEqual(totals["runs_ok"], 0)
        self.assertFalse(os.path.exists(self.cache_path), msg="atlanan calisma onbellege yazmamali")

    # -- 5. kaynak saglik kaydi --------------------------------------------- #
    def test_kaynak_saglik_bilgileri_dogru_kaydediliyor(self):
        saglik = {
            "IyiKaynak": {"status": "ok", "count": 5, "detail": "", "attempts": 1, "instance": ""},
            "HataliKaynak": {"status": "error", "count": 0, "detail": "http_500", "attempts": 2, "instance": ""},
            "BosKaynak": {"status": "no_entries", "count": 0, "detail": "Feed has no entries", "attempts": 1, "instance": ""},
            "KapaliKaynak": {"status": "disabled", "count": 0, "detail": "disabled", "attempts": 0},
            "BilinmeyenDurum": {"status": "yeni-durum", "count": 1},
        }
        res = shadow_collector.run_shadow_collect(
            articles_provider=lambda: ([{"title": "T", "link": "https://ex.com/t", "source_name": "IyiKaynak"}], saglik)
        )
        self.assertEqual(res["status"], "ok")
        sayilar = res["sources"]
        self.assertEqual(sayilar["ok"], 1)
        self.assertEqual(sayilar["error"], 1)
        self.assertEqual(sayilar["no_entries"], 1)
        self.assertEqual(sayilar["disabled"], 1)
        self.assertEqual(sayilar["other"], 1)
        self.assertEqual(sayilar["total"], 5)

        # Kaynak bazli ayrintilar birebir korunmali (kaybolmamali)
        kayit = self._son_kayit()
        self.assertEqual(kayit["source_health"], saglik)
        self.assertEqual(kayit["sources"], sayilar)

        # Ayrica --rapor insan erisimini de saglamali
        cikti = io.StringIO()
        with contextlib.redirect_stdout(cikti):
            kod = shadow_collector.main(["--rapor"])
        self.assertEqual(kod, 0)
        metin = cikti.getvalue()
        for ad in saglik:
            self.assertIn(ad, metin, msg=f"--rapor {ad} kaynagini gosteriyor olmali")

    # -- 6. mukerrer ayiklama ----------------------------------------------- #
    def test_tekrarlanan_haberler_canonik_anahtarla_ayiklaniyor(self):
        res1 = shadow_collector.run_shadow_collect(
            articles_provider=lambda: ([
                {"title": "A", "link": "https://www.ex.com/haber-1/", "source_name": "S"},
                {"title": "B", "link": "https://ex.com/haber-2", "source_name": "S"},
            ], {"S": {"status": "ok", "count": 2}})
        )
        self.assertEqual(res1["added"], 2)
        self.assertEqual(res1["skipped_duplicate"], 0)

        # Ayni haberler www/sondaki-sles varyantlariyla tekrar gelir
        res2 = shadow_collector.run_shadow_collect(
            articles_provider=lambda: ([
                {"title": "A (tekrar)", "link": "https://ex.com/haber-1", "source_name": "S"},
                {"title": "B (tekrar)", "link": "https://www.ex.com/haber-2/", "source_name": "S"},
            ], {"S": {"status": "ok", "count": 2}})
        )
        self.assertEqual(res2["added"], 0)
        self.assertEqual(res2["skipped_duplicate"], 2)
        self.assertEqual(res2["total_cached"], 2)

        totals = shadow_metrics.load_metrics()["totals"]
        self.assertEqual(totals["skipped_duplicate_total"], 2)

    # -- 7. budama ----------------------------------------------------------- #
    def test_eski_onbellek_kayitlari_budaniyor(self):
        eski_ts = (datetime.now(timezone.utc) - timedelta(hours=40)).isoformat()
        # Tohum: budamayi kapatip eski kaydi yerlestir (max_age_hours cok buyuk)
        news_cache.upsert_articles(
            [{"title": "Eski", "link": "https://ex.com/eski", "source_name": "S", "published_at": eski_ts}],
            max_age_hours=10 ** 6,
        )
        res = shadow_collector.run_shadow_collect(
            articles_provider=lambda: ([
                {"title": "Yeni", "link": "https://ex.com/yeni", "source_name": "S", "published": NOW_ISO},
            ], {"S": {"status": "ok", "count": 1}})
        )
        self.assertEqual(res["pruned"], 1)
        self.assertEqual(res["total_cached"], 1)
        items = news_cache.load_cache()["items"]
        self.assertEqual({i["title"] for i in items.values()}, {"Yeni"})

        kayit = self._son_kayit()
        self.assertEqual(kayit["pruned"], 1)
        self.assertEqual(shadow_metrics.load_metrics()["totals"]["pruned_total"], 1)

    # -- 8. hatali/bos kaynaklar gorevi cokertmez ---------------------------- #
    def test_hatali_saglayici_gorevi_cokertmez_ve_kaydedilir(self):
        def hatali_saglayici():
            raise RuntimeError("tum feed'ler dustu")

        res = shadow_collector.run_shadow_collect(articles_provider=hatali_saglayici)
        self.assertFalse(res["skipped"])
        self.assertEqual(res["status"], "error")
        self.assertIn("tum feed'ler dustu", res["error"])

        kayit = self._son_kayit()
        self.assertEqual(kayit["status"], "error")
        self.assertEqual(shadow_metrics.load_metrics()["totals"]["runs_error"], 1)

    def test_bos_sonuc_normal_tamamlanma_sayilir(self):
        res = shadow_collector.run_shadow_collect(articles_provider=lambda: ([], {}))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["fetched"], 0)
        self.assertEqual(res["added"], 0)

    def test_olcum_kaydi_yazilamazsa_toplama_yine_tamamlanir(self):
        """Olcum yazma hatasi toplamayi ASLA durdurmaz (olcum yan veridir)."""
        with patch.object(shadow_metrics, "record_run", side_effect=OSError("disk dolu")):
            res = shadow_collector.run_shadow_collect(
                articles_provider=lambda: ([{"title": "X", "link": "https://ex.com/x", "source_name": "S"}], {})
            )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["added"], 1)
        self.assertTrue(news_cache.load_cache()["items"], msg="onbellek yazilmali")


class GolgeYanEtkiSinirlari(unittest.TestCase):
    """Gereksinim 3 + 4: yayin/Telegram/kalici durum yan etkisi yok; sinirlar."""

    def test_yayin_telegram_ve_kalici_duruma_dokunmaz(self):
        import agents.agent_fetcher as agent_fetcher
        import agents.fetcher_utils as fetcher_utils
        import core.helpers as helpers
        import core.state_manager as state_manager

        records = [
            {"title": "Ham 1", "summary": "o1", "link": "https://example.com/h1",
             "source_name": "S", "published": NOW_ISO},
            {"title": "Ham 2", "summary": "o2", "link": "https://example.com/h2",
             "source_name": "S", "published": NOW_ISO},
        ]
        saglik = {"S": {"status": "ok", "count": 2, "detail": "", "attempts": 1}}

        def sahte_fetch_all_feeds():
            # Golge cekisi icinde nitter kayit fonksiyonlari CAGRILSA bile
            # susturulmus olmali (data/nitter_health.json'a yan etki yok).
            agent_fetcher._record_nitter_instance_result("nitter.test", True)
            fetcher_utils._record_nitter_instance_result("nitter.test", True)
            return list(records), dict(saglik)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "queue").mkdir()

            # Kalici durum dosyalari: gonderilen/az once yazilmis gibi dolu
            posted = root / "data" / "posted_news.json"
            posted_veri = {
                "posts": [{"url": "https://ornek.test/1", "title": "Eski paylasim",
                           "posted_at": "2026-12-01T10:00:00+03:00"}],
                "daily_counts": {"2026-12-01": 1},
                "last_check_time": "2026-12-01T10:00:00+03:00",
                "stats": {},
            }
            posted.write_text(json.dumps(posted_veri, ensure_ascii=False), encoding="utf-8")
            pipeline = root / "queue" / "pipeline.json"
            pipeline.write_text(json.dumps({"run_id": "mevcut-calisma", "status": "running"}),
                                encoding="utf-8")
            nitter_yolu = root / "data" / "nitter_health.json"
            nitter_yolu.write_text(json.dumps({"instances": {"nitter.test": {"state": "ok"}}}),
                                   encoding="utf-8")

            onceki_posted = posted.read_bytes()
            onceki_pipeline = pipeline.read_bytes()
            onceki_nitter = nitter_yolu.read_bytes()

            # NITTER_HEALTH_STATE diger test modullerinden (test_fetch_resilience)
            # sizabilecegi icin burada acikca true yapilir: kontrol adimi gercek
            # yazmayi gorebilmeli, golge adimi ise susturuldugunu ispatlamali.
            with patch.dict(os.environ, {"NITTER_HEALTH_STATE": "true"}), \
                 patch.object(fetcher_utils, "_NITTER_HEALTH_PATH", str(nitter_yolu)), \
                 patch.object(fetcher_utils, "_nitter_health_cache", None):
                # Kontrol: gercek kayit fonksiyonu calissa dosya DEGISIR
                fetcher_utils._record_nitter_instance_result("kontrol.test", True)
                self.assertNotEqual(nitter_yolu.read_bytes(), onceki_nitter,
                                    msg="kontrol: gercek nitter kaydi dosyaya yazabiliyor olmali")
                nitter_yolu.write_bytes(onceki_nitter)
                fetcher_utils._nitter_health_cache = None

                with _no_network(), _forbid_imports(), \
                     patch.object(news_cache, "CACHE_FILE", str(root / "data" / "news_cache.json")), \
                     patch.object(shadow_metrics, "METRICS_FILE", str(root / "data" / "shadow_metrics.json")), \
                     patch.object(shadow_collector, "LOCK_FILE", str(root / "data" / ".calisiyor.lock")), \
                     patch.object(shadow_nitter_health, "SHADOW_HEALTH_FILE",
                                  str(root / "data" / "shadow_nitter_health.json")), \
                     patch.object(helpers, "get_project_root", lambda: str(root)), \
                     patch.object(state_manager, "_PIPELINE_PATH", str(pipeline)), \
                     patch.object(agent_fetcher, "fetch_all_feeds", side_effect=sahte_fetch_all_feeds), \
                     patch.object(helpers, "save_posted_news",
                                  side_effect=AssertionError("posted_news.json'a yazildi")), \
                     patch.object(helpers, "save_last_check_time",
                                  side_effect=AssertionError("last_check_time degistirildi")), \
                     patch.object(state_manager, "set_stage",
                                  side_effect=AssertionError("pipeline.json'a yazildi")), \
                     patch.object(state_manager, "init_pipeline",
                                  side_effect=AssertionError("pipeline.json'a yazildi")):
                    res = shadow_collector.run_shadow_collect()  # gercek varsayilan saglayici yolu

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["added"], 2)

            # posted_news.json, pipeline.json, last_check_time ve nitter durumu BITTI AYNI
            self.assertEqual(posted.read_bytes(), onceki_posted)
            self.assertEqual(pipeline.read_bytes(), onceki_pipeline)
            self.assertEqual(nitter_yolu.read_bytes(), onceki_nitter)
            # Yalnizca kendi onbellegi ve olcum verisi yazildi
            self.assertTrue((root / "data" / "news_cache.json").exists())
            self.assertTrue((root / "data" / "shadow_metrics.json").exists())


class ZamanlanmisGorevGuvenligi(unittest.TestCase):
    """Gereksinim 9: turler ust uste binmez; zamanlama guvenli."""

    def test_iki_golge_calismasi_ayni_anda_calisamaz(self):
        with tempfile.TemporaryDirectory() as tmp:
            kok = Path(tmp)
            with patch.object(news_cache, "CACHE_FILE", str(kok / "news_cache.json")), \
                 patch.object(shadow_collector, "LOCK_FILE", str(kok / ".calisiyor.lock")), \
                 patch.object(shadow_metrics, "METRICS_FILE", str(kok / "shadow_metrics.json")):
                basladi = threading.Event()
                birak = threading.Event()
                sonuclar = {}

                def yavas_saglayici():
                    basladi.set()
                    birak.wait(10)
                    return [{"title": "Yavas", "link": "https://ex.com/yavas", "source_name": "S"}], {}

                def birinci():
                    sonuclar["t1"] = shadow_collector.run_shadow_collect(articles_provider=yavas_saglayici)

                th = threading.Thread(target=birinci)
                th.start()
                try:
                    self.assertTrue(basladi.wait(10), msg="ilk calisma baslamali")
                    # Ilk calisma kilidi tutuyor; ikincisi ayni anda gelirse ATLANMALI
                    sonuclar["t2"] = shadow_collector.run_shadow_collect(articles_provider=lambda: ([], {}))
                finally:
                    birak.set()
                    th.join(20)

                self.assertEqual(sonuclar["t1"]["status"], "ok")
                self.assertTrue(sonuclar["t2"]["skipped"])
                self.assertEqual(sonuclar["t2"]["reason"], "lock_busy")

                # Kilit birakildi; sonraki tur normal calisabilmeli (kilit gecmez kalmadi)
                res3 = shadow_collector.run_shadow_collect(articles_provider=lambda: ([], {}))
                self.assertFalse(res3["skipped"])

    def test_zaman_asimi_yedekleme_oncesinde_biter_ve_turlar_cakismaz(self):
        """Uc katmanli zamanlama guvenligi ve ihtiyatli pencere hesabi (Madde 5 + PR 1).

        Teknik ayrim:
          - TimeoutStartSec (24 dk) ve TimeoutStopSec (30 sn) servisin timeout ve
            durdurma davranisini belirler (1470 sn).
          - AccuracySec (1 sn) servis kapanis suresine eklenen bir sure degil,
            systemd timer tetikleme hassasiyetidir.
          - 1471 sn (24 dakika 31 saniye) degeri, planlanan tetikleme anina gore
            yapilan ihtiyatli ust sinir zamanlama hesabidir (sistem yuku ve isletim
            sistemi zamanlamasi nedeniyle mutlak surec sonlanma garantisi degildir;
            eszamanlilik guvencesi ortak data/.calisiyor.lock kilididir).
        Ayrica:
          - Tum hafta gunleri + yil donumunde (7 tam gun = 105 tur) takvim dogrulanir.
          - Gece -> gunduz (05:25 -> 06:30) ve gunduz -> gece (23:25 -> 00:25)
            gecislerinde ust uste binme veya asiri bosluk olusmaz.
          - Planlanan tetikleme anina gore ihtiyatli ust sinir (1471 sn), izleyen
            hedef yayin saatine (:00), gunduz saat basi (:00) penceresine veya 03:30
            gunluk yedek baslangicina en az 5 dk (300 sn; hesapta >= 5 dk 29 sn)
            zamanlama payi birakir.
        """
        servis = _birim("otoxtra-golge.service")
        timer = _birim("otoxtra-golge.timer")
        yedek_timer = _birim("otoxtra-yedek.timer")
        ayarlar = json.loads((DEPO / "config" / "settings.json").read_text(encoding="utf-8"))
        hedef_saatler = sorted(set(ayarlar["posting"]["target_hours_tr"]))

        # Timer AccuracySec=1s: timer tetikleme hassasiyetini belirler (varsayilan 1dk kayma olmasin)
        self.assertTrue(
            timer.has_option("Timer", "AccuracySec"),
            msg="otoxtra-golge.timer icinde acik AccuracySec tanimli olmali",
        )
        accuracy_sn = _systemd_sure_saniye(timer.get("Timer", "AccuracySec"))
        self.assertEqual(accuracy_sn, 1.0)

        # Servis timeout/durdurma (TimeoutStartSec + TimeoutStopSec) + timer hassasiyeti (AccuracySec)
        # -> planlanan tetikleme anina gore ihtiyatli zamanlama ust siniri (1471 sn)
        start_sn = _systemd_sure_saniye(servis.get("Service", "TimeoutStartSec"))
        self.assertTrue(
            servis.has_option("Service", "TimeoutStopSec"),
            msg="otoxtra-golge.service icinde acik TimeoutStopSec tanimli olmali",
        )
        stop_sn = _systemd_sure_saniye(servis.get("Service", "TimeoutStopSec"))
        en_kotu_bitis_sn = start_sn + stop_sn + accuracy_sn

        # Ic alarm (sn): gercek koddaki varsayilan, TimeoutStartSec'ten KISA olmali
        # ki kontrollu kapanis (exit 124 + kilit birakma) SIGTERM'den once gelsin
        ic_sn = float(shadow_collector._DEFAULT_TIMEOUT_MINUTES) * 60.0
        self.assertLess(ic_sn, start_sn,
                        msg="ic alarm TimeoutStartSec'ten once devreye girmeli")
        self.assertGreaterEqual(start_sn - ic_sn, 180.0,
                                msg="kontrollu kapanis icin en az 3 dk pay kalmali")
        self.assertGreater(stop_sn, 0.0, msg="TimeoutStopSec pozitif olmali")

        # Coklu OnCalendar ifadelerini systemd-analyze ile yil donumu + 7 tam gun dogrula
        ifadeler = _timer_oncalendar_satirlari("otoxtra-golge.timer")
        self.assertTrue(ifadeler, msg="otoxtra-golge.timer icinde OnCalendar bulunamadi")
        baslangic = datetime(2026, 12, 28, 0, 0, 0)
        bitis = baslangic + timedelta(days=7)
        tum_zamanlar = _systemd_takvim_zamanlari(
            ifadeler, "2026-12-27 23:59:59 UTC", iterasyon=120
        )
        haftalik = [z for z in tum_zamanlar if baslangic <= z < bitis]

        beklenen_gunluk_saat_dk = [
            (0, 25), (2, 55), (5, 25),
            (6, 30), (8, 25), (9, 30), (11, 25), (12, 30), (14, 25),
            (15, 30), (17, 25), (18, 30), (20, 25), (21, 30), (23, 25),
        ]
        beklenen_haftalik = [
            baslangic + timedelta(days=gun, hours=saat, minutes=dk)
            for gun in range(7)
            for saat, dk in beklenen_gunluk_saat_dk
        ]
        self.assertEqual(haftalik, beklenen_haftalik)

        # Aralik analizi: turlar ust uste binmez ve ihtiyatli ust sinir + 5 dk paydan uzundur
        araliklar_sn = [
            (sonraki - onceki).total_seconds()
            for onceki, sonraki in zip(haftalik, haftalik[1:])
        ]
        en_kisa_aralik_sn = min(araliklar_sn)
        en_uzun_aralik_sn = max(araliklar_sn)
        pay_sn = 5 * 60.0  # en az 5 dk (300 sn) zamanlama payi
        self.assertGreaterEqual(
            en_kisa_aralik_sn, en_kotu_bitis_sn + pay_sn,
            msg="en kisa timer araligi (TimeoutStartSec + TimeoutStopSec + 5dk)'dan uzun olmali",
        )
        self.assertGreaterEqual(en_kisa_aralik_sn, 60 * 60.0)
        self.assertLessEqual(en_uzun_aralik_sn, 150 * 60.0)

        # Gece (00:00-06:00) ve gece<->gunduz gecis dogrulamasi
        gece_turlari = [dk for s, dk in beklenen_gunluk_saat_dk if s < 6]
        self.assertEqual(len(gece_turlari), 3, msg="00:00-06:00 arasinda 3 gece turu olmali")
        # 23:25 -> 00:25 (60 dk) ve 05:25 -> 06:30 (65 dk) gecisleri guvenli
        self.assertEqual((24 * 60 + 25) - (23 * 60 + 25), 60)
        self.assertEqual((6 * 60 + 30) - (5 * 60 + 25), 65)

        # Hedef yayin saatleriyle (:00) ve gunduz saat basi (:00) pencereleriyle cakismama:
        # Planlanan tetikleme anina gore ihtiyatli zamanlama ust siniri
        # (TimeoutStartSec + TimeoutStopSec + AccuracySec = 1471 sn),
        # kendisinden sonraki ilk hedef yayin saatinden en az 5 dk (300 sn) once kalir.
        gunluk_toplama_sn = [(s * 3600) + (dk * 60) for s, dk in beklenen_gunluk_saat_dk]
        hedef_yayin_sn = [s * 3600 for s in hedef_saatler] + [
            (24 + s) * 3600 for s in hedef_saatler
        ]
        for tur_sn in gunluk_toplama_sn:
            gercek_en_kotu_bitis = tur_sn + en_kotu_bitis_sn
            sonraki_yayin_sn = min(y for y in hedef_yayin_sn if y > tur_sn)
            self.assertLessEqual(
                gercek_en_kotu_bitis + pay_sn, sonraki_yayin_sn,
                msg=(f"Toplama {int(tur_sn // 3600):02d}:{int((tur_sn % 3600) // 60):02d} "
                     f"+ {en_kotu_bitis_sn:.0f}sn (Start+Stop) + {pay_sn:.0f}sn pay > "
                     f"hedef yayin {int((sonraki_yayin_sn // 3600) % 24):02d}:00"),
            )
            # Gunduz (06:00+) turlarinin hicbiri (06:30, 15:30, 21:30 dahil) sonraki saat
            # basina (:00) yaklasmaz; ihtiyatli zamanlama hesabinda her gunduz turu sonraki
            # :00'dan en az 5 dk once kalir. (Gece yalnizca 02:55 turu hedef olmayan 03:00'u
            # gecer; planlanan tetiklemeye gore ihtiyatli ust sinir ~03:19:31'dir.)
            if tur_sn >= 6 * 3600:
                sonraki_saat_basi_sn = ((int(tur_sn) // 3600) + 1) * 3600
                self.assertLessEqual(
                    gercek_en_kotu_bitis + pay_sn, sonraki_saat_basi_sn,
                    msg=(f"Gunduz toplama {int(tur_sn // 3600):02d}:{int((tur_sn % 3600) // 60):02d} "
                         f"+ {en_kotu_bitis_sn:.0f}sn (Start+Stop) + {pay_sn:.0f}sn pay > "
                         f"sonraki saat basi {int((sonraki_saat_basi_sn // 3600) % 24):02d}:00"),
                )

        # 03:30 gunluk yedek baslangici: yedekten onceki son gece turu (02:55) icin
        # planlanan tetikleme anina gore ihtiyatli ust sinir (1471 sn) + 5 dk pay <= 03:30:00
        self.assertEqual(yedek_timer.get("Timer", "OnCalendar"), "*-*-* 03:30:00")
        yedek_sn = (3 * 3600) + (30 * 60)
        yedek_oncesi_tur_sn = max(t for t in gunluk_toplama_sn if t < yedek_sn)
        self.assertEqual(yedek_oncesi_tur_sn, (2 * 3600) + (55 * 60))
        self.assertLessEqual(
            yedek_oncesi_tur_sn + en_kotu_bitis_sn + pay_sn, yedek_sn,
            msg=(f"02:55 + {en_kotu_bitis_sn:.0f}sn (Start+Stop) + {pay_sn:.0f}sn pay, "
                 f"03:30 yedek basindan ({yedek_sn}sn) once bitmeli"),
        )
        # Yedekten sonraki ilk tur 05:25'tedir (~2 saat yedek penceresi birakir)
        yedek_sonrasi_tur_sn = min(t for t in gunluk_toplama_sn if t > yedek_sn)
        self.assertGreaterEqual(yedek_sonrasi_tur_sn - yedek_sn, 110 * 60)

        # Kendini sinirlayan ic alarm gercek kodda mevcut
        golge_kod = (DEPO / "core" / "shadow_collector.py").read_text(encoding="utf-8")
        self.assertIn("SHADOW_COLLECT_TIMEOUT_MINUTES", golge_kod)

        # Ikinci guvenlik katmani: yedek betigi kilit doluyken ZORLAMAZ,
        # non-blocking flock + yeniden deneme ile guvenli bekler/sonlanir
        yedek = YEDEK_SH.read_text(encoding="utf-8")
        self.assertIn("while ! flock -n 9", yedek)
        self.assertIn("exit 75", yedek)


class SystemdBirimTestleri(unittest.TestCase):
    """Servis/timer dosyalari: kurulum mimarisiyle uyum ve bagimsizlik sinirlari."""

    def test_birimler_var_ve_execstart_hedefleri_depoda(self):
        for ad in ("otoxtra-golge.service", "otoxtra-golge.timer"):
            self.assertTrue((SYSTEMD / ad).is_file(), msg=ad)
        servis = _birim("otoxtra-golge.service")
        exec_start = servis.get("Service", "ExecStart")
        self.assertIn("sunucu/golge_topla.sh", exec_start)
        betik = exec_start.split("/opt/otoxtra/", 1)[1].split()[0]
        self.assertTrue((DEPO / betik).is_file(), msg=betik)

    def test_servis_standart_kurulum_sozlesmesine_uygun(self):
        metin = (SYSTEMD / "otoxtra-golge.service").read_text(encoding="utf-8")
        servis = _birim("otoxtra-golge.service")
        self.assertEqual(servis.get("Service", "Type"), "oneshot")
        self.assertEqual(servis.get("Service", "User"), "otoxtra")
        self.assertEqual(servis.get("Service", "Group"), "otoxtra")
        self.assertEqual(servis.get("Service", "WorkingDirectory"), "/opt/otoxtra")
        self.assertIn("Environment=HOME=/var/lib/otoxtra", metin)
        self.assertIn("ExecStartPre=/usr/bin/python3 /usr/local/libexec/otoxtra/surum_kurtarma.py", metin)
        self.assertIn("NoNewPrivileges=true", metin)
        self.assertIn("PrivateTmp=true", metin)
        # Geri alma uyumlulugu: eski surumde golge_topla.sh yoksa birim ATLANIR (hata degil)
        self.assertIn("ConditionPathExists=/opt/otoxtra/sunucu/golge_topla.sh", metin)

    def test_servis_telegram_bildirimi_gondermez(self):
        """Golge hatalari Telegram'a tasimaz: OnFailure bildirim birimi YOK."""
        metin = (SYSTEMD / "otoxtra-golge.service").read_text(encoding="utf-8")
        servis = _birim("otoxtra-golge.service")
        self.assertFalse(servis.has_option("Unit", "OnFailure"))
        self.assertFalse(servis.has_option("Service", "OnFailure"))
        self.assertNotIn("otoxtra-hata", metin)
        self.assertNotIn("guncelle.sh", metin)
        self.assertNotIn("ops_bot", metin)

    def test_timer_baglari_zamani_ve_surekliligi(self):
        timer = _birim("otoxtra-golge.timer")
        self.assertEqual(timer.get("Timer", "Unit"), "otoxtra-golge.service")
        self.assertTrue(timer.has_option("Timer", "AccuracySec"))
        self.assertEqual(timer.get("Timer", "AccuracySec"), "1s")
        self.assertEqual(timer.get("Timer", "Persistent"), "false")
        self.assertIn("timers.target", timer.get("Install", "WantedBy"))

    def test_kur_sh_birimleri_kurar_ama_etkinlestirmez(self):
        kur = KUR_SH.read_text(encoding="utf-8")
        for ad in ("otoxtra-golge.service", "otoxtra-golge.timer"):
            self.assertIn(ad, kur, msg=f"kur.sh bu birimi kurmuyor: {ad}")
        # Kurulum golge zamanlayicisini kendiliğinden baslatmaz/etkinlestirmez
        self.assertNotRegex(
            kur,
            r"(?m)^\s*systemctl\s+(?:enable|start|restart|reenable)\b[^\n]*otoxtra-golge",
        )

    def test_geri_yukle_golge_zamanlayicisini_denetler(self):
        geri = GERI_YUKLE_SH.read_text(encoding="utf-8")
        self.assertIn("otoxtra-golge.timer", geri)

    def test_guncelleme_islemi_birim_kurulumu_yapmaz(self):
        """Guncelleme birim dosyalarini otomatik kurmaz/daemon-reload etmez; kur.yonetici isidir."""
        kaynak = GUNCELLEME_ISLEMI.read_text(encoding="utf-8")
        self.assertNotIn("daemon-reload", kaynak)
        self.assertNotIn("/etc/systemd/system", kaynak)


class GolgeToplaBetigi(unittest.TestCase):
    """sunucu/golge_topla.sh: sarmalayici davranisi (gercek python cagrilmaz)."""

    def _agaç_kur(self, modul_var=True):
        """Gecici kurulum: sahte venv python'u ile calisan betik ortami."""
        kok = Path(tempfile.mkdtemp(prefix="golge-sh-"))
        self.addCleanup(shutil.rmtree, kok, True)
        agac = kok / "kurulum"
        (agac / "sunucu").mkdir(parents=True)
        (agac / "core").mkdir()
        shutil.copy2(GOLGE_SH, agac / "sunucu" / "golge_topla.sh")
        os.chmod(agac / "sunucu" / "golge_topla.sh", 0o755)
        if modul_var:
            (agac / "core" / "shadow_collector.py").write_text("# sahte modul\n", encoding="utf-8")
        venv = kok / "venv"
        (venv / "bin").mkdir(parents=True)
        kayit = kok / "python-cagrilari.log"
        stub = venv / "bin" / "python"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f'printf "%s\\n" "$@" >> "{kayit}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        os.chmod(stub, 0o755)
        durum = kok / "guncelleme"
        durum.mkdir()
        ortam = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(kok),
            "LANG": "C.UTF-8",
            "OTOXTRA_VENV": str(venv),
            "OTOXTRA_GUNCELLEME_DURUMU": str(durum),
        }
        return kok, agac, kayit, durum, ortam

    def _calistir(self, agac, ortam):
        return subprocess.run(
            ["bash", str(agac / "sunucu" / "golge_topla.sh")],
            cwd=str(agac), capture_output=True, text=True, timeout=60, env=ortam,
        )

    def test_basari_yolunda_shadow_collector_modulunu_calistirir(self):
        _kok, agac, kayit, _durum, ortam = self._agaç_kur(modul_var=True)
        sonuc = self._calistir(agac, ortam)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertTrue(kayit.exists(), msg="python cagirilmadi")
        self.assertEqual(kayit.read_text(encoding="utf-8").strip().splitlines(),
                         ["-m", "core.shadow_collector"])

    def test_yarim_guncelleme_varsa_atlar(self):
        _kok, agac, kayit, durum, ortam = self._agaç_kur(modul_var=True)
        (durum / "islem.json").write_text("{}", encoding="utf-8")
        sonuc = self._calistir(agac, ortam)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("Yarım güncelleme var", sonuc.stdout)
        self.assertFalse(kayit.exists(), msg="guncelleme surerken toplama CALISMAMALI")

    def test_eski_surumde_modul_yoksa_birim_hata_sayilmaz(self):
        """Geri alma sonrasi golge modulu yoksa: sessiz atlama, hata degil."""
        _kok, agac, kayit, _durum, ortam = self._agaç_kur(modul_var=False)
        sonuc = self._calistir(agac, ortam)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("eski sürüm", sonuc.stdout)
        self.assertFalse(kayit.exists())

    def test_betik_git_guncellemesi_yapmaz_ve_telegram_gondermez(self):
        metin = GOLGE_SH.read_text(encoding="utf-8")
        kod = "\n".join(s for s in metin.splitlines() if not s.lstrip().startswith("#"))
        for desen in ("git fetch", "git merge", "git pull", "git reset", "git checkout"):
            self.assertNotIn(desen, kod)
        self.assertNotIn("sendMessage", metin)
        self.assertNotIn("runner --bildir", metin)
        self.assertNotIn("calistir.sh", kod)

    def test_betik_sozdizimi_hatasi_vermez(self):
        sonuc = subprocess.run(["bash", "-n", str(GOLGE_SH)], capture_output=True, text=True, timeout=30)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stderr)


class GuncellemeGeriAlUyumlulugu(unittest.TestCase):
    """Gereksinim 10: guncelleme/geri alma ile uyum (olcum verisi dayanikli, kod geri alinabilir)."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.metrics_path = str(Path(self.tmpdir.name) / "shadow_metrics.json")
        p = patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path)
        p.start()
        self.addCleanup(p.stop)

    def test_bozuk_olcum_dosyasi_kurtarilir_ve_calisma_suruyor(self):
        Path(self.metrics_path).write_text("{bozuk-json", encoding="utf-8")
        metrics = shadow_metrics.load_metrics()
        self.assertEqual(metrics["runs"], [])
        # Kurtarma: bozuk dosya saklanir, yeni kayit yazilabilir
        shadow_metrics.record_run({"status": "ok", "fetched": 1, "added": 1})
        self.assertEqual(len(shadow_metrics.load_metrics()["runs"]), 1)
        corrupt = list(Path(self.tmpdir.name).glob("shadow_metrics.json.corrupt.*"))
        self.assertEqual(len(corrupt), 1)

    def test_olcum_dosyasi_sinirli_buyur(self):
        with patch.object(shadow_metrics, "MAX_RUNS", 3):
            for i in range(6):
                shadow_metrics.record_run({"status": "ok", "fetched": i, "added": 0})
        metrics = shadow_metrics.load_metrics()
        self.assertEqual(len(metrics["runs"]), 3, msg="runs listesi MAX_RUNS ile sinirli kalmali")
        # En yeni basta; sayisiz buyuyen totals ayakta
        self.assertEqual(metrics["runs"][0]["fetched"], 5)
        self.assertEqual(metrics["totals"]["runs_ok"], 6)

    def test_bilinmeyen_alanli_eski_kayitlar_bozulmaz(self):
        Path(self.metrics_path).write_text(json.dumps({
            "version": 1,
            "totals": {"runs_ok": "3", "bilinmeyen_sayac": 99},
            "runs": [{"status": "ok", "fetched": 1, "fazla_alan": "x"}],
        }), encoding="utf-8")
        metrics = shadow_metrics.load_metrics()
        self.assertEqual(metrics["totals"]["runs_ok"], 3)
        self.assertEqual(len(metrics["runs"]), 1)
        # Uzerine yazma calisiyor
        shadow_metrics.record_run({"status": "skipped", "skip_reason": "lock_busy"})
        self.assertEqual(shadow_metrics.load_metrics()["totals"]["skipped_lock_busy"], 1)

    def test_kod_geri_aliminda_birim_atlanir_hata_sayilmaz(self):
        servis = (SYSTEMD / "otoxtra-golge.service").read_text(encoding="utf-8")
        self.assertIn("ConditionPathExists=/opt/otoxtra/sunucu/golge_topla.sh", servis)
        # Guncelleme/geri alma sureci ortak kilidi kullanir; golge toplayici da
        # ayni kilidi non-blocking alir (yari-yari calisma cakismasi olmaz).
        kaynak = (DEPO / "core" / "shadow_collector.py").read_text(encoding="utf-8")
        self.assertIn("LOCK_EX | fcntl.LOCK_NB", kaynak)
        self.assertIn(".calisiyor.lock", kaynak)

    def test_surum_kurtarma_bekleyen_islem_yoksa_hicbir_seye_dokunmaz(self):
        """ExecStartPre kurtarmasi: islem.json yokken yan etki SIFIR (Madde 6).

        Golge servisi calistiginda normal yayin verisine veya guncelleme
        surecine beklenmeyen yan etki olusturmamali; kurtarma cekirdegi yarim
        islem YOKKEN yalnizca 'Bekleyen işlem yok.' der ve dosya sistemine
        dokunmaz (gercek calistirma ile dogrulanir).
        """
        with tempfile.TemporaryDirectory() as tmp:
            kok = Path(tmp)
            repo = kok / "repo"
            (repo / "data").mkdir(parents=True)
            durum = kok / "guncelleme"
            durum.mkdir()
            venv = kok / "venv"
            onceki = _dizin_parmak_izi(kok)
            sonuc = subprocess.run(
                [sys.executable, str(SURUM_KURTARMA),
                 "--repo", str(repo), "--venv", str(venv), "--durum", str(durum)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
            self.assertIn("Bekleyen işlem yok.", sonuc.stdout)
            self.assertEqual(_dizin_parmak_izi(kok), onceki,
                             msg="bekleyen islem yokken kurtarma hicbir dosyaya "
                                 "dokunmamali (kilit dosyasi dahil)")


class NormalAkisBagimsizligi(unittest.TestCase):
    """Gereksinim 11: golge altyapisi normal Otoxtra akisina BAGLI degil."""

    def test_normal_akis_dosyalari_golgeye_referans_vermez(self):
        for yol in (DEPO / "core" / "runner.py", DEPO / "core" / "orchestrator.py",
                    DEPO / "agents" / "agent_publisher.py", DEPO / "sunucu" / "calistir.sh",
                    SYSTEMD / "otoxtra.service"):
            metin = yol.read_text(encoding="utf-8").lower()
            self.assertNotIn("shadow", metin, msg=yol.name)
            self.assertNotIn("golge", metin, msg=yol.name)

    def test_golge_modulu_yayin_tarafina_baglanmaz(self):
        for yol in (DEPO / "core" / "shadow_collector.py", DEPO / "core" / "shadow_metrics.py"):
            metin = yol.read_text(encoding="utf-8")
            for yasak in ("save_posted_news", "save_last_check_time", "init_pipeline",
                          "set_stage", "send_telegram", "agent_publisher", "orchestrator"):
                self.assertNotIn(yasak, metin, msg=f"{yol.name}: {yasak}")

    def test_timer_service_kurulumu_basarisiz_olsa_bile_runner_bagimsiz(self):
        """Timer/service hic kurulmasa da runner giris noktasi golge modulunu import etmez."""
        cikti = subprocess.run(
            [sys.executable, "-c",
             "import sys; import core.runner, core.orchestrator; "
             "assert 'core.shadow_collector' not in sys.modules; "
             "assert 'core.shadow_metrics' not in sys.modules; print('BAGIMSIZ')"],
            cwd=str(DEPO), capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(cikti.returncode, 0, msg=cikti.stdout + cikti.stderr)
        self.assertIn("BAGIMSIZ", cikti.stdout)


class MainGirisNoktasi(unittest.TestCase):
    """python -m core.shadow_collector giris noktasi (systemd ExecStart hedefi)."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        kok = Path(self.tmpdir.name)
        self.lock_path = str(kok / ".calisiyor.lock")
        self.metrics_path = str(kok / "shadow_metrics.json")
        for p in (patch.object(shadow_collector, "LOCK_FILE", self.lock_path),
                  patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path),
                  patch.object(shadow_collector, "_setup_file_logging", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        self._eski_alarm = None

    def _alarm_koru(self):
        import signal
        self._eski_alarm = signal.getsignal(signal.SIGALRM)

        def geri_yukle():
            if self._eski_alarm is not None:
                signal.signal(signal.SIGALRM, self._eski_alarm)
        self.addCleanup(geri_yukle)

    def test_rapor_modu_toplama_yapmaz_ve_kilit_almaz(self):
        shadow_metrics.record_run({"status": "ok", "fetched": 3, "added": 2,
                                   "sources": {"ok": 1}, "source_health": {"S1": {"status": "ok", "count": 3}}})
        with patch.object(shadow_collector, "run_shadow_collect",
                          side_effect=AssertionError("rapor modu toplama yapmamali")):
            cikti = io.StringIO()
            with contextlib.redirect_stdout(cikti):
                kod = shadow_collector.main(["--rapor"])
        self.assertEqual(kod, 0)
        metin = cikti.getvalue()
        self.assertIn("GOLGE TOPLAMA OLCUM RAPORU", metin)
        self.assertIn("S1", metin)
        self.assertFalse(os.path.exists(self.lock_path), msg="--rapor kilit almamali")

    def test_main_donus_kodlari(self):
        self._alarm_koru()
        for durum, beklenen in (("ok", 0), ("skipped", 0), ("error", 1)):
            with self.subTest(durum=durum), \
                 patch.object(shadow_collector, "run_shadow_collect",
                              return_value={"status": durum}):
                self.assertEqual(shadow_collector.main([]), beklenen)

    def test_zaman_asiminda_kontrollu_durur(self):
        self._alarm_koru()
        import os as _os

        def uyuyan():
            time.sleep(4)
            return {"status": "ok"}

        _os.environ["SHADOW_COLLECT_TIMEOUT_MINUTES"] = "0.02"  # ~1.2 sn -> alarm 1 sn
        try:
            with patch.object(shadow_collector, "run_shadow_collect", side_effect=uyuyan):
                baslangic = time.monotonic()
                kod = shadow_collector.main([])
                gecen = time.monotonic() - baslangic
        finally:
            _os.environ.pop("SHADOW_COLLECT_TIMEOUT_MINUTES", None)

        self.assertEqual(kod, 124)
        self.assertLess(gecen, 3.5, msg="zaman asimi calismayi zamaninda durdurmalı")
        # Hata durumu olcum kaydina gecmeli (gozlemlenebilirlik)
        metrics = shadow_metrics.load_metrics()
        self.assertEqual(metrics["totals"]["runs_error"], 1)
        self.assertIn("timeout", metrics["runs"][0]["error"])


class DosyaLoglama(unittest.TestCase):
    """Madde 1: dosya loglamasi gercekten kurulur/yazilir; hata sessiz degildir."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.log_path = Path(self.tmpdir.name) / "logs" / "otoxtra.log"
        p = patch.object(shadow_collector, "_LOG_PATH", self.log_path)
        p.start()
        self.addCleanup(p.stop)
        # Cikti akislarini geri al; acik kalan log dosyasi tutamacini kapat
        eski_out, eski_err = sys.stdout, sys.stderr

        def geri_yukle():
            for akis in (sys.stdout, sys.stderr):
                dosya = getattr(akis, "_file", None)
                if dosya is not None:
                    try:
                        dosya.close()
                    except Exception:
                        pass
            sys.stdout, sys.stderr = eski_out, eski_err
        self.addCleanup(geri_yukle)

    def test_log_dosyasi_olusturulur_ve_yazilir(self):
        with patch.object(sys, "__stdout__", io.StringIO()), \
             patch.object(sys, "__stderr__", io.StringIO()):
            shadow_collector._setup_file_logging()
            print("log-deneme-metni-12345")
            sys.stdout.flush()
        self.assertTrue(self.log_path.is_file(), msg="log dosyasi gercekten olusturulmali")
        icerik = self.log_path.read_text(encoding="utf-8")
        self.assertIn("log-deneme-metni-12345", icerik, msg="log dosyasina gercekten yazilmali")

    def test_log_kurulumu_basarisizligi_sessiz_degil(self):
        engel = Path(self.tmpdir.name) / "engel"
        engel.write_text("ben bir dosyayim", encoding="utf-8")
        with patch.object(shadow_collector, "_LOG_PATH", engel / "alt" / "otoxtra.log"):
            hata = io.StringIO()
            with contextlib.redirect_stderr(hata):
                shadow_collector._setup_file_logging()  # firlatmamali, sessiz kalmamali
        metin = hata.getvalue()
        self.assertIn("Dosya loglamasi kurulamadi", metin,
                      msg="log kurulum hatasi stderr'de gorunur olmali")
        # Kurulum basarisizken akislar DEGISMEMIS olmali (Tee takilmadi)
        self.assertNotIsInstance(sys.stderr, shadow_collector._Tee)
        self.assertNotIsInstance(sys.stdout, shadow_collector._Tee)

    def test_log_5mb_dondurme_davranisi_korunuyor(self):
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_bytes(b"x" * (shadow_collector._LOG_MAX_BYTES + 1))
        with patch.object(sys, "__stdout__", io.StringIO()), \
             patch.object(sys, "__stderr__", io.StringIO()):
            shadow_collector._setup_file_logging()
            print("yeni-icerik")
            sys.stdout.flush()
        yedek = self.log_path.with_suffix(".log.1")
        self.assertTrue(yedek.is_file(), msg="5 MB asan log .log.1 olarak dondurulmeli")
        self.assertEqual(yedek.stat().st_size, shadow_collector._LOG_MAX_BYTES + 1)
        yeni = self.log_path.read_text(encoding="utf-8")
        self.assertIn("yeni-icerik", yeni)
        self.assertNotIn("xxxx", yeni, msg="eski icerik dondurulan dosyada kalmali")


class OlcumEszamanliligi(unittest.TestCase):
    """Madde 2: olcum yazmalari KENDI kilidiyle korunur; kayit/sayac kaybi yok."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        kok = Path(self.tmpdir.name)
        self.metrics_path = str(kok / "shadow_metrics.json")
        self.lock_path = str(kok / ".calisiyor.lock")
        for p in (patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path),
                  patch.object(shadow_collector, "LOCK_FILE", self.lock_path)):
            p.start()
            self.addCleanup(p.stop)

    def test_eszamanli_yazmalarda_kayit_ve_sayac_kaybi_yok(self):
        """Ayni anda yazan iki gercek surec: runs kayitlari ve totals sayaclari eksiksiz."""
        import multiprocessing

        adet = 25
        ctx = multiprocessing.get_context("fork")
        isler = [
            ctx.Process(target=_eszamanli_olcum_yazici,
                        args=(self.metrics_path, adet, "A")),
            ctx.Process(target=_eszamanli_olcum_yazici,
                        args=(self.metrics_path, adet, "B")),
        ]
        for is_ in isler:
            is_.start()
        for is_ in isler:
            is_.join(60)
            self.assertEqual(is_.exitcode, 0, msg="cocuk surec hata verdi")

        metrics = shadow_metrics.load_metrics()
        self.assertEqual(len(metrics["runs"]), 2 * adet,
                         msg="hicbir calisma kaydi kaybolmamali")
        benzersiz = {r.get("started_at") for r in metrics["runs"]}
        self.assertEqual(len(benzersiz), 2 * adet,
                         msg="kayitlar birbirinin yerine gecmemeli")
        self.assertEqual(metrics["totals"]["runs_ok"], 2 * adet,
                         msg="totals sayaclari eksiksiz kalmali")
        self.assertEqual(metrics["totals"]["fetched_total"], 2 * adet)
        self.assertEqual(metrics["totals"]["added_total"], 2 * adet)

    def test_olcum_kilidi_toplama_kilidinden_ayri_lock_busy_yazabilir(self):
        """Olcum kilidi .calisiyor.lock DEGILDIR; kilit doluyken de olcum yazilabilmeli."""
        import fcntl

        self.assertNotEqual(shadow_metrics._metrics_lock_path(), shadow_collector.LOCK_FILE)
        self.assertTrue(shadow_metrics._metrics_lock_path().startswith(self.metrics_path),
                        msg="olcum kilidi METRICS_FILE ile birlikte yonlenmeli")

        # Toplama kilidi (data/.calisiyor.lock) mesgulken olcum kaydi yazilabilmeli
        with open(self.lock_path, "a") as kilit:
            fcntl.flock(kilit.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            sonuc = shadow_collector.run_shadow_collect(articles_provider=lambda: ([], {}))
            self.assertTrue(sonuc.get("skipped"))
            self.assertEqual(sonuc.get("reason"), "lock_busy")

        metrics = shadow_metrics.load_metrics()
        self.assertEqual(metrics["totals"]["runs_skipped"], 1)
        self.assertEqual(metrics["totals"]["skipped_lock_busy"], 1,
                         msg="lock_busy atlamasi olcum dosyasina yazilabilmeli")


class RaporSaltOkunur(unittest.TestCase):
    """Madde 3: --rapor modu dosya sistemine HIC dokunmaz (bozuk dosya dahil)."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        kok = Path(self.tmpdir.name)
        self.metrics_path = str(kok / "shadow_metrics.json")
        self.lock_path = str(kok / ".calisiyor.lock")
        self.log_path = kok / "logs" / "otoxtra.log"
        for p in (patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path),
                  patch.object(shadow_collector, "LOCK_FILE", self.lock_path),
                  patch.object(shadow_collector, "_LOG_PATH", self.log_path)):
            p.start()
            self.addCleanup(p.stop)

    def test_rapor_saglikli_dosyada_hicbir_degisiklik_yapmaz(self):
        shadow_metrics.record_run({"status": "ok", "fetched": 3, "added": 2,
                                   "sources": {"ok": 1},
                                   "source_health": {"S1": {"status": "ok", "count": 3}}})
        onceki = _dizin_parmak_izi(Path(self.tmpdir.name))
        cikti, hata = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(cikti), contextlib.redirect_stderr(hata):
            kod = shadow_collector.main(["--rapor"])
        self.assertEqual(kod, 0)
        self.assertIn("GOLGE TOPLAMA OLCUM RAPORU", cikti.getvalue())
        self.assertIn("S1", cikti.getvalue())
        self.assertEqual(_dizin_parmak_izi(Path(self.tmpdir.name)), onceki,
                         msg="--rapor dosya sistemine hic dokunmamali "
                             "(kilit, log, karantina dahil)")

    def test_rapor_bozuk_dosyada_dokunmaz_ve_acik_uyarir(self):
        Path(self.metrics_path).write_text("{bozuk-json", encoding="utf-8")
        onceki = _dizin_parmak_izi(Path(self.tmpdir.name))
        cikti, hata = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(cikti), contextlib.redirect_stderr(hata):
            kod = shadow_collector.main(["--rapor"])
        self.assertEqual(kod, 1, msg="bozuk dosya hata koduyla bildirilmeli")
        birlesik = cikti.getvalue() + hata.getvalue()
        self.assertIn("UYARI", birlesik, msg="bozuk dosya acikca uyariilmali")
        self.assertIn("BOZUK", birlesik)
        # Dosya yerinde ve AYNI icerikle durmali: tasima/adlandirma/duzeltme YOK
        self.assertEqual(Path(self.metrics_path).read_text(encoding="utf-8"), "{bozuk-json")
        self.assertEqual(list(Path(self.tmpdir.name).glob("*.corrupt.*")), [],
                         msg="--rapor bozuk dosyayi karantinaya almamali")
        self.assertEqual(_dizin_parmak_izi(Path(self.tmpdir.name)), onceki,
                         msg="--rapor bozuk dosya senaryosunda bile hicbir "
                             "degisiklik yapmamali")


class GercekToplamaGuvenligi(unittest.TestCase):
    """Madde 4: gercek toplama + gecici kilit + gercek alarm ile zaman asimi testleri."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        kok = Path(self.tmpdir.name)
        self.lock_path = str(kok / ".calisiyor.lock")
        self.metrics_path = str(kok / "shadow_metrics.json")
        self.cache_path = str(kok / "news_cache.json")
        for p in (patch.object(shadow_collector, "LOCK_FILE", self.lock_path),
                  patch.object(shadow_metrics, "METRICS_FILE", self.metrics_path),
                  patch.object(news_cache, "CACHE_FILE", self.cache_path)):
            p.start()
            self.addCleanup(p.stop)
        import signal
        eski_handler = signal.getsignal(signal.SIGALRM)
        eski_itimer = signal.getitimer(signal.ITIMER_REAL)

        def geri_yukle():
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, eski_handler)
            if eski_itimer[0]:
                signal.setitimer(signal.ITIMER_REAL, *eski_itimer)
        self.addCleanup(geri_yukle)

    def test_gercek_zaman_asiminda_kilit_serbest_kalir_ve_yeni_toplama_alir(self):
        """run_shadow_collect TAKLIT EDILMEZ: gercek alarm, gercek kilit dosyasi.

        Saglayici zaman asimina ugradiginda kilit serbest birakilmali ve hemen
        ardindan baska bir toplama kilidi alabilmeli.
        """
        import signal

        signal.signal(signal.SIGALRM, shadow_collector._on_alarm)
        signal.setitimer(signal.ITIMER_REAL, 0.4)

        def uyuyan_saglayici():
            time.sleep(10)
            return ([], {})

        with self.assertRaises(shadow_collector.ShadowTimeout):
            shadow_collector.run_shadow_collect(articles_provider=uyuyan_saglayici)
        signal.setitimer(signal.ITIMER_REAL, 0)

        # Kilit gercekten serbest: hemen ardindan baska toplama kilidi alabiliyor
        sonuc = shadow_collector.run_shadow_collect(articles_provider=lambda: ([], {}))
        self.assertFalse(sonuc.get("skipped"),
                         msg="zaman asimindan sonra kilit serbest birakilmali")
        self.assertEqual(sonuc.get("status"), "ok")

    def test_zaman_asiminda_nitter_backend_kancasi_temizlenir(self):
        """_default_fetch_articles cekisinde normal fonksiyonlar DEGISMEZ; zaman
        asiminda bagimsiz backend kancasi (contextvar) temizlenir."""
        import signal

        import agents.agent_fetcher as agent_fetcher
        import agents.fetcher_utils as fetcher_utils

        orig_af = getattr(agent_fetcher, "_record_nitter_instance_result", None)
        orig_fu = getattr(fetcher_utils, "_record_nitter_instance_result", None)
        durum = {}

        def uyuyan_fetch_all_feeds():
            # Ceki sirasinda: fonksiyonlar ayni, backend kancasi etkin
            durum["fonksiyonlar_ayni"] = (
                getattr(agent_fetcher, "_record_nitter_instance_result", None) is orig_af
                and getattr(fetcher_utils, "_record_nitter_instance_result", None) is orig_fu
            )
            durum["kanca_etkin"] = fetcher_utils._NITTER_RESULT_RECORDER.get() is not None
            time.sleep(10)
            return ([], {})

        with patch.object(agent_fetcher, "fetch_all_feeds", side_effect=uyuyan_fetch_all_feeds):
            signal.signal(signal.SIGALRM, shadow_collector._on_alarm)
            signal.setitimer(signal.ITIMER_REAL, 0.4)
            try:
                with self.assertRaises(shadow_collector.ShadowTimeout):
                    shadow_collector._default_fetch_articles()
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)

        self.assertTrue(durum.get("fonksiyonlar_ayni"),
                        msg="cekide normal nitter fonksiyonlari yamalanmamali")
        self.assertTrue(durum.get("kanca_etkin"),
                        msg="cekide bagimsiz backend kancasi etkin olmali")
        self.assertIs(getattr(agent_fetcher, "_record_nitter_instance_result", None), orig_af,
                      msg="agent_fetcher fonksiyonu ayni kalmali")
        self.assertIs(getattr(fetcher_utils, "_record_nitter_instance_result", None), orig_fu,
                      msg="fetcher_utils fonksiyonu ayni kalmali")
        self.assertIsNone(fetcher_utils._NITTER_RESULT_RECORDER.get(),
                          msg="zaman asiminda da backend kancasi temizlenmeli")

    def test_yarim_kalan_yazida_gecici_dosya_temizlenir_orijinal_tutarli(self):
        """Gercek yardimci (news_cache._atomic_write_json) uzerinden yazma kesintisi."""
        hedef = Path(self.tmpdir.name) / "veri.json"
        news_cache._atomic_write_json(str(hedef), {"saglam": True})
        orijinal = hedef.read_text(encoding="utf-8")

        # json.dump ortasinda duser: gecici dosya yarim yazilir, asil dosyaya gecilmez
        with self.assertRaises(TypeError):
            news_cache._atomic_write_json(str(hedef), {"bozuk": {1, 2}})

        self.assertEqual(hedef.read_text(encoding="utf-8"), orijinal,
                         msg="asil dosya yazma yarida kalirsa tutarli kalmali")
        kalan = [p.name for p in Path(self.tmpdir.name).iterdir() if ".tmp." in p.name]
        self.assertEqual(kalan, [], msg="gecici dosya temizlenmeli")

        # Ayni guvence gercek olcum yazisinda da gecerli (record_run yolu)
        shadow_metrics.record_run({"status": "ok", "fetched": 1, "added": 1})
        oncesi = Path(self.metrics_path).read_text(encoding="utf-8")
        with self.assertRaises(TypeError):
            shadow_metrics.record_run({"status": "ok", "kotu": {1, 2}})
        self.assertEqual(Path(self.metrics_path).read_text(encoding="utf-8"), oncesi)
        kalan = [p.name for p in Path(self.tmpdir.name).iterdir() if ".tmp." in p.name]
        self.assertEqual(kalan, [])

        # Kilitleme hatasi kilit takilmaz: sonraki kayit sorunsuz yazilir
        shadow_metrics.record_run({"status": "ok", "fetched": 2, "added": 0})
        self.assertEqual(len(shadow_metrics.load_metrics()["runs"]), 2)


class YedekKilitGuvenligi(unittest.TestCase):
    """Madde 5: yedek betigi kilit doluyken guvenli davranir (gercek calistirma)."""

    def test_kilit_doluyken_yedek_zorlamaz_guvenle_cikar(self):
        """Golge turu kilidi tutarken yedek kilit ALAMAZ: zorlamaz, 75 ile doner."""
        with tempfile.TemporaryDirectory() as tmp:
            kok = Path(tmp)
            (kok / "sunucu").mkdir()
            (kok / "data").mkdir()
            betik = kok / "sunucu" / "yedek.sh"
            shutil.copy2(YEDEK_SH, betik)
            (kok / ".env").write_text("YEDEK_SIFRESI=test-sifre\n", encoding="utf-8")

            # Test, ortak kilidi gercekten tutuyor (yedek bununla yarisiyor)
            import fcntl
            kilit = open(kok / "data" / ".calisiyor.lock", "a")
            self.addCleanup(kilit.close)
            fcntl.flock(kilit.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            sonuc = subprocess.run(
                ["bash", str(betik)],
                capture_output=True, text=True, timeout=60,
                cwd=str(kok),
                env={**os.environ,
                     "YEDEK_KILIT_DENEME": "1",
                     "YEDEK_KILIT_ARALIK_SANIYE": "1",
                     "OTOXTRA_BILDIRIM_KOMUTU": "true",
                     "OTOXTRA_VENV": "/var/lib/otoxtra-olmayan"},
            )
            cikti = sonuc.stdout + sonuc.stderr
            self.assertEqual(sonuc.returncode, 75, msg=cikti)
            self.assertIn("Yedek ALINMADI", cikti)
            self.assertFalse((kok / "backups").exists(),
                             msg="kilit alinamadan yedekleme baslamamali")


class KontrolKaynakDenemesi(unittest.TestCase):
    """/kontrol (shadow_collector --kontrol): kaynak denemesi raporu.

    Gereksinimler: gercek veri cekmeyi dener, kaynak basina basari/hata/cekan
    haber sayisi raporlar, golge altyapisini yeniden kullanir; icerik yazmaz,
    yayin yapmaz; yayin gecmisi, kuyruk ve yayin durumu DEGISMEZ; kendi zaman
    asimi vardir.
    """

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        kok = Path(self.tmpdir.name)
        self.kok = kok
        for p in (patch.object(news_cache, "CACHE_FILE", str(kok / "news_cache.json")),
                  patch.object(shadow_collector, "LOCK_FILE", str(kok / ".calisiyor.lock")),
                  patch.object(shadow_metrics, "METRICS_FILE", str(kok / "shadow_metrics.json"))):
            p.start()
            self.addCleanup(p.stop)
        self._eski_alarm = None

    def _alarm_koru(self):
        import signal
        self._eski_alarm = signal.getsignal(signal.SIGALRM)

        def geri_yukle():
            if self._eski_alarm is not None:
                signal.signal(signal.SIGALRM, self._eski_alarm)
        self.addCleanup(geri_yukle)

    def _calistir(self, saglayici):
        # 2-5 alanlari bu sinifta sahtelenir; kendi denemeleri KontrolAlanRaporu'ndadir.
        with patch.object(shadow_collector, "_default_fetch_articles", saglayici), \
             patch.object(kontrol_probes, "alan_icerik_uretimi", lambda: ["\u2714 sahte-icerik"]), \
             patch.object(kontrol_probes, "alan_gorsel_uretimi", lambda: ["\u2714 sahte-gorsel"]), \
             patch.object(kontrol_probes, "alan_instagram", lambda: ["\u2714 sahte-ig"]), \
             patch.object(kontrol_probes, "alan_yayin_onkosullari", lambda: ["\u2714 sahte-yayin"]):
            cikti = io.StringIO()
            with contextlib.redirect_stdout(cikti):
                kod = shadow_collector.main(["--kontrol"])
        return kod, cikti.getvalue()

    def test_kontrol_kaynak_bazli_rapor_uretir(self):
        self._alarm_koru()
        saglik = {
            "AA": {"status": "ok", "count": 3, "detail": "", "attempts": 1},
            "TRT": {"status": "error", "count": 0, "detail": "http_403", "attempts": 2},
            "Nitter/X": {"status": "ok", "count": 1, "detail": "", "attempts": 1},
        }

        def saglayici():
            return ([{"title": "H", "link": "https://ex.com/1", "source_name": "AA"}], saglik)

        kod, metin = self._calistir(saglayici)
        self.assertEqual(kod, 0)
        self.assertIn("SONUC: KONTROL_TAMAM", metin)
        self.assertIn("toplam 3", metin)
        self.assertIn("ba\u015far\u0131l\u0131 2", metin)
        self.assertIn("hatal\u0131 1", metin)
        self.assertIn("AA: ok (3 haber)", metin)
        self.assertIn("TRT: error (0 haber)", metin)
        self.assertIn("http_403", metin)
        self.assertIn("\u00c7ekilen haber: 1", metin)

    def test_kontrol_yayin_gecmisine_kuyruga_ve_yayin_durumuna_dokunmaz(self):
        self._alarm_koru()
        veri = self.kok / "veri"
        (veri / "data").mkdir(parents=True)
        (veri / "queue").mkdir()
        (veri / "data" / "posted_news.json").write_text('{"posts": ["eski"]}', encoding="utf-8")
        (veri / "queue" / "pipeline.json").write_text('{"kayitlar": ["a"]}', encoding="utf-8")
        (veri / "data" / "nitter_health.json").write_text("{}", encoding="utf-8")
        onceki = _dizin_parmak_izi(veri)

        def saglayici():
            return ([{"title": "H", "link": "https://ex.com/1", "source_name": "AA"}],
                    {"AA": {"status": "ok", "count": 1, "detail": "", "attempts": 1}})

        with _no_network(), _forbid_imports():
            kod, _metin = self._calistir(saglayici)
        self.assertEqual(kod, 0)
        self.assertEqual(_dizin_parmak_izi(veri), onceki,
                         msg="/kontrol yayin gecmisi/kuyruk/yayin durumuna dokunmamali")

    def test_kontrol_kilit_doluysa_mesgul_raporu_verir(self):
        self._alarm_koru()
        import fcntl
        kilit = open(shadow_collector.LOCK_FILE, "a+")
        fcntl.flock(kilit, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(kilit.close)

        def saglayici():
            raise AssertionError("kilit doluyken toplama yapilmamali")
        kod, metin = self._calistir(saglayici)
        self.assertEqual(kod, 0)
        self.assertIn("SONUC: KONTROL_MESGUL", metin)

    def test_kontrol_kendi_zaman_asimiyla_kontrollu_durur(self):
        self._alarm_koru()
        os.environ["KONTROL_ZAMAN_ASIMI"] = "1"
        self.addCleanup(os.environ.pop, "KONTROL_ZAMAN_ASIMI", None)

        def yavas():
            time.sleep(4)
            return [], {}
        baslangic = time.monotonic()
        kod, metin = self._calistir(yavas)
        gecen = time.monotonic() - baslangic
        self.assertEqual(kod, 124)
        self.assertIn("SONUC: KONTROL_ZAMAN_ASIMI", metin)
        self.assertLess(gecen, 3.5, msg="zaman asimi calismayi zamaninda durdurmalı")

    def test_kontrol_toplama_hatasini_raporlar(self):
        self._alarm_koru()

        def hatali():
            raise RuntimeError("tum feed'ler dustu")
        kod, metin = self._calistir(hatali)
        self.assertEqual(kod, 1)
        self.assertIn("SONUC: KONTROL_HATA", metin)
        self.assertIn("tum feed'ler dustu", metin)



class KontrolAlanRaporu(unittest.TestCase):
    """/kontrol 5 alan raporu: her alanin SONUCU AYRI AYRI uretilir.

    Gereksinimler: haber cekimi gercek kaynaklardan denenir; icerik icin kucuk
    yan etkisiz API kontrolu, gorsel icin YALNIZ YEREL uretim, Instagram icin
    SALT OKUNUR API cagrisi, yayin onkosullari icin yerel varlik denetimi
    yapilir. Yayinla dogrulanamayan hicbir kosul basarili gosterilmez; daima
    "gercek yayinla dogrulanmadi" etiketiyle raporlanir. Yayin, kuyruk,
    posted_news gecmisi ve yayin durumu DEGISMEZ; harici gorsel yuklenmez.
    """

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.kok = Path(self.tmpdir.name)
        for p in (patch.object(news_cache, "CACHE_FILE", str(self.kok / "news_cache.json")),
                  patch.object(shadow_collector, "LOCK_FILE", str(self.kok / ".calisiyor.lock")),
                  patch.object(shadow_metrics, "METRICS_FILE", str(self.kok / "shadow_metrics.json"))):
            p.start()
            self.addCleanup(p.stop)

    def _alarm_koru(self):
        import signal
        eski = signal.getsignal(signal.SIGALRM)

        def geri_yukle():
            signal.signal(signal.SIGALRM, eski)
        self.addCleanup(geri_yukle)

    def _calistir(self, saglayici, alanlar=None):
        """--kontrol calistirir. alanlar: {probe_fonk_adi: sahte_fonk}; verilmezse GERCEK probe'lar."""
        yamalar = [patch.object(shadow_collector, "_default_fetch_articles", saglayici)]
        for ad, fonk in (alanlar or {}).items():
            yamalar.append(patch.object(kontrol_probes, ad, fonk))
        for y in yamalar:
            y.start()
            self.addCleanup(y.stop)
        cikti = io.StringIO()
        with contextlib.redirect_stdout(cikti):
            kod = shadow_collector.main(["--kontrol"])
        return kod, cikti.getvalue()

    def test_butun_alanlar_ayri_ayri_raporlanir(self):
        self._alarm_koru()

        def saglayici():
            return ([{"title": "H", "link": "https://ex.com/1", "source_name": "AA"}],
                    {"AA": {"status": "ok", "count": 1, "detail": "", "attempts": 1}})
        alanlar = {
            "alan_icerik_uretimi": lambda: ["\u2714 sahte-icerik"],
            "alan_gorsel_uretimi": lambda: ["\u2714 sahte-gorsel"],
            "alan_instagram": lambda: ["\u2714 sahte-ig"],
            "alan_yayin_onkosullari": lambda: ["\u2714 sahte-yayin"],
        }
        kod, metin = self._calistir(saglayici, alanlar)
        self.assertEqual(kod, 0)
        self.assertIn("SONUC: KONTROL_TAMAM", metin)
        for baslik in ("1/5 Haber kaynaklar", "2/5 \u0130\u00e7erik \u00fcretimi",
                       "3/5 G\u00f6rsel \u00fcretimi", "4/5 Instagram",
                       "5/5 Yay\u0131n \u00f6nko\u015fullar\u0131"):
            self.assertIn(baslik, metin, msg=baslik)
        for isaret in ("sahte-icerik", "sahte-gorsel", "sahte-ig", "sahte-yayin"):
            self.assertIn(isaret, metin, msg=isaret)

    def test_alanlar_bagimsizdir_biri_cokerse_digerleri_raporlanir(self):
        self._alarm_koru()

        def saglayici():
            return ([], {})

        def coken():
            raise ValueError("beklenmeyen")
        alanlar = {
            "alan_icerik_uretimi": coken,
            "alan_gorsel_uretimi": lambda: ["\u2714 sahte-gorsel"],
            "alan_instagram": lambda: ["\u2714 sahte-ig"],
            "alan_yayin_onkosullari": lambda: ["\u2714 sahte-yayin"],
        }
        kod, metin = self._calistir(saglayici, alanlar)
        self.assertEqual(kod, 0)
        self.assertIn("Kontrol \u00e7al\u0131\u015ft\u0131r\u0131lamad\u0131 (ValueError)", metin)
        self.assertIn("sahte-gorsel", metin)
        self.assertIn("sahte-ig", metin)
        self.assertIn("sahte-yayin", metin)

    def test_icerik_alani_kucuk_api_dener_ve_hatti_etiketler(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "sakla-anahtar"}, clear=False):
            with patch("core.ai_client.ask_ai", return_value="TAMAM") as ai:
                satirlar = kontrol_probes.alan_icerik_uretimi()
        self.assertEqual(ai.call_count, 1)
        self.assertEqual(ai.call_args.kwargs.get("max_tokens"), 8)
        self.assertIn("TAMAM", ai.call_args.args[0])
        govde = "\n".join(satirlar)
        self.assertIn("K\u00fc\u00e7\u00fck API \u00e7a\u011fr\u0131s\u0131 yan\u0131t verdi", govde)
        self.assertTrue(any(s.startswith("\u26a0") and "ger\u00e7ek yay\u0131nla do\u011frulanmad\u0131" in s
                            for s in satirlar), msg=govde)

    def test_icerik_alani_anahtar_yoksa_ve_yanitsizsa_hata_verir(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch("core.ai_client.ask_ai", side_effect=AssertionError("cagriLMAMALI")) as ai:
                satirlar = kontrol_probes.alan_icerik_uretimi()
        ai.assert_not_called()
        self.assertTrue(any("hi\u00e7bir AI anahtar\u0131 yok" in s and s.startswith("\u2716")
                            for s in satirlar), msg=str(satirlar))
        with patch.dict(os.environ, {"GROQ_API_KEY": "sakla"}, clear=False):
            with patch("core.ai_client.ask_ai", return_value=""):
                satirlar = kontrol_probes.alan_icerik_uretimi()
        self.assertTrue(any("yan\u0131ts\u0131z" in s and s.startswith("\u2716") for s in satirlar),
                        msg=str(satirlar))

    def test_gorsel_alani_yerel_uretim_ve_harici_yukleme_yok(self):
        with _no_network():
            satirlar = kontrol_probes.alan_gorsel_uretimi()
        govde = "\n".join(satirlar)
        self.assertIn("Yerel kart \u00fcretimi ba\u015far\u0131l\u0131", govde)
        self.assertTrue(any(s.startswith("\u26a0") and "Harici g\u00f6rsel" in s for s in satirlar),
                        msg=govde)

    def test_instagram_alani_salt_okunur_get_yapar(self):
        with patch.dict(os.environ, {"IG_USER_ID": "123", "IG_ACCESS_TOKEN": "sakla-token"}, clear=False):
            with patch("requests.get") as get, \
                 patch("requests.post", side_effect=AssertionError("POST yasak")):
                get.return_value.status_code = 200
                get.return_value.json.return_value = {"id": "123", "username": "otoxtra"}
                satirlar = kontrol_probes.alan_instagram()
        self.assertEqual(get.call_count, 1)
        args, kwargs = get.call_args
        self.assertIn("graph.instagram.com", args[0])
        self.assertEqual(kwargs["params"]["fields"], "id,username")
        self.assertEqual(kwargs["params"]["access_token"], "sakla-token")
        govde = "\n".join(satirlar)
        self.assertIn("hesap do\u011fruland\u0131 (username=otoxtra)", govde)
        self.assertTrue(any(s.startswith("\u26a0") and "Payla\u015f\u0131m izni" in s for s in satirlar),
                        msg=govde)

    def test_instagram_alani_hata_durumlarinda_token_sizdirmaz(self):
        ortam = {"IG_USER_ID": "123", "IG_ACCESS_TOKEN": "sakla-token"}
        with patch.dict(os.environ, ortam, clear=False):
            with patch("requests.get", side_effect=RuntimeError(
                    "istek https://graph.instagram.com/me?access_token=sakla-token")):
                satirlar = kontrol_probes.alan_instagram()
        govde = "\n".join(satirlar)
        self.assertNotIn("sakla-token", govde)
        self.assertIn("ba\u011flant\u0131 hatas\u0131 (RuntimeError)", govde)
        with patch.dict(os.environ, ortam, clear=False):
            with patch("requests.get") as get:
                get.return_value.status_code = 401
                satirlar = kontrol_probes.alan_instagram()
        self.assertTrue(any("HTTP 401" in s and s.startswith("\u2716") for s in satirlar),
                        msg=str(satirlar))
        with patch.dict(os.environ, {}, clear=True):
            satirlar = kontrol_probes.alan_instagram()
        self.assertTrue(any("eksik kimlik: IG_USER_ID, IG_ACCESS_TOKEN" in s for s in satirlar),
                        msg=str(satirlar))

    def test_yayin_onkosullari_alani_varlik_denetimi(self):
        with patch.dict(os.environ, {}, clear=True):
            satirlar = kontrol_probes.alan_yayin_onkosullari()
        govde = "\n".join(satirlar)
        self.assertIn("Yay\u0131n kimlikleri eksik: IG_USER_ID", govde)
        self.assertIn("Bildirim kimlikleri eksik: TELEGRAM_BOT_TOKEN", govde)
        dolu = {ad: "x" for ad in
                kontrol_probes.YAYIN_KIMLIKLERI + kontrol_probes.BILDIRIM_KIMLIKLERI}
        with patch.dict(os.environ, dolu, clear=False):
            satirlar = kontrol_probes.alan_yayin_onkosullari()
        govde = "\n".join(satirlar)
        self.assertIn("Yay\u0131n kimlikleri mevcut (yaln\u0131z varl\u0131k denetimi)", govde)
        self.assertIn("yay\u0131n yap\u0131lmad\u0131", govde)

    def test_dogrulanamayan_hicbir_satir_basarili_gosterilmez(self):
        with patch.dict(os.environ, {}, clear=True):
            for fonk in (kontrol_probes.alan_icerik_uretimi,
                         kontrol_probes.alan_gorsel_uretimi,
                         kontrol_probes.alan_instagram,
                         kontrol_probes.alan_yayin_onkosullari):
                satirlar = fonk()
                etiketli = [s for s in satirlar if "ger\u00e7ek yay\u0131nla do\u011frulanmad\u0131" in s]
                self.assertTrue(etiketli, msg=fonk.__name__)
                for s in etiketli:
                    self.assertTrue(s.startswith("\u26a0"), msg=s)
                    self.assertNotIn("\u2714", s)

    def test_cikti_sirlari_maskeler(self):
        """Anahtar/token degerleri /kontrol ciktisina HICBIR SEKILDE gecmez."""
        self._alarm_koru()
        gizli = "GIZLI_TOKEN_12345"
        ortam = {"IG_ACCESS_TOKEN": gizli, "GEMINI_API_KEY": "GIZLI_ANAHTAR_987"}

        def hatali():
            raise RuntimeError("istek sirasinda " + gizli + " reddedildi")
        alanlar = {
            "alan_icerik_uretimi": lambda: ["\u2714 sahte-icerik"],
            "alan_gorsel_uretimi": lambda: ["\u2714 sahte-gorsel"],
            "alan_instagram": lambda: ["\u2714 sahte-ig"],
            "alan_yayin_onkosullari": lambda: ["\u2714 sahte-yayin"],
        }
        with patch.dict(os.environ, ortam, clear=False):
            kod, metin = self._calistir(hatali, alanlar)
        self.assertEqual(kod, 1)
        self.assertIn("SONUC: KONTROL_HATA", metin)
        self.assertNotIn(gizli, metin, msg="sizinti: token ciktiya gecti")
        self.assertNotIn("GIZLI_ANAHTAR_987", metin)
        self.assertIn("Toplama hatas", metin)

        from core.kontrol_probes import sirlari_maskele
        with patch.dict(os.environ, {"IG_ACCESS_TOKEN": "KISA",
                                     "GROQ_API_KEY": "GROQ_GIZLI_1"}, clear=False):
            self.assertEqual(sirlari_maskele("x KISA y GROQ_GIZLI_1 z"),
                             "x KISA y *** z", msg="kisa deger maskelenmez")

    def test_probe_modulu_yayin_hattini_cagirmaz_ve_istek_atmaz(self):
        """Statik kanit: probes yayin hattini import etmez, POST/yukleme yapmaz."""
        kod = (DEPO / "core" / "kontrol_probes.py").read_text(encoding="utf-8").lower()
        yasaklar = ["agent_", "orchestrator", "core.runner", "image_uploader",
                    "image_search", "image_scraper", "requests.post", "upload",
                    "post_story", "publish", "story_container"]
        for yasak in yasaklar:
            self.assertNotIn(yasak, kod,
                             msg=f"kontrol_probes.py '{yasak}' tasimamali")

    def test_gercek_denetimler_yayin_durumuna_dokunmaz(self):
        self._alarm_koru()
        veri = self.kok / "veri"
        (veri / "data").mkdir(parents=True)
        (veri / "queue").mkdir()
        (veri / "data" / "posted_news.json").write_text('{"posts": ["eski"]}', encoding="utf-8")
        (veri / "queue" / "pipeline.json").write_text('{"kayitlar": ["a"]}', encoding="utf-8")
        (veri / "data" / "nitter_health.json").write_text("{}", encoding="utf-8")
        onceki = _dizin_parmak_izi(veri)

        def saglayici():
            return ([{"title": "H", "link": "https://ex.com/1", "source_name": "AA"}],
                    {"AA": {"status": "ok", "count": 1, "detail": "", "attempts": 1}})

        with _no_network(), patch.dict(os.environ, {}, clear=True):
            kod, metin = self._calistir(saglayici)  # gercek probe'lar (yalniz fetch yamali)
        self.assertEqual(kod, 0)
        self.assertEqual(_dizin_parmak_izi(veri), onceki,
                         msg="gercek denetimler yayin gecmisi/kuyruk/yayin durumuna dokunmamali")
        self.assertGreaterEqual(metin.count("ger\u00e7ek yay\u0131nla do\u011frulanmad\u0131"), 4,
                                msg=metin)


class AnaHaberToplayiciRitimVeUctanUcaSozlesme(unittest.TestCase):
    """PR 1 kabul kriterleri: tek ana toplayici akisi, gunduz/gece ritmi ve
    atlanan/kacan tur sonrasi kilitlenmeme regresyonlari."""

    def test_tek_toplama_turunda_fetch_all_feeds_tam_bir_kez_cagrilir_yayinci_ag_yapmaz(self):
        import agents.agent_fetcher as agent_fetcher

        now = datetime.now(timezone.utc).isoformat()
        makaleler = [
            {
                "title": "Yeni elektrikli SUV modeli Turkiye fiyatini acikladi",
                "summary": "Yeni elektrikli otomobil fiyat listesi ve menzil verileri paylasildi.",
                "link": "https://example.com/elektrikli-suv-fiyat",
                "source_name": "OtoKaynak",
                "published": now,
                "image_url": "https://cdn.example.com/suv.jpg",
                "rss_image_url": "https://cdn.example.com/suv.jpg",
                "image_candidates": ["https://cdn.example.com/suv.jpg"],
                "image_source": "rss",
                "language": "tr",
                "source_priority": "high",
                "can_scrape_image": True,
            }
        ]
        saglik = {"OtoKaynak": {"status": "ok", "count": 1, "detail": "", "attempts": 1}}

        with tempfile.TemporaryDirectory() as tmp:
            kok = Path(tmp)
            with _no_network(), \
                 patch.object(news_cache, "CACHE_FILE", str(kok / "news_cache.json")), \
                 patch.object(shadow_collector, "LOCK_FILE", str(kok / ".calisiyor.lock")), \
                 patch.object(shadow_metrics, "METRICS_FILE", str(kok / "shadow_metrics.json")), \
                 patch.object(shadow_nitter_health, "SHADOW_HEALTH_FILE",
                              str(kok / "shadow_nitter_health.json")), \
                 patch.object(agent_fetcher, "fetch_all_feeds",
                              return_value=(makaleler, saglik)) as sahte_fetch, \
                 patch.object(agent_fetcher, "_is_test_mode", return_value=True):
                sonuc = shadow_collector.run_shadow_collect()
                self.assertEqual(sonuc["status"], "ok")
                self.assertEqual(sonuc["added"], 1)
                self.assertEqual(sahte_fetch.call_count, 1,
                                 msg="tek toplama calismasinda fetch_all_feeds yalnizca bir kez cagrilmali")

                # Yayinci pes pese calissa bile hicbir ag istegi veya ikinci fetch_all_feeds cagrisi yapmaz
                adaylar1, yayin_saglik1 = agent_fetcher.fetch_and_filter_news()
                adaylar2, _ = agent_fetcher.fetch_and_filter_news()
                self.assertEqual(sahte_fetch.call_count, 1,
                                 msg="yayinci kaynaklara ikinci kez istek atmamali")
                self.assertEqual(len(adaylar1), 1)
                self.assertEqual(len(adaylar2), 1)
                self.assertEqual(yayin_saglik1.get("OtoKaynak", {}).get("status"), "ok")

    def test_atlanan_veya_hatali_tur_sonraki_planli_calismayi_kilitlemez(self):
        import fcntl

        with tempfile.TemporaryDirectory() as tmp:
            kok = Path(tmp)
            lock_path = str(kok / ".calisiyor.lock")
            with _no_network(), \
                 patch.object(news_cache, "CACHE_FILE", str(kok / "news_cache.json")), \
                 patch.object(shadow_collector, "LOCK_FILE", lock_path), \
                 patch.object(shadow_metrics, "METRICS_FILE", str(kok / "shadow_metrics.json")):
                # 1) Yayin veya yedek kilidi tutarken planli toplama turu guvenle atlar
                with open(lock_path, "a+", encoding="utf-8") as dis_kilit:
                    fcntl.flock(dis_kilit.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        atlanan = shadow_collector.run_shadow_collect(
                            articles_provider=lambda: ([{"title": "Atlanmali", "link": "https://ex.com/a"}], {})
                        )
                    finally:
                        fcntl.flock(dis_kilit.fileno(), fcntl.LOCK_UN)
                self.assertTrue(atlanan["skipped"])
                self.assertEqual(atlanan["reason"], "lock_busy")

                # 2) Sonraki turda kaynak hatasi olsa dahi kilit serbest kalir
                hatali = shadow_collector.run_shadow_collect(
                    articles_provider=lambda: (_ for _ in ()).throw(RuntimeError("gecici ag hatasi"))
                )
                self.assertEqual(hatali["status"], "error")

                # 3) Izleyen planli tur kilitlenmeden normal calisir ve havuzu gunceller
                normal = shadow_collector.run_shadow_collect(
                    articles_provider=lambda: (
                        [{"title": "Taze Haber", "link": "https://ex.com/taze", "source_name": "S",
                          "published": NOW_ISO}],
                        {"S": {"status": "ok", "count": 1}},
                    )
                )
                self.assertFalse(normal["skipped"])
                self.assertEqual(normal["status"], "ok")
                self.assertEqual(normal["added"], 1)

    def test_coklu_oncalendar_gunduz_gece_ritmi_ve_ay_yil_gecisleri(self):
        ifadeler = _timer_oncalendar_satirlari("otoxtra-golge.timer")
        self.assertEqual(len(ifadeler), 3)

        # Subat sonu / Mart basi (ay gecisi) uzerinde de ayni gunluk 15 tur ritmi bozulmaz
        subat_zamanlari = _systemd_takvim_zamanlari(
            ifadeler, "2027-02-27 00:00:00 UTC", iterasyon=60
        )
        iki_gun = [
            z for z in subat_zamanlari
            if datetime(2027, 2, 27) <= z < datetime(2027, 3, 1)
        ]
        self.assertEqual(len(iki_gun), 30, msg="her tam gunde tam 15 toplama turu olmali")

        # Gece (00:00-06:00): tam 150 dk araliklarla 3 tur (00:25, 02:55, 05:25)
        ilk_gun = [z for z in iki_gun if z.date() == datetime(2027, 2, 27).date()]
        gece = [z for z in ilk_gun if z.hour < 6]
        self.assertEqual([z.strftime("%H:%M") for z in gece], ["00:25", "02:55", "05:25"])
        self.assertEqual(int((gece[1] - gece[0]).total_seconds() // 60), 150)
        self.assertEqual(int((gece[2] - gece[1]).total_seconds() // 60), 150)

        # Gunduz (06:00-24:00): 12 tur (06:30..23:25), ~92.3 dk ortalama ritim, 65..115 dk bandinda
        gunduz = [z for z in ilk_gun if z.hour >= 6]
        self.assertEqual(len(gunduz), 12)
        gunduz_araliklar = [
            int((b - a).total_seconds() // 60) for a, b in zip(gunduz, gunduz[1:])
        ]
        self.assertTrue(
            all(65 <= dk <= 115 for dk in gunduz_araliklar),
            msg=f"beklenmeyen gunduz araligi: {gunduz_araliklar}",
        )
        self.assertAlmostEqual(sum(gunduz_araliklar) / len(gunduz_araliklar), 1015 / 11, places=2)


if __name__ == "__main__":
    unittest.main()
