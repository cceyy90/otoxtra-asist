"""
core/kontrol_probes.py - /kontrol icin 2-5 numarali denetim alanlari.

Kurallar:
  - Her alan kendi sonuc satirlarini dondurur; hicbir istisna disari sizmaz.
  - Yalnizca OKUR ve gecici dizinlere yazar: yayin yapmaz, kuyruga/pipeline'a/
    posted_news.json'a ve yayin durumuna DOKUNMAZ.
  - Harici gorsel YUKLEMEZ. Ag cikisi yalnizca iki yerde vardir: kucuk AI
    cagrisi (icerik uretimi) ve Instagram salt okunur GET istegi.
  - Yayinla dogrulanamayan kosullar ASLA basarili gosterilmez; daima
    "gercek yayinla dogrulanmadi" etiketiyle (isaret U+26A0) raporlanir.
  - Sirlar (token/anahtar) ciktilara HICBIR SEKILDE yazilmaz; hata metinleri
    yalnizca istisna turunu tasir (URL/token sizintisi onlenir).
"""

from __future__ import annotations

import os
import time
from typing import List

# Kullaniciya gorunen ortak etiket: yayinla dogrulanamayan her kosul bu metinle isaretlenir.
DOGRENAMAZ_ETIKET = "ger\u00e7ek yay\u0131nla do\u011frulanmad\u0131"

TAM = "\u2714"     # gercekten denenip basarili olan
HATA = "\u2716"    # gercekten denenip basarisiz olan (veya denemeye engel durum)
UYARI = "\u26a0"   # yayinla dogrulanamayan; asla basarili gosterilmez

AI_ANAHTARLARI = ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "HF_API_KEY")
YAYIN_KIMLIKLERI = (
    "IG_USER_ID", "IG_ACCESS_TOKEN",
    "THREADS_USER_ID", "THREADS_ACCESS_TOKEN",
    "FB_PAGE_ID", "FB_ACCESS_TOKEN",
    "IMGBB_API_KEY",
)
BILDIRIM_KIMLIKLERI = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")

# Degerleri hicbir ciktiya (Telegram mesaji, log, hata metni) YAZILMAZ;
# sirlari_maskele() bunlarin gectigi her metni maskelemek icin kullanilir.
SIR_ENV = (
    "TELEGRAM_BOT_TOKEN",
    "IG_ACCESS_TOKEN", "THREADS_ACCESS_TOKEN", "FB_ACCESS_TOKEN",
    "IMGBB_API_KEY",
    "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "HF_API_KEY",
)


def sirlari_maskele(metin: str) -> str:
    """/kontrol ciktisindaki bilinen sirlari (anahtar/token degerleri) maskeler.

    Hem kaynakta (shadow_collector.kontrol_denetimi ciktisi) hem Telegram
    mesaji olusturulurken (ops_bot._kontrol_bildir) uygulanir. Kisa degerler
    (<6 karakter) maskelenmez; yanlis pozitifleri onler.
    """
    if not metin:
        return metin
    for ad in SIR_ENV:
        deger = (os.environ.get(ad) or "").strip()
        if len(deger) >= 6:
            metin = metin.replace(deger, "***")
    return metin


def _satir(isaret: str, metin: str) -> str:
    return f"{isaret} {metin}"


def _env_dolu(ad: str) -> bool:
    return bool((os.environ.get(ad) or "").strip())


# ── 2/5: Icerik uretimi altyapisi ────────────────────────────────────────────

def alan_icerik_uretimi() -> List[str]:
    """Kucuk, yan etkisiz AI cagrisi + yayinla dogrulanamayan kisim etiketi.

    Yan etki siniri: yalnizca kucuk bir tamamlama cagrisi (birkaç token).
    Icerik yazilmaz, kaydedilmez, kuyruga alinmaz.
    """
    satirlar: List[str] = []
    mevcut = [a for a in AI_ANAHTARLARI if _env_dolu(a)]
    if not mevcut:
        satirlar.append(_satir(
            HATA,
            "K\u00fc\u00e7\u00fck API denemesi yap\u0131lmad\u0131: hi\u00e7bir AI anahtar\u0131 yok "
            "(GEMINI_API_KEY/GROQ_API_KEY/OPENROUTER_API_KEY/HF_API_KEY)",
        ))
    else:
        try:
            # Tembel import: yayin boru hattindan yalnizca bu denetim icin ayrilir.
            from core import ai_client

            bas = time.monotonic()
            yanit = ai_client.ask_ai(
                "Yaln\u0131zca bu kelimeyi yaz: TAMAM",
                stage="generic",
                max_tokens=8,
            )
            gecen = time.monotonic() - bas
            if (yanit or "").strip():
                satirlar.append(_satir(
                    TAM,
                    f"K\u00fc\u00e7\u00fck API \u00e7a\u011fr\u0131s\u0131 yan\u0131t verdi ({gecen:.1f} sn)",
                ))
            else:
                satirlar.append(_satir(
                    HATA,
                    "K\u00fc\u00e7\u00fck API \u00e7a\u011fr\u0131s\u0131 yan\u0131ts\u0131z "
                    "(t\u00fcm sa\u011flay\u0131c\u0131lar ba\u015far\u0131s\u0131z)",
                ))
        except Exception as exc:
            satirlar.append(_satir(
                HATA,
                f"K\u00fc\u00e7\u00fck API \u00e7a\u011fr\u0131s\u0131 hatas\u0131 ({type(exc).__name__})",
            ))
    satirlar.append(_satir(
        UYARI,
        f"Tam i\u00e7erik hatt\u0131 (\u00fcretim+kalite+paket): {DOGRENAMAZ_ETIKET}",
    ))
    return satirlar


