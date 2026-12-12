"""
agents/fetcher_x_html.py — X (Twitter) profil HTML birincil toplayici (PR #23)

Kural: Nitter feed kaynaklari icin HTML BIRINCIL kaynaktir; HTML guvenilir
sonuc uretemediginde mevcut Nitter RSS failover sistemi aynen devreye girer.

Desteklenen gomulu JSON bicimleri (onceden dogrulanmis parser'a sadik):
  * Gercek X HTML bicimi: __typename=="Tweet" + rest_id,
    details.created_at_ms (milisaniye -> UTC ISO), details.full_text,
    media_entities2 (fotoğraf; expanded_url /<handle>/status/<id>/photo/
    eslesmesiyle sahiplik dogrulanir), result:"$R" / value referanslari
    (payload genelindeki anahtar tablosuna cozulur — referanslar farkli
    script bloklarina dagilsa bile). Script blogu tweet_results/timeline
    isaretiyle bulunur; JSON parcalari json.JSONDecoder.raw_decode ile
    ayiklanir (JS kodu/onek/son ek paraziti olsa da), yani
    window.__INITIAL_STATE__ on eki veya temiz "= {...}" atamasi zorunlu
    degildir.
  * Eski GraphQL/legacy bicimi: legacy.created_at, legacy.full_text,
    extended_entities/entities media, core.user_results screen_name.

Siniflandirma (HTTP 200 tek basina basari sayilmaz):
  * network_error          — ag/timeout/403/429/erisim engeli (yapi alarmi DEGIL)
      detail: http_<kod> | timeout | connection | access_wall | unexpected:<Tip>
  * structure_suspected    — yapi/sahiplik suphesi (Telegram uyarisi uretir)
      detail: missing_markers | json_unparsable | missing_fields | author_unverified
  * ok                     — gonderiler ayrustirildi; bos liste "yeni gonderi
                             yok" anlamindadir ve alarm URETMEZ

Sahiplik kurallari (madde 2):
  * Yalnizca hesabin kendi timeline gonderileri alinir (yazar dogrulamasi).
  * Yazar bilgisi olmayan gonderi sessizce KABUL EDILMEZ; guvenilir ayrim
    yapilamiyorsa (hic dogrulanmis kendi gonderi yok) sonuc
    structure_suspected/author_unverified olur -> Nitter fallback.
  * Alintilanmis gonderi bagimsiz haber olarak CIKARILMAZ (tweet govdesine
    inilmez; disari kalan yabanci yazarlar elenir).
  * Fotograf, expanded_url ile ayni status_id + ayni handle ile eslesmiyorsa
    elenir; video cikarilmez.

Akis (agent_fetcher.fetch_all_feeds icinde):
  1. sources.json'daki nitter feed'inden hesap adi (handle) guvenli cikarilir.
  2. Hesabin X profil sayfasi CALISMA BASINA BIR KEZ istenir (onebellek ile
     ayni handle icin tekrar istek atilmaz); mevcut HTTP yardimcisi
     (_request_with_retry) hep attempts=1 ile cagrilir — yani tam tek HTTP
     istegi, gizli retry/tekrar yok. Timeout ve pacing yaklasimi korunur.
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

# Gomulu JSON adayi: json-is + zaman cizgisi/tweet ipucu birlikte olmali.
# Gercek X HTML'indeki details/media_entities2/rest_id anahtarlari da ipucudur.
_JSON_MARKER_HINTS = (
    "__initial_state__",
    "timeline",
    "tweet_results",
    "instructions",
    "rest_id",
    "__typename",
    "media_entities2",
    "created_at_ms",
)
# Aday disinda, ham HTML'de aranan yapilandirma anahtarlari (bozuk script
# icin de olsa "isaret var ama cozumlenemiyor" ayrimini kurar).
_RAW_STRUCTURE_MARKERS = (
    "__initial_state__",
    "tweet_results",
    "timelineaddentries",
    "media_entities2",
    "rest_id",
)

_MAX_WALK_NODES = 500_000
_MAX_WALK_DEPTH = 40
_MAX_REF_CHAIN = 12

# result:"$R" / value:"$R" referans dizgisi (harf ile baslar; "$5" gibi
# metinler referans sayilmaz).
_REF_STR_RE = re.compile(r"^\$[A-Za-z][A-Za-z0-9_]*$")
# Gecersiz JSON'da tirnaksiz kalan $R / anahtar bicimleri icin on-isleme.
_BARE_REF_SUB_RE = re.compile(r'([{\[,:]\s*)(\$[A-Za-z][A-Za-z0-9_]*)(\s*[}\],:])')
_BARE_KEY_SUB_RE = re.compile(r'([{\[,:]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)')

# expanded_url sahiplik dogrulamasi: https://x.com/<handle>/status/<id>/photo/<n>
_EXPANDED_STATUS_RE = re.compile(
    r"^https?://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/(\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)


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
    status: str   # "ok" | "structure_suspected" | "network_error" (erisim engeli)
    detail: str   # "" | missing_markers | json_unparsable | missing_fields | author_unverified | access_wall
    tweets: list  # [{status_id, url, text, published, photos, author, ownership}]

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


# ── Payload bulma ve JSON cozme (gerçek X HTML bicimleri) ────────────────────

_MAX_JSON_PIECES_PER_SCRIPT = 8
_MAX_JSON_SCAN_POSITIONS = 160


def _extract_json_pieces(text: str) -> list[str]:
    """Script govdesinden JSON parcalarini raw_decode ile ayiklar.

    Onceden dogrulanmis yonteme sadik:
      * `{` / `[` baslangiclarini tarar; json.JSONDecoder.raw_decode yalnizca
        JSON degerini alir — sonraki JS kodu, `;` ve diger parcalar yok
        sayilir (eski "= {...} disina kadar al" yontemi bozuk script'te
        tum payload'u kiriyordu).
      * Birden cok JSON parcasi ayiklanabilir (orn. referans tablosu + zaman
        cizgisi ayni script'te).
      * Tırnaksiz "$R" referansli gevsek JSON'da son cabayla
        _sanitize_loose_json uygulanir (tek parc kabul edilir).

    Yalnizca isaret (tweet_results/timeline/rest_id ...) tasiyan parcalar
    doner; isaretsiz JS artiklari elenir.
    """
    pieces: list[str] = []
    if not text:
        return pieces
    decoder = json.JSONDecoder()
    pos = 0
    scanned = 0
    length = len(text)
    while (len(pieces) < _MAX_JSON_PIECES_PER_SCRIPT
           and scanned < _MAX_JSON_SCAN_POSITIONS
           and pos < length):
        match = re.search(r"[{\[]", text[pos:])
        if not match:
            break
        start = pos + match.start()
        scanned += 1
        try:
            _obj, end = decoder.raw_decode(text, start)
        except ValueError:
            # Gevsek JSON (tirnaksiz $R / anahtar) son cabasi: kalan metni
            # temizleyip bastan dene. Basariliysa bu script icin yeterli.
            rest = text[start:]
            fixed = _sanitize_loose_json(rest)
            if fixed and fixed != rest:
                try:
                    _obj, end = decoder.raw_decode(fixed, 0)
                except ValueError:
                    pos = start + 1
                    continue
                piece = fixed[:end]
                if _has_json_marker(piece) and piece not in pieces:
                    pieces.append(piece)
                break
            pos = start + 1
            continue
        piece = text[start:end]
        if _has_json_marker(piece) and piece not in pieces:
            pieces.append(piece)
        pos = end
    return pieces


def _sanitize_loose_json(payload: str) -> str:
    """Gecersiz JSON'da tirnaksiz $R referanslarini ve anahtarlari duzeltir.

    Yalnizca json.loads basarisiz oldugunda uygulanir (dar kapsamli son cabay).
    """
    fixed = _BARE_REF_SUB_RE.sub(r'\1"\2"\3', payload)
    fixed = _BARE_KEY_SUB_RE.sub(r'\1"\2"\3', fixed)
    return fixed


def _build_key_index(node: Any, index: dict, depth: int = 0) -> None:
    """Tum string anahtarlari -> deger eslemesi (referans tablosu)."""
    if depth > _MAX_WALK_DEPTH:
        return
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key not in index:
                index[key] = value
            if isinstance(value, (dict, list)):
                _build_key_index(value, index, depth + 1)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                _build_key_index(item, index, depth + 1)


def _lookup_ref(index: dict, name: str) -> Any:
    if name in index:
        return index[name]
    if name.startswith("$") and name[1:] in index:
        return index[name[1:]]
    if not name.startswith("$") and f"${name}" in index:
        return index[f"${name}"]
    return None


def _resolve_value(node: Any, index: dict, depth: int = 0) -> Any:
    """result:"$R" / value:"$R" referanslarini gercek nesnelere cozer."""
    if depth > _MAX_REF_CHAIN + _MAX_WALK_DEPTH:
        return node
    if isinstance(node, str):
        if _REF_STR_RE.match(node):
            target = _lookup_ref(index, node)
            if target is not None and target is not node:
                return _resolve_value(target, index, depth + 1)
        return node
    if isinstance(node, dict):
        return {key: _resolve_value(value, index, depth + 1) for key, value in node.items()}
    if isinstance(node, list):
        return [_resolve_value(item, index, depth + 1) for item in node]
    return node


def _count_unresolved_refs(node: Any, depth: int = 0) -> int:
    """result/value anahtarinda hala cozulmemis $R benzeri deger sayisi."""
    if depth > _MAX_WALK_DEPTH:
        return 0
    count = 0
    if isinstance(node, dict):
        for key in ("result", "value"):
            value = node.get(key)
            if isinstance(value, str) and _REF_STR_RE.match(value):
                count += 1
        for value in node.values():
            if isinstance(value, (dict, list)):
                count += _count_unresolved_refs(value, depth + 1)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                count += _count_unresolved_refs(item, depth + 1)
    return count


def _loads_payload(payload: str) -> Optional[dict]:
    """JSON stringini doku haline getirir (gerekirse gevsek JSON temizligi).

    Referans cozumu ayri asamada yapilir; boylece birden fazla script'te
    dagilan "$R" referanslari birlesik tablodan cozulebilir.
    """
    try:
        doc = json.loads(payload)
    except (json.JSONDecodeError, ValueError):
        try:
            doc = json.loads(_sanitize_loose_json(payload))
        except (json.JSONDecodeError, ValueError):
            return None
    if not isinstance(doc, (dict, list)):
        return None
    return doc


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


def _parse_created_ms(value: Any) -> str:
    """details.created_at_ms (milisaniye) -> UTC ISO tarih."""
    try:
        epoch = int(float(value))
    except (TypeError, ValueError):
        return ""
    if epoch <= 0:
        return ""
    # Alan adi ms; 10^12 altindaki deger saniye gibi gorunur (tweet cagi
    # 2006+ oldugundan gercek ms degeri her zaman >= ~1.15e12'dir).
    if epoch < 1_000_000_000_000:
        epoch *= 1000
    try:
        dt = datetime.fromtimestamp(epoch / 1000.0, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return ""
    return dt.isoformat()


def _tweet_author(node: dict, legacy: Optional[dict], details: Optional[dict]) -> str:
    """Yazar screen_name'i; eski/gerçek User bicimlerinin tamami desteklenir."""
    core = node.get("core")
    if isinstance(core, dict):
        user_results = core.get("user_results")
        if isinstance(user_results, dict):
            result = user_results.get("result")
            if isinstance(result, dict):
                # Eski bicim: result.screen_name / result.legacy.screen_name
                # Yeni bicim: result.core.screen_name
                for holder in (result, result.get("core"), result.get("legacy"), result.get("details")):
                    if isinstance(holder, dict) and isinstance(holder.get("screen_name"), str) and holder["screen_name"]:
                        return holder["screen_name"]
    user_results = node.get("user_results")
    if isinstance(user_results, dict):
        result = user_results.get("result")
        if isinstance(result, dict):
            for holder in (result, result.get("core"), result.get("legacy")):
                if isinstance(holder, dict) and isinstance(holder.get("screen_name"), str) and holder["screen_name"]:
                    return holder["screen_name"]
    user = node.get("user")
    if not isinstance(user, dict) and isinstance(legacy, dict):
        user = legacy.get("user")
    if isinstance(user, dict) and isinstance(user.get("screen_name"), str):
        return user["screen_name"]
    if isinstance(details, dict):
        for key in ("user_screen_name", "screen_name"):
            if isinstance(details.get(key), str) and details[key]:
                return details[key]
    return ""


def _photo_from_media_item(item: Any, status_id: str, handle: str) -> tuple:
    """Tek medya ogesinden (fotoğraf_url, expanded_url_dogrulandi) uretir.

    * video/gif ogeleri DISI (video cikarimi PR #23 kapsami disi).
    * expanded_url varsa: ayni status_id + ayni handle ile ESLESMELI;
      aksi halde foto elenir (baska gonderi/hesaba ait olamaz).
    * expanded_url yoksa (eski medya listeleri): liste zaten tweet kapsami
      icinde oldugu icin kabul edilir.
    """
    if not isinstance(item, dict):
        return ("", False)
    media_type = str(item.get("type") or "").lower()
    if media_type and media_type != "photo":
        return ("", False)  # video / animated_gif
    url = item.get("media_url_https") or item.get("media_url") or ""
    if not url or _is_profile_image_url(url):
        return ("", False)
    verified = False
    expanded = item.get("expanded_url")
    if isinstance(expanded, str) and expanded.strip():
        match = _EXPANDED_STATUS_RE.match(expanded.strip())
        if not match:
            return ("", False)  # sahiplik dogrulanamadi -> el
        if match.group(2) != str(status_id):
            return ("", False)  # baska gonderiye ait -> el
        if handle and match.group(1).lower() != handle.lower():
            return ("", False)  # baska hesaba ait -> el
        verified = True
    if "pbs.twimg.com" in url and "name=" not in urlparse(url).query:
        url = f"{url}&name=orig" if "?" in url else f"{url}?name=orig"
    return (url, verified)


def _tweet_photos(node: dict, details: Optional[dict], legacy: Optional[dict],
                  status_id: str, handle: str) -> tuple:
    """Gonderiye ait FOTOGRAFLARI cikarir; (photos, sahiplik_dogrulandi).

    Oncegercek bicimdeki media_entities2, sonra eski extended_entities/entities
    listesi taranir; medya listesi tweet nesnesinin kendisinden geldigi icin
    fotograf ilgili gonderiye aittir (expanded_url ek dogrulamasi yapar).
    """
    containers: list = []
    for holder in (node, details, legacy):
        if not isinstance(holder, dict):
            continue
        media2 = holder.get("media_entities2")
        if isinstance(media2, list):
            containers.append(media2)
        extended = holder.get("extended_entities")
        if isinstance(extended, dict) and isinstance(extended.get("media"), list):
            containers.append(extended["media"])
        entities = holder.get("entities")
        if isinstance(entities, dict) and isinstance(entities.get("media"), list):
            containers.append(entities["media"])

    results: list[str] = []
    any_verified = False
    seen: set = set()
    for media_list in containers:
        for item in media_list:
            photo, verified = _photo_from_media_item(item, status_id, handle)
            if not photo:
                continue
            any_verified = any_verified or verified
            if photo not in seen:
                seen.add(photo)
                results.append(photo)
        if results or any_verified:
            break  # ilk kullanilan medya listesi yeterli (tam liste)
    return (results, any_verified)


def _classify_tweet_node(node: Any, handle: str) -> tuple:
    """(tweet_mi, tam_ayristirilmis_mi, tweet_dict|None) — yapisal ayrim icin.

    tweet_mi=True ve tweet=None -> "tweet nesnesi var ama zorunlu alanlar eksik"
    (structure_suspected / missing_fields sinifi).

    Desteklenen bicimler:
      * gercek: __typename=="Tweet", rest_id, details.created_at_ms,
        details.full_text, media_entities2
      * eski:   legacy.created_at/full_text, extended_entities, id_str
    """
    if not isinstance(node, dict):
        return (False, False, None)
    typename = node.get("__typename")
    if isinstance(typename, str) and typename and typename != "Tweet":
        return (False, False, None)  # User/other nesneleri tweet degildir

    legacy = node.get("legacy") if isinstance(node.get("legacy"), dict) else None
    details = node.get("details") if isinstance(node.get("details"), dict) else None

    raw_id = node.get("rest_id")
    if raw_id in (None, ""):
        raw_id = node.get("id_str")
    if raw_id in (None, ""):
        raw_id = node.get("id")
    status_id = _digit_id(raw_id)

    # Metin: details.full_text -> legacy.full_text -> full_text -> text
    text: Optional[str] = None
    if isinstance(details, dict) and isinstance(details.get("full_text"), str):
        text = details["full_text"]
    elif isinstance(legacy, dict) and isinstance(legacy.get("full_text"), str):
        text = legacy["full_text"]
    elif isinstance(node.get("full_text"), str):
        text = node["full_text"]
    elif isinstance(node.get("text"), str):
        text = node["text"]
    if text is not None:
        # X HTML/JSON metinleri HTML entity tasiyabilir (&amp; vb.); RSS dalindaki
        # clean_html ile ayni etki icin burada bir kez cozumlenir.
        text = unescape(text)

    # Tarih: details.created_at_ms (milisaniye -> UTC ISO) -> created_at dizgileri
    published = ""
    if isinstance(details, dict) and details.get("created_at_ms") not in (None, ""):
        published = _parse_created_ms(details.get("created_at_ms"))
    if not published:
        created = ""
        for holder in (details, legacy, node):
            if isinstance(holder, dict) and isinstance(holder.get("created_at"), str):
                created = holder["created_at"]
                break
        published = _parse_created(created)

    is_typename_tweet = typename == "Tweet"
    has_id_key = any(key in node for key in ("rest_id", "id_str")) or ("id" in node and bool(status_id))
    # Yuzey/ipucu: tweet'e ait govde anahtarlari (core tek basina yeterli
    # degildir; User nesneleri eksik-tweet sayilmasin).
    has_body = (
        is_typename_tweet
        or details is not None
        or legacy is not None
        or isinstance(node.get("media_entities2"), list)
        or "full_text" in node
        or "text" in node
        or "user" in node
        or "entities" in node
        or "extended_entities" in node
    )
    if not ((has_id_key or is_typename_tweet) and has_body):
        return (False, False, None)

    if not status_id or text is None or not published:
        return (True, False, None)  # tweet nesnesi bulundu, alan eksik

    author = _tweet_author(node, legacy, details)
    photos, photo_verified = _tweet_photos(node, details, legacy, status_id, handle)
    if author:
        ownership = "own" if author.lower() == (handle or "").lower() else "foreign"
    elif photo_verified:
        # Yazar alani yok ama fotografin expanded_url'si ayni handle+status
        # ile eslesti: guvenilir sahiplik kaniti.
        ownership = "own"
    else:
        ownership = "unverified"

    return (True, True, {
        "status_id": status_id,
        "text": text,
        "published": published,
        "author": author,
        "photos": photos,
        "ownership": ownership,
    })


def _walk_for_tweets(root: Any, handle: str) -> tuple:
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
            is_tweet, is_complete, tweet = _classify_tweet_node(node, handle)
            if is_tweet:
                if is_complete and tweet:
                    if tweet["status_id"] not in seen_ids:
                        seen_ids.add(tweet["status_id"])
                        complete.append(tweet)
                else:
                    incomplete += 1
                continue  # tweet govdesine inme (alinti/RT disari kalmaz)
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
      * structure_suspected       -> missing_markers | json_unparsable |
                                     missing_fields | author_unverified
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
        # tweet_results/timeline/rest_id iceren GERCEK script blogu: JSON,
        # JS kodu/onek/son ek icine gomulmus olsa bile raw_decode ile ayiklanir.
        if not _has_json_marker(text):
            continue
        for piece in _extract_json_pieces(text):
            if piece not in payloads:
                payloads.append(piece)

    if not payloads:
        # Isaret script'te yok: ham HTML'de yapilandirma anahtari var mi?
        if _has_raw_structure_marker(body):
            return XHtmlParseResult("structure_suspected", "json_unparsable", [])
        return XHtmlParseResult("structure_suspected", "missing_markers", [])

    # Faz 1: tum payload'lari doku haline getir (referanslar hala ham olabilir)
    raw_docs: list = []
    for payload in payloads:
        doc = _loads_payload(payload)
        if doc is not None:
            raw_docs.append(doc)
    if not raw_docs:
        return XHtmlParseResult("structure_suspected", "json_unparsable", [])

    # Faz 2: butun dokularin birlesik referans tablosu — "$R" anahtari bir
    # script'te, kullanan zaman cizgisi baska script'te olabilir.
    index: dict = {}
    for doc in raw_docs:
        _build_key_index(doc, index)

    # Faz 3: referanslari cozer ve tweet govdesini tarariz
    complete: list = []
    incomplete = 0
    saw_timeline = False
    unresolved_refs = 0
    seen_ids: set = set()
    for doc in raw_docs:
        resolved = _resolve_value(doc, index)
        unresolved_refs += _count_unresolved_refs(resolved)
        doc_complete, doc_incomplete, doc_timeline = _walk_for_tweets(resolved, handle)
        incomplete += doc_incomplete
        saw_timeline = saw_timeline or doc_timeline
        for tweet in doc_complete:
            if tweet["status_id"] not in seen_ids:
                seen_ids.add(tweet["status_id"])
                complete.append(tweet)

    if unresolved_refs > 0:
        # Cozulemeyen "$R"/"value" referansi: cevap yapisal olarak guvenilmez
        # (gonderi bulunsa bile — parser hatasi sayilir, Nitter fallback).
        return XHtmlParseResult("structure_suspected", "json_unparsable", [])

    if complete:
        own = [t for t in complete if t.get("ownership") == "own"]
        unverified = sum(1 for t in complete if t.get("ownership") == "unverified")
        if own:
            for tweet in own:
                tweet["url"] = canonical_status_url(handle, tweet["status_id"])
            if unverified:
                # Yazi dogrulanamayanlar sessizce kabul edilmez; elenir ve loglanir.
                log(
                    f"X HTML: {unverified} gonderi yazar dogrulanamadigi icin elendi"
                    f" (@{handle})", "WARNING"
                )
            return XHtmlParseResult("ok", "", own)
        if unverified:
            # Guvenilir ayrim yok: HTML sonucu kullanilmaz, Nitter fallback.
            return XHtmlParseResult("structure_suspected", "author_unverified", [])
        # Hepsi dogrulanmis yabanci yazar: guvenilir ayrim yapildi, kendi gonderi yok.
        return XHtmlParseResult("ok", "", [])
    if incomplete > 0:
        return XHtmlParseResult("structure_suspected", "missing_fields", [])
    if saw_timeline:
        # Gecerli zaman cizgisi, tweet yok: yeni gonderi yok — alarm uretme.
        return XHtmlParseResult("ok", "", [])
    return XHtmlParseResult("structure_suspected", "missing_markers", [])


# ── Tek istekli fetch (calisma basina handle basina bir kez) ────────────────

def fetch_x_timeline(handle: str, timeout: int = 25,
                     base_wait_seconds: float = 2.5) -> XHtmlOutcome:
    """Hesabin X profil sayfasini tam OLMAK UZERE bir kez ister ve siniflandirir.

    Tek istek kurali (madde 1): calisma basina handle basina TEK HTTP istegi;
    _request_with_retry hep attempts=1 ile cagrilir, boylece gizli tekrar/retry
    olmaz. Istek basarisizsa yonetici katmandaki mevcut Nitter fallback aynen
    devreye girer.

    HTTP 403/429/timeout/baglanti hatalari network_error sinifindadir ve
    yapi degisikligi alarmi URETMEZ.
    """
    if not handle:
        return XHtmlOutcome("", "network_error", "no_handle", [])
    url = f"https://x.com/{handle}"
    try:
        response = _request_with_retry(
            url, timeout=timeout, attempts=1,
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
    if parsed.status == "network_error":
        # Erisim engeli vb. yapi degisikligi DEGILDIR; alarm uretmez.
        return XHtmlOutcome(handle, "network_error", parsed.detail, [])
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
            "status_id": status_id,
            "x_account": handle,
            "x_account_info": {"handle": handle, "author": str(tweet.get("author", "") or "")},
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
    "author_unverified": "Gonderi yazi dogrulanamadi; guvenilir ayrim yapilamadi, HTML sonucu kullanilmadi.",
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
