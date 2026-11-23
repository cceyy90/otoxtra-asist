"""
core/ai_client.py - Ultra Multi-Provider AI Stack (v6.3 - SINGLETON CLIENT)

v6.3 UPDATE:
  - PERFORMANCE FIX: Gemini Client artık Singleton olarak çalışıyor.
    Her ask_ai() çağrısında yeniden yaratılmıyor, hafızada tutuluyor.
  - PERFORMANCE FIX: _load_ai_config lru_cache ile cacheleniyor.
  - MONKEY-PATCH HACK KALDIRILDI! ask_ai fonksiyonuna max_tokens parametresi eklendi.
  - İŞ BÖLÜMÜ (Division of Labor): Puanlama ve Yazma aşamaları için ayrı model listeleri!
"""

import json
import os
import random
import re
import time
from functools import lru_cache
from typing import Any, Dict, Optional

import requests

from core.logger import log

# ========== GEMINI STACK ==========
# Kasim 2026: 2.0 kapatildi, 2.5 yeni projelere kisitli -> son care olarak en sonda.
GEMINI_MODELS_SCORING = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.5-flash-lite",
]

GEMINI_MODELS_WRITING = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
]

GEMINI_MODELS_DEFAULT = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
]

GROQ_MODELS = [
    "llama-3.3-70b-versatile",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "llama-3.1-8b-instant",
]

_BOOL_TRUE_VALUES = ("1", "true", "yes", "on")

# v6.3: Singleton Client için global değişken
_gemini_client_instance = None


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _get_env_str(name: str) -> str:
    return (os.getenv(name, "") or "").strip()


@lru_cache(maxsize=1)
def _load_ai_config() -> Dict[str, Any]:
    try:
        from core.config_loader import load_config
        settings = load_config("settings")
        if isinstance(settings, dict):
            ai_cfg = settings.get("ai", {})
            if isinstance(ai_cfg, dict):
                return ai_cfg
    except Exception as exc:
        log(f"ai_client._load_ai_config fallback: {exc}", "WARNING")
    return {}


def _get_retry_config() -> tuple[int, float, float]:
    cfg = _load_ai_config()
    attempts = _safe_int(cfg.get("retry_attempts", 2), 2)
    base_wait = _safe_float(cfg.get("retry_base_wait_seconds", 3.0), 3.0)
    max_wait = _safe_float(cfg.get("retry_max_wait_seconds", 10.0), 10.0)

    if attempts < 1:
        attempts = 2
    if base_wait <= 0:
        base_wait = 3.0
    if max_wait < base_wait:
        max_wait = base_wait

    return attempts, base_wait, max_wait


def _is_enabled(cfg: Dict[str, Any], key: str, default: bool = True) -> bool:
    value = cfg.get(key, default)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in _BOOL_TRUE_VALUES
    return bool(value)


def _classify_error(error_text: str) -> str:
    lower = (error_text or "").lower()
    if "timeout" in lower or "timed out" in lower:
        return "timeout"
    if "rate limit" in lower or "429" in lower:
        return "rate_limit"
    if "quota" in lower or "exceeded" in lower:
        return "quota_exceeded"
    if "token" in lower and ("limit" in lower or "too long" in lower):
        return "token_limit"
    if "404" in lower or "not found" in lower or "not_found" in lower:
        return "not_found"
    if "503" in lower or "unavailable" in lower:
        return "unavailable"
    if "500" in lower or "internal" in lower:
        return "internal_error"
    return "unknown"


def _should_retry(error_type: str, attempt: int, max_attempts: int) -> bool:
    if attempt >= max_attempts:
        return False
    if error_type in ("rate_limit", "quota_exceeded", "token_limit", "not_found", "unavailable", "internal_error"):
        return False
    return True


