"""
core/shadow_nitter_health.py - Gölge Toplayıcı İçin BAĞIMSIZ Nitter Sağlık Kaydı

Kurallar:
  - Yalnızca data/shadow_nitter_health.json dosyasına yazar. Normal sistemin
    data/nitter_health.json dosyasına (ve agents/fetcher_utils.py içindeki
    sağlık önbelleğine) HİÇ dokunmaz; okumaz da.
  - Kayıt yazma/okuma hatası gölge toplamayı ASLA durdurmaz: tüm disk
    işlemleri best-effort'tur, hata log'lanır ve boş durumla devam edilir.
  - Bozuk JSON / eksik alan / eski şema güvenli şekilde tolere edilir:
    bozuk dosya .corrupt.<ts> adıyla saklanır, eksik alanlar varsayılanla
    doldurulur, bilinmeyen alanlar korunur.
  - Bu modül yalnızca gölge toplayıcı tarafından kullanılır (core.shadow_collector).
    Normal yayın akışı bu modülü import etmez.

Kullanım:
    from core import shadow_nitter_health as snh
    plan = snh.plan_hosts(hosts)              # öncelik sırası + deneme planı
    snh.record_result(host, success=True, ...)  # sonucu kaydet (diske yaz)
"""

from __future__ import annotations

import contextvars
import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Optional

from core.logger import log

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BASE_DIR, "data")

# Normal sistemin nitter_health.json'undan AYRI, kendi dosyası.
SHADOW_HEALTH_FILE = os.path.join(_DATA_DIR, "shadow_nitter_health.json")

SCHEMA_VERSION = 1

# Durumlar:
#   healthy   -> son denemeler başarılı (veya hiç hata yok)
#   degraded  -> üst üste başarısız ama kalıcı olarak dışlanmaz, sona atılır
#   cooldown  -> geçici bekletme (429 / zaman aşımı / 5xx ...); süre bitince denenir
# Kalıcı "devre dışı" durumu YOKTUR: hiçbir instance silinmez, sürekli hata
# veren de uzun bekletmeyle yeniden denenir.
STATE_HEALTHY = "healthy"
STATE_DEGRADED = "degraded"
STATE_COOLDOWN = "cooldown"

# Hata sınıfları (normal sistemdeki reason adlarıyla uyumlu tutuldu; böylece
# iki sistemin log'ları yan yana okunabilir).
CLASS_SUCCESS = "success"
CLASS_HTTP_403 = "http_403"
CLASS_HTTP_404 = "http_404"
CLASS_HTTP_429 = "http_429"
CLASS_HTTP_OTHER = "http_other"          #http_5xx vb. (sunucu tarafı)
CLASS_CONNECTION = "connection_error"
CLASS_DNS = "dns_error"
CLASS_SSL = "ssl_error"
CLASS_TIMEOUT = "timeout"
CLASS_BOT_CHALLENGE = "bot_challenge"
CLASS_RATE_LIMITED = "rate_limited"      # HTTP 200 ama "rate limit" gövdesi
CLASS_RSS_DISABLED = "rss_disabled"
CLASS_EMPTY = "empty_feed"               # boş yanıt / içerik ayrıştırma hatası
CLASS_UNKNOWN = "unknown_error"

# Geçici (kalıcı sayılmayan) hata sınıfları: kısa bekletme, ardından yeniden dene.
_TRANSIENT_CLASSES = frozenset({
    CLASS_HTTP_429,
    CLASS_RATE_LIMITED,
    CLASS_TIMEOUT,
    CLASS_CONNECTION,
    CLASS_DNS,
    CLASS_SSL,
    CLASS_HTTP_OTHER,
})

# Tüm hata sınıfları (raporlarda "hangi hata türü kaç kez" için).
ALL_ERROR_CLASSES = (
    CLASS_HTTP_403, CLASS_HTTP_404, CLASS_HTTP_429, CLASS_HTTP_OTHER,
    CLASS_CONNECTION, CLASS_DNS, CLASS_SSL, CLASS_TIMEOUT,
    CLASS_BOT_CHALLENGE, CLASS_RATE_LIMITED, CLASS_RSS_DISABLED,
    CLASS_EMPTY, CLASS_UNKNOWN,
)

