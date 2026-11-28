"""
core/ops_bot.py — VPS operasyon komutları (Telegram).

Desteklenen komutlar (SABİT liste; başka hiçbir metin çalıştırılmaz, kabuk girdisi yoktur):
  /guncelle   GitHub main'deki yeni sürümü güvenli biçimde uygular   (sunucu/guncelle.sh)
  /geri_al    son güncellemeden önceki sürüme döner                  (sunucu/guncelle.sh --geri-al)
  /surum      çalışan sürümü ve durumu gösterir (salt okunur)
  /yardim     komut listesi

Güvenlik kuralları:
  - Yalnızca TELEGRAM_CHAT_ID'den gelen mesajlar işlenir.
  - getUpdates çağrısında offset GÖNDERİLMEZ. Bu süreç Telegram güncellemelerini ONAYLAMAZ;
    böylece runner'ın fotoğraf kuyruğu (data/telegram_updates_state.json) etkilenmez.
  - İşlenen son update_id data/ops_telegram_state.json içinde tutulur. Her komut, çalıştırılmadan
    ÖNCE kaydedilir: süreç komut ortasında çökse bile aynı komut iki kez çalışmaz.
  - İlk başlatmada bekleyen eski mesajlar yok sayılır (eski bir /guncelle yeniden çalışmaz).
  - Güncelleme/geri alma başarılıysa süreç çıkar (kod 0); systemd (Restart=always) yeni kodla başlatır.

Çalıştırma:
  python -m core.ops_bot                    sürekli döngü (systemd: otoxtra-ops.service)
  python -m core.ops_bot --hata-bildir U    systemd OnFailure bildirimi (U: birim adı)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Optional

_ROOT = Path(__file__).resolve().parent.parent

POLL_SANIYE = 15
GUNCELLEME_ZAMAN_ASIMI = 1500  # saniye (test + pip süresi dahil)
OPS_BIRIM_ADI = "otoxtra-ops.service"

KOMUTLAR = {
    "/guncelle": "guncelle",
    "/geri_al": "geri_al",
    "/surum": "surum",
    "/yardim": "yardim",
    "/start": "yardim",
}

YARDIM_METNI = (
    "otoXtra sunucu komutları:\n"
    "/guncelle - GitHub'daki yeni sürümü uygula (yoksa bir şey yapmaz)\n"
    "/geri_al - son güncellemeden önceki sürüme dön\n"
    "/surum - çalışan sürüm ve durum\n"
    "/yardim - bu liste"
)

# guncelle.sh "SONUC:" etiketi -> (Telegram metni, süreç yeniden başlatılsın mı)
GUNCELLE_SONUCLARI = {
    "GUNCELLENDI": ("Güncelleme tamam. Servis kontrollü olarak yeniden başlatılıyor.", True),
    "ZATEN_GUNCEL": ("Zaten güncel, yeni sürüm yok. Hiçbir şey değişmedi, servis yeniden başlatılmadı.", False),
    "TESTLER_BASARISIZ": ("Yeni sürümün testleri geçmedi. ESKİ sürümde kalındı, bot çalışmaya devam ediyor.", False),
    "PAKET_HATASI": ("Yeni sürümün paketleri kurulamadı. ESKİ sürümde kalındı.", False),
    "BOZUK_SURUM": ("Bu sürüm daha önce testleri geçemedi, uygulanmadı. Düzeltilmiş yeni bir sürüm gerekli.", False),
    "BOT_CALISIYOR": ("Bot şu an çalışıyor, güncelleme yapılmadı. Birkaç dakika sonra /guncelle yaz.", False),
    "YEREL_DEGISIKLIK": ("Sunucudaki izlenen dosyalarda yerel değişiklik var; güvenlik için güncelleme yapılmadı.", False),
    "AG_HATASI": ("GitHub'a ulaşılamadı; güncelleme yapılmadı.", False),
    "YEREL_FARK": ("Sürümler birleştirilemedi (yerel commit farkı); güncelleme yapılmadı.", False),
    "DEPO_YOK": ("Kurulum bir git deposu değil; güncelleme yapılamaz.", False),
}

GERI_AL_SONUCLARI = {
    "GERI_ALINDI": ("Önceki sürüme dönüldü. Servis kontrollü olarak yeniden başlatılıyor.", True),
    "GERI_ALINACAK_YOK": ("Geri alınacak önceki sürüm kayıtlı değil. Hiçbir şey değişmedi.", False),
    "GERI_ALMA_HATASI": ("Geri alma başarısız oldu. Sunucuya bağlanıp elle kontrol et.", False),
    "BOT_CALISIYOR": ("Bot şu an çalışıyor, geri alma yapılmadı. Birkaç dakika sonra tekrar dene.", False),
}


def _log(mesaj: str, seviye: str = "INFO") -> None:
    from core.logger import log

    log(f"[OPS] {mesaj}", seviye)


def _env(ad: str) -> str:
    return (os.environ.get(ad, "") or "").strip()


def _durum_yolu() -> Path:
    return _ROOT / "data" / "ops_telegram_state.json"


def load_state() -> Optional[int]:
    """Son işlenen update_id. Dosya yoksa ya da bozuksa None (ilk başlatma gibi davranılır)."""
    yol = _durum_yolu()
    if not yol.exists():
        return None
    try:
        veri = json.loads(yol.read_text(encoding="utf-8"))
        return int(veri.get("son_update_id", 0))
    except Exception:
        return None


def save_state(son_update_id: int) -> None:
    yol = _durum_yolu()
    yol.parent.mkdir(parents=True, exist_ok=True)
    gecici = yol.with_suffix(".json.tmp")
    gecici.write_text(json.dumps({"son_update_id": int(son_update_id)}), encoding="utf-8")
    os.replace(gecici, yol)


def komut_coz(metin: str) -> Optional[str]:
    """Metnin ilk kelimesini sabit komut tablosuyla eşler. Eşleşmezse None (hiçbir şey çalışmaz)."""
    if not metin or not metin.strip():
        return None
    ilk = metin.strip().split()[0].lower()
    if "@" in ilk:  # /guncelle@BotAdi
        ilk = ilk.split("@", 1)[0]
    return KOMUTLAR.get(ilk)


def _uid(update: dict) -> Optional[int]:
    try:
        return int(update.get("update_id", 0))
    except (TypeError, ValueError):
        return None


def _komut_al(update: dict, chat_id: str) -> Optional[str]:
    mesaj = update.get("message")
    if not isinstance(mesaj, dict):
        return None
    if str((mesaj.get("chat") or {}).get("id", "")).strip() != chat_id:
        return None
    return komut_coz(str(mesaj.get("text", "") or ""))


def _git(*args: str) -> str:
    try:
        sonuc = subprocess.run(["git", *args], cwd=str(_ROOT), capture_output=True, text=True, timeout=20)
        return (sonuc.stdout or "").strip() if sonuc.returncode == 0 else ""
    except Exception:
        return ""


def _dosya_oku(yol: Path) -> str:
    try:
        return yol.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def surum_metni() -> str:
    sha = _git("rev-parse", "--short", "HEAD") or "bilinmiyor"
    konu = _git("log", "-1", "--format=%s")
    onceki = _dosya_oku(_ROOT / "logs" / ".onceki_surum")[:7] or "yok"
    bozuk = _dosya_oku(_ROOT / "logs" / ".bozuk_surum")[:7] or "yok"
    satirlar = [
        f"Çalışan sürüm: {sha}",
        f"Son commit: {konu[:120]}" if konu else "Son commit: bilinmiyor",
        f"Geri alınabilir önceki sürüm: {onceki}",
        f"Reddedilen (bozuk) sürüm: {bozuk}",
    ]
    return "\n".join(satirlar)


def _betik_calistir(args: list[str]) -> tuple[int, str]:
    betik = _ROOT / "sunucu" / "guncelle.sh"
    try:
        sonuc = subprocess.run(
            ["bash", str(betik), *args],
            cwd=str(_ROOT),
            capture_output=True,
            text=True,
            timeout=GUNCELLEME_ZAMAN_ASIMI,
        )
        return sonuc.returncode, (sonuc.stdout or "") + (sonuc.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "SONUC: ZAMAN_ASIMI"
    except Exception as exc:
        return 1, f"SONUC: BETIK_CALISMADI ({type(exc).__name__})"


def _cikti_etiketi(cikti: str) -> str:
    etiket = ""
    for satir in cikti.splitlines():
        if satir.startswith("SONUC: "):
            etiket = satir[len("SONUC: "):].strip()
    return etiket


def _cikti_surum(cikti: str) -> str:
    for satir in cikti.splitlines():
        if satir.startswith("SURUM: "):
            return satir[len("SURUM: "):].strip()
    return ""


def _cikti_ozeti(cikti: str) -> str:
    """Hata mesajına eklenecek kısa, token'sız özet (son birkaç satır)."""
    from platforms.telegram import _sanitize_log_text

    satirlar = [s for s in cikti.splitlines() if s.strip() and not s.startswith("SONUC: ")]
    return _sanitize_log_text("\n".join(satirlar[-3:]), bot_token=_env("TELEGRAM_BOT_TOKEN"), limit=400)


