"""core/kontrol.py - Salt okunur saglik denetimi (OTX-101).

Dort seviye AYRI satirlar ve AYRI etiketlerle raporlanir. Bir seviyenin
basarisi sonrakinin basarisi sayilmaz:

  S1  Yerel saglik            (varsayilan acik)
  S2  Ag erisilebilirligi     (--ag)
  S3  Kimlik ve yetki         (--kimlik)
  S4  Yayin kaniti            (varsayilan acik, YALNIZCA kayitlardan)

Etiketler: OK, UYARI, HATA, ATLANDI, BILINMIYOR.
Cikis kodu: 0 (temiz) / 1 (uyari veya bilinmiyor) / 2 (hata).

DOKUNULMAZ (kart geregi):
  - Dosya YAZMAZ; yalnizca stdout'a yazar.
  - Servis baslatmaz/durdurmaz.
  - Mesaj veya yayin GONDERMEZ (S3 yalnizca salt okunur cagrilar).
  - Hicbir gizli deger (token, sifre, anahtar) ciktiya yazilmaz; yalnizca
    anahtar ADI ve DOLU/BOS durumu.

Yollar bu asamada mevcut duzenden okunur; `core.paths` gecisi OTX-209'dadir.
"""
from __future__ import annotations

import argparse
import os
import shutil
import socket
import ssl
import stat
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

# ── Etiketler ve cikis kodlari ────────────────────────────────────────────────
OK = "OK"
UYARI = "UYARI"
HATA = "HATA"
ATLANDI = "ATLANDI"
BILINMIYOR = "BILINMIYOR"

CIKIS_OK = 0
CIKIS_UYARI = 1
CIKIS_HATA = 2

S1, S2, S3, S4 = "S1", "S2", "S3", "S4"

TR_TZ = timezone(timedelta(hours=3))
MIN_PYTHON = (3, 10)

# .env icinde ZORUNLU anahtarlar (.env.ornek ile ayni). Deger asla yazilmaz.
GEREKLI_ANAHTARLAR = [
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "HF_API_KEY",
    "FB_PAGE_ID",
    "FB_ACCESS_TOKEN",
    "THREADS_USER_ID",
    "THREADS_ACCESS_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "YEDEK_SIFRESI",
]

GEREKLI_PAKETLER = [
    "feedparser",
    "requests",
    "bs4",
    "PIL",
    "dateutil",
    "google.genai",
    "groq",
    "huggingface_hub",
    "ddgs",
]

GEREKLI_DIZINLER = ["data", "logs", "queue", "backups", "config"]

# S2: yalnizca erisilebilirlik. Anahtar gerekmez.
AG_HEDEFLERI = [
    ("telegram", "api.telegram.org", 443),
    ("facebook_graph", "graph.facebook.com", 443),
    ("threads", "graph.threads.net", 443),
    ("gemini", "generativelanguage.googleapis.com", 443),
    ("groq", "api.groq.com", 443),
    ("openrouter", "openrouter.ai", 443),
]

DISK_UYARI_BAYT = 1024 ** 3          # 1 GB altinda uyari
DISK_HATA_BAYT = 200 * 1024 ** 2     # 200 MB altinda hata
YEDEK_UYARI_SAAT = 36                # son yedek 36 saatten eski ise uyari
TELEGRAM_MEDYA_UYARI_BAYT = 500 * 1024 ** 2

_IZINLI_ENV_MODLARI = {0o600, 0o640}

# Testlerin yamalayacagi sinir noktalari.
_CRON_YOLU = Path("/etc/cron.d/otoxtra")
_TIMER_YOLU = Path("/etc/systemd/system/otoxtra.timer")


@dataclass
class Satir:
    """Tek denetim satiri. `seviye` S1..S4, `etiket` OK/UYARI/... """

    seviye: str
    ad: str
    etiket: str
    mesaj: str

    def bicim(self) -> str:
        return f"[{self.etiket:<11}] {self.seviye} {self.ad}: {self.mesaj}"