# ── Bekletme (cooldown) süreleri — dakika ────────────────────────────────────
# Her hata aynı ağırlıkta değil: 429/zaman aşımı KISA bekletme (geçici),
# 403/bot doğrulama ORTA, 404/RSS kapalı/bilinmeyen DAHA UZUN ama yine de
# sonlu (instance asla kalıcı olarak silinmez/devre dışı bırakılmaz).
_COOLDOWN_MINUTES = {
    CLASS_HTTP_429: 20,
    CLASS_RATE_LIMITED: 20,
    CLASS_TIMEOUT: 10,
    CLASS_CONNECTION: 10,
    CLASS_DNS: 15,
    CLASS_SSL: 30,
    CLASS_HTTP_OTHER: 15,
    CLASS_HTTP_403: 60,
    CLASS_BOT_CHALLENGE: 60,
    CLASS_HTTP_404: 360,
    CLASS_RSS_DISABLED: 360,
    CLASS_EMPTY: 60,
    CLASS_UNKNOWN: 30,
}
_COOLDOWN_MAX_MINUTES = 720          # üst sınır: tekrar eden hatada bile
_COOLDOWN_MIN_SECONDS = 0.0

# Başarılı istekten sonra instance "yeni" sayılabilecek kadar taze mi (gün).
_FRESH_DAYS = 3.0
# Başarı oranı bu değerin altındaysa "başarılı" olsa bile öne alınmaz.
_MIN_GOOD_SUCCESS_RATE = 0.5

_HEALTH_CACHE: Optional[dict] = None

# Bağlama (context) özel hedef dosya: normalde None -> SHADOW_HEALTH_FILE.
# Testler ve izole çalışmalar bu kancayla gerçek data/ dosyasına dokunmadan
# kendi geçici dosyasını kullanabilir (thread'ler arasında sızmaz).
_HEALTH_FILE_OVERRIDE: contextvars.ContextVar = contextvars.ContextVar(
    "otoxtra_shadow_nitter_health_file", default=None
)
# Bağlama özel bellek önbelleği (normalde None -> modül düzeyi _HEALTH_CACHE).
_HEALTH_CACHE_OVERRIDE: contextvars.ContextVar = contextvars.ContextVar(
    "otoxtra_shadow_nitter_health_cache", default=None
)


def health_file_path() -> str:
    """Bu bağlamda kullanılacak sağlık dosyası yolu (override varsa o)."""
    return _HEALTH_FILE_OVERRIDE.get() or SHADOW_HEALTH_FILE


def use_health_file(path: Optional[str]):
    """Bu BAĞLAM için sağlık dosyasını değiştirir; geri almak için token döndürür.

    Normal akış bu fonksiyonu çağırmaz. Geri yükleme:
        token = use_health_file(tmp); ... ; reset_health_file(token)
    """
    token = _HEALTH_FILE_OVERRIDE.set(path or None)
    # Bağlam değişti: bağlama özel bellek temiz başlar (yanlış dosyanın
    # önbelleği kullanılmaz).
    cache_token = _HEALTH_CACHE_OVERRIDE.set(None)
    return {"file": token, "cache": cache_token}


def reset_health_file(tokens: Optional[dict]) -> None:
    """`use_health_file` ile ayrılan token'ları güvenli şekilde geri yükler."""
    if not isinstance(tokens, dict):
        return
    try:
        cache_token = tokens.get("cache")
        if cache_token is not None:
            _HEALTH_CACHE_OVERRIDE.reset(cache_token)
    except Exception:
        pass
    try:
        file_token = tokens.get("file")
        if file_token is not None:
            _HEALTH_FILE_OVERRIDE.reset(file_token)
    except Exception:
        pass


# ── Yardımcılar ──────────────────────────────────────────────────────────────

def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat(timespec="seconds")


def _now_ts() -> float:
    return time.time()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_host(raw: Any) -> str:
    """'https://Nitter.X.com/' -> 'nitter.x.com' (fetcher_utils ile aynı kural)."""
    host = str(raw or "").strip().lower()
    if not host:
        return ""
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0]
    if not host or "." not in host:
        return ""
    return host


