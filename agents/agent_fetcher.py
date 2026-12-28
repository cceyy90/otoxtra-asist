"""
News fetch and filter agent. (v5.0 - DRY Refactoring)
1673 satırlık dosya 4 modüle bölündü: 
  agent_fetcher (RSS/Filtre), fetcher_utils (URL/İstek), fetcher_nitter (Nitter API), fetcher_scrape (HTML Parse)
"""
import os
import time
import random
import re
import feedparser
import requests
from collections.abc import Mapping
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse
from dateutil import parser as dateutil_parser
from bs4 import BeautifulSoup

from core.config_loader import load_config
from core.news_cache import MAX_AGE_HOURS, _is_iso_date_only, canonicalize_url, read_articles, write_observed_variants
from core.shadow_metrics import latest_source_health
from core.helpers import (
    _fingerprint_similarity, _NORMALIZED_STOP_WORDS, _TR_MAP, clean_html,
    generate_topic_fingerprint, get_last_check_time, get_last_post_time,
    get_posted_news, get_turkey_now, is_already_posted, is_duplicate_article,
    is_shared_variant_in_cooldown,
)
from core.logger import log
from core.state_manager import set_stage

# Diğer modülleri içe aktar
from agents.fetcher_utils import (
    _USER_AGENT, _PRIORITY_ORDER, _TREND_BONUSES, _TREND_FINGERPRINT_THRESHOLD,
    _is_test_mode, _safe_int, _safe_float, _safe_int_min, _safe_float_min,
    _coerce_bool, _read_bool_env, _read_int_env, _read_float_env, _turkish_lower,
    _is_nitter_feed, _is_nitter_url, _resolve_nitter_image_url, _normalize_image_url,
    _thumbnail_to_original_variants, _candidate_key, _request_with_retry,
    _nitter_candidate_urls, _normalize_instance_host, _nitter_rotation_mode,
    _nitter_instance_hosts, _nitter_health_summary, _record_nitter_instance_result,
    _detect_nitter_block_reason, _should_block_nitter_instance, _canonicalize_nitter_link,
    _rotation_state
)
from agents.fetcher_scrape import extract_images_from_article, scrape_full_article
from agents.fetcher_x_html import (
    build_articles_from_tweets,
    build_html_health,
    extract_x_handle,
    fetch_x_timeline,
    x_html_primary_enabled,
)
# Araç çekimleri tek kaynaktan (scorer gate ile aynı liste) sürülür; FSD
# ve genel araç bağlamı aynı Türkçe biçimleri tanır.
from agents.scorer_helpers import _GATE_VEHICLE_NOUN_FORMS

# ── RSS ENTRY İŞLEMLERİ ───────────────────────────────────────────────────────

def _extract_image_from_entry(entry) -> str:
    media_content = entry.get("media_content", [])
    for media in media_content:
        media_url = media.get("url", "")
        media_type = media.get("type", "")
        if media_url and ("image" in media_type or media_type == ""): return media_url

    media_thumbnail = entry.get("media_thumbnail", [])
    for thumb in media_thumbnail:
        thumb_url = thumb.get("url", "")
        if thumb_url: return thumb_url

    enclosures = entry.get("enclosures", [])
    for enc in enclosures:
        enc_type = enc.get("type", "")
        enc_url = enc.get("href", "") or enc.get("url", "")
        if enc_url and "image" in enc_type: return enc_url

    for enc in enclosures:
        enc_url = enc.get("href", "") or enc.get("url", "")
        lower_url = enc_url.lower()
        if any(ext in lower_url for ext in [".jpg", ".jpeg", ".png", ".webp"]): return enc_url

    html_content = (entry.get("summary", "") or "") + (entry.get("description", "") or "")
    for content_item in entry.get("content", []) or []:
        html_content += content_item.get("value", "") or ""
    html_content += entry.get("content_encoded", "") or ""

    if html_content and ("<img" in html_content or "<figure" in html_content):
        try:
            soup = BeautifulSoup(html_content, "html.parser")
            for img_tag in soup.find_all("img"):
                img_src = (
                    img_tag.get("src", "") or img_tag.get("data-src", "") or
                    img_tag.get("data-lazy-src", "") or img_tag.get("data-original", "") or
                    img_tag.get("data-full-url", "")
                )
                if not img_src: continue
                if "/pic/" in img_src:
                    resolved = _resolve_nitter_image_url(img_src, "")
                    if resolved: return resolved
                if img_src.startswith("http"): return img_src

            for a_tag in soup.find_all("a", href=True):
                href = a_tag.get("href", "")
                if "/pic/" in href:
                    resolved = _resolve_nitter_image_url(href, "")
                    if resolved: return resolved
        except Exception as exc:
            log(f"Image parse warning: {exc}", "WARNING")

    image_field = entry.get("image", {})
    if isinstance(image_field, dict):
        img_href = image_field.get("href", "") or image_field.get("url", "")
        if img_href.startswith("http"): return img_href
    if isinstance(image_field, str) and image_field.startswith("http"): return image_field

    for link_item in entry.get("links", []) or []:
        link_type = link_item.get("type", "")
        link_href = link_item.get("href", "")
        if "image" in link_type and link_href: return link_href

    return ""

_FEED_TZ_HOURS = {
    "UT": 0, "UTC": 0, "GMT": 0, "Z": 0,
    "ADT": -3, "AST": -4, "AT": -4, "EDT": -4, "EST": -5, "ET": -5,
    "CDT": -5, "CST": -6, "CT": -6, "MDT": -6, "MST": -7, "MT": -7,
    "PDT": -7, "PST": -8, "PT": -8, "A": -1, "N": 1, "M": -12, "Y": 12,
    "MET": 1, "MEST": 2, "CET": 1, "CEST": 2, "EET": 2, "EEST": 3,
    "WET": 0, "WEST": 1, "BST": 1, "JST": 9, "KST": 9, "TRT": 3,
}


def _feed_timezone(name, offset):
    if name is None:
        return offset
    if name.upper() in _FEED_TZ_HOURS:
        return _FEED_TZ_HOURS[name.upper()] * 3600
    raise ValueError("unknown feed timezone")


_FEED_CLOCK = r"(?<!\d)\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?"
_FEED_COMMENT_OFFSET = re.compile(r"(?:(?:Etc/)?(?:GMT|UTC)\s*)?[+-]\d{1,2}(?::?\d{1,2})?", re.I)
_FEED_COMMENT_OFFSET_PREFIX = re.compile(r"^(?:(?:Etc/)?(?:GMT|UTC)\s*)?[+-]", re.I)


def _feed_date_comments(value):
    """Separate RFC comments from a possible timezone; never infer UTC from an unknown token."""
    timezone = None
    unknown = False
    while True:
        comment = re.search(r"\s*\(([^()]*)\)\s*$", value)
        if comment:
            name = comment.group(1).strip()
        else:
            nested = re.search(r"\s*(?P<opens>\(+)(?P<name>[^()]+)(?P<closes>\)+)\s*$", value)
            if not nested or len(nested.group("opens")) != len(nested.group("closes")):
                break
            comment = nested
            name = nested.group("name").strip()
        value = value[:comment.start()].rstrip()
        upper = name.upper()
        if upper in _FEED_TZ_HOURS:
            if timezone is None:
                timezone = upper
        elif re.fullmatch(r"Etc/(?:GMT|UTC)", name, re.I):
            if timezone is None:
                timezone = upper.split("/")[-1]
        elif _FEED_COMMENT_OFFSET.fullmatch(name) or _FEED_COMMENT_OFFSET_PREFIX.match(name):
            # Malformed offsets stay candidates so the strict suffix validator rejects them.
            if timezone is None:
                timezone = name
        elif (re.fullmatch(r"[A-Za-z]{1,5}", name)
              or re.fullmatch(r"[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)+", name)):
            unknown = True
    return value, timezone, unknown