def _exponential_backoff_wait(attempt: int, base_wait: float, max_wait: float) -> None:
    wait = min(base_wait * (2 ** (attempt - 1)), max_wait)
    jitter = random.uniform(0, wait * 0.3)
    total_wait = wait + jitter
    log(f"Backoff wait: {total_wait:.2f}s (attempt={attempt})", "INFO")
    time.sleep(total_wait)


def _post_json(url: str, headers: dict, payload: dict, timeout: int) -> Optional[dict]:
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if response.status_code >= 400:
            log(f"HTTP {response.status_code}: {response.text[:300]}", "WARNING")
            return None
        return response.json()
    except Exception as exc:
        log(f"HTTP request hatasi: {exc}", "WARNING")
        return None


# ========== GEMINI PROVIDER (v6.3 SINGLETON) ==========

def _is_thinking_model(model_name: str) -> bool:
    return "2.5" in model_name


def _gemini_thinking_config(types, model_name: str):
    """Modele uygun dusuk-dusunme ayari. Donus: (ThinkingConfig|None, ekstra_token).

    - 2.5: thinking_budget=0 (kapali)
    - 3.5-lite / 3.1-lite / 3.6: thinking_level=MINIMAL
    - 3.7 / 3.8: MINIMAL desteklenmez -> LOW (dusunme tokenlari icin ek pay)
    """
    name = model_name or ""
    try:
        if "2.5" in name:
            return types.ThinkingConfig(thinking_budget=0), 0
        if "3.8" in name or "3.7" in name:
            return types.ThinkingConfig(thinking_level="LOW"), 1500
        if "3.6" in name or "3.5" in name or "3.1" in name:
            return types.ThinkingConfig(thinking_level="MINIMAL"), 300
    except Exception as exc:
        log(f"ThinkingConfig olusturulamadi ({name}): {exc}", "WARNING")
    return None, 0


def _get_gemini_client():
    """v6.3: Singleton Client. Sadece 1 kere yaratılır."""
    global _gemini_client_instance
    if _gemini_client_instance is not None:
        return _gemini_client_instance

    api_key = _get_env_str("GEMINI_API_KEY")
    if not api_key:
        return None

    try:
        from google import genai
        from google.genai import types as _genai_types
        # v9.4: Timeout'suz Gemini çağrısı Actions'ı 50 dk kilitleyebiliyordu (exit 124).
        # Tek istek en fazla 60 sn; takılırsa hata alınır ve sıradaki modele/sağlayıcıya geçilir.
        _gemini_client_instance = genai.Client(
            api_key=api_key,
            http_options=_genai_types.HttpOptions(timeout=60_000),
        )
        return _gemini_client_instance
    except Exception as exc:
        log(f"Gemini client init hatasi: {exc}", "WARNING")
        return None


def _try_gemini_single_model(prompt: str, model_name: str, cfg: Dict[str, Any], max_tokens_override: Optional[int] = None) -> Optional[str]:
    client = _get_gemini_client()
    if not client:
        return None

    temperature = _safe_float(cfg.get("temperature", 0.65), 0.65)
    
    if max_tokens_override is not None:
        max_tokens = max_tokens_override
    else:
        max_tokens = _safe_int(cfg.get("max_output_tokens", 1400), 1400)

    try:
        from google.genai import types
    except Exception as exc:
        log(f"Gemini types import hatasi: {exc}", "WARNING")
        return None

    try:
        thinking_cfg, extra_tokens = _gemini_thinking_config(types, model_name)
        cfg_kwargs = {
            "temperature": temperature,
            "max_output_tokens": max_tokens + extra_tokens,
        }
        if thinking_cfg is not None:
            cfg_kwargs["thinking_config"] = thinking_cfg
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(**cfg_kwargs),
        )

        text = (getattr(response, "text", "") or "").strip()
        return text or None

    except Exception as exc:
        error_type = _classify_error(str(exc))
        log(f"Gemini {model_name} error ({error_type}): {exc}", "WARNING")
        raise


