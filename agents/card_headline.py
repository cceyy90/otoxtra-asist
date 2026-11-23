"""
agents/card_headline.py - Başlık kartı için tek cümlelik vurucu başlık üretimi.

Yalnızca görsel bulunamayıp başlık kartı üretileceği zaman çağrılır.
AI başarısız olursa haber başlığından güvenli bir kısaltma üretilir.
"""
import re

from core.ai_client import ask_ai
from core.config_loader import load_config
from core.helpers import turkish_upper
from core.logger import log

_MAX_CHARS = 64
_MIN_CHARS = 12
_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")


def _shorten_title(title: str, limit: int = _MAX_CHARS) -> str:
    """Haber başlığını kelime sınırında kısaltır (kaynak eki ve noktalamayı temizler)."""
    text = " ".join((title or "").split())
    text = re.split(r"\s[|\u2013\u2014-]\s", text)[0].strip()
    if len(text) <= limit:
        return text.rstrip(" .:;,")
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" .:;,-")


def _clean_headline(raw: str) -> str:
    if not raw:
        return ""
    line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
    line = line.strip(" \"'`*#“”‘’«»")
    line = _EMOJI_RE.sub("", line)
    line = re.sub(r"#\w+", "", line)
    line = " ".join(line.split()).rstrip(" .:;,-")
    return line


def _is_valid(headline: str) -> bool:
    if not headline or "?" in headline:
        return False
    if not (_MIN_CHARS <= len(headline) <= _MAX_CHARS + 12):
        return False
    words = headline.split()
    if not (3 <= len(words) <= 12):
        return False
    # Tek cümle: ortada nokta/ünlem yok
    if re.search(r"[.!]\s+\S", headline):
        return False
    return True


def generate_card_headline(article: dict) -> str:
    """Kart için BÜYÜK HARFLİ tek cümlelik başlık döndürür (asla boş dönmez)."""
    title = (article.get("title", "") or "").strip()
    fallback = turkish_upper(_shorten_title(title))

    try:
        prompts = load_config("prompts")
        base_prompt = prompts.get("card_headline_writer", "") if isinstance(prompts, dict) else ""
        if not base_prompt:
            return fallback

        summary = (article.get("summary", "") or "")[:300]
        prompt = f"{base_prompt}\n\nBAŞLIK: {title}\nÖZET: {summary}\n"
        raw = ask_ai(prompt, stage="writing", max_tokens=120)
        headline = _clean_headline(raw)
        if _is_valid(headline):
            log(f"Kart basligi uretildi: {headline}", "INFO")
            return turkish_upper(headline)
        log(f"Kart basligi gecersiz ('{(headline or '')[:60]}'), haber basligi kisaltilacak", "WARNING")
    except Exception as exc:
        log(f"Kart basligi uretilemedi: {exc}", "WARNING")

    return fallback or "OTOMOTİV GÜNDEMİNDE YENİ GELİŞME"