def _parse_feed_date_raw(value):
    """Validate a complete calendar date and time without filling from today."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    value, comment_timezone, unknown_timezone = _feed_date_comments(value)
    # Numeric or named timezone outside comments takes precedence. A known
    # abbreviation/offset inside trailing comments can supply a sole timezone.
    if re.search(_FEED_CLOCK + r"$", value):
        if comment_timezone:
            value += " " + comment_timezone
        elif unknown_timezone:
            return None
    if _is_iso_date_only(value):
        return None
    # feedparser's historical RFC two-digit year pivot is 90, not dateutil's.
    month = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
    year_match = (re.search(rf"\b\d{{1,2}}[-\s]+{month}[-\s]+(\d{{2}})(?=\s|$)", value, re.I)
                  or re.search(rf"\b{month}\s+\d{{1,2}},?\s+(\d{{2}})(?=\s|$)", value, re.I))
    if year_match:
        year = int(year_match.group(1))
        expanded = str(year + (1900 if year >= 90 else 2000))
        value = value[:year_match.start(1)] + expanded + value[year_match.end(1):]
    # feedparser treats GMT/UTC+offset as an explicit offset (not dateutil's
    # POSIX sign). Normalize compact/short variants before parsing and reject
    # malformed offsets rather than letting dateutil or feedparser roll them over.
    value = re.sub(r"\bEtc/(GMT|UTC)\b", r"\1", value, flags=re.I)
    suffix = re.search(_FEED_CLOCK + r"\s*(?P<offset>(?:(?:GMT|UTC)\s*)?[+-]\S*)$", value, re.I)
    if suffix:
        offset = re.fullmatch(
            r"(?:(?:GMT|UTC)\s*)?(?P<sign>[+-])(?P<hours>\d{1,2})"
            r"(?::(?P<colon_minutes>\d{1,2})|(?P<compact_minutes>\d{2})|(?P<short_minutes>\d))?",
            suffix.group("offset"), re.I,
        )
        if offset is None:
            return None
        hours = int(offset.group("hours"))
        minutes = int(offset.group("colon_minutes") or offset.group("compact_minutes")
                      or offset.group("short_minutes") or 0)
        if hours > 23 or minutes > 59:
            return None
        value = value[:suffix.start("offset")] + f"{offset.group('sign')}{hours:02d}{minutes:02d}"
    try:
        # Two distinct defaults expose missing year/month/day; explicit dates are
        # identical in both parses. Never let dateutil borrow the collection date.
        first = dateutil_parser.parse(value, default=datetime(2000, 1, 1), tzinfos=_feed_timezone)
        second = dateutil_parser.parse(value, default=datetime(2004, 2, 2), tzinfos=_feed_timezone)
        if (first.year, first.month, first.day) != (second.year, second.month, second.day):
            return None
        if first.tzinfo is None:
            first = first.replace(tzinfo=timezone.utc)
        first.astimezone(timezone.utc)  # guard offsets at datetime's boundaries
        return first
    except (TypeError, ValueError, OverflowError):
        return None


def _parse_feed_date_struct(value):
    """feedparser tuples are UTC; datetime rejects calendar/clock rollover."""
    if not isinstance(value, (tuple, list)) or len(value) < 6:
        return None
    if any(type(part) is not int for part in value[:6]):
        return None
    try:
        return datetime(*value[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _feed_publication_dates(entry) -> tuple[str, str]:
    """Return (effective date, verified published date) without conflating updated."""
    if not isinstance(entry, Mapping):
        return "", ""

    def field_value(field):
        # FeedParserDict can alias updated to published. Only explicit keys are
        # evidence for that field; checking keys also works for plain mappings.
        if field not in entry.keys():
            return None
        return entry.get(field)

    def selected_date(value, field):
        effective = value.isoformat()
        if field == "published":
            # The existing cache alias is reserved for explicit publication
            # evidence. UTC makes repeated corrections stable across offsets.
            return effective, value.astimezone(timezone.utc).isoformat()
        return effective, ""

    for field in ("published", "updated"):
        raw_value = field_value(field)
        raw_present = raw_value is not None and not (isinstance(raw_value, str) and not raw_value.strip())
        raw_date = None
        if raw_present:
            raw_date = _parse_feed_date_raw(raw_value)
            # feedparser can normalize invalid ISO dates (e.g. Feb 30 -> Mar 2).
            # A supplied invalid raw date must not turn that tuple into evidence.
            if raw_date is None:
                if isinstance(raw_value, str):
                    base, comment_timezone, unknown_timezone = _feed_date_comments(raw_value.strip())
                    if (unknown_timezone and not comment_timezone and re.search(_FEED_CLOCK + r"$", base)
                            and _parse_feed_date_raw(base) is not None):
                        # An unknown sole comment is not UTC evidence by itself. A
                        # separately supplied valid parsed tuple may still be kept.
                        parsed = _parse_feed_date_struct(field_value(field + "_parsed"))
                        if parsed is not None:
                            return selected_date(parsed, field)
                continue
        parsed = _parse_feed_date_struct(field_value(field + "_parsed"))
        if raw_date is not None:
            # Feedparser can lose timezone information (e.g. TRT). A mismatch
            # does not invalidate a valid raw date or let updated take priority.
            # Keep the existing UTC representation only when they agree to the
            # second; otherwise retain the raw date's timezone and precision.
            raw_utc = raw_date.astimezone(timezone.utc).replace(microsecond=0)
            if parsed == raw_utc:
                return selected_date(parsed, field)
            return selected_date(raw_date, field)
        if parsed is not None:
            return selected_date(parsed, field)
    return "", ""


def _extract_published_date(entry, fallback_iso: str = "") -> str:
    """Use only feed-provided dates; a fetch timestamp is not a publication date."""
    # Keep the legacy call signature, but never label collection time as publication.
    return _feed_publication_dates(entry)[0]

# ── FEED AYARLARI & BEKLEMELER ────────────────────────────────────────────────

def _feed_delay_config() -> tuple[float, float]:
    settings_cfg = load_config("settings")
    posting_cfg = settings_cfg.get("posting", {}) if isinstance(settings_cfg, dict) else {}
    base_delay = _safe_float_min(_read_float_env("FEED_FETCH_DELAY_SECONDS", _safe_float(posting_cfg.get("feed_fetch_delay_seconds", 0.35), 0.35)), 0.0)
    jitter = _safe_float_min(_read_float_env("FEED_FETCH_DELAY_JITTER_SECONDS", _safe_float(posting_cfg.get("feed_fetch_delay_jitter_seconds", 0.4), 0.4)), 0.0)
    return base_delay, jitter

def _nitter_delay_config() -> tuple[float, float, float, float]:
    """Nitter'a ozel bekleme ayarlari (feed oncesi + instance'lar arasi).

    Public nitter instance'lari yuksek frekansli istekte ban/rate-limit/bot
    challenge donduruyor. Bu yuzden nitter kaynaklari normal RSS kaynaklarindan
    belirgin sekilde daha yavas ve jitter'li cekilir.

    Donus: (feed_delay, feed_jitter, instance_delay, instance_jitter)
    """
    settings_cfg = load_config("settings")
    posting_cfg = settings_cfg.get("posting", {}) if isinstance(settings_cfg, dict) else {}
    feed_delay = _safe_float_min(_read_float_env("NITTER_FEED_DELAY_SECONDS", _safe_float(posting_cfg.get("nitter_feed_delay_seconds", 2.0), 2.0)), 0.0)
    feed_jitter = _safe_float_min(_read_float_env("NITTER_FEED_DELAY_JITTER_SECONDS", _safe_float(posting_cfg.get("nitter_feed_delay_jitter_seconds", 2.5), 2.5)), 0.0)
    instance_delay = _safe_float_min(_read_float_env("NITTER_INSTANCE_DELAY_SECONDS", _safe_float(posting_cfg.get("nitter_instance_delay_seconds", 1.5), 1.5)), 0.0)
    instance_jitter = _safe_float_min(_read_float_env("NITTER_INSTANCE_DELAY_JITTER_SECONDS", _safe_float(posting_cfg.get("nitter_instance_delay_jitter_seconds", 2.0), 2.0)), 0.0)
    return feed_delay, feed_jitter, instance_delay, instance_jitter

def _feed_attempt_config(feed_url: str) -> tuple[int, int, float, int]:
    settings_cfg = load_config("settings")
    posting_cfg = settings_cfg.get("posting", {}) if isinstance(settings_cfg, dict) else {}
    is_nitter = _is_nitter_feed(feed_url)
    if is_nitter:
        fetch_attempts = _safe_int_min(_read_int_env("NITTER_FEED_FETCH_ATTEMPTS", _safe_int(posting_cfg.get("nitter_feed_fetch_attempts", 3), 3)), 1, 1)
        http_attempts = _safe_int_min(_read_int_env("NITTER_HTTP_ATTEMPTS", _safe_int(posting_cfg.get("nitter_http_attempts", 3), 3)), 1, 1)
        base_wait = _safe_float_min(_read_float_env("NITTER_HTTP_BASE_WAIT_SECONDS", _safe_float(posting_cfg.get("nitter_http_base_wait_seconds", 2.5), 2.5)), 0.1)
        timeout = _safe_int_min(_read_int_env("NITTER_HTTP_TIMEOUT_SECONDS", _safe_int(posting_cfg.get("nitter_http_timeout_seconds", 25), 25)), 5, 1)
        return fetch_attempts, http_attempts, base_wait, timeout
    fetch_attempts = _safe_int_min(_read_int_env("FEED_FETCH_ATTEMPTS", _safe_int(posting_cfg.get("feed_fetch_attempts", 1), 1)), 1, 1)
    http_attempts = _safe_int_min(_read_int_env("FEED_HTTP_ATTEMPTS", _safe_int(posting_cfg.get("feed_http_attempts", 3), 3)), 1, 1)
    base_wait = _safe_float_min(_read_float_env("FEED_HTTP_BASE_WAIT_SECONDS", _safe_float(posting_cfg.get("feed_http_base_wait_seconds", 1.5), 1.5)), 0.1)
    timeout = _safe_int_min(_read_int_env("FEED_HTTP_TIMEOUT_SECONDS", _safe_int(posting_cfg.get("feed_http_timeout_seconds", 20), 20)), 5, 1)
    return fetch_attempts, http_attempts, base_wait, timeout

def _sleep_between_feeds(feed_name: str, base_delay: float, jitter: float, is_nitter: bool = False) -> None:
    if _is_test_mode(): return
    total_sleep = base_delay + (random.uniform(0, jitter) if jitter > 0 else 0.0)
    if is_nitter:
        nitter_delay, nitter_jitter, _, _ = _nitter_delay_config()
        total_sleep += nitter_delay + (random.uniform(0, nitter_jitter) if nitter_jitter > 0 else 0.0)
    if total_sleep <= 0: return
    log(f"Feed delay: {feed_name} icin {total_sleep:.2f}s bekleniyor{' (nitter ek bekleme dahil)' if is_nitter else ''}")
    time.sleep(total_sleep)

def _sleep_between_instances(feed_name: str, host: str) -> None:
    """Ayni feed icin bir sonraki instance'a gecmeden once bekle (ban korumasi)."""
    if _is_test_mode(): return
    _, _, base_delay, jitter = _nitter_delay_config()
    total_sleep = base_delay + (random.uniform(0, jitter) if jitter > 0 else 0.0)
    if total_sleep <= 0: return
    log(f"Nitter instance delay: {feed_name} -> {host} istegi oncesi {total_sleep:.2f}s bekleniyor")
    time.sleep(total_sleep)

