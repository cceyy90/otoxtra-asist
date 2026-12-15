"""core/shadow_matcher_measure.py - Golge eslesme olcumu (salt okunur cache).

Kurallar:
  - news_cache.json'u YALNIZCA OKUR: bozuk dosya karantinaya alinmaz, cache'e
    hicbir yazma/taisma yapilmaz (news_cache.load_cache'ten farki budur).
  - Golge toplama (shadow_collector), yayin akisi, haber secimi ve paylasim
    kararlarina bagimsizdir; collector davranisina dokunmaz.
  - Matcher algoritmasina dokunmaz: core.shadow_matcher.match_articles aynen
    kullanilir; HIGH/MEDIUM/LOW dagilimi ve degerlendirme icin gerekli cift
    ayrintilari AYRI olcum dosyasina yazilir (varsayilan:
    data/shadow_matcher_measure.json).
  - Tekrar calistirilabilir: olcum dosyasi her calismada oldugu gibi atomik
    olarak YENIDEN YAZILIR; ayni haberler kontrolsuz cogalmaz.
  - Cikti yolu --cache veya varsayilan haber onbellegi dosyasiyla ayniysa
    (baglar dahil) olcum DURDURULUR.

Kullanim:
    python -m core.shadow_matcher_measure
    python -m core.shadow_matcher_measure --cache /yol/news_cache.json --cikti /yol/cikti.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Optional

from core import shadow_matcher
from core.logger import log
from core.news_cache import CACHE_FILE, _atomic_write_json

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUTPUT_FILE = os.path.join(_BASE_DIR, "data", "shadow_matcher_measure.json")


class CiktiCacheCakismasi(Exception):
    """Cikti yolu cache dosyasiyla ayni; olcum durdurulur, cache'e yazilmaz."""


def _ayni_dosya(sol: str, sag: str) -> bool:
    """Iki yolun ayni dosyaya baktigini dogrular (symlink/hardlink dahil)."""
    if os.path.realpath(sol) == os.path.realpath(sag):
        return True
    try:
        return os.path.samefile(sol, sag)
    except OSError:
        return False


def load_cache_readonly(cache_file: str) -> dict[str, Any]:
    """Cache'i salt okunur acar; bozuk dosyayi karantinaya ALMAZ."""
    with open(cache_file, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError(f"Gecersiz news_cache yapisi: {cache_file}")
    return data


def measure(cache_file: str = CACHE_FILE, output_file: str = DEFAULT_OUTPUT_FILE) -> dict[str, Any]:
    """Havuzu eslestirir; HIGH/MEDIUM/LOW sonuclarini olcum dosyasina yazar."""
    # Klasorsuz goreli ciktiler (orn. sonuc.json) atomik yazmada dirname("")
    # hatasi vermesin diye mutlak yola cevrilir.
    output_file = os.path.abspath(output_file)
    if _ayni_dosya(cache_file, output_file) or _ayni_dosya(CACHE_FILE, output_file):
        raise CiktiCacheCakismasi(
            f"Cikti yolu cache ile ayni olamaz, olcum durduruldu: {output_file}"
        )
    cache = load_cache_readonly(cache_file)
    items = [item for item in cache["items"].values() if isinstance(item, dict)]
    result = shadow_matcher.match_articles(items)

    pairs = result.get("pairs", [])
    distribution = {
        shadow_matcher.CONFIDENCE_HIGH: 0,
        shadow_matcher.CONFIDENCE_MEDIUM: 0,
        shadow_matcher.CONFIDENCE_LOW: 0,
    }
    for pair in pairs:
        confidence = pair.get("confidence")
        if confidence in distribution:
            distribution[confidence] += 1

    # Her observation tam olarak bir cluster'dadir: id -> makale eslesmesi oradan.
    observations: dict[str, Any] = {}
    clusters = []
    for cluster in result.get("clusters", []):
        for obs_id, article in zip(cluster.get("observation_ids", []), cluster.get("observations", [])):
            observations[obs_id] = article
        clusters.append({
            "cluster_id": cluster.get("cluster_id"),
            "confidence": cluster.get("confidence"),
            "auto_merged": cluster.get("auto_merged"),
            "observation_ids": list(cluster.get("observation_ids", [])),
        })

    record = {
        "version": 1,
        "run_at": datetime.now(timezone.utc).isoformat(),
        "cache_file": os.path.abspath(cache_file),
        "cache_updated_at": str(cache.get("updated_at") or ""),
        "observation_count": result.get("observation_count", len(items)),
        "pair_count": len(pairs),
        "distribution": distribution,
        "auto_merged_cluster_count": result.get("auto_merged_cluster_count", 0),
        "unmerged_candidate_count": result.get("unmerged_candidate_count", 0),
        "observations": observations,
        "clusters": clusters,
        "pairs": pairs,
    }
    _atomic_write_json(output_file, record)
    return record


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="otoXtra golge eslesme olcumu (salt okunur cache)")
    parser.add_argument("--cache", default=CACHE_FILE,
                        help="Haber onbellegi yolu (varsayilan: data/news_cache.json)")
    parser.add_argument("--cikti", default=DEFAULT_OUTPUT_FILE,
                        help="Olcum dosyasi yolu (varsayilan: data/shadow_matcher_measure.json)")
    args = parser.parse_args(argv)

    try:
        record = measure(args.cache, args.cikti)
    except CiktiCacheCakismasi as exc:
        log(f"[SHADOW_MATCH_MEASURE] {exc}", "ERROR")
        return 1
    except FileNotFoundError:
        log(f"[SHADOW_MATCH_MEASURE] Haber onbellegi bulunamadi: {args.cache}", "ERROR")
        return 1
    except ValueError as exc:
        log(f"[SHADOW_MATCH_MEASURE] Onbellek okunamadi (dosya degistirilmedi): {exc}", "ERROR")
        return 1
    except OSError as exc:
        log(f"[SHADOW_MATCH_MEASURE] Dosya hatasi: {exc}", "ERROR")
        return 1

    dist = record["distribution"]
    log(f"[SHADOW_MATCH_MEASURE] Haber: {record['observation_count']}, cift: {record['pair_count']} "
        f"(high={dist['high']}, medium={dist['medium']}, low={dist['low']})")
    log(f"[SHADOW_MATCH_MEASURE] Olcum dosyasi: {os.path.abspath(args.cikti)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
