"""
core/news_cache.py - JSON Tabanli Haber Onbellegi (Yeniden Olusturulabilir Yardimci Veri)

Kurallar:
  - Atomik + fsync yazma.
  - Bozuk cache dosyasini benzersiz/tarihli .corrupt.<ts> adiyla saklayip temiz baslatma.
  - Ayni canonical_key tekrar geldiginde mukerrer kayit olusturma; gelen kayit
    mevcut kayitla GUVENLI sekilde birlestirilir (zenginlestirme):
      * bos/yok gelen deger dolu mevcut degeri ASLA ezmez,
      * icerik (metin/ozet) icin daha zengin (uzun) deger korunur,
      * liste alanlarinda (image_candidates, source_variants) tekrar olusmaz;
        mevcut gorsel adaylari ve kaynak varyantlari kaybolmaz.
  - fetched_at her zaman yeni alim zamanini, published_at gercek yayin zamanini
    temsil eder.
  - Eski (dar) cache kayitlari oldugu gibi okunur; zorunlu veri gocu ve dosyayi
    sifirlama YOKTUR. Yeni alanlar yalnizca o haber tekrar geldiginde birlestirme
    ile eklenir (kademeli, geriye donuk uyumlu zenginlesme).
  - 36 saatlik budama yalnizca news_cache.json uzerinde calisir; posted_news.json'a dokunmaz.
  - Tek haber nesnesi sablonu ITEM_FIELDS'tir. Eski cekirdek alan adlari
    (canonical_key, title, url, source, published_at, fetched_at, text) korunur.
"""

from __future__ import annotations

import copy
import fcntl
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlparse, urlunparse

from core.logger import log

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BASE_DIR, "data")

CACHE_FILE = os.path.join(_DATA_DIR, "news_cache.json")
MAX_AGE_HOURS = 36

# ── HABER NESNESI SEMASI ────────────────────────────────────────────────────
# Eski cekirdek alanlar (geriye donuk uyumluluk: ayni adlar, ayni sira).
_CORE_FIELDS = (
    "canonical_key",
    "title",
    "url",
    "source",
    "published_at",
    "fetched_at",
    "text",
)

# Kimlik/kaynak alanlari: dolu mevcut deger korunur (bos gelen deger ezmez).
_IDENTITY_TEXT_FIELDS = (
    "source_name",
    "source_priority",
    "source_instance",
    "nitter_url",
    "language",
    "topic_fingerprint",
    "rss_image_url",
    "status_id",
    "x_account",
)

# Birincil gorsel cifti: image_url + image_source BIRLIKTE ele alinir (bkz.
# _merge_image_pair). `none` gercek bir gorsel kaynagi degildir.
_IMAGE_PAIR_FIELDS = ("image_url", "image_source")

# Icerik alanlari: iki taraf da doluysa daha zengin (uzun) deger korunur;
# bos gelen deger dolu mevcut degeri asla ezmez.
_CONTENT_TEXT_FIELDS = ("summary",)  # `text` de cekirdekte: ayni zenginlestirme kuralina tabidir

# Yapisal alanlar.
_SCALAR_FIELDS = ("can_scrape_image",)       # bool: kaynak ayari (mevcut korunur)
_COUNT_FIELDS = ("trend_count",)             # int: en buyuk deger (zenginlik)
_NUMBER_FIELDS = ("trend_bonus",)            # sayisal: en buyuk deger
_DICT_FIELDS = ("x_account_info",)           # X hesap bilgisi (sozluk, anahtar bazinda)
_URL_LIST_FIELDS = ("image_candidates",)     # Gorsel URL listesi (tekrar: gorsel anahtari)
_VARIANT_LIST_FIELDS = ("source_variants",)  # {url,title,source} listesi

_TEXT_FIELDS = (
    _CORE_FIELDS + _CONTENT_TEXT_FIELDS + _IDENTITY_TEXT_FIELDS + _IMAGE_PAIR_FIELDS
)
_LIST_ITEM_FIELDS = _URL_LIST_FIELDS + _VARIANT_LIST_FIELDS
# Tek haber nesnesinin tam semasi (yeni kayitlar bu alanlarla baslar).
ITEM_FIELDS = (
    _TEXT_FIELDS + _SCALAR_FIELDS + _COUNT_FIELDS + _NUMBER_FIELDS + _DICT_FIELDS
    + _LIST_ITEM_FIELDS
)

_MISSING = object()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


def canonicalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "https").lower()
        netloc = (parsed.netloc or "").lower()
        if netloc.startswith("www."):
            netloc = netloc[4:]
        path = re.sub(r"/+$", "", parsed.path or "")
        return urlunparse((scheme, netloc, path, "", "", ""))
    except Exception:
        return raw.lower()