def _try_gemini_stack(prompt: str, cfg: Dict[str, Any], stage: str = "generic", max_tokens_override: Optional[int] = None) -> Optional[str]:
    if not _is_enabled(cfg, "enable_gemini", True):
        return None

    stage_lower = stage.lower()
    if "scoring" in stage_lower:
        model_list = GEMINI_MODELS_SCORING
        log("Using SCORING model list (High RPD)", "INFO")
    elif "writing" in stage_lower:
        model_list = GEMINI_MODELS_WRITING
        log("Using WRITING model list (High Quality)", "INFO")
    else:
        model_list = GEMINI_MODELS_DEFAULT

    max_attempts, base_wait, max_wait = _get_retry_config()

    for model_idx, model_name in enumerate(model_list, start=1):
        log(f"Gemini Stack [{model_idx}/{len(model_list)}]: {model_name}", "INFO")

        for attempt in range(1, max_attempts + 1):
            try:
                result = _try_gemini_single_model(prompt, model_name, cfg, max_tokens_override)
                if result:
                    log(f"✅ Gemini success: {model_name} (attempt {attempt})", "INFO")
                    return result
            except Exception as exc:
                error_type = _classify_error(str(exc))

                if _should_retry(error_type, attempt, max_attempts):
                    log(f"Gemini {model_name} retry {attempt}/{max_attempts} ({error_type})", "WARNING")
                    _exponential_backoff_wait(attempt, base_wait, max_wait)
                    continue
                else:
                    log(f"Gemini {model_name} skip to next model ({error_type})", "WARNING")
                    break

        log(f"Gemini {model_name} failed, trying next model...", "WARNING")

    log("All Gemini models failed", "WARNING")
    return None