# ── NITTER INSTANCE FAILOVER ─────────────────────────────────────────────────

_NITTER_RSS_ACCEPT = "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.7"

def _log_nitter_pool_once(candidate_count: int) -> None:
    """Ilk nitter feed'inde havuz/rotasyon bilgisini bir kez loglar."""
    mode = _nitter_rotation_mode()
    if _rotation_state.get("logged_mode"): return
    _rotation_state["logged_mode"] = mode
    pool = _nitter_instance_hosts()
    log(f"Nitter instance havuzu: {len(pool)} instance, rotasyon={mode}, feed basina max aday={candidate_count}")
    summary = _nitter_health_summary()
    if summary:
        log(f"Nitter instance saglik durumu: {summary}")

def _fetch_nitter_feed_response(feed_url: str, feed_name: str, timeout: int, http_attempts: int, http_base_wait: float):
    """Nitter feed'ini instance failover + rotasyon ile cekmeye calisir.

    Public instance'larin cogu 2026 itibariyle kapali, rate-limit'li ya da bot
    challenge (Anubis/Cloudflare) arkasinda. Bu yuzden:
      * adaylar havuzdan ROTASYONLA secilir (sequential round-robin / random),
        boylece yuk tek instance'a yigilmaz,
      * emekli instance'lar (nitter.cf, nitter.net, xcancel.com...) hic denenmez,
      * instance'lar arasina jitter'li bekleme konur,
      * 403/429/bot-challenge/RSS-kapali gorulen instance gecici olarak
        devre disi birakilir (circuit breaker, data/nitter_health.json),
      * ENTRY DONDUREN ilk instance kabul edilir.

    Donus: requests.Response (entry'li ya da bos). Tum adaylar HTTP hatasi
    verirse son hata raise edilir (mevcut hata akisi yakalar).
    """
    candidates = _nitter_candidate_urls(feed_url)
    _log_nitter_pool_once(len(candidates))
    failover_timeout = _safe_int_min(_read_int_env("NITTER_FAILOVER_TIMEOUT_SECONDS", min(timeout, 15)), 5, 5)
    rotation_mode = _nitter_rotation_mode()
    last_empty_response = None
    last_exc: Exception | None = None
    attempted = 0

    for idx, candidate_url in enumerate(candidates):
        host = _normalize_instance_host(urlparse(candidate_url).netloc)
        if attempted > 0:
            # Ayni feed icin instance degistirirken bekleme: ardisik istekler
            # tek instance'a ya da arka arkaya baska instance'lara yigilmasin.
            _sleep_between_instances(feed_name, host)
        attempted += 1
        # Ilk aday icin kisitli tekrar denemesi yeter; digerleri icin tek deneme
        # (tekrar denemeleri zaten instance failover ustleniyor).
        attempts = max(1, min(http_attempts, 2)) if idx == 0 else 1
        response = None
        try:
            response = _request_with_retry(
                candidate_url, timeout=failover_timeout, attempts=attempts,
                base_wait_seconds=http_base_wait, extra_headers={"Accept": _NITTER_RSS_ACCEPT}
            )
        except requests.exceptions.HTTPError as exc:
            failed_response = getattr(exc, "response", None)
            status_code = getattr(failed_response, "status_code", None)
            body = ""
            try:
                body = (getattr(failed_response, "text", "") or "")[:2000]
            except Exception:
                body = ""
            reason = _detect_nitter_block_reason(body, status_code) or f"http_{status_code or 'error'}"
            blocked = _should_block_nitter_instance(reason)
            state = _record_nitter_instance_result(host, success=False, reason=reason, status_code=status_code, blocked=blocked)
            last_exc = exc
            log(
                f"Nitter failover ({idx + 1}/{len(candidates)}) {feed_name}: {host} HTTP {status_code} -> {reason}"
                f" (durum={state}), siradaki instance deneniyor", "WARNING"
            )
            continue
        except Exception as exc:
            last_exc = exc
            state = _record_nitter_instance_result(host, success=False, reason=type(exc).__name__.lower())
            if idx < len(candidates) - 1:
                log(
                    f"Nitter failover ({idx + 1}/{len(candidates)}) {feed_name}: {host} erisilemedi ({type(exc).__name__}, durum={state}),"
                    f" siradaki instance deneniyor", "WARNING"
                )
            continue

        status_code = getattr(response, "status_code", None)
        body_preview = ""
        try:
            body_preview = (getattr(response, "content", b"") or b"")[:4096].decode("utf-8", errors="ignore")
        except Exception:
            body_preview = ""

        # HTTP 200 ama govde challenge/rate-limit sayfasi olabilir (Anubis, Cloudflare,
        # "Instance has no auth tokens", "XCancel service is suspended" ...).
        block_reason = _detect_nitter_block_reason(body_preview, status_code)
        if block_reason:
            blocked = _should_block_nitter_instance(block_reason)
            state = _record_nitter_instance_result(host, success=False, reason=block_reason, status_code=status_code, blocked=blocked)
            last_exc = None
            log(
                f"Nitter failover ({idx + 1}/{len(candidates)}) {feed_name}: {host} yanit verdi ama kullanilamaz"
                f" ({block_reason}, durum={state}), siradaki instance deneniyor", "WARNING"
            )
            continue

        probe = None
        try:
            probe = feedparser.parse(response.content)
        except Exception:
            probe = None
        if probe is not None and probe.entries:
            state = _record_nitter_instance_result(host, success=True, reason="ok")
            log(
                f"Nitter failover BASARILI: {feed_name} -> {host} uzerinden {len(probe.entries)} entry"
                f" (aday {idx + 1}/{len(candidates)}, rotasyon={rotation_mode}, durum={state})"
            )
            return response

        # Instance ayakta ama bu kullanici icin entry yok (RSS kapali / hesap bulunamadi).
        _record_nitter_instance_result(host, success=False, reason="empty_feed")
        last_empty_response = response
        last_exc = None
        log(
            f"Nitter failover ({idx + 1}/{len(candidates)}) {feed_name}: {host} bos feed/RSS kapali,"
            f" siradaki instance deneniyor", "WARNING"
        )

    if last_empty_response is not None:
        # En az bir instance yanit verdi ama entry yok -> ana akis 'no_entries' raporlar
        log(f"Nitter: {feed_name} icin hicbir instance entry dondurmedi (denenen={attempted})", "WARNING")
        return last_empty_response
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Nitter failover: {feed_name} icin tum instance'lar basarisiz")

# ── ANA FEED ÇEKME ────────────────────────────────────────────────────────────

