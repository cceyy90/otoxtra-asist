"""
General helper utilities for otoXtra bot.
v1.2: DRY prensibi - Merkezi _safe_int eklendi.
"""
import difflib
import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from core.config_loader import get_project_root, load_config, load_json, save_json
from core.logger import log


_HISTORY_DAYS = 30
_TR_TZ = timezone(timedelta(hours=3))
_WEEKLY_DEFAULTS: Dict[str, Any] = {
    "actions": 0,
    "shares": 0,
    "error_total": 0,
    "errors": {},
    "skip_total": 0,
    "skips": {},
    "report_sent": False,
    "report_sent_at": None,
}

_TR_MAP = str.maketrans(
    {
        "\u00e7": "c", "\u011f": "g", "\u0131": "i", "\u00f6": "o", "\u015f": "s", "\u00fc": "u",
        "\u00c7": "c", "\u011e": "g", "\u0130": "i", "\u00d6": "o", "\u015e": "s", "\u00dc": "u",
    }
)

_RAW_STOP_WORDS: Set[str] = {
    "bir", "bu", "su", "ve", "ile", "icin", "ama", "fakat", "ancak", "veya", "ya",
    "de", "da", "ki", "mi", "mu", "den", "dan", "ten", "tan", "nin", "nun", "in",
    "un", "deki", "daki", "teki", "taki", "gibi", "kadar", "daha", "cok", "olan",
    "oldu", "olarak", "uzere", "sonra", "once", "gore", "karsi", "arasinda", "icinde",
    "yeni", "buyuk", "kucuk", "ilk", "son", "en", "artik", "sadece", "bile", "her",
    "hic", "tum", "cikti", "geldi", "edildi", "yapildi", "aciklandi", "duyuruldu",
    "tanitildi", "basladi",
}

# ── MERKEZİ YARDIMCILAR (DRY) ─────────────────────────────────────────────────

def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default

# ── ZAMAN VE TARİH ────────────────────────────────────────────────────────────

def get_turkey_now() -> datetime:
    return datetime.now(_TR_TZ)

def get_today_str() -> str:
    return get_turkey_now().strftime("%Y-%m-%d")

def _parse_dt_safe(value: Optional[str]) -> Optional[datetime]:
    if not value: return None
    try:
        from dateutil import parser as dateutil_parser
        dt = dateutil_parser.parse(value)
        if dt.tzinfo is None: dt = dt.replace(tzinfo=_TR_TZ)
        return dt
    except Exception:
        return None

# ── METİN VE HTML ─────────────────────────────────────────────────────────────

def clean_html(html_text: str) -> str:
    if not html_text: return ""
    soup = BeautifulSoup(html_text, "html.parser")
    return soup.get_text(separator=" ", strip=True)

def turkish_upper(text: str) -> str:
    """Türkçe'ye uygun büyütme: i->İ, ı->I.

    Python'un default .upper() 'Türkiye' -> 'TÜRKIYE' üretir (İ yerine I).
    Başlık gibi görsel metinlerde bu kalite hatasıdır.
    """
    return (text or "").replace("i", "İ").replace("ı", "I").upper()


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")

