"""
agents/fetcher_x_html.py — X (Twitter) profil HTML birincil toplayıcı (PR #23)

Kural: Nitter feed kaynaklari icin HTML BIRINCIL kaynaktir; HTML guvenilir
sonuc uretemediginde mevcut Nitter RSS failover sistemi aynen devreye girer.

Siniflandirma (HTTP 200 tek basina basari sayilmaz):
  * network_error          — ag/timeout/403/429/erisim engeli (yapi alarmi DEGIL)
      detail: http_<kod> | timeout | connection | access_wall | unexpected:<Tip>
  * structure_suspected    — yapi degisikligi suphesi (Telegram uyarisi uretir)
      detail: missing_markers | json_unparsable | missing_fields
  * ok                     — gonderiler ayrustirildi; bos liste "yeni gonderi
                             yok" anlamindadir ve alarm URETMEZ

Akis (agent_fetcher.fetch_all_feeds icinde):
  1. sources.json'daki nitter feed'inden hesap adi (handle) guvenli cikarilir.
  2. Hesabin X profil sayfasi CALISMA BASINA BIR KEZ istenir (onebellek ile
     ayni handle icin tekrar istek atilmaz); mevcut HTTP yardimcisi
     (_request_with_retry), timeout ve pacing yaklasimi kullanilir.
  3. HTML basarili ve yapilsal gecerliyse ayni kaynak icin Nitter istegi
     YAPILMAZ; gonderiler mevcut haber nesnesi alanlariyla uretilir.
  4. HTML basarisizsa Nitter RSS failover denenir; sonuc ne olursa olsun
     HTML durumu source_health[<kaynak>]["html"] alaninda gorunur kalir
     (HTML basarisizligi Nitter basarili olsa bile gizlenmez).
  5. structure_suspected durumunda orchestrator, mevcut Telegram operasyon
     bildirim mekanizmasiyla (platforms.telegram.send_message) dedup'lu
     uyarir; ayni kaynak + ayni sorun icin bekleme suresi dolmadan tekrar
     mesaj gonderilmez.

Kapsam disi (PR #23): alinti gonderi cikarimi, video, cross-source dedup,
news_cache.json gecisi, kalici per-source status_id gecmisi (PR #24).
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from html import unescape
from typing import Any, Callable, NamedTuple, Optional
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from dateutil import parser as dateutil_parser

from core.logger import log
from agents.fetcher_utils import (
    _candidate_key,
    _is_nitter_feed,
    _is_profile_image_url,
    _read_bool_env,
    _read_int_env,
    _request_with_retry,
    _thumbnail_to_original_variants,
)
from core.helpers import generate_topic_fingerprint

# ── Yapılandırma (env; canli config'e dokunulmaz) ────────────────────────────
_DEFAULT_ALERT_COOLDOWN_MINUTES = 360  # ayni kaynak + ayni sorun: 6 saatte bir
_ALERT_STATE_KEEP_SECONDS = 30 * 24 * 3600  # eski kayitlar 30 gunde bir temizlenir

# yapi suphesi uretmeyen, erisim engeli sinifi (challenge/rate-limit sayfalari)
_ACCESS_WALL_MARKERS = (
    "making sure you're not a bot",
    "/.within.website/x/cmd/anubis",
    "anubis could not load its javascript",
    "checking your browser",
    "fighting scrapers",
    "just a moment",
    "attention required! | cloudflare",
    "sorry, you are blocked",
    "enable javascript and cookies to continue",
    "verify you are a human",
    "__goaway_challenge",
)

# Gomulu JSON adayi: json-is + zaman cizgisi ipucu birlikte olmali.
_JSON_MARKER_HINTS = (
    "__initial_state__",
    "timeline",
    "tweet_results",
    "instructions",
)
# Aday disinda, ham HTML'de aranan yapilandirma anahtarlari (bozuk script
# icin de olsa "isaret var ama cozumlenemiyor" ayrimini kurar).
_RAW_STRUCTURE_MARKERS = (
    "__initial_state__",
    "tweet_results",
    "timelineaddentries",
)

_MAX_WALK_NODES = 500_000
_MAX_WALK_DEPTH = 40


def x_html_primary_enabled() -> bool:
    """X HTML birincil kaynak acik mi (varsayilan: acik; X_HTML_PRIMARY=false ile kapatilir)."""
    return _read_bool_env("X_HTML_PRIMARY", True)


# ── Hesap adi (handle) cikarimi ──────────────────────────────────────────────

# Profil disi nitter yollari: bunlarin hesap adi yoktur / hesap adi degildir.
_RESERVED_FIRST_SEGMENTS = frozenset({
    "i", "search", "explore", "home", "settings", "notifications", "messages",
    "compose", "intent", "hashtag", "share", "about", "login", "logout",
    "account", "tos", "privacy", "jobs", "followers", "following",
})
_HANDLE_RE = re.compile(r"^/([A-Za-z0-9_]{1,15})/rss/?$")


def extract_x_handle(feed_url: str) -> str:
    """Nitter feed URL'inden X hesap adini guvenli cikarir; alinamazsa ''.

    Yalnizca duz kullanici RSS yolu (/handle/rss) kabul edilir; arama/liste
    yollari ve rezerve segmentler hesap adi sayilmaz.
    """
    if not feed_url or not _is_nitter_feed(feed_url):
        return ""
    parsed = urlparse(feed_url)
    if parsed.scheme not in ("http", "https"):
        return ""
    match = _HANDLE_RE.match(parsed.path or "")
    if not match:
        return ""
    handle = match.group(1)
    if handle.lower() in _RESERVED_FIRST_SEGMENTS:
        return ""
    return handle


def canonical_status_url(handle: str, status_id: str) -> str:
    """HTML ve Nitter ayni kanonik URL'yi uretmeli: https://x.com/<handle>/status/<id>"""
    if not handle or not str(status_id or "").isdigit():
        return ""
    return f"https://x.com/{handle}/status/{status_id}"


