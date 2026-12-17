"""
core/shadow_collector.py - Ana Haber Toplayici (Golge Toplama Mimarisi)

Kurallar:
  - OtoXtra'nin resmi ve tek ana haber toplama mekanizmasidir; kaynaklari agdan
    yalnizca bu modul (fetch_all_feeds uzerinden) tarar, yayinci ise haberleri
    dogrudan news_cache.json havuzundan okur.
  - Mevcut data/.calisiyor.lock kilidini non-blocking flock ile kullanir; kilit mesgulse atlar.
  - Normal yayin akisinin hicbir bilesenine (calistirici, yayinci, Telegram bildirimi,
    last_check_time, pipeline.json ve posted_news.json) yan etki olusturmaz.
  - Yalnizca news_cache.json, data/shadow_metrics.json ve bu toplayiciya OZEL
    data/shadow_nitter_health.json dosyalarina yazar.
    (/kontrol modunda ek olarak yalnizca gecici dizinlere yazar; bkz. kontrol_denetimi.)
  - fetch_all_feeds() yanindaki source_health kayitlari shadow_metrics.json'a islenir;
    nitter instance saglik kayitlarina (data/nitter_health.json) yan etki yapmaz.
  - Cekis sirasinda nitter instance sonuclari normal saglik kaydinin yerine
    core.shadow_nitter_health kaydina yazilir; instance onceligi yalnizca bu
    bagimsiz kayittan uretilir (normal sistemin saglik dosyasi okunmaz/yazilmaz).

Kullanim:
    python -m core.shadow_collector           # tek toplama turu (systemd: otoxtra-golge.service)
    python -m core.shadow_collector --rapor   # olcum kayitlarini yazdirir, toplama yapmaz

    Nitter instance onceligi bu calismada `core.shadow_nitter_health` kaydindan
    uretilir; normal `data/nitter_health.json` okunmaz/yazilmaz.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

from core import news_cache, shadow_metrics
from core import shadow_nitter_health
from core.logger import log

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCK_FILE = os.path.join(_BASE_DIR, "data", ".calisiyor.lock")
# Path olmali: _setup_file_logging() .parent/.exists()/.stat()/.with_suffix()/.rename()
# gibi Path'e ozel metotlar kullanir (str ile sessizce bozulurdu).
_LOG_PATH = Path(_BASE_DIR) / "logs" / "otoxtra.log"
_LOG_MAX_BYTES = 5 * 1024 * 1024
_DEFAULT_TIMEOUT_MINUTES = 19.0


class ShadowTimeout(BaseException):
    """Golge toplama sure sinirini asti. (BaseException: genel except Exception bloklarina takilmaz)"""


# ── GOLGE NITTER ONCELIKLENDIRME (bagimsiz backend, yama YOK) ────────────────
#
# Normal sistemin saglik kaydi (data/nitter_health.json) ve modul fonksiyonlari
# HICBIR ZAMAN degistirilmez. Bunun yerine `agents.fetcher_utils` icindeki iki
# bagimsiz kanca (contextvar) YALNIZCA bu cekis baglaminda ayarlanir:
#   * _NITTER_RESULT_RECORDER     -> instance sonuclari golge kaydina yazilir
#   * _NITTER_CANDIDATE_PROVIDER  -> aday sirasi golge kaydindan uretilir
# Kancalar contextvar oldugu icin yalnizca bu baglami (ve ondan kopyalanan
# baglamlari) etkiler; ayni surecteki baska thread, lazy import ile alinan
# referanslar ve sonraki cagrilar normal davranisa devam eder.

_SHADOW_BACKEND_NOTE = (
    "[SHADOW_COLLECT] Golge nitter onceliklendirmesi etkin: instance sirasi ve kayitlar "
    "yalnizca data/shadow_nitter_health.json uzerinden (bagimsiz backend)."
)


def _shadow_nitter_prioritization_enabled() -> bool:
    """Golge tarafinda bagimsiz nitter onceliklendirmesi acik mi (varsayilan: acik)?"""
    raw = os.environ.get("SHADOW_NITTER_PRIORITY")
    if raw is None:
        return True
    return str(raw).strip().lower() not in {"false", "0", "no", "off"}


def _shadow_candidate_hosts(fu, feed_url: str, rotation_mode=None,
                            max_candidates: Optional[int] = None) -> list:
    """Normal sistemin aday URETIM mantigini bozmadan host listesini onceliklendirir.

    Sira ONEMLI: once TUM uygun instance havuzu uretilir (aday limiti
    UYGULANMAZ), sonra host'lar golge saglik kaydina gore siralanir, en son
    mevcut aday limiti uygulanir. Boylece ilk N aday beklemede olsa bile
    havuzun geri kalanindaki saglikli instance'lar secilebilir.

    Havuz uretimi normal `_nitter_candidate_urls_base` mantigini
    `use_normal_health=False` ile kullanir: emekli instance elemesi, self-host
    ilk aday kurali, sorgu korunumu aynen gecerli olur; normal saglik kaydi
    (data/nitter_health.json ve bellek onbellegi) OKUNMAZ. URL'ler YENIDEN
    KURULMAZ: her host icin kaynagin orijinal aday URL'si korunur (ozel
    port/http semasi kaybolmaz).
    """
    from urllib.parse import urlparse

    pool_hosts = set(fu._nitter_instance_hosts() or [])
    # Limiti asmayan "tam havuz" istegi: havuz + olasi self-host adayi.
    tam_havuz = max(len(pool_hosts) + 1, 1)

    # Kancasiz normal uretim (saglayici kendini tekrar tetiklemesin) + normal
    # saglik kaydi okunmaz. Aday limiti burada UYGULANMAZ.
    try:
        base_candidates = list(
            fu._nitter_candidate_urls_base(feed_url, rotation_mode=rotation_mode,
                                           max_candidates=tam_havuz,
                                           use_normal_health=False) or []
        )
    except TypeError:
        # Eski imzali (use_normal_health almayan) fetcher_utils: normal uretim.
        base_candidates = list(
            fu._nitter_candidate_urls_base(feed_url, rotation_mode=rotation_mode,
                                           max_candidates=tam_havuz) or []
        )
    if not base_candidates:
        return []

    source_host = fu._normalize_instance_host(urlparse(feed_url or "").netloc)
    retired = getattr(fu, "_RETIRED_NITTER_INSTANCE_HOSTS", frozenset())

    # host -> orijinal URL (yeniden kurma YOK; port/sema/sorgu aynen korunur)
    urls_by_host: dict = {}
    for url in base_candidates:
        host = fu._normalize_instance_host(urlparse(url or "").netloc)
        if host and host not in urls_by_host:
            urls_by_host[host] = url
    if not urls_by_host:
        return base_candidates

    # Normal toplayiciyla ayni limit semantigi: verilen deger yoksa feed basina
    # varsayilan (NITTER_MAX_INSTANCES_PER_FEED).
    limit = max_candidates if (isinstance(max_candidates, int) and max_candidates > 0) \
        else fu._nitter_max_instances_per_feed()

    self_host = source_host if (source_host and source_host not in pool_hosts
                                and source_host not in retired) else ""
    plan = shadow_nitter_health.plan_hosts(list(urls_by_host))
    # plan["order"]: beklemede olmayanlar oncelik sirasiyla; havuzun TAMAMI
    # beklemedeyse son care olarak hepsi (all_in_cooldown_fallback) doner.
    ordered = [h for h in plan["order"] if h in urls_by_host]
    if not ordered:
        # Plan sirasi bos kaldi (tum adaylar plan disi): normal uretim sirasina
        # dus. Self-host kurali ve limit asagida aynen uygulanir; self-host yoksa
        # sonuc base_candidates[:limit] ile birebir aynidir.
        ordered = list(urls_by_host)

    # Self-host (havuz disi) instance kullanici tercihidir: saglik puani onu
    # geriye atamaz/silemez; normal toplayicida oldugu gibi her zaman ilk aday
    # ve limit sayimina DAHIL DEGIL.
    if self_host and self_host in urls_by_host:
        digerleri = [h for h in ordered if h != self_host]
        secilen = [self_host] + digerleri[:limit]
    else:
        secilen = ordered[:limit]
    return [urls_by_host[host] for host in secilen]


class _ShadowNitterBackend:
    """Golge cekisi icin bagimsiz saglik backend'i (normal fonksiyonlara dokunmaz).

    Kullanim:
        backend = _ShadowNitterBackend()
        with backend:
            articles, health = agent_fetcher.fetch_all_feeds()
        backend.stats  # {"attempted_hosts": [...], "errors": {...}}
    """

    def __init__(self, enabled: Optional[bool] = None):
        self.enabled = _shadow_nitter_prioritization_enabled() if enabled is None else bool(enabled)
        self.stats: dict[str, Any] = {"attempted_hosts": [], "errors": {}}
        self._tokens: Optional[dict] = None

    def __bool__(self) -> bool:
        """`if backend:` -> kancalar gercekten ayarlandi mi?"""
        return self._tokens is not None

    def __enter__(self):
        if not self.enabled:
            return self
        from agents import fetcher_utils

        if not hasattr(fetcher_utils, "_set_nitter_health_backend"):
            # Kanca API'si yok (ornek: testte taklit edilmis modul nesnesi):
            # toplama devam eder, yalnizca onceliklendirme uygulanmaz.
            log("[SHADOW_COLLECT] Nitter kanca API'si bulunamadi; onceliklendirme atlandi", "WARNING")
            return self
        self._tokens = fetcher_utils._set_nitter_health_backend(
            recorder=self.record, candidate_provider=self.candidates
        )
        log(_SHADOW_BACKEND_NOTE, "INFO")
        return self

    def __exit__(self, exc_type, exc, tb):
        from agents import fetcher_utils

        tokens, self._tokens = self._tokens, None
        reset = getattr(fetcher_utils, "_reset_nitter_health_backend", None)
        if reset is not None:
            reset(tokens)
        return False

    # -- kanca fonksiyonlari ------------------------------------------------ #
    def record(self, host, success, reason="", status_code=None, blocked=False, article_count=0):
        """Normal `_record_nitter_instance_result` sozlesmesini tasir (ayni donus)."""
        normalized = str(host or "").strip().lower()
        stats = self.stats
        if normalized and normalized not in stats["attempted_hosts"]:
            stats["attempted_hosts"].append(normalized)
        if not success:
            error_class = shadow_nitter_health.classify_result(
                reason=reason, status_code=status_code, attempted=True
            )
            stats["errors"][error_class] = stats["errors"].get(error_class, 0) + 1
        # `blocked` bilincli olarak YOK SAYILIR: golge tarafinda kalici devre disi
        # birakma yoktur, bekletme suresi hata sinifindan hesaplanir.
        entry = shadow_nitter_health.record_result(
            host, success=success, reason=reason, status_code=status_code,
            article_count=article_count if success else 0,
        )
        if success:
            return "ok"
        state = shadow_nitter_health.host_status(entry)
        if state == shadow_nitter_health.STATE_COOLDOWN:
            return "blocked"
        if state == shadow_nitter_health.STATE_DEGRADED:
            return "degraded"
        return "ok"

    def candidates(self, feed_url, rotation_mode=None, max_candidates=None):
        """Normal aday listesini golge onceligine gore siralar (hata -> normal)."""
        from agents import fetcher_utils

        return _shadow_candidate_hosts(fetcher_utils, feed_url, rotation_mode, max_candidates)


def _shadow_nitter_report(stats: Optional[dict], articles: list) -> dict:
    """Golge toplama raporuna eklenecek nitter ozeti (shadow_metrics ile uyumlu).

    Alanlar geriye donuk uyumludur: eski kayitlarda bu blok yoktur, okuyan taraf
    `.get("nitter")` ile kontrol eder.
    """
    stats = stats if isinstance(stats, dict) else {}
    attempted = list(stats.get("attempted_hosts") or [])
    errors = dict(stats.get("errors") or {})
    per_host: dict[str, int] = {}
    for article in articles or []:
        if not isinstance(article, dict):
            continue
        host = str(article.get("source_instance") or "").strip().lower()
        if not host:
            continue
        per_host[host] = per_host.get(host, 0) + 1
    productive = sorted(per_host.items(), key=lambda item: (-item[1], item[0]))
    failed = sorted(
        {host for host in attempted if host not in per_host}
    )
    snapshot = shadow_nitter_health.snapshot_for_report()
    return {
        "attempted_instances": len(attempted),
        "successful_instances": len(per_host),
        "failed_instances": len(failed),
        "attempted": attempted,
        "successful": [host for host, _count in productive],
        "failed": failed,
        "articles_per_instance": per_host,
        "top_instance": productive[0][0] if productive else "",
        "error_counts": errors,
        "selection_source": "shadow_health" if attempted else "none",
        "health_snapshot": snapshot,
    }



# Son cekisten kalan nitter ozeti: `_default_fetch_articles()` geriye donuk
# uyumluluk icin 2'li tuple dondurdugu icin ozet burada tasinir. Her cekisten
# once temizlenir; yalnizca ayni surecteki son cekis icin gecerlidir.
_LAST_NITTER_REPORT: dict[str, Any] = {}


def _default_fetch_articles_with_stats() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Ham feed haberlerini cekir; (makaleler, source_health, nitter_ozeti) dondurur.

    Yayin odaki filtreler BURADA UYGULANMAZ (ham veri toplanir). Normal Nitter
    saglik kaydi (data/nitter_health.json) bu cekisten etkilenmez: cekis boyunca
    yalnizca `_ShadowNitterBackend` (contextvar kancalari) etkindir; modul
    fonksiyonlari hicbir zaman degistirilmez.
    """
    import agents.agent_fetcher as agent_fetcher

    backend = _ShadowNitterBackend()
    with backend:
        articles, source_health = agent_fetcher.fetch_all_feeds()
        payload = articles or [], source_health or {}
        return payload[0], payload[1], _shadow_nitter_report(backend.stats, payload[0])