def _persist_enabled() -> bool:
    """Kayıt devre dışı mı? (test/dry-run: PERSIST_STATE=false; açık kapatma: SHADOW_NITTER_HEALTH_STATE=false)"""
    if os.environ.get("PERSIST_STATE", "true").strip().lower() in {"false", "0", "no", "off"}:
        return False
    if os.environ.get("SHADOW_NITTER_HEALTH_STATE", "true").strip().lower() in {"false", "0", "no", "off"}:
        return False
    return True


def _empty_entry() -> dict:
    return {
        "successes": 0,
        "failures": 0,
        "consecutive_failures": 0,
        "last_success_at": "",
        "last_failure_at": "",
        "last_error_class": "",
        "last_status_code": None,
        "last_article_count": 0,
        "last_fetch_at": "",
        "error_classes": {},
        "state": STATE_HEALTHY,
        "cooldown_until": 0.0,
        "cooldown_reason": "",
        "last_change": "",
    }


def _empty_health() -> dict:
    return {"version": SCHEMA_VERSION, "updated_at": "", "instances": {}}


def _normalize_entry(raw: Any) -> Optional[dict]:
    """Eksik/bozuk alanlı bir kaydı güvenli şekle getirir (eski şema toleransı).

    Sözlük olmayan (bozuk) kayıtlar None döner ve yüklerken atlanır.
    """
    if not isinstance(raw, dict):
        return None
    entry = _empty_entry()
    entry["successes"] = max(0, _safe_int(raw.get("successes"), 0))
    entry["failures"] = max(0, _safe_int(raw.get("failures"), 0))
    entry["consecutive_failures"] = max(0, _safe_int(raw.get("consecutive_failures"), 0))
    entry["last_success_at"] = str(raw.get("last_success_at") or "")
    entry["last_failure_at"] = str(raw.get("last_failure_at") or "")
    entry["last_error_class"] = str(raw.get("last_error_class") or "")
    status_code = raw.get("last_status_code")
    entry["last_status_code"] = _safe_int(status_code) if status_code not in (None, "") else None
    entry["last_article_count"] = max(0, _safe_int(raw.get("last_article_count"), 0))
    entry["last_fetch_at"] = str(raw.get("last_fetch_at") or "")
    classes = raw.get("error_classes")
    if isinstance(classes, dict):
        entry["error_classes"] = {
            str(k): max(0, _safe_int(v, 0)) for k, v in classes.items() if str(k)
        }
    state = str(raw.get("state") or STATE_HEALTHY).strip().lower()
    entry["state"] = state if state in (STATE_HEALTHY, STATE_DEGRADED, STATE_COOLDOWN) else STATE_HEALTHY
    entry["cooldown_until"] = max(0.0, _safe_float(raw.get("cooldown_until"), 0.0))
    entry["cooldown_reason"] = str(raw.get("cooldown_reason") or "")
    entry["last_change"] = str(raw.get("last_change") or "")
    return entry


def _normalize(data: Any) -> dict:
    clean = _empty_health()
    if not isinstance(data, dict):
        return clean
    instances = data.get("instances")
    if isinstance(instances, dict):
        for host, raw_entry in instances.items():
            normalized_host = _normalize_host(host)
            if not normalized_host and str(host or "").strip():
                normalized_host = str(host).strip().lower()
            if not normalized_host:
                continue
            entry = _normalize_entry(raw_entry)
            if entry is None:
                continue
            clean["instances"][normalized_host] = entry
    if isinstance(data.get("updated_at"), str):
        clean["updated_at"] = data["updated_at"]
    return clean


# ── Disk ─────────────────────────────────────────────────────────────────────

