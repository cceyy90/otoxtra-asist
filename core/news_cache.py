"""
core/news_cache.py - JSON Tabanli Haber Onbellegi (Yeniden Olusturulabilir Yardimci Veri)

Kurallar:
  - Atomik + fsync yazma.
  - Bozuk cache dosyasini benzersiz/tarihli .corrupt.<ts> adiyla saklayip temiz baslatma.
  - Ayni canonical_key tekrar geldiginde mukerrer kayit olusturmama.
  - 36 saatlik budama yalnizca news_cache.json uzerinde calisir; posted_news.json'a dokunmaz.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlparse, urlunparse

from core.logger import log

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_BASE_DIR, "data")

CACHE_FILE = os.path.join(_DATA_DIR, "news_cache.json")
MAX_AGE_HOURS = 36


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
    os.makedirs(os.path.dirname(path), exist_ok=True)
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


def _parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def prune_expired(cache: dict[str, Any], max_age_hours: int = MAX_AGE_HOURS) -> int:
    items = cache.get("items", {})
    cutoff = _utc_now() - timedelta(hours=max_age_hours)
    to_delete = []
    for key, item in items.items():
        ref_ts = item.get("published_at") or item.get("fetched_at") or ""
        dt = _parse_iso(str(ref_ts))
        if dt is not None and dt < cutoff:
            to_delete.append(key)
    for key in to_delete:
        del items[key]
    return len(to_delete)


def upsert_articles(articles: list[dict[str, Any]], max_age_hours: int = MAX_AGE_HOURS) -> dict[str, int]:
    cache = load_cache()
    items = cache.setdefault("items", {})
    added = 0
    skipped_dup = 0

    for art in articles:
        if not isinstance(art, dict):
            continue
        key = make_canonical_key(art)
        if not key or key == "ts::":
            continue
        if key in items:
            skipped_dup += 1
            continue

        real_text = str(art.get("text") or art.get("summary") or art.get("content") or "").strip()
        raw_url = str(art.get("url") or art.get("link") or "").strip()
        source_name = str(art.get("source_name") or art.get("source") or art.get("feed_name") or "").strip()
        if not source_name and raw_url:
            netloc = (urlparse(raw_url).netloc or "").lower()
            source_name = netloc[4:] if netloc.startswith("www.") else netloc
        if not source_name:
            source_name = "unknown"
            log(f"[NEWS_CACHE] Kaynak adi bos, fallback='unknown' atandi (key={key})", "WARNING")

        items[key] = {
            "canonical_key": key,
            "title": str(art.get("title") or "").strip(),
            "url": raw_url,
            "source": source_name,
            "published_at": str(art.get("published_at") or art.get("published") or "").strip(),
            "fetched_at": _utc_now_iso(),
            "text": real_text,
        }
        added += 1

    pruned = prune_expired(cache, max_age_hours=max_age_hours)
    cache["updated_at"] = _utc_now_iso()
    _atomic_write_json(CACHE_FILE, cache)

    return {
        "added": added,
        "skipped_duplicate": skipped_dup,
        "pruned": pruned,
        "total_cached": len(items),
    }