def _default_fetch_articles() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Geriye donuk uyumlu sarmalayici: (makaleler, source_health) dondurur.

    Nitter ozeti `_LAST_NITTER_REPORT` uzerinden `run_shadow_collect`'a tasinir;
    boylece bu fonksiyonu sahteleyen cagiranlar da eskisi gibi calisir.
    """
    articles, source_health, nitter_report = _default_fetch_articles_with_stats()
    _LAST_NITTER_REPORT.clear()
    if nitter_report:
        _LAST_NITTER_REPORT.update(nitter_report)
    return articles, source_health


def _normalize_provider_result(result: Any) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Provider sonucunu (makaleler, source_health, nitter_ozeti) ucluye cevirir.

    Geriye donuk uyumluluk: yalnizca liste donen provider'lar kabul edilir
    (source_health o zaman bos, nitter ozeti provider'in saglik kaydindan
    turetilemez -> sifir sayilir).
    """
    if isinstance(result, tuple):
        articles = result[0] if len(result) >= 1 else []
        health = result[1] if len(result) >= 2 and isinstance(result[1], dict) else {}
        nitter = result[2] if len(result) >= 3 and isinstance(result[2], dict) else {}
        return list(articles or []), dict(health or {}), dict(nitter or {})
    return list(result or []), {}, {}