def load_health(karantina: bool = True) -> dict:
    """Sağlık kaydını yükler (önce bellek, sonra disk).

    Bozuk dosya karantina=True ise .corrupt.<ts> adıyla saklanır ve temiz
    başlanır (shadow_metrics ile aynı davranış). Hiçbir hata yukarı fırlatılmaz.
    Bağlama özel dosya ayarlandıysa (use_health_file) yalnızca o kullanılır ve
    önbellek de o bağlama özeldir.
    """
    global _HEALTH_CACHE
    # Dosya override'i (izole test/calisma) aktifse onbellek DAIMA baglama ozel
    # tutulur; modul duzeyi onbellek (normal akisin dosyasi) kirlenmez.
    scoped = (_HEALTH_FILE_OVERRIDE.get() is not None) or (_HEALTH_CACHE_OVERRIDE.get() is not None)
    scoped_cache = _HEALTH_CACHE_OVERRIDE.get()
    cache = scoped_cache if isinstance(scoped_cache, dict) else (None if scoped else _HEALTH_CACHE)
    if isinstance(cache, dict):
        return cache
    path = health_file_path()
    data = _empty_health()
    if not os.path.exists(path):
        if scoped:
            _HEALTH_CACHE_OVERRIDE.set(data)
        else:
            _HEALTH_CACHE = data
        return data
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        data = _normalize(raw)
    except Exception as exc:
        if karantina:
            ts = _utc_now().strftime("%Y%m%d-%H%M%S-%f")
            corrupt_path = f"{path}.corrupt.{ts}"
            try:
                os.replace(path, corrupt_path)
                log(f"[SHADOW_NITTER_HEALTH] Bozuk sağlık dosyası kurtarıldı -> {corrupt_path} ({exc})", "WARNING")
            except OSError as move_exc:
                log(f"[SHADOW_NITTER_HEALTH] Bozuk sağlık dosyası taşınamadı: {move_exc}", "WARNING")
        else:
            log(f"[SHADOW_NITTER_HEALTH] Sağlık dosyası okunamadı ({exc}); boş durumla devam", "WARNING")
        data = _empty_health()
    if scoped:
        _HEALTH_CACHE_OVERRIDE.set(data)
    else:
        _HEALTH_CACHE = data
    return data


def save_health(health: Optional[dict] = None) -> bool:
    """Sağlık kaydını diske atomik yazar. Hata gölge toplamayı durdurmaz -> False."""
    global _HEALTH_CACHE
    scoped_cache = _HEALTH_CACHE_OVERRIDE.get()
    scoped = (_HEALTH_FILE_OVERRIDE.get() is not None) or (scoped_cache is not None)
    payload = health if isinstance(health, dict) else (
        scoped_cache if isinstance(scoped_cache, dict) else (None if scoped else _HEALTH_CACHE))
    if not isinstance(payload, dict):
        return False
    # Diske yazma kapaliysa (PERSIST_STATE=false / test modu) yazma DENENMEZ;
    # cagiran taraf basarili saymaz (testte yanlislikla diske yazilamaz).
    if not _persist_enabled():
        return False
    try:
        from core.news_cache import _atomic_write_json

        data = dict(payload)
        data["version"] = SCHEMA_VERSION
        data["updated_at"] = _utc_now_iso()
        _atomic_write_json(health_file_path(), data)
        return True
    except Exception as exc:  # disk dolu, izin yok, serileştirme hatası ...
        log(f"[SHADOW_NITTER_HEALTH] Sağlık dosyası yazılamadı (toplama sürüyor): {exc}", "WARNING")
        return False


def reset_health(clear_disk: bool = False) -> None:
    """Bellek içi (ve istenirse diskteki) kaydı sıfırlar (testler / elle sıfırlama)."""
    global _HEALTH_CACHE
    path = health_file_path()
    # None -> bir sonraki load_health() diskten (yoksa bos) okur; boylece
    # sifirlama sonrasi dosyadaki gercek durum (varsa) yine gorulur.
    if (_HEALTH_CACHE_OVERRIDE.get() is not None) or (_HEALTH_FILE_OVERRIDE.get() is not None):
        _HEALTH_CACHE_OVERRIDE.set(None)
    _HEALTH_CACHE = None
    if clear_disk:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            pass


def _get_entry(health: dict, host: str) -> dict:
    instances = health.setdefault("instances", {})
    entry = instances.get(host)
    if not isinstance(entry, dict):
        entry = _empty_entry()
        instances[host] = entry
    return entry


# ── Hata sınıflandırma ───────────────────────────────────────────────────────