# ========== GROQ PROVIDER ==========
def _try_groq_single_model(prompt: str, model_name: str, cfg: Dict[str, Any], max_tokens_override: Optional[int] = None) -> Optional[str]:
    api_key = _get_env_str("GROQ_API_KEY")
    if not api_key:
        return None

    temperature = _safe_float(cfg.get("temperature", 0.65), 0.65)
    if max_tokens_override is not None:
        max_tokens = max_tokens_override
    else:
        max_tokens = _safe_int(cfg.get("max_output_tokens", 1400), 1400)

    try:
        from groq import Groq
    except Exception as exc:
        log(f"Groq import hatasi: {exc}", "WARNING")
        return None

    try:
        client = Groq(api_key=api_key, timeout=45.0, max_retries=1)
        response = client.chat.completions.create(
            model=model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        text = ""
        if response and response.choices:
            text = (response.choices[0].message.content or "").strip()
        return text or None
    except Exception as exc:
        error_type = _classify_error(str(exc))
        log(f"Groq {model_name} error ({error_type}): {exc}", "WARNING")
        raise


def _try_groq_stack(prompt: str, cfg: Dict[str, Any], max_tokens_override: Optional[int] = None) -> Optional[str]:
    if not _is_enabled(cfg, "enable_groq", True):
        return None

    max_attempts, base_wait, max_wait = _get_retry_config()

    for model_idx, model_name in enumerate(GROQ_MODELS, start=1):
        log(f"Groq Stack [{model_idx}/{len(GROQ_MODELS)}]: {model_name}", "INFO")

        for attempt in range(1, max_attempts + 1):
            try:
                result = _try_groq_single_model(prompt, model_name, cfg, max_tokens_override)
                if result:
                    log(f"✅ Groq success: {model_name} (attempt {attempt})", "INFO")
                    return result
            except Exception as exc:
                error_type = _classify_error(str(exc))

                if _should_retry(error_type, attempt, max_attempts):
                    log(f"Groq {model_name} retry {attempt}/{max_attempts} ({error_type})", "WARNING")
                    _exponential_backoff_wait(attempt, base_wait, max_wait)
                    continue
                else:
                    log(f"Groq {model_name} skip to next model ({error_type})", "WARNING")
                    break

        log(f"Groq {model_name} failed, trying next model...", "WARNING")

    log("All Groq models failed", "WARNING")
    return None


# ========== EMERGENCY STACK ==========
def _try_openrouter(prompt: str, cfg: Dict[str, Any], max_tokens_override: Optional[int] = None) -> Optional[str]:
    if not _is_enabled(cfg, "enable_openrouter", True):
        return None

    api_key = _get_env_str("OPENROUTER_API_KEY")
    if not api_key:
        return None

    model_name = str(cfg.get("openrouter_model", "openai/gpt-5.4-mini")).strip()
    temperature = _safe_float(cfg.get("temperature", 0.65), 0.65)
    if max_tokens_override is not None:
        max_tokens = max_tokens_override
    else:
        max_tokens = _safe_int(cfg.get("max_output_tokens", 1400), 1400)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    data = _post_json("https://openrouter.ai/api/v1/chat/completions", headers=headers, payload=payload, timeout=45)
    if not data:
        return None

    choices = data.get("choices", [])
    if not choices:
        return None

    message = choices[0].get("message", {})
    text = (message.get("content", "") or "").strip()
    return text or None


def _try_huggingface(prompt: str, cfg: Dict[str, Any], max_tokens_override: Optional[int] = None) -> Optional[str]:
    if not _is_enabled(cfg, "enable_huggingface", True):
        return None

    api_key = _get_env_str("HF_API_KEY")
    if not api_key:
        return None

    # Eski api-inference.huggingface.co kapandi (HTTP 410). Yeni: router (OpenAI uyumlu).
    model_name = str(cfg.get("hf_model", "openai/gpt-oss-120b")).strip()
    temperature = _safe_float(cfg.get("temperature", 0.65), 0.65)
    if max_tokens_override is not None:
        max_tokens = max_tokens_override
    else:
        max_tokens = _safe_int(cfg.get("max_output_tokens", 1400), 1400)

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model_name,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    data = _post_json("https://router.huggingface.co/v1/chat/completions", headers=headers, payload=payload, timeout=60)
    if not data or not isinstance(data, dict):
        return None

    choices = data.get("choices", [])
    if not choices:
        return None
    text = ((choices[0].get("message", {}) or {}).get("content", "") or "").strip()
    return text or None


# ========== VISION (GÖRSEL DOĞRULAMA) ==========
GEMINI_MODELS_VISION = [
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-2.5-flash",
]

_VISION_MAX_BYTES = 8 * 1024 * 1024


def _load_image_as_jpeg_bytes(image_path: str) -> Optional[bytes]:
    """Görseli PIL ile açıp JPEG byte'larına çevirir (webp/gif/png normalize edilir)."""
    try:
        import io
        from PIL import Image

        with Image.open(image_path) as img:
            img = img.convert("RGB")
            # Vision çağrısı için makul boyuta indir (hız + token tasarrufu)
            max_side = 1024
            if max(img.size) > max_side:
                ratio = max_side / float(max(img.size))
                img = img.resize(
                    (max(1, int(img.width * ratio)), max(1, int(img.height * ratio))),
                    Image.LANCZOS,
                )
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=85)
            data = buffer.getvalue()
        if not data or len(data) > _VISION_MAX_BYTES:
            return None
        return data
    except Exception as exc:
        log(f"Vision görsel hazırlama hatası: {exc}", "WARNING")
        return None