def _provider_nitter_report(articles: list[dict[str, Any]],
                            source_health: dict[str, Any]) -> dict[str, Any]:
    """Provider nitter ozeti vermediyse makale/kaynak sagligindan ozet turetir.

    Boylece eski imzali provider'lar da raporlanabilir; hic nitter verisi yoksa
    alanlar sifir kalir (geriye donuk uyumlu).
    """
    instances: list[str] = []
    per_host: dict[str, int] = {}
    for article in articles or []:
        if not isinstance(article, dict):
            continue
        host = str(article.get("source_instance") or "").strip().lower()
        if not host:
            continue
        if host not in instances:
            instances.append(host)
        per_host[host] = per_host.get(host, 0) + 1
    for info in (source_health or {}).values():
        if not isinstance(info, dict):
            continue
        host = str(info.get("instance") or "").strip().lower()
        if host and host not in instances:
            instances.append(host)
    if not instances:
        return {}
    return {
        "attempted_instances": len(instances),
        "successful_instances": len(per_host),
        "failed_instances": 0,
        "attempted": instances,
        "successful": sorted(per_host, key=lambda h: (-per_host[h], h)),
        "failed": [],
        "articles_per_instance": per_host,
        "top_instance": max(per_host, key=per_host.get) if per_host else "",
        "error_counts": {},
        "selection_source": "provider",
        "health_snapshot": shadow_nitter_health.snapshot_for_report(),
    }



