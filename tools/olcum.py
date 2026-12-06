"""tools/olcum.py - Salt okunur olcum araci (OTX-102).

Veri kaynaklari:
  - `data/posted_news.json`  (posts, daily_counts, stats.daily_actions, stats.weekly)
  - `logs/otoxtra.log`, `logs/cron.log`  (log satir kaliplari)

Her metrik `kaynak:` etiketiyle gelir: `posted_news`, `log`, `olay`, `yok`.
K-6: kaynak yoksa **`OLCULEMIYOR`** yazilir; **sifir yazilmaz**.

DOKUNULMAZ: hicbir veri/log dosyasi YAZILMAZ (yalnizca stdout / --json).

Log kaliplari baz koddan cikarilmistir ve `tests/test_olcum.py` ile sabitlenir:
  core/runner.py:193  "Saat {HH}: hedef saatlerde degil, calisma atlandi"
  core/runner.py:198  "Onceki calisma hala suruyor, bu calisma atlandi"
  core/runner.py:219  "Calisma {N} dakikayi asti, durduruldu"        (cikis 124)
  core/runner.py:228  "Beklenmeyen hata: ..."
  core/orchestrator.py:398  "Calisma basladi: tetikleme #{N}"
  core/orchestrator.py:496  "Publish skip: {reason}"
  core/orchestrator.py:457  "Score skip: {reason}"
  core/orchestrator.py:180  "Image summary: source={src}, count={n}, primary={p}"
  agents/agent_publisher.py  "IG Story paylasim basarili" / "FB Story paylasim basarili"
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

TR_TZ = timezone(timedelta(hours=3))
OLCULEMIYOR = "OLCULEMIYOR"

LOG_SATIR = re.compile(r"^\[(?P<zaman>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] \[(?P<seviye>[A-Z]+)\] (?P<mesaj>.*)$")

KALIPLAR = {
    # (1) gunluk calisma sayimi
    "saat_disi": re.compile(r"Saat \d{2}: hedef saatlerde degil, calisma atlandi"),
    "kilit_atlandi": re.compile(r"Onceki calisma hala suruyor, bu calisma atlandi"),
    "calisma_basladi": re.compile(r"Calisma basladi: tetikleme #(\d+)"),
    # (3) zaman asimi
    "zaman_asimi": re.compile(r"Calisma \d+ dakikayi asti, durduruldu"),
    "zaman_asimi_bildirim": re.compile(r"timeout \(\d+ dk\)"),
    # (5) atlama nedenleri (log tarafi)
    "publish_skip": re.compile(r"Publish skip: (?P<neden>.+)$"),
    "score_skip": re.compile(r"Score skip: (?P<neden>.+)$"),
    # (8) story
    "ig_story_ok": re.compile(r"IG Story paylasim basarili"),
    "fb_story_ok": re.compile(r"FB Story paylasim basarili"),
    "ig_story_fail": re.compile(r"IG Story: Paylasim basarisiz"),
    "fb_story_fail": re.compile(r"FB Story: Paylasim basarisiz"),
    # (10) image_source
    "image_summary": re.compile(r"Image summary: source=(?P<kaynak>[^,]+), count=(?P<adet>\d+)"),
    # hata kodlu calisma
    "beklenmeyen_hata": re.compile(r"Beklenmeyen hata:"),
    "orchestrator_kritik": re.compile(r"Critical orchestrator error:"),
    # haftalik rapor
    "haftalik_rapor": re.compile(r"Haftalik rapor gonderildi"),
    # platform basarisi (pub)
    "fb_paylasim_ok": re.compile(r"BASARIYLA PAYLASILDI \(FB/Threads/Story akislari tamamlandi\)|\[PUBLISH\] Facebook ana gonderisi yayinlandi$"),
    "fb_paylasim_fail": re.compile(r"\[PUBLISH\] Facebook paylasimi basarisiz"),
    "threads_hata": re.compile(r"Threads paylasimi hata:"),
}

METRIK_ADLARI = [
    "gunluk_calisma",
    "saat_disi_atlandi",
    "kilit_atlandi",
    "tamamlanan_calisma",
    "zaman_asimi",
    "hatali_calisma",
    "atlama_nedenleri",
    "haber_paylasimi",
    "telegram_paylasimi",
    "story_sayisi",
    "platform_basari",
    "image_source_dagilimi",
    "mukerrer_paylasim",
    "token_gun",
]


@dataclass
class Metrik:
    ad: str
    deger: Any
    kaynak: str
    not_: str = ""

    def bicim(self) -> str:
        if self.deger is None or self.deger == OLCULEMIYOR:
            metin = OLCULEMIYOR
        elif isinstance(self.deger, dict):
            metin = ", ".join(f"{k}={v}" for k, v in sorted(self.deger.items())) or "yok"
        elif isinstance(self.deger, list):
            metin = ", ".join(str(x) for x in self.deger) or "yok"
        else:
            metin = str(self.deger)
        satir = f"{self.ad:<26} {metin:<40} kaynak: {self.kaynak}"
        if self.not_:
            satir += f"  ({self.not_})"
        return satir


# ── Okuma katmani ─────────────────────────────────────────────────────────────

def _posted_news_oku(kok: Path) -> tuple:
    """(veri, hata_mesaji). Dosya yoksa (None, 'neden')."""
    yol = kok / "data" / "posted_news.json"
    if not yol.is_file():
        return None, "posted_news.json yok"
    try:
        veri = json.loads(yol.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"posted_news.json okunamadi ({type(exc).__name__})"
    if not isinstance(veri, dict):
        return None, "posted_news.json sozluk degil"
    return veri, ""


def _log_satirlari(kok: Path, son: Optional[int] = None) -> tuple:
    """(satirlar, okunan_dosyalar). Log dosyasi yoksa ([], [])."""
    satirlar: List[str] = []
    okunan: List[str] = []
    for ad in ("otoxtra.log", "cron.log"):
        yol = kok / "logs" / ad
        if not yol.is_file():
            continue
        okunan.append(ad)
        try:
            icerik = yol.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        satirlar.extend(icerik)
    if son is not None and son > 0:
        satirlar = satirlar[-son:]
    return satirlar, okunan


def _zaman_ayikla(satir: str) -> Optional[datetime]:
    eslesme = LOG_SATIR.match(satir)
    if not eslesme:
        return None
    try:
        return datetime.strptime(eslesme.group("zaman"), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TR_TZ)
    except ValueError:
        return None


def _gun_anahtari(zaman: Optional[datetime]) -> Optional[str]:
    return zaman.strftime("%Y-%m-%d") if zaman else None


# ── Metrikler ─────────────────────────────────────────────────────────────────

def _gunluk_calisma(posted: Optional[dict], loglar: List[str]) -> Metrik:
    if loglar:
        baslayan = sum(1 for s in loglar if KALIPLAR["calisma_basladi"].search(s))
        return Metrik("gunluk_calisma", baslayan, "log", "tetikleme satiri sayisi")
    if posted is not None:
        gunluk = ((posted.get("stats") or {}).get("daily_actions")) or {}
        if isinstance(gunluk, dict) and gunluk:
            return Metrik("gunluk_calisma", dict(gunluk), "posted_news", "stats.daily_actions")
    return Metrik("gunluk_calisma", OLCULEMIYOR, "yok", "ne log ne stats.daily_actions")


def _log_sayaci(loglar: List[str], anahtar: str) -> Optional[int]:
    if not loglar:
        return None
    return sum(1 for s in loglar if KALIPLAR[anahtar].search(s))


def _saat_disi(loglar: List[str]) -> Metrik:
    sayi = _log_sayaci(loglar, "saat_disi")
    if sayi is None:
        return Metrik("saat_disi_atlandi", OLCULEMIYOR, "yok", "log yok")
    return Metrik("saat_disi_atlandi", sayi, "log")


def _kilit_atlandi(loglar: List[str]) -> Metrik:
    sayi = _log_sayaci(loglar, "kilit_atlandi")
    if sayi is None:
        return Metrik("kilit_atlandi", OLCULEMIYOR, "yok", "log yok")
    return Metrik("kilit_atlandi", sayi, "log")


def _tamamlanan_calisma(loglar: List[str]) -> Metrik:
    if not loglar:
        return Metrik("tamamlanan_calisma", OLCULEMIYOR, "yok", "log yok")
    baslayan = sum(1 for s in loglar if KALIPLAR["calisma_basladi"].search(s))
    atlanan = sum(
        1
        for s in loglar
        if KALIPLAR["saat_disi"].search(s) or KALIPLAR["kilit_atlandi"].search(s)
    )
    return Metrik("tamamlanan_calisma", max(0, baslayan - atlanan), "log", "baslayan - atlanan")


def _zaman_asimi(loglar: List[str]) -> Metrik:
    sayi = _log_sayaci(loglar, "zaman_asimi")
    if sayi is None:
        return Metrik("zaman_asimi", OLCULEMIYOR, "yok", "log yok")
    return Metrik("zaman_asimi", sayi, "log", "cikis 124")


def _hatali_calisma(loglar: List[str]) -> Metrik:
    if not loglar:
        return Metrik("hatali_calisma", OLCULEMIYOR, "yok", "log yok")
    sayi = sum(
        1
        for s in loglar
        if KALIPLAR["beklenmeyen_hata"].search(s) or KALIPLAR["orchestrator_kritik"].search(s)
    )
    return Metrik("hatali_calisma", sayi, "log", "ERROR satirlari")


def _atlama_nedenleri(posted: Optional[dict], loglar: List[str]) -> Metrik:
    if posted is not None:
        haftalik = ((posted.get("stats") or {}).get("weekly")) or {}
        toplam: Counter = Counter()
        bulundu = False
        if isinstance(haftalik, dict):
            for kova in haftalik.values():
                if not isinstance(kova, dict):
                    continue
                atlamalar = kova.get("skips")
                if isinstance(atlamalar, dict) and atlamalar:
                    bulundu = True
                    for neden, adet in atlamalar.items():
                        try:
                            toplam[str(neden)] += int(adet)
                        except (TypeError, ValueError):
                            continue
        if bulundu:
            return Metrik("atlama_nedenleri", dict(toplam), "posted_news", "stats.weekly.skips")
    if loglar:
        toplam = Counter()
        for satir in loglar:
            for anahtar in ("publish_skip", "score_skip"):
                eslesme = KALIPLAR[anahtar].search(satir)
                if eslesme:
                    toplam[eslesme.group("neden").strip()] += 1
        if toplam:
            return Metrik("atlama_nedenleri", dict(toplam), "log")
    return Metrik("atlama_nedenleri", OLCULEMIYOR, "yok", "kayit ve log bos")


def _haber_paylasimi(posted: Optional[dict], loglar: List[str]) -> Metrik:
    if posted is not None:
        posts = posted.get("posts")
        if isinstance(posts, list):
            return Metrik("haber_paylasimi", len(posts), "posted_news", "posts uzunlugu")
    if loglar:
        sayi = _log_sayaci(loglar, "fb_paylasim_ok")
        if sayi:
            return Metrik("haber_paylasimi", sayi, "log")
    return Metrik("haber_paylasimi", OLCULEMIYOR, "yok", "kayit yok")


def _telegram_paylasimi(posted: Optional[dict], loglar: List[str]) -> Metrik:
    """Telegram girisinden yapilan paylasim sayisi.

    Urun karari (B-06): Telegram yalnizca operasyonel bildirim kanalidir; gelen
    foto/aciklama otomatik yayinlanmaz. Bu nedenle sayac normalde 0'dir, ancak
    K-6 geregi KAYNAK YOKSA sifir yazilmaz.
    """
    kaynak_var = False
    sayi = 0
    if posted is not None and isinstance(posted.get("posts"), list):
        kaynak_var = True
        for kayit in posted["posts"]:
            if isinstance(kayit, dict) and (kayit.get("source") or "") == "Telegram":
                sayi += 1
    if loglar:
        kaynak_var = True
        sayi += sum(1 for s in loglar if "source=telegram" in s)
    if not kaynak_var:
        return Metrik("telegram_paylasimi", OLCULEMIYOR, "yok", "kayit ve log yok")
    return Metrik("telegram_paylasimi", sayi, "posted_news+log", "Telegram girisi kapali")


def _story_sayisi(loglar: List[str]) -> Metrik:
    if not loglar:
        return Metrik("story_sayisi", OLCULEMIYOR, "yok", "log yok, kayit alani yok")
    ig_ok = _log_sayaci(loglar, "ig_story_ok") or 0
    fb_ok = _log_sayaci(loglar, "fb_story_ok") or 0
    if ig_ok == 0 and fb_ok == 0:
        # Basarisiz story satiri varsa "0" degil, bilinen ama sifir olabilir.
        if _log_sayaci(loglar, "ig_story_fail") or _log_sayaci(loglar, "fb_story_fail"):
            return Metrik("story_sayisi", {"instagram": 0, "facebook": 0}, "log", "yalniz hata satiri var")
        return Metrik("story_sayisi", OLCULEMIYOR, "log", "story satiri yok")
    return Metrik("story_sayisi", {"instagram": ig_ok, "facebook": fb_ok}, "log")


def _platform_basari(loglar: List[str]) -> Metrik:
    if not loglar:
        return Metrik("platform_basari", OLCULEMIYOR, "yok", "log yok")
    fb_ok = _log_sayaci(loglar, "fb_paylasim_ok") or 0
    fb_fail = _log_sayaci(loglar, "fb_paylasim_fail") or 0
    th_fail = _log_sayaci(loglar, "threads_hata") or 0
    if fb_ok == 0 and fb_fail == 0 and th_fail == 0:
        return Metrik("platform_basari", OLCULEMIYOR, "log", "platform satiri yok")
    return Metrik(
        "platform_basari",
        {"facebook_basarili": fb_ok, "facebook_basarisiz": fb_fail, "threads_hata": th_fail},
        "log",
    )


def _image_source_dagilimi(loglar: List[str]) -> Metrik:
    if not loglar:
        return Metrik("image_source_dagilimi", OLCULEMIYOR, "yok", "log yok")
    sayac: Counter = Counter()
    for satir in loglar:
        eslesme = KALIPLAR["image_summary"].search(satir)
        if eslesme:
            sayac[eslesme.group("kaynak").strip()] += 1
    if not sayac:
        return Metrik("image_source_dagilimi", OLCULEMIYOR, "log", "Image summary satiri yok")
    return Metrik("image_source_dagilimi", dict(sayac), "log", "no_image / headline_card ayri")


def _mukerrer_paylasim(posted: Optional[dict]) -> Metrik:
    if posted is None or not isinstance(posted.get("posts"), list):
        return Metrik("mukerrer_paylasim", OLCULEMIYOR, "yok", "posted_news yok")
    url_sayac: Counter = Counter()
    fp_sayac: Counter = Counter()
    for kayit in posted["posts"]:
        if not isinstance(kayit, dict):
            continue
        url = (kayit.get("url") or "").strip().lower()
        fp = (kayit.get("topic_fingerprint") or "").strip()
        if url:
            url_sayac[url] += 1
        if fp:
            fp_sayac[fp] += 1
    url_mukerrer = {u: n for u, n in url_sayac.items() if n > 1}
    fp_mukerrer = {f: n for f, n in fp_sayac.items() if n > 1}
    toplam = len(url_mukerrer) + len(fp_mukerrer)
    return Metrik(
        "mukerrer_paylasim",
        toplam,
        "posted_news",
        f"ayni url={len(url_mukerrer)}, ayni fingerprint={len(fp_mukerrer)}",
    )


def _token_gun(kok: Path) -> Metrik:
    try:
        sys.path.insert(0, str(kok))
        from core.helpers import get_token_remaining_days

        kalan = get_token_remaining_days()
    except Exception as exc:
        return Metrik("token_gun", OLCULEMIYOR, "yok", f"okunamadi ({type(exc).__name__})")
    if kalan is None:
        return Metrik("token_gun", OLCULEMIYOR, "yok", "bitis tarihi tanimli degil")
    return Metrik("token_gun", kalan, "yok", "env tarihinden hesaplandi")


# ── Rapor ─────────────────────────────────────────────────────────────────────

def olcumle(kok: Path, son: Optional[int] = None) -> List[Metrik]:
    kok = Path(kok)
    posted, posted_hata = _posted_news_oku(kok)
    loglar, okunan_loglar = _log_satirlari(kok, son=son)

    metrikler = [
        _gunluk_calisma(posted, loglar),
        _saat_disi(loglar),
        _kilit_atlandi(loglar),
        _tamamlanan_calisma(loglar),
        _zaman_asimi(loglar),
        _hatali_calisma(loglar),
        _atlama_nedenleri(posted, loglar),
        _haber_paylasimi(posted, loglar),
        _telegram_paylasimi(posted, loglar),
        _story_sayisi(loglar),
        _platform_basari(loglar),
        _image_source_dagilimi(loglar),
        _mukerrer_paylasim(posted),
        _token_gun(kok),
    ]

    if posted is None and not loglar:
        metrikler.append(
            Metrik("veri_kaynagi", OLCULEMIYOR, "yok", f"{posted_hata}; log dosyasi yok")
        )
    return metrikler


def rapor_yaz(metrikler: Sequence[Metrik], akis=None) -> None:
    akis = akis or sys.stdout
    for metrik in metrikler:
        akis.write(metrik.bicim() + "\n")


def json_cikti(metrikler: Sequence[Metrik]) -> str:
    return json.dumps(
        [
            {
                "metrik": m.ad,
                "deger": m.deger,
                "kaynak": m.kaynak,
                "not": m.not_,
                "olculemiyor": (m.deger is None or m.deger == OLCULEMIYOR),
            }
            for m in metrikler
        ],
        ensure_ascii=False,
        indent=2,
    )


def baz_karsilastir(metrikler: Sequence[Metrik], baz_yolu: Path) -> List[str]:
    """Iki donem karsilastirmasi: baz JSON dosyasindaki degerlerle farklar."""
    try:
        baz = json.loads(Path(baz_yolu).read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"baz okunamadi ({type(exc).__name__}): {baz_yolu}"]
    onceki = {
        kayit.get("metrik"): kayit.get("deger")
        for kayit in baz
        if isinstance(kayit, dict)
    } if isinstance(baz, list) else {}
    satirlar = []
    for metrik in metrikler:
        if metrik.ad not in onceki:
            continue
        eski = onceki[metrik.ad]
        if eski == metrik.deger:
            satirlar.append(f"{metrik.ad:<26} degismedi")
        else:
            satirlar.append(f"{metrik.ad:<26} {eski} -> {metrik.deger}")
    return satirlar


def _kok_bul() -> Path:
    return Path(__file__).resolve().parent.parent


def main(argv: Optional[Sequence[str]] = None) -> int:
    ayristirici = argparse.ArgumentParser(
        prog="olcum",
        description="Otoxtra salt okunur olcum araci. Hicbir dosya yazmaz.",
    )
    ayristirici.add_argument("--son", type=int, default=None, help="Yalnizca son N log satiri")
    ayristirici.add_argument("--json", action="store_true", help="JSON cikti")
    ayristirici.add_argument("--baz", default=None, help="Karsilastirma icin onceki --json ciktisi")
    ayristirici.add_argument("--kok", default=None, help="Proje koku (varsayilan: bu dosyanin ust dizini)")
    secenekler = ayristirici.parse_args(argv)

    kok = Path(secenekler.kok) if secenekler.kok else _kok_bul()
    metrikler = olcumle(kok, son=secenekler.son)

    if secenekler.json:
        print(json_cikti(metrikler))
    else:
        rapor_yaz(metrikler)

    if secenekler.baz:
        farklar = baz_karsilastir(metrikler, Path(secenekler.baz))
        if not secenekler.json:
            print("\nBaz karsilastirmasi:")
        for satir in farklar:
            print(satir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
