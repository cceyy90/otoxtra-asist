"""
platforms/telegram.py
Basit Telegram mesaj gonderim katmani.
"""

import fcntl
import json
import os
import re
from contextlib import contextmanager
from typing import Optional
from urllib.parse import quote, quote_plus

import requests

from core.config_loader import get_project_root, load_json, save_json
from core.logger import log


def _get_env(name: str) -> str:
    return (os.environ.get(name, "") or "").strip()


def _api_base() -> str:
    """Telegram API kök adresi. Üretimde varsayılan; yalnızca testlerde TELEGRAM_API_BASE ile değişir."""
    return (_get_env("TELEGRAM_API_BASE") or "https://api.telegram.org").rstrip("/")


def _sanitize_log_text(text: object, bot_token: str = "", limit: int = 250) -> str:
    """Log metnindeki Telegram token'larini ve hassas URL'leri maskeler."""
    raw = str(text or "")
    if not raw:
        return ""

    sanitized = raw
    if bot_token:
        sanitized = sanitized.replace(bot_token, "[REDACTED]")
        for encoded in (quote(bot_token, safe=""), quote_plus(bot_token)):
            if encoded and encoded != bot_token:
                sanitized = re.sub(
                    re.escape(encoded),
                    "[REDACTED]",
                    sanitized,
                    flags=re.IGNORECASE,
                )
        if ":" in bot_token:
            _, secret_part = bot_token.split(":", 1)
            if len(secret_part) >= 6:
                sanitized = sanitized.replace(secret_part, "[REDACTED]")
                for encoded_secret in (quote(secret_part, safe=""), quote_plus(secret_part)):
                    if encoded_secret and encoded_secret != secret_part:
                        sanitized = re.sub(
                            re.escape(encoded_secret),
                            "[REDACTED]",
                            sanitized,
                            flags=re.IGNORECASE,
                        )

    sanitized = re.sub(
        r"(?:https?:\\?/\\?/)?api\.telegram\.org[^\s\"'<>]*",
        "[REDACTED_URL]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"https?:\\?/\\?/[^\s\"'<>]+",
        "[REDACTED_URL]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"(?:/?file)?/bot[^\s\"'<>]*",
        "[REDACTED_URL]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"\bbot\d+(?::|%3a)[A-Za-z0-9_%-]+",
        "bot[REDACTED]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"\b\d+(?::|%3a)[A-Za-z0-9_-]{6,}\b",
        "[REDACTED]",
        sanitized,
        flags=re.IGNORECASE,
    )
    return sanitized[:limit]


def _format_api_error(data: object, bot_token: str = "") -> str:
    """Telegram API hata yanitindan yalnizca guvenli ozet alanlarini cikarir."""
    if not isinstance(data, dict):
        return f"gecersiz yanit ({type(data).__name__})"

    parts: list[str] = []
    error_code = data.get("error_code")
    if isinstance(error_code, int) and not isinstance(error_code, bool):
        parts.append(f"error_code={error_code}")

    description = data.get("description")
    if isinstance(description, str) and description.strip():
        safe_desc = _sanitize_log_text(description.strip(), bot_token=bot_token, limit=250)
        if safe_desc:
            parts.append(safe_desc)

    return " - ".join(parts) if parts else "ok=False"


def _format_http_error(status_code: int, response_text: object, bot_token: str = "") -> str:
    """HTTP hata logunu token veya hassas URL icermeden bicimlendirir."""
    if isinstance(response_text, str):
        stripped = response_text.strip()
        if stripped.startswith("{") and len(stripped) <= 65536:
            try:
                parsed = json.loads(stripped)
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and (
                (isinstance(parsed.get("error_code"), int) and not isinstance(parsed.get("error_code"), bool))
                or (isinstance(parsed.get("description"), str) and parsed.get("description", "").strip())
            ):
                return f"HTTP {status_code}: {_format_api_error(parsed, bot_token=bot_token)}"
    return f"HTTP {status_code}"


def send_message(text: str) -> bool:
    """
    Telegram'a duz metin mesaj gonderir.
    Hata olursa False doner, exception disari firlatmaz.
    """
    if not text or not text.strip():
        log("telegram.send_message: bos mesaj, atlandi", "WARNING")
        return False

    bot_token = _get_env("TELEGRAM_BOT_TOKEN")
    chat_id = _get_env("TELEGRAM_CHAT_ID")

    if not bot_token or not chat_id:
        log("telegram.send_message: TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID eksik", "WARNING")
        return False

    url = f"{_api_base()}/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text.strip(),
        "disable_web_page_preview": True,
    }

    try:
        response = requests.post(url, json=payload, timeout=15)
        if response.status_code >= 400:
            log(
                f"telegram.send_message {_format_http_error(response.status_code, response.text, bot_token)}",
                "WARNING",
            )
            return False

        data = response.json()
        if not data.get("ok", False):
            log(
                f"telegram.send_message API error: {_format_api_error(data, bot_token)}",
                "WARNING",
            )
            return False

        log("telegram.send_message basarili", "INFO")
        return True

    except Exception as exc:
        log(f"telegram.send_message hata: {type(exc).__name__}", "WARNING")
        return False


def _state_file_path() -> str:
    return os.path.join(get_project_root(), "data", "telegram_updates_state.json")


def ops_tuketici_mi() -> bool:
    """
    True ise getUpdates'i yalnızca operasyon servisi (core/ops_bot.py) çağırır.
    Runner bu modda Telegram güncellemelerini kendisi okumaz/onaylamaz; yalnızca
    operasyon servisinin yazdığı kuyruk durumunu (telegram_updates_state.json) tüketir.
    calistir.sh bu modu ayarlar. Varsayılan (boş) eski davranıştır.
    """
    return _get_env("TELEGRAM_TUKETICI").lower() == "ops"


@contextmanager
def durum_kilidi():
    """telegram_updates_state.json okuma-değiştirme-yazma bölgelerini runner ile operasyon servisi arasında serileştirir."""
    yol = os.path.join(get_project_root(), "data", ".telegram_durum.lock")
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    with open(yol, "a") as tutamac:
        fcntl.flock(tutamac, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(tutamac, fcntl.LOCK_UN)


def _load_state() -> dict:
    path = _state_file_path()
    state_exists = os.path.exists(path)
    data = load_json(path)
    if not isinstance(data, dict):
        data = {}

    last_update_id = data.get("last_update_id", 0)
    try:
        last_update_id = int(last_update_id)
    except Exception:
        last_update_id = 0

    pending_groups = data.get("pending_groups", [])
    if not isinstance(pending_groups, list):
        pending_groups = []

    safe_pending: list[dict] = []
    for group in pending_groups:
        if not isinstance(group, dict):
            continue
        group_key = str(group.get("group_key", "") or "").strip()
        if not group_key:
            continue
        items = group.get("items", [])
        if not isinstance(items, list) or not items:
            continue
        safe_items: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            file_id = str(item.get("file_id", "") or "").strip()
            if not file_id:
                continue
            safe_items.append(
                {
                    "update_id": int(item.get("update_id", 0) or 0),
                    "message_id": int(item.get("message_id", 0) or 0),
                    "file_id": file_id,
                }
            )
        if not safe_items:
            continue
        safe_pending.append(
            {
                "group_key": group_key,
                "media_group_id": str(group.get("media_group_id", "") or "").strip(),
                "caption": str(group.get("caption", "") or "").strip(),
                "max_update_id": int(group.get("max_update_id", 0) or 0),
                "items": safe_items,
            }
        )

    return {
        "last_update_id": max(0, last_update_id),
        "pending_groups": safe_pending,
        "state_exists": state_exists,
    }


def _save_state(last_update_id: int, pending_groups: list[dict]) -> bool:
    """Durumu atomik yazar. Başarısızsa False döner (çağıran Telegram'ı onaylamamalı)."""
    path = _state_file_path()
    return bool(save_json(
        path,
        {
            "last_update_id": int(last_update_id),
            "pending_groups": pending_groups if isinstance(pending_groups, list) else [],
        },
    ))


def _durum_dosyasi_bozuk_mu() -> bool:
    """Durum dosyası VAR ama okunamıyor/JSON değil ise True. (Bozuk dosya 0 gibi okunup eski güncellemeler tekrar gelmesin diye.)"""
    path = _state_file_path()
    if not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            return not isinstance(json.load(f), dict)
    except Exception:
        return True


def _telegram_api_get(method: str, params: Optional[dict] = None, timeout: int = 20) -> Optional[dict]:
    bot_token = _get_env("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        return None
    url = f"{_api_base()}/bot{bot_token}/{method}"
    try:
        response = requests.get(url, params=params or {}, timeout=timeout)
        if response.status_code >= 400:
            log(
                f"telegram.{method} {_format_http_error(response.status_code, response.text, bot_token)}",
                "WARNING",
            )
            return None
        data = response.json()
        if not isinstance(data, dict) or not data.get("ok", False):
            log(
                f"telegram.{method} API error: {_format_api_error(data, bot_token)}",
                "WARNING",
            )
            return None
        return data
    except Exception as exc:
        log(f"telegram.{method} hata: {type(exc).__name__}", "WARNING")
        return None


def _extract_image_file_id(message: dict) -> str:
    photos = message.get("photo", [])
    if isinstance(photos, list) and photos:
        for photo in reversed(photos):
            if isinstance(photo, dict) and photo.get("file_id"):
                return str(photo.get("file_id"))

    document = message.get("document", {})
    if isinstance(document, dict):
        mime = str(document.get("mime_type", "")).lower()
        if mime.startswith("image/") and document.get("file_id"):
            return str(document.get("file_id"))

    return ""


def _extract_message_candidate(update: dict, expected_chat_id: str) -> Optional[dict]:
    message = update.get("message", {})
    if not isinstance(message, dict):
        return None

    message_chat_id = str(((message.get("chat") or {}).get("id", ""))).strip()
    if message_chat_id != expected_chat_id:
        return None

    file_id = _extract_image_file_id(message)
    if not file_id:
        return None

    return {
        "update_id": int(update.get("update_id", 0) or 0),
        "message_id": int(message.get("message_id", 0) or 0),
        "file_id": file_id,
        "caption": (message.get("caption") or "").strip(),
        "media_group_id": str(message.get("media_group_id", "") or "").strip(),
    }


def _build_grouped_candidates(updates: list, chat_id: str) -> list[dict]:
    groups_by_key: dict[str, dict] = {}
    ordered_keys: list[str] = []

    for update in updates:
        if not isinstance(update, dict):
            continue

        candidate = _extract_message_candidate(update, chat_id)
        if not candidate:
            continue

        media_group_id = candidate.get("media_group_id", "")
        group_key = media_group_id if media_group_id else f"single:{candidate['update_id']}"

        if group_key not in groups_by_key:
            groups_by_key[group_key] = {
                "group_key": group_key,
                "media_group_id": media_group_id,
                "items": [],
                "caption": "",
                "max_update_id": 0,
            }
            ordered_keys.append(group_key)

        group = groups_by_key[group_key]
        group["items"].append(candidate)
        group["max_update_id"] = max(int(group.get("max_update_id", 0)), int(candidate["update_id"]))
        if not group.get("caption") and candidate.get("caption"):
            group["caption"] = candidate["caption"]

    return [groups_by_key[key] for key in ordered_keys]


def _merge_pending_groups(existing: list[dict], incoming: list[dict]) -> list[dict]:
    merged: list[dict] = []
    seen_keys: set[str] = set()

    for item in existing + incoming:
        if not isinstance(item, dict):
            continue
        key = str(item.get("group_key", "") or "").strip()
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        merged.append(item)

    return merged


def _build_queue_info(pending_groups: list[dict]) -> dict:
    total_groups = 0
    ready_groups = 0
    no_caption_groups = 0
    total_images = 0
    previews: list[str] = []

    for group in pending_groups if isinstance(pending_groups, list) else []:
        if not isinstance(group, dict):
            continue

        total_groups += 1
        caption = str(group.get("caption", "") or "").strip()
        items = group.get("items", [])
        if not isinstance(items, list):
            items = []

        unique_file_ids: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            file_id = str(item.get("file_id", "") or "").strip()
            if file_id:
                unique_file_ids.add(file_id)

        image_count = len(unique_file_ids)
        total_images += image_count

        if caption and image_count > 0:
            ready_groups += 1
            title = caption.split("\n")[0].strip()[:70] or "Baslik yok"
            previews.append(f"- ({image_count} gorsel) {title}")
        else:
            no_caption_groups += 1

    has_pending = ready_groups > 0
    return {
        "total_groups": total_groups,
        "ready_count": ready_groups,
        "no_caption_count": no_caption_groups,
        "total_images": total_images,
        "has_pending": has_pending,
        "previews": previews,
    }


def get_pending_shareable_queue_info() -> dict:
    """
    Kaydedilmis Telegram bekleyen manuel paylasim kuyrugu ozeti.
    Bu fonksiyon sadece state'i okur, kuyruğu tuketmez.
    """
    state = _load_state()
    pending_groups = state.get("pending_groups", [])
    info = _build_queue_info(pending_groups)
    info["last_update_id"] = int(state.get("last_update_id", 0))
    return info


def get_pending_shareable_queue_text(max_items: int = 5) -> str:
    info = get_pending_shareable_queue_info()
    previews = info.get("previews", [])
    if not isinstance(previews, list):
        previews = []

    lines = [
        "Telegram Manuel Kuyruk",
        f"Toplam grup: {int(info.get('total_groups', 0))}",
        f"Paylasima hazir: {int(info.get('ready_count', 0))}",
        f"Aciklama bekleyen: {int(info.get('no_caption_count', 0))}",
        f"Toplam gorsel: {int(info.get('total_images', 0))}",
    ]

    if previews:
        lines.append("Ilk bekleyenler:")
        for row in previews[:max(1, max_items)]:
            lines.append(str(row))
        if len(previews) > max_items:
            lines.append(f"... +{len(previews) - max_items} grup daha")
    else:
        lines.append("Bekleyen manuel paylasim yok.")

    return "\n".join(lines)


def _extract_message_text(update: dict, expected_chat_id: str) -> str:
    message = update.get("message", {})
    if not isinstance(message, dict):
        return ""
    message_chat_id = str(((message.get("chat") or {}).get("id", ""))).strip()
    if message_chat_id != expected_chat_id:
        return ""
    text = str(message.get("text", "") or "").strip()
    return text


def _normalize_command(text: str) -> str:
    if not text:
        return ""
    first = text.split()[0].strip().lower()
    if "@" in first:
        first = first.split("@", 1)[0]
    return first


def _handle_queue_commands(updates: list, chat_id: str) -> None:
    if not isinstance(updates, list) or not updates:
        return

    queue_cmds = {"/kuyruk", "/queue", "/bekleyen", "/manualqueue"}
    for update in updates:
        if not isinstance(update, dict):
            continue
        text = _extract_message_text(update, chat_id)
        if not text:
            continue
        cmd = _normalize_command(text)
        if cmd in queue_cmds:
            report = get_pending_shareable_queue_text(max_items=5)
            ok = send_message(report)
            if ok:
                log("telegram queue command yanitlandi", "INFO")


def _download_telegram_file(file_id: str, update_id: int, message_id: int) -> str:
    bot_token = _get_env("TELEGRAM_BOT_TOKEN")
    if not bot_token or not file_id:
        return ""

    file_result = _telegram_api_get("getFile", {"file_id": file_id})
    if not file_result:
        return ""

    file_path = (((file_result.get("result") or {}).get("file_path")) or "").strip()
    if not file_path:
        return ""

    project_root = get_project_root()
    media_dir = os.path.join(project_root, "data", "telegram_media")
    os.makedirs(media_dir, exist_ok=True)

    _, ext = os.path.splitext(file_path)
    safe_ext = ext if ext.lower() in {".jpg", ".jpeg", ".png", ".webp"} else ".jpg"
    local_path = os.path.join(media_dir, f"tg_{update_id}_{message_id}{safe_ext}")

    file_url = f"{_api_base()}/file/bot{bot_token}/{file_path}"
    try:
        with requests.get(file_url, stream=True, timeout=30) as response:
            if response.status_code >= 400:
                log(f"telegram.file download HTTP {response.status_code}", "WARNING")
                return ""
            with open(local_path, "wb") as out:
                for chunk in response.iter_content(chunk_size=1024 * 128):
                    if chunk:
                        out.write(chunk)
        return local_path
    except Exception as exc:
        log(f"telegram.file download hata: {type(exc).__name__}", "WARNING")
        return ""


def consume_pending_shareable_content() -> Optional[dict]:
    """
    Telegram sohbetinden gelen (gorsel + aciklama) ilk mesaji alir, indirir
    ve bot pipeline'inda haber benzeri islenecek payload dondurur.
    Bulunamazsa None dondurur.
    Ops modunda (ops_tuketici_mi) getUpdates çağrılmaz; kuyruk kilit altında tüketilir.
    """
    if ops_tuketici_mi():
        with durum_kilidi():
            return _consume_pending_icerik(ops_modu=True)
    return _consume_pending_icerik(ops_modu=False)


def _consume_pending_icerik(ops_modu: bool) -> Optional[dict]:
    bot_token = _get_env("TELEGRAM_BOT_TOKEN")
    chat_id = _get_env("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        return None

    state = _load_state()
    last_update_id = int(state.get("last_update_id", 0))
    pending_groups = state.get("pending_groups", [])
    state_exists = bool(state.get("state_exists", False))
    if not isinstance(pending_groups, list):
        pending_groups = []

    updates_result = None if ops_modu else _telegram_api_get(
        "getUpdates",
        {
            "offset": last_update_id + 1,
            "limit": 50,
            "allowed_updates": ["message"],
        },
        timeout=25,
    )

    newest_id = last_update_id
    incoming_updates: list = []
    if updates_result:
        updates = updates_result.get("result", [])
        if isinstance(updates, list) and updates:
            incoming_updates = updates
            for update in updates:
                if not isinstance(update, dict):
                    continue
                newest_id = max(newest_id, int(update.get("update_id", 0) or 0))

            incoming_groups = _build_grouped_candidates(updates, chat_id)
            if incoming_groups:
                pending_groups = _merge_pending_groups(pending_groups, incoming_groups)
            _save_state(newest_id, pending_groups)

    if not state_exists and newest_id > 0:
        log(
            "telegram state bulunamadi, kuyruktaki eski guncellemeler temizlenip yalnizca yeni mesajlar beklenecek",
            "INFO",
        )
        _save_state(newest_id, [])
        return None

    # Kuyruk komutu yaniti (bot calistiginda islenir)
    if incoming_updates:
        _handle_queue_commands(incoming_updates, chat_id)

    if not pending_groups:
        if newest_id != last_update_id:
            _save_state(newest_id, [])
        return None

    selected_payload: Optional[dict] = None
    selected_group_key = ""
    for group in pending_groups:
        caption = (group.get("caption", "") or "").strip()
        if not caption:
            continue

        image_paths: list[str] = []
        seen_file_ids: set[str] = set()

        for item in group.get("items", []):
            file_id = str(item.get("file_id", "") or "").strip()
            if not file_id or file_id in seen_file_ids:
                continue
            seen_file_ids.add(file_id)

            local_path = _download_telegram_file(
                file_id=file_id,
                update_id=int(item.get("update_id", 0) or 0),
                message_id=int(item.get("message_id", 0) or 0),
            )
            if local_path:
                image_paths.append(local_path)

        if not image_paths:
            continue

        primary_update_id = int(group.get("max_update_id", 0) or 0)
        selected_payload = {
            "article": {
                "title": caption.split("\n")[0][:90] or "Telegram Gonderisi",
                "summary": caption,
                "link": "",
                "source_name": "Telegram",
                "topic_fingerprint": "",
                "manual_priority": True,
            },
            "post_text": caption,
            "image_path": image_paths[0],
            "image_paths": image_paths,
            "image_source": "telegram",
            "image_count": len(image_paths),
            "telegram_update_id": primary_update_id,
            "telegram_group_key": str(group.get("group_key", "") or "").strip(),
            "telegram_message_ids": [
                int(item.get("message_id", 0) or 0)
                for item in group.get("items", [])
                if isinstance(item, dict)
            ],
        }
        selected_group_key = str(group.get("group_key", "") or "").strip()
        break

    if selected_group_key:
        pending_groups = [
            group for group in pending_groups if str(group.get("group_key", "") or "").strip() != selected_group_key
        ]
        _save_state(newest_id, pending_groups)
    elif newest_id != last_update_id:
        _save_state(newest_id, pending_groups)

    return selected_payload


def _chat_id_of(update: dict) -> str:
    mesaj = update.get("message") if isinstance(update, dict) else None
    if not isinstance(mesaj, dict):
        return ""
    return str((mesaj.get("chat") or {}).get("id", "")).strip()


def ops_poll_once(long_poll_seconds: int = 25) -> Optional[list]:
    """
    Operasyon servisinin TEK getUpdates çağrısı (TELEGRAM_TUKETICI=ops modunda).

    Güvenlik sözleşmesi:
      - offset = son KAYDEDİLMİŞ update_id + 1. Telegram, offset'in altını onaylar; onay yalnızca
        bir sonraki çağrıda offset ile gerçekleşir. Bu yüzden onay, durum dosyasına yazılan değere bağlıdır.
      - Durum yazımı başarısızsa güncellemeler DÖNDÜRÜLMEZ (komut çalışmaz) ve onay ilerlemez;
        aynı güncellemeler sonraki çağrıda tekrar gelir.
      - Durum dosyası var ama bozuksa poll yapılmaz (0 kabul edilip eski güncellemeler yeniden işlenmez).
      - Son onaylı id'nin altındaki (tekrar gelen) güncellemeler yok sayılır: aynı mesaj iki kez işlenmez.
      - Fotoğraf adayları aynı kalıcı kuyruğa (pending_groups) yazılır; burada hiçbir fotoğraf yayınlanmaz.
    Dönüş: yetkili sohbetten gelen güncellemeler (komut ayrıştırması çağıranda). None: hiçbir durum değişmedi.
    """
    bot_token = _get_env("TELEGRAM_BOT_TOKEN")
    chat_id = _get_env("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        return None

    with durum_kilidi():
        if _durum_dosyasi_bozuk_mu():
            log("telegram ops: durum dosyası bozuk; güvenlik için poll yapılmadı", "ERROR")
            return None
        onceki = _load_state()
    son = int(onceki["last_update_id"])

    if not onceki["state_exists"]:
        ilk = _telegram_api_get(
            "getUpdates",
            {"limit": 100, "allowed_updates": json.dumps(["message"])},
            timeout=20,
        )
        if ilk is None:
            return None
        ids = [int(u.get("update_id", 0) or 0) for u in ilk.get("result", []) if isinstance(u, dict)]
        with durum_kilidi():
            if not _save_state(max(ids or [0]), []):
                log("telegram ops: ilk durum yazılamadı; onay ilerletilmedi", "ERROR")
                return None
        log(f"telegram ops: ilk başlatma, {len(ids)} bekleyen eski güncelleme yok sayıldı", "INFO")
        return []

    veri = _telegram_api_get(
        "getUpdates",
        {
            "offset": son + 1,
            "limit": 100,
            "timeout": int(long_poll_seconds),
            "allowed_updates": json.dumps(["message"]),
        },
        timeout=int(long_poll_seconds) + 15,
    )
    if veri is None:
        return None

    ham = [u for u in veri.get("result", []) if isinstance(u, dict)]
    # Son onaylı id'nin altı/eşiti tekrar gelmişse yok say (çift işleme koruması).
    guncellemeler = [u for u in ham if int(u.get("update_id", 0) or 0) > son]
    en_yuksek = max([son] + [int(u.get("update_id", 0) or 0) for u in guncellemeler])

    with durum_kilidi():
        guncel = _load_state()
        pending = guncel["pending_groups"]
        adaylar = _build_grouped_candidates(guncellemeler, chat_id) if guncellemeler else []
        if adaylar:
            pending = _merge_pending_groups(pending, adaylar)
        if en_yuksek != son or adaylar:
            if not _save_state(en_yuksek, pending):
                # Kayıt yoksa onay ilerlemez, komut çalışmaz; güncellemeler sonraki çağrıda tekrar gelir.
                log("telegram ops: durum yazılamadı; güncellemeler onaylanmadı, yeniden denenecek", "ERROR")
                return None

    yetkili = [u for u in guncellemeler if _chat_id_of(u) == chat_id]
    # Kuyruk komutu (/kuyruk vb.) yanıtı: runner artık getUpdates görmediği için burada verilir.
    _handle_queue_commands(yetkili, chat_id)
    return yetkili


def _telegram_api_post(method: str, payload: Optional[dict] = None, timeout: int = 20) -> Optional[dict]:
    bot_token = _get_env("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        return None
    url = f"{_api_base()}/bot{bot_token}/{method}"
    try:
        response = requests.post(url, json=payload or {}, timeout=timeout)
        if response.status_code >= 400:
            log(
                f"telegram.{method} {_format_http_error(response.status_code, response.text, bot_token)}",
                "WARNING",
            )
            return None
        data = response.json()
        if not isinstance(data, dict) or not data.get("ok", False):
            log(
                f"telegram.{method} API error: {_format_api_error(data, bot_token)}",
                "WARNING",
            )
            return None
        return data
    except Exception as exc:
        log(f"telegram.{method} hata: {type(exc).__name__}", "WARNING")
        return None


def finalize_consumed_shareable_content(telegram_payload: dict) -> None:
    """
    Basariyla paylasilan Telegram icerigi icin:
      - Sohbetteki kaynak mesaj(lar)i silmeye calisir.
      - Indirilen gecici dosyalari temizler.
    """
    if not isinstance(telegram_payload, dict):
        return

    chat_id = _get_env("TELEGRAM_CHAT_ID")
    message_ids = telegram_payload.get("telegram_message_ids", [])
    if chat_id and isinstance(message_ids, list):
        for message_id in message_ids:
            try:
                int_message_id = int(message_id)
            except Exception:
                continue
            _telegram_api_post(
                "deleteMessage",
                payload={"chat_id": chat_id, "message_id": int_message_id},
                timeout=15,
            )

    files_to_remove: list[str] = []
    for path in telegram_payload.get("image_paths", []) if isinstance(telegram_payload.get("image_paths", []), list) else []:
        if isinstance(path, str) and path:
            files_to_remove.append(path)
    primary = telegram_payload.get("image_path", "")
    if isinstance(primary, str) and primary:
        files_to_remove.append(primary)

    removed = 0
    seen: set[str] = set()
    for path in files_to_remove:
        key = os.path.normcase(os.path.realpath(path))
        if key in seen:
            continue
        seen.add(key)
        try:
            if os.path.exists(path):
                os.remove(path)
                removed += 1
        except Exception as exc:
            log(f"telegram local file cleanup hata: {type(exc).__name__}", "WARNING")

    if removed:
        log(f"telegram local media cleanup: {removed} dosya silindi")