def ask_ai_with_image(prompt: str, image_path: str, max_tokens: Optional[int] = None) -> str:
    """Görsel + metin (multimodal) AI çağrısı.

    Görselleri yalnızca Gemini stack desteklediği için diğer provider'lara
    düşülmez. Hiçbir model doğrulama üretemezse boş string döner; çağıran
    kod bu durumda 'doğrulanamadı' varsayımıyla ilerler (fail-open).
    """
    if not isinstance(prompt, str) or not prompt.strip():
        return ""
    if not image_path or not os.path.exists(image_path):
        return ""

    cfg = _load_ai_config()
    if not _is_enabled(cfg, "enable_gemini", True):
        log("Vision çağrısı atlandı: gemini kapalı", "INFO")
        return ""

    client = _get_gemini_client()
    if not client:
        return ""

    image_bytes = _load_image_as_jpeg_bytes(image_path)
    if not image_bytes:
        log("Vision çağrısı atlandı: görsel hazırlanamadı", "WARNING")
        return ""

    try:
        from google.genai import types
    except Exception as exc:
        log(f"Vision types import hatası: {exc}", "WARNING")
        return ""

    tokens = max_tokens if max_tokens is not None else 400
    contents = [types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"), prompt]

    for model_name in GEMINI_MODELS_VISION:
        try:
            thinking_cfg, extra_tokens = _gemini_thinking_config(types, model_name)
            cfg_kwargs = {
                "temperature": 0.2,
                "max_output_tokens": tokens + extra_tokens,
            }
            if thinking_cfg is not None:
                cfg_kwargs["thinking_config"] = thinking_cfg
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=types.GenerateContentConfig(**cfg_kwargs),
            )
            text = (getattr(response, "text", "") or "").strip()
            if text:
                log(f"✅ Vision success: {model_name}", "INFO")
                return text
        except Exception as exc:
            log(f"Vision {model_name} hatası: {exc}", "WARNING")
            continue

    log("Vision: tüm Gemini modelleri başarısız, OpenRouter vision yedeği deneniyor", "WARNING")
    return _try_openrouter_vision(prompt, image_bytes, tokens, cfg)


def _try_openrouter_vision(prompt: str, image_bytes: bytes, max_tokens: int, cfg: Dict[str, Any]) -> str:
    """Gemini vision çalışmazsa (kota/model hatası) OpenRouter üzerinden görsel doğrulama.

    Hata durumunda boş string döner (çağıran fail-closed/soft-accept kararını verir).
    """
    if not _is_enabled(cfg, "enable_openrouter", True):
        return ""
    api_key = _get_env_str("OPENROUTER_API_KEY")
    if not api_key:
        return ""

    import base64

    model_name = str(cfg.get("openrouter_vision_model", cfg.get("openrouter_model", "openai/gpt-5.4-mini"))).strip()
    data_url = "data:image/jpeg;base64," + base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": model_name,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "temperature": 0.2,
        "max_tokens": max(max_tokens, 600),
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        data = _post_json("https://openrouter.ai/api/v1/chat/completions", headers=headers, payload=payload, timeout=60)
        if not data or not isinstance(data, dict):
            return ""
        choices = data.get("choices", [])
        if not choices:
            return ""
        text = ((choices[0].get("message", {}) or {}).get("content", "") or "").strip()
        if text:
            log(f"✅ Vision success (OpenRouter): {model_name}", "INFO")
        return text
    except Exception as exc:
        log(f"OpenRouter vision hatası: {exc}", "WARNING")
        return ""


# ========== MAIN AI CLIENT ==========
def ask_ai(prompt: str, stage: str = "generic", max_tokens: Optional[int] = None) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        log("ai_client.ask_ai: bos prompt", "WARNING")
        return ""

    cfg = _load_ai_config()

    log(f"=== AI Request Start (stage={stage}) ===", "INFO")

    log("Trying GEMINI STACK...", "INFO")
    result = _try_gemini_stack(prompt, cfg, stage, max_tokens)
    if result:
        log("✅ GEMINI STACK SUCCESS", "INFO")
        return result

    log("Trying GROQ STACK...", "INFO")
    result = _try_groq_stack(prompt, cfg, max_tokens)
    if result:
        log("✅ GROQ STACK SUCCESS", "INFO")
        return result

    log("Trying EMERGENCY: OpenRouter...", "INFO")
    result = _try_openrouter(prompt, cfg, max_tokens)
    if result:
        log("✅ OPENROUTER SUCCESS", "INFO")
        return result

    log("Trying EMERGENCY: HuggingFace...", "INFO")
    result = _try_huggingface(prompt, cfg, max_tokens)
    if result:
        log("✅ HUGGINGFACE SUCCESS", "INFO")
        return result

    log("❌ ALL PROVIDERS FAILED", "ERROR")
    return ""