def komutu_calistir(komut: str, bildir: Callable[[str], object]) -> bool:
    """Sabit komutu çalıştırır, sonucu bildirir. Süreç yeniden başlatılmalıysa True döner."""
    if komut == "yardim":
        bildir(YARDIM_METNI)
        return False
    if komut == "surum":
        bildir(surum_metni())
        return False

    if komut == "guncelle":
        bildir("Güncelleme kontrol ediliyor...")
        kod, cikti = _betik_calistir([])
        etiket = _cikti_etiketi(cikti)
        tablo = GUNCELLE_SONUCLARI
    elif komut == "geri_al":
        bildir("Önceki sürüme dönülüyor...")
        kod, cikti = _betik_calistir(["--geri-al"])
        etiket = _cikti_etiketi(cikti)
        tablo = GERI_AL_SONUCLARI
    else:
        return False

    _log(f"{komut} sonucu: {etiket or 'ETIKET_YOK'} (kod {kod})")
    metin, yeniden_baslat = tablo.get(etiket, ("Beklenmeyen sonuç. Sunucu günlüklerine bak.", False))
    surum = _cikti_surum(cikti)
    if surum and yeniden_baslat:
        metin = f"{metin}\nSürüm: {surum}"
    if kod != 0 or etiket not in tablo:
        ozet = _cikti_ozeti(cikti)
        if ozet:
            metin = f"{metin}\n\n{ozet}"
    bildir(metin)
    return bool(yeniden_baslat and kod == 0)


