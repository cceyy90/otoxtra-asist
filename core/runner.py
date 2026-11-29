"""
core/runner.py - Sunucuda botun TEK giriş noktası.

Zamanlayıcı (systemd otoxtra.timer, çağıran: sunucu/calistir.sh) her saat başı bunu çalıştırır:
    python -m core.runner

Bu modül şunları yapar:
  - .env ve config/runtime.env dosyalarını yükler
  - Sadece hedef saatlerde çalışır (config/settings.json -> posting.target_hours_tr)
  - Aynı anda iki çalışmayı engeller (kilit dosyası)
  - Çalışma süresini sınırlar (varsayılan 35 dk) ve takılırsa durdurur
  - Hata/zaman aşımında Telegram'a bildirim gönderir
  - Logları logs/otoxtra.log dosyasına da yazar (5 MB'ı geçince döndürür)

Elle çalıştırma (SSH'dan):
    python -m core.runner --simdi                  # saat kontrolünü atla, hemen çalış
    python -m core.runner --simdi --tum-test       # platform yayını yok; Telegram durum bildirimi olabilir
    python -m core.runner --simdi --kayit-yok      # kalıcı durum dosyalarını yazma (yayını kapatmaz)
"""
import argparse
import fcntl
import os
import signal
import sys
import traceback
from pathlib import Path
from typing import List, Optional

_ROOT = Path(__file__).resolve().parent.parent
_LOCK_PATH = _ROOT / "data" / ".calisiyor.lock"
_LOG_PATH = _ROOT / "logs" / "otoxtra.log"
_LOG_MAX_BYTES = 5 * 1024 * 1024
_DEFAULT_TIMEOUT_MINUTES = 35


class BotTimeout(BaseException):
    """Çalışma süre sınırını aştı. (BaseException: botun genel except Exception bloklarına takılmasın)"""


class _Tee:
    """stdout/stderr'i hem ekrana hem log dosyasına yazar."""

    def __init__(self, stream, file_obj):
        self._stream = stream
        self._file = file_obj

    def write(self, data):
        try:
            self._stream.write(data)
        except Exception:
            pass
        try:
            self._file.write(data)
            self._file.flush()
        except Exception:
            pass
        return len(data)

    def flush(self):
        for target in (self._stream, self._file):
            try:
                target.flush()
            except Exception:
                pass

    def isatty(self):
        return False


def _setup_file_logging() -> None:
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        if _LOG_PATH.exists() and _LOG_PATH.stat().st_size > _LOG_MAX_BYTES:
            backup = _LOG_PATH.with_suffix(".log.1")
            if backup.exists():
                backup.unlink()
            _LOG_PATH.rename(backup)
        handle = open(_LOG_PATH, "a", encoding="utf-8")
        sys.stdout = _Tee(sys.__stdout__, handle)
        sys.stderr = _Tee(sys.__stderr__, handle)
    except Exception:
        pass


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="otoXtra bot çalıştırıcı")
    p.add_argument("--simdi", action="store_true", help="Hedef saat kontrolünü atla, hemen çalış")
    p.add_argument("--gorsel-test", action="store_true", help="Görsel test modu (platformlara veya Telegram'a görsel göndermez)")
    p.add_argument("--skor-detay", action="store_true", help="Puan dökümü logunu aç")
    p.add_argument("--gecikme-yok", action="store_true", help="Rastgele beklemeyi kapat")
    p.add_argument("--tum-test", action="store_true", help="Platform yayını yapılmaz; Telegram durum bildirimi gönderilebilir")
    p.add_argument("--sadece-facebook-test", action="store_true", help="Sadece Facebook paylaşımı durur")
    p.add_argument("--sadece-threads-test", action="store_true", help="Sadece Threads paylaşımı durur")
    p.add_argument("--aralik-atla", action="store_true", help="Min paylaşım aralığı kontrolünü atla")
    p.add_argument("--kayit-yok", action="store_true", help="Kalıcı durum dosyalarına yazma (yayını kapatmaz)")
    p.add_argument("--bildir", metavar="METIN", help="Telegram'a kısa bir mesaj gönderip çık (sunucu betikleri kullanır)")
    return p.parse_args(argv)