def classify_status_code(status_code: Optional[int]) -> str:
    """HTTP durum kodunu hata sınıfına çevirir (200/None -> '')."""
    code = _safe_int(status_code, 0)
    if not code or code < 400:
        return ""
    if code == 403:
        return CLASS_HTTP_403
    if code == 404:
        return CLASS_HTTP_404
    if code == 429:
        return CLASS_HTTP_429
    return CLASS_HTTP_OTHER


def _is_dns_text(text: str) -> bool:
    return any(marker in text for marker in (
        "name or service not known", "nodename nor servname", "getaddrinfo failed",
        "name resolution", "temporary failure in name resolution",
    ))


def classify_exception_name(name: str, text: str = "") -> str:
    """İstisna adından (ör. 'readtimeout', 'sslerror') hata sınıfı çıkarır.

    `agent_fetcher`/`fetcher_nitter` genel `except` dalında `reason` olarak
    `type(exc).__name__.lower()` gönderir; bu adlar sınıflandırılmazsa tüm
    geçici ağ hataları 'unknown_error' (30 dk) olur. Burada isim tabanlı
    eşleme yapılır; sıra önemli (timeout, DNS'ten; ssl, connection'dan önce).
    Bilinmeyen adlar için "" döner (çağıran kendi varsayılanına düşer).
    """
    name = str(name or "").strip().lower()
    text = str(text or "").strip().lower()
    if not name:
        return ""
    if "ssl" in name or "certificate" in name:
        return CLASS_SSL
    if "timeout" in name or "timedout" in name:
        return CLASS_TIMEOUT
    if "gaierror" in name or ("dns" in name and "error" in name):
        return CLASS_DNS
    if "proxyerror" in name:
        return CLASS_CONNECTION
    if "disconnect" in name or "connection" in name or "protocolerror" in name:
        return CLASS_DNS if _is_dns_text(text) else CLASS_CONNECTION
    return ""


def classify_exception(exc: BaseException) -> str:
    """requests/urllib istisnasını hata sınıfına çevirir.

    Sıra önemli: requests'in SSL/bağlantı istisnaları ConnectionError alt
    sınıfıdır; ayrıca DNS hatası da ConnectionError'dur. Bu yüzden önce en
    özel türler denenir. İstisna nesnesi yoksa (yalnızca ad metni varsa)
    `classify_exception_name` kullanılır.
    """
    name = type(exc).__name__.lower()
    text = f"{exc}".lower()
    if isinstance(exc, (TimeoutError,)) or "timeout" in name:
        # requests.exceptions.Timeout/ReadTimeout/ConnectTimeout hepsi timeout
        # adını taşır; SSL/bağlantı alt sınıfı olsalar da önce timeout sayılır.
        try:
            import requests

            if isinstance(exc, requests.exceptions.SSLError) and "timeout" not in name:
                return CLASS_SSL
        except Exception:
            pass
        return CLASS_TIMEOUT
    try:
        import requests

        if isinstance(exc, (requests.exceptions.SSLError,)):
            return CLASS_SSL
        if isinstance(exc, (requests.exceptions.Timeout,)):
            return CLASS_TIMEOUT
        if isinstance(exc, (requests.exceptions.ConnectionError,)):
            try:
                import socket

                if isinstance(exc, socket.gaierror):
                    return CLASS_DNS
            except Exception:
                pass
            return CLASS_DNS if _is_dns_text(text) else CLASS_CONNECTION
    except Exception:  # requests yoksa (olmamalı) isim tabanlı eşlemeye düşülür
        pass
    named = classify_exception_name(name, text)
    if named:
        return named
    if _is_dns_text(text):
        return CLASS_DNS
    return CLASS_UNKNOWN