# ── Ayrıştırma sonucu ────────────────────────────────────────────────────────

class XHtmlParseResult(NamedTuple):
    status: str   # "ok" | "structure_suspected"
    detail: str   # "" | missing_markers | json_unparsable | missing_fields
    tweets: list  # [{status_id, url, text, published, photos, author}]

    @property
    def structure_suspected(self) -> bool:
        return self.status == "structure_suspected"


class XHtmlOutcome(NamedTuple):
    handle: str
    status: str   # "ok" | "network_error" | "structure_suspected"
    detail: str
    tweets: list

    @property
    def structure_suspected(self) -> bool:
        return self.status == "structure_suspected"

    @property
    def ok(self) -> bool:
        return self.status == "ok"


# ── JSON payload adaylari ────────────────────────────────────────────────────

def _looks_like_json_payload(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    if stripped[:1] in ("{", "["):
        return True
    # window.__INITIAL_STATE__ = {...}  /  __INITIAL_STATE__=[...]
    return bool(re.match(r"^(?:window\.)?[A-Za-z_$][\w$]*\s*=\s*[\{\[]", stripped))


def _extract_json_payload(text: str) -> str:
    """Script govdesinden JSON payload'unu ayiklar (assignment on ekini atar)."""
    stripped = (text or "").strip()
    if not stripped:
        return ""
    if stripped[:1] in ("{", "["):
        return stripped
    match = re.search(r"=\s*([\{\[].*)", stripped, re.S)
    if not match:
        return ""
    payload = match.group(1).strip()
    return payload.rstrip(";").strip()


def _has_json_marker(text: str) -> bool:
    lowered = (text or "").lower()
    return any(hint in lowered for hint in _JSON_MARKER_HINTS)


def _has_raw_structure_marker(text: str) -> bool:
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _RAW_STRUCTURE_MARKERS)


def _is_access_wall(text: str) -> bool:
    lowered = (text or "")[:20000].lower()
    return any(marker in lowered for marker in _ACCESS_WALL_MARKERS)


# ── Tweet nesnesi ayristirma ─────────────────────────────────────────────────

