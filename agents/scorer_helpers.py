"""
agents/scorer_helpers.py - Skorer Yardımcı Fonksiyonlar ve Eşleştirme (v5.3)
v1.2: DRY prensibi - _safe_int merkezi helpers'tan çekiliyor.
"""
import json
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Set, Tuple

from core.helpers import clean_html, is_similar_title, _safe_int, _TR_MAP
from core.logger import log

# ── Sabitler ─────────────────────────────────────────────────────────────────
BATCH_SIZE: int = 8
BATCH_DELAY_SECONDS: int = 3
UNSCORED_DEFAULT: int = 0

CROSS_VALIDATE_THRESHOLD: float = 0.35

FALLBACK_SCORE_HIGH: int = 35
FALLBACK_SCORE_MEDIUM: int = 30
FALLBACK_SCORE_LOW: int = 25

FRESHNESS_TIERS: List[Tuple[int, int]] = [
    (1, 10),
    (3, 7),
    (6, 4),
    (12, 1),
]
FRESHNESS_OLD_MALUS: int = -4
TREND_BONUS_CAP: int = 18

_STRICT_SCALE_APPEND: str = (
    "\n\nKRITIK EK KURAL:\n"
    "- request_id alanini girdideki tam degerle aynen kopyala; eksik ya da farkli olmasi cevabi gecersiz yapar.\n"
    "- puan alani SADECE 0-100 arasi TAM SAYI olmali.\n"
    "- 1-10 olcegi KESINLIKLE kullanma.\n"
    "- Ondalik puan kullanma.\n"
    "- Bu kurala uymazsan cevap gecersiz sayilacak.\n"
)
_JSON_REPAIR_APPEND: str = (
    "\n\nKRITIK CEVAP FORMATI:\n"
    "- SADECE GECERLI JSON don.\n"
    "- Markdown, aciklama, kod blogu kullanma.\n"
    "- Cikti yalnizca JSON dizi olmali.\n"
    "- Her ogede: request_id, sira, baslik, puan, gerekce, detay alanlari olmali.\n"
    "- request_id girdideki degerle aynen eslesmeli; baska bir alanla eslestirme yapma.\n"
    "- detay icinde su anahtarlar olmali: guncellik, etkilesim_potansiyeli, benzersizlik, gundem_gucu, paylasilabilirlik.\n"
)

_SCORER_MAX_TOKENS: int = 4000

_SCORE_COMPONENTS: Dict[str, int] = {
    "guncellik": 20,
    "etkilesim_potansiyeli": 25,
    "benzersizlik": 20,
    "gundem_gucu": 20,
    "paylasilabilirlik": 15,
}
_LEGACY_DETAIL_MAP: Dict[str, str] = {
    "guncel": "guncellik",
    "paylasim": "paylasilabilirlik",
    "ozgunluk": "benzersizlik",
    "etki": "gundem_gucu",
    "duygu": "etkilesim_potansiyeli",
}

# ═══════════════════════════════════════════════════════════════════════════════
# ÇEVRESEL KONTROL & MATEMATİK YARDIMCILARI
# ═══════════════════════════════════════════════════════════════════════════════

def _is_score_breakdown_enabled() -> bool:
    value: str = os.environ.get("DEBUG_SCORE_BREAKDOWN", "false").strip().lower()
    return value in ("1", "true", "yes", "on")

def _allow_skip_as_success() -> bool:
    return False

def _safe_score_number(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, str):
            cleaned = value.strip().replace(",", ".")
            if cleaned == "":
                return default
            return int(round(float(cleaned)))
        if isinstance(value, (int, float)):
            return int(round(float(value)))
    except Exception:
        pass
    return default

def _clamp_score(value: int) -> int:
    return max(0, min(100, value))

def _extract_raw_ai_score(ai_result: Dict[str, Any]) -> Any:
    """Return the first present score alias without coercion or fallback."""
    for key in ("puan", "score", "skor"):
        if key in ai_result:
            return ai_result[key]
    return None

def _normalize_ai_score(ai_result: Dict[str, Any]) -> int:
    """Strictly validate the authoritative score alias (no coercion/clamping)."""
    raw = _extract_raw_ai_score(ai_result)
    if type(raw) is not int or not 0 <= raw <= 100:
        raise ValueError("invalid_score")
    return raw