def fetch_all_feeds() -> tuple[list[dict], dict]:
    sources_cfg = load_config("sources")
    feeds = sources_cfg.get("feeds", []) if isinstance(sources_cfg, dict) else []
    if not feeds:
        log("No feeds found in sources.json", "ERROR")
        return [], {}

    all_articles = []
    source_health = {}
    now_iso = get_turkey_now().isoformat()
    # X HTML birincil toplayici: handle basina CALISMA BASINA BIR istek
    # (ayni handle iki feed'te gecse bile tekrar istek atilmaz).
    x_html_cache: dict = {}

    settings_cfg = load_config("settings")
    images_cfg = settings_cfg.get("images", {}) if isinstance(settings_cfg, dict) else {}
    news_cfg = settings_cfg.get("news", {}) if isinstance(settings_cfg, dict) else {}

    max_articles_per_source = _safe_int_min(news_cfg.get("max_articles_per_source", 25), 25, 1)
    enable_fetch_article_image_scrape = _coerce_bool(images_cfg.get("enable_fetch_article_image_scrape", False), False)
    enable_fetch_article_image_scrape = _read_bool_env("ENABLE_FETCH_ARTICLE_IMAGE_SCRAPE", enable_fetch_article_image_scrape)
    max_candidates_per_article = _safe_int_min(images_cfg.get("max_candidates_per_article", 8), 8, 1)
    max_article_scrapes_per_feed = _safe_int_min(images_cfg.get("max_article_scrapes_per_feed", 6), 6, 0)

    delay_base, delay_jitter = _feed_delay_config()

    for feed_idx, feed_info in enumerate(feeds):
        feed_url = str(feed_info.get("url", "") or "").strip()
        feed_name = str(feed_info.get("name", "Unknown") or "Unknown").strip()
        feed_priority = str(feed_info.get("priority", "medium") or "medium").strip().lower()
        feed_language = str(feed_info.get("language", "tr") or "tr").strip().lower()
        feed_can_scrape = _coerce_bool(feed_info.get("can_scrape_image", True), True)
        feed_enabled = _coerce_bool(feed_info.get("enabled", True), True)

        if not feed_enabled:
            source_health[feed_name] = {"status": "disabled", "count": 0, "detail": "disabled", "attempts": 0}
            continue
        if not feed_url:
            source_health[feed_name] = {"status": "error", "count": 0, "detail": "empty_url", "attempts": 0}
            continue

        fetch_attempts, http_attempts, http_base_wait, timeout = _feed_attempt_config(feed_url)
        is_nitter_feed = _is_nitter_feed(feed_url)
        if is_nitter_feed:
            # Tekrar denemeleri instance failover ustlendigi icin ayni
            # instance'a defalarca istek atmak yerine tek gecis yapilir.
            fetch_attempts = 1

        if feed_idx > 0:
            _sleep_between_feeds(feed_name, delay_base, delay_jitter, is_nitter=is_nitter_feed)

        # ── X HTML birincil kaynak (PR #23) ─────────────────────────────────
        # Nitter feed'leri icin once hesabin kendi X profili HTML'i istenir;
        # handle basina calismada tek istek (x_html_cache). HTML basarili ve
        # yapilsal gecerliyse Nitter istegi hic atilmaz; degilse mevcut
        # Nitter RSS failover akisi aynen devam eder.
        html_handle = ""
        html_outcome = None
        if is_nitter_feed and x_html_primary_enabled():
            html_handle = extract_x_handle(feed_url)
            if html_handle:
                cache_key = html_handle.lower()
                if cache_key in x_html_cache:
                    html_outcome = x_html_cache[cache_key]
                else:
                    html_outcome = fetch_x_timeline(
                        html_handle, timeout=timeout,
                        base_wait_seconds=http_base_wait,
                    )
                    x_html_cache[cache_key] = html_outcome
                if html_outcome.ok:
                    log(
                        f"X HTML basarili: @{html_handle} -> {len(html_outcome.tweets)} gonderi"
                        f" ({feed_name}); Nitter istegi atlandi"
                    )
                elif html_outcome.structure_suspected:
                    log(
                        f"X HTML yapi suphesi: @{html_handle} -> {html_outcome.detail}"
                        f" ({feed_name}); Nitter failover'a geciliyor", "WARNING"
                    )
                else:
                    log(
                        f"X HTML erisim hatasi: @{html_handle} -> {html_outcome.detail}"
                        f" ({feed_name}); Nitter failover'a geciliyor", "WARNING"
                    )

        last_error_detail = ""
        final_entry_count = 0
        success = False
        attempt_used = 0
        feed_instance = ""
        html_built_count = 0

        for feed_attempt in range(1, fetch_attempts + 1):
            attempt_used = feed_attempt
            try:
                if html_outcome is not None and html_outcome.ok:
                    # HTML birincil basarili: ayni kaynak icin Nitter istegi YOK.
                    html_articles = build_articles_from_tweets(
                        html_outcome.tweets,
                        {**feed_info, "_handle": html_handle},
                        max_articles_per_source, now_iso,
                        max_candidates=max_candidates_per_article,
                    )
                    html_built_count = len(html_articles)
                    if html_articles:
                        all_articles.extend(html_articles)
                        final_entry_count = html_built_count
                        success = True
                        break
                    # Yapilsal olarak gecerli ama gonderi yok: yapi alarmi
                    # uretilmez, kaynak "no_entries" raporlanir.
                    last_error_detail = "x_html_no_tweets"
                    log(f"{feed_name}: X HTML gonderi yok (yapi gecerli)", "INFO")
                    break

                if is_nitter_feed:
                    response = _fetch_nitter_feed_response(feed_url, feed_name, timeout, http_attempts, http_base_wait)
                else:
                    response = _request_with_retry(feed_url, timeout=timeout, attempts=http_attempts, base_wait_seconds=http_base_wait)
                parsed_feed = feedparser.parse(response.content)
                
                if parsed_feed.bozo and not parsed_feed.entries:
                    bozo_msg = str(getattr(parsed_feed, "bozo_exception", "parse error"))[:120]
                    last_error_detail = f"parse_error: {bozo_msg}"
                    log(f"{feed_name}: parse bozuk ({feed_attempt}/{fetch_attempts}) -> {bozo_msg}", "WARNING")
                    if feed_attempt < fetch_attempts:
                        time.sleep(min(2.5, 0.8 * feed_attempt))
                        continue
                    break

                if not parsed_feed.entries:
                    last_error_detail = "no_entries"
                    log(f"{feed_name}: no_entries ({feed_attempt}/{fetch_attempts})", "WARNING" if feed_attempt < fetch_attempts else "INFO")
                    if feed_attempt < fetch_attempts:
                        time.sleep(min(2.0, 0.6 * feed_attempt))
                        continue
                    break

                entry_count = 0
                for entry in parsed_feed.entries:
                    if entry_count >= max_articles_per_source: break

                    title = clean_html(entry.get("title", "")).strip()
                    link = entry.get("link", "")
                    if not title or not link: continue

                    # Nitter instance rotasyonu yapildigi icin ayni tweet her calismada
                    # farkli instance host'undan (bazen http:// olarak) gelir. Link
                    # kanoniklestirilir (x.com) ki duplike tespiti ve posted_news
                    # kayitlari instance'a bagimli olmasin; nitter sayfasi ayrica
                    # saklanir ki gorsel/metin scrape'i hala nitter uzerinden yuruyebilsin.
                    canonical_link, nitter_page_url = _canonicalize_nitter_link(link)
                    canonical_link = canonical_link or link
                    served_instance = _normalize_instance_host(urlparse(link).netloc) if _is_nitter_url(link) else ""

                    summary_raw = entry.get("summary", "") or entry.get("description", "") or ""
                    if is_nitter_feed:
                        # Nitter alintilari blockquote'a koyar; ana metni/bağlantıları koru.
                        summary_soup = BeautifulSoup(summary_raw, "html.parser")
                        for quoted_post in summary_soup.find_all("blockquote"):
                            quoted_post.decompose()
                        summary = clean_html(str(summary_soup)).strip()
                    else:
                        summary = clean_html(summary_raw).strip()
                    if len(summary) < 10: summary = ""

                    rss_image_url = _extract_image_from_entry(entry)
                    normalized_rss_image = _normalize_image_url(rss_image_url, nitter_page_url or link) if rss_image_url else ""

                    article_image_candidates = []
                    
                    # v9.0 HIZLANDIRMA: Fetch asamasinda makale scrape tamamen devre disi birakildi.
                    # if feed_can_scrape and effective_scrape and scraped_in_feed < max_article_scrapes_per_feed:
                    #     article_image_candidates = extract_images_from_article(link, max_candidates=max_candidates_per_article)
                    #     scraped_in_feed += 1

                    if normalized_rss_image:
                        rss_variants = _thumbnail_to_original_variants(normalized_rss_image)
                        for rss_item in reversed(rss_variants):
                            if rss_item in article_image_candidates:
                                article_image_candidates.remove(rss_item)
                        article_image_candidates = rss_variants + article_image_candidates

                    raw_candidate_count = len(article_image_candidates)
                    deduped_candidates = []
                    seen_candidate_keys = set()
                    for c in article_image_candidates:
                        if not c: continue
                        c_key = _candidate_key(c)
                        if c_key in seen_candidate_keys: continue
                        seen_candidate_keys.add(c_key)
                        deduped_candidates.append(c)
                        if len(deduped_candidates) >= max_candidates_per_article: break
                    article_image_candidates = deduped_candidates

                    primary_image = article_image_candidates[0] if article_image_candidates else (normalized_rss_image or rss_image_url)

                    status_match = re.search(r"/([^/]+)/status/(\d+)(?:/|$)", urlparse(canonical_link).path)
                    status_id = status_match.group(2) if status_match else ""
                    x_account = status_match.group(1) if status_match else ""
                    published, verified_published = _feed_publication_dates(entry)
                    article = {
                        "title": title,
                        "link": canonical_link,
                        "status_id": status_id,
                        "x_account": x_account,
                        "x_account_info": ({"handle": x_account} if x_account else {}),
                        "nitter_url": nitter_page_url or "",
                        "source_instance": served_instance,
                        "published": published,
                        "summary": summary,
                        "image_url": primary_image or "",
                        "rss_image_url": normalized_rss_image or rss_image_url or "",
                        "image_candidates": article_image_candidates,
                        "image_source": ("article" if article_image_candidates and (not normalized_rss_image or article_image_candidates[0] != normalized_rss_image) else ("rss" if primary_image else "none")),
                        "source_name": feed_name,
                        "source_priority": feed_priority,
                        "language": feed_language,
                        "can_scrape_image": feed_can_scrape,
                        "trend_count": 1,
                        "trend_bonus": 0,
                        "topic_fingerprint": generate_topic_fingerprint(title),
                    }
                    if verified_published and not is_nitter_feed:
                        # Existing cache alias: explicit RSS/Atom publication only.
                        # Updated fallback stays in published and cannot overwrite.
                        article["published_at"] = verified_published
                    all_articles.append(article)
                    entry_count += 1
                    if served_instance and not feed_instance:
                        feed_instance = served_instance

                final_entry_count = entry_count
                success = True
                break

            except Exception as exc:
                last_error_detail = f"unknown_error: {str(exc)[:120]}"
                log(f"{feed_name}: unknown_error ({feed_attempt}/{fetch_attempts}) -> {exc}", "WARNING")

            if feed_attempt < fetch_attempts:
                pause = min(3.5, 0.9 * feed_attempt)
                time.sleep(pause)

        if success:
            health_entry = {"status": "ok", "count": final_entry_count, "detail": "", "attempts": attempt_used, "instance": feed_instance}
        elif last_error_detail in ("no_entries", "x_html_no_tweets"):
            # HTML gecerli ama gonderi yok da "no_entries" sayilir; yapi alarmi uretilmez.
            detail = "Feed has no entries" if last_error_detail == "no_entries" else "X HTML: no tweets"
            health_entry = {"status": "no_entries", "count": 0, "detail": detail, "attempts": attempt_used, "instance": feed_instance}
        else:
            detail = last_error_detail or "fetch_failed"
            health_entry = {"status": "error", "count": 0, "detail": detail, "attempts": attempt_used, "instance": feed_instance}

        # HTML durumu her durumda kaynak saglik kaydinda gorunur kalir:
        # HTML basarisizligi Nitter basarili olsa bile gizlenmez (PR #23).
        html_health = build_html_health(
            html_outcome, html_handle, built_count=html_built_count,
            nitter_success=success, nitter_count=final_entry_count,
            nitter_detail=last_error_detail,
        )
        if html_health:
            health_entry["html"] = html_health
        source_health[feed_name] = health_entry

    return all_articles, source_health