def make_canonical_key(article: dict[str, Any]) -> str:
    url_key = canonicalize_url(str(article.get("url") or article.get("link") or ""))
    if url_key:
        return f"url:{url_key}"
    art_id = str(article.get("id") or "").strip()
    if art_id:
        return f"id:{art_id}"
    title = re.sub(r"\s+", " ", str(article.get("title") or "").strip().lower())
    source = str(article.get("source_name") or article.get("source") or article.get("feed_name") or "").strip().lower()
    return f"ts:{source}:{title}"


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    # Klasorsuz goreli yollarda (orn. "cache.json") dirname("") hatasi olmamali.
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _empty_cache() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": _utc_now_iso(),
        "items": {},
    }


def load_cache() -> dict[str, Any]:
    if not os.path.exists(CACHE_FILE):
        return _empty_cache()
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            raise ValueError("Gecersiz news_cache.json yapisi")
        return data
    except Exception as exc:
        ts = _utc_now().strftime("%Y%m%d-%H%M%S-%f")
        corrupt_path = f"{CACHE_FILE}.corrupt.{ts}"
        try:
            os.replace(CACHE_FILE, corrupt_path)
            log(f"[NEWS_CACHE] Bozuk onbellek kurtarildi -> {corrupt_path} ({exc})", "WARNING")
        except OSError as move_exc:
            log(f"[NEWS_CACHE] Bozuk onbellek tasinamadi: {move_exc}", "ERROR")
        return _empty_cache()


def _load_cache_strict(*, allow_missing: bool = False) -> dict[str, Any]:
    """Read without quarantining or replacing an unreadable cache."""
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        if allow_missing:
            return _empty_cache()
        raise
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError("Gecersiz news_cache.json yapisi")
    return data


@contextmanager
def _cache_write_lock(*, nonblocking: bool = False):
    # Always acquire after the runner/collector lock, never the reverse.
    path = CACHE_FILE + ".lock"
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a+", encoding="utf-8") as lock:
        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
        fcntl.flock(lock.fileno(), flags)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


class _CacheArticle(dict):
    """Read-only provenance kept outside the publisher article dictionary."""
    def __init__(self, key, item):
        super().__init__(item)
        self.cache_key = key
        self.cache_snapshot = copy.deepcopy(item)


def _without_observations(item):
    result = dict(item)
    result.pop("observed_source_variants", None)
    return result


def write_observed_variants(updates: list[tuple[str, dict, list[dict]]]) -> int:
    """Update existing records only; skip stale, malformed or unavailable data."""
    if not updates:
        return 0
    with _cache_write_lock(nonblocking=True):
        cache = _load_cache_strict()
        items = cache["items"]
        changed = 0
        for key, snapshot, variants in updates:
            current = items.get(key)
            if not isinstance(current, dict) or not isinstance(snapshot, dict):
                continue
            if _without_observations(current) != _without_observations(snapshot):
                continue
            existing = current.get("observed_source_variants", [])
            if not isinstance(existing, list):
                continue
            # Preserve every pre-existing value and all metadata; skip malformed
            # or duplicate legacy entries rather than silently rewriting them.
            by_url = {}
            valid = True
            for entry in existing:
                if not isinstance(entry, dict) or not isinstance(entry.get("url"), str) or not entry["url"].strip():
                    valid = False
                    break
                if any(entry.get(field) is not None and not isinstance(entry.get(field), str)
                       for field in ("title", "source")):
                    valid = False
                    break
                url = entry["url"].strip()
                if url in by_url:
                    valid = False
                    break
                by_url[url] = len(by_url)
            if not valid:
                continue
            merged = copy.deepcopy(existing)
            for variant in variants:
                if not isinstance(variant, dict) or not isinstance(variant.get("url"), str):
                    continue
                if any(variant.get(field) is not None and not isinstance(variant.get(field), str)
                       for field in ("title", "source")):
                    continue
                url = variant["url"].strip()
                if not url:
                    continue
                if url not in by_url:
                    by_url[url] = len(merged)
                    merged.append({"url": url, "title": variant.get("title") or "", "source": variant.get("source") or ""})
                else:
                    old = merged[by_url[url]]
                    for field in ("title", "source"):
                        if not old.get(field) and variant.get(field):
                            old[field] = variant[field]
            if merged != existing:
                current["observed_source_variants"] = merged
                changed += 1
        if changed:
            _atomic_write_json(CACHE_FILE, cache)
        return changed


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


