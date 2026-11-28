"""Sinir sahteleri: sabit saat ve kayit tutan sahte Telegram/platformlar.

Amac (OTX-111): orchestrator akisini gercek `main()` uzerinden surerken yalnizca
dis sinirlari (ag, dosya sistemi, saat) degistirmek. Boylece "hangi sirada ne
cagriliyor" sorusu urun koduna dokunmadan dogrulanabilir.
"""
from datetime import datetime, timedelta, timezone

TR_TZ = timezone(timedelta(hours=3))


def sabit_saat(yil=2026, ay=1, gun=5, saat=9, dakika=30):
    """Sabit TR saati dondurur (varsayilan: 2026-01-05 Pazartesi 09:30 TR)."""
    return datetime(yil, ay, gun, saat, dakika, tzinfo=TR_TZ)


class CagriKaydi:
    """Cagri sirasini tutan basit kayit nesnesi."""

    def __init__(self):
        self.calls = []

    def ekle(self, ad, *args, **kwargs):
        self.calls.append((ad, args, kwargs))

    def adlar(self):
        return [ad for ad, _args, _kwargs in self.calls]

    def ilk(self, ad):
        for kayit in self.calls:
            if kayit[0] == ad:
                return kayit
        return None

    def sayi(self, ad):
        return self.adlar().count(ad)


class SahteTelegram:
    """Telegram sinirinin sahtesi: gonderilen mesajlari kaydeder."""

    def __init__(self, gonderilsin=True):
        self.gonderilsin = gonderilsin
        self.mesajlar = []
        self.kayit = CagriKaydi()

    def send_message(self, text):
        self.kayit.ekle("send_message", text)
        if not self.gonderilsin:
            return False
        self.mesajlar.append(text)
        return True


class SahteSaat:
    """get_turkey_now yerine gecen sabit/degradeli saat."""

    def __init__(self, an=None):
        self.an = an or sabit_saat()
        self.kayit = CagriKaydi()

    def __call__(self):
        self.kayit.ekle("get_turkey_now")
        return self.an

    def ilerlet(self, **kwargs):
        self.an = self.an + timedelta(**kwargs)
        return self.an