# ── 3/5: Gorsel uretimi altyapisi (YALNIZ YEREL) ─────────────────────────────

def alan_gorsel_uretimi() -> List[str]:
    """Yerel kart uretimi denemesi (Pillow + font). HIC harici yukleme yapmaz."""
    satirlar: List[str] = []
    try:
        import tempfile

        from PIL import Image

        from core import image_generator

        with tempfile.TemporaryDirectory(prefix="otox-kontrol-") as gec:
            giris = os.path.join(gec, "giris.png")
            cikti = os.path.join(gec, "kart.png")
            Image.new("RGB", (320, 240), (40, 60, 90)).save(giris)
            yol = image_generator.create_social_card("Kontrol denemesi", giris, cikti)
            hedef = yol if isinstance(yol, str) and yol else cikti
            boy = os.path.getsize(hedef) if os.path.exists(hedef) else 0
            if boy > 0:
                satirlar.append(_satir(
                    TAM,
                    f"Yerel kart \u00fcretimi ba\u015far\u0131l\u0131 (Pillow+font, {boy} bayt)",
                ))
            else:
                satirlar.append(_satir(HATA, "Yerel kart \u00fcretimi: \u00e7\u0131kt\u0131 olu\u015fmad\u0131"))
    except Exception as exc:
        satirlar.append(_satir(
            HATA,
            f"Yerel kart \u00fcretimi hatas\u0131 ({type(exc).__name__})",
        ))
    satirlar.append(_satir(
        UYARI,
        f"Harici g\u00f6rsel y\u00fckleme/yay\u0131n hatt\u0131: {DOGRENAMAZ_ETIKET}",
    ))
    return satirlar


# ── 4/5: Instagram baglantisi (YALNIZ SALT OKUNUR GET) ───────────────────────

def alan_instagram() -> List[str]:
    """Salt okunur Graph cagrisiyla token gecerliligi + hesap eslesmesi.

    Paylasim izni ve gercek gonderim denemez; o kisim daima etiketlenir.
    Token ASLA ciktiya yazilmaz (hata metinlerinde yalnizca istisna turu).
    """
    satirlar: List[str] = []
    kullanici = (os.environ.get("IG_USER_ID") or "").strip()
    token = (os.environ.get("IG_ACCESS_TOKEN") or "").strip()
    eksik = [ad for ad, d in (("IG_USER_ID", kullanici), ("IG_ACCESS_TOKEN", token)) if not d]
    if eksik:
        satirlar.append(_satir(
            HATA,
            "Salt okunur API denenemedi; eksik kimlik: " + ", ".join(eksik),
        ))
    else:
        try:
            import requests

            yanit = requests.get(
                "https://graph.instagram.com/me",
                params={"fields": "id,username", "access_token": token},
                timeout=15,
            )
            if yanit.status_code == 200:
                try:
                    veri = yanit.json() or {}
                except Exception:
                    veri = {}
                kullanici_adi = str(veri.get("username") or "").strip()
                kimlik = f" (username={kullanici_adi})" if kullanici_adi else ""
                satirlar.append(_satir(TAM, f"Salt okunur API: hesap do\u011fruland\u0131{kimlik}"))
            else:
                satirlar.append(_satir(HATA, f"Salt okunur API: HTTP {yanit.status_code}"))
        except Exception as exc:
            # Dikkat: {exc} URL/token icerebilir; yalnizca tur yazilir.
            satirlar.append(_satir(
                HATA,
                f"Salt okunur API: ba\u011flant\u0131 hatas\u0131 ({type(exc).__name__})",
            ))
    satirlar.append(_satir(
        UYARI,
        f"Payla\u015f\u0131m izni ve ger\u00e7ek g\u00f6nderim: {DOGRENAMAZ_ETIKET}",
    ))
    return satirlar


# ── 5/5: Yayin onkosullari (YEREL DENETIM) ───────────────────────────────────

def alan_yayin_onkosullari() -> List[str]:
    """Yayin/bildirim kimliklerinin varlik denetimi (yerel; ag cagrisi yok).

    Varlik denetimi gercektir; ancak gercek gonderim denenmedigi icin
    yayin hattinin kendisi daima etiketlenir.
    """
    satirlar: List[str] = []

    def durum(adlar):
        mevcut = [a for a in adlar if _env_dolu(a)]
        eksik = [a for a in adlar if a not in mevcut]
        return mevcut, eksik

    mevcut, eksik = durum(YAYIN_KIMLIKLERI)
    if eksik:
        satirlar.append(_satir(HATA, "Yay\u0131n kimlikleri eksik: " + ", ".join(eksik)))
    if mevcut:
        satirlar.append(_satir(
            TAM,
            "Yay\u0131n kimlikleri mevcut (yaln\u0131z varl\u0131k denetimi): " + ", ".join(mevcut),
        ))

    mevcut, eksik = durum(BILDIRIM_KIMLIKLERI)
    if eksik:
        satirlar.append(_satir(HATA, "Bildirim kimlikleri eksik: " + ", ".join(eksik)))
    if mevcut:
        satirlar.append(_satir(
            TAM,
            "Bildirim kimlikleri mevcut (yaln\u0131z varl\u0131k denetimi): " + ", ".join(mevcut),
        ))

    satirlar.append(_satir(
        UYARI,
        f"Ger\u00e7ek g\u00f6nderim, kuyruk ve yay\u0131n ge\u00e7mi\u015fi: {DOGRENAMAZ_ETIKET} "
        "(yay\u0131n yap\u0131lmad\u0131)",
    ))
    return satirlar
