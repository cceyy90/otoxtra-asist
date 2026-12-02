"""
core/shadow_collector.py - Bagimsiz Golge Haber Toplayici

Kurallar:
  - Mevcut data/.calisiyor.lock kilidini non-blocking flock ile kullanir; kilit mesgulse atlar.
  - orchestrator.main(), agent_publisher, Telegram bildirimi, last_check_time,
    pipeline.json ve posted_news.json uzerinde HICBIR yan etki olusturmaz.
  - Yalnizca news_cache.json'a yazar.
"""

from __future__ import annotations

import fcntl
import os
from typing import Any, Callable, Optional

from core import news_cache
from core.logger import log

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCK_FILE = os.path.join(_BASE_DIR, "data", ".calisiyor.lock")


def _default_fetch_articles() -> list[dict[str, Any]]:
    import agents.agent_fetcher as agent_fetcher
    import agents.fetcher_utils as fetcher_utils

    orig_af = getattr(agent_fetcher, "_record_nitter_instance_result", None)
    orig_fu = getattr(fetcher_utils, "_record_nitter_instance_result", None)
    noop = lambda *args, **kwargs: None

    try:
        if orig_af is not None:
            agent_fetcher._record_nitter_instance_result = noop
        if orig_fu is not None:
            fetcher_utils._record_nitter_instance_result = noop
        articles, _source_health = agent_fetcher.fetch_all_feeds()
        return articles or []
    finally:
        if orig_af is not None:
            agent_fetcher._record_nitter_instance_result = orig_af
        if orig_fu is not None:
            fetcher_utils._record_nitter_instance_result = orig_fu


def run_shadow_collect(
    articles_provider: Optional[Callable[[], list[dict[str, Any]]]] = None,
) -> dict[str, Any]:
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    lock_fd = open(LOCK_FILE, "a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("[SHADOW_COLLECT] data/.calisiyor.lock mesgul, golge toplama atlandi.", "INFO")
            return {"skipped": True, "reason": "lock_busy"}

        provider = articles_provider or _default_fetch_articles
        articles = provider() or []
        stats = news_cache.upsert_articles(articles)
        log(
            f"[SHADOW_COLLECT] Tamamlandi: cekilen={len(articles)}, "
            f"eklenen={stats['added']}, dup_atlanan={stats['skipped_duplicate']}, "
            f"budanan={stats['pruned']}, toplam={stats['total_cached']}",
            "INFO",
        )
        return {"skipped": False, "fetched": len(articles), **stats}
    finally:
        try:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fd.close()