# ── Yardimcilar ───────────────────────────────────────────────────────────────

def _simdi() -> datetime:
    return datetime.now(TR_TZ)


def _eposta_boyut(yol: Path) -> int:
    """Dizin boyutu (erişilemeyen dosyalar atlanir)."""
    toplam = 0
    try:
        for kok, _dizinler, dosyalar in os.walk(yol):
            for ad in dosyalar:
                try:
                    toplam += (Path(kok) / ad).stat().st_size
                except OSError:
                    continue
    except OSError:
        return 0
    return toplam


def _bayt_yazi(deger: int) -> str:
    for birim, carpan in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if deger >= carpan:
            return f"{deger / carpan:.1f} {birim}"
    return f"{deger} B"


def _env_oku(yol: Path) -> dict:
    """.env dosyasini os.environ'a DOKUNMADAN okur. Degerler yalnizca bellekte."""
    sonuc: dict = {}
    if not yol.is_file():
        return sonuc
    try:
        icerik = yol.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return sonuc
    for satir in icerik.splitlines():
        satir = satir.strip()
        if not satir or satir.startswith("#"):
            continue
        if satir.startswith("export "):
            satir = satir[len("export "):].strip()
        if "=" not in satir:
            continue
        anahtar, deger = satir.split("=", 1)
        anahtar = anahtar.strip()
        deger = deger.split(" #", 1)[0].strip().strip('"').strip("'")
        if anahtar:
            sonuc[anahtar] = deger
    return sonuc