def _source_health_stats(source_health: dict[str, Any]) -> dict[str, int]:
    """Kaynak bazli sonuclari sayisal ozete cevirir."""
    stats = {"ok": 0, "error": 0, "no_entries": 0, "disabled": 0, "other": 0, "total": 0}
    for info in (source_health or {}).values():
        stats["total"] += 1
        status = ""
        if isinstance(info, dict):
            status = str(info.get("status") or "").strip().lower()
        else:
            status = str(info or "").strip().lower()
        if status == "ok":
            stats["ok"] += 1
        elif status == "error":
            stats["error"] += 1
        elif status in ("no_entries", "empty"):
            stats["no_entries"] += 1
        elif status == "disabled":
            stats["disabled"] += 1
        else:
            stats["other"] += 1
    return stats


def _record_run_safe(record: dict[str, Any]) -> None:
    """Olcum kaydini yazar; yazma hatasi golge toplamayi ASLA durdurmaz."""
    try:
        shadow_metrics.record_run(record)
    except Exception as exc:
        log(f"[SHADOW_COLLECT] Olcum kaydi yazilamadi (toplama suruyor): {exc}", "WARNING")


def run_shadow_collect(
    articles_provider: Optional[Callable[[], Any]] = None,
) -> dict[str, Any]:
    started_at = shadow_metrics._utc_now_iso()
    started = time.monotonic()
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    lock_fd = open(LOCK_FILE, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("[SHADOW_COLLECT] data/.calisiyor.lock mesgul, golge toplama atlandi.", "INFO")
            duration = round(time.monotonic() - started, 3)
            _record_run_safe({
                "status": "skipped", "skip_reason": "lock_busy",
                "started_at": started_at, "duration_seconds": duration,
            })
            return {"skipped": True, "reason": "lock_busy", "status": "skipped"}

        log("[SHADOW_COLLECT] Basladi: golge haber toplama.", "INFO")
        provider = articles_provider or _default_fetch_articles
        _LAST_NITTER_REPORT.clear()
        try:
            articles, source_health, nitter_report = _normalize_provider_result(provider())
            if not nitter_report and _LAST_NITTER_REPORT:
                nitter_report = dict(_LAST_NITTER_REPORT)
            stats = news_cache.upsert_articles(articles)
        except ShadowTimeout:
            raise
        except Exception as exc:
            duration = round(time.monotonic() - started, 3)
            log(f"[SHADOW_COLLECT] Hata ({duration:.1f}s): golge toplama basarisiz: {exc}", "ERROR")
            _record_run_safe({
                "status": "error", "error": str(exc)[:300],
                "started_at": started_at, "duration_seconds": duration,
            })
            return {
                "skipped": False, "status": "error", "error": str(exc)[:300],
                "fetched": 0, "added": 0, "skipped_duplicate": 0, "pruned": 0, "total_cached": 0,
            }

        health_stats = _source_health_stats(source_health)
        if not nitter_report:
            nitter_report = _provider_nitter_report(articles, source_health)
        duration = round(time.monotonic() - started, 3)
        log(
            f"[SHADOW_COLLECT] Tamamlandi ({duration:.1f}s): cekilen={len(articles)}, "
            f"eklenen={stats['added']}, dup_atlanan={stats['skipped_duplicate']}, "
            f"budanan={stats['pruned']}, toplam={stats['total_cached']}, "
            f"kaynaklar=ok:{health_stats['ok']} hata:{health_stats['error']} "
            f"bos:{health_stats['no_entries']} devre_disi:{health_stats['disabled']}",
            "INFO",
        )
        if nitter_report:
            log(
                "[SHADOW_COLLECT] Nitter: denenen={} basarili={} hatali={} en_verimli={} secim={}".format(
                    nitter_report.get("attempted_instances", 0),
                    nitter_report.get("successful_instances", 0),
                    nitter_report.get("failed_instances", 0),
                    nitter_report.get("top_instance", "") or "-",
                    nitter_report.get("selection_source", "none"),
                ),
                "INFO",
            )
        record = {
            "status": "ok",
            "started_at": started_at,
            "duration_seconds": duration,
            "fetched": len(articles),
            "added": stats["added"],
            "skipped_duplicate": stats["skipped_duplicate"],
            "pruned": stats["pruned"],
            "total_cached": stats["total_cached"],
            "sources": health_stats,
            "source_health": source_health,
        }
        # Geriye donuk uyumluluk: eski kayitlarda "nitter" blogu yoktur; yeni
        # kayitlarda varsa shadow_metrics.json'a aynen islenir.
        if nitter_report:
            record["nitter"] = nitter_report
        _record_run_safe(record)
        result = {
            "skipped": False, "status": "ok", "fetched": len(articles), **stats,
            "duration_seconds": duration, "sources": health_stats, "source_health": source_health,
        }
        if nitter_report:
            result["nitter"] = nitter_report
        return result
    finally:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fd.close()


# ── GUNLUK DOSYASI (systemd disi elle calistirmada log/otoxtra.log'a da yazar) ──

class _Tee:
    def __init__(self, stream, file_obj):
        self._stream = stream
        self._file = file_obj

    def write(self, data):
        try:
            self._stream.write(data)
        except Exception:
            pass
        try:
            self._file.write(data)
            self._file.flush()
        except Exception:
            pass
        return len(data)

    def flush(self):
        for target in (self._stream, self._file):
            try:
                target.flush()
            except Exception:
                pass

    def isatty(self):
        return False


def _setup_file_logging() -> None:
    """stdout/stderr'i hem ekrana hem logs/otoxtra.log'a yazar (5 MB asarsa dondurur).

    Kurulum basarisiz olursa hata SESSIZCE YUTULMAZ: stderr'e acikca yazilir ve
    golge toplama dosya loglamasi olmadan normal akisla surer.
    """
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > _LOG_MAX_BYTES:
            backup = _LOG_PATH.with_suffix(".log.1")
            if backup.exists():
                backup.unlink()
            _LOG_PATH.rename(backup)
        handle = open(_LOG_PATH, "a", encoding="utf-8")
        sys.stdout = _Tee(sys.__stdout__, handle)
        sys.stderr = _Tee(sys.__stderr__, handle)
    except Exception as exc:
        print(
            f"[SHADOW_COLLECT] Dosya loglamasi kurulamadi (toplama suruyor): {exc}",
            file=sys.stderr,
        )


def _kontrol_raporu(sonuc: dict) -> tuple:
    """run_shadow_collect sonucunu kaynak bazlı okunur rapora çevirir.

    Dönüş: (SONUC etiketi, Telegram'a gönderilecek gövde).
    """
    if sonuc.get("skipped"):
        return "KONTROL_MESGUL", (
            "Kaynak denemesi yapılmadı: ortak kilit meşgul "
            "(yayın/güncelleme/yedek sürüyor)."
        )
    if sonuc.get("status") == "error":
        return "KONTROL_HATA", ("Toplama hatası: " + str(sonuc.get("error", "")))[:400]

    kaynaklar = sonuc.get("source_health") or {}
    stats = sonuc.get("sources") or _source_health_stats(kaynaklar)
    satirlar = [
        f"Kaynaklar: toplam {stats['total']} \u2014 başarılı {stats['ok']}, "
        f"hatalı {stats['error']}, boş {stats['no_entries']}, "
        f"devre dışı {stats['disabled']}",
        f"Çekilen haber: {sonuc.get('fetched', 0)} "
        f"(yeni {sonuc.get('added', 0)}, mükerrer {sonuc.get('skipped_duplicate', 0)})",
    ]
    if kaynaklar:
        satirlar.append("Kaynak detayı:")
        for ad in sorted(kaynaklar):
            bilgi = kaynaklar[ad]
            if not isinstance(bilgi, dict):
                bilgi = {"status": str(bilgi)}
            durum = str(bilgi.get("status", "?"))
            adet = bilgi.get("count", 0)
            ayrinti = str(bilgi.get("detail", "") or "")
            if bilgi.get("instance"):
                ayrinti = (ayrinti + " " + str(bilgi["instance"])).strip()
            ek_s = f" \u2014 {ayrinti}" if ayrinti else ""
            satirlar.append(f"- {ad}: {durum} ({adet} haber){ek_s}")
    return "KONTROL_TAMAM", "\n".join(satirlar)


def _kontrol_alanlari() -> list:
    """/kontrol icin 2-5 numarali alanlari calistirir; her alanin kendi sonuc
    satirlari doner. Alanlar bagimsizdir: biri cokerse digerleri etkilenmez;
    coken alan kendi icinde hata satiriyla raporlanir."""
    from core import kontrol_probes

    plan = (
        ("2/5 \u0130\u00e7erik \u00fcretimi", kontrol_probes.alan_icerik_uretimi),
        ("3/5 G\u00f6rsel \u00fcretimi (yaln\u0131z yerel)", kontrol_probes.alan_gorsel_uretimi),
        ("4/5 Instagram (salt okunur)", kontrol_probes.alan_instagram),
        ("5/5 Yay\u0131n \u00f6nko\u015fullar\u0131", kontrol_probes.alan_yayin_onkosullari),
    )
    alanlar = []
    for baslik, fonk in plan:
        try:
            satirlar = list(fonk())
        except Exception as exc:
            satirlar = ["\u2716 Kontrol \u00e7al\u0131\u015ft\u0131r\u0131lamad\u0131 ({})".format(type(exc).__name__)]
        alanlar.append((baslik, satirlar))
    return alanlar


def kontrol_denetimi() -> int:
    """Telegram /kontrol icin 5 alanli denetim: her alanin SONUCU AYRI AYRI raporlanir.

    1/5 Haber kaynaklari: golge toplama altyapisiyla gercek feed cekimi (ayni
       kilit disiplini ve yan etki siniri: yalnizca news_cache.json +
       data/shadow_metrics.json).
    2-5: core.kontrol_probes alanlari (kucuk AI cagrisi, YALNIZ YEREL gorsel
       uretimi, Instagram SALT OKUNUR GET, yerel yayin onkosul denetimi).
    Yayin yapilmaz; kuyruk, posted_news.json ve yayin durumu DEGISMEZ.
    Yayinla dogrulanamayan kosullar asla basarili gosterilmez; daima
    "gercek yayinla dogrulanmadi" etiketiyle raporlanir.
    Zaman asimi: KONTROL_ZAMAN_ASIMI saniye (varsayilan 540).
    """
    try:
        from core.env_loader import load_env
        load_env()  # .env + config/runtime.env; tekrar cagirma zararsizdir
    except Exception:
        pass
    try:
        zaman = float(os.environ.get("KONTROL_ZAMAN_ASIMI", "540"))
    except ValueError:
        zaman = 540.0
    import io
    signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(max(1, int(zaman)))
    # Tek bogaz noktasi: surec ici TUM log/cikti tamponlanir; sonunda sirlardan
    # arindirilarak yazilir. Boylece anahtar/token degerleri log satirlarina
    # bile gecemez (Telegram mesaji ve loglar bu ciktidan turetilir).
    gercek_cikti, gercek_hata = sys.stdout, sys.stderr
    tampon = io.StringIO()
    sys.stdout = sys.stderr = tampon
    try:
        sonuc = run_shadow_collect()
        etiket, govde1 = _kontrol_raporu(sonuc)
        if etiket == "KONTROL_MESGUL":
            govde = govde1
        else:
            parcalar = ["1/5 Haber kaynaklar\u0131 (ger\u00e7ek \u00e7ekim)", govde1]
            for baslik, satirlar in _kontrol_alanlari():
                parcalar.append(baslik)
                parcalar.extend(satirlar)
            govde = "\n".join(parcalar)
        kod = 1 if etiket == "KONTROL_HATA" else 0
    except ShadowTimeout:
        etiket = "KONTROL_ZAMAN_ASIMI"
        govde = f"Deneme {zaman:.0f} saniyeyi a\u015ft\u0131; rapor tamamlanamad\u0131."
        kod = 124
    except Exception as exc:
        etiket = "KONTROL_HATA"
        govde = f"Beklenmeyen hata: {type(exc).__name__}: {exc}"[:400]
        kod = 1
    finally:
        signal.alarm(0)
        sys.stdout, sys.stderr = gercek_cikti, gercek_hata
    from core.kontrol_probes import sirlari_maskele
    print(sirlari_maskele(tampon.getvalue()), end="")
    print(sirlari_maskele(govde))
    print(f"SONUC: {etiket}")
    return kod


def _rapor_yaz(son: int) -> int:
    """Olcum kayitlarini (salt okunur) yazdirir; dosya sistemine HIC dokunmaz.

    --rapor modu bozuk olcum dosyasini tasinmaz/adlandirmaz/duzeltmez; yalnizca
    acik bir uyari gosterir ve hata koduyla doner. Bozuk dosya kurtarma
    (karantina) yalnizca normal toplama sirasinda yapilir.
    """
    bozuk_hata: Optional[Exception] = None
    if os.path.exists(shadow_metrics.METRICS_FILE):
        try:
            with open(shadow_metrics.METRICS_FILE, "r", encoding="utf-8") as f:
                json.load(f)
        except Exception as exc:
            bozuk_hata = exc
    metrics = shadow_metrics.load_metrics(karantina=False)
    totals = metrics.get("totals", {})
    print("GOLGE TOPLAMA OLCUM RAPORU")
    print(f"  calisma: ok={totals.get('runs_ok', 0)} atlanan={totals.get('runs_skipped', 0)} "
          f"hatali={totals.get('runs_error', 0)} (kilit_dolu_atlanan={totals.get('skipped_lock_busy', 0)})")
    print(f"  toplam: cekilen={totals.get('fetched_total', 0)} eklenen={totals.get('added_total', 0)} "
          f"mukerrer_atlanan={totals.get('skipped_duplicate_total', 0)} budanan={totals.get('pruned_total', 0)}")
    runs = metrics.get("runs", [])[: max(0, son)]
    if not runs:
        print("  kayit yok")
    else:
        print(f"  son {len(runs)} calisma:")
        for rec in runs:
            sources = rec.get("sources") or {}
            print(
                f"    {rec.get('started_at', '?')} [{rec.get('status', '?')}] "
                f"cekilen={rec.get('fetched', 0)} eklenen={rec.get('added', 0)} "
                f"mukerrer={rec.get('skipped_duplicate', 0)} budanan={rec.get('pruned', 0)} "
                f"toplam={rec.get('total_cached', 0)} sure={rec.get('duration_seconds', 0)}s "
                f"kaynak=ok:{sources.get('ok', 0)} hata:{sources.get('error', 0)} "
                f"bos:{sources.get('no_entries', 0)} devre_disi:{sources.get('disabled', 0)}"
            )
        son_kayit = metrics["runs"][0]
        kaynak_saglik = son_kayit.get("source_health") or {}
        if kaynak_saglik:
            print("  son calisma kaynak sagligi:")
            for ad, bilgi in kaynak_saglik.items():
                bilgi = bilgi if isinstance(bilgi, dict) else {"status": str(bilgi)}
                print(f"    {ad}: durum={bilgi.get('status', '?')} adet={bilgi.get('count', 0)} "
                      f"ayrinti={bilgi.get('detail', '')}")
        nitter = son_kayit.get("nitter") if isinstance(son_kayit.get("nitter"), dict) else None
        if nitter:
            print(
                "  son calisma nitter (golge onceligi): "
                f"denenen={nitter.get('attempted_instances', 0)} "
                f"basarili={nitter.get('successful_instances', 0)} "
                f"hatali={nitter.get('failed_instances', 0)} "
                f"en_verimli={nitter.get('top_instance', '') or '-'} "
                f"secim={nitter.get('selection_source', '') or '-'}"
            )
            hatalar = nitter.get("error_counts") or {}
            if hatalar:
                print("    hata turleri: " + ", ".join(f"{k}={v}" for k, v in sorted(hatalar.items())))
            haberler = nitter.get("articles_per_instance") or {}
            if haberler:
                print("    instance basina haber: " + ", ".join(f"{k}={v}" for k, v in haberler.items()))
    if bozuk_hata is not None:
        print(
            f"UYARI: Olcum dosyasi BOZUK/okunamiyor ({bozuk_hata}). Rapor modu dosyaya "
            "dokunmaz; bozuk dosya yerinde birakildi. Normal toplamada bozuk dosya "
            "karantinaya alinir.",
            file=sys.stderr,
        )
        return 1
    return 0


def _on_alarm(_signum, _frame):
    raise ShadowTimeout("timeout")


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="otoXtra golge haber toplayici")
    parser.add_argument("--rapor", action="store_true", help="Olcum kayitlarini yazdir; toplama yapma")
    parser.add_argument("--kontrol", action="store_true",
                        help="Kaynak denemesi: gercek feed cek, kaynak bazli raporla; yayin yapma")
    parser.add_argument("--son", type=int, default=10, help="--rapor ile son N calismayi goster")
    args = parser.parse_args(argv)

    from core.env_loader import load_env
    load_env()

    if args.kontrol:
        return kontrol_denetimi()

    if args.rapor:
        return _rapor_yaz(args.son)

    _setup_file_logging()

    try:
        timeout_min = float(os.environ.get("SHADOW_COLLECT_TIMEOUT_MINUTES", _DEFAULT_TIMEOUT_MINUTES))
    except ValueError:
        timeout_min = _DEFAULT_TIMEOUT_MINUTES
    signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(max(1, int(timeout_min * 60)))

    try:
        result = run_shadow_collect()
        return 0 if result.get("status") in ("ok", "skipped") else 1
    except ShadowTimeout:
        log(f"[SHADOW_COLLECT] Calisma {timeout_min} dakikayi asti, durduruldu.", "ERROR")
        _record_run_safe({
            "status": "error", "error": f"timeout_{timeout_min}dk",
            "started_at": shadow_metrics._utc_now_iso(), "duration_seconds": round(timeout_min * 60, 1),
        })
        return 124
    except Exception as exc:
        log(f"[SHADOW_COLLECT] Beklenmeyen hata: {exc}", "ERROR")
        return 1
    finally:
        signal.alarm(0)


if __name__ == "__main__":
    sys.exit(main())