def isle(
    updates: list,
    son_id: int,
    chat_id: str,
    bildir: Callable[[str], object],
) -> tuple[int, bool]:
    """
    Bekleyen güncellemeleri işler. (yeni son_id, yeniden_baslat) döner.
    Komut sırayla ve yalnızca bir kez çalışır; her komut öncesi durum kaydedilir.
    """
    yeni: list[tuple[int, str]] = []
    en_yuksek = son_id
    for update in updates:
        if not isinstance(update, dict):
            continue
        uid = _uid(update)
        if uid is None:
            continue
        en_yuksek = max(en_yuksek, uid)
        if uid <= son_id:
            continue
        komut = _komut_al(update, chat_id)
        if komut:
            yeni.append((uid, komut))

    yeni.sort(key=lambda p: p[0])
    for uid, komut in yeni:
        save_state(uid)  # çalıştırmadan ÖNCE kaydet (en fazla bir kez)
        _log(f"komut alındı: {komut} (update {uid})")
        if komutu_calistir(komut, bildir):
            return uid, True  # kalan komutlar bir sonraki (yeni kodlu) süreçte işlenir

    if en_yuksek != son_id:
        save_state(en_yuksek)
    return en_yuksek, False


def _bekleyen_guncellemeler() -> Optional[list]:
    from platforms.telegram import _telegram_api_get

    veri = _telegram_api_get(
        "getUpdates",
        {"limit": 100, "allowed_updates": json.dumps(["message"])},
        timeout=20,
    )
    if veri is None:
        return None
    sonuc = veri.get("result", [])
    return sonuc if isinstance(sonuc, list) else []


def hata_bildir(birim: str) -> None:
    from platforms.telegram import send_message

    send_message(
        f"Sunucu uyarısı: {birim} yeniden başlatma sınırına ulaştı ve durdu.\n"
        f"Sunucuda kontrol et: journalctl -u {birim} -n 100"
    )


def dongu() -> int:
    from platforms.telegram import send_message

    chat_id = _env("TELEGRAM_CHAT_ID")
    if not _env("TELEGRAM_BOT_TOKEN") or not chat_id:
        _log("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID eksik; komut dinleme beklemede.", "WARNING")
        while True:
            time.sleep(300)

    def bildir(metin: str) -> object:
        return send_message(metin[:3500])

    son_id = load_state()
    _log(f"başladı (son update: {son_id if son_id is not None else 'yok'})")
    while True:
        try:
            updates = _bekleyen_guncellemeler()
            if updates is None:
                time.sleep(POLL_SANIYE)
                continue

            if son_id is None:
                # İlk başlatma: bekleyen eski mesajlar işlenmez.
                son_id = max([_uid(u) or 0 for u in updates if isinstance(u, dict)] or [0])
                save_state(son_id)
                _log(f"ilk başlatma: {len(updates)} bekleyen güncelleme yok sayıldı")
            else:
                if len(updates) >= 100:
                    _log("100+ bekleyen Telegram güncellemesi; yalnızca ilk 100 okundu", "WARNING")
                son_id, yeniden_baslat = isle(updates, son_id, chat_id, bildir)
                if yeniden_baslat:
                    _log("güncelleme/geri alma sonrası süreç kontrollü olarak yeniden başlatılıyor")
                    return 0
        except Exception as exc:  # döngü servisi düşürmesin; durum her komutta zaten kaydedildi
            _log(f"döngü hatası: {type(exc).__name__}", "ERROR")
        time.sleep(POLL_SANIYE)


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="otoXtra VPS operasyon komutları (Telegram)")
    p.add_argument("--hata-bildir", metavar="BIRIM", help="systemd OnFailure bildirimi gönder ve çık")
    args = p.parse_args(argv)

    from core.env_loader import load_env

    load_env()
    if args.hata_bildir:
        hata_bildir(args.hata_bildir)
        return 0
    return dongu()


if __name__ == "__main__":
    sys.exit(main())