def _is_probably_ten_scale(scores: List[Any]) -> bool:
    positives: List[int] = [s for s in scores if type(s) is int and s > 0]
    if not positives:
        return False
    return max(positives) <= 10

def _format_articles_numbered(articles: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for i, article in enumerate(articles, start=1):
        request_id = article.get("gate_request_id", "")
        if not isinstance(request_id, str):
            request_id = ""
        title = article.get("title", "No title").strip()
        summary = article.get("summary", "No summary").strip()
        if len(summary) > 150:
            summary = summary[:147] + "..."
        lines.append(f"{i}. request_id: {json.dumps(request_id, ensure_ascii=False)} | Baslik: {title} | Ozet: {summary}")
    return "\n".join(lines)

def _split_into_batches(articles: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    return [articles[i: i + BATCH_SIZE] for i in range(0, len(articles), BATCH_SIZE)]

def _mark_unscored_batch(batch: List[Dict[str, Any]], reason: str, all_scored: List[Dict[str, Any]]) -> None:
    """Mark invalid scorer output without manufacturing a publishable score."""
    for article in batch:
        article["score_valid"] = False
        article["score_reason"] = reason
        for key in ("base_ai_score", "score", "score_breakdown", "freshness_bonus",
                    "trend_bonus_raw", "trend_bonus"):
            article.pop(key, None)

def _normalize_ai_results(parsed: Any) -> Optional[List[Any]]:
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return parsed
    return None

# ═══════════════════════════════════════════════════════════════════════════════
# AI EŞLEŞTİRME FONKSİYONLARI
# ═══════════════════════════════════════════════════════════════════════════════

def _match_by_order(ai_result: Dict[str, Any], articles: List[Dict[str, Any]], used_indices: Set[int]) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    sira: Any = ai_result.get("sira")
    if sira is None:
        return None, None

    try:
        index: int = int(sira) - 1
    except (ValueError, TypeError):
        log(f"[SCORER] Invalid sira value: {sira}", "WARNING")
        return None, None

    if not (0 <= index < len(articles)) or index in used_indices:
        return None, None

    ai_title: str = (ai_result.get("baslik", "") or "").strip()
    article_title: str = (articles[index].get("title", "") or "").strip()

    if not ai_title:
        log(f"[SCORER] Order match accepted (no AI title): sira={sira} -> {article_title[:60]}", "INFO")
        return articles[index], index

    if is_similar_title(ai_title, article_title, threshold=CROSS_VALIDATE_THRESHOLD):
        log(f"[SCORER] Order match accepted: sira={sira}", "INFO")
        return articles[index], index

    def _normalize_str(s: str) -> str:
        return unicodedata.normalize("NFC", s).lower().strip()

    if _normalize_str(ai_title) == _normalize_str(article_title):
        log(f"[SCORER] Order match accepted (unicode normalized): sira={sira}", "INFO")
        return articles[index], index

    log(
        f"[SCORER] Order match REJECTED: sira={sira}, "
        f"AI='{ai_title[:50]}' vs Article='{article_title[:50]}'",
        "WARNING",
    )
    return None, None

def _match_by_exact_title(ai_result: Dict[str, Any], articles: List[Dict[str, Any]], used_indices: Set[int]) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    ai_title: str = (ai_result.get("baslik", "") or "").strip()
    if not ai_title:
        return None, None

    def _norm(s: str) -> str:
        return unicodedata.normalize("NFC", s).lower().strip()

    ai_norm: str = _norm(ai_title)
    for i, article in enumerate(articles):
        if i in used_indices:
            continue
        article_norm: str = _norm(article.get("title", ""))
        if ai_norm == article_norm:
            log(f"[SCORER] Exact title match: '{ai_title[:40]}'", "INFO")
            return article, i
    return None, None

def _calculate_title_similarity(title1: str, title2: str) -> float:
    if not title1 or not title2:
        return 0.0
    words1: Set[str] = set(title1.lower().split())
    words2: Set[str] = set(title2.lower().split())
    if not words1 or not words2:
        return 0.0
    intersection: Set[str] = words1.intersection(words2)
    union: Set[str] = words1.union(words2)
    return len(intersection) / len(union) if union else 0.0

def _match_by_fuzzy_title(ai_result: Dict[str, Any], articles: List[Dict[str, Any]], used_indices: Set[int]) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    ai_title: str = (ai_result.get("baslik", "") or "").strip()
    if not ai_title:
        return None, None

    FUZZY_THRESHOLD: float = 0.5
    best_match: Optional[Dict[str, Any]] = None
    best_index: Optional[int] = None
    best_similarity: float = 0.0

    for i, article in enumerate(articles):
        if i in used_indices:
            continue
        article_title: str = article.get("title", "").strip()
        if is_similar_title(ai_title, article_title, threshold=FUZZY_THRESHOLD):
            similarity: float = _calculate_title_similarity(ai_title, article_title)
            if similarity > best_similarity:
                best_similarity = similarity
                best_match = article
                best_index = i

    if best_match:
        log(
            f"[SCORER] Fuzzy match: similarity={best_similarity:.2f}, "
            f"AI='{ai_title[:40]}' -> Article='{best_match.get('title', '')[:40]}'",
            "INFO",
        )
        return best_match, best_index

    return None, None

def _match_ai_results_to_articles(ai_results: List[Dict[str, Any]], articles: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    matched: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    used_indices: Set[int] = set()
    log(f"[SCORER] Matching {len(ai_results)} AI results to {len(articles)} articles", "INFO")

    for idx, ai_result in enumerate(ai_results, start=1):
        if not isinstance(ai_result, dict):
            log(f"[SCORER] Skipping non-dict AI result #{idx}", "WARNING")
            continue

        matched_article, matched_index = _match_by_order(ai_result, articles, used_indices)

        if matched_article is None:
            matched_article, matched_index = _match_by_exact_title(ai_result, articles, used_indices)

        if matched_article is None:
            matched_article, matched_index = _match_by_fuzzy_title(ai_result, articles, used_indices)

        if matched_article is not None and matched_index is not None:
            matched.append((ai_result, matched_article))
            used_indices.add(matched_index)
        else:
            ai_title: str = (ai_result.get("baslik", "") or "")[:60]
            ai_sira: Any = ai_result.get("sira", "?")
            log(f"[SCORER] UNMATCHED AI result #{idx}: sira={ai_sira}, title='{ai_title}'", "WARNING")

    match_rate: float = (len(matched) / len(ai_results) * 100) if ai_results else 0
    log(f"[SCORER] Match rate: {len(matched)}/{len(ai_results)} ({match_rate:.1f}%)", "INFO")
    return matched

# ═══════════════════════════════════════════════════════════════════════════════
# PUAN DÖKÜMÜ (BREAKDOWN) FONKSİYONLARI
# ═══════════════════════════════════════════════════════════════════════════════

def _clamp_component(value: int, maximum: int) -> int:
    return max(0, min(maximum, value))

def _normalize_detail_key(raw_key: str) -> str:
    key = unicodedata.normalize("NFC", str(raw_key or "")).strip()
    key = key.replace("I", "ı").replace("İ", "i").lower().replace("i\u0307", "i")
    replacements = {"ı": "i", "ğ": "g", "ü": "u", "ş": "s", "ö": "o", "ç": "c"}
    for src, dst in replacements.items():
        key = key.replace(src, dst)
    key = re.sub(r"[\s-]+", "_", key)
    return _LEGACY_DETAIL_MAP.get(key, key)

def _historical_breakdown(base_score: int) -> Dict[str, int]:
    weighted: Dict[str, int] = {}
    remaining = base_score
    for idx, (key, maximum) in enumerate(_SCORE_COMPONENTS.items()):
        if idx == len(_SCORE_COMPONENTS) - 1:
            value = min(maximum, remaining)
        else:
            value = int(round(base_score * (maximum / 100)))
            value = min(maximum, value, remaining)
        weighted[key] = value
        remaining -= value
    return weighted

def _strict_score_breakdown(ai_result: Dict[str, Any], base_score: int) -> Dict[str, int]:
    detail = None
    for alias in ("detay", "alt_skorlar", "breakdown"):
        if alias not in ai_result or ai_result[alias] is None:
            continue
        candidate = ai_result[alias]
        if not isinstance(candidate, dict):
            raise ValueError("invalid_breakdown_shape")
        if candidate:
            detail = candidate
            break

    if detail is None:
        return _historical_breakdown(base_score)

    recognized: Dict[str, int] = {}
    for raw_key, raw_value in detail.items():
        key = _normalize_detail_key(raw_key)
        if key not in _SCORE_COMPONENTS:
            raise ValueError("unknown_breakdown_component")
        if key in recognized:
            raise ValueError("duplicate_normalized_component")
        if type(raw_value) is not int or not 0 <= raw_value <= _SCORE_COMPONENTS[key]:
            raise ValueError("invalid_breakdown_component")
        recognized[key] = raw_value

    if set(recognized) != set(_SCORE_COMPONENTS):
        raise ValueError("partial_breakdown")
    if sum(recognized.values()) != base_score:
        raise ValueError("breakdown_total_mismatch")
    return recognized

def _extract_score_breakdown(ai_result: Dict[str, Any], base_score: int) -> Dict[str, int]:
    """Return a strict breakdown or the historical distribution for no detail."""
    if type(base_score) is not int or not 0 <= base_score <= 100:
        raise ValueError("invalid_score")
    return _strict_score_breakdown(ai_result, base_score)

def validate_scorer_result(ai_result: Any) -> tuple[int, Dict[str, int]]:
    """Validate score and its selected breakdown without coercion or clamping."""
    if not isinstance(ai_result, dict):
        raise ValueError("invalid_result_row")
    score = _normalize_ai_score(ai_result)
    return score, _strict_score_breakdown(ai_result, score)

def _breakdown_total(breakdown: Dict[str, int]) -> int:
    return _clamp_score(sum(_safe_int(breakdown.get(k, 0), 0) for k in _SCORE_COMPONENTS))

def _apply_component_delta(article: Dict[str, Any], key: str, delta: int) -> None:
    breakdown: Any = article.get("score_breakdown")
    if not isinstance(breakdown, dict) or key not in _SCORE_COMPONENTS:
        return
    breakdown[key] = _clamp_component(_safe_int(breakdown.get(key, 0), 0) + delta, _SCORE_COMPONENTS[key])
    article["score_breakdown"] = breakdown
    article["score"] = _breakdown_total(breakdown)


# ── PR-2: strict automotive eligibility gate ─────────────────────────────────
GATE_DECISIONS = frozenset({"eligible", "ineligible", "uncertain"})
GATE_BASES = frozenset({
    "vehicle_product",
    "vehicle_technology",
    "automotive_industry",
    "automotive_policy",
    "motorsport",
})
GATE_RESERVED_FIELDS = frozenset({
    "gate_passed", "gate_request_id", "gate_decision", "gate_basis",
    "gate_evidence_quote", "gate_evidence", "gate_validated_at",
})

# This is the existing automotive brand include set, not a model database.
# "mg" is deliberately absent: alone it is a unit (milligram); only explicit
# MG brand/model context counts (see _GATE_MG_BRAND).
_GATE_BRAND_ANCHORS = (
    "toyota", "bmw", "mercedes", "volkswagen", "vw", "audi", "ford",
    "renault", "fiat", "hyundai", "kia", "honda", "tesla", "byd", "togg",
    "volvo", "peugeot", "citroen", "opel", "skoda", "mazda", "nissan",
    "mitsubishi", "porsche", "ferrari", "lamborghini", "cupra", "dacia",
    "chery", "geely", "jetour", "omoda", "leapmotor", "lexus",
)
# Controlled Turkish inflections of "araç". The former "arac*" wildcard also
# matched "aracılığıyla" (by means of) and instrument/tool usage such as
# "yatırım aracı".
_GATE_VEHICLE_NOUN_FORMS = (
    "arac", "araci", "araca", "aracin", "aracta", "aractan", "aracla",
    "araclar", "araclari", "araclarin", "araclara", "araclarda",
    "araclardan", "araclarini", "araclarinin", "araclarina",
    # Eksik çekimler: araçlarında, araçlardaki, araçtaki, aracından,
    # aracıyla, araçlarından, araçlarla, araçlarıyla. Gerçek otomotiv
    # haberleri bu biçimler yüzünden kanıt reddine düşmemeli.
    "araclarinda", "araclardaki", "aractaki", "aracindan", "araciyla",
    "araclarindan", "araclarla", "araclariyla",
)
_GATE_VEHICLE_ANCHORS = _GATE_VEHICLE_NOUN_FORMS + (
    "otomobil*", "otomotiv*", "araba*", "vehicle*", "automobile*",
    "truck*", "suv", "sedan*", "hatchback*", "crossover*", "motorlu tasit*",
) + _GATE_BRAND_ANCHORS
# Heads that turn "araç" into an instrument/tool instead of a vehicle.
_GATE_TOOL_HEADS = (
    "yatirim", "yatirimlar", "finansal", "finans",
    "dil modeli", "dil modelleri", "yazilim", "gelistirici", "gelistirme",
)
_GATE_MG_BRAND = re.compile(
    r"(?<![a-z0-9])mg(?:[1-9](?![a-z0-9])|[\s-]+(?:motor|zs|hs|cyberster|marvel\s*r)(?![a-z0-9]))"
)
_GATE_PRODUCT_EVENTS = (
    "model*", "versiyon*", "version*", "price*", "fiyat*", "tanit*", "duyur*",
    "lansman*", "sale*", "satis*", "deliv*", "teslim*", "uretim*", "production*",
    "introduced", "launched", "reveal*", "unveil*", "new model", "new vehicle",
)
_GATE_TECHNOLOGY_TERMS = (
    "battery*", "batarya*", "pil", "pili", "piller", "charging*", "sarj*",
    "vehicle software", "automotive software", "car software", "arac* yazilim*",
    "otomobil* yazilim*", "otomotiv* yazilim*", "yazilim* guncelleme*",
    "software-defined vehicle",
    "yazilim tanimli arac*", "in-car ai", "in-vehicle ai", "automotive ai",
    "vehicle ai", "arac ici yapay zeka", "otomotiv yapay zeka", "full self-driving",
    "full self driving", "fsd", "otonom*", "autonom*", "self driving",
)
_GATE_INDUSTRY_TERMS = (
    "uretim*", "fabrika*", "satis*", "teslim*", "yatirim*", "pazar*",
    "production*", "factory*", "sale*", "delivery*", "investment*", "market*",
)
_GATE_POLICY_TERMS = (
    "automotive legislation", "vehicle legislation", "automotive regulation",
    "vehicle regulation", "arac* mevzuat*", "otomotiv* mevzuat*",
    "arac* duzenleme*", "otomotiv* duzenleme*", "otv", "otv matrah*",
    "otv dilim*", "otv indirim*", "otv zam*", "motorlu tasitlar vergisi",
    "motor vehicle tax",
)
# ÖTV'nin doğrudan akaryakıt/tütün/alkol ürününe bağlandığı dar kalıplar.
# "benzinli araç", "lpg'li" gibi sıfat kullanımları listede YOKTUR; bu yüzden
# metnin herhangi bir yerinde yakıt kelimesi geçmesi gerçek otomotiv politika
# kanıtını düşürmez. Yalnızca yakıt/tütün/alkol adının ÖTV ile bitişik olduğu
# kalıplar elenir ("motorin ÖTV", "ÖTV zammı motorine").
_GATE_FUEL_EXCISE_FORMS = (
    "akaryakit", "akaryakita", "akaryakiti", "akaryakidin", "akaryakitta", "akaryakittan",
    "benzin", "benzine", "benzini", "benzinin", "benzinde", "benzinden",
    "motorin", "motorine", "motorini", "motorinin", "motorinde", "motorinden",
    "mazot", "mazota", "mazotu", "mazotun", "mazotta", "mazottan",
    "tutun", "tutune", "tutunu", "tutunun", "tutunde", "tutunden",
    "sigara", "sigaraya", "sigarayi", "sigaranin", "sigarada", "sigaradan",
    "alkol", "alkole", "alkolu", "alkolun", "alkolde", "alkolden",
)
_GATE_EXCISE_ACTIONS = (
    "matrah", "dilim", "indirim", "zam", "oran", "tarife", "artis", "duzenleme",
    "degisiklik", "karar", "vergisi",
)
_GATE_FUEL_OTV_PATTERNS = (
    re.compile(
        r"(?<![a-z0-9])(?:" + "|".join(_GATE_FUEL_EXCISE_FORMS) + r")\s+"
        r"(?:(?:" + "|".join(_GATE_EXCISE_ACTIONS) + r")[a-z]{0,8}\s+)?otv(?![a-z0-9])"
    ),
    re.compile(
        r"(?<![a-z0-9])otv(?:['\u2019]?[a-z]{0,8})?\s+"
        r"(?:(?:" + "|".join(_GATE_EXCISE_ACTIONS) + r")[a-z]{0,8}\s+)?"
        r"(?:" + "|".join(_GATE_FUEL_EXCISE_FORMS) + r")(?![a-z0-9])"
    ),
)
_GATE_MOTORSPORT_TERMS = (
    "yaris*", "grand prix", "fia", "takim*", "pilot*", "race*", "racing",
    "team*", "driver*", "championship*", "formula one race",
)

_GATE_BOILERPLATE_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bjust a moment\b",
    r"\bchecking your browser(?: before accessing)?\b",
    r"\bverify (?:that )?you are human\b",
    r"\benable javascript and cookies to continue\b",
    r"\bcomplete (?:the )?(?:security )?challenge to continue\b",
    r"\bperforming security verification\b",
    r"\byou have been blocked\b.{0,100}\bray id\b",
    r"\baccess denied\b.{0,100}\bray id\b",
    r"\bproof[- ]of[- ]work\b.{0,100}\bchallenge\b",
    r"\bcaptcha\b.{0,100}\b(?:verify|continue|submit)\b",
))


def _gate_match_text(value: str) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    text = text.replace("I", "ı").replace("İ", "i").lower().replace("i\u0307", "i")
    text = text.translate(_TR_MAP)
    text = text.replace("’", "'").replace("‘", "'").replace("ʼ", "'")
    text = re.sub(r"[‐‑‒–—―−]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def _gate_term_pattern(term: str) -> re.Pattern:
    normalized = _gate_match_text(term)
    parts = []
    for token in normalized.split():
        allow_suffix = token.endswith("*")
        if allow_suffix:
            token = token[:-1]
        parts.append(re.escape(token) + (r"[a-z0-9]{0,12}" if allow_suffix else ""))
    escaped = r"[\s-]+".join(parts)
    return re.compile(r"(?<![a-z0-9])" + escaped + r"(?![a-z0-9])")


def _gate_has_term(value: str, terms: tuple[str, ...]) -> bool:
    normalized = _gate_match_text(value)
    return any(_gate_term_pattern(term).search(normalized) for term in terms)


def _gate_tool_head_is_adjacent(normalized: str, vehicle_start: int) -> bool:
    """Tool head yalnızca araç adına bitişikse alet kullanımıdır.

    "yatırım aracı", "dil modeli aracı", "yazılım aracı" ve "geliştirici
    aracı" kalıplarınde tool head araç adından hemen önce gelir. "yazılım
    güncellemesiyle araçlarda" gibi gerçek otomotiv haberlerinde tool head
    araçtan uzaktadır; eski 45 karakterlik pencere bu haberi yanlışlıkla
    eleme nedeniyle daraltıldı.
    """
    preceding = normalized[:vehicle_start]
    for head in _GATE_TOOL_HEADS:
        for head_match in _gate_term_pattern(head).finditer(preceding):
            if not preceding[head_match.end():].strip():
                return True
    return False


def _gate_has_vehicle_anchor(value: str) -> bool:
    """Vehicle anchor check that excludes instrument/tool usage of "araç"."""
    normalized = _gate_match_text(value)
    if _GATE_MG_BRAND.search(normalized):
        return True
    for term in _GATE_VEHICLE_ANCHORS:
        pattern = _gate_term_pattern(term)
        if term not in _GATE_VEHICLE_NOUN_FORMS:
            if pattern.search(normalized):
                return True
            continue
        for match in pattern.finditer(normalized):
            # "yatırım aracı", "dil modeli aracı", "yazılım aracı",
            # "geliştirici aracı" otomotiv kanıtı değildir. Tool head
            # bitişik değilse ("yazılım güncellemesiyle araçlarda") araç
            # kanıtı korunur.
            if not _gate_tool_head_is_adjacent(normalized, match.start()):
                return True
    return False


def _gate_policy_is_fuel_excise(quote: str) -> bool:
    """ÖTV doğrudan akaryakıt/tütün/alkol ürününe mi bağlanmış?

    Dar bağlam: yakıt/tütün/alkol adı ÖTV ile bitişik olmalı (yakıt ÖTV,
    ÖTV zammı motorine). Başka yerde geçen yakıt kelimesi kanıtı düşürmez.
    """
    normalized = _gate_match_text(quote)
    return any(pattern.search(normalized) for pattern in _GATE_FUEL_OTV_PATTERNS)


def _gate_basis_evidence_matches(basis: str, quote: str) -> bool:
    if basis == "vehicle_product":
        return _gate_has_vehicle_anchor(quote) and _gate_has_term(quote, _GATE_PRODUCT_EVENTS)
    if basis == "vehicle_technology":
        return _gate_has_vehicle_anchor(quote) and _gate_has_term(quote, _GATE_TECHNOLOGY_TERMS)
    if basis == "automotive_industry":
        return _gate_has_vehicle_anchor(quote) and _gate_has_term(quote, _GATE_INDUSTRY_TERMS)
    if basis == "automotive_policy":
        # Araç markası geçse bile haberin konusu akaryakıt/tütün/alkol ÖTV'si
        # ise otomotiv politikası kanıtı sayılmaz.
        if _gate_policy_is_fuel_excise(quote):
            return False
        return _gate_has_vehicle_anchor(quote) and _gate_has_term(quote, _GATE_POLICY_TERMS)
    if basis == "motorsport":
        formula = _gate_has_term(quote, ("formula 1", "formula one"))
        competition = _gate_has_term(quote, _GATE_MOTORSPORT_TERMS)
        return formula and competition
    return False


def _clean_gate_text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        text = clean_html(value)
    except Exception:
        text = value
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _is_gate_access_wall(text: str) -> bool:
    if any(pattern.search(text or "") for pattern in _GATE_BOILERPLATE_PATTERNS):
        return True
    normalized = _gate_match_text(text)
    if "anubis" in normalized and any(term in normalized for term in (
        "captcha", "proof of work", "anti bot", "bot protection", "complete the challenge",
    )):
        return True
    return False


def prepare_gate_article(article: dict, min_summary_length: int = 30) -> dict:
    """Prepare exactly the title/body the gate may inspect; title is not evidence."""
    title = _clean_gate_text(article.get("title", ""))[:300]
    minimum = max(0, min_summary_length if type(min_summary_length) is int else 30)
    for key in ("summary", "text"):
        candidate = _clean_gate_text(article.get(key, ""))
        if not candidate or _is_gate_access_wall(candidate):
            continue
        if len(candidate) < minimum or sum(char.isalnum() for char in candidate) < 20:
            continue
        # NFC precedes slicing so the 900 limit is Unicode code points. Whitespace
        # is normalized before sending and identically before quote comparison.
        source_text = unicodedata.normalize("NFC", candidate)[:900]
        if len(source_text) < minimum or sum(char.isalnum() for char in source_text) < 20:
            continue
        return {"title": title, "source_text": source_text, "reason": ""}
    return {"title": title, "source_text": "", "reason": "insufficient_or_boilerplate_source"}


def _normalize_evidence_quote(value: str) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    text = text.replace("’", "'").replace("‘", "'").replace("ʼ", "'")
    text = re.sub(r"[‐‑‒–—―−]", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def _gate_evidence_error_code(basis: Any, quote: Any, source_text: str) -> str:
    """Return a limited, safe reason code for an invalid eligible row.

    Codes carry no article text, title, or quote. They exist so production
    row_validation_error can be split into request_id/sira/karar/evidence
    causes without logging raw news.
    """
    if not isinstance(basis, str) or basis not in GATE_BASES:
        return "basis_invalid"
    if not isinstance(quote, str):
        return "quote_invalid"
    normalized_source = _normalize_evidence_quote(source_text[:900])
    normalized_quote = _normalize_evidence_quote(quote)
    if not normalized_quote:
        return "quote_empty"
    if normalized_quote not in normalized_source:
        return "quote_not_verbatim"
    words = re.findall(r"[^\W_]+", normalized_quote, flags=re.UNICODE)
    if len(words) < 3 or sum(char.isalnum() for char in normalized_quote) < 20:
        return "quote_too_short"
    if not _gate_basis_evidence_matches(basis, normalized_quote):
        return "basis_evidence_mismatch"
    return ""


def validate_gate_evidence(basis: Any, quote: Any, source_text: str) -> bool:
    return _gate_evidence_error_code(basis, quote, source_text) == ""


_SINGLE_JSON_FENCE = re.compile(
    r"\A```(?:json)?[ \t]*\r?\n?(?P<body>.*?)\r?\n?```\Z",
    re.DOTALL | re.IGNORECASE,
)


def _strip_single_json_fence(raw_response: str) -> str:
    """Yanıtın TAMAMI tek bir dış ```json fence ise fence'i kaldırır.

    Serbest metin içinden JSON kazınmaz: fence dışında kalan bir karakter
    varsa yanıt olduğu gibi döner ve ayrıştırma mevcut fail-closed
    davranışıyla başarısız olur.
    """
    match = _SINGLE_JSON_FENCE.match(raw_response.strip())
    if not match:
        return raw_response
    return match.group("body").strip()


def validate_gate_batch_response(raw_response: Any, expected_items: List[Dict[str, Any]]) -> dict:
    """Strictly validate gate rows by request ID; never fuzzy-match titles."""
    result = {
        "eligible": [], "ineligible": 0, "uncertain": 0,
        "row_errors": 0, "rejected_rows": 0, "batch_valid": False,
        "top_level_error": "", "row_error_codes": [],
    }
    if not isinstance(raw_response, str) or not raw_response.strip():
        result["top_level_error"] = "empty_response"
        return result
    try:
        parsed = json.loads(_strip_single_json_fence(raw_response))
    except (json.JSONDecodeError, TypeError, ValueError):
        result["top_level_error"] = "invalid_json"
        return result
    if not isinstance(parsed, list):
        result["top_level_error"] = "expected_json_array"
        return result

    expected_by_id = {
        item["request_id"]: item for item in expected_items
        if isinstance(item, dict) and isinstance(item.get("request_id"), str)
    }
    rows_by_id: dict[str, list] = {}
    for row in parsed:
        if not isinstance(row, dict):
            result["row_errors"] += 1
            result["rejected_rows"] += 1
            result["row_error_codes"].append("non_object_row")
            continue
        request_id = row.get("request_id")
        if not isinstance(request_id, str) or request_id not in expected_by_id:
            result["row_errors"] += 1
            result["rejected_rows"] += 1
            result["row_error_codes"].append("unknown_request_id")
            continue
        rows_by_id.setdefault(request_id, []).append(row)

    for request_id, expected in expected_by_id.items():
        rows = rows_by_id.get(request_id, [])
        if len(rows) != 1:
            result["row_errors"] += 1
            result["rejected_rows"] += max(1, len(rows))
            result["row_error_codes"].append(
                "missing_row" if not rows else "duplicate_request_id"
            )
            continue
        row = rows[0]
        sira = row.get("sira")
        if type(sira) is not int or sira != expected.get("sira"):
            result["row_errors"] += 1
            result["rejected_rows"] += 1
            result["row_error_codes"].append("sira_mismatch")
            continue
        decision = row.get("karar")
        if not isinstance(decision, str) or decision not in GATE_DECISIONS:
            result["row_errors"] += 1
            result["rejected_rows"] += 1
            result["row_error_codes"].append("invalid_decision")
            continue
        if decision == "eligible":
            basis = row.get("basis")
            quote = row.get("evidence_quote")
            error_code = _gate_evidence_error_code(basis, quote, expected.get("source_text", ""))
            if error_code:
                result["row_errors"] += 1
                result["rejected_rows"] += 1
                result["row_error_codes"].append(f"evidence_{error_code}")
                continue
            result["eligible"].append({
                "request_id": request_id,
                "sira": sira,
                "basis": basis,
                "evidence_quote": quote,
            })
        else:
            if row.get("basis") not in (None, "") or row.get("evidence_quote") not in (None, ""):
                result["row_errors"] += 1
                result["rejected_rows"] += 1
                result["row_error_codes"].append("unexpected_evidence")
                continue
            if decision == "ineligible":
                result["ineligible"] += 1
            else:
                result["uncertain"] += 1

    result["batch_valid"] = result["row_errors"] == 0
    return result
