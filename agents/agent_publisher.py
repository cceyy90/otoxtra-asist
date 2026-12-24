"""
agents/agent_publisher.py - Yayinci Ajani (v6.6 - Paylasim Kaydina Acilis Cümlesi)

v6.6 UPDATE:
  - Paylasilan her postun ACILIS cümlesi (hook) posted_news kaydina yazilir.
    agent_writer bu kaydi okuyup son 3 acilisi prompta ekler; ayni ezber
    acilis iskeletinin her postta tekrarlanmasi boylece kirilir. Kayit alani
    ek (additive) oldugu icin eski state dosyalari sorunsuz okunur.

v6.5 UPDATE:
  - Story kartları, writer aşamasında ÖZEL üretilen başlık + alt metin ile
    oluşturulur (story_card_title / story_card_subtitle). Metin yoksa eski
    davranışa düşer; başlık her durumda TEK CÜMLEYE indirilir.
"""

import os
import random
import tempfile
import requests
from datetime import datetime, timezone
from typing import Optional

from core.config_loader import load_config
from core.helpers import (
    generate_topic_fingerprint,
    get_posted_news,
    get_today_action_count,
    get_today_post_count,
    get_today_str,
    get_turkey_now,
    increment_weekly_share,
    is_duplicate_article,
    record_shared_variant_cooldown,
    save_last_check_time,
    save_posted_news,
)
from core.logger import log
from core.scoring_policy import active_threshold
from core.state_manager import get_pipeline, get_stage, set_stage
from platforms import facebook as fb_platform
from platforms import telegram as tg_platform
from platforms import threads as threads_platform
from platforms import instagram as ig_platform


def _get_env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    return default