def first_sentence(text: str) -> str:
    """Metnin yalnızca İLK cümlesini döndürür.

    Story card başlığı gibi tek cümle olması gereken yerlerde kullanılır.
    'Fiyat açıklandı. Türkiye'de satışta.' -> 'Fiyat açıklandı.'
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    parts = _SENTENCE_SPLIT_RE.split(cleaned)
    first = parts[0].strip() if parts else ""
    return first or cleaned

def _normalize_token(text: str) -> str:
    if not text: return ""
    return re.sub(r"[^a-z0-9]", "", text.lower().translate(_TR_MAP))

_NORMALIZED_STOP_WORDS: Set[str] = {_normalize_token(w) for w in _RAW_STOP_WORDS if w}

def is_similar_title(title1: str, title2: str, threshold: Optional[float] = None) -> bool:
    if not title1 or not title2: return False
    if threshold is None:
        try:
            settings = load_config("settings")
            threshold = settings.get("duplicate_detection", {}).get("title_similarity_threshold", 0.45)
        except Exception:
            threshold = 0.45
    clean1 = title1.lower().strip()
    clean2 = title2.lower().strip()
    return difflib.SequenceMatcher(None, clean1, clean2).ratio() >= threshold

def generate_topic_fingerprint(title: str) -> str:
    if not title: return ""
    normalized = title.lower().translate(_TR_MAP)
    normalized = re.sub(r"[^a-z0-9\s]", " ", normalized)
    words = normalized.split()
    keywords = sorted(w for w in words if len(w) >= 3 and _normalize_token(w) not in _NORMALIZED_STOP_WORDS)
    return "-".join(keywords)

def _fingerprint_similarity(fp1: str, fp2: str) -> float:
    if not fp1 or not fp2: return 0.0
    return difflib.SequenceMatcher(None, fp1, fp2).ratio()

def _extract_domain(url: str) -> str:
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        return domain[4:] if domain.startswith("www.") else domain
    except Exception:
        return ""

def _extract_keywords_from_title(title: str, min_len: int = 4) -> Set[str]:
    title_lower = title.replace("I", "i").lower()
    words = re.findall(r"[a-z0-9]+", title_lower)
    return {w for w in words if len(w) >= min_len and _normalize_token(w) not in _NORMALIZED_STOP_WORDS}

def is_duplicate_article(article1: Dict[str, Any], article2: Dict[str, Any],
                         settings: Optional[Dict[str, Any]] = None) -> bool:
    try:
        if settings is None:
            settings = load_config("settings")
        dup_settings = settings.get("duplicate_detection", {})
        title_threshold = dup_settings.get("title_similarity_threshold", 0.45)
        keyword_threshold = dup_settings.get("keyword_overlap_threshold", 0.40)
    except Exception:
        title_threshold = 0.45
        keyword_threshold = 0.40

    url1 = article1.get("url") or article1.get("link", "")
    url2 = article2.get("url") or article2.get("link", "")
    title1 = article1.get("title", "")
    title2 = article2.get("title", "")

    if url1 and url2 and url1 == url2: return True
    if is_similar_title(title1, title2, threshold=title_threshold): return True

    if title1 and title2:
        keywords1 = _extract_keywords_from_title(title1)
        keywords2 = _extract_keywords_from_title(title2)
        if keywords1 and keywords2:
            union = keywords1 | keywords2
            if union and (len(keywords1 & keywords2) / len(union)) >= keyword_threshold:
                return True
    return False

# ── İSTATİSTİK VE HAFTALIK RAPOR ──────────────────────────────────────────────

def _get_week_key(dt: Optional[datetime] = None) -> str:
    current = dt or get_turkey_now()
    iso = current.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"

def get_previous_week_key(reference_dt: Optional[datetime] = None) -> str:
    return _get_week_key((reference_dt or get_turkey_now()) - timedelta(days=7))

def _ensure_stats_schema(data: Dict[str, Any]) -> None:
    stats = data.setdefault("stats", {})
    if not isinstance(stats, dict):
        data["stats"] = {}
        stats = data["stats"]
    if not isinstance(stats.get("daily_actions"), dict): stats["daily_actions"] = {}
    if not isinstance(stats.get("weekly"), dict): stats["weekly"] = {}

def _ensure_weekly_bucket(data: Dict[str, Any], week_key: str) -> Dict[str, Any]:
    _ensure_stats_schema(data)
    weekly = data["stats"]["weekly"]
    bucket = weekly.get(week_key)

    if not isinstance(bucket, dict):
        bucket = dict(_WEEKLY_DEFAULTS)
        weekly[week_key] = bucket
        return bucket

    for key, default_value in _WEEKLY_DEFAULTS.items():
        if key not in bucket:
            bucket[key] = default_value if not isinstance(default_value, dict) else {}
        elif isinstance(default_value, dict) and not isinstance(bucket.get(key), dict):
            bucket[key] = {}
    return bucket

def increment_action_trigger(posted_data: Dict[str, Any]) -> int:
    _ensure_stats_schema(posted_data)
    today = get_today_str()
    daily_actions = posted_data["stats"]["daily_actions"]
    daily_actions[today] = int(daily_actions.get(today, 0)) + 1
    week_bucket = _ensure_weekly_bucket(posted_data, _get_week_key())
    week_bucket["actions"] = int(week_bucket.get("actions", 0)) + 1
    return daily_actions[today]

def get_today_action_count(posted_data: Dict[str, Any]) -> int:
    _ensure_stats_schema(posted_data)
    return int(posted_data["stats"]["daily_actions"].get(get_today_str(), 0))

def increment_weekly_share(posted_data: Dict[str, Any]) -> None:
    week_bucket = _ensure_weekly_bucket(posted_data, _get_week_key())
    week_bucket["shares"] = int(week_bucket.get("shares", 0)) + 1

def record_weekly_error(posted_data: Dict[str, Any], error_code: str, error_name: str = "") -> None:
    week_bucket = _ensure_weekly_bucket(posted_data, _get_week_key())
    clean_code = (error_code or "UNKNOWN").strip().upper()
    clean_name = (error_name or "").strip()
    key = f"{clean_code}: {clean_name[:140]}" if clean_name else clean_code
    week_bucket["error_total"] = int(week_bucket.get("error_total", 0)) + 1
    errors = week_bucket.get("errors", {})
    errors[key] = int(errors.get(key, 0)) + 1
    week_bucket["errors"] = errors

def record_weekly_skip(posted_data: Dict[str, Any], skip_reason: str = "") -> None:
    week_bucket = _ensure_weekly_bucket(posted_data, _get_week_key())
    reason = (skip_reason or "UNKNOWN_SKIP").strip() or "UNKNOWN_SKIP"
    reason = reason[:160]
    week_bucket["skip_total"] = int(week_bucket.get("skip_total", 0)) + 1
    skips = week_bucket.get("skips", {})
    skips[reason] = int(skips.get(reason, 0)) + 1
    week_bucket["skips"] = skips

def get_weekly_stats(posted_data: Dict[str, Any], week_key: str) -> Dict[str, Any]:
    bucket = _ensure_weekly_bucket(posted_data, week_key)
    return {
        "actions": int(bucket.get("actions", 0)), "shares": int(bucket.get("shares", 0)),
        "error_total": int(bucket.get("error_total", 0)), "errors": dict(bucket.get("errors", {})),
        "skip_total": int(bucket.get("skip_total", 0)), "skips": dict(bucket.get("skips", {})),
        "report_sent": bool(bucket.get("report_sent", False)), "report_sent_at": bucket.get("report_sent_at"),
    }

def is_weekly_report_sent(posted_data: Dict[str, Any], week_key: str) -> bool:
    return bool(_ensure_weekly_bucket(posted_data, week_key).get("report_sent", False))

def mark_weekly_report_sent(posted_data: Dict[str, Any], week_key: str) -> None:
    bucket = _ensure_weekly_bucket(posted_data, week_key)
    bucket["report_sent"] = True
    bucket["report_sent_at"] = get_turkey_now().isoformat()

# ── TOKEN VE DOSYA İŞLEMLERİ ──────────────────────────────────────────────────

def _parse_expiry_datetime(raw_value: str) -> Optional[datetime]:
    if not raw_value: return None
    raw = raw_value.strip()
    if not raw: return None
    try:
        if raw.isdigit():
            ts = int(raw)
            if ts > 10_000_000_000: ts = ts / 1000
            return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(_TR_TZ)
    except Exception: pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=_TR_TZ)
        return parsed
    except Exception: pass
    try:
        return datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=_TR_TZ)
    except Exception: pass
    try:
        from dateutil import parser as dateutil_parser
        parsed = dateutil_parser.parse(raw)
        if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=_TR_TZ)
        return parsed
    except Exception:
        return None

def get_token_remaining_days() -> Optional[int]:
    env_keys = ["FACEBOOK_TOKEN_EXPIRES_AT", "FB_TOKEN_EXPIRES_AT", "TOKEN_EXPIRES_AT"]
    raw_value = ""
    for key in env_keys:
        candidate = (os.environ.get(key, "") or "").strip()
        if candidate:
            raw_value = candidate
            break
    if not raw_value: return None
    expires_at = _parse_expiry_datetime(raw_value)
    if not expires_at: return None
    return int((expires_at - get_turkey_now()).total_seconds() // 86400)

def get_posted_news() -> Dict[str, Any]:
    filepath = os.path.join(get_project_root(), "data", "posted_news.json")
    data = load_json(filepath)
    if not data or not isinstance(data, dict):
        data = {"posts": [], "daily_counts": {}, "last_check_time": None, "stats": {}}
    if not isinstance(data.get("posts"), list): data["posts"] = []
    # "daily_counts" alanı KASITLI olarak normalize edilmez: eksik/bozuk alan
    # "okunamadı" demektir ve fallback eşiğini kullanmalıdır. Geçerli boş
    # sözlüğe çevrilirse "henüz paylaşım yok" (0) ile karışır.
    if "daily_counts" in data and not isinstance(data.get("daily_counts"), dict):
        data.pop("daily_counts", None)
    if "last_check_time" not in data: data["last_check_time"] = None
    _ensure_stats_schema(data)
    return data

def _cleanup_posts(posts: List[Dict[str, Any]], cutoff: datetime) -> Tuple[List[Dict[str, Any]], int]:
    cleaned_posts = []
    old_count = 0
    for post in posts:
        post_dt = _parse_dt_safe(post.get("posted_at", ""))
        if post_dt is None:
            cleaned_posts.append(post)
            continue
        if post_dt < cutoff:
            old_count += 1
        else:
            cleaned_posts.append(post)

    def sort_key(item: Dict[str, Any]) -> datetime:
        dt = _parse_dt_safe(item.get("posted_at", ""))
        return dt or datetime.min.replace(tzinfo=timezone.utc)

    cleaned_posts.sort(key=sort_key)
    if len(cleaned_posts) > 500:
        removed_extra = len(cleaned_posts) - 300
        cleaned_posts = cleaned_posts[-300:]
        log(f"Safety cleanup removed {removed_extra} extra records", "WARNING")
    return cleaned_posts, old_count

def save_posted_news(data: Dict[str, Any]) -> bool:
    posts = data.get("posts", [])
    daily_counts = data.get("daily_counts")
    now = get_turkey_now()
    cutoff = now - timedelta(days=_HISTORY_DAYS)
    cutoff_date_str = cutoff.strftime("%Y-%m-%d")

    cleaned_posts, old_count = _cleanup_posts(posts, cutoff)

    data["posts"] = cleaned_posts
    # Eksik/bozuk sayaç kayıt sırasında "geçerli boş sözlük" olarak yazılmaz;
    # aksi halde okunamayan veri sessizce "henüz paylaşım yok" (0) sayılır.
    if isinstance(daily_counts, dict):
        data["daily_counts"] = {
            date: count for date, count in daily_counts.items() if date >= cutoff_date_str
        }
    else:
        data.pop("daily_counts", None)

    _ensure_stats_schema(data)
    stats = data["stats"]
    daily_actions = stats.get("daily_actions", {})
    stats["daily_actions"] = {date: count for date, count in daily_actions.items() if date >= cutoff_date_str}

    weekly = stats.get("weekly", {})
    if isinstance(weekly, dict) and len(weekly) > 20:
        sorted_keys = sorted(weekly.keys())
        keep_keys = set(sorted_keys[-16:])
        stats["weekly"] = {k: v for k, v in weekly.items() if k in keep_keys}

    cleanup_shared_variant_cooldowns(data, keep_hours=72)

    if old_count > 0:
        log(f"Cleanup removed {old_count} records older than {_HISTORY_DAYS} days")

    filepath = os.path.join(get_project_root(), "data", "posted_news.json")
    return save_json(filepath, data)

def _cooldown_key(url: str, title: str) -> str:
    fingerprint = generate_topic_fingerprint(title)
    if fingerprint: return f"fp:{fingerprint}"
    normalized_url = (url or "").strip().lower()
    return f"url:{normalized_url}" if normalized_url else ""

def record_shared_variant_cooldown(posted_data: Dict[str, Any], posted_article: Dict[str, Any], variant_article: Dict[str, Any], reason: str = "shared_variant") -> None:
    key = _cooldown_key(variant_article.get("link", ""), variant_article.get("title", ""))
    if not key: return
    cooldowns = posted_data.get("shared_variant_cooldowns", {})
    if not isinstance(cooldowns, dict): cooldowns = {}
    cooldowns[key] = {
        "title": variant_article.get("title", ""), "url": variant_article.get("link", ""),
        "score": variant_article.get("score", 0), "reason": (reason or "shared_variant").strip()[:160],
        "matched_post_title": posted_article.get("title", ""),
        "matched_post_url": posted_article.get("link", "") or posted_article.get("url", ""),
        "cooldown_at": get_turkey_now().isoformat(),
    }
    posted_data["shared_variant_cooldowns"] = cooldowns

def is_shared_variant_in_cooldown(url: str, title: str, posted_data: Dict[str, Any], cooldown_hours: int) -> bool:
    if cooldown_hours <= 0: return False
    key = _cooldown_key(url, title)
    if not key: return False
    cooldowns = posted_data.get("shared_variant_cooldowns", {})
    if not isinstance(cooldowns, dict): return False
    record = cooldowns.get(key)
    if not isinstance(record, dict): return False
    cooldown_at = _parse_dt_safe(record.get("cooldown_at", ""))
    if not cooldown_at: return False
    return get_turkey_now() - cooldown_at < timedelta(hours=cooldown_hours)

def cleanup_shared_variant_cooldowns(posted_data: Dict[str, Any], keep_hours: int) -> None:
    cooldowns = posted_data.get("shared_variant_cooldowns", {})
    if not isinstance(cooldowns, dict) or keep_hours <= 0:
        posted_data["shared_variant_cooldowns"] = {}
        return
    cutoff = get_turkey_now() - timedelta(hours=keep_hours)
    cleaned = {}
    for key, record in cooldowns.items():
        if not isinstance(record, dict): continue
        cooldown_at = _parse_dt_safe(record.get("cooldown_at", ""))
        if cooldown_at and cooldown_at >= cutoff:
            cleaned[key] = record
    removed_count = len(cooldowns) - len(cleaned)
    if removed_count > 0:
        log(f"Cleanup removed {removed_count} old shared_variant_cooldowns (older than {keep_hours}h)")
    posted_data["shared_variant_cooldowns"] = cleaned

def is_topic_already_posted(fingerprint: str, posted_data: Dict[str, Any], similarity_threshold: float = 0.45) -> bool:
    if not fingerprint: return False
    for post in posted_data.get("posts", []):
        posted_fp = post.get("topic_fingerprint", "")
        if posted_fp and _fingerprint_similarity(fingerprint, posted_fp) >= similarity_threshold:
            return True
    return False

def _get_posted_check_thresholds(settings: Optional[Dict[str, Any]] = None) -> Tuple[float, float]:
    """Paylasilmis-haber kontrolu icin (title, fingerprint) benzerlik esikleri.

    Eski 0.45/0.45 esikleri 30 gunluk gecmis uzerinde FARKLI haberleri bile
    'ayni' sayip paylasimi engelliyordu. Ornekler:
      - 'Yeni Toyota RAV4 Hybrid ... satisa sunulacak' vs
        'Yeni Peugeot 308 Turkiye'de satisa sunuldu' (kalip basin) -> 0.61/0.56
      - 'Hyundai IONIQ V Cin'de on satisa acildi' vs
        'Makyajli Hyundai IONIQ 6 Türkiye fiyatlari' -> title 0.45+
      - farkli markalarin aylik fiyat listesi haberleri -> fp 0.62
    22k gercek (birbirinden farkli) paylasilmis-haber ciftinde 0.50 uzeri
    hic benzerlik gozlenmedi; ayni haberin site-lerarasi kopyalari ise
    fingerprint'te 0.65-0.83 bandinda yakalaniyor. Bu yuzden gecmis kontrolu
    icin esikler varsayilan 0.62 (title) / 0.60 (fingerprint) olarak
    belirlendi.
    Ayni calisma icindeki duplike haberleri remove_duplicates (batch dedup)
    zaten 0.45 esigiyle yakalar; bu fonksiyon sadece 30 gunluk gecmise bakar.
    """
    title_threshold = 0.62
    fp_threshold = 0.60
    try:
        if settings is None:
            settings = load_config("settings")
        dup_settings = settings.get("duplicate_detection", {})
        t = float(dup_settings.get("posted_title_similarity_threshold", title_threshold))
        f = float(dup_settings.get("posted_fingerprint_similarity_threshold", fp_threshold))
        if 0.0 < t <= 1.0:
            title_threshold = t
        if 0.0 < f <= 1.0:
            fp_threshold = f
    except Exception:
        pass
    return title_threshold, fp_threshold

def is_already_posted(url: str, title: str, posted_data: Dict[str, Any],
                      settings: Optional[Dict[str, Any]] = None,
                      variant_urls: Any = ()) -> bool:
    """Adayın ana URL'sini ve (varsa) kaynak varyant URL'lerini geçmişe karşı kontrol eder.

    `variant_urls` verilmezse/boşsa davranış eski haliyle birebir aynıdır. URL'ler
    tam (exact) karşılaştırılır: kanonikleştirme/threshold uygulanmaz; böylece
    benzer ama farklı haberler (farklı sorgu/yol) yanlışlıkla eşleşmez. Liste
    boş/eksik/bozuk tip (None, string, iterable olmayan) güvenle yok sayılır.
    """
    title_threshold, fp_threshold = _get_posted_check_thresholds(settings)
    fingerprint = generate_topic_fingerprint(title)
    candidates = [url] if url else []
    if variant_urls:
        if isinstance(variant_urls, str):
            variant_urls = (variant_urls,)
        try:
            raw_variants = list(variant_urls)
        except TypeError:
            raw_variants = ()
        for item in raw_variants:
            if isinstance(item, str):
                value = item.strip()
                if value and value not in candidates:
                    candidates.append(value)
    for post in posted_data.get("posts", []):
        posted_url = post.get("url", "") or post.get("original_url", "")
        if posted_url and any(posted_url == candidate for candidate in candidates): return True
        for variant in post.get("variants") or []:
            if not isinstance(variant, dict): continue
            variant_url = variant.get("url", "")
            if variant_url and any(variant_url == candidate for candidate in candidates): return True
        posted_title = post.get("title", "")
        if posted_title and is_similar_title(title, posted_title, threshold=title_threshold): return True
        posted_fp = post.get("topic_fingerprint", "")
        if posted_fp and fingerprint and _fingerprint_similarity(fingerprint, posted_fp) >= fp_threshold: return True
    return False

def get_today_post_count(posted_data: Dict[str, Any], default: Any = 0) -> Any:
    """Bugünkü paylaşım sayısını döndürür.

    Okunamayan veri ile "henüz paylaşım yok" durumu ayrı tutulur:

    * `daily_counts` geçerli bir sözlükse ve bugünün anahtarı yoksa sayı 0'dır.
      Bu, ilk paylaşımda slow-day eşiğinin (örn. 30) uygulanmasını sağlar.
    * Alan eksik, sözlük değil veya bugünün değeri geçerli bir sayaç değilse
      (bool, negatif, string, float) veri okunamadı kabul edilir ve `default`
      döner; böylece çağıranlar mevcut publish_score fallback davranışını korur.
    """
    if "daily_counts" not in posted_data:
        return default
    daily_counts = posted_data.get("daily_counts")
    if not isinstance(daily_counts, dict):
        return default
    today = get_today_str()
    if today not in daily_counts:
        return 0
    value = daily_counts[today]
    if type(value) is not int or value < 0:
        return default
    return value

def get_last_post_time(posted_data: Dict[str, Any]) -> Optional[datetime]:
    """En son basariyla yapilan paylasimin zamanini dondurur.

    Hic paylasim yoksa veya tarih parse edilemezse None doner.
    Akilli zaman filtresi bu degeri 'gorduk' siniri olarak kullanir:
    paylasilmamis ama daha once gorulmus haberler tekrar degerlendirmeye
    girebilsin diye last_check_time yerine son PAYLASIM zamani baz alinir.
    """
    last_dt: Optional[datetime] = None
    for post in posted_data.get("posts", []):
        if post.get("ambiguous"):
            # Belirsiz sonucu kesin bir paylasim gibi son paylasim zamani
            # olarak kullanma; ayri bir kayittir.
            continue
        post_dt = _parse_dt_safe(post.get("posted_at", ""))
        if post_dt is None:
            continue
        if last_dt is None or post_dt > last_dt:
            last_dt = post_dt
    if last_dt is None:
        return None
    now = get_turkey_now()
    if last_dt > now:
        return now
    return last_dt

def get_last_check_time(posted_data: Dict[str, Any]) -> datetime:
    default_fallback = get_turkey_now() - timedelta(hours=6)
    raw_value = posted_data.get("last_check_time")
    if not raw_value or not isinstance(raw_value, str):
        log("last_check_time not found, fallback to 6 hours ago")
        return default_fallback
    parsed = _parse_dt_safe(raw_value)
    if not parsed:
        log("last_check_time parse error", "WARNING")
        return default_fallback
        
    now = get_turkey_now()
    if parsed > now:
        log("last_check_time is in the future, corrected", "WARNING")
        return now - timedelta(hours=1)
    if parsed < (now - timedelta(hours=48)):
        log("last_check_time older than 48h, fallback applied", "WARNING")
        return default_fallback
    return parsed

def save_last_check_time(posted_data: Dict[str, Any]) -> None:
    now = get_turkey_now()
    posted_data["last_check_time"] = now.isoformat()
    log(f"last_check_time updated: {now.strftime('%Y-%m-%d %H:%M:%S')}")

def random_delay(max_minutes: int) -> None:
    if max_minutes <= 0: return
    total_seconds = random.randint(0, max_minutes * 60)
    minutes = total_seconds // 60
    seconds = total_seconds % 60
    log(f"Random delay: {minutes}m {seconds}s")
    time.sleep(total_seconds)