_ISO_DATE_ONLY = re.compile(
    r"(?:\d{4}-\d{2}-\d{2}|\d{8}|\d{4}-?W\d{2}(?:-?\d)?|\d{4}-?\d{3}|\d{4}-?\d{2}|\d{4})"
    r"T?(?:Z|[+-]\d{1,2}(?::?\d{2})?)?", re.I,
)


def _is_iso_date_only(value: Any) -> bool:
    return isinstance(value, str) and bool(_ISO_DATE_ONLY.fullmatch(value.strip()))


def prune_expired(cache: dict[str, Any], max_age_hours: int = MAX_AGE_HOURS) -> int:
    """36 saatlik budama. Referans zaman: once yayin tarihi, yoksa alim zamani."""
    items = cache.get("items", {})
    cutoff = _utc_now() - timedelta(hours=max_age_hours)
    to_delete = []
    for key, item in items.items():
        if not isinstance(item, dict):
            # Okunamayan kayit saklanamaz (eski kod burada cokerdi).
            to_delete.append(key)
            continue
        ref_ts = item.get("published_at") or item.get("fetched_at") or ""
        dt = _parse_iso(str(ref_ts))
        if dt is not None and dt < cutoff:
            to_delete.append(key)
    for key in to_delete:
        del items[key]
    return len(to_delete)


# ── BIRLESTIRME YARDIMCILARI ────────────────────────────────────────────────

