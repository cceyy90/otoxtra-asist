"""Shared publication threshold policy for scorer and publisher.

This module deliberately has no top-level dependency on config_loader so the
loader can reuse the sanitizer without an import cycle.
"""
from __future__ import annotations

from typing import Any

DEFAULT_PUBLISH_SCORE = 40
DEFAULT_SLOW_DAY_SCORE = 30


def _valid_threshold(value: Any, default: int) -> int:
    # Thresholds are configuration, not AI output, but accepting bool/float or
    # numeric strings here would make malformed config behave inconsistently.
    if type(value) is int and 0 <= value <= 100:
        return value
    return default


def normalize_thresholds(data: Any = None) -> dict[str, int]:
    """Return one canonical pair of thresholds, defaulting safely to 40/30."""
    if not isinstance(data, dict):
        data = {}
    raw = data.get("thresholds", data)
    if not isinstance(raw, dict):
        raw = {}

    publish = _valid_threshold(raw.get("publish_score"), DEFAULT_PUBLISH_SCORE)
    slow_day = _valid_threshold(raw.get("slow_day_score"), DEFAULT_SLOW_DAY_SCORE)
    if slow_day > publish:
        slow_day = publish
    return {"publish_score": publish, "slow_day_score": slow_day}


def sanitize_scoring_config(data: Any = None) -> dict[str, dict[str, int]]:
    """Config-loader adapter, keeping a single source for defaults/clamping."""
    return {"thresholds": normalize_thresholds(data)}


def threshold_for_post_count(today_post_count: Any, scoring_config: Any = None) -> int:
    """Use the slow-day threshold for verified integer counts 0–2 only."""
    thresholds = normalize_thresholds(scoring_config)
    if type(today_post_count) is not int or today_post_count < 0:
        return thresholds["publish_score"]
    return thresholds["slow_day_score"] if today_post_count < 3 else thresholds["publish_score"]


def active_threshold(today_post_count: Any) -> int:
    """Read the configured scoring policy and resolve today's shared threshold."""
    from core.config_loader import load_config

    try:
        config = load_config("scoring")
    except Exception:
        config = None
    return threshold_for_post_count(today_post_count, config)