def _git_bilgi(kok: Path) -> tuple:
    """(sha, kirli_mi) dondurur. Git yoksa (None, None)."""
    git_dir = kok / ".git"
    if not git_dir.exists():
        return None, None

    def _calistir(*args: str) -> Optional[str]:
        try:
            sonuc = subprocess.run(
                ["git", *args],
                cwd=str(kok),
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if sonuc.returncode != 0:
            return None
        return sonuc.stdout.strip()

    sha = _calistir("rev-parse", "--short", "HEAD")
    durum = _calistir("status", "--porcelain")
    kirli = None if durum is None else bool(durum)
    return sha, kirli


def _kilit_durumu(kok: Path) -> tuple:
    """(durum_metni, etiket). Dosya YOKSA olusturulmaz.

    Kilit alinabiliyorsa calisan is yok demektir; alinamiyorsa bir calisma
    (veya yedek) su anda kilitli. Yalnizca okuma amacli, non-blocking deneme.
    """
    yol = kok / "data" / ".calisiyor.lock"
    if not yol.exists():
        return "kilit dosyasi yok (calisma baslamamis)", BILINMIYOR
    try:
        import fcntl

        with open(yol, "r", encoding="utf-8", errors="replace") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
                return "kilit serbest (calisan is yok)", OK
            except OSError:
                return "kilit TUTULUYOR (calisma veya yedek suruyor)", UYARI
    except OSError as exc:
        return f"kilit okunamadi: {type(exc).__name__}", UYARI


def _tls_erisim(host: str, port: int, timeout: float = 6.0) -> tuple:
    """DNS + TCP + TLS el sikismasi. Yalnizca erisilebilirlik; veri gonderilmez."""
    try:
        adresler = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        return False, f"DNS cozulemedi ({exc.errno})"
    except OSError as exc:
        return False, f"DNS hatasi ({type(exc).__name__})"
    if not adresler:
        return False, "DNS sonucu bos"

    aile, tip, proto, _kanonik, adres = adresler[0]
    try:
        ham = socket.socket(aile, tip, proto)
        ham.settimeout(timeout)
    except OSError as exc:
        return False, f"socket olusturulamadi ({type(exc).__name__})"

    try:
        ham.connect(adres)
    except OSError as exc:
        ham.close()
        return False, f"TCP baglanamadi ({type(exc).__name__})"

    try:
        baglam = ssl.create_default_context()
        with baglam.wrap_socket(ham, server_hostname=host) as tls:
            if not tls.getpeercert():
                return False, "TLS sertifikasi alinamadi"
            return True, f"TCP+TLS OK ({tls.version()})"
    except ssl.SSLError as exc:
        return False, f"TLS hatasi ({exc.reason or type(exc).__name__})"
    except OSError as exc:
        return False, f"TLS baglantisi koptu ({type(exc).__name__})"
    finally:
        try:
            ham.close()
        except OSError:
            pass


def _telegram_getme() -> tuple:
    """Salt okunur getMe. Mesaj GONDERMEZ, token YAZMAZ."""
    token = (os.environ.get("TELEGRAM_BOT_TOKEN", "") or "").strip()
    if not token:
        return None, "TELEGRAM_BOT_TOKEN bos (.env yuklenmemis olabilir)"
    try:
        import requests
    except Exception:
        return None, "requests paketi yok"

    url = f"https://api.telegram.org/bot{token}/getMe"
    try:
        yanit = requests.get(url, timeout=15)
    except Exception as exc:
        # Istisna metni URL (ve dolayisiyla token) icerebilir; asla yazilmaz.
        return None, f"getMe cagrisi basarisiz ({type(exc).__name__})"
    try:
        veri = yanit.json()
    except Exception:
        return None, f"getMe yaniti JSON degil (HTTP {yanit.status_code})"

    if yanit.status_code == 200 and isinstance(veri, dict) and veri.get("ok"):
        kullanici = (veri.get("result") or {}).get("username", "")
        return True, f"getMe OK (bot=@{kullanici})" if kullanici else "getMe OK"
    return False, f"getMe basarisiz (HTTP {yanit.status_code}, ok=false)"


# ── S1: Yerel saglik ──────────────────────────────────────────────────────────

def seviye1_yerel(kok: Path, env: Optional[dict] = None) -> List[Satir]:
    satirlar: List[Satir] = []

    # Python surumu
    if sys.version_info >= MIN_PYTHON:
        satirlar.append(Satir(S1, "python", OK, f"{sys.version.split()[0]} (>= 3.10)"))
    else:
        satirlar.append(
            Satir(S1, "python", HATA, f"{sys.version.split()[0]} < 3.10 (gerekli)")
        )

    # Paket ice aktarma
    eksik = []
    for paket in GEREKLI_PAKETLER:
        try:
            __import__(paket)
        except Exception:
            eksik.append(paket)
    if eksik:
        satirlar.append(Satir(S1, "paketler", HATA, f"ice aktarilamayan: {', '.join(eksik)}"))
    else:
        satirlar.append(Satir(S1, "paketler", OK, f"{len(GEREKLI_PAKETLER)} paket ice aktarildi"))

    # Dizinler
    eksik_dizin = [ad for ad in GEREKLI_DIZINLER if not (kok / ad).is_dir()]
    if eksik_dizin:
        satirlar.append(Satir(S1, "dizinler", HATA, f"eksik: {', '.join(eksik_dizin)}"))
    else:
        satirlar.append(Satir(S1, "dizinler", OK, ", ".join(GEREKLI_DIZINLER)))

    # .env izinleri ve zorunlu anahtarlar
    env_yolu = kok / ".env"
    if not env_yolu.is_file():
        satirlar.append(Satir(S1, "env_dosyasi", HATA, ".env bulunamadi"))
    else:
        mod = stat.S_IMODE(env_yolu.stat().st_mode)
        if mod in _IZINLI_ENV_MODLARI:
            satirlar.append(Satir(S1, "env_izinleri", OK, f"{oct(mod)}"))
        else:
            satirlar.append(
                Satir(S1, "env_izinleri", HATA, f"{oct(mod)} (600 veya 640 olmali)")
            )

    degerler = _env_oku(env_yolu) if env is None else dict(env)
    bos = [ad for ad in GEREKLI_ANAHTARLAR if not (degerler.get(ad) or "").strip()]
    if not env_yolu.is_file() and env is None:
        satirlar.append(Satir(S1, "env_anahtarlari", ATLANDI, ".env yok, anahtarlar okunamadi"))
    elif bos:
        satirlar.append(Satir(S1, "env_anahtarlari", HATA, f"bos: {', '.join(bos)}"))
    else:
        satirlar.append(
            Satir(S1, "env_anahtarlari", OK, f"{len(GEREKLI_ANAHTARLAR)} anahtar dolu (deger yazilmaz)")
        )

    # Zamanlayici: cron veya timer; ikisi birden aktifse UYARI
    cron_var = _CRON_YOLU.exists()
    timer_var = _TIMER_YOLU.exists()
    if cron_var and timer_var:
        satirlar.append(
            Satir(S1, "zamanlayici", UYARI, "cron ve systemd timer IKISI DE kurulu (cift calisma riski)")
        )
    elif cron_var:
        satirlar.append(Satir(S1, "zamanlayici", OK, "cron (/etc/cron.d/otoxtra)"))
    elif timer_var:
        satirlar.append(Satir(S1, "zamanlayici", OK, "systemd timer (otoxtra.timer)"))
    else:
        satirlar.append(Satir(S1, "zamanlayici", UYARI, "ne cron ne systemd timer bulundu"))

    # Disk
    try:
        kullanim = shutil.disk_usage(str(kok))
        bos_yer = kullanim.free
        if bos_yer < DISK_HATA_BAYT:
            satirlar.append(Satir(S1, "disk", HATA, f"bos yer {_bayt_yazi(bos_yer)} (< 200 MB)"))
        elif bos_yer < DISK_UYARI_BAYT:
            satirlar.append(Satir(S1, "disk", UYARI, f"bos yer {_bayt_yazi(bos_yer)} (< 1 GB)"))
        else:
            satirlar.append(Satir(S1, "disk", OK, f"bos yer {_bayt_yazi(bos_yer)}"))
    except OSError as exc:
        satirlar.append(Satir(S1, "disk", BILINMIYOR, f"okunamadi ({type(exc).__name__})"))

    # Saat dilimi
    ofset = _simdi().utcoffset()
    if ofset == timedelta(hours=3):
        satirlar.append(Satir(S1, "saat_dilimi", OK, "TR (UTC+3)"))
    else:
        satirlar.append(
            Satir(S1, "saat_dilimi", UYARI, f"beklenen UTC+3, olculen {ofset}")
        )

    # Kod surumu
    sha, kirli = _git_bilgi(kok)
    if sha is None:
        satirlar.append(Satir(S1, "kod_surumu", BILINMIYOR, "git bilgisi okunamadi"))
    elif kirli:
        satirlar.append(Satir(S1, "kod_surumu", UYARI, f"{sha} (izlenmeyen/degismis dosya var)"))
    else:
        satirlar.append(Satir(S1, "kod_surumu", OK, f"{sha} (temiz)"))

    # Son yedek yasi
    yedekler = sorted((kok / "backups").glob("*.enc"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not yedekler:
        satirlar.append(Satir(S1, "son_yedek", BILINMIYOR, "backups/*.enc yok"))
    else:
        try:
            yas_saat = (_simdi().timestamp() - yedekler[0].stat().st_mtime) / 3600.0
        except OSError:
            satirlar.append(Satir(S1, "son_yedek", BILINMIYOR, "yedek zamani okunamadi"))
        else:
            if yas_saat <= YEDEK_UYARI_SAAT:
                satirlar.append(Satir(S1, "son_yedek", OK, f"{yas_saat:.1f} saat once"))
            else:
                satirlar.append(
                    Satir(S1, "son_yedek", UYARI, f"{yas_saat:.1f} saat once (> {YEDEK_UYARI_SAAT} saat)")
                )

    # telegram_media boyutu
    medya = kok / "data" / "telegram_media"
    if not medya.is_dir():
        satirlar.append(Satir(S1, "telegram_media", OK, "dizin yok (0 B)"))
    else:
        boyut = _eposta_boyut(medya)
        if boyut > TELEGRAM_MEDYA_UYARI_BAYT:
            satirlar.append(Satir(S1, "telegram_media", UYARI, f"{_bayt_yazi(boyut)} (> 500 MB)"))
        else:
            satirlar.append(Satir(S1, "telegram_media", OK, _bayt_yazi(boyut)))

    # Kilit durumu
    kilit_metin, kilit_etiket = _kilit_durumu(kok)
    satirlar.append(Satir(S1, "kilit", kilit_etiket, kilit_metin))

    return satirlar


# ── S2: Ag erisilebilirligi ───────────────────────────────────────────────────

def _nitter_hedefleri(kok: Path) -> List[tuple]:
    """settings.json'daki nitter ornekleri (varsa). Hata halinde bos liste."""
    import json

    try:
        veri = json.loads((kok / "config" / "settings.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    ornekler = (((veri or {}).get("posting") or {}).get("nitter_instances")) or []
    hedefler = []
    for host in ornekler:
        if isinstance(host, str) and host.strip():
            hedefler.append((f"nitter:{host.strip()}", host.strip(), 443))
    return hedefler


def seviye2_ag(kok: Path, tls_fn=None) -> List[Satir]:
    tls_fn = tls_fn or _tls_erisim
    hedefler = list(AG_HEDEFLERI) + _nitter_hedefleri(kok)
    satirlar: List[Satir] = []
    for ad, host, port in hedefler:
        ok, mesaj = tls_fn(host, port)
        satirlar.append(Satir(S2, ad, OK if ok else HATA, mesaj))
    return satirlar


# ── S3: Kimlik ve yetki ───────────────────────────────────────────────────────

def seviye3_kimlik(kok: Path, getme_fn=None) -> List[Satir]:
    getme_fn = getme_fn or _telegram_getme
    satirlar: List[Satir] = []

    ok, mesaj = getme_fn()
    if ok is None:
        satirlar.append(Satir(S3, "telegram_getme", BILINMIYOR, mesaj))
    else:
        satirlar.append(Satir(S3, "telegram_getme", OK if ok else HATA, mesaj))

    # Token kalan sure (ag cagrisi yok, .env'den okunur; deger yazilmaz)
    try:
        from core.helpers import get_token_remaining_days

        kalan = get_token_remaining_days()
    except Exception as exc:
        satirlar.append(Satir(S3, "fb_token_suresi", BILINMIYOR, f"okunamadi ({type(exc).__name__})"))
    else:
        if kalan is None:
            satirlar.append(Satir(S3, "fb_token_suresi", BILINMIYOR, "bitis tarihi tanimli degil"))
        elif kalan < 0:
            satirlar.append(Satir(S3, "fb_token_suresi", HATA, f"suresi dolmus ({abs(kalan)} gun gecmis)"))
        elif kalan <= 7:
            satirlar.append(Satir(S3, "fb_token_suresi", UYARI, f"{kalan} gun kaldi"))
        else:
            satirlar.append(Satir(S3, "fb_token_suresi", OK, f"{kalan} gun kaldi"))

    return satirlar


# ── S4: Yayin kaniti ──────────────────────────────────────────────────────────

def _son_yayin_kaydi(kok: Path) -> tuple:
    """posted_news.json'dan son basarili yayin zamani. (zaman, mesaj)."""
    import json

    yol = kok / "data" / "posted_news.json"
    if not yol.is_file():
        return None, "posted_news.json yok"
    try:
        veri = json.loads(yol.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"posted_news.json okunamadi ({type(exc).__name__})"
    posts = veri.get("posts") if isinstance(veri, dict) else None
    if not isinstance(posts, list) or not posts:
        return None, "kayitli paylasim yok"
    zamanki = None
    for kayit in posts:
        if not isinstance(kayit, dict):
            continue
        deger = (kayit.get("posted_at") or "").strip()
        if deger:
            zamanki = deger
    if not zamanki:
        return None, "kayitlarda posted_at yok"
    return zamanki, "posted_news.json"


def seviye4_yayin_kaniti(kok: Path) -> List[Satir]:
    satirlar: List[Satir] = []
    zaman, kaynak = _son_yayin_kaydi(kok)
    if zaman:
        satirlar.append(Satir(S4, "son_basarili_yayin", OK, f"{zaman} (kaynak: {kaynak})"))
    else:
        satirlar.append(Satir(S4, "son_basarili_yayin", BILINMIYOR, f"{kaynak}"))

    satirlar.append(
        Satir(
            S4,
            "yayin_dogrulama_notu",
            ATLANDI,
            "Erisilebilirlik veya token gecerliligi 'yayin calisiyor' ANLAMINA GELMEZ; "
            "canli yayin dogrulamasi yalnizca insan onayli canary ile yapilir.",
        )
    )
    return satirlar


# ── Rapor ve giris noktasi ────────────────────────────────────────────────────

def cikis_kodu(satirlar: Sequence[Satir]) -> int:
    etiketler = {s.etiket for s in satirlar}
    if HATA in etiketler:
        return CIKIS_HATA
    if UYARI in etiketler or BILINMIYOR in etiketler:
        return CIKIS_UYARI
    return CIKIS_OK


def rapor_yaz(satirlar: Sequence[Satir], akis=None) -> None:
    akis = akis or sys.stdout
    for satir in satirlar:
        akis.write(satir.bicim() + "\n")


def denetle(kok: Path, ag: bool = False, kimlik: bool = False) -> List[Satir]:
    kok = Path(kok)
    satirlar: List[Satir] = []
    satirlar.extend(seviye1_yerel(kok))

    if ag:
        satirlar.extend(seviye2_ag(kok))
    else:
        satirlar.append(Satir(S2, "ag", ATLANDI, "--ag verilmedi (erisilebilirlik denetlenmedi)"))

    if kimlik:
        satirlar.extend(seviye3_kimlik(kok))
    else:
        satirlar.append(Satir(S3, "kimlik", ATLANDI, "--kimlik verilmedi (yetki denetlenmedi)"))

    satirlar.extend(seviye4_yayin_kaniti(kok))
    return satirlar


def _kok_bul() -> Path:
    return Path(os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")))


def main(argv: Optional[Sequence[str]] = None) -> int:
    ayristirici = argparse.ArgumentParser(
        prog="kontrol",
        description="Otoxtra salt okunur saglik denetimi (4 seviye). Dosya yazmaz, yayin yapmaz.",
    )
    ayristirici.add_argument("--ag", action="store_true", help="S2: ag erisilebilirligini denetle")
    ayristirici.add_argument("--kimlik", action="store_true", help="S3: kimlik/yetki gecerliligini denetle")
    ayristirici.add_argument("--kok", default=None, help="Proje koku (varsayilan: bu dosyanin ust dizini)")
    secenekler = ayristirici.parse_args(argv)

    kok = Path(secenekler.kok) if secenekler.kok else _kok_bul()
    try:
        from core.env_loader import load_env_file

        # Yalnizca verilen kokun .env dosyasi; ortamda tanimli degerler EZILMEZ.
        load_env_file(kok / ".env")
    except Exception:
        pass

    satirlar = denetle(kok, ag=secenekler.ag, kimlik=secenekler.kimlik)
    rapor_yaz(satirlar)
    return cikis_kodu(satirlar)


if __name__ == "__main__":
    sys.exit(main())