# ========== JSON PARSER ==========

def _strip_code_fences(text: str) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)```", cleaned, flags=re.IGNORECASE)
    if fenced:
        return "\n".join([x.strip() for x in fenced if x.strip()]).strip()
    return cleaned


def _extract_balanced_json_candidates(text: str) -> list[str]:
    candidates: list[str] = []
    stack: list[str] = []
    start_idx = None

    for idx, ch in enumerate(text):
        if ch in "{[":
            if start_idx is None:
                start_idx = idx
            stack.append(ch)
        elif ch in "}]":
            if not stack:
                continue
            opener = stack[-1]
            if (opener == "{" and ch == "}") or (opener == "[" and ch == "]"):
                stack.pop()
                if not stack and start_idx is not None:
                    snippet = text[start_idx: idx + 1].strip()
                    if snippet:
                        candidates.append(snippet)
                    start_idx = None
            else:
                stack = []
                start_idx = None
    return sorted(set(candidates), key=len, reverse=True)


def _try_raw_decode_stream(text: str):
    decoder = json.JSONDecoder()
    idx = 0
    length = len(text)

    while idx < length:
        while idx < length and text[idx].isspace():
            idx += 1
        if idx >= length:
            break
        try:
            obj, _end_idx = decoder.raw_decode(text, idx)
            return obj
        except Exception:
            idx += 1
    return None


def _extract_json_after_thinking(text: str) -> Optional[str]:
    if not text:
        return None
    closer_pos = -1
    closer_char = None
    for i in range(len(text) - 1, -1, -1):
        if text[i] in ("]", "}"):
            closer_pos = i
            closer_char = text[i]
            break
    if closer_pos == -1:
        return None
    opener_char = "[" if closer_char == "]" else "{"
    depth = 0
    for i in range(closer_pos, -1, -1):
        ch = text[i]
        if ch == closer_char:
            depth += 1
        elif ch == opener_char:
            depth -= 1
            if depth == 0:
                snippet = text[i: closer_pos + 1].strip()
                return snippet if snippet else None
    return None


def parse_ai_json(response: str) -> Any:
    cleaned = (response or "").strip()
    if not cleaned:
        return None
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    no_fence = _strip_code_fences(cleaned)
    if no_fence and no_fence != cleaned:
        try:
            return json.loads(no_fence)
        except Exception:
            pass
    source_for_scan = no_fence if no_fence else cleaned
    candidates = _extract_balanced_json_candidates(source_for_scan)
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if parsed or parsed == 0:
                return parsed
        except Exception:
            continue
    thinking_extracted = _extract_json_after_thinking(source_for_scan)
    if thinking_extracted and thinking_extracted != source_for_scan:
        try:
            parsed = json.loads(thinking_extracted)
            if parsed or parsed == 0:
                log("parse_ai_json: thinking sonrasi JSON bulundu", "INFO")
                return parsed
        except Exception:
            pass
        sub_candidates = _extract_balanced_json_candidates(thinking_extracted)
        for candidate in sub_candidates:
            try:
                parsed = json.loads(candidate)
                if parsed or parsed == 0:
                    log("parse_ai_json: thinking sonrasi balanced JSON bulundu", "INFO")
                    return parsed
            except Exception:
                continue
    try:
        parsed = _try_raw_decode_stream(source_for_scan)
        if parsed is not None:
            return parsed
    except Exception as exc:
        log(f"ai_client.parse_ai_json raw_decode error: {exc}", "WARNING")
    log("ai_client.parse_ai_json fallback: parse edilemedi", "WARNING")
    return None
