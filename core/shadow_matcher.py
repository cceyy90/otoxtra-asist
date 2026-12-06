"""Independent, non-destructive matching for shadow news observations.

This module deliberately has no dependency on the publishing pipeline, the
persistent news cache, external services, or third-party packages.  It scores
pairs of observations and creates clusters only for high-confidence pairs.
Medium/low confidence pairs remain review candidates; original observations
are copied into the result so source-specific information is never discarded.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import unicodedata
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from difflib import SequenceMatcher
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse


CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"

_TRACKING_PARAMS = {
    # Explicit ad/campaign identifiers only. Generic keys such as `source`
    # and `ref` are deliberately retained because publishers may use them as
    # article identifiers.
    "fbclid", "gclid", "dclid", "yclid", "mc_cid", "mc_eid", "igshid",
}
_TRACKING_PREFIXES = ("utm_",)

_X_TWITTER_HOSTS = frozenset({"x.com", "www.x.com", "twitter.com", "www.twitter.com"})
# Explicitly supported Nitter hosts from the current feed/instance allowlist.
# Do not infer Nitter identity from an arbitrary `/<user>/status/<id>` path.
_SUPPORTED_NITTER_HOSTS = frozenset({
    "nitter.kareem.one", "nitter.meowing.monster", "nitter.netbub.com",
    "shitter.thepixora.com", "nitter.jaydenha.uk", "nitter.zebes.info",
    "nitter.kabii.moe", "nitter.wisq.net", "nt.vern.cc",
    "nitter.anoxinon.de", "nitter.freedit.eu", "x.n0g.xyz", "tw.eir-nya.gay",
})

# Product identifiers used as a conservative contradiction signal. This list
# is intentionally small and extendable; it is not used to decide a match.
_PRODUCT_ALIASES = {
    "berlingo": {"berlingo"},
    "rifter": {"rifter"},
    "t10f": {"t10f"},
    "model y": {"model", "y"},
    "model 3": {"model", "3"},
    "atto 3": {"atto", "3"},
    "ioniq 5": {"ioniq", "5"},
    "ioniq 6": {"ioniq", "6"},
    "tucson": {"tucson"},
    "rav4": {"rav4"},
    "308": {"308"},
}

# Event families help distinguish separate stories about the same vehicle.
# A disjoint pair is only a veto on automatic fuzzy merging, never on a strong
# shared URL/tweet identity.
_EVENT_TERMS = {
    "pricing": {"fiyat", "fiyati", "fiyatlari", "zam", "indirim", "pahali", "ucuz"},
    "launch": {"tanitildi", "tanitti", "lansman", "siparis", "satisa", "sunuldu", "basladi", "piyasaya"},
    "sales": {"satis", "satislari", "satisi", "rekor", "adet", "teslimat", "pazar"},
    "recall_safety": {"geri", "cagirma", "cagrildi", "guvenlik", "kaza", "ariza", "yangin"},
    "range_charging": {"menzil", "sarj", "batarya", "pil"},
    "production": {"uretim", "fabrika", "uretecek", "uretiliyor", "bant"},
    "policy": {"otv", "vergi", "tesvik", "duzenleme", "muafiyet"},
    "design_equipment": {"renk", "renkleri", "secenekleri", "tasarim", "tasarimi", "gorunum", "donanim", "ozellik", "ozellikleri", "paket"},
    "software_update": {"yazilim", "yazilimi", "guncelleme", "guncellemesi", "surum", "surumu", "firmware", "software", "update", "updates"},
}

_SOFTWARE_ANNOUNCEMENT_TERMS = {
    "duyuruldu", "duyurdu", "aciklandi", "acikladi", "announced", "announcement",
}
_SOFTWARE_ROLLOUT_TERMS = {
    "basladi", "baslatildi", "dagitiliyor", "dagitima", "yayinda", "yayina",
    "kullanimda", "available", "rollout", "rolling",
}
_VERSION_RE = re.compile(
    r"(?<![a-z0-9])(?:v(?:ersion)?\s*)?\d+(?:[._-]\d+)+(?![a-z0-9])",
    flags=re.IGNORECASE,
)
_VERSION_LABEL_RE = re.compile(
    r"(?<![a-z0-9])(?:v|version|surum)\s*([0-9]+(?:[._-][0-9]+)*)(?![a-z0-9])",
    flags=re.IGNORECASE,
)
_PRICE_RE = re.compile(
    r"(?<![\w.,])(?P<amount>\d+(?:[.,]\d+)*)(?:\s*(?P<scale>milyon|bin)"
    r"(?:\s*(?P<extra>\d+(?:[.,]\d+)*)\s*bin)?\s*)?"
    r"\s*(?:tl\b|₺|lira\b)",
    flags=re.IGNORECASE,
)
_PRICE_EVENT_FAMILIES = {"pricing", "launch", "sales"}
_PRICE_MATCH_TOLERANCE = Decimal("0.015")

# High-frequency editorial language is not useful evidence that two stories
# are the same. Prefix filtering catches common Turkish suffix variants too.
_CONTENT_GENERIC_PREFIXES = (
    "acikla", "duyur", "paylas", "bilgi", "detay", "ozellik", "model",
    "arac", "otomobil", "haber", "gelis", "yeni", "guncel", "turkiye",
    "konu", "ilgili", "hakkinda", "yer al", "ortaya", "cik",
)
_CONTENT_GENERIC_WORDS = {
    "icin", "ile", "olarak", "bir", "bu", "ve", "daha", "tum", "ise",
    "var", "yok", "oldu", "olacak", "edildi", "ediyor", "sunuyor", "sunuluyor",
    "the", "and", "for", "from", "with", "new", "latest", "details", "about",
}


def _text(value: Any) -> str:
    """Convert a possibly malformed field to a safe string."""
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def normalize_text(value: Any) -> str:
    """Normalize Turkish/Unicode text and punctuation for comparisons."""
    raw = _text(value).replace("ı", "i").replace("İ", "i")
    raw = unicodedata.normalize("NFKD", raw.casefold())
    raw = "".join(char for char in raw if not unicodedata.combining(char))
    # Preserve letters and digits; punctuation becomes a token boundary.
    return " ".join(re.findall(r"[a-z0-9]+", raw))


def canonicalize_url(value: Any) -> str:
    """Canonicalize an absolute HTTP(S) URL without redirect lookups.

    Scheme and non-default port are preserved: collapsing them can identify
    different services as the same URL. Only known campaign parameters and
    fragments are removed. Query parameter names, values, and order otherwise
    remain intact.
    """
    raw = _text(value)
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        scheme = parsed.scheme.casefold()
        if scheme not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None:
            return ""
        host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if host.startswith("www."):
            host = host[4:]
        port = parsed.port  # raises ValueError for malformed/out-of-range ports
        default_port = 80 if scheme == "http" else 443
        netloc = f"[{host}]" if ":" in host else host
        if port is not None and port != default_port:
            netloc = f"{netloc}:{port}"
        # Keep path case and repeated slashes: both can be meaningful to servers.
        path = parsed.path or "/"
        if path != "/" and path.endswith("/") and not path.endswith("//"):
            path = path[:-1]
        query = []
        for key, val in parse_qsl(parsed.query, keep_blank_values=True):
            lower_key = key.casefold()
            if lower_key in _TRACKING_PARAMS or lower_key.startswith(_TRACKING_PREFIXES):
                continue
            query.append((key, val))
        return urlunparse((scheme, netloc, path, "", urlencode(query, doseq=True), ""))
    except (TypeError, ValueError, UnicodeError):
        return ""


def nitter_tweet_id(value: Any) -> str:
    """Extract status IDs only from X/Twitter or explicitly supported Nitter hosts."""
    raw = _text(value)
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        scheme = parsed.scheme.casefold()
        host = (parsed.hostname or "").rstrip(".").casefold()
        if scheme not in {"http", "https"} or not host:
            return ""
        _ = parsed.port  # validate malformed/out-of-range port syntax
        if parsed.username is not None or parsed.password is not None:
            return ""
        if host not in _X_TWITTER_HOSTS and host not in _SUPPORTED_NITTER_HOSTS:
            return ""
        match = re.fullmatch(r"/[^/]+/status/(\d+)/?", parsed.path or "", flags=re.IGNORECASE)
        return match.group(1) if match else ""
    except (TypeError, ValueError):
        return ""


def _word_tokens(value: Any) -> set[str]:
    return set(normalize_text(value).split())


def _similarity_normalized(a: str, b: str, a_tokens: set[str], b_tokens: set[str]) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    union = a_tokens | b_tokens
    jaccard = len(a_tokens & b_tokens) / len(union) if union else 0.0
    sequence = (
        SequenceMatcher(None, a, b, autojunk=False).ratio()
        + SequenceMatcher(None, b, a, autojunk=False).ratio()
    ) / 2
    return round(0.65 * jaccard + 0.35 * sequence, 6)


def _similarity(left: Any, right: Any) -> float:
    a, b = normalize_text(left), normalize_text(right)
    return _similarity_normalized(a, b, set(a.split()), set(b.split()))


def _published_value(article: dict[str, Any]) -> Any:
    """Return the first parseable publication date, not merely first nonempty field."""
    for key in ("published_at", "published", "date", "pubDate"):
        value = article.get(key)
        if value in (None, ""):
            continue
        parsed = _parse_datetime(value)
        if parsed is not None:
            return parsed
    return None


def _parse_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time.min)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            numeric = float(value)
            if not math.isfinite(numeric):
                return None
            dt = datetime.fromtimestamp(numeric, tz=timezone.utc)
        except (OverflowError, OSError, TypeError, ValueError):
            return None
    else:
        raw = _text(value)
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            try:
                dt = parsedate_to_datetime(raw)
            except (TypeError, ValueError, OverflowError):
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        return None


def _time_delta_hours(left: dict[str, Any], right: dict[str, Any]) -> Optional[float]:
    a, b = _parse_datetime(_published_value(left)), _parse_datetime(_published_value(right))
    if a is None or b is None:
        return None
    return round(abs((a - b).total_seconds()) / 3600, 3)


def _content(article: dict[str, Any]) -> str:
    for key in ("text", "content", "summary", "description"):
        value = _text(article.get(key))
        if value:
            return value
    return ""


def _informative_content_tokens(value: Any) -> set[str]:
    tokens = _word_tokens(value)
    return {
        token for token in tokens
        if len(token) >= 4
        and token not in _CONTENT_GENERIC_WORDS
        and not token.startswith(_CONTENT_GENERIC_PREFIXES)
    }


def _product_markers_from_tokens(tokens: set[str]) -> set[str]:
    return {
        marker for marker, parts in _PRODUCT_ALIASES.items()
        if parts.issubset(tokens)
    }


def _product_markers(title: str) -> set[str]:
    return _product_markers_from_tokens(_word_tokens(title))


def _parse_localized_number(value: str) -> Decimal:
    """Parse common Turkish price formatting without treating punctuation as scale."""
    if "." in value and "," in value:
        decimal_sep = "." if value.rfind(".") > value.rfind(",") else ","
        integer, fraction = value.rsplit(decimal_sep, 1)
        return Decimal(re.sub(r"[.,]", "", integer) + "." + fraction)
    parts = re.split(r"[.,]", value)
    if len(parts) > 1 and all(len(part) == 3 for part in parts[1:]):
        return Decimal("".join(parts))
    return Decimal(value.replace(",", "."))


def _explicit_large_prices(value: Any) -> set[int]:
    prices = set()
    for match in _PRICE_RE.finditer(_text(value)):
        try:
            amount = _parse_localized_number(match.group("amount"))
            scale = (match.group("scale") or "").casefold()
            extra = _parse_localized_number(match.group("extra")) if match.group("extra") else Decimal(0)
        except (InvalidOperation, ValueError):
            continue
        if scale == "milyon":
            amount = amount * 1_000_000 + extra * 1_000
        elif scale == "bin":
            amount *= 1_000
        price = int(amount)
        if price >= 100_000:
            prices.add(price)
    return prices


def _shared_price_product_event(left: dict[str, Any], right: dict[str, Any], delta: Optional[float]) -> bool:
    if delta is None or delta > 48:
        return False
    fa, fb = left["features"], right["features"]
    products_a, products_b = set(fa["product_markers"]), set(fb["product_markers"])
    # Striker is a distinctive model name, but the product vocabulary table
    # intentionally does not treat it as an alias in general conflict logic.
    if {"dacia", "striker"}.issubset(fa["title_tokens"]):
        products_a.add("dacia_striker")
    if {"dacia", "striker"}.issubset(fb["title_tokens"]):
        products_b.add("dacia_striker")
    if not products_a.intersection(products_b):
        return False
    if not (fa["event_families"] & _PRICE_EVENT_FAMILIES) or not (fb["event_families"] & _PRICE_EVENT_FAMILIES):
        return False
    prices_a, prices_b = _explicit_large_prices(fa["content"]), _explicit_large_prices(fb["content"])
    return any(
        Decimal(abs(a - b)) / Decimal(max(a, b)) <= _PRICE_MATCH_TOLERANCE
        for a in prices_a for b in prices_b
    )


def _event_families_from_tokens(tokens: set[str]) -> set[str]:
    return {family for family, terms in _EVENT_TERMS.items() if tokens & terms}


def _event_families(title: str) -> set[str]:
    return _event_families_from_tokens(_word_tokens(title))


def _software_update_phases(tokens: set[str]) -> set[str]:
    if "software_update" not in _event_families_from_tokens(tokens):
        return set()
    phases = set()
    if tokens & _SOFTWARE_ANNOUNCEMENT_TERMS:
        phases.add("announcement")
    if tokens & _SOFTWARE_ROLLOUT_TERMS:
        phases.add("rollout")
    return phases


def _version_markers(title: str) -> set[str]:
    lowered = _text(title).casefold()
    markers = {match.replace(" ", "") for match in _VERSION_RE.findall(lowered)}
    markers.update(match.replace(" ", "") for match in _VERSION_LABEL_RE.findall(lowered))
    return markers


def _conflicts_from_features(left: dict[str, Any], right: dict[str, Any]) -> list[str]:
    conflicts = []
    products_a, products_b = left["product_markers"], right["product_markers"]
    if products_a and products_b and products_a.isdisjoint(products_b):
        conflicts.append("different_product_marker")
    events_a, events_b = left["event_families"], right["event_families"]
    if events_a and events_b and events_a.isdisjoint(events_b):
        conflicts.append("different_event_family")
    if "software_update" in events_a and "software_update" in events_b:
        phases_a, phases_b = left["software_update_phases"], right["software_update_phases"]
        if phases_a and phases_b and phases_a.isdisjoint(phases_b):
            conflicts.append("different_update_phase")
        versions_a, versions_b = left["version_markers"], right["version_markers"]
        if versions_a and versions_b and versions_a.isdisjoint(versions_b):
            conflicts.append("different_version_marker")
    return conflicts


def _title_conflicts(left: str, right: str) -> list[str]:
    left_tokens, right_tokens = _word_tokens(left), _word_tokens(right)
    return _conflicts_from_features(
        {
            "product_markers": _product_markers_from_tokens(left_tokens),
            "event_families": _event_families_from_tokens(left_tokens),
            "software_update_phases": _software_update_phases(left_tokens),
            "version_markers": _version_markers(left),
        },
        {
            "product_markers": _product_markers_from_tokens(right_tokens),
            "event_families": _event_families_from_tokens(right_tokens),
            "software_update_phases": _software_update_phases(right_tokens),
            "version_markers": _version_markers(right),
        },
    )


def _json_safe_for_stable_id(value: Any) -> Any:
    """Make unusual values hashable as JSON without converting huge ints to decimal."""
    if isinstance(value, int) and not isinstance(value, bool) and value.bit_length() > 1024:
        return {"__integer_hex__": hex(value)}
    if isinstance(value, dict):
        safe_items = {}
        for key, item in value.items():
            if isinstance(key, int) and not isinstance(key, bool) and key.bit_length() > 1024:
                stable_key = f"__integer_key_hex__:{hex(key)}"
            else:
                stable_key = str(key)
            safe_items[stable_key] = _json_safe_for_stable_id(item)
        return safe_items
    if isinstance(value, (list, tuple)):
        return [_json_safe_for_stable_id(item) for item in value]
    return value


def _stable_json(value: Any) -> str:
    try:
        safe_value = _json_safe_for_stable_id(value)
        return json.dumps(safe_value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError, OverflowError):
        # Avoid repr(value): its decimal rendering can itself fail for huge ints.
        return f"<{type(value).__module__}.{type(value).__qualname__}>"


def _observation_id(article: dict[str, Any], occurrence: int) -> str:
    digest = hashlib.sha256(_stable_json(article).encode("utf-8")).hexdigest()[:16]
    return f"obs-{digest}-{occurrence:03d}"


def _prepare_observations(articles: Any) -> list[dict[str, Any]]:
    if not isinstance(articles, (list, tuple)):
        return []
    copied = [copy.deepcopy(item) for item in articles if isinstance(item, dict)]
    copied.sort(key=_stable_json)
    counts: dict[str, int] = {}
    prepared = []
    for article in copied:
        serialized = _stable_json(article)
        counts[serialized] = counts.get(serialized, 0) + 1
        prepared.append({
            "id": _observation_id(article, counts[serialized]),
            "article": article,
            "features": _build_features(article),
        })
    return prepared


def _identity_keys(article: dict[str, Any]) -> set[str]:
    keys = set()
    for field in ("url", "link", "nitter_url"):
        canonical_url = canonicalize_url(article.get(field))
        if canonical_url:
            keys.add(f"url:{canonical_url}")
            break
    for field in ("url", "link", "nitter_url"):
        tweet_id = nitter_tweet_id(article.get(field))
        if tweet_id:
            keys.add(f"tweet:{tweet_id}")
            break
    return keys


def _source_id_key(article: dict[str, Any]) -> str:
    explicit_id = _text(article.get("id"))
    source = normalize_text(article.get("source_name") or article.get("source") or article.get("feed_name"))
    if explicit_id and source:
        return f"source_id:{source}:{explicit_id}"
    return ""


def _build_features(article: dict[str, Any]) -> dict[str, Any]:
    title = _text(article.get("title"))
    content = _content(article)
    normalized_title = normalize_text(title)
    normalized_content = normalize_text(content)
    informative_tokens = _informative_content_tokens(content)
    return {
        "title": title,
        "normalized_title": normalized_title,
        "title_tokens": set(normalized_title.split()),
        "content": content,
        "normalized_content": normalized_content,
        "content_tokens": set(normalized_content.split()),
        "informative_content_tokens": informative_tokens,
        "normalized_informative_content": " ".join(sorted(informative_tokens)),
        "content_informative": len(informative_tokens) >= 4,
        "identity_keys": _identity_keys(article),
        "source_id_key": _source_id_key(article),
        "published_at": _published_value(article),
        "product_markers": _product_markers_from_tokens(set(normalized_title.split())),
        "event_families": _event_families_from_tokens(set(normalized_title.split())),
        "software_update_phases": _software_update_phases(set(normalized_title.split())),
        "version_markers": _version_markers(title),
    }


def _content_evidence_features(left: dict[str, Any], right: dict[str, Any]) -> tuple[float, bool]:
    tokens_a = left["informative_content_tokens"]
    tokens_b = right["informative_content_tokens"]
    if min(len(tokens_a), len(tokens_b)) < 4 or len(tokens_a & tokens_b) < 3:
        return 0.0, False
    score = _similarity_normalized(
        left["normalized_informative_content"],
        right["normalized_informative_content"],
        tokens_a,
        tokens_b,
    )
    return score, True


def _identity_text_conflicts(
    left: dict[str, Any],
    right: dict[str, Any],
    title_score: float,
    content_score: float,
    content_evidence_available: bool,
    *,
    require_url_corroboration: bool,
) -> list[str]:
    """Return conservative text conflicts for otherwise shared strong identities.

    URLs need independent corroboration because publishers can recycle paths.
    Tweet IDs remain strong when supplied text is sparse, but sufficiently long,
    disjoint article text is still a reason to send the pair to review.
    """
    left_tokens = left["informative_content_tokens"]
    right_tokens = right["informative_content_tokens"]
    both_content_sufficient = min(len(left_tokens), len(right_tokens)) >= 4
    shared_content_tokens = len(left_tokens & right_tokens)
    union_size = len(left_tokens | right_tokens)
    content_jaccard = shared_content_tokens / union_size if union_size else 0.0

    conflicts = []
    if both_content_sufficient and (
        shared_content_tokens < 2 or content_jaccard < 0.15
        or (content_evidence_available and content_score < 0.25)
    ):
        conflicts.append("strong_identity_content_disagreement")

    if require_url_corroboration:
        strong_title = title_score >= 0.72
        strong_content = content_evidence_available and content_score >= 0.48
        if not both_content_sufficient and not strong_title:
            conflicts.append("insufficient_url_evidence")
        elif not strong_title and not strong_content:
            conflicts.append("insufficient_url_evidence")
    return conflicts


def _compare(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    a, b = left["article"], right["article"]
    fa, fb = left["features"], right["features"]
    title_score = _similarity_normalized(
        fa["normalized_title"], fb["normalized_title"], fa["title_tokens"], fb["title_tokens"]
    )
    # Raw similarity remains useful for audit output, while decisions use only
    # the precomputed informative-content signal below.
    content_score = _similarity_normalized(
        fa["normalized_content"], fb["normalized_content"], fa["content_tokens"], fb["content_tokens"]
    )
    content_evidence_score, content_evidence_available = _content_evidence_features(fa, fb)
    date_a, date_b = fa["published_at"], fb["published_at"]
    delta = round(abs((date_a - date_b).total_seconds()) / 3600, 3) if date_a and date_b else None
    shared_identity = sorted(fa["identity_keys"] & fb["identity_keys"])
    source_id_match = bool(fa["source_id_key"] and fa["source_id_key"] == fb["source_id_key"])
    conflicts = _conflicts_from_features(fa, fb)
    tweet_identity_match = any(key.startswith("tweet:") for key in shared_identity)
    url_identity_match = any(key.startswith("url:") for key in shared_identity)
    identity_conflicts = list(conflicts)
    # A URL alone is not enough: its title/content should corroborate the
    # identity, since publishers may recycle a path or article template. Tweet
    # IDs can bridge sparse renderings, but not recognized or clear text conflicts.
    if url_identity_match and not tweet_identity_match:
        identity_conflicts.extend(_identity_text_conflicts(
            fa, fb, title_score, content_evidence_score, content_evidence_available,
            require_url_corroboration=True,
        ))
    elif tweet_identity_match:
        identity_conflicts.extend(_identity_text_conflicts(
            fa, fb, title_score, content_evidence_score, content_evidence_available,
            require_url_corroboration=False,
        ))

    if shared_identity:
        auto_merge = not identity_conflicts
        signals = ["shared_identity", *shared_identity]
        if identity_conflicts:
            signals.append("identity_conflict")
        if source_id_match:
            signals.append("source_id")
        return {
            "left_id": left["id"], "right_id": right["id"],
            "confidence": CONFIDENCE_HIGH if auto_merge else CONFIDENCE_MEDIUM,
            "score": 1.0,
            "title_similarity": title_score, "content_similarity": content_score,
            "content_evidence_similarity": content_evidence_score,
            "content_informative": content_evidence_available,
            "source_id_match": source_id_match,
            "time_delta_hours": delta, "signals": signals,
            "conflicts": identity_conflicts, "auto_merge": auto_merge,
        }

    # Boilerplate or brand-only overlap does not count as content evidence.
    # A source ID is a small tie-breaker only; it cannot satisfy the title or
    # informative-content gates required for a high-confidence match.
    weighted = [(title_score, 0.55)]
    if content_evidence_available:
        weighted.append((content_evidence_score, 0.35))
    if delta is not None:
        weighted.append((max(0.0, 1.0 - delta / 72.0), 0.10))
    score = sum(value * weight for value, weight in weighted) / sum(weight for _, weight in weighted)
    if source_id_match:
        score += 0.02
    score = round(min(1.0, score), 6)
    time_ok_72 = delta is None or delta <= 72
    time_ok_24 = delta is not None and delta <= 24

    high = (
        time_ok_72
        and title_score >= 0.72
        and content_evidence_available
        and content_evidence_score >= 0.48
        and score >= 0.68
    ) or (
        # A rewritten headline can still be a strong match when informative
        # article text agrees strongly and publication times are close.
        delta is not None
        and delta <= 48
        and title_score >= 0.55
        and content_evidence_available
        and content_evidence_score >= 0.78
        and score >= 0.68
    ) or (
        time_ok_24
        and title_score >= 0.90
        and (not content_evidence_available or content_evidence_score >= 0.80)
        and score >= 0.84
    )
    medium = (
        (delta is None or delta <= 168)
        and score >= 0.43
        and (title_score >= 0.48 or (content_evidence_available and content_evidence_score >= 0.58))
    )
    if conflicts:
        # Preserve a potentially useful review candidate, but do not let
        # shared brand/model vocabulary drive an automatic fuzzy merge.
        high = False
        medium = medium or score >= 0.35

    if high:
        confidence = CONFIDENCE_HIGH
    elif medium:
        confidence = CONFIDENCE_MEDIUM
    else:
        confidence = CONFIDENCE_LOW

    shared_price_product_event = (
        confidence == CONFIDENCE_LOW and _shared_price_product_event(left, right, delta)
    )
    if shared_price_product_event:
        # An exact large-price corroborator is a review signal only. It never
        # overrides contradictions into high confidence or enables merging.
        confidence = CONFIDENCE_MEDIUM

    signals = []
    if title_score:
        signals.append("title")
    if content_evidence_available:
        signals.append("informative_content")
    if source_id_match:
        signals.append("source_id")
    if delta is not None:
        signals.append("published_time")
    if shared_price_product_event:
        signals.append("shared_price_product_event")
    return {
        "left_id": left["id"], "right_id": right["id"],
        "confidence": confidence, "score": score,
        "title_similarity": title_score, "content_similarity": content_score,
        "content_evidence_similarity": content_evidence_score,
        "content_informative": content_evidence_available,
        "source_id_match": source_id_match,
        "time_delta_hours": delta, "signals": signals,
        "conflicts": conflicts,
        "auto_merge": confidence == CONFIDENCE_HIGH,
    }


def match_articles(articles: Any) -> dict[str, Any]:
    """Score all pairs and produce deterministic, non-destructive clusters.

    Only high-confidence edges can merge clusters. A complete-link constraint
    prevents A~B and B~C from silently merging A and C when A/C are not also a
    high-confidence match. All input observations remain represented in the
    returned clusters, including duplicate-looking source observations.
    """
    observations = _prepare_observations(articles)
    pairs = []
    observation_count = len(observations)
    for i, left in enumerate(observations):
        for j in range(i + 1, observation_count):
            pairs.append(_compare(left, observations[j]))

    # Deterministic complete-link agglomeration: stronger pairs first; ties use
    # stable observation IDs, not input ordering.
    groups: list[set[str]] = [{item["id"]} for item in observations]
    by_id = {item["id"]: item["article"] for item in observations}
    pair_by_key = {
        frozenset((pair["left_id"], pair["right_id"])): pair for pair in pairs
    }
    high_pairs = sorted(
        (pair for pair in pairs if pair["auto_merge"]),
        key=lambda pair: (-pair["score"], pair["left_id"], pair["right_id"]),
    )
    for pair in high_pairs:
        left_id, right_id = pair["left_id"], pair["right_id"]
        left_group = next((g for g in groups if left_id in g), None)
        right_group = next((g for g in groups if right_id in g), None)
        if left_group is None or right_group is None or left_group is right_group:
            continue
        can_merge = all(
            pair_by_key.get(frozenset((a, b)), {}).get("auto_merge", False)
            for a in left_group for b in right_group
        )
        if can_merge:
            left_group.update(right_group)
            groups.remove(right_group)

    clusters = []
    for members in groups:
        member_ids = sorted(members)
        digest = hashlib.sha256("|".join(member_ids).encode("utf-8")).hexdigest()[:16]
        clusters.append({
            "cluster_id": f"cluster-{digest}",
            "confidence": CONFIDENCE_HIGH if len(member_ids) > 1 else CONFIDENCE_LOW,
            "auto_merged": len(member_ids) > 1,
            "observation_ids": member_ids,
            "observations": [copy.deepcopy(by_id[item_id]) for item_id in member_ids],
        })
    clusters.sort(key=lambda cluster: cluster["cluster_id"])
    pairs.sort(key=lambda pair: (pair["left_id"], pair["right_id"]))

    return {
        "observation_count": len(observations),
        "pairs": pairs,
        "clusters": clusters,
        "auto_merged_cluster_count": sum(cluster["auto_merged"] for cluster in clusters),
        "unmerged_candidate_count": sum(
            pair["confidence"] == CONFIDENCE_MEDIUM for pair in pairs
        ),
    }


# Explicit alias for callers that prefer the domain-specific term.
match_observations = match_articles