def _digit_id(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return text if text.isdigit() else ""


def _parse_created(value: str) -> str:
    """Tweet tarihini ISO (UTC) formatina cevirir; cozumlenemezse ''."""
    if not value or not isinstance(value, str):
        return ""
    try:
        dt = dateutil_parser.parse(value)
    except (ValueError, OverflowError, TypeError):
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _tweet_author(node: dict, legacy: Optional[dict]) -> str:
    core = node.get("core")
    if isinstance(core, dict):
        user_results = core.get("user_results")
        if isinstance(user_results, dict):
            result = user_results.get("result")
            if isinstance(result, dict):
                screen_name = result.get("screen_name")
                if isinstance(screen_name, str) and screen_name:
                    return screen_name
                inner_legacy = result.get("legacy")
                if isinstance(inner_legacy, dict) and isinstance(inner_legacy.get("screen_name"), str):
                    return inner_legacy["screen_name"]
    user = node.get("user")
    if not isinstance(user, dict) and isinstance(legacy, dict):
        user = legacy.get("user")
    if isinstance(user, dict) and isinstance(user.get("screen_name"), str):
        return user["screen_name"]
    return ""


def _tweet_photos(node: dict, legacy: Optional[dict]) -> list:
    """Gonderiye ait FOTOGRAFLARI cikarir (video/alinti disi, profil fotosu filtreli).

    Medya listesi dogrudan tweet nesnesinin kendi extended_entities/entities
    yapisindan alinir; boylece fotograf ilgili gonderiye aittir.
    """
    results: list[str] = []
    seen: set = set()
    containers = []
    for holder in (legacy, node):
        if not isinstance(holder, dict):
            continue
        extended = holder.get("extended_entities")
        if isinstance(extended, dict) and isinstance(extended.get("media"), list):
            containers.append(extended["media"])
        entities = holder.get("entities")
        if isinstance(entities, dict) and isinstance(entities.get("media"), list):
            containers.append(entities["media"])
    for media_list in containers:
        for item in media_list:
            if not isinstance(item, dict):
                continue
            if str(item.get("type") or "").lower() != "photo":
                continue  # video/gif alanimi disi (PR #23)
            url = item.get("media_url_https") or item.get("media_url") or ""
            if not url or _is_profile_image_url(url):
                continue
            if "pbs.twimg.com" in url and "name=" not in urlparse(url).query:
                url = f"{url}&name=orig" if "?" in url else f"{url}?name=orig"
            if url not in seen:
                seen.add(url)
                results.append(url)
        if results:
            break  # extended_entities varsa oncelikli (tam liste)
    return results


def _classify_tweet_node(node: Any) -> tuple:
    """(tweet_mi, tam_ayristirilmis_mi, tweet_dict|None) — yapisal ayrim icin.

    tweet_mi=True ve tweet=None -> "tweet nesnesi var ama zorunlu alanlar eksik"
    (structure_suspected / missing_fields sinifi).
    """
    if not isinstance(node, dict):
        return (False, False, None)
    legacy = node.get("legacy") if isinstance(node.get("legacy"), dict) else None

    raw_id = node.get("rest_id")
    if raw_id in (None, ""):
        raw_id = node.get("id_str")
    if raw_id in (None, ""):
        raw_id = node.get("id")
    status_id = _digit_id(raw_id)

    text: Optional[str] = None
    for holder in (legacy, node):
        if isinstance(holder, dict) and isinstance(holder.get("full_text"), str):
            text = holder["full_text"]
            break
    if text is None and isinstance(node.get("text"), str):
        text = node["text"]
    if text is not None:
        # X HTML/JSON metinleri HTML entity tasiyabilir (&amp; vb.); RSS dalindaki
        # clean_html ile ayni etki icin burada bir kez cozumlenir.
        text = unescape(text)

    created = ""
    for holder in (legacy, node):
        if isinstance(holder, dict) and isinstance(holder.get("created_at"), str):
            created = holder["created_at"]
            break

    has_id_key = any(key in node for key in ("rest_id", "id_str")) or ("id" in node and bool(status_id))
    has_body = (
        legacy is not None
        or isinstance(node.get("core"), dict)
        or "full_text" in node
        or "text" in node
        or "user" in node
        or "entities" in node
    )
    if not (has_id_key and has_body):
        return (False, False, None)

    published = _parse_created(created)
    if not status_id or text is None or not published:
        return (True, False, None)  # tweet nesnesi bulundu, alan eksik

    return (True, True, {
        "status_id": status_id,
        "text": text,
        "published": published,
        "author": _tweet_author(node, legacy),
        "photos": _tweet_photos(node, legacy),
    })


def _walk_for_tweets(root: Any) -> tuple:
    """Gomulu JSON icinde tweet nesnelerini toplar (iteratif, kisitli).

    Donus: (tam_tweets, eksik_alanli_sayi, zaman_cizgisi_isareti_var_mi)
    Taninan tweet nesnesine INILMEZ (alinti/RT ic ici nesneleri ayri gonderi
    sayilmaz; alinti cikarimi PR #23 kapsami disi).
    """
    complete: list = []
    incomplete = 0
    saw_timeline = False
    seen_ids: set = set()
    stack: list = [(root, 0)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > _MAX_WALK_NODES:
            break
        if isinstance(node, dict):
            for key in node.keys():
                lowered = str(key).lower()
                if lowered in ("timeline", "instructions", "entries") or "timeline" in lowered:
                    saw_timeline = True
                    break
            is_tweet, is_complete, tweet = _classify_tweet_node(node)
            if is_tweet:
                if is_complete and tweet:
                    if tweet["status_id"] not in seen_ids:
                        seen_ids.add(tweet["status_id"])
                        complete.append(tweet)
                else:
                    incomplete += 1
                continue  # tweet govdesine inme
            if depth < _MAX_WALK_DEPTH:
                # reversed: stack LIFO oldugu icin ziyaret sirasi JSON dokuman
                # sirasiyla ayni kalsin (yeni -> eski).
                for value in reversed(list(node.values())):
                    if isinstance(value, (dict, list)):
                        stack.append((value, depth + 1))
        elif isinstance(node, list):
            if depth < _MAX_WALK_DEPTH:
                for value in reversed(node):
                    if isinstance(value, (dict, list)):
                        stack.append((value, depth + 1))
    return complete, incomplete, saw_timeline


def parse_x_timeline_html(html_text: str, handle: str) -> XHtmlParseResult:
    """X profil HTML'ini ayrusturur ve yapisal gecerlilik sinifini dondurur.

    Siniflar (PR #23 / madde 3):
      * ok + bos liste            -> gercekten yeni gonderi yok (alarm YOK)
      * structure_suspected       -> missing_markers | json_unparsable | missing_fields
    Ag/HTTP hatalari burada degil, fetch_x_timeline siniflandirilir.
    """
    body = html_text or ""
    if not body.strip():
        return XHtmlParseResult("structure_suspected", "missing_markers", [])

    # Erisim engeli (challenge/rate-limit sayfasi) yapi degisikligi DEGILDIR.
    if _is_access_wall(body):
        return XHtmlParseResult("network_error", "access_wall", [])

    soup = BeautifulSoup(body, "html.parser")
    payloads: list[str] = []
    for script in soup.find_all("script"):
        text = script.string or script.get_text() or ""
        if not text.strip():
            continue
        if not _looks_like_json_payload(text):
            continue
        if not _has_json_marker(text):
            continue
        payload = _extract_json_payload(text)
        if payload:
            payloads.append(payload)

    if not payloads:
        # Isaret script'te yok: ham HTML'de yapilandirma anahtari var mi?
        if _has_raw_structure_marker(body):
            return XHtmlParseResult("structure_suspected", "json_unparsable", [])
        return XHtmlParseResult("structure_suspected", "missing_markers", [])

    parsed_docs: list = []
    for payload in payloads:
        try:
            parsed_docs.append(json.loads(payload))
        except (json.JSONDecodeError, ValueError):
            continue
    if not parsed_docs:
        return XHtmlParseResult("structure_suspected", "json_unparsable", [])

    complete: list = []
    incomplete = 0
    saw_timeline = False
    seen_ids: set = set()
    for doc in parsed_docs:
        doc_complete, doc_incomplete, doc_timeline = _walk_for_tweets(doc)
        incomplete += doc_incomplete
        saw_timeline = saw_timeline or doc_timeline
        for tweet in doc_complete:
            if tweet["status_id"] not in seen_ids:
                seen_ids.add(tweet["status_id"])
                complete.append(tweet)

    if complete:
        own = [
            t for t in complete
            if not t.get("author") or t["author"].lower() == (handle or "").lower()
        ]
        for tweet in own:
            tweet["url"] = canonical_status_url(handle, tweet["status_id"])
        return XHtmlParseResult("ok", "", own)
    if incomplete > 0:
        return XHtmlParseResult("structure_suspected", "missing_fields", [])
    if saw_timeline:
        # Gecerli zaman cizgisi, tweet yok: yeni gonderi yok — alarm uretme.
        return XHtmlParseResult("ok", "", [])
    return XHtmlParseResult("structure_suspected", "missing_markers", [])


# ── Tek istekli fetch (calisma basina handle basina bir kez) ────────────────

def fetch_x_timeline(handle: str, timeout: int = 25, attempts: int = 2,
                     base_wait_seconds: float = 2.5) -> XHtmlOutcome:
    """Hesabin X profil sayfasini bir kez ister ve siniflandirir.

    HTTP 403/429/timeout/baglanti hatalari network_error sinifindadir ve
    yapi degisikligi alarmi URETMEZ.
    """
    if not handle:
        return XHtmlOutcome("", "network_error", "no_handle", [])
    url = f"https://x.com/{handle}"
    try:
        response = _request_with_retry(
            url, timeout=timeout, attempts=max(1, attempts),
            base_wait_seconds=base_wait_seconds,
        )
    except requests.exceptions.HTTPError as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        return XHtmlOutcome(handle, "network_error", f"http_{status_code or 'error'}", [])
    except requests.exceptions.Timeout:
        return XHtmlOutcome(handle, "network_error", "timeout", [])
    except requests.exceptions.ConnectionError:
        return XHtmlOutcome(handle, "network_error", "connection", [])
    except requests.exceptions.RequestException:
        return XHtmlOutcome(handle, "network_error", "request_error", [])
    except Exception as exc:  # beklenmedik: yapi suphesi DEGIL, ag/ortam hatasi
        return XHtmlOutcome(handle, "network_error", f"unexpected:{type(exc).__name__}", [])

    # Kodlama: gerçek requests yanitlari charset bilgisini dogrudan kullanir;
    # eksik/kisitli yanit nesnelerinde de UTF-8 varsayilir (savunmaci erisim).
    try:
        if not getattr(response, "encoding", None):
            response.encoding = "utf-8"
    except Exception:
        pass
    parsed = parse_x_timeline_html(getattr(response, "text", "") or "", handle)
    if parsed.structure_suspected:
        return XHtmlOutcome(handle, "structure_suspected", parsed.detail, [])
    return XHtmlOutcome(handle, "ok", "", parsed.tweets)


# ── Haber nesnesi uretimi (mevcut alanlarla uyumlu) ──────────────────────────

def build_articles_from_tweets(tweets: list, feed_info: dict, max_count: int,
                               now_iso: str, max_candidates: int = 8) -> list:
    """HTML gonderilerini fetch_all_feeds'in mevcut haber nesnesi alanlariyla uretir.

    Alan seti Nitter RSS dalindakiyle aynidir: title, link, nitter_url,
    source_instance, published, summary, image_url, rss_image_url,
    image_candidates, image_source, source_name, source_priority, language,
    can_scrape_image, trend_count, trend_bonus, topic_fingerprint.
    """
    articles: list = []
    feed_name = str(feed_info.get("name", "Unknown") or "Unknown")
    feed_priority = str(feed_info.get("priority", "medium") or "medium").strip().lower()
    feed_language = str(feed_info.get("language", "tr") or "tr").strip().lower()
    feed_can_scrape = bool(feed_info.get("can_scrape_image", True))
    handle = str(feed_info.get("_handle", "") or "")
    limit = max(0, int(max_count or 0))
    max_candidates = max(1, int(max_candidates or 8))

    for tweet in tweets:
        if limit and len(articles) >= limit:
            break
        if not isinstance(tweet, dict):
            continue
        status_id = str(tweet.get("status_id", "") or "")
        # Metin parser'da zaten cozumlenmis (unescape) gelir.
        raw_text = str(tweet.get("text", "") or "")
        title = re.sub(r"\s+", " ", raw_text).strip()
        if not title or not status_id:
            continue
        link = tweet.get("url") or canonical_status_url(handle, status_id)
        if not link:
            continue
        published = str(tweet.get("published", "") or "") or now_iso

        photos = [p for p in (tweet.get("photos") or []) if p]
        rss_image_url = photos[0] if photos else ""
        image_candidates: list[str] = []
        seen_keys: set = set()
        for photo in photos:
            for variant in _thumbnail_to_original_variants(photo):
                if not variant:
                    continue
                key = _candidate_key(variant)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                image_candidates.append(variant)
                if len(image_candidates) >= max_candidates:
                    break
            if len(image_candidates) >= max_candidates:
                break
        primary_image = image_candidates[0] if image_candidates else rss_image_url
        image_source = (
            "article" if image_candidates and (not rss_image_url or image_candidates[0] != rss_image_url)
            else ("rss" if primary_image else "none")
        )

        articles.append({
            "title": title,
            "link": link,
            # HTML birincil kaynakta nitter sayfasi istenmez; gorsel/metin
            # adaylari gonderinin kendisinden gelir (nitter_url bos birakilir).
            "nitter_url": "",
            "source_instance": "",
            "published": published,
            "summary": raw_text,
            "image_url": primary_image or "",
            "rss_image_url": rss_image_url,
            "image_candidates": image_candidates,
            "image_source": image_source,
            "source_name": feed_name,
            "source_priority": feed_priority,
            "language": feed_language,
            "can_scrape_image": feed_can_scrape,
            "trend_count": 1,
            "trend_bonus": 0,
            "topic_fingerprint": generate_topic_fingerprint(title),
        })
    return articles


# ── source_health HTML alani ─────────────────────────────────────────────────

def build_html_health(outcome: Optional[XHtmlOutcome], handle: str,
                      built_count: int = 0, nitter_success: bool = False,
                      nitter_count: int = 0, nitter_detail: str = "") -> Optional[dict]:
    """source_health[<kaynak>]["html"] alanini kurar (gorunur HTML fallback nedeni)."""
    if outcome is None:
        return None
    if outcome.ok:
        return {"status": "ok", "count": built_count, "detail": ""}
    if nitter_success and nitter_count > 0:
        fallback = "nitter_ok"
    elif nitter_success:
        fallback = "nitter_empty"
    elif nitter_detail == "no_entries":
        fallback = "nitter_no_entries"
    else:
        fallback = "nitter_error"
    health = {
        "status": outcome.status,
        "detail": outcome.detail,
        "handle": f"@{handle}" if handle else "",
        "fallback": fallback,
    }
    if fallback == "nitter_error" and nitter_detail:
        health["fallback_detail"] = str(nitter_detail)[:80]
    return health


# ── Telegram yapi uyarisi (dedup'lu) ─────────────────────────────────────────

def _alert_state_path() -> str:
    override = (os.environ.get("X_HTML_ALERT_STATE_PATH", "") or "").strip()
    if override:
        return override
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "data", "x_html_alerts.json")


def _persistence_enabled() -> bool:
    return (os.environ.get("PERSIST_STATE", "true") or "true").strip().lower() not in {"false", "0", "no", "off"}


def _alert_cooldown_seconds() -> int:
    minutes = _read_int_env("X_HTML_ALERT_COOLDOWN_MINUTES", _DEFAULT_ALERT_COOLDOWN_MINUTES)
    return max(0, minutes) * 60


_memory_alert_state: dict = {}


def _load_alert_state(path: str) -> dict:
    if path in _memory_alert_state:
        return _memory_alert_state[path]
    data: dict = {"sent": {}}
    if _persistence_enabled():
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
            if isinstance(raw, dict) and isinstance(raw.get("sent"), dict):
                data = {"sent": raw["sent"]}
        except FileNotFoundError:
            pass
        except Exception as exc:
            log(f"X HTML uyari durumu okunamadi ({exc}); sifirdan basliyor", "WARNING")
    _memory_alert_state[path] = data
    return data


def _save_alert_state(path: str, data: dict) -> None:
    _memory_alert_state[path] = data
    if not _persistence_enabled():
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception as exc:
        log(f"X HTML uyari durumu yazilamadi: {exc}", "WARNING")


def _alert_key(handle: str, detail: str) -> str:
    return f"{(handle or '').lower()}|{detail or ''}"


def _note_sent(path: str, key: str, now_epoch: float) -> None:
    data = _load_alert_state(path)
    sent = data.setdefault("sent", {})
    sent[key] = now_epoch
    # Basit budama: cok eski kayitlar tutulmaz (dosya kucuk kalir).
    cutoff = now_epoch - _ALERT_STATE_KEEP_SECONDS
    for old_key in [k for k, v in sent.items() if isinstance(v, (int, float)) and v < cutoff]:
        sent.pop(old_key, None)
    _save_alert_state(path, data)


def _within_cooldown(path: str, key: str, now_epoch: float) -> bool:
    data = _load_alert_state(path)
    last = data.get("sent", {}).get(key)
    if not isinstance(last, (int, float)):
        return False
    return (now_epoch - float(last)) < _alert_cooldown_seconds()


_DETAIL_NOTES = {
    "missing_markers": "X sayfasinda beklenen timeline/JSON isaretleri bulunamadi.",
    "json_unparsable": "Gomulu JSON cozumlenemedi; yapi degismis olabilir.",
    "missing_fields": "Tweet nesneleri var ancak zorunlu alanlar eksik.",
    "": "Yapi dogrulanamadi.",
}

_FALLBACK_NOTES = {
    "nitter_ok": "Nitter basarili",
    "nitter_empty": "Nitter yanit verdi, giris yok",
    "nitter_no_entries": "Nitter feed'i giris dondurmedi",
    "nitter_error": "Nitter basarisiz",
}


def build_alert_text(feed_name: str, handle: str, detail: str,
                     health: dict, fallback_count: int = 0) -> str:
    """Telegram uyari metni: hesap, hata sinifi, fallback sonucu, kisa aciklama.

    HTML icerigi tamami veya hassas veri YAZILMAZ.
    """
    fallback = str(health.get("fallback", "") or "")
    fallback_note = _FALLBACK_NOTES.get(fallback, fallback or "bilinmiyor")
    if fallback == "nitter_ok" and fallback_count:
        fallback_note = f"{fallback_note} ({fallback_count} gonderi)"
    fallback_extra = str(health.get("fallback_detail", "") or "")
    if fallback_extra:
        fallback_note = f"{fallback_note} ({fallback_extra})"
    note = _DETAIL_NOTES.get(detail, "Yapi dogrulanamadi.")
    return (
        "⚠️ X HTML yapı uyarısı\n"
        f"Hesap: @{handle} ({feed_name})\n"
        f"Hata sınıfı: html_structure_suspected — {detail or 'bilinmiyor'}\n"
        f"Fallback: {fallback_note}\n"
        f"Açıklama: {note}"
    )


def collect_structure_alerts(source_health: Any) -> list:
    """source_health icerigindeki structure_suspected kayitlarini toplar."""
    alerts: list = []
    if not isinstance(source_health, dict):
        return alerts
    for feed_name, info in source_health.items():
        if not isinstance(info, dict) or feed_name == "_metrics":
            continue
        html_info = info.get("html")
        if not isinstance(html_info, dict):
            continue
        if html_info.get("status") != "structure_suspected":
            continue
        handle = str(html_info.get("handle", "") or "").lstrip("@")
        alerts.append({
            "feed_name": str(feed_name),
            "handle": handle,
            "detail": str(html_info.get("detail", "") or ""),
            "health": html_info,
            "count": _safe_count(info.get("count")),
        })
    return alerts


def _safe_count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def dispatch_structure_alerts(source_health: Any,
                              send_func: Optional[Callable[[str], Any]] = None,
                              now_epoch: Optional[float] = None) -> int:
    """Yapi suphesi ureten kaynaklar icin Telegram uyarisi gonderir (dedup'lu).

    * Ayni kaynak + ayni sorun, bekleme suresi (X_HTML_ALERT_COOLDOWN_MINUTES,
      varsayilan 6 saat) dolmadan tekrar GONDERILMEZ.
    * Gonderim basarisizsa isaretlenmez; sonraki calismada yeniden denenir.
    * Ag hatalari (network_error) hic buraya girmez.
    * Kalici durum: data/x_html_alerts.json (PERSIST_STATE=false iken yalnizca
      bellek ici).

    Donus: gonderilen mesaj sayisi.
    """
    alerts = collect_structure_alerts(source_health)
    if not alerts:
        return 0
    if send_func is None:
        from platforms.telegram import send_message as send_func  # mevcut operasyon mekanizmasi
    path = _alert_state_path()
    now = now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp()
    sent = 0
    for alert in alerts:
        key = _alert_key(alert["handle"], alert["detail"])
        try:
            if _within_cooldown(path, key, now):
                log(f"X HTML uyari bastirildi (dedup): @{alert['handle']} -> {alert['detail']}")
                continue
            text = build_alert_text(
                alert["feed_name"], alert["handle"], alert["detail"],
                alert["health"], fallback_count=alert["count"],
            )
            ok = bool(send_func(text))
        except Exception as exc:
            log(f"X HTML uyari gonderilemedi: {type(exc).__name__}: {exc}", "WARNING")
            continue
        if ok:
            _note_sent(path, key, now)
            sent += 1
            log(f"X HTML yapi uyarisi gonderildi: @{alert['handle']} -> {alert['detail']}")
        else:
            log(f"X HTML uyari gonderilemedi (Telegram), sonraki calismada yeniden denenecek: @{alert['handle']}", "WARNING")
    return sent