def apply_flags(args: argparse.Namespace) -> None:
    """Komut satırı seçeneklerini botun okuduğu ortam değişkenlerine çevirir."""
    mapping = {
        "gorsel_test": ("IMAGE_TEST_MODE", "true"),
        "skor_detay": ("DEBUG_SCORE_BREAKDOWN", "true"),
        "gecikme_yok": ("ENABLE_RANDOM_DELAY", "false"),
        "tum_test": ("TUM_PLATFORMLAR_TEST", "true"),
        "sadece_facebook_test": ("SADECE_FACEBOOK_TEST", "true"),
        "sadece_threads_test": ("SADECE_THREADS_TEST", "true"),
        "aralik_atla": ("IGNORE_MIN_POST_INTERVAL", "true"),
        "kayit_yok": ("PERSIST_STATE", "false"),
    }
    for attr, (key, value) in mapping.items():
        if getattr(args, attr, False):
            os.environ[key] = value


def is_target_hour(hour: int, target_hours: List[int]) -> bool:
    return hour in set(target_hours)


def acquire_lock():
    """Runner kilidi: sarmalayıcının fd'sini devral veya doğrudan edin."""
    _LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    persist = os.environ.get("PERSIST_STATE", "true").strip().lower() not in {"false", "0", "no", "off"}
    inherited = os.environ.pop("OTOXTRA_RUNNER_LOCK_FD", "")
    handle = None
    if inherited:
        try:
            fd = int(inherited)
            expected = os.stat(_LOCK_PATH)
            actual = os.fstat(fd)
            if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
                raise ValueError("Kilit dosyası uyuşmuyor")
            handle = os.fdopen(fd, "a+", encoding="utf-8")
        except (ValueError, OSError):
            return None
    if handle is None:
        # Kilit alınmadan dosya kesilmez: başka işlemin bilgisi korunur.
        handle = open(_LOCK_PATH, "a+", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    if persist:
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
    return handle


def send_telegram(text: str) -> bool:
    """Telegram'a mesaj gönderir. Ayar eksikse ya da hata olursa sessizce False döner."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    try:
        import requests
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat_id, "text": text[:3500], "disable_web_page_preview": "true"},
            timeout=15,
        )
        return resp.ok
    except Exception:
        return False


def notify_failure(reason: str) -> None:
    """Çalışma başarısız olursa Telegram'a kısa bildirim gönderir (hata verirse sessiz geçer)."""
    started = os.environ.get("RUN_STARTED_AT_TR", "bilinmiyor")
    send_telegram(
        "Paylaşım yapılmadı.\n\n"
        f"Sebep:\n{reason}\n\n"
        f"Çalışma başlangıcı: {started} TR"
    )


def _on_alarm(_signum, _frame):
    raise BotTimeout("timeout")


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)

    from core.env_loader import load_env
    load_env()
    apply_flags(args)

    if args.bildir:
        return 0 if send_telegram(args.bildir) else 1

    _setup_file_logging()

    from core.logger import log
    from core.helpers import get_turkey_now
    from core.config_loader import load_config

    now = get_turkey_now()
    os.environ["RUN_STARTED_AT_TR"] = now.strftime("%Y-%m-%d %H:%M:%S")

    if not args.simdi:
        settings = load_config("settings")
        target_hours = settings.get("posting", {}).get("target_hours_tr", [])
        if not is_target_hour(now.hour, target_hours):
            log(f"Saat {now.hour:02d}: hedef saatlerde degil, calisma atlandi")
            return 0

    lock = acquire_lock()
    if lock is None:
        log("Onceki calisma hala suruyor, bu calisma atlandi", "WARNING")
        return 0

    try:
        timeout_min = int(os.environ.get("BOT_TIMEOUT_MINUTES", _DEFAULT_TIMEOUT_MINUTES))
    except ValueError:
        timeout_min = _DEFAULT_TIMEOUT_MINUTES
    signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(max(1, timeout_min) * 60)

    try:
        import faulthandler
        faulthandler.dump_traceback_later(900, repeat=True, file=sys.stderr)
    except Exception:
        pass

    try:
        from core.orchestrator import main as bot_main
        bot_main()
        return 0
    except BotTimeout:
        log(f"Calisma {timeout_min} dakikayi asti, durduruldu", "ERROR")
        notify_failure(f"timeout ({timeout_min} dk)")
        return 124
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
        if code != 0:
            notify_failure(f"cikis_kodu_{code}")
        return code
    except Exception as exc:
        log(f"Beklenmeyen hata: {exc}\n{traceback.format_exc()}", "ERROR")
        notify_failure(f"{type(exc).__name__}: {str(exc)[:300]}")
        return 1
    finally:
        signal.alarm(0)
        try:
            lock.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