# ── FİLTRELEME & TREND ────────────────────────────────────────────────────────

# Nitter'in açık yanıt işaretleri; metin içindeki @mention veya sıradan alıntı değil.
_REPLY_PREFIX = re.compile(r"^\s*(?:r\s+to|in\s+reply\s+to)\s+@[a-z0-9_]{1,15}(?![a-z0-9_])", re.IGNORECASE)
_SHORT_EXCLUDE_WORDS = {"ram", "cpu", "gpu", "rtx", "rx"}
_OCCURRENCE_SCOPED_INCLUDES = frozenset({
    "fsd", "ram 1500", "nvidia drive thor", "araç ötv", "otomobil ötv",
    "oto ötv", "ötv matrah", "ötv dilim", "ötv indirim", "ötv zam",
    # "pil" ve "mg" kısa/genel alt dizelerdir: yalnızca aşağıdaki kontrollü
    # kalıplarla eşleşir (pilav/pilot/piliç, 100 mg gibi eşleşmeler elenir).
    "pil", "mg",
    # "motorin" (dizel yakıt) "motor" alt dizesini taşır; yalnızca "motor"
    # kontrolünde yakıt kelimesi maskelenir (aşağıdaki _MOTORIN_PATTERN).
    "motor",
})
# Dizel yakıt "motorin" ve çekimleri (motorine, motorini, motorinin,
# motorin'in ...). "motor" anahtar kelimesi değerlendirilirken bu kelime
# maskelenir; motor/otomobil motoru haberleri etkilenmez.
_MOTORIN_PATTERN = re.compile(r"(?<![a-z0-9])motorin(?:['’]?[a-z]{0,8})")
# "pil" substring'i pilav/pilot/piliç gibi kelimeleri de yakalar; yalnızca
# kontrollü Türkçe çekimler tam kelime olarak kabul edilir.
_PIL_INFLECTIONS = (
    "pil", "pili", "pilin", "pile", "pilde", "pilden", "pille",
    "piller", "pilleri", "pillerin", "pillere", "pillerde", "pillerden",
    "pillerle", "pilimiz", "pilimizi", "pillerimiz",
)
_PIL_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(re.escape(term) for term in _PIL_INFLECTIONS) + r")(?![a-z0-9])"
)
# "mg" tek başına marka kanıtı değildir (mg = miligram). Yalnızca açık
# marka/model bağlamı MG Motor olarak kabul edilir. Sayısal modeller bitişik
# yazılır (MG4, MG5); "500 mg 4 doz" gibi dozaj metinleri eşleşmez.
_MG_BRAND = re.compile(
    r"(?<![a-z0-9])mg(?:[1-9](?![a-z0-9])|[\s-]+(?:motor|zs|hs|cyberster|marvel\s*r)(?![a-z0-9]))"
)
_FSD_VEHICLE_ANCHORS = _GATE_VEHICLE_NOUN_FORMS + (
    # "arac" çekimleri yukarıda ortak listede. "otomobil"/"araba" için de
    # Gate'in joker wildcard desteğiyla aynı Türkçe biçimler korunur.
    "otomobil", "otomobili", "otomobile", "otomobilde", "otomobilden",
    "otomobille", "otomobiller", "otomobilleri", "otomobillerde",
    "otomobillerden", "otomobillerin", "otomobillerle",
    "araba", "arabayi", "arabaya", "arabada", "arabadan", "arabayla",
    "arabalar", "arabalari", "arabalara", "arabalarda", "arabalardan",
    "arabalarin", "arabalarla",
    "otomotiv", "vehicle", "automobile",
    "car", "truck", "suv", "sedan", "hatchback", "crossover",
    "toyota", "bmw", "mercedes", "volkswagen", "vw", "audi", "ford",
    "renault", "fiat", "hyundai", "kia", "honda", "tesla", "byd",
    "togg", "volvo", "peugeot", "citroen", "opel", "skoda", "mazda",
    "nissan", "mitsubishi", "porsche", "ferrari", "lamborghini", "cupra",
    "dacia", "chery", "geely", "jetour", "omoda", "leapmotor", "lexus",
)
_VEHICLE_ANCHOR_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(re.escape(anchor) for anchor in _FSD_VEHICLE_ANCHORS)
    + r")(?![a-z0-9])"
)
_INSURANCE_WORD = re.compile(r"\b(?:sigorta\w*|kasko\w*)", re.IGNORECASE)
_INSURANCE_AD_CTA = re.compile(
    r"\b(?:(?:fiyat\s+)?teklif(?:i|ini|inizi)?\s+al(?:ın|in|ınız|iniz)?|"
    r"satın\s+al(?:ın|in|ınız|iniz)?|başvur(?:un|unuz)?|tıkla(?:yın|yınız)?)\b",
    re.IGNORECASE,
)


def _keyword_normalize(value: str) -> str:
    # Keep the existing Turkish I handling and normalize dash variants for
    # hard-exclusion phrase checks; no semantic/fuzzy matching is introduced.
    text = _turkish_lower(str(value or "")).replace("i\u0307", "i")
    return re.sub(r"[‐‑‒–—―−]", "-", text)


def _span_is_exempt(match: re.Match, spans: list[tuple[int, int]]) -> bool:
    return any(start <= match.start() and match.end() <= end for start, end in spans)


def _contains_any_nonexempt_short_exclusion(text: str, keyword: str) -> bool:
    pattern = re.compile(r"(?<!\w)" + re.escape(keyword) + r"(?!\w)")
    matches = list(pattern.finditer(text))
    if not matches:
        return False

    exception_patterns = []
    if keyword == "ram":
        exception_patterns = [re.compile(r"(?<!\w)ram[\s-]*1500(?![a-z0-9])")]
    elif keyword == "rx":
        exception_patterns = [re.compile(r"(?<!\w)lexus\s+rx(?:\s*-?\s*350h)?(?![a-z0-9])")]
    elif keyword in {"gpu", "cpu"}:
        exception_patterns = [
            re.compile(r"(?<!\w)nvidia\s+drive\s+thor\s+" + re.escape(keyword) + r"(?!\w)")
        ]
    allowed_spans = [
        match.span()
        for exception_pattern in exception_patterns
        for match in exception_pattern.finditer(text)
    ]
    return any(not _span_is_exempt(match, allowed_spans) for match in matches)


def _has_vehicle_anchor(text: str) -> bool:
    """Araç adı, gövde tipi veya açık marka bağlamı arar (MG tek başına hariç)."""
    return bool(_VEHICLE_ANCHOR_PATTERN.search(text) or _MG_BRAND.search(text))


def _matches_vehicle_fsd_anchor(text: str) -> bool:
    if not re.search(r"(?<!\w)fsd(?!\w)", text):
        return False
    # FSD is ambiguous outside vehicles. Only a vehicle noun/body type or a
    # known automotive brand can anchor this exception; another broad include
    # such as "battery" or "software" is not sufficient. "mg" alone is a unit
    # (milligram), so only explicit MG brand/model context counts.
    return _has_vehicle_anchor(text)


def _matches_vehicle_otv(text: str) -> bool:
    # These scoped include terms target vehicle tax, not fuel/tobacco/alcohol
    # excise news. Check context around the same ÖTV occurrence so an unrelated
    # vehicle mention elsewhere in the article cannot whitelist it.
    vehicle = r"(?:arac\w{0,12}|otomobil\w{0,12}|oto)"
    tax_action = r"(?:matrah\w{0,10}|dilim\w{0,10}|indirim\w{0,10}|zam\w{0,6})"
    non_vehicle_tax = re.compile(
        r"(?<!\w)(?:akaryakit|benzin|motorin|fuel|tutun|sigara|alkol|alkollu)(?!\w)"
    )
    for match in re.finditer(r"(?<!\w)otv(?!\w)", text):
        context = text[max(0, match.start() - 60):match.end() + 60]
        if non_vehicle_tax.search(context):
            continue
        if re.search(r"(?<!\w)" + vehicle + r"\s+(?:icin\s+)?otv(?!\w)", context):
            return True
        # "ÖTV matrahı/dilimi/indirimi/zammı" tek başına otomotiv kanıtı
        # değildir (akaryakıt, tütün, alkol ÖTV haberleri de aynı kalıbı
        # kullanır). Aynı bağlamda araç çapası aranır.
        if re.search(r"(?<!\w)otv\s+" + tax_action + r"(?!\w)", context) and _has_vehicle_anchor(context):
            return True
    return False