def _safe_int(value, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _is_image_test_mode() -> bool:
    return _get_env_bool("IMAGE_TEST_MODE", False)


def _is_all_test_mode() -> bool:
    return _get_env_bool("TUM_PLATFORMLAR_TEST", False)


def _is_fb_test_mode() -> bool:
    return _get_env_bool("SADECE_FACEBOOK_TEST", False)


def _is_threads_test_mode() -> bool:
    return _get_env_bool("SADECE_THREADS_TEST", False)


def _is_persist_state_enabled() -> bool:
    return _get_env_bool("PERSIST_STATE", True)


def _check_daily_limit(posted_data: dict, max_daily_posts: int) -> bool:
    today_count = get_today_post_count(posted_data)
    if today_count >= max_daily_posts:
        log(f"Gunluk limit doldu: {today_count}/{max_daily_posts}", "WARNING")
        return False
    log(f"Gunluk limit: {today_count}/{max_daily_posts} (devam)")
    return True


def _get_publish_threshold() -> int:
    try:
        today_post_count = get_today_post_count(get_posted_news(), default=None)
    except Exception:
        today_post_count = None
    return active_threshold(today_post_count)


def _score_based_skip_percent(score: int) -> int:
    threshold = _get_publish_threshold()
    if score < threshold:
        return 100
    margin = score - threshold
    if margin < 10:
        return 2
    if margin < 20:
        return 1
    return 0


def _check_skip_probability(score: int = 0) -> tuple[bool, str]:
    effective_percent = _score_based_skip_percent(score)
    if effective_percent >= 100:
        return False, "score_below_threshold"
    if effective_percent <= 0:
        return True, ""
    roll = random.randint(1, 100)
    if roll <= effective_percent:
        return False, "score_based_skip"
    return True, ""


def _extract_hook(post_text: str) -> str:
    """Post metninin açılış satırını (kanca) kısa biçimde döndürür.

    v6.6: Writer, son paylaşımların açılışlarını görüp aynı iskeleti
    tekrarlamamak için bu alanı okur (agents/agent_writer._recent_post_hooks).
    """
    for line in (post_text or "").split("\n"):
        line = line.strip()
        if line:
            return line[:120]
    return ""


def _collect_post_variants(article: dict) -> list[dict]:
    """Ayni haber grubundaki temsilci disi kaynaklari kayit bicimine cevirir.

    Varyant yoksa bos liste doner; cagiran taraf alani yalnizca doluysa ekler.
    """
    variants: list[dict] = []
    seen_urls: set[str] = set()
    raw_variants = article.get("source_variants")
    if not isinstance(raw_variants, list):
        return variants
    for variant in raw_variants:
        if not isinstance(variant, dict):
            continue
        url = str(variant.get("url") or variant.get("link") or "").strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        variants.append({
            "url": url,
            "title": str(variant.get("title") or ""),
            "source": str(variant.get("source") or variant.get("source_name") or ""),
        })
    return variants


def _build_new_post_record(
    article: dict,
    post_id: str,
    image_source: str,
    image_count: int,
    hook: str = "",
) -> dict:
    fingerprint = article.get("topic_fingerprint", "") or generate_topic_fingerprint(article.get("title", ""))
    record = {
        "title": article.get("title", "Baslik yok"),
        "url": article.get("link", ""),
        "topic_fingerprint": fingerprint,
        "source": article.get("source_name", "Bilinmeyen"),
        "score": article.get("score", 0),
        "trend_count": article.get("trend_count", 1),
        "posted_at": get_turkey_now().isoformat(),
        "fb_post_id": post_id,
        "image_source": image_source,
        "image_count": image_count,
        "hook": (hook or "")[:120] if isinstance(hook, str) else "",
    }
    variants = _collect_post_variants(article)
    if variants:
        record["variants"] = variants
    return record


def _record_posted(article: dict, post_id: str, image_source: str, image_count: int, hook: str = "") -> None:
    if not _is_persist_state_enabled():
        return
    try:
        posted_data = get_posted_news()
        today_str = get_today_str()
        posts_list = posted_data.get("posts", [])
        daily_counts = posted_data.get("daily_counts", {})
        posts_list.append(_build_new_post_record(article, post_id, image_source, image_count, hook=hook))
        daily_counts[today_str] = daily_counts.get(today_str, 0) + 1
        posted_data["posts"] = posts_list
        posted_data["daily_counts"] = daily_counts
        increment_weekly_share(posted_data)
        save_last_check_time(posted_data)
        save_posted_news(posted_data)
        log(f"Kayit guncellendi: {article.get('title', '')[:60]} (bugun toplam: {daily_counts[today_str]})")
    except Exception as exc:
        log(f"Kayit guncellenirken hata: {exc}", "WARNING")


def _is_ambiguous_publish_result(value) -> bool:
    """Platformun yayin sonucunu belirsiz olarak isaretleyip ise True doner."""
    marker = getattr(fb_platform, "AMBIGUOUS_PUBLISH", None)
    return marker is not None and value is marker


def _record_ambiguous_publish(
    article: dict,
    image_source: str,
    image_count: int,
    hook: str = "",
) -> bool:
    """Belirsiz Facebook sonucunu yayin gecmisinde ayri bir kayit olarak tutar.

    Görünür yayın oluşmuş olabilir; bu nedenle aynı haberin sonraki
    çalışmada yeniden seçilmesi engellenmelidir. Günlük paylaşım sayacı ve
    haftalık başarı istatistikinde kesin başarılı sayılmaz; kayıt yalnızca
    tekrar kontrolü ve bildirim için kullanılır.

    Döndürür: True -> kayıt yazıldı veya aynı haber için zaten kayıtlı;
    False -> kayıt yazılamadı (haber sonraki çalışmada tekrar seçilebilir).
    Kaydetme devresi kapalıysa (PERSIST_STATE=false) kalıcı bir kayıt
    oluşturulamaz; bu da başarısızlık sayılır ve False döndürülür.
    """
    if not _is_persist_state_enabled():
        log(
            "PERSIST_STATE=false: belirsiz Facebook yayini kaydedilemedi; "
            "ayni haber sonraki calismada tekrar secilebilir.",
            "ERROR",
        )
        return False
    try:
        posted_data = get_posted_news()
        record = _build_new_post_record(article, "", image_source, image_count, hook=hook)
        record["ambiguous"] = True
        record["outcome"] = "ambiguous"
        record["fb_post_id"] = ""

        posts_list = posted_data.get("posts", [])
        if not isinstance(posts_list, list):
            posts_list = []
        fingerprint = record.get("topic_fingerprint", "")
        url = record.get("url", "")
        for existing in posts_list:
            if not isinstance(existing, dict) or not existing.get("ambiguous"):
                continue
            if fingerprint and existing.get("topic_fingerprint") == fingerprint:
                return True
            if url and existing.get("url") and existing.get("url") == url:
                return True
        posts_list.append(record)
        posted_data["posts"] = posts_list
        if not save_posted_news(posted_data):
            log(
                "Belirsiz Facebook yayini kaydedilemedi (posted_news.json); "
                "ayni haber sonraki calismada tekrar secilebilir.",
                "ERROR",
            )
            return False
        log(
            "Belirsiz Facebook yayini kaydedildi: "
            f"{article.get('title', '')[:60]} (ayni haber tekrar gonderilmeyecek)"
        )
        return True
    except Exception as exc:
        log(
            f"Belirsiz yayin kaydedilirken hata (kayit yazilamadi): {exc}",
            "ERROR",
        )
        return False


def _collect_valid_image_paths(image_output: dict) -> list[str]:
    collected: list[str] = []
    seen_keys: set[str] = set()

    def _add_if_valid(path: str) -> None:
        if not isinstance(path, str) or not path:
            return
        if not os.path.exists(path):
            return
        key = os.path.normcase(os.path.realpath(path))
        if key in seen_keys:
            return
        seen_keys.add(key)
        collected.append(path)

    raw_paths = image_output.get("image_paths", [])
    if isinstance(raw_paths, list):
        for item in raw_paths:
            _add_if_valid(item)
    _add_if_valid(image_output.get("image_path", ""))
    return collected


def _prefer_text_only_on_fallback(image_source: str, image_paths: list[str]) -> list[str]:
    if (image_source or "").strip().lower() in {"no_image", "fallback"}:
        return []
    return image_paths


def _try_call_multi_fn(fn, image_paths: list[str], post_text_content: str) -> Optional[str]:
    call_patterns = [
        lambda: fn(image_paths, post_text_content),
        lambda: fn(post_text_content, image_paths),
        lambda: fn(image_paths=image_paths, message=post_text_content),
    ]
    for call in call_patterns:
        try:
            result = call()
            if result:
                return result
        except TypeError:
            continue
        except Exception:
            pass
    return None


def _try_post_multi_photos(image_paths: list[str], post_text_content: str) -> Optional[str]:
    for fn_name in ("post_photos", "post_multi_photo", "post_album"):
        fn = getattr(fb_platform, fn_name, None)
        if callable(fn):
            result = _try_call_multi_fn(fn, image_paths, post_text_content)
            if _is_ambiguous_publish_result(result):
                log(
                    "[PUBLISH] Facebook coklu gorsel sonucu belirsiz; "
                    "tek gorsel/metin yedek akislar denenmiyor.",
                    "WARNING",
                )
                return result
            if result:
                return result
    return None


def _try_post_single_photo(image_path: str, post_text_content: str) -> Optional[str]:
    post_photo_fn = getattr(fb_platform, "post_photo", None)
    if callable(post_photo_fn):
        return post_photo_fn(image_path, post_text_content)
    return None


def _try_post_text_only(post_text_content: str) -> Optional[str]:
    post_text_fn = getattr(fb_platform, "post_text", None)
    if callable(post_text_fn):
        return post_text_fn(post_text_content)
    return None


def _publish_to_facebook(article: dict, post_text_content: str, image_paths: list[str]) -> Optional[str]:
    image_count = len(image_paths)
    if image_count >= 2:
        post_id = _try_post_multi_photos(image_paths, post_text_content)
        if _is_ambiguous_publish_result(post_id):
            return post_id
        if post_id:
            return post_id
    if image_count >= 1:
        post_id = _try_post_single_photo(image_paths[0], post_text_content)
        if _is_ambiguous_publish_result(post_id):
            return post_id
        if post_id:
            return post_id
    return _try_post_text_only(post_text_content)


def _build_health_report() -> str:
    for stage_name in ("fetch", "score", "write", "image"):
        stage_data = get_stage(stage_name)
        if stage_data.get("status") == "error":
            return f"Hata: {stage_name} - {stage_data.get('error', '')}"
    return "Saglikli"


def _run_timing_line() -> str:
    started_tr = os.environ.get("RUN_STARTED_AT_TR", "")
    return f"⏰ Çalışma: {started_tr} TR" if started_tr else "Zaman bilinmiyor"


def _record_shared_variant_cooldowns(article: dict) -> None:
    if not _is_persist_state_enabled():
        return
    try:
        score_output = (get_stage("score").get("output", {}) or {})
        candidates = score_output.get("cooldown_candidates", [])
        if not candidates:
            return
        posted_data = get_posted_news()
        for candidate in candidates:
            if is_duplicate_article(article, candidate):
                record_shared_variant_cooldown(posted_data, article, candidate)
        save_posted_news(posted_data)
    except Exception:
        pass


def _real_post_id(value) -> str:
    post_id = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return "" if post_id.lower() in {"test_mode", "test_mode_skip", "story_success_no_id", "none", "null"} else post_id


def _get_platform_emoji(status_dict: dict) -> str:
    """Platform durumuna göre emoji döndürür."""
    if not status_dict.get("enabled", True):
        return "➖"  # Kapalı
    if status_dict.get("ambiguous", False):
        return "⚠️"  # Sonucu belirsiz
    if status_dict.get("success", False):
        return "✅"  # Başarılı
    if not status_dict.get("attempted", False):
        return "⏳"  # Denenmedi
    return "❌"  # Başarısız


def _send_telegram_notification(
    article: dict,
    action_count: int,
    share_count: int,
    health_report: str,
    image_source: str,
    image_count: int,
    platform_results: dict,
    outcome: str,
    story_status: dict,
    result_saved: bool,
) -> bool:
    title = (article.get("title", "") or "").strip()
    link = (article.get("link", "") or "").strip()
    score = article.get("score", 0)

    fb_feed_emoji = _get_platform_emoji(platform_results["facebook"])
    threads_emoji = _get_platform_emoji(platform_results["threads"])
    ig_story_emoji = _get_platform_emoji(story_status.get("instagram", {}))
    fb_story_emoji = _get_platform_emoji(story_status.get("facebook", {}))

    heading = {
        "success": "🚀 Paylaşım yapıldı!",
        "partial_success": "⚠️ Kısmi yayın başarısı.",
        "ambiguous": "⚠️ Sonucu belirsiz: yayın oluşmuş olabilir.",
        "failed": "❌ Doğrulanmış yayın yok.",
        "test": "🧪 Test tamamlandı: gerçek yayın yapılmadı.",
    }[outcome] + "\n\n"
    fb_story_ambiguous = bool(story_status.get("facebook", {}).get("ambiguous"))
    if platform_results.get("facebook", {}).get("ambiguous") or fb_story_ambiguous:
        heading += (
            "⚠️ Facebook yayın sonucu belirsiz: istek işlenmiş olabilir; "
            "ayni haber tekrar gönderilmeyecek.\n\n"
        )
    if (
        platform_results.get("facebook", {}).get("error") == "ambiguous_result_unrecorded"
        or story_status.get("facebook", {}).get("error") == "ambiguous_result_unrecorded"
    ):
        heading += (
            "⚠️ Belirsiz sonucun yeniden gönderim engeli olan kaydı "
            "yazılamadı; haber sonraki çalışmada tekrar seçilebilir.\n\n"
        )
    if not result_saved:
        heading += "⚠️ Yayın sonucu pipeline.json dosyasına kaydedilemedi.\n"
        heading += "\n"
    for platform, result in platform_results.items():
        if result["id"]:
            heading += f"{platform}: {result['id']}\n"
    message = (
        heading +
        f"📘 Facebook: {fb_feed_emoji}    "
        f"🧵 Threads: {threads_emoji}\n"
        f"📸 Inst. Story: {ig_story_emoji}    "
        f"📘 FB Story: {fb_story_emoji}\n"
        "--------------------------------\n"
        f"📌 Günün {share_count}. paylaşımı (Tetiklenme: {action_count})\n"
        f"📰 Başlık: {title or 'Bilinmiyor'}\n"
        f"🎯 Skor: {score} | 🖼️ Görsel: {image_source} ({image_count})\n"
        f"🩺 Sağlık: {health_report}\n"
        f"🔗 Link: {link or '-'}\n"
        f"{_run_timing_line()}"
    )
    return tg_platform.send_message(message)


def _send_test_image_to_telegram(image_path: str, article_title: str) -> bool:
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id or not image_path or not os.path.exists(image_path):
        return False
    url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
    caption = f"GORSEL TEST MODU\n\nBaslik: {article_title}"
    try:
        with open(image_path, "rb") as photo:
            resp = requests.post(
                url,
                files={"photo": photo},
                data={"chat_id": chat_id, "caption": caption},
                timeout=30,
            )
            return resp.status_code == 200
    except Exception:
        return False


def _build_story_card(
    post_text_content: str,
    base_image_path: str,
    story_title: str = "",
    story_subtitle: str = "",
) -> str | None:
    """Story kartı üretir.

    v6.5: Writer aşamasında ÖZEL üretilmiş story başlığı/alt metni varsa
    kartta onlar kullanılır; yoksa eski davranış (post metninin ilk satırı
    başlık olur, başlık tek cümleye indirilir).
    """
    if not base_image_path or not os.path.exists(base_image_path):
        return None

    try:
        from core.image_generator import create_social_card

        card_path = tempfile.NamedTemporaryFile(suffix="_story_card.png", delete=False).name
        create_social_card(
            post_text_content,
            base_image_path,
            card_path,
            title_override=story_title or None,
            body_override=story_subtitle or None,
        )

        if not os.path.exists(card_path):
            return None
        return card_path
    except Exception as exc:
        log(f"Story card olusturma hatasi: {exc}", "ERROR")
        return None


def _parse_pipeline_time(value: object) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _publisher_preflight(pipeline: object) -> tuple[bool, str, dict, dict]:
    """Validate the active score->write->image chain before any publish branch."""
    if not isinstance(pipeline, dict):
        return False, "publisher_preflight_error:missing_pipeline", {}, {}
    run_id = pipeline.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip() or pipeline.get("status") != "running":
        return False, "publisher_preflight_error:inactive_pipeline", {}, {}

    stages = pipeline.get("stages")
    if not isinstance(stages, dict):
        return False, "publisher_preflight_error:missing_stages", {}, {}
    for name in ("fetch", "score", "write", "image"):
        stage = stages.get(name)
        if not isinstance(stage, dict) or stage.get("status") != "done":
            return False, f"publisher_preflight_error:{name}_not_done", {}, {}
    publish_stage = stages.get("publish")
    if not isinstance(publish_stage, dict) or publish_stage.get("status") != "waiting":
        return False, "publisher_preflight_error:publish_not_waiting", {}, {}

    timeout_minutes = max(1, _safe_int(os.environ.get("BOT_TIMEOUT_MINUTES", 35), 35))
    now = get_turkey_now().astimezone(timezone.utc)
    started_at = _parse_pipeline_time(pipeline.get("started_at"))
    if started_at is None:
        return False, "publisher_preflight_error:invalid_pipeline_timestamp", {}, {}
    age_seconds = (now - started_at).total_seconds()
    if age_seconds < 0 or age_seconds > timeout_minutes * 60:
        return False, "publisher_preflight_error:stale_pipeline", {}, {}

    # A recent pipeline start alone is insufficient if a required completed
    # stage was restored from an older run. Every completed stage must have a
    # fresh timestamp within this run's time window.
    for name in ("fetch", "score", "write", "image"):
        parsed_time = _parse_pipeline_time(stages[name].get("updated_at"))
        if parsed_time is None:
            return False, f"publisher_preflight_error:{name}_timestamp_missing", {}, {}
        stage_age = (now - parsed_time).total_seconds()
        if (
            stage_age < 0
            or stage_age > timeout_minutes * 60
            or parsed_time < started_at
        ):
            return False, f"publisher_preflight_error:{name}_stale", {}, {}

    score_output = stages["score"].get("output")
    image_output = stages["image"].get("output")
    if not isinstance(score_output, dict) or score_output.get("skipped") is True:
        return False, "publisher_preflight_error:missing_score_output", {}, {}
    if not isinstance(image_output, dict):
        return False, "publisher_preflight_error:missing_image_output", {}, {}
    scored_article = score_output.get("selected_article")
    image_article = image_output.get("article")
    if not isinstance(scored_article, dict) or not isinstance(image_article, dict):
        return False, "publisher_preflight_error:missing_selected_article", {}, {}

    score = scored_article.get("score")
    if (
        scored_article.get("score_valid") is not True
        or type(score) is not int
        or not 0 <= score <= 100
    ):
        return False, "publisher_preflight_error:scorer_score_not_verified", {}, {}

    request_id = scored_article.get("gate_request_id")
    if (
        scored_article.get("gate_passed") is not True
        or not isinstance(request_id, str)
        or not request_id.strip()
    ):
        return False, "publisher_preflight_error:scorer_gate_not_verified", {}, {}
    if scored_article.get("gate_decision") != "eligible":
        return False, "publisher_preflight_error:scorer_gate_decision_not_eligible", {}, {}

    # Writer makalesi, scorer'ın seçtiği makaleyle aynı olmalı; aksi halde
    # farklı haberler aynı yayın işleminde birleşmiş olur.
    writer_output = stages["write"].get("output")
    writer_article = writer_output.get("article") if isinstance(writer_output, dict) else None
    if not isinstance(writer_article, dict):
        return False, "publisher_preflight_error:missing_writer_article", {}, {}

    for label, candidate in (("writer", writer_article), ("image", image_article)):
        if candidate.get("gate_passed") is not True or candidate.get("gate_request_id") != request_id:
            return False, f"publisher_preflight_error:{label}_gate_mismatch", {}, {}
        if candidate.get("gate_decision") != "eligible":
            return False, f"publisher_preflight_error:{label}_gate_decision_mismatch", {}, {}
        if (
            candidate.get("score_valid") is not True
            or type(candidate.get("score")) is not int
            or candidate.get("score") != score
        ):
            return False, f"publisher_preflight_error:{label}_score_mismatch", {}, {}
        for key in ("link", "title"):
            scored_value = scored_article.get(key)
            candidate_value = candidate.get(key)
            if (
                not isinstance(scored_value, str) or not scored_value.strip()
                or not isinstance(candidate_value, str) or not candidate_value.strip()
                or candidate_value != scored_value
            ):
                return False, f"publisher_preflight_error:{label}_{key}_mismatch", {}, {}
    return True, "", image_output, image_article


def _reject_publish_preflight(reason: str) -> bool:
    log(reason, "ERROR")
    set_stage("publish", "error", error=reason)
    return False


def run() -> bool:
    log("-" * 55)
    log("agent_publisher basliyor")
    log("-" * 55)

    try:
        pipeline = get_pipeline()
    except Exception as exc:
        return _reject_publish_preflight(
            f"publisher_preflight_error:pipeline_read_failed:{type(exc).__name__}"
        )
    preflight_ok, preflight_error, image_output, article = _publisher_preflight(pipeline)
    if not preflight_ok:
        return _reject_publish_preflight(preflight_error)

    post_text_content = image_output.get("post_text", "")
    # v6.5: Story card için özel üretilmiş başlık/alt metin (varsa).
    story_title = (image_output.get("story_card_title", "") or "").strip()
    story_subtitle = (image_output.get("story_card_subtitle", "") or "").strip()
    image_source = image_output.get("image_source", "unknown")
    image_paths = _collect_valid_image_paths(image_output)
    image_paths = _prefer_text_only_on_fallback(image_source, image_paths)

    if not article or not post_text_content:
        set_stage("publish", "error", error="Haber veya post metni yok")
        return False

    if _is_image_test_mode():
        log("GORSEL TEST MODU AKTIF: Paylasim yapilmayacak.", "INFO")
        # Telegram yalnizca operasyonel bildirimler icindir; test gorseli gonderilmez.
        set_stage("publish", "done", output={"success": False, "outcome": "test", "skipped": True, "skip_reason": "image_test_mode"})
        return True

    manual_priority = bool(article.get("manual_priority", False))
    set_stage("publish", "running")

    final_image_source = image_source
    final_image_count = len(image_paths)

    story_status = {
        "instagram": {"enabled": True, "attempted": False, "success": False, "id": "", "error": ""},
        "facebook": {"enabled": True, "attempted": False, "success": False, "id": "", "error": ""},
    }

    story_card_path = None

    try:
        settings = load_config("settings")
        posting_settings = settings.get("posting", {})
        max_daily_posts = _safe_int(posting_settings.get("max_daily_posts", 9), 9)

        all_test_mode = _is_all_test_mode()
        fb_test_mode = _is_fb_test_mode()
        threads_test_mode = _is_threads_test_mode()

        posted_data = get_posted_news()
        if not manual_priority and not all_test_mode:
            if not _check_daily_limit(posted_data, max_daily_posts):
                set_stage("publish", "error", error="Gunluk limit doldu")
                return False

        if not all_test_mode and not fb_test_mode and (not manual_priority):
            skip_allowed, _ = _check_skip_probability(_safe_int(article.get("score", 0), 0))
            if not skip_allowed:
                set_stage("publish", "done", output={"skipped": True, "skip_reason": "score_based"})
                return True

        fb_result = {"enabled": True, "attempted": False, "success": False, "id": "", "error": ""}
        threads_cfg = settings.get("threads", {}) if isinstance(settings, dict) else {}
        threads_result = dict(fb_result, enabled=bool(threads_cfg.get("enabled", False)))
        if not all_test_mode and not fb_test_mode:
            fb_result["attempted"] = True
            try:
                publish_result = _publish_to_facebook(article, post_text_content, image_paths)
                if _is_ambiguous_publish_result(publish_result):
                    # Istek sunucu tarafinda islenebilir; ayni icerik icin
                    # tek gorsel/metin yedegi veya tekrar deneme yapilmaz.
                    fb_result["ambiguous"] = True
                    fb_result["error"] = "ambiguous_result"
                    log(
                        "[PUBLISH] Facebook sonucu belirsiz: yayin olusmus olabilir; "
                        "ayni haber tekrar gidenmeyecek.",
                        "WARNING",
                    )
                    if not _record_ambiguous_publish(
                        article,
                        final_image_source,
                        final_image_count,
                        hook=_extract_hook(post_text_content),
                    ):
                        # Kayit yazilamadiysa haber sonraki calismada tekrar
                        # secilebilir; bu bir sessizce basarili kabul degil.
                        fb_result["error"] = "ambiguous_result_unrecorded"
                        log(
                            "[PUBLISH] Belirsiz sonucun tekrar gonderim engeli "
                            "olan kaydi yazilamadi; haber sonraki calismada "
                            "yeniden secilebilir.",
                            "ERROR",
                        )
                else:
                    fb_result["id"] = _real_post_id(publish_result)
            except Exception as exc:
                fb_result["error"] = f"exception:{exc}"
            if fb_result["id"]:
                fb_result["success"] = True
                log("[PUBLISH] Facebook ana gonderisi yayinlandi")
                final_image_source = article.get("image_source", image_source)
                final_image_count = len(image_paths)
                _record_posted(article, fb_result["id"], final_image_source, final_image_count, hook=_extract_hook(post_text_content))
                _record_shared_variant_cooldowns(article)
            elif not fb_result.get("ambiguous"):
                fb_result["error"] = fb_result["error"] or "publish_failed"
                log("[PUBLISH] Facebook paylasimi basarisiz!", "ERROR")

        try:
            if threads_result["enabled"] and not all_test_mode and not threads_test_mode:
                threads_result["attempted"] = True
                mode = threads_cfg.get("mode", "text_only")
                if image_paths and mode == "text_image_carousel" and len(image_paths) >= 2:
                    threads_post_id = threads_platform.post_carousel(post_text_content, image_paths, article=article)
                elif image_paths and mode in ("text_and_image", "text_image_carousel"):
                    threads_post_id = threads_platform.post_with_image(post_text_content, image_paths[0], article=article)
                else:
                    threads_post_id = threads_platform.post_text(post_text_content)

                threads_result["id"] = _real_post_id(threads_post_id)
                threads_result["success"] = bool(threads_result["id"])
                if not threads_result["success"]:
                    threads_result["error"] = "publish_failed"
        except Exception as exc:
            threads_result["error"] = f"exception:{exc}"
            log(f"Threads paylasimi hata: {exc}", "WARNING")

        if image_paths and os.path.exists(image_paths[0]):
            log("Story card: olusturma basliyor...")
            if story_title:
                log(f"Story card OZEL metin: başlık='{story_title[:50]}'")
            try:
                story_card_path = _build_story_card(
                    post_text_content,
                    image_paths[0],
                    story_title=story_title,
                    story_subtitle=story_subtitle,
                )
            except Exception as exc:
                log(f"Story card olusturulamadi: {exc}", "ERROR")
            if story_card_path:
                log(f"Story card hazir: {story_card_path}")
            else:
                log("Story card olusturulamadi.", "ERROR")

        try:
            ig_cfg = settings.get("instagram", {}) if isinstance(settings, dict) else {}
            ig_enabled = bool(ig_cfg.get("enabled", False))
            story_status["instagram"]["enabled"] = ig_enabled

            if ig_enabled and not all_test_mode and not _is_image_test_mode():
                ig_user_id = os.environ.get("IG_USER_ID", "").strip()
                ig_token = os.environ.get("IG_ACCESS_TOKEN", "").strip()

                story_status["instagram"]["attempted"] = True

                if not ig_user_id or not ig_token:
                    story_status["instagram"]["error"] = "credentials_missing"
                    log("IG Story: IG_USER_ID veya IG_ACCESS_TOKEN eksik.", "WARNING")
                elif story_card_path and os.path.exists(story_card_path):
                    ig_story_id = _real_post_id(ig_platform.post_story(story_card_path))
                    if ig_story_id:
                        story_status["instagram"]["success"] = True
                        story_status["instagram"]["id"] = str(ig_story_id)
                        log(f"IG Story paylasim basarili: {ig_story_id}")
                    else:
                        story_status["instagram"]["error"] = "publish_failed"
                        log("IG Story: Paylasim basarisiz (post_story None).", "ERROR")
                else:
                    story_status["instagram"]["error"] = "story_card_missing"
                    log("IG Story: Story card yok.", "WARNING")
            elif not ig_enabled:
                log("IG Story: Instagram config'de enabled=false.")
        except Exception as exc:
            story_status["instagram"]["attempted"] = True
            story_status["instagram"]["error"] = f"exception:{exc}"
            log(f"IG Story beklenmeyen hata: {exc}", "WARNING")

        try:
            fb_cfg = settings.get("facebook", {}) if isinstance(settings, dict) else {}
            fb_story_enabled = bool(fb_cfg.get("enabled", True))
            story_status["facebook"]["enabled"] = fb_story_enabled

            if fb_story_enabled and not all_test_mode and not fb_test_mode:
                fb_page_id = os.environ.get("FB_PAGE_ID", "").strip()
                fb_token = os.environ.get("FB_ACCESS_TOKEN", "").strip()

                story_status["facebook"]["attempted"] = True

                if not fb_page_id or not fb_token:
                    story_status["facebook"]["error"] = "credentials_missing"
                    log("FB Story: FB_PAGE_ID veya FB_ACCESS_TOKEN eksik.", "WARNING")
                elif story_card_path and os.path.exists(story_card_path):
                    fb_story_response = fb_platform.post_story(story_card_path)
                    if _is_ambiguous_publish_result(fb_story_response):
                        # Story yayin istegi sunucu tarafinda islenebilir; ayni
                        # icerik icin tekrar denenmez ve haber bir kez daha
                        # secilmemek icin kaydedilir.
                        story_status["facebook"]["ambiguous"] = True
                        story_status["facebook"]["error"] = "ambiguous_result"
                        log(
                            "FB Story: sonuc belirsiz; yayin olusmus olabilir; "
                            "ayni haber tekrar gidenmeyecek.",
                            "WARNING",
                        )
                        if not _record_ambiguous_publish(
                            article,
                            final_image_source,
                            final_image_count,
                            hook=_extract_hook(post_text_content),
                        ):
                            story_status["facebook"]["error"] = "ambiguous_result_unrecorded"
                            log(
                                "FB Story: belirsiz sonucun kaydi yazilamadi; haber "
                                "sonraki calismada tekrar secilebilir.",
                                "ERROR",
                            )
                    else:
                        fb_story_id = _real_post_id(fb_story_response)
                        if fb_story_id:
                            story_status["facebook"]["success"] = True
                            story_status["facebook"]["id"] = str(fb_story_id)
                            log(f"FB Story paylasim basarili: {fb_story_id}")
                        else:
                            story_status["facebook"]["error"] = (
                                "success_without_id" if fb_story_response == "story_success_no_id" else "publish_failed"
                            )
                            log("FB Story: Paylasim basarisiz (post_story None).", "ERROR")
                else:
                    story_status["facebook"]["error"] = "story_card_missing"
                    log("FB Story: Story card yok.", "WARNING")
            elif not fb_story_enabled:
                log("FB Story: Facebook config'de enabled=false.")
        except Exception as exc:
            story_status["facebook"]["attempted"] = True
            story_status["facebook"]["error"] = f"exception:{exc}"
            log(f"FB Story beklenmeyen hata: {exc}", "WARNING")

        platform_results = {
            "facebook": fb_result,
            "threads": threads_result,
            "facebook_story": story_status["facebook"],
            "instagram_story": story_status["instagram"],
        }
        attempted = [result for result in platform_results.values() if result["attempted"]]
        success = any(result["success"] for result in attempted)
        partial = success and not all(result["success"] for result in attempted)
        story_ambiguous = bool(story_status["facebook"].get("ambiguous"))
        if success:
            outcome = "partial_success" if partial else "success"
        elif fb_result.get("ambiguous") or story_ambiguous:
            outcome = "ambiguous"
        else:
            outcome = "failed" if attempted else "test"
        ambiguous_record_failed = (
            fb_result.get("error") == "ambiguous_result_unrecorded"
            or story_status["facebook"].get("error") == "ambiguous_result_unrecorded"
        )
        output = {
            "success": success,
            "outcome": outcome,
            "partial_success": partial,
            "ambiguous": bool(fb_result.get("ambiguous") or story_ambiguous),
            "ambiguous_record_failed": ambiguous_record_failed,
            "post_id": fb_result["id"] or None,
            "story_status": story_status,
            "platform_results": platform_results,
        }
        if outcome == "test":
            output.update(skipped=True, skip_reason="publish_test_mode")
        failed = outcome == "failed"
        result_saved = set_stage(
            "publish", "error" if failed else "done", output=output,
            error="Denenen platformlarda gercek yayin ID'si alinamadi" if failed else None,
        )
        if not result_saved:
            publication_ids = {platform: result["id"] for platform, result in platform_results.items() if result["id"]}
            log(f"Yayın sonucu pipeline.json dosyasına kaydedilemedi: outcome={outcome}, yayın ID’leri={publication_ids}", "ERROR")
        elif partial:
            log("Kısmi yayın başarısı; platform sonuçlarını kontrol edin", "WARNING")
        elif success:
            log("Paylaşım yapıldı")

        # A notification failure must not overwrite confirmed publication IDs.
        try:
            fresh_data = get_posted_news()
            _send_telegram_notification(
                article=article,
                action_count=get_today_action_count(fresh_data),
                share_count=get_today_post_count(fresh_data),
                health_report=_build_health_report(),
                image_source=final_image_source,
                image_count=final_image_count,
                story_status=story_status,
                platform_results=platform_results,
                outcome=outcome,
                result_saved=result_saved,
            )
        except Exception as exc:
            log(f"Yayin bildirimi gonderilemedi: {exc}", "WARNING")
        return not failed

    except Exception as exc:
        log(f"agent_publisher kritik hata: {exc}", "ERROR")
        import traceback
        log(f"Traceback: {traceback.format_exc()}", "ERROR")
        set_stage("publish", "error", error=str(exc))
        return False

    finally:
        if story_card_path and os.path.exists(story_card_path):
            try:
                os.unlink(story_card_path)
            except Exception:
                pass