def classify_result(reason: str = "", status_code: Optional[int] = None,
                    error: Optional[BaseException] = None,
                    article_count: int = 0, attempted: bool = True) -> str:
    """Bir denemenin sonucunu tek bir hata sınıfına (veya success) indirger."""
    if not attempted:
        return ""
    code_class = classify_status_code(status_code)
    if code_class and code_class != CLASS_HTTP_OTHER:
        return code_class
    raw = str(reason or "").strip().lower()
    aliases = {
        "bot_challenge": CLASS_BOT_CHALLENGE,
        "rate_limited": CLASS_RATE_LIMITED,
        "rss_disabled": CLASS_RSS_DISABLED,
        "empty_feed": CLASS_EMPTY,
        "timeout": CLASS_TIMEOUT,
        "dns_error": CLASS_DNS,
        "connection_error": CLASS_CONNECTION,
        "ssl_error": CLASS_SSL,
    }
    if raw in aliases:
        return aliases[raw]
    if raw.startswith("http_"):
        code = _safe_int(raw[5:], 0)
        return classify_status_code(code) or CLASS_HTTP_OTHER
    if code_class:
        return code_class
    if error is not None:
        return classify_exception(error)
    if raw in ("ok", "success"):
        return CLASS_SUCCESS
    # Genel `except` dalinda reason=type(exc).__name__.lower() gelir
    # ('readtimeout', 'connectionerror', 'sslerror', 'proxyerror' ...).
    # Bunlar 'unknown_error' (30 dk) yerine gerçek sınıfına/cooldown'una düşmeli.
    if raw:
        named = classify_exception_name(raw)
        if named:
            return named
    if _safe_int(article_count, 0) > 0:
        return CLASS_SUCCESS
    return CLASS_UNKNOWN


def is_transient(error_class: str) -> bool:
    """Bu hata sınıfı geçici mi (kalıcı başarısızlık gibi ele alınmamalı)?"""
    return str(error_class or "").strip().lower() in _TRANSIENT_CLASSES


def cooldown_minutes_for(error_class: str, consecutive_failures: int = 1) -> float:
    """Hata sınıfı + tekrar sayısına göre bekletme süresi (dakika).

    Geçici hatalar kısa bekletilir; tekrar ettikçe süre artar (2x, 4x ...)
    ama üst sınır _COOLDOWN_MAX_MINUTES'tir. Instance hiçbir zaman kalıcı
    olarak devre dışı bırakılmaz.
    """
    base = _COOLDOWN_MINUTES.get(str(error_class or "").strip().lower(), 30)
    repeats = max(1, _safe_int(consecutive_failures, 1))
    factor = 2 ** min(repeats - 1, 5)
    return float(min(_COOLDOWN_MAX_MINUTES, base * factor))


# ── Kayıt ────────────────────────────────────────────────────────────────────

def record_result(host: str, success: bool, reason: str = "",
                  status_code: Optional[int] = None,
                  error: Optional[BaseException] = None,
                  article_count: int = 0,
                  persist: bool = True) -> dict:
    """Bir instance denemesinin sonucunu kaydeder ve kaydı döndürür.

    success=True  -> başarı sayacı, son başarı zamanı, son haber sayısı;
                     bekletme temizlenir, state=healthy.
    success=False -> hata sınıfı sayılır, son hata zamanı/sınıfı/kodu yazılır,
                     bekletme süresi sınıfa göre hesaplanır (state=cooldown).
    Hiçbir hata yukarı fırlatılmaz; kayıt yazılamazsa bile toplama sürer.
    """
    try:
        normalized = _normalize_host(host)
        if not normalized:
            return _empty_entry()
        health = load_health()
        onceki = (health.get("instances") or {}).get(normalized)
        onceki_kopya = json.loads(json.dumps(onceki)) if isinstance(onceki, dict) else None
        entry = _get_entry(health, normalized)
        now_iso = _utc_now_iso()
        now = _now_ts()
        entry["last_fetch_at"] = now_iso
        entry["last_change"] = now_iso

        if success:
            entry["successes"] = _safe_int(entry.get("successes"), 0) + 1
            entry["consecutive_failures"] = 0
            entry["last_success_at"] = now_iso
            entry["last_article_count"] = max(0, _safe_int(article_count, 0))
            entry["state"] = STATE_HEALTHY
            entry["cooldown_until"] = 0.0
            entry["cooldown_reason"] = ""
        else:
            error_class = classify_result(reason=reason, status_code=status_code,
                                          error=error, article_count=0, attempted=True)
            entry["failures"] = _safe_int(entry.get("failures"), 0) + 1
            consecutive = _safe_int(entry.get("consecutive_failures"), 0) + 1
            entry["consecutive_failures"] = consecutive
            entry["last_failure_at"] = now_iso
            entry["last_error_class"] = error_class
            entry["last_status_code"] = _safe_int(status_code) if status_code not in (None, "") else None
            classes = entry.get("error_classes")
            if not isinstance(classes, dict):
                classes = {}
            classes[error_class] = _safe_int(classes.get(error_class), 0) + 1
            entry["error_classes"] = classes
            minutes = cooldown_minutes_for(error_class, consecutive)
            entry["state"] = STATE_COOLDOWN
            entry["cooldown_until"] = now + max(_COOLDOWN_MIN_SECONDS, minutes * 60.0)
            entry["cooldown_reason"] = error_class

        if persist and _persist_enabled():
            # Diske yazma bilincli olarak kapaliysa (PERSIST_STATE=false) kayit
            # yalnizca bu calisma icin bellekte tutulur; yazma DENENDIYSE ve
            # basarisiz olduysa bellek kaydi geri alinir (dosya ile bellek tutarli).
            try:
                saved = save_health(health)
            except Exception as exc:  # save_health de firlatabilir (patlanmis yazici)
                log(f"[SHADOW_NITTER_HEALTH] Kayıt yazılamadı ({normalized}): {exc}", "WARNING")
                saved = False
            if not saved:
                instances = health.setdefault("instances", {})
                if onceki_kopya is None:
                    instances.pop(normalized, None)
                else:
                    instances[normalized] = onceki_kopya
                return _empty_entry()
        return dict(entry)
    except Exception as exc:  # asla toplamayı durdurmaz
        log(f"[SHADOW_NITTER_HEALTH] Sonuç kaydedilemedi ({host}): {exc}", "WARNING")
        return _empty_entry()