def apply_keyword_filter(articles: list[dict]) -> list[dict]:
    keywords_cfg = load_config("keywords")
    if not isinstance(keywords_cfg, dict):
        keywords_cfg = {}
    include_keywords = keywords_cfg.get("include_keywords") or keywords_cfg.get("must_match_any") or []
    exclude_keywords = keywords_cfg.get("exclude_keywords") or keywords_cfg.get("must_not_match") or []

    include_lower = [_keyword_normalize(str(kw).strip()) for kw in include_keywords if str(kw).strip()]
    exclude_lower = [_keyword_normalize(str(kw).strip()) for kw in exclude_keywords if str(kw).strip()]
    short_patterns = [kw for kw in exclude_lower if kw in _SHORT_EXCLUDE_WORDS]
    other_excludes = [kw for kw in exclude_lower if kw not in _SHORT_EXCLUDE_WORDS]
    # "motor" yalnızca yapılandırılmışsa değerlendirilir; kontrol
    # _MOTORIN_PATTERN ile maskelenmiş metin üzerinden yapılır.
    motor_include_configured = "motor" in include_lower

    ram_model = re.compile(r"(?<!\w)ram[\s-]*1500(?![a-z0-9])")
    thor_product = re.compile(r"(?<!\w)nvidia\s+drive\s+thor(?!\w)")
    thor_ai_chip = re.compile(r"(?<!\w)nvidia\s+drive\s+thor\s+yapay\s+zeka\s+cipi(?!\w)")
    nvidia_word = re.compile(r"(?<!\w)nvidia(?!\w)")
    ai_chip_phrase = re.compile(r"(?<!\w)yapay\s+zeka\s+cipi(?!\w)")
    data_center = re.compile(r"(?<!\w)data(?:[\s-]*center)(?!\w)")

    passed = []
    for article in articles:
        title = str(article.get("title") or "")
        summary = str(article.get("summary") or "")
        if _REPLY_PREFIX.match(title) or _REPLY_PREFIX.match(summary):
            continue
        text = _keyword_normalize(f"{title} {summary}")
        match_text = text.translate(_TR_MAP)
        # "motorin" (dizel yakıt) "motor" alt dizesini taşıdığı için yalnızca
        # "motor" kontrolünde maskelenir; diğer tüm eşleşmeler değişmez.
        motor_text = _MOTORIN_PATTERN.sub(" ", match_text)
        if _INSURANCE_WORD.search(text) and _INSURANCE_AD_CTA.search(text):
            continue

        fsd_present = bool(re.search(r"(?<!\w)fsd(?!\w)", match_text))
        if fsd_present and not _matches_vehicle_fsd_anchor(match_text):
            continue

        excluded = False
        for keyword in short_patterns:
            if _contains_any_nonexempt_short_exclusion(match_text, keyword):
                excluded = True
                break
        if excluded:
            continue

        # Occurrence-scoped product exceptions. A second occurrence outside
        # the exact model/product phrase remains a hard exclusion.
        nvidia_exemptions = [m.span() for m in thor_product.finditer(match_text)]
        if any(not _span_is_exempt(m, nvidia_exemptions) for m in nvidia_word.finditer(match_text)):
            continue

        ai_chip_exemptions = [m.span() for m in thor_ai_chip.finditer(match_text)]
        if any(not _span_is_exempt(m, ai_chip_exemptions) for m in ai_chip_phrase.finditer(match_text)):
            continue
        if data_center.search(match_text):
            continue

        # All other configured exclusions keep their existing hard behavior.
        if any(
            keyword not in {"nvidia", "yapay zeka çipi", "yapay zeka cipi", "data center", "data-center", "datacenter"}
            and keyword in text
            for keyword in other_excludes
        ):
            continue

        ordinary_includes = [
            keyword for keyword in include_lower
            if keyword not in _OCCURRENCE_SCOPED_INCLUDES
        ]
        has_include = any(keyword in text for keyword in ordinary_includes)
        if not has_include and ram_model.search(text):
            has_include = True
        if not has_include and thor_product.search(text):
            has_include = True
        if not has_include and _matches_vehicle_fsd_anchor(match_text):
            has_include = True
        if not has_include and _matches_vehicle_otv(match_text):
            has_include = True
        if not has_include and motor_include_configured and "motor" in motor_text:
            has_include = True
        if not has_include and _PIL_PATTERN.search(match_text):
            has_include = True
        if not has_include and _MG_BRAND.search(match_text):
            has_include = True
        if not has_include and re.search(r"(?<!\w)lexus(?!\w)", text):
            has_include = True
        if include_lower and not has_include:
            continue
        passed.append(article)
    return passed

def _apply_time_filter_with_hours(articles: list[dict], max_age_hours: int, use_smart_cutoff: bool) -> tuple[list[dict], datetime]:
    max_age_hours = max(1, _safe_int(max_age_hours, 12))
    now_utc = datetime.now(timezone.utc)
    max_cutoff_utc = now_utc - timedelta(hours=max_age_hours)

    if _is_test_mode() or not use_smart_cutoff:
        cutoff_utc = max_cutoff_utc
    else:
        posted_data = get_posted_news()
        # AKILLI CUTOFF DUZELTMESI: Kesme noktasi eskiden last_check_time'a
        # (her calismada guncellenir) bagliydi. Bot calisma basina sadece
        # 1 haber paylastigi icin, ayni saat diliminde cikan diger taze
        # haberler 'zaten goruldu' sayilip bir sonraki calismada pencere
        # disinda kaliyor ve bir daha ASLA paylasilamiyordu (kayip aday).
        # Simdi kesme noktasi son PAYLASIM zamanina bagli: paylasim yapilmayan
        # saatlerde pencere otomatik genisler ve kacan haberler tekrar
        # degerlendirmeye girer. Zaten paylasilmis olanlari is_already_posted
        # ve duplike filtreleri engeller, tekrar paylasimi olmaz.
        anchor = get_last_post_time(posted_data)
        anchor_name = "last_post"
        if anchor is None:
            anchor = get_last_check_time(posted_data)
            anchor_name = "last_check"
        # Grace (dakika): paylasilan haberden GRACE kadar once yayinlanmis
        # haberler tekrar degerlendirmeye girebilsin. Bot calisma basina
        # tek haber paylastigi icin ayni saat diliminde cikan diger haberler
        # yarista kaybediyordu; 90dk'lik grace, birlikte gelen haber
        # dalgasinin sonraki calismalarda paylasilmasini saglar.
        settings_cfg = load_config("settings")
        news_cfg = settings_cfg.get("news", {}) if isinstance(settings_cfg, dict) else {}
        grace_minutes = _safe_int_min(
            _read_int_env("NEWS_SMART_CUTOFF_GRACE_MINUTES", _safe_int(news_cfg.get("smart_cutoff_grace_minutes", 90), 90)),
            90, 0,
        )
        smart_cutoff_utc = (anchor - timedelta(minutes=grace_minutes)).astimezone(timezone.utc)
        cutoff_utc = max(smart_cutoff_utc, max_cutoff_utc)
        log(f"time_filter anchor: {anchor_name}={anchor.isoformat()} grace={grace_minutes}dk")

    passed = []
    fallback_passed = []
    for article in articles:
        published_str = article.get("published", "")
        if not published_str:
            # Tarih olmayan haberler için fallback: direkt geçir ama logla
            passed.append(article)
            fallback_passed.append(article)
            continue
        try:
            pub_dt = dateutil_parser.parse(published_str)
            if pub_dt.tzinfo is None: pub_dt = pub_dt.replace(tzinfo=timezone.utc)
            if pub_dt < cutoff_utc:
                # Fallback için daha geniş bir pencere kontrolü
                relaxed_cutoff = now_utc - timedelta(hours=max(48, max_age_hours + 12))
                if pub_dt >= relaxed_cutoff:
                    fallback_passed.append(article)
                continue
        except Exception:
            # Parse edilemeyen tarihler için fallback: direkt geçir
            passed.append(article)
            fallback_passed.append(article)
            continue
        passed.append(article)
    
    # Eğer hiç haber geçmediyse ve fallback adayları varsa, onları kullan
    if not passed and fallback_passed:
        log(f"time_filter fallback: {len(fallback_passed)} haber kurtarıldı (tarih yok veya relaxed cutoff)", "WARNING")
        return fallback_passed, max_cutoff_utc
    
    return passed, cutoff_utc

def apply_time_filter(articles: list[dict]) -> list[dict]:
    settings = load_config("settings")
    news_cfg = settings.get("news", {}) if isinstance(settings, dict) else {}
    max_age_hours = _read_int_env("NEWS_MAX_AGE_HOURS", _safe_int(news_cfg.get("max_article_age_hours", 24), 24))
    passed, cutoff_utc = _apply_time_filter_with_hours(articles=articles, max_age_hours=max_age_hours, use_smart_cutoff=True)
    log(f"time_filter: in={len(articles)} out={len(passed)} cutoff={cutoff_utc.isoformat()}")
    return passed

