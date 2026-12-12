"""
core/shadow_metrics.py - Golge Toplama Olcum Kayitlari (Sinirli Buyuyen JSON)

Kurallar:
  - Yalnizca data/shadow_metrics.json'a yazar (atomik + fsync, news_cache ile ayni yontem).
  - Oku-degisir-yaz bolumu KENDI kilidiyle (METRICS_FILE + ".lock", flock LOCK_EX)
    korunur. Bu kilit toplamada kullanilan data/.calisiyor.lock'tan AYRIDIR:
    kilit dolu (lock_busy) atlamalarinda da olcum yazilabilmelidir. Eszamanli
    yazan iki surecte hicbir kayit/sayac kaybolmaz.
  - `runs` listesi en fazla MAX_RUNS kayit tutar; eski kayitlar budanir (sinirli buyume).
  - `totals` bolumu yalnizca sayac tutar; buyuklugu zamanla degismez.
  - Bozuk dosya benzersiz/tarihli .corrupt.<ts> adiyla saklanip temiz baslanir
    (news_cache.json ile ayni davranis); yalnizca normal toplamada yapilir.
    load_metrics(karantina=False) (rapor modu) HICBIR dosyaya dokunmaz.
  - Bu modul tek basina ag/durum dosyasi kullanmaz; golge toplayicinin olcum
    verisi disindaki hicbir kalici veriye dokunmaz.
"""

from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

from core.logger import log
from core.news_cache import _atomic_write_json

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BASE_DIR, "data")

METRICS_FILE = os.path.join(_DATA_DIR, "shadow_metrics.json")

# `runs` kayitlarinin ust siniri: 200 calisma ~ 1-2 haftalik golge verisi demektir;
# daha eskisi toplu sayaclarda (totals) zaten ozetlenmistir.
MAX_RUNS = 200

_KNOWN_STATUSES = ("ok", "skipped", "error")
_TOTAL_KEYS = (
    "runs_ok",
    "runs_skipped",
    "runs_error",
    "skipped_lock_busy",
    "fetched_total",
    "added_total",
    "skipped_duplicate_total",
    "pruned_total",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def _parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _empty_metrics() -> dict[str, Any]:
    totals = {key: 0 for key in _TOTAL_KEYS}
    return {
        "version": 1,
        "updated_at": _utc_now_iso(),
        "totals": totals,
        "runs": [],
    }


def _normalize(data: Any) -> dict[str, Any]:
    """Eksik/bozuk alanlari tolere eden sekle getirir (eski surum uyumlulugu)."""
    clean = _empty_metrics()
    if not isinstance(data, dict):
        return clean
    totals = data.get("totals")
    if isinstance(totals, dict):
        for key in _TOTAL_KEYS:
            try:
                clean["totals"][key] = max(0, int(totals.get(key, 0)))
            except (TypeError, ValueError):
                clean["totals"][key] = 0
    runs = data.get("runs")
    if isinstance(runs, list):
        # Dosya sirasi: en yeni basta. En yeni MAX_RUNS kayit korunur.
        clean["runs"] = [r for r in runs if isinstance(r, dict)][:MAX_RUNS]
    if isinstance(data.get("updated_at"), str):
        clean["updated_at"] = data["updated_at"]
    return clean


def load_metrics(karantina: bool = True) -> dict[str, Any]:
    """Olcum dosyasini okur.

    karantina=True (normal toplama): bozuk dosya .corrupt.<ts> adiyla saklanir ve
        temiz baslanir (mevcut kurtarma davranisi korunur).
    karantina=False (--rapor modu): hicbir dosyaya dokunulmaz; bozuk dosya yerinde
        kalir, bos ozet doner. Uyarimayi cagiran yapar (bkz. shadow_collector._rapor_yaz).
    """
    if not os.path.exists(METRICS_FILE):
        return _empty_metrics()
    try:
        with open(METRICS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return _normalize(data)
    except Exception as exc:
        if not karantina:
            return _empty_metrics()
        ts = _utc_now().strftime("%Y%m%d-%H%M%S-%f")
        corrupt_path = f"{METRICS_FILE}.corrupt.{ts}"
        try:
            os.replace(METRICS_FILE, corrupt_path)
            log(f"[SHADOW_METRICS] Bozuk olcum dosyasi kurtarildi -> {corrupt_path} ({exc})", "WARNING")
        except OSError as move_exc:
            log(f"[SHADOW_METRICS] Bozuk olcum dosyasi tasinamadi: {move_exc}", "ERROR")
        return _empty_metrics()


def latest_source_health() -> dict[str, Any]:
    """Son kaydedilmiş toplama sağlık raporunu salt-okunur biçimde döndürür."""
    metrics = load_metrics(karantina=False)
    for run in metrics.get("runs", []):
        health = run.get("source_health") if isinstance(run, dict) else None
        if isinstance(health, dict):
            return health
    return {}


def _update_totals(totals: dict[str, int], record: dict[str, Any]) -> None:
    status = str(record.get("status") or "").strip().lower()
    if status == "ok":
        totals["runs_ok"] += 1
        for src, dst in (
            ("fetched", "fetched_total"),
            ("added", "added_total"),
            ("skipped_duplicate", "skipped_duplicate_total"),
            ("pruned", "pruned_total"),
        ):
            try:
                totals[dst] += max(0, int(record.get(src, 0)))
            except (TypeError, ValueError):
                pass
    elif status == "skipped":
        totals["runs_skipped"] += 1
        if str(record.get("skip_reason") or "").strip().lower() == "lock_busy":
            totals["skipped_lock_busy"] += 1
    elif status == "error":
        totals["runs_error"] += 1


def _metrics_lock_path() -> str:
    """Olcum yazma kilidinin yolu: METRICS_FILE ile ayni yerde yardimci dosya.

    Toplamada kullanilan data/.calisiyor.lock'tan AYRIDIR (lock_busy atlamalarinda
    da olcum yazilabilmeli). METRICS_FILE ile birlikte yonlenir; boylece testlerde
    gecici dizine isaret ettiginde kilit de orada olusur.
    """
    return f"{METRICS_FILE}.lock"


def record_run(record: dict[str, Any]) -> dict[str, Any]:
    """Tek bir golge calisma kaydini ekler; sinirli dosyaya atomik yazar.

    Oku-degisir-yaz bolumu kendi kilidi (_metrics_lock_path(), flock LOCK_EX) ile
    korunur: eszamanli yazan iki surecte hicbir kayit veya sayac kaybolmaz.
    """
    os.makedirs(os.path.dirname(METRICS_FILE) or ".", exist_ok=True)
    with open(_metrics_lock_path(), "a") as lock_fd:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        try:
            metrics = load_metrics()
            entry = dict(record) if isinstance(record, dict) else {}
            entry.setdefault("recorded_at", _utc_now_iso())
            status = str(entry.get("status") or "").strip().lower()
            if status not in _KNOWN_STATUSES:
                entry["status"] = "error"
            metrics["runs"].insert(0, entry)
            if len(metrics["runs"]) > MAX_RUNS:
                del metrics["runs"][MAX_RUNS:]
            _update_totals(metrics["totals"], entry)
            metrics["updated_at"] = _utc_now_iso()
            _atomic_write_json(METRICS_FILE, metrics)
            return metrics
        finally:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