def record_skip(host: str) -> None:
    """Instance bu çalışmada denenmedi (bekleme süresi dolmadı) — sayaç tutulmaz."""
    return None


# ── Önceliklendirme ──────────────────────────────────────────────────────────

def success_rate(entry: Optional[dict]) -> float:
    """successes / (successes + failures); veri yoksa 0.0."""
    if not isinstance(entry, dict):
        return 0.0
    ok = max(0, _safe_int(entry.get("successes"), 0))
    fail = max(0, _safe_int(entry.get("failures"), 0))
    total = ok + fail
    if total <= 0:
        return 0.0
    return ok / total


def _age_days(iso_text: str) -> Optional[float]:
    if not iso_text:
        return None
    try:
        dt = datetime.fromisoformat(str(iso_text).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (_utc_now() - dt).total_seconds() / 86400.0)
    except Exception:
        return None


def is_in_cooldown(entry: Optional[dict], now: Optional[float] = None) -> bool:
    if not isinstance(entry, dict):
        return False
    until = _safe_float(entry.get("cooldown_until"), 0.0)
    return until > (now if now is not None else _now_ts())


def host_status(entry: Optional[dict], now: Optional[float] = None) -> str:
    """Anlık durum: cooldown süresi bittiyse recently-failed instance 'degraded' olur."""
    if not isinstance(entry, dict):
        return STATE_HEALTHY
    if is_in_cooldown(entry, now):
        return STATE_COOLDOWN
    if _safe_int(entry.get("consecutive_failures"), 0) > 0:
        return STATE_DEGRADED
    return STATE_HEALTHY


def classify_priority_tier(entry: Optional[dict], now: Optional[float] = None) -> int:
    """Instance'ı 4 kademeden birine yerleştirir (0 = en öncelikli).

    0: yakın zamanda başarılı + iyi başarı oranı  -> öne alınır
    1: geçmişi olmayan/yeni instance               -> kontrollü deneme fırsatı
    2: geçmişte başarılı ama eski/başarı oranı düşük -> sıraya girer
    3: bekletmede değil ama son denemeleri hatalı  -> sona atılır (yine denenir)
    Bekleme süresi dolmamış (cooldown) instance'lar plan dışı bırakılır.
    """
    if not isinstance(entry, dict):
        return 1
    if is_in_cooldown(entry, now):
        return -1
    ok = _safe_int(entry.get("successes"), 0)
    fail = _safe_int(entry.get("failures"), 0)
    if ok + fail <= 0:
        return 1
    if _safe_int(entry.get("consecutive_failures"), 0) > 0:
        return 3
    rate = success_rate(entry)
    age = _age_days(str(entry.get("last_success_at") or ""))
    if ok > 0 and rate >= _MIN_GOOD_SUCCESS_RATE and (age is None or age <= _FRESH_DAYS):
        return 0
    if ok > 0:
        return 2
    return 3