def _article_variant_urls(article: dict) -> list[str]:
    """Adayın `source_variants` kaynak URL'lerini taşıma uygun biçimde döndürür.

    Alan eksik/boş/bozuk tipte ise boş liste döner; akış hata vermeden devam eder.
    """
    variants = article.get("source_variants")
    if not isinstance(variants, (list, tuple)):
        return []
    urls: list[str] = []
    for variant in variants:
        if isinstance(variant, dict):
            url = variant.get("url") or variant.get("link") or ""
        elif isinstance(variant, str):
            url = variant
        else:
            url = ""
        if isinstance(url, str):
            value = url.strip()
            if value and value not in urls:
                urls.append(value)
    return urls


def remove_already_posted(articles: list[dict]) -> list[dict]:
    posted_data = get_posted_news()
    if not posted_data.get("posts", []): return articles
    passed = []
    for article in articles:
        if not is_already_posted(
            article.get("link", ""), article.get("title", ""), posted_data,
            variant_urls=_article_variant_urls(article),
        ):
            passed.append(article)
    return passed

def apply_shared_variant_cooldown_filter(articles: list[dict], metrics: dict | None = None) -> list[dict]:
    settings = load_config("settings")
    news_cfg = settings.get("news", {}) if isinstance(settings, dict) else {}
    cooldown_hours = _read_int_env("SHARED_VARIANT_COOLDOWN_HOURS", _safe_int(news_cfg.get("shared_variant_cooldown_hours", 48), 48))
    if cooldown_hours <= 0:
        if metrics is not None:
            metrics.update(normal_out=len(articles), normal_status="skipped")
        return articles
    posted_data = get_posted_news()
    passed = [article for article in articles if not is_shared_variant_in_cooldown(article.get("link", ""), article.get("title", ""), posted_data, cooldown_hours)]
    log(f"pipeline.shared_variant_cooldown: {len(articles)} -> {len(passed)} (hours={cooldown_hours})")
    if metrics is not None:
        metrics.update(normal_out=len(passed), normal_status="executed", normal_hours=cooldown_hours)
    
    # Fallback: Eğer tüm haberler cooldown yüzünden elendiyse, en eski paylaşımı baz alarak gevşetme yap
    if not passed and articles:
        log(f"shared_variant_cooldown fallback: tum haberler elendi ({len(articles)}), daha eski cooldown'lar kontrol ediliyor", "WARNING")
        relaxed_hours = max(24, cooldown_hours // 2)
        passed_relaxed = [article for article in articles if not is_shared_variant_in_cooldown(article.get("link", ""), article.get("title", ""), posted_data, relaxed_hours)]
        if metrics is not None:
            metrics["internal_relaxed"] = {"status": "executed", "hours": relaxed_hours, "out": len(passed_relaxed)}
        if passed_relaxed:
            log(f"shared_variant_cooldown fallback: {len(passed_relaxed)} haber kurtarıldı (relaxed_hours={relaxed_hours})", "WARNING")
            return passed_relaxed
    
    return passed

def _collect_source_variants(group: list[dict], best: dict) -> list[dict]:
    """Grup kayitlarinin onceki varyantlarini ve dogrudan URL'lerini birlestir.

    Mevcut varyantlar once ele alinir; ayni URL birden cok kez varsa ilk dolu
    baslik/kaynak bilgisi korunur, eksik alanlar sonraki kopyalardan tamamlanir.
    Temsilcinin kendi URL'si varyant listesine girmez.
    """
    best_url = str(best.get("link") or best.get("url") or "").strip()
    candidates = []

    for article in group:
        existing = article.get("source_variants")
        if not isinstance(existing, (list, tuple)):
            continue
        for variant in existing:
            if isinstance(variant, dict):
                url = str(variant.get("url") or variant.get("link") or "").strip()
                title = variant.get("title", "")
                source = variant.get("source") or variant.get("source_name", "")
            else:
                url, title, source = str(variant or "").strip(), "", ""
            if url and url != best_url:
                candidates.append({"url": url, "title": title, "source": source})

    # Kayitlarin kendi URL'leri de kaynagin birer varyantidir; en iyi kaydin
    # kendi URL'si ise ana link olarak zaten temsil edilir.
    for article in group:
        link = str(article.get("link") or article.get("url") or "").strip()
        if link and link != best_url:
            candidates.append({
                "url": link,
                "title": article.get("title", ""),
                "source": article.get("source_name") or article.get("source", ""),
            })

    variants = []
    by_url = {}
    for variant in candidates:
        url = variant["url"]
        if url not in by_url:
            by_url[url] = variant
            variants.append(variant)
            continue
        current = by_url[url]
        for field in ("title", "source"):
            if not current.get(field) and variant.get(field):
                current[field] = variant[field]
    return variants

def remove_duplicates(articles: list[dict], observations=None) -> list[dict]:
    if len(articles) <= 1: return articles
    used = [False] * len(articles)
    groups = []
    for i in range(len(articles)):
        if used[i]: continue
        group = [articles[i]]
        used[i] = True
        for j in range(i + 1, len(articles)):
            if used[j]: continue
            if is_duplicate_article(articles[i], articles[j]):
                group.append(articles[j])
                used[j] = True
        groups.append(group)
    unique = []
    for group in groups:
        best = max(group, key=lambda a: _PRIORITY_ORDER.get(a.get("source_priority", "low"), 0))
        if observations is not None and len(group) > 1:
            try:
                observations.append((best, group))
            except Exception as exc:
                log(f"[NEWS_CACHE] Gozlem toplanamadi: {exc}", "WARNING")
        variants = _collect_source_variants(group, best)
        has_inherited_variants = any(
            isinstance(article.get("source_variants"), (list, tuple)) for article in group
        )
        if variants or has_inherited_variants:
            best["source_variants"] = variants
        unique.append(best)
    return unique

def _detect_trends(articles: list[dict]) -> list[dict]:
    if not articles: return articles
    n = len(articles)
    fps = []
    for article in articles:
        fp = article.get("topic_fingerprint") or generate_topic_fingerprint(article.get("title", ""))
        article["topic_fingerprint"] = fp
        fps.append(fp)
    trend_counts = [1] * n
    for i in range(n):
        for j in range(i + 1, n):
            if not fps[i] or not fps[j]: continue
            if _fingerprint_similarity(fps[i], fps[j]) >= _TREND_FINGERPRINT_THRESHOLD:
                trend_counts[i] += 1
                trend_counts[j] += 1
    for i, article in enumerate(articles):
        count = trend_counts[i]
        article["trend_count"] = count
        bonus = 0
        for min_count, b in _TREND_BONUSES:
            if count >= min_count:
                bonus = b
                break
        article["trend_bonus"] = bonus
    return articles

def _publisher_article_from_cache(item: dict) -> dict:
    """Cache şemasını dönüştür; cache'den gate yetkisi asla devralma."""
    article = dict(item)
    article.pop("observed_source_variants", None)
    for field in (
        "gate_passed", "gate_request_id", "gate_decision", "gate_basis",
        "gate_evidence_quote", "gate_evidence", "gate_validated_at",
    ):
        article.pop(field, None)
    article["link"] = str(item.get("url") or item.get("link") or "")
    article["published"] = str(item.get("published_at") or item.get("published") or "")
    source = str(item.get("source") or item.get("source_name") or "")
    article["source"] = source
    article["source_name"] = str(item.get("source_name") or source)
    text = str(item.get("text") or item.get("summary") or "")
    article["text"] = text
    article["summary"] = str(item.get("summary") or text)
    # News-cache alanlarının geri kalanı (görseller, varyantlar, X kimliği,
    # puanlama ve kaynak ayarları dahil) kopyadaki halleriyle korunur.
    return article


# ── GÖZLEM EŞLEŞTİRME (observed_source_variants) ──────────────────────────────
# Yayın dedup'undan (is_duplicate_article) TAMAMEN AYRI, muhafazakâr eşleştirme.
# Gözlem yalnızca güçlü kanıt sayar; eşikler config'te değildir çünkü gözlem
# yayın kararlarını hiçbir şekilde etkilemez.
_OBS_JACCARD_THRESHOLD = 0.50
_OBS_MIN_COMMON_KEYWORDS = 2
_OBS_MIN_KEYWORD_LENGTH = 3

def _observation_keywords(title: str) -> set:
    """Gözlem için anlamlı başlık kelimeleri.

    Türkçe karakterler normalize edilir; genel ifadeler (durak kelimeler)
    çıkarılır ki yalnızca klişe benzerlikler eşleşme sayılmasın.
    """
    normalized = (title or "").lower().translate(_TR_MAP)
    return {word for word in re.findall(r"[a-z0-9]+", normalized)
            if len(word) >= _OBS_MIN_KEYWORD_LENGTH and word not in _NORMALIZED_STOP_WORDS}

def is_observation_match(article1: dict, article2: dict) -> bool:
    """Gözlem varyantı için muhafazakâr eşleştirme.

    Şartlar (hepsi birlikte sağlanmalı):
      - farklı kaynak VE farklı canonical URL,
      - anlamlı başlık kelimelerinin Jaccard örtüşmesi >= 0.50,
      - en az 2 ortak anlamlı kelime.

    `is_duplicate_article` kullanılmaz; yayın dedup eşikleri (0.45/0.40)
    burada geçerli değildir.
    """
    url1 = canonicalize_url(str(article1.get("url") or article1.get("link") or ""))
    url2 = canonicalize_url(str(article2.get("url") or article2.get("link") or ""))
    if not url1 or not url2 or url1 == url2:
        return False
    source1 = str(article1.get("source_name") or article1.get("source") or "").strip().casefold()
    source2 = str(article2.get("source_name") or article2.get("source") or "").strip().casefold()
    if not source1 or not source2 or source1 == source2:
        return False
    keywords1 = _observation_keywords(str(article1.get("title") or ""))
    keywords2 = _observation_keywords(str(article2.get("title") or ""))
    if not keywords1 or not keywords2:
        return False
    common = keywords1 & keywords2
    if len(common) < _OBS_MIN_COMMON_KEYWORDS:
        return False
    return len(common) / len(keywords1 | keywords2) >= _OBS_JACCARD_THRESHOLD

def _observation_reference_time(article: dict):
    """Cache yaş referansı: önce published_at, yoksa fetched_at (prune ile aynı öncelik)."""
    for field in ("published_at", "fetched_at"):
        value = str(article.get(field) or "").strip()
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    return None

def _observation_within_retention(article: dict) -> bool:
    """Cache'in mevcut yaş/retention sınırı (MAX_AGE_HOURS) içinde mi?

    Doğrulanabilir bir zaman damgası yoksa veya sınır dışıysa gözleme alınmaz;
    sınırsız/eshab haber gözlemi biriktirilmez.
    """
    reference = _observation_reference_time(article)
    if reference is None:
        return False
    cutoff = datetime.now(timezone.utc) - timedelta(hours=MAX_AGE_HOURS)
    return reference >= cutoff

def _build_observation_updates(articles: list[dict], provenance: dict) -> list[tuple]:
    """Doğrulanmış gözlem eşleşmelerinden (cache_key, snapshot, variants) üretir.

    Temsilci, `remove_duplicates` ile aynı öncelik kuralıyla seçilir; her üye
    temsilciyle BİRE bir yeniden doğrulanır. Farklı kaynak/farklı canonical URL
    dışındaki hiçbir eşleşme kaydedilmez.
    """
    updates = []
    used = [False] * len(articles)
    for i, anchor in enumerate(articles):
        if used[i]:
            continue
        group = [anchor]
        used[i] = True
        for j in range(i + 1, len(articles)):
            if used[j]:
                continue
            if is_observation_match(anchor, articles[j]):
                group.append(articles[j])
                used[j] = True
        if len(group) < 2:
            continue
        representative = max(group, key=lambda a: _PRIORITY_ORDER.get(a.get("source_priority", "low"), 0))
        identity = provenance.get(id(representative))
        if not identity:
            continue
        representative_url = canonicalize_url(str(representative.get("link") or representative.get("url") or ""))
        variants = []
        for member in group:
            if member is representative:
                continue
            if not is_observation_match(representative, member):
                continue
            url = str(member.get("link") or member.get("url") or "").strip()
            if not url or canonicalize_url(url) == representative_url:
                continue
            variants.append({
                "url": url,
                "title": member.get("title") or "",
                "source": member.get("source_name") or member.get("source") or "",
            })
        if variants:
            updates.append((*identity, variants))
    return updates

def _collect_observed_variants(articles: list[dict], provenance: dict) -> None:
    """Keyword filtresinden hemen sonra çalışır; yayın adaylarını DEĞİŞTİRMEZ.

    Zaman, yayın geçmişi ve cooldown filtrelerinden bağımsızdır. Cache snapshot
    kontrolü, ortak kilit ve atomik yazma `write_observed_variants` içinde
    korunur; kilit meşguliyeti veya yazma hatası yalnızca gözleme atlanır,
    yayın akışı devam eder.
    """
    if not provenance or len(articles) < 2:
        return
    try:
        fresh = [article for article in articles if _observation_within_retention(article)]
        updates = _build_observation_updates(fresh, provenance)
        if updates:
            write_observed_variants(updates)
    except Exception as exc:
        log(f"[NEWS_CACHE] Gozlem kaydedilemedi: {exc}", "WARNING")


def fetch_and_filter_news() -> tuple[list[dict], dict]:
    articles = []
    provenance = {}
    for item in read_articles():
        article = _publisher_article_from_cache(item)
        articles.append(article)
        if hasattr(item, "cache_key") and hasattr(item, "cache_snapshot"):
            provenance[id(article)] = (item.cache_key, item.cache_snapshot)
    source_health = latest_source_health()
    metrics = {"found": len(articles), "after_keyword": 0, "after_time": 0, "after_posted": 0, "after_shared_variant_cooldown": 0, "after_duplicate": 0,
               "stage_status": {name: "skipped" for name in ("keyword", "time", "posted", "cooldown", "duplicate")}}
    if not articles:
        source_health["_metrics"] = metrics
        return [], source_health
    log(f"pipeline.fetch: {len(articles)}")

    metrics["stage_status"]["keyword"] = "executed"
    articles = apply_keyword_filter(articles)
    metrics["after_keyword"] = len(articles)
    if not articles:
        log("pipeline.keyword: 0")
        source_health["_metrics"] = metrics
        return [], source_health
    log(f"pipeline.keyword: {len(articles)}")

    # Gözlem toplama: keyword filtresinden hemen sonra ve publisher'ın zaman /
    # yayın geçmişi / cooldown filtrelerinden bağımsızdır. Haber nesneleri
    # yalnızca okunur; aday listesi ve sırası değişmez.
    _collect_observed_variants(articles, provenance)

    original_after_keyword = list(articles)
    metrics["stage_status"]["time"] = "executed"
    articles = apply_time_filter(articles)
    if not articles:
        settings = load_config("settings")
        news_cfg = settings.get("news", {}) if isinstance(settings, dict) else {}
        base_hours = _read_int_env("NEWS_MAX_AGE_HOURS", _safe_int(news_cfg.get("max_article_age_hours", 36), 36))
        relaxed_hours = max(base_hours, 48)
        relaxed, relaxed_cutoff = _apply_time_filter_with_hours(articles=original_after_keyword, max_age_hours=relaxed_hours, use_smart_cutoff=False)
        if relaxed:
            log(f"time_filter fallback aktif: {len(original_after_keyword)} -> {len(relaxed)} (hours={relaxed_hours}, cutoff={relaxed_cutoff.isoformat()})", "WARNING")
            articles = relaxed
        else:
            log("pipeline.time: 0 (fallback da bos)")
            source_health["_metrics"] = metrics
            return [], source_health
    metrics["after_time"] = len(articles)
    log(f"pipeline.time: {len(articles)}")

    if not _is_test_mode():
        metrics["stage_status"]["posted"] = "executed"
        before_posted = len(articles)
        articles = remove_already_posted(articles)
        log(f"pipeline.posted: {before_posted} -> {len(articles)}")
        metrics["after_posted"] = len(articles)
        cooldown_input = list(articles)
        before_cooldown = len(cooldown_input)
        cooldown_metrics = {"input": before_cooldown, "normal_status": "skipped", "normal_out": None,
                            "internal_relaxed": {"status": "skipped"}, "outer_relaxed": {"status": "skipped"}, "final_out": None}
        metrics["cooldown"] = cooldown_metrics
        metrics["stage_status"]["cooldown"] = "executed"
        articles = apply_shared_variant_cooldown_filter(cooldown_input, cooldown_metrics)
        # Fallback: Eğer cooldown tüm haberleri elerse, relaxed modda tekrar dene
        if not articles and before_cooldown > 0:
            log(f"pipeline.shared_variant_cooldown exhausted candidates: {before_cooldown} -> 0, relaxed fallback deneniyor", "WARNING")
            relaxed_cooldown_hours = max(24, _read_int_env("SHARED_VARIANT_COOLDOWN_HOURS", 48) // 2)
            posted_data = get_posted_news()
            passed_relaxed = [article for article in cooldown_input if not is_shared_variant_in_cooldown(article.get("link", ""), article.get("title", ""), posted_data, relaxed_cooldown_hours)]
            cooldown_metrics["outer_relaxed"] = {"status": "executed", "hours": relaxed_cooldown_hours, "out": len(passed_relaxed)}
            if passed_relaxed:
                log(f"shared_variant_cooldown relaxed fallback: {len(passed_relaxed)} haber kurtarıldı (hours={relaxed_cooldown_hours})", "WARNING")
                articles = passed_relaxed
            else:
                cooldown_metrics["final_out"] = 0
                metrics["after_shared_variant_cooldown"] = 0
                source_health["_metrics"] = metrics
                return [], source_health
        cooldown_metrics["final_out"] = len(articles)
        metrics["after_shared_variant_cooldown"] = len(articles)

    metrics["stage_status"]["duplicate"] = "executed"
    before_dup = len(articles)
    # Gözlem bu aşamada toplanmaz: gözlem, keyword filtresinden sonra ve
    # is_duplicate_article'dan bağımsız olarak yukarıda kaydedildi.
    articles = remove_duplicates(articles)
    metrics["after_duplicate"] = len(articles)
    log(f"pipeline.duplicate: {before_dup} -> {len(articles)}")

    articles = _detect_trends(articles)
    source_health["_metrics"] = metrics
    return articles, source_health

def run() -> bool:
    set_stage("fetch", "running")
    try:
        articles, source_health = fetch_and_filter_news()
        if not articles:
            set_stage("fetch", "error", output={"articles": [], "count": 0, "source_health": source_health, "metrics": source_health.get("_metrics", {})}, error="No article found")
            return False
        set_stage("fetch", "done", output={"articles": articles, "count": len(articles), "source_health": source_health, "metrics": source_health.get("_metrics", {})})
        return True
    except Exception as exc:
        set_stage("fetch", "error", error=str(exc))
        return False

if __name__ == "__main__":
    run()