def _as_text(value: Any) -> str:
    """Metin degerini kirpar; metin/olcek disi degerler icin bos string doner."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value).strip()
    return ""


def _is_empty(value: Any) -> bool:
    """Degerin "veri yok" sayilip sayilmadigi (bos string/None/bos liste/sozluk)."""
    if value is _MISSING or value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    if isinstance(value, (list, tuple, dict)) and len(value) == 0:
        return True
    return False


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _normalized_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


def _dedupe_list(values: Any, key_fn=None) -> list:
    """Liste alanlarini tekrarsiz hale getirir; mevcut sirayi (onceligi) korur."""
    if not isinstance(values, (list, tuple)):
        return []
    result = []
    seen = set()
    for value in values:
        if _is_empty(value):
            continue
        marker = key_fn(value) if key_fn is not None else str(value)
        if not marker or marker in seen:
            continue
        seen.add(marker)
        result.append(value)
    return result


def _image_candidate_marker(value: Any) -> str:
    """Gorsel adayi tekrar anahtari.

    Gorsel URL'leri haber URL'si gibi kanoniklestirilmez: sorgu parametreleri
    (?width=640 / ?width=1280 gibi farkli gorsel surumleri) KORUNUR; yalnizca
    sema/host buyuk-kucuk harf farki, "www." oneki, varsayilan port, fragment ve
    sondaki "/" normalize edilir. Boylece ayni gorselin gercek tekrari (ayni sema/host/
    yol/sorgu) engellenir, farkli surumleri korunur.
    """
    if isinstance(value, dict):
        try:
            return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            return repr(value)
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if not scheme or not host:
            # URL degil: yalnizca bosluk farklari normalize edilir.
            return _normalized_text(raw)
        try:
            port = parsed.port  # bozuk/aralik disi portta ValueError
        except ValueError:
            return raw.lower()
        default_port = {"http": 80, "https": 443}.get(scheme)
        netloc = host if port in (None, default_port) else f"{host}:{port}"
        # Yol buyuk-kucuk harfe duyarli olabilir: KORUNUR (yalnizca sondaki "/" atilir).
        path = re.sub(r"/+$", "", parsed.path or "")
        # Sorgu AYNEN korunur: gorsel surum parametreleri silinmez.
        return urlunparse((scheme, netloc, path, "", parsed.query or "", ""))
    except Exception:
        return raw


def _source_variant_marker(value: Any) -> str:
    if not isinstance(value, dict):
        return _image_candidate_marker(value)
    url = canonicalize_url(str(value.get("url") or value.get("link") or ""))
    title = _normalized_text(str(value.get("title") or ""))
    source = _normalized_text(str(value.get("source") or value.get("source_name") or ""))
    return f"{url}|{title}|{source}"


def _normalize_image_candidates(values: Any) -> list:
    return _dedupe_list(values, key_fn=_image_candidate_marker)


def _normalize_source_variants(values: Any) -> list:
    """Varyantlari `agent_fetcher._collect_source_variants` sozlesmesinde tutar.

    Sozlesme url/title/source uclusudur; ek anahtar uydurulmaz, mevcut degerler
    kaybolmaz ve ayni url/title/source tekrar etmez.
    """
    variants = []
    for value in _dedupe_list(values, key_fn=_source_variant_marker):
        if isinstance(value, dict):
            variants.append({
                "url": str(value.get("url") or value.get("link") or ""),
                "title": str(value.get("title") or ""),
                "source": str(value.get("source") or value.get("source_name") or ""),
            })
        else:
            text = str(value or "").strip()
            if text:
                variants.append({"url": text, "title": "", "source": ""})
    return variants


_LIST_NORMALIZERS = {
    "image_candidates": _normalize_image_candidates,
    "source_variants": _normalize_source_variants,
}


# Gercek gorsel kaynagi OLMAYAN degerler. `none` havuzun "gorsel yok" degeridir;
# `no_image`/`fallback` yayinlama tuketicisinin text-only kararini tetikleyen
# "gorsel yok" degerleridir; `unknown` ise kaynak bilgisinin eksik oldugunu
# gosterir. Ucu de kalite 0'dir ve dolu gercek kaynak karsisinda ezilir.
_NO_IMAGE_SOURCES = frozenset({"none", "no_image", "fallback"})
# Yayinci (agent_publisher) icin "gorsel yok" ANLAMI tasiyan degerler: text-only
# karari bunlara baglidir. Birlestirmede bu degerler korunur; gorsel URL'si dolu
# olsa bile gercek kaynak turetimi ile EZILMEZ (yanlislikla gorsel yayinlanmaz).
_PUBLISHER_NO_IMAGE_SOURCES = frozenset({"no_image", "fallback"})
# Gorsel kaynak kalitesi (yuksek = daha iyi). `article`: RSS girdisi disinda
# makale sayfasindan gelen birincil gorsel; `rss`: feed'in verdigi gorsel.
_IMAGE_SOURCE_QUALITY = {
    "article": 4,
    "rss": 3,
    "smart_search": 3,
    "ai_search": 2,
    "headline_card": 1,
}
# `unknown` gercek bir gorsel kaynagi DEGILDIR: kaynak bilgisinin eksik oldugunu
# gosterir (gorsel hazirlama asamasinin "kaynak bilinmiyor" degeri). Bu yuzden
# `none`/bos gibi en dusuk kademede ele alinir; bilinen gercek bir kaynak
# (`rss`, `article`, ...) geldiginde mevcut cift ezilmeden guncellenir.
_UNKNOWN_IMAGE_SOURCES = frozenset({"unknown"})
# Bilinen kaynaklar disindaki diger degerler gercek kaynak kabul edilir ve `rss`
# ile ayni kademede degerlendirilir; yine de `none`/bos/`unknown`'dan iyidir.
_OTHER_IMAGE_SOURCE_QUALITY = 3


def _image_source_quality(source: str) -> int:
    """Gorsel kaynagi kalitesi.

    `none`/bos ve `unknown` 0'dir (gercek kaynak bilgisi yok); `no_image` ve
    `fallback` da gorselsiz sayilir. Bilinen kaynaklar kademelidir, diger
    (bilinmeyen ama gercek) kaynaklar `rss` kademesindedir.
    """
    key = _normalized_text(source)
    if not key or key in _NO_IMAGE_SOURCES or key in _UNKNOWN_IMAGE_SOURCES:
        return 0
    return _IMAGE_SOURCE_QUALITY.get(key, _OTHER_IMAGE_SOURCE_QUALITY)


def _normalize_primary_image(image_url: str, image_source: str) -> tuple[str, str]:
    """Birincil gorsel ciftini tutarli hale getirir: gorsel varsa kaynak `none` olamaz.

    `none`/`no_image`/`fallback`/`unknown`/bos gercek bir gorsel kaynagi degildir.
    Gorsel URL'si dolu ama kaynak bunlardan biriyse kaynak "unknown" olarak
    isaretlenir (gorsel varken "gorsel yok" denemez); hic gorsel yoksa
    `no_image`/`fallback` anlami korunur, digerleri "none" olur.
    """
    key = _normalized_text(image_source)
    source_is_real = _image_source_quality(image_source) > 0
    if not image_url:
        if key in _NO_IMAGE_SOURCES:
            # "Gorsel yok" degerleri anlam tasir (yayinlama text-only karari):
            # korunur, uydurulmaz.
            return image_url, key
        # Kaynak bilgisi gorsel olmadan anlamsizdir (bos/unknown/bayat deger).
        return image_url, "none"
    return image_url, (image_source if source_is_real else "unknown")


def _normalize_existing_image_pair(record: dict[str, Any]) -> tuple[str, str]:
    """Mevcut (eski) kaydin gorsel ciftini birlestirme ONCESINDE tutarli hale getirir.

    Birlesik kayitlarda `image_url` dolu iken `image_source` "none"/bos kalabiliyor
    (alan hic yazilmamis veya birlestirme disi bir yazim). Boyle bir kayit yeni
    gorselsiz kayitla birlestirilince celiski kalici hale gelirdi; bu yuzden
    mevcut cift once normalize edilir.

    Eski kayitta `image_source` bos veya `none` (gorsel var ama kaynak "yok"
    diyor) ve `rss_image_url` dolu ise kaynak bilgisi kayitli veriden turetilir:
      - `image_url`, `rss_image_url` ile ayni ise -> `rss` (Feed'in verdigi gorsel)
      - farkli ise -> `article` (RSS disinda makale sayfasindan gelen gorsel)
    Bu bir tahmin degil, kayitta yazan `rss_image_url` alanina dayanan cikarimdir;
    boylece gercek `rss`/`article` kaynagi ve URL'si korunur.

    Kapsam disi birakilanlar (bilincli):
      - `rss`/`article` gibi gercek kaynaklar: aynen korunur.
      - `no_image`/`fallback`: yayincinin text-only karari; EZILMEZ.
      - `unknown`: yeni kodun "kaynak bilinmiyor" degeri; turetme yapilmaz ki
        gelen gercek kaynak onu normal sekilde yukseltebilsin.
    """
    image_url = _as_text(record.get("image_url"))
    image_source = _as_text(record.get("image_source"))
    key = _normalized_text(image_source)

    if not image_url:
        return _normalize_primary_image(image_url, image_source)

    if _image_source_quality(image_source) > 0:
        # Kaynak zaten gercek (rss/article/...): oldugu gibi korunur.
        return image_url, image_source

    if key in _PUBLISHER_NO_IMAGE_SOURCES:
        # Yayincinin text-only karari anlam tasir: bu deger EZILMEZ. (Gorsel URL'si
        # kayitta kalir; yayinci text-only kararini korur, gorsel yayinlanmaz.)
        return image_url, key

    if key in _UNKNOWN_IMAGE_SOURCES:
        # `unknown` yeni kodun "kaynak bilinmiyor" degeridir; turetme YAPILMAZ ki
        # gelen gercek kaynak (`rss`/`article`) bunu normal sekilde yukseltebilsin.
        return _normalize_primary_image(image_url, image_source)

    # Eski kayitta kaynak hic yazilmamis/bos veya `none` (gorsel var ama kaynak
    # "yok" diyor): kayitli `rss_image_url` verisinden gercek kaynak turetilir.
    rss_image_url = _as_text(record.get("rss_image_url"))
    if rss_image_url:
        same = _image_candidate_marker(image_url) == _image_candidate_marker(rss_image_url)
        return image_url, ("rss" if same else "article")

    # Kayitli veriden turetilemiyor: kaynak bilinmiyor (gorsel korunur).
    return image_url, "unknown"


def _merge_image_pair(existing_url: str, existing_source: str,
                      incoming_url: str, incoming_source: str) -> tuple[str, str]:
    """image_url + image_source ciftini TUTARLI bicimde birlestirir.

    Kurallar:
      - `none` (ve bos) gercek gorsel kaynagi degildir: gorselsiz kayit gibi ele alinir.
      - `article`, `rss`'den daha iyi bir kaynaktir.
      - Ayni kaynakta dolu mevcut URL korunur (bos gelen URL ezmez).
      - Daha iyi kaynagin gorseli varsa kaynak ve URL BIRLIKTE guncellenir; boylece
        `image_source` ile `image_url` hicbir zaman celismez.
      - Gelen daha zayif ya da gorselsizse mevcut cift aynen korunur.
    """
    old_q = _image_source_quality(existing_source) if existing_url else 0
    new_q = _image_source_quality(incoming_source) if incoming_url else 0
    if new_q > old_q:
        # Daha iyi gorsel kaynagi: URL ve kaynak BIRLIKTE guncellenir.
        return incoming_url, incoming_source
    # Ayni/daha zayif ya da gorselsiz gelen deger: mevcut cift aynen korunur.
    return existing_url, existing_source


def _merge_text(existing: str, incoming: str) -> str:
    """Icerik birlestirme: bos gelen deger dolu degeri ezmez.

    Iki taraf da doluysa ayni bilgi ise mevcut bicim korunur; farkliysa daha
    zengin (uzun) deger kazanir.
    """
    if not incoming:
        return existing
    if not existing:
        return incoming
    if _normalized_text(existing) == _normalized_text(incoming):
        return existing
    return incoming if len(incoming) > len(existing) else existing


def _merge_keep_filled(existing: str, incoming: str) -> str:
    """Dolu mevcut deger korunur; yalnizca mevcut bossa gelen deger yazilir."""
    return existing or incoming


def _merge_published_at(existing: str, incoming: str, published_at_verified: bool = False) -> str:
    """Only explicit publication evidence may replace an existing valid date."""
    if _is_iso_date_only(incoming):
        return existing
    incoming_dt = _parse_iso(incoming)
    if published_at_verified:
        return incoming if incoming_dt is not None else existing
    if _parse_iso(existing) is not None and not _is_iso_date_only(existing):
        return existing
    if incoming_dt is not None:
        return incoming
    return existing or incoming


def _verified_published_at(article: dict[str, Any]) -> str:
    """The existing published_at input alias carries explicit RSS/Atom evidence."""
    value = _as_text(article.get("published_at"))
    if _is_iso_date_only(value):
        return ""
    parsed = _parse_iso(value)
    if parsed is None:
        return ""
    try:
        return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return ""


def _merge_fetched_at(existing: str, incoming: str) -> str:
    """Yeni alim zamani temsil edilir; saat geri alinmasinda daha yeni deger korunur."""
    if not incoming:
        return existing
    existing_dt, incoming_dt = _parse_iso(existing), _parse_iso(incoming)
    if existing_dt is not None and incoming_dt is not None and incoming_dt < existing_dt:
        return existing
    return incoming


def _normalize_incoming(article: dict[str, Any], key: str) -> dict[str, Any]:
    """Fetch katmanindan gelen ham haberi haber nesnesi semasina cevirir.

    Mevcut davranis korunur: `text` icin text/summary/content sirasi, `url` icin
    url/link, `published_at` icin published_at/published; kaynak adi bos ise URL
    host'una (o da yoksa "unknown") dusulur.
    """
    raw_url = str(article.get("url") or article.get("link") or "").strip()
    real_text = str(article.get("text") or article.get("summary") or article.get("content") or "").strip()

    source_name = str(article.get("source_name") or article.get("source") or article.get("feed_name") or "").strip()
    if not source_name and raw_url:
        netloc = (urlparse(raw_url).netloc or "").lower()
        source_name = netloc[4:] if netloc.startswith("www.") else netloc
    if not source_name:
        source_name = "unknown"
        log(f"[NEWS_CACHE] Kaynak adi bos, fallback='unknown' atandi (key={key})", "WARNING")

    verified_published = _verified_published_at(article)
    fallback_published = _as_text(article.get("published"))
    if _is_iso_date_only(fallback_published):
        fallback_published = ""
    incoming: dict[str, Any] = {
        "canonical_key": key,
        "title": str(article.get("title") or "").strip(),
        "url": raw_url,
        "source": source_name,
        # published_at is explicit evidence only when supplied by the fetcher;
        # the legacy published alias remains available for updated fallback.
        "published_at": verified_published or fallback_published,
        "fetched_at": _utc_now_iso(),
        "text": real_text,
        "source_name": source_name,
        "summary": str(article.get("summary") or "").strip(),
    }
    for field in _IDENTITY_TEXT_FIELDS:
        if field == "source_name":
            continue
        text_value = _as_text(article.get(field))
        if text_value:
            incoming[field] = text_value

    # Birincil gorsel cifti: gorsel URL'si ve kaynagi BIRLIKTE normalize edilir.
    image_url, image_source = _normalize_primary_image(
        _as_text(article.get("image_url")),
        _as_text(article.get("image_source")),
    )
    incoming["image_url"] = image_url
    incoming["image_source"] = image_source

    for field in _SCALAR_FIELDS:
        if field in article and article.get(field) is not None:
            incoming[field] = article.get(field)

    for field in _COUNT_FIELDS:
        try:
            number = int(article.get(field))
        except (TypeError, ValueError):
            continue
        if number >= 0:
            incoming[field] = number

    for field in _NUMBER_FIELDS:
        if _is_number(article.get(field)):
            incoming[field] = article.get(field)

    for field in _DICT_FIELDS:
        value = article.get(field)
        if isinstance(value, dict) and value:
            incoming[field] = dict(value)

    for field in _LIST_ITEM_FIELDS:
        values = _LIST_NORMALIZERS[field](article.get(field))
        if values:
            incoming[field] = values

    return incoming


def _bootstrap_record(article: dict[str, Any], key: str) -> dict[str, Any]:
    """Yeni kayit: tum haber nesnesi semasi (bos alanlar dahil) doldurulur."""
    incoming = _normalize_incoming(article, key)
    record: dict[str, Any] = {}
    for field in ITEM_FIELDS:
        if field in incoming:
            record[field] = incoming[field]
        elif field in _LIST_ITEM_FIELDS:
            record[field] = []
        elif field in _COUNT_FIELDS:
            record[field] = 1
        elif field in _NUMBER_FIELDS:
            record[field] = 0
        elif field in _SCALAR_FIELDS:
            record[field] = True
        elif field in _DICT_FIELDS:
            record[field] = {}
        else:
            record[field] = ""
    record["canonical_key"] = record.get("canonical_key") or key
    return record


def _merged_list(existing_values: Any, incoming_values: Any, normalizer) -> list:
    """Liste birlestirme: mevcut degerler (oncelik) korunur, gelen degerler eklenir."""
    combined = []
    if isinstance(existing_values, (list, tuple)):
        combined.extend(existing_values)
    if isinstance(incoming_values, (list, tuple)):
        combined.extend(incoming_values)
    return normalizer(combined)


def merge_item(existing: dict[str, Any], incoming: dict[str, Any],
               published_at_verified: bool = False) -> dict[str, Any]:
    """Mevcut kayitla gelen kaydi guvenli sekilde birlestirir (zenginlestirme).

    Kurallar:
      - Bos gelen deger mevcut dolu degeri EZMEZ.
      - Icerik (text/summary) icin dolu ve daha zengin olan korunur.
      - fetched_at yeni alim zamani, published_at gercek yayin zamanidir.
      - Yalnizca acik yayin tarihi mevcut gecerli tarihi duzeltir; fallback ezmez.
        Dogrulama, normalize kaydin alanindan degil, cagiranin bayragindan gelir.
      - Listeler birlestirilir ve tekrarsiz tutulur; mevcut gorsel adaylari ve
        kaynak varyantlari kaybolmaz.
      - Semada tanimli olmayan mevcut alanlar da korunur (veri kaybi yok).
    """
    merged: dict[str, Any] = dict(existing)

    # Birincil gorsel cifti tek adimda, tutarli bicimde birlestirilir.
    # Eski (mevcut) kayit once normalize edilir: `image_url` dolu iken
    # `image_source` "none"/bos kalmis kayitlar celiskiyi kalicilastirmasin.
    existing_image_url, existing_image_source = _normalize_existing_image_pair(existing)
    merged["image_url"], merged["image_source"] = _merge_image_pair(
        existing_image_url,
        existing_image_source,
        _as_text(incoming.get("image_url")),
        _as_text(incoming.get("image_source")),
    )

    for field in _TEXT_FIELDS:
        if field == "canonical_key" or field in _IMAGE_PAIR_FIELDS:
            continue
        old_value = _as_text(existing.get(field))
        new_value = _as_text(incoming.get(field))
        if field == "fetched_at":
            merged[field] = _merge_fetched_at(old_value, new_value)
        elif field == "published_at":
            merged[field] = _merge_published_at(old_value, new_value, published_at_verified)
        elif field == "text" or field in _CONTENT_TEXT_FIELDS:
            merged[field] = _merge_text(old_value, new_value)
        else:
            # title/url/source + kimlik alanlari: dolu deger korunur.
            merged[field] = _merge_keep_filled(old_value, new_value)

    merged["canonical_key"] = str(incoming.get("canonical_key") or existing.get("canonical_key") or "")

    for field in _SCALAR_FIELDS:
        # Kaynak ayari (can_scrape_image) bir politika bayragidir: mevcut deger
        # korunur, yalnizca kayitta hic yoksa gelen deger yazilir.
        if not isinstance(existing.get(field), bool):
            new_value = incoming.get(field)
            merged[field] = new_value if isinstance(new_value, bool) else True

    for field in _COUNT_FIELDS + _NUMBER_FIELDS:
        old_value = existing.get(field)
        new_value = incoming.get(field)
        if _is_number(old_value):
            merged[field] = max(old_value, new_value) if _is_number(new_value) else old_value
        elif _is_number(new_value):
            merged[field] = new_value
        else:
            merged[field] = old_value if old_value is not None else (1 if field in _COUNT_FIELDS else 0)

    for field in _DICT_FIELDS:
        old_value = existing.get(field)
        new_value = incoming.get(field)
        if isinstance(old_value, dict) and isinstance(new_value, dict):
            combined = dict(new_value)
            combined.update({k: v for k, v in old_value.items() if not _is_empty(v)})
            merged[field] = combined
        elif isinstance(new_value, dict):
            merged[field] = new_value
        elif isinstance(old_value, dict):
            merged[field] = old_value

    for field in _LIST_ITEM_FIELDS:
        merged[field] = _merged_list(existing.get(field), incoming.get(field), _LIST_NORMALIZERS[field])

    return merged


def _read_existing_item(items: dict[str, Any], key: str) -> Optional[dict[str, Any]]:
    """Ayni canonical_key icin mevcut kaydi dondurur (okunamayan kayit icin None)."""
    existing = items.get(key, _MISSING)
    if existing is _MISSING or existing is None:
        return None
    if not isinstance(existing, dict):
        log(f"[NEWS_CACHE] Okunamayan kayit yeniden olusturuluyor (key={key})", "WARNING")
        return None
    return existing


def _find_existing_identity(items: dict[str, Any], key: str,
                            article: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]]]:
    """Eski URL anahtarlarini status ID ile baglar; ikinci haber kaydi olusturmaz."""
    existing = _read_existing_item(items, key)
    if existing is not None:
        return key, existing

    incoming_status = _as_text(article.get("status_id"))
    incoming_account = _as_text(article.get("x_account")).lstrip("@").casefold()
    incoming_source = _as_text(article.get("source_name") or article.get("source")).casefold()
    incoming_url = canonicalize_url(_as_text(article.get("url") or article.get("link")))
    for existing_key, item in items.items():
        if not isinstance(item, dict):
            continue
        old_status = _as_text(item.get("status_id"))
        old_account = _as_text(item.get("x_account")).lstrip("@").casefold()
        old_source = _as_text(item.get("source_name") or item.get("source")).casefold()
        if incoming_status and old_status == incoming_status:
            if incoming_account and old_account == incoming_account:
                return existing_key, item
            if not incoming_account and not old_account and incoming_source == old_source:
                return existing_key, item
        # URL identity supports gradual enrichment of pre-status-ID cache entries.
        if incoming_url and incoming_url == canonicalize_url(_as_text(item.get("url"))):
            return existing_key, item
    return key, None


def read_articles() -> list[dict[str, Any]]:
    """Publisher read; retain the real item key outside the article payload."""
    try:
        cache = _load_cache_strict(allow_missing=True)
    except Exception as exc:
        log(f"[NEWS_CACHE] Onbellek okunamadi: {exc}", "WARNING")
        return []
    return [_CacheArticle(key, item) for key, item in cache["items"].items()
            if isinstance(item, dict)]


def upsert_articles(articles: list[dict[str, Any]],
                    max_age_hours: int = MAX_AGE_HOURS) -> dict[str, int]:
    with _cache_write_lock():
        return _upsert_articles_locked(articles, max_age_hours)


def _upsert_articles_locked(articles: list[dict[str, Any]],
                            max_age_hours: int) -> dict[str, int]:
    """Ham haberleri onbellege yazar; ayni canonical_key zenginlestirilerek birlestirilir.

    Donus sozlesmesi geriye donuk uyumludur:
        added / skipped_duplicate / pruned / total_cached
    `skipped_duplicate` korunur: artik "yeni kayit OLUSTURULMADI" anlamindadir
    (mukerrer gelen kayit atilmaz, mevcut kayda birlestirilir). Birlestirme
    sayisi `merged` alaninda ayrica raporlanir; `added + skipped_duplicate`
    cekilen gecerli haber sayisina esittir.
    """
    cache = _load_cache_strict(allow_missing=True)
    items = cache.get("items")
    if not isinstance(items, dict):
        items = {}
        cache["items"] = items
    added = 0
    merged_count = 0
    skipped_dup = 0

    for art in articles or []:
        if not isinstance(art, dict):
            continue
        key = make_canonical_key(art)
        if not key or key == "ts::":
            continue

        existing_key, existing = _find_existing_identity(items, key, art)
        if existing is None:
            items[key] = _bootstrap_record(art, key)
            added += 1
            continue

        incoming = _normalize_incoming(art, existing_key)
        old_url = canonicalize_url(_as_text(existing.get("url")))
        new_url = canonicalize_url(_as_text(art.get("url") or art.get("link")))
        same_url = bool(old_url and new_url and old_url == new_url)
        if old_url and new_url and old_url != new_url:
            variant = {
                "url": _as_text(art.get("url") or art.get("link")),
                "title": _as_text(art.get("title")),
                "source": _as_text(art.get("source_name") or art.get("source")),
            }
            incoming["source_variants"] = _LIST_NORMALIZERS["source_variants"](
                [*(existing.get("source_variants") or []), variant]
            )
        verified = same_url and bool(_verified_published_at(art))
        items[existing_key] = merge_item(existing, incoming, published_at_verified=verified)
        merged_count += 1
        skipped_dup += 1

    pruned = prune_expired(cache, max_age_hours=max_age_hours)
    cache["updated_at"] = _utc_now_iso()
    _atomic_write_json(CACHE_FILE, cache)

    return {
        "added": added,
        "skipped_duplicate": skipped_dup,
        "merged": merged_count,
        "pruned": pruned,
        "total_cached": len(items),
    }