def plan_hosts(hosts: list, now: Optional[float] = None) -> dict:
    """Instance listesini gölge sağlık kaydına göre öncelik sırasına koyar.

    Dönüş: {
      "order": [...],            # denemeye açık host'lar, öncelik sırasıyla
      "deferred": [...],         # bekletme süresi dolmadığı için atlananlar
      "states": {host: durum},
      "tiers": {host: kademe},
      "reason": "shadow_health" | "no_history"
    }
    Girdi sırası eşit kademedeki host'lar için korunur (kararlı sıralama),
    böylece normal sistemdeki rotasyon/failover davranışı bozulmaz.
    Bekletmedeki host'lar yalnızca TÜM havuz bekletmedeyse son çare denenir.
    """
    now_ts = now if now is not None else _now_ts()
    health = load_health()
    instances = health.get("instances") if isinstance(health.get("instances"), dict) else {}
    normalized_hosts: list = []
    for raw in hosts or []:
        host = _normalize_host(raw) or str(raw or "").strip().lower()
        if host and host not in normalized_hosts:
            normalized_hosts.append(host)

    states, tiers, deferred = {}, {}, []
    ranked = []
    for index, host in enumerate(normalized_hosts):
        entry = instances.get(host)
        states[host] = host_status(entry, now_ts)
        tier = classify_priority_tier(entry, now_ts)
        tiers[host] = tier
        if tier < 0:
            deferred.append(host)
        else:
            ranked.append((tier, index, host))

    ranked.sort(key=lambda item: (item[0], item[1]))
    order = [host for _tier, _index, host in ranked]
    used_fallback = False
    if not order and deferred:
        # Havuzun tamamı bekletmede: hiç denememekten iyidir, sırayla denenir.
        order = list(deferred)
        deferred = []
        used_fallback = True

    has_history = any(host in instances for host in normalized_hosts)
    return {
        "order": order,
        "deferred": deferred,
        "states": states,
        "tiers": tiers,
        "reason": "shadow_health" if has_history else "no_history",
        "all_in_cooldown_fallback": used_fallback,
    }


def summary(limit: int = 14) -> str:
    """Log'lanabilir kısa özet: host=durum(başarı/başarısızlık, kalan bekleme)."""
    try:
        health = load_health()
        now = _now_ts()
        parts = []
        for host, entry in sorted((health.get("instances") or {}).items()):
            if not isinstance(entry, dict):
                continue
            ok = _safe_int(entry.get("successes"), 0)
            fail = _safe_int(entry.get("failures"), 0)
            if ok + fail <= 0:
                continue
            state = host_status(entry, now)
            extra = ""
            if state == STATE_COOLDOWN:
                remaining = max(0.0, _safe_float(entry.get("cooldown_until"), 0.0) - now)
                extra = f",{remaining / 60.0:.0f}dk"
            parts.append(f"{host}={state}(s{ok}/f{fail}{extra})")
        return ", ".join(parts[: max(0, limit)])
    except Exception:
        return ""


def snapshot_for_report() -> dict:
    """Raporlara eklenecek hafif özet (dosyadan bağımsız, salt okunur)."""
    try:
        health = load_health(karantina=False)
        now = _now_ts()
        instances = health.get("instances") or {}
        states = {"healthy": 0, "degraded": 0, "cooldown": 0}
        for entry in instances.values():
            if not isinstance(entry, dict):
                continue
            state = host_status(entry, now)
            states[state] = states.get(state, 0) + 1
        return {"instances_tracked": len(instances), "states": states}
    except Exception:
        return {"instances_tracked": 0, "states": {"healthy": 0, "degraded": 0, "cooldown": 0}}
