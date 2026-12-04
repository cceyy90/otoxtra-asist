"""
core/ops_bot.py — VPS operasyon komutları (Telegram).

Desteklenen komutlar (SABİT liste; başka hiçbir metin çalıştırılmaz, kabuk girdisi yoktur):
  /guncelle   GitHub main'deki yeni sürümü güvenli biçimde uygular   (sunucu/guncelle.sh)
  /geri_al    son güncellemeden önceki sürüme döner                  (sunucu/guncelle.sh --geri-al)
  /kontrol    5 alanı ayrı ayrı denetler (kaynak/içerik/görsel/IG/yayın) (core.shadow_collector --kontrol)
  /surum      çalışan sürümü ve durumu gösterir (salt okunur)
  /yardim     komut listesi

Güvenlik kuralları:
  - Yalnızca TELEGRAM_CHAT_ID'den gelen mesajlar işlenir. Başka sohbet/kullanıcı yetkisi yoktur.
  - Telegram OPERASYONEL kanaldır. Gelen fotoğraf/açıklama/metin içerik olarak İŞLENMEZ, kuyruğa
    alınmaz ve haber üretimini tetiklemez. Yalnızca sabit komutlar çalıştırılır.
  - getUpdates tek yerden çağrılır: platforms.telegram.ops_poll_once (bu süreç). Offset = son
    onaylanan update_id + 1; onaylanan güncelleme bir daha gelmez. Durum yazılamazsa onay ilerlemez.
  - Komut çalıştırılmadan önce 'başladı' işareti yazılır; servis komut ortasında kapanırsa komut
    yeniden çalıştırılmaz, kullanıcıya bildirilir (özellikle /geri_al iki kez çalışmamalı).
  - /kontrol 5 alanı ayrı ayrı raporlar: gerçek haber çekimi (gölge altyapısı), küçük AI API
    denemesi, YALNIZ YEREL görsel üretimi, Instagram SALT OKUNUR GET ve yerel yayın önkoşul
    denetimi. Harici görsel yüklenmez, yayın yapılmaz; yayın geçmişi, kuyruk ve yayın durumu
    değişmez. Yayınla doğrulanamayan koşullar 'gerçek yayınla doğrulanmadı' etiketiyle raporlanır.
  - İlk başlatmada bekleyen eski mesajlar yok sayılır (eski bir /guncelle yeniden çalışmaz).
  - Güncelleme/geri alma başarılıysa süreç çıkar (kod 0); systemd (Restart=always) yeni kodla başlatır.
    Aynı toplu mesajda bundan sonra gelen komutlar iptal edilir ve kullanıcıya bildirilir.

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

from sunucu.islem_agaci import komut_agaci

_ROOT = Path(__file__).resolve().parent.parent

POLL_SANIYE = 25  # uzun poll süresi (Telegram long polling)
GUNCELLEME_ZAMAN_ASIMI = 1500  # saniye (snapshot + pip kurulumu dahil, dış bekçi sınırı)
KONTROL_ZAMAN_ASIMI = 600  # saniye (/kontrol kaynak denemesi için dış bekçi sınırı)
OPS_BIRIM_ADI = "otoxtra-ops.service"

KOMUTLAR = {
    "/guncelle": "guncelle",
    "/geri_al": "geri_al",
    "/kontrol": "kontrol",
    "/surum": "surum",
    "/yardim": "yardim",
    "/start": "yardim",
}

YARDIM_METNI = (
    "otoXtra sunucu komutları:\n"
    "/guncelle - GitHub main'deki yeni sürümü güvenli biçimde uygular\n"
    "/geri_al - son güncellemeden önceki sürüme döner\n"
    "/kontrol - 5 alanı ayrı ayrı denetler (kaynak, içerik, görsel, Instagram, yayın); yayın yapmaz\n"
    "/surum - çalışan sürüm ve durum\n"
    "/yardim - bu liste"
)

# guncelle.sh "SONUC:" etiketi -> (Telegram metni, süreç yeniden başlatılsın mı)
GUNCELLE_SONUCLARI = {
    "GUVENLI_GUNCELLEME_HAZIR_DEGIL": ("Güvenli güncelleme henüz hazır değil; hiçbir değişiklik yapılmadı.", False),
    "KURTARICI_UYUMSUZ": ("Açılış kurtarıcısı uyumsuz; güncelleme yapılmadı.", False),
    "SNAPSHOT_HATASI": ("Geri dönüş noktası doğrulanamadı; güncelleme yapılmadı.", False),
    "GUNCELLEME_HATASI": ("Güncelleme başarısız; kurtarma denetlendi, servis yeniden başlatılıyor.", True),
    "GIT_HATASI": ("Git işlemi başarısız; kurtarma denetlendi, servis yeniden başlatılıyor.", True),
    "GUNCELLENDI": ("Güncelleme tamam. Servis kontrollü olarak yeniden başlatılıyor.", True),
    "ZATEN_GUNCEL": ("Zaten güncel, yeni sürüm yok. Hiçbir şey değişmedi, servis yeniden başlatılmadı.", False),
    "PAKET_HATASI": ("Yeni sürümün paketleri kurulamadı. ESKİ sürüme dönüldü; servis yeniden başlatılıyor.", True),
    "BOZUK_SURUM": ("Bu sürüm daha önce reddedildiği için uygulanmadı. Düzeltilmiş yeni bir sürüm gerekli.", False),
    "BOT_CALISIYOR": ("Bot şu an çalışıyor, güncelleme yapılmadı. Birkaç dakika sonra /guncelle yaz.", False),
    "YEREL_DEGISIKLIK": ("Sunucudaki izlenen dosyalarda yerel değişiklik var; güvenlik için güncelleme yapılmadı.", False),
    "AG_HATASI": ("GitHub'a ulaşılamadı; güncelleme yapılmadı.", False),
    "YARIDA_KALDI": ("İşlem yarıda kaldı; servis yeniden başlatılıyor ve gerekirse açılışta kurtarılacak.", True),
    "YEREL_FARK": ("Sürümler birleştirilemedi (yerel commit farkı); güncelleme yapılmadı.", False),
    "ZAMAN_ASIMI": ("Güncelleme zaman aşımına uğradı. Yarım işlem kaydı varsa servis yeniden başlatılır ve açılışta kurtarılır.", False),
    "DEPO_YOK": ("Kurulum bir git deposu değil; güncelleme yapılamaz.", False),
}

GERI_AL_SONUCLARI = {
    "GUVENLI_GUNCELLEME_HAZIR_DEGIL": ("Güvenli geri alma henüz hazır değil; hiçbir değişiklik yapılmadı.", False),
    "KURTARICI_UYUMSUZ": ("Açılış kurtarıcısı uyumsuz; geri alma yapılmadı.", False),
    "GERI_ALINDI": ("Önceki sürüme dönüldü. Servis kontrollü olarak yeniden başlatılıyor.", True),
    "GERI_ALINACAK_YOK": ("Geri alınacak önceki sürüm kayıtlı değil. Hiçbir şey değişmedi.", False),
    "GERI_ALMA_HATASI": ("Geri alma başarısız oldu. Sunucuya bağlanıp elle kontrol et.", False),
    "BOT_CALISIYOR": ("Bot şu an çalışıyor, geri alma yapılmadı. Birkaç dakika sonra tekrar dene.", False),
    "ZAMAN_ASIMI": ("Geri alma zaman aşımına uğradı. Yarım işlem kaydı varsa servis yeniden başlatılır ve açılışta kurtarılır.", False),
}


def _log(mesaj: str, seviye: str = "INFO") -> None:
    from core.logger import log

    log(f"[OPS] {mesaj}", seviye)


def _env(ad: str) -> str:
    return (os.environ.get(ad, "") or "").strip()


def _marker_yolu() -> Path:
    return _ROOT / "data" / "ops_komut_durumu.json"


def marker_yaz(uid: int, komut: str) -> bool:
    """Komut çalışmadan ÖNCE 'başladı' işaretini atomik yazar. Yazılamazsa False (komut çalıştırılmaz)."""
    yol = _marker_yolu()
    try:
        yol.parent.mkdir(parents=True, exist_ok=True)
        gecici = yol.with_suffix(".json.tmp")
        gecici.write_text(json.dumps({"uid": int(uid), "komut": komut}), encoding="utf-8")
        os.replace(gecici, yol)
        return True
    except Exception as exc:
        _log(f"komut durumu yazılamadı: {type(exc).__name__}", "ERROR")
        return False


def marker_sil() -> None:
    try:
        _marker_yolu().unlink()
    except FileNotFoundError:
        pass
    except Exception as exc:
        _log(f"komut durumu silinemedi: {type(exc).__name__}", "ERROR")


def yarim_kalan_bildir(bildir: Callable[[str], object]) -> bool:
    """
    Servis, komut çalışırken (ör. güncelleme sırasında) kapandıysa 'başladı' işareti kalır.
    Bu durumda komut YENİDEN ÇALIŞTIRILMAZ (özellikle /geri_al iki kez çalışmamalı); kullanıcıya bildirilir.
    """
    yol = _marker_yolu()
    if not yol.exists():
        return False
    komut = "?"
    try:
        komut = str(json.loads(yol.read_text(encoding="utf-8")).get("komut", "?"))
    except Exception:
        pass
    marker_sil()
    _log(f"yarıda kalmış komut bulundu: {komut}; yeniden çalıştırılmadı", "WARNING")
    bildir(f"Önceki /{komut} komutu yarıda kalmış (servis yeniden başladı). Tekrar çalıştırılmadı. "
           "/surum ile durumu kontrol edip gerekirse yeniden gönder.")
    return True


def komut_coz(metin: str) -> Optional[str]:
    """Metnin ilk kelimesini sabit komut tablosuyla eşler. Eşleşmezse None (hiçbir şey çalışmaz)."""
    if not metin or not metin.strip():
        return None
    ilk = metin.strip().split()[0].lower()
    if "@" in ilk:  # /guncelle@BotAdi
        ilk = ilk.split("@", 1)[0]
    return KOMUTLAR.get(ilk)


def _uid(update: dict) -> int:
    try:
        return int(update.get("update_id", 0))
    except (TypeError, ValueError):
        return 0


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
    durum = Path(os.environ.get("OTOXTRA_GUNCELLEME_DURUMU", "/var/lib/otoxtra/guncelleme"))
    def kayit(ad: str) -> str:
        try:
            data = json.loads((durum / ad).read_text(encoding="utf-8"))
            return str(data.get("commit", ""))[:7]
        except (OSError, ValueError, TypeError, AttributeError):
            return ""
    onceki = kayit("onceki.json") or _dosya_oku(_ROOT / "logs" / ".onceki_surum")[:7] or "yok"
    bozuk = kayit("bozuk.json") or _dosya_oku(_ROOT / "logs" / ".bozuk_surum")[:7] or "yok"
    satirlar = [
        f"Çalışan sürüm: {sha}",
        f"Son commit: {konu[:120]}" if konu else "Son commit: bilinmiyor",
        f"Geri alınabilir önceki sürüm: {onceki}",
        f"Reddedilen (bozuk) sürüm: {bozuk}",
    ]
    return "\n".join(satirlar)


def _betik_calistir(args: list[str]) -> tuple[int, str]:
    """
    guncelle.sh'ı çalıştırır. Çıktı BORUYA değil dosyaya yazılır: servis yeniden başlarsa boru
    kapanır ve betik SIGPIPE ile yarıda ölürdü (yarım güncelleme). Dosya yazımı bu riski kaldırır.
    """
    betik = _ROOT / "sunucu" / "guncelle.sh"
    cikti_yolu = _ROOT / "logs" / "guncelle_cikti.log"
    try:
        cikti_yolu.parent.mkdir(parents=True, exist_ok=True)
        with open(cikti_yolu, "w", encoding="utf-8") as cikti:
            sonuc = subprocess.run(
                komut_agaci(["bash", str(betik), *args], GUNCELLEME_ZAMAN_ASIMI,
                            kilit_yolu=str(_ROOT / "data" / ".calisiyor.lock")),
                cwd=str(_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=cikti,
                stderr=subprocess.STDOUT,
                # Timeout bekçinin içinde: run(timeout) yalnız doğrudan çocuğu öldürür.
                start_new_session=True,
            )
        if sonuc.returncode == 75:
            return 75, "SONUC: BOT_CALISIYOR"
        if sonuc.returncode == 124:
            return 124, "SONUC: ZAMAN_ASIMI"
        try:
            metin = cikti_yolu.read_text(encoding="utf-8", errors="replace")
        except OSError:
            metin = ""
        return sonuc.returncode, metin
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


KONTROL_SONUC_BASLIKLARI = {
    "KONTROL_TAMAM": "Kontrol tamamlandı (her alanın kendi sonucu aşağıda; \u26a0 = gerçek yayınla doğrulanmadı):",
    "KONTROL_MESGUL": "Sunucu şu an meşgul (yayın/güncelleme/yedek sürüyor); kaynak denemesi yapılmadı. Birkaç dakika sonra tekrar dene.",
    "KONTROL_ZAMAN_ASIMI": "Kaynak denemesi zaman aşımına uğradı; sunucu meşgul olabilir. Birkaç dakika sonra tekrar dene.",
    "KONTROL_HATA": "Kaynak denemesi tamamlanamadı. Ayrıntı:",
}


def _kontrol_calistir() -> tuple[int, str]:
    """Gölge haber toplama altyapısıyla kaynak denemesini ayrı süreçte çalıştırır.

    core.shadow_collector --kontrol modunu çalıştırır: 5 alanı ayrı ayrı
    raporlar (gerçek feed çekimi, küçük AI denemesi, yalnız yerel görsel üretimi,
    Instagram salt okunur GET, yerel yayın önkoşul denetimi). Harici görsel
    yüklenmez, yayın yapılmaz; yayın geçmişi, kuyruk ve yayın durumu değişmez.
    Zaman aşımı iki katmanlıdır: iç alarm (modun kendi sınırı) ve bu
    dış bekçi (KONTROL_ZAMAN_ASIMI).
    """
    venv = Path(os.environ.get("OTOXTRA_VENV", "/var/lib/otoxtra/venv"))
    yorumlayici = venv / "bin" / "python"
    if not yorumlayici.is_file():
        yorumlayici = Path(sys.executable)
    komut = [str(yorumlayici), "-m", "core.shadow_collector", "--kontrol"]
    try:
        sonuc = subprocess.run(
            komut_agaci(komut, KONTROL_ZAMAN_ASIMI),
            cwd=str(_ROOT),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            start_new_session=True,
        )
        return sonuc.returncode, (sonuc.stdout or "") + (sonuc.stderr or "")
    except Exception as exc:
        return 1, f"SONUC: KONTROL_HATA ({type(exc).__name__})"


def _kontrol_bildir(kod: int, cikti: str, bildir: Callable[[str], object]) -> None:
    """/kontrol çıktısını açıklayıcı Telegram mesajına dönüştürür."""
    from platforms.telegram import _sanitize_log_text

    etiket = _cikti_etiketi(cikti)
    govde = "\n".join(
        s for s in cikti.splitlines()
        if s.strip() and not s.startswith("SONUC: ") and not s.startswith("[")
    ).strip()
    govde = _sanitize_log_text(govde, bot_token=_env("TELEGRAM_BOT_TOKEN"), limit=3000)
    # Ikinci katman: bilinen anahtar/token degerleri mesaja HIC girmez.
    from core.kontrol_probes import sirlari_maskele
    govde = sirlari_maskele(govde)
    baslik = KONTROL_SONUC_BASLIKLARI.get(etiket, KONTROL_SONUC_BASLIKLARI["KONTROL_HATA"])
    if kod != 0 and etiket == "":
        baslik = KONTROL_SONUC_BASLIKLARI["KONTROL_HATA"]
    metin = f"{baslik}\n{govde}" if govde else baslik
    bildir(metin)


def komutu_calistir(komut: str, bildir: Callable[[str], object]) -> bool:
    """Sabit komutu çalıştırır, sonucu bildirir. Süreç yeniden başlatılmalıysa True döner."""
    if komut == "yardim":
        bildir(YARDIM_METNI)
        return False
    if komut == "surum":
        bildir(surum_metni())
        return False

    if komut == "kontrol":
        bildir("Kontrol yap\u0131l\u0131yor (5 alan; yay\u0131n yap\u0131lmaz)...")
        kod, cikti = _kontrol_calistir()
        _log(f"kontrol sonucu: {_cikti_etiketi(cikti) or 'ETIKET_YOK'} (kod {kod})")
        _kontrol_bildir(kod, cikti, bildir)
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
    if komut == "guncelle":
        metin = f"{metin}\nHaber toplama denemesi için /kontrol yaz."
    bildir(metin)
    # SIGKILL/zaman aşımında veya geri alma hatasında günlük kalabilir.
    # Süreç kapanınca systemd ExecStartPre, ortak kilit altında kurtarır.
    durum = Path(os.environ.get("OTOXTRA_GUNCELLEME_DURUMU", "/var/lib/otoxtra/guncelleme"))
    pending = (durum / "islem.json").exists()
    return bool(pending or (yeniden_baslat and kod in (0, 2)))


def isle(updates: list, chat_id: str, bildir: Callable[[str], object]) -> bool:
    """
    ops_poll_once'ın döndürdüğü (zaten onaylanmış, yetkili sohbetten) güncellemeleri işler.
    Komutlar sırayla ve yalnızca bir kez çalışır. Yeniden başlatma gerekirse True döner.
    """
    komutlar: list[tuple[int, str]] = []
    for update in updates:
        if not isinstance(update, dict):
            continue
        komut = _komut_al(update, chat_id)
        if komut:
            komutlar.append((_uid(update), komut))

    for sira, (uid, komut) in enumerate(komutlar):
        if not marker_yaz(uid, komut):
            bildir(f"Komut başlatılamadı (sunucu durumu kaydedilemedi): /{komut}. Birkaç dakika sonra tekrar gönder.")
            continue
        _log(f"komut alındı: {komut} (update {uid})")
        yeniden = komutu_calistir(komut, bildir)
        marker_sil()
        if yeniden:
            kalan = len(komutlar) - sira - 1
            if kalan:
                bildir(f"Güncelleme sonrası {kalan} komut iptal edildi; gerekirse yeniden gönder.")
            return True
    return False


def hata_bildir(birim: str) -> None:
    from platforms.telegram import send_message

    send_message(
        f"Sunucu uyarısı: {birim} yeniden başlatma sınırına ulaştı ve durdu.\n"
        f"Sunucuda kontrol et: journalctl -u {birim} -n 100"
    )


def dongu() -> int:
    from platforms.telegram import ops_poll_once, send_message

    chat_id = _env("TELEGRAM_CHAT_ID")
    if not _env("TELEGRAM_BOT_TOKEN") or not chat_id:
        _log("TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID eksik; komut dinleme beklemede.", "WARNING")
        while True:
            time.sleep(300)

    def bildir(metin: str) -> object:
        return send_message(metin[:3500])

    yarim_kalan_bildir(bildir)
    _log("başladı (tek getUpdates tüketicisi, yalnızca komutlar)")
    while True:
        try:
            updates = ops_poll_once(long_poll_seconds=POLL_SANIYE)
            if updates is None:
                time.sleep(POLL_SANIYE)
                continue
            if isle(updates, chat_id, bildir):
                _log("güncelleme/geri alma sonrası süreç kontrollü olarak yeniden başlatılıyor")
                return 0
        except Exception as exc:  # döngü servisi düşürmesin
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
