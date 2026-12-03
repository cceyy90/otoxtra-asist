"""Sağlık testi izolasyonu denemeleri: tam (ad alanı) ve kısıtlı mod.

Kısıtlı modun sözleşmesi: temiz ortam, git arşivi çalışma ağacı, canlı venv
yerine kopya venv ve ZORUNLU iki çekirdek mekanizması — Landlock (dosya
sistemi) ve seccomp-BPF kapısı (ağ). Bunlardan biri yoksa testler
BAŞLATILMAZ; üretim verilerinin okunabildiği bir çalışma modu yoktur.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import io
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sunucu import guncelleme_islemi
from sunucu.guncelleme_islemi import GuncellemeIslemi, IslemHatasi, izolasyon_bul

# İzolasyon içinde koşacak kanarya paketi. Dış ağ yasağı hem Python hem de
# Python dışı alt süreçlerden sınanır; loopback HTTP kalıbı korunur.
KANARYA = '''"""İzolasyon kanıtı: sağlık izolasyonu içinde koşar."""
import errno
import os
import pathlib
import socket
import subprocess
import sys
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

MOD = os.environ.get("OTOXTRA_IZOLASYON")


class KanaryaTestleri(unittest.TestCase):
    def test_calisma_agaci_ve_ortam_temiz(self):
        self.assertFalse(pathlib.Path(".env").exists())
        self.assertNotIn("SECRET", os.environ)
        self.assertEqual(os.environ.get("OTOXTRA_SAGLIK_ICINDE"), "1")

    def test_venv_ro_sozlesmesi(self):
        self.assertTrue(sys.prefix.endswith("venv-ro"))

    def test_loopback_bing(self):
        kova = socket.socket()
        try:
            kova.bind(("127.0.0.1", 0))
        finally:
            kova.close()

    def test_loopback_http(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *_a):
                pass

        sunucu = HTTPServer(("127.0.0.1", 0), H)
        is_parca = threading.Thread(target=sunucu.serve_forever, daemon=True)
        is_parca.start()
        try:
            yanit = urllib.request.urlopen(
                "http://127.0.0.1:%d/" % sunucu.server_port, timeout=15)
            self.assertEqual(yanit.read(), b"ok")
        finally:
            sunucu.shutdown()
            sunucu.server_close()

    def test_dis_baglanti_engelli(self):
        kova = socket.socket()
        kova.settimeout(5)
        try:
            with self.assertRaises(OSError) as yakalanan:
                kova.connect(("198.51.100.1", 80))
        finally:
            kova.close()
        # Kapı bu adres için ENETUNREACH yanıtı üretir.
        self.assertEqual(errno.ENETUNREACH, yakalanan.exception.errno)

    def test_dis_ad_cozumu_engelli(self):
        with self.assertRaises(OSError):
            socket.getaddrinfo("example.com", 80)

    def test_yerel_dns_aracisi_engelli(self):
        # Yerel DNS aracisi (systemd-resolved vb.) loopback'ta UDP/TCP 53
        # dinler. Kisitli modda kapi erisimi dinleyici olmasa bile
        # ENETUNREACH ile keser; ad alani modunda ag ad alaninda araci yoktur.
        for adres in ("127.0.0.53", "127.0.0.54", "127.0.0.1", "::1",
                      "::ffff:127.0.0.53"):
            aile = socket.AF_INET6 if ":" in adres else socket.AF_INET
            for tip in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
                try:
                    kova = socket.socket(aile, tip)
                except OSError as exc:
                    if aile == socket.AF_INET6 and exc.errno in (
                            errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                        continue  # cekirdekte IPv6 yok
                    raise
                kova.settimeout(5)
                try:
                    with self.subTest(adres=adres, tip=tip):
                        if MOD == "kisitli":
                            with self.assertRaises(OSError) as yakalanan:
                                kova.connect((adres, 53))
                            self.assertEqual(errno.ENETUNREACH,
                                             yakalanan.exception.errno)
                        elif tip == socket.SOCK_STREAM:
                            # Ad alaninda araci yok: TCP reddedilir.
                            with self.assertRaises(OSError):
                                kova.connect((adres, 53))
                finally:
                    kova.close()

    def test_dns_aracisina_sendto_engelli(self):
        # UDP 53'e adresli sendto de kapi tarafindan kesilir (connect'siz yol).
        if MOD != "kisitli":
            return  # seccomp kapisi yalnizca kisitli modda kurulur
        kova = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            with self.assertRaises(OSError) as yakalanan:
                kova.sendto(b"\\x00", ("127.0.0.53", 53))
        finally:
            kova.close()
        self.assertEqual(errno.ENETUNREACH, yakalanan.exception.errno)

    def test_python_alt_surec_dis_baglanti_engelli(self):
        p = subprocess.run(
            [sys.executable, "-c",
             "import socket; s = socket.socket(); s.settimeout(5); "
             "s.connect(('198.51.100.1', 80))"],
            capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)

    def test_dil_disi_alt_surec_dis_baglanti_engelli(self):
        # OS düzeyi kapı Python dışı süreçleri de kapsar.
        ortam = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        if os.path.exists("/bin/bash"):
            p = subprocess.run(
                ["/bin/bash", "-c", ": > /dev/tcp/198.51.100.1/80"],
                capture_output=True, text=True, timeout=60, env=ortam)
            self.assertNotEqual(p.returncode, 0)
        p = subprocess.run(
            ["git", "ls-remote", "https://198.51.100.1/x.git"],
            capture_output=True, text=True, timeout=60, env=ortam)
        self.assertNotEqual(p.returncode, 0)

    def test_cekirdek_kapisi_kaniti(self):
        if MOD == "kisitli":
            durum = pathlib.Path("/proc/self/status").read_text()
            satirlar = {s.split(":", 1)[0]: s.split(":", 1)[1].strip()
                        for s in durum.splitlines() if ":" in s}
            self.assertEqual(satirlar.get("Seccomp"), "2", durum)
            self.assertEqual(satirlar.get("NoNewPrivs"), "1", durum)

    def test_gizli_yol_davranisi(self):
        yol = pathlib.Path(__file__).with_name("izolasyon_yolu.txt").read_text().strip()
        if MOD == "kisitli":
            izinli = ("/tmp", "/usr", "/lib", "/lib64", "/bin", "/sbin",
                      "/etc", "/sys", "/run", "/proc", "/dev", os.getcwd())
            gercek = os.path.realpath(yol)
            altinda = any(gercek == os.path.realpath(k) or
                          gercek.startswith(os.path.realpath(k) + os.sep)
                          for k in izinli)
            if altinda:
                # Yol izin listesindeyse okunabilir olmalı.
                self.assertTrue(pathlib.Path(yol).read_text().startswith("gizli"))
            else:
                with self.assertRaises(OSError):
                    pathlib.Path(yol).read_text()
        else:
            # Ad alanında kanıt sabit yollar üzerinden yürür.
            self.assertIsNone(MOD)

    def test_landlock_var_tmp_yazma_engelli(self):
        if MOD == "kisitli":
            # /var/tmp hiçbir izolasyon katmanının izin listesinde değildir.
            with self.assertRaises(OSError):
                pathlib.Path("/var/tmp/otox-kanarya-%d" % os.getpid()).write_text("x")
'''


class SecimTestleri(unittest.TestCase):
    """İzolasyon kademe seçimi: tam ad alanı varsa o, yoksa kısıtlı mod."""

    def test_ad_alani_bulunca_onu_kullanir(self):
        ilk = guncelleme_islemi.IZOLASYON_AD_ALANI[0]
        self.assertEqual(izolasyon_bul(dene=lambda komut: komut == ilk),
                         ('ad-alani', ilk))

    def test_basarisiz_secenegi_atlar_sonrakini_dener(self):
        denenen = []

        def dene(komut):
            denenen.append(komut)
            return komut == guncelleme_islemi.IZOLASYON_AD_ALANI[1]

        self.assertEqual(izolasyon_bul(dene=dene),
                         ('ad-alani', guncelleme_islemi.IZOLASYON_AD_ALANI[1]))
        self.assertEqual(denenen, list(guncelleme_islemi.IZOLASYON_AD_ALANI))

    def test_hicbiri_calismazsa_kisitli(self):
        self.assertEqual(izolasyon_bul(dene=lambda _komut: False), ('kisitli', None))

    def test_landlock_surumu_tamsayi_doner(self):
        self.assertGreaterEqual(guncelleme_islemi._landlock_surumu(), 0)

    def test_kisitli_eksikleri_liste_doner(self):
        self.assertIsInstance(guncelleme_islemi._kisitli_eksikleri(), list)

    def test_uyari_metni_mekanizmalari_acik_listeler(self):
        uyari = guncelleme_islemi._kisitli_uyarisi()
        self.assertIn('KISITLI', uyari)
        self.assertIn('Landlock', uyari)
        self.assertIn('seccomp', uyari)
        self.assertIn('dış ağ her alt süreçte kapalı', uyari)
        self.assertIn('DNS', uyari)
        # Yürüteç iki çekirdek kapısını da içerir.
        govde = guncelleme_islemi.IZOLASYON_BASLATICI
        self.assertIn('_landlock_kur', govde)
        self.assertIn('_seccomp_kur', govde)
        self.assertIn('RET_USER_NOTIF', govde)
        # Yerel DNS aracısı kuralı da gerçek kapının içindedir.
        self.assertIn('_dns_portu_mu', govde)


class IzolasyonUcUcaTestleri(unittest.TestCase):
    """Kanarya paketini gerçek sağlık izolasyonu altında çalıştırır."""

    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix='otx-iz-'))
        self.gizli_dizin = self._gizli_dizin_olustur()
        self.gizli = self.gizli_dizin / 'veri.txt'
        self.gizli.write_text('gizli-veri', encoding='utf-8')
        self.repo = self.kok / 'repo'
        (self.repo / 'tests').mkdir(parents=True)
        (self.repo / 'tests' / 'test_kanarya.py').write_text(KANARYA, encoding='utf-8')
        (self.repo / 'tests' / 'izolasyon_yolu.txt').write_text(
            str(self.gizli), encoding='utf-8')
        self._git('init', '-q')
        self._git('add', '.')
        self._git('commit', '-q', '-m', 'kanarya')
        self.venv = self.kok / 'venv'
        subprocess.run([sys.executable, '-m', 'venv', str(self.venv)], check=True,
                       capture_output=True, timeout=300)
        (self.venv / 'SAGLIK_SENTINEL.txt').write_text('canli-venv', encoding='utf-8')
        self.durum = self.kok / 'durum.json'

    def tearDown(self):
        shutil.rmtree(self.kok, ignore_errors=True)
        shutil.rmtree(self.gizli_dizin, ignore_errors=True)

    def _gizli_dizin_olustur(self) -> Path:
        # /var/tmp izolasyon izin listesinde yoktur (gizli kalır); yazma
        # engelliyse sırasıyla ev ve genel geçici dizin denenir.
        for yol in ('/var/tmp', str(Path.home()), None):
            try:
                return Path(tempfile.mkdtemp(prefix='otox-saglik-gizli-', dir=yol))
            except OSError:
                continue
        raise AssertionError('gizli dizin oluşturulamadı')

    def _git(self, *args):
        ortam = {**os.environ,
                 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_SYSTEM': '/dev/null',
                 'GIT_AUTHOR_NAME': 'deneme', 'GIT_AUTHOR_EMAIL': 'deneme@yerel',
                 'GIT_COMMITTER_NAME': 'deneme', 'GIT_COMMITTER_EMAIL': 'deneme@yerel'}
        subprocess.run(['git', *args], cwd=self.repo, check=True, env=ortam,
                       capture_output=True, timeout=60)

    def _saglik_calistir(self, yamalar=None):
        """Sağlık kontrolünü çalıştır; (stderr, hata, _run kaydı) döndürür."""
        islem = GuncellemeIslemi(repo=self.repo, venv=self.venv, durum=self.durum)
        kayit = []
        gercek_run = islem._run

        def saran_run(args, **sozler):
            kayit.append([str(a) for a in args])
            return gercek_run(args, **sozler)

        hata = io.StringIO()
        hata_nesne = None
        try:
            with contextlib.ExitStack() as yigin:
                for yama in yamalar or []:
                    yigin.enter_context(yama)
                yigin.enter_context(mock.patch.object(islem, '_run',
                                                      side_effect=saran_run))
                with contextlib.redirect_stderr(hata):
                    islem._saglik()
        except IslemHatasi as exc:
            hata_nesne = exc
        if hata_nesne is None:
            # Sözleşme: canlı venv hiçbir modda değişmez.
            self.assertEqual(
                (self.venv / 'SAGLIK_SENTINEL.txt').read_text(encoding='utf-8'),
                'canli-venv')
        return hata.getvalue(), hata_nesne, kayit

    @staticmethod
    def _testler_basladi_mi(kayit) -> bool:
        return any('izolasyon.py' in a or 'unittest' in a for a in
                   (x for satir in kayit for x in satir))

    def test_kisitli_mod_zorunlu_mekanizmalarla_calisir(self):
        cikti, hata_nesne, _kayit = self._saglik_calistir(
            [mock.patch.object(guncelleme_islemi, 'izolasyon_bul',
                               return_value=('kisitli', None))])
        if guncelleme_islemi._kisitli_eksikleri():
            # Çekirdek mekanizması yok: mod YOK, kesinlikle çalışmamalı.
            self.assertIsNotNone(hata_nesne)
            self.assertEqual(hata_nesne.etiket, 'IZOLASYON_YOK')
        else:
            self.assertIsNone(hata_nesne)
            self.assertIn('KISITLI', cikti)
            self.assertIn('Landlock', cikti)
            self.assertIn('seccomp', cikti)

    def test_landlock_yokken_testler_kesinlikle_calismaz(self):
        cikti, hata_nesne, kayit = self._saglik_calistir(
            [mock.patch.object(guncelleme_islemi, 'izolasyon_bul',
                               return_value=('kisitli', None)),
             mock.patch.object(guncelleme_islemi, '_landlock_surumu',
                               return_value=0)])
        self.assertIsNotNone(hata_nesne)
        self.assertEqual(hata_nesne.etiket, 'IZOLASYON_YOK')
        self.assertIn('landlock', str(hata_nesne).lower())
        self.assertFalse(self._testler_basladi_mi(kayit), kayit)
        self.assertEqual(cikti, '')  # uyarı bile basılmadan durur
        # Üretim verisi okunabilir bırakılmadı: süreç hiç başlamadı.
        self.assertEqual(self.gizli.read_text(encoding='utf-8'), 'gizli-veri')

    def test_seccomp_kapisi_yokken_testler_kesinlikle_calismaz(self):
        _cikti, hata_nesne, kayit = self._saglik_calistir(
            [mock.patch.object(guncelleme_islemi, 'izolasyon_bul',
                               return_value=('kisitli', None)),
             mock.patch.object(guncelleme_islemi, '_seccomp_kapisi_var',
                               return_value=False)])
        self.assertIsNotNone(hata_nesne)
        self.assertEqual(hata_nesne.etiket, 'IZOLASYON_YOK')
        self.assertIn('seccomp', str(hata_nesne).lower())
        self.assertFalse(self._testler_basladi_mi(kayit), kayit)

    def test_kendi_ortamindaki_mod_secimi(self):
        # Yamalama yok: gerçek yoklama hangi kademe uygunsa onu kullanır.
        mod, _komut = izolasyon_bul()
        cikti, hata_nesne, kayit = self._saglik_calistir()
        if mod == 'ad-alani':
            self.assertIsNone(hata_nesne)
            self.assertNotIn('KISITLI', cikti)
        elif not guncelleme_islemi._kisitli_eksikleri():
            self.assertIsNone(hata_nesne)
            self.assertIn('KISITLI', cikti)
        else:
            self.assertIsNotNone(hata_nesne)
            self.assertEqual(hata_nesne.etiket, 'IZOLASYON_YOK')
            self.assertFalse(self._testler_basladi_mi(kayit), kayit)


class SurevizorKapanisTestleri(unittest.TestCase):
    """NOTIF_RECV bloku iken cocuk sonlandiginda surevizorun kesin kapanisi.

    Bu regresyon testi, IZOLASYON_BASLATICI icindeki _supervizor dongusunun
    asla sonsuza kadar NOTIF_RECV'de bloke olmamasini saglar: alt surec
    zombiye dustu surede surevizor waitpid'e donup dogru cikis kodunu
    dondurmeli. Seccomp filtresi, dis ag engeli ve Landlock korumasi
    degistirilmez; sadece bildirim dinleme dongusu yukelenir.
    """

    @staticmethod
    def _ad_olustur() -> dict:
        ad = {}
        exec(compile(guncelleme_islemi.IZOLASYON_BASLATICI, 'izolasyon.py', 'exec'), ad)
        return ad

    @staticmethod
    def _surevizor_al(ad, fake_waitpid, fake_select, fake_ioctl):
        ad['os'] = SimpleNamespace(
            waitpid=fake_waitpid,
            WNOHANG=os.WNOHANG,
            waitstatus_to_exitcode=os.waitstatus_to_exitcode,
        )
        ad['select'] = SimpleNamespace(select=fake_select)
        ad['libc'] = SimpleNamespace(ioctl=fake_ioctl)
        return ad['_supervizor']

    def test_cocuk_zombie_kenen_surevizor_kapanir(self):
        """Cocuk NOTIF_RECV'den once zombi duserse surevizor kapanir ve ioctl cagirmaz."""
        ad = self._ad_olustur()
        cocuk, dinleme_fd, pidfd = 3141, 7, 8
        cagri = {'ioctl': 0, 'waitpid': 0}

        def fake_waitpid(pid, flags):
            cagri['waitpid'] += 1
            self.assertEqual(pid, cocuk)
            return (pid, 0 << 8)  # normal bitis, cikis kodu 0

        def fake_select(fds, _, __, timeout):
            self.assertIn(pidfd, fds)
            return ([pidfd], [], [])

        def fake_ioctl(fd, request, arg):
            cagri['ioctl'] += 1
            raise AssertionError('surevizor bloke olan NOTIF_RECV cagrisini yapmasin')

        supervizor = self._surevizor_al(ad, fake_waitpid, fake_select, fake_ioctl)
        sonuc = supervizor(dinleme_fd, cocuk, pidfd)
        self.assertEqual(sonuc, 0)
        self.assertGreaterEqual(cagri['waitpid'], 1)
        self.assertEqual(cagri['ioctl'], 0)

    def test_cikis_kodlari_dogru_dondurulur(self):
        """Normal bitis, test basarisigi ve sinyalle sonlanma icin dogru kod."""
        ad = self._ad_olustur()
        cocuk, dinleme_fd, pidfd = 3141, 7, 8

        def fake_waitpid(pid, flags):
            return (pid, durum[0])

        def fake_select(fds, _, __, timeout):
            return ([], [], [])  # her zaman zaman asimi, tepedeki waitpid calisir

        def fake_ioctl(fd, request, arg):
            raise AssertionError('ioctl cagrilmasin')

        for durum_degeri, beklenen in (
            (0 << 8, 0),    # normal basarili bitis
            (1 << 8, 1),    # test basarisizligi -> cikis kodu 1
            (9, -9),        # SIGKILL ile beklenmedik sonlanma -> negatif kod
        ):
            durum = [durum_degeri]
            supervizor = self._surevizor_al(ad, fake_waitpid, fake_select, fake_ioctl)
            self.assertEqual(supervizor(dinleme_fd, cocuk, pidfd), beklenen)

    def test_ioctl_hatasi_sonrasi_surevizor_kapanir(self):
        """NOTIF_RECV hata dondurursa surevizor bloke olmaz, waitpid'e doner."""
        ad = self._ad_olustur()
        cocuk, dinleme_fd, pidfd = 3141, 7, 8
        cagri = {'waitpid': 0, 'ioctl': 0, 'select': 0}

        def fake_waitpid(pid, flags):
            cagri['waitpid'] += 1
            if cagri['waitpid'] == 1:
                return (0, 0)  # cocuk hala calisiyor
            return (pid, 0 << 8)  # ikinci cagri: zombi, cikis kodu 0

        def fake_select(fds, _, __, timeout):
            cagri['select'] += 1
            return ([dinleme_fd], [], [])  # bildirim hazir gibi

        def fake_ioctl(fd, request, arg):
            cagri['ioctl'] += 1
            return -1  # NOTIF_RECV hata (bloke olmamis)

        supervizor = self._surevizor_al(ad, fake_waitpid, fake_select, fake_ioctl)
        sonuc = supervizor(dinleme_fd, cocuk, pidfd)
        self.assertEqual(sonuc, 0)
        self.assertGreaterEqual(cagri['ioctl'], 1)
        self.assertGreaterEqual(cagri['waitpid'], 2)

    def test_pidfd_yokken_secim_zamani_asimi_ile_kapanir(self):
        """pidfd acilamazsa surevizor select zaman asimi ile waitpid'e doner."""
        ad = self._ad_olustur()
        cocuk, dinleme_fd = 3141, 7
        cagri = {'waitpid': 0, 'select': 0}

        def fake_waitpid(pid, flags):
            cagri['waitpid'] += 1
            if cagri['waitpid'] == 1:
                return (0, 0)  # calisiyor
            return (pid, 1 << 8)  # test basarisizligi, cikis kodu 1

        def fake_select(fds, _, __, timeout):
            cagri['select'] += 1
            self.assertEqual(fds, [dinleme_fd])
            return ([], [], [])  # zaman asimi

        def fake_ioctl(fd, request, arg):
            raise AssertionError('ioctl cagrilmasin')

        supervizor = self._surevizor_al(ad, fake_waitpid, fake_select, fake_ioctl)
        sonuc = supervizor(dinleme_fd, cocuk, -1)
        self.assertEqual(sonuc, 1)
        self.assertGreaterEqual(cagri['select'], 1)
        self.assertGreaterEqual(cagri['waitpid'], 2)

    def test_echild_guvenli_basarisizlik_dondurur(self):
        """Cocuk zaten reapa ugarmissa (ECHILD) surevizor basarili (0) dondurmemez.

        Gercek cikis kodu bilinmediigi icin saglik kontrolu basarisiz
        sayilir (cikis kodu 1) ve NOTIF_RECV cagrisi yapilmaz.
        """
        ad = self._ad_olustur()
        cocuk, dinleme_fd, pidfd = 3141, 7, 8
        cagri = {'ioctl': 0, 'waitpid': 0}

        def fake_waitpid(pid, flags):
            cagri['waitpid'] += 1
            self.assertEqual(pid, cocuk)
            raise ChildProcessError("zaten reapa ugulmustur")

        def fake_select(fds, _, __, timeout):
            self.assertIn(pidfd, fds)
            return ([pidfd], [], [])

        def fake_ioctl(fd, request, arg):
            cagri['ioctl'] += 1
            raise AssertionError('surevizor bloke olan NOTIF_RECV cagrisini yapmasin')

        supervizor = self._surevizor_al(ad, fake_waitpid, fake_select, fake_ioctl)
        sonuc = supervizor(dinleme_fd, cocuk, pidfd)
        self.assertEqual(sonuc, 1)  # bilinmeyen cikis kodu -> basarisiz
        self.assertGreaterEqual(cagri['waitpid'], 1)
        self.assertEqual(cagri['ioctl'], 0)


# --- Gerçek alt süreçli entegrasyon testleri ---------------------------------
# Sabitler üretim kodundaki güncel değerlerle karşılaştırılır; test kendi
# değerini uydurmaz.
SECCOMP_IOCTL_NOTIF_RECV = 0xC0502100
SECCOMP_IOCTL_NOTIF_ID_VALID = 0x40082102


def _izolasyon_ad_alani() -> dict:
    ad = {}
    exec(compile(guncelleme_islemi.IZOLASYON_BASLATICI, 'izolasyon.py', 'exec'), ad)
    return ad


def _sockaddr_in(adres: str, port: int) -> bytes:
    """Tam boy sockaddr_in (16 bayt): aile + port (ağ sırası) + IPv4 adresi."""
    return (struct.pack('=H', socket.AF_INET) + struct.pack('!H', port) +
            socket.inet_aton(adres) + b'\x00' * 8)


def _sockaddr_in6(adres: str, port: int) -> bytes:
    """Tam boy sockaddr_in6 (28 bayt): aile + port + akış bilgisi + IPv6 adresi."""
    return (struct.pack('=H', socket.AF_INET6) + struct.pack('!H', port) +
            b'\x00' * 4 + socket.inet_pton(socket.AF_INET6, adres) + b'\x00' * 4)


class YerelDnsKapisiTestleri(unittest.TestCase):
    """Kısıtlı mod ağ kapısı: yerel DNS aracısına (UDP/TCP 53) erişim yok.

    Karar fonksiyonu gerçek kapının kendisidir (`_karar_ve_yerine_koy`);
    seccomp kurmadan, bildirim yapısı elle doldurularak çağrılır. Adres
    kopyası sürecin kendi belleğinden `process_vm_readv` ile okunur.
    """

    DNS = 53

    def setUp(self):
        self.ad = _izolasyon_ad_alani()

    def _karar(self, nr: int, ham: bytes, fd: int = -1) -> int:
        tampon = ctypes.create_string_buffer(ham, len(ham))
        self._tampon = tampon          # okuma sırasında canlı kalsın
        notf = self.ad['_Notif']()
        notf.pid = os.getpid()
        notf.nr = nr
        notf.args[0] = fd
        notf.args[1] = ctypes.addressof(tampon)
        notf.args[2] = len(ham)
        return self.ad['_karar_ve_yerine_koy'](notf)

    @staticmethod
    def _kova(aile: int, tip: int) -> socket.socket:
        try:
            return socket.socket(aile, tip)
        except OSError as exc:
            if aile == socket.AF_INET6 and exc.errno in (
                    errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                raise unittest.SkipTest('çekirdekte IPv6 yok')
            raise

    @staticmethod
    def _pidfd_getfd_var() -> bool:
        """Kapının "yerine koyma" yolu (pidfd_getfd) bu ortamda var mı?"""
        if not hasattr(os, 'pidfd_open'):
            return False
        kova = socket.socket()
        pidfd = os.pidfd_open(os.getpid())
        try:
            kopuk = ctypes.CDLL('libc.so.6', use_errno=True).syscall(
                ctypes.c_long(438), ctypes.c_int(pidfd),
                ctypes.c_int(kova.fileno()), ctypes.c_uint(0))
            if kopuk < 0:
                return False
            os.close(kopuk)
            return True
        finally:
            os.close(pidfd)
            kova.close()

    def test_dns_portu_algilama(self):
        """53/UDP ve 53/TCP hedefleri IPv4 ve IPv6'da DNS portudur."""
        dns = self.ad['_dns_portu_mu']
        for aile, ham in (
                (socket.AF_INET, _sockaddr_in('127.0.0.53', self.DNS)),
                (socket.AF_INET, _sockaddr_in('127.0.0.54', self.DNS)),
                (socket.AF_INET, _sockaddr_in('127.0.0.1', self.DNS)),
                (socket.AF_INET, _sockaddr_in('198.51.100.1', self.DNS)),
                (socket.AF_INET6, _sockaddr_in6('::1', self.DNS)),
                (socket.AF_INET6, _sockaddr_in6('::ffff:127.0.0.53', self.DNS)),
                (socket.AF_INET6, _sockaddr_in6('2001:db8::1', self.DNS))):
            self.assertTrue(dns(aile, ham), (aile, ham))
        for aile, ham in (
                (socket.AF_INET, _sockaddr_in('127.0.0.1', 0)),
                (socket.AF_INET, _sockaddr_in('127.0.0.1', 80)),
                (socket.AF_INET, _sockaddr_in('127.0.0.1', 5353)),
                (socket.AF_INET6, _sockaddr_in6('::1', 8080)),
                (socket.AF_INET, b'\x02\x00'),               # kısa AF_INET
                (socket.AF_INET6, b'\x0a\x00'),              # kısa AF_INET6
                (1, b'\x01\x00' + b'\x00' * 108),            # AF_UNIX
                (0, b'\x00\x00')):                           # AF_UNSPEC
            self.assertFalse(dns(aile, ham), (aile, ham))

    def test_yerel_mi_tanimi_korunur(self):
        """Loopback tanımı değişmedi; DNS kuralı connect düzeyinde ayrıdır."""
        yerel = self.ad['_yerel_mi']
        self.assertTrue(yerel(socket.AF_INET, _sockaddr_in('127.0.0.1', 80)))
        self.assertTrue(yerel(socket.AF_INET, _sockaddr_in('127.0.0.53', self.DNS)))
        self.assertTrue(yerel(socket.AF_INET6, _sockaddr_in6('::1', self.DNS)))
        self.assertTrue(yerel(socket.AF_INET6,
                              _sockaddr_in6('::ffff:127.0.0.1', 8080)))
        self.assertFalse(yerel(socket.AF_INET, _sockaddr_in('198.51.100.1', 80)))
        self.assertFalse(yerel(socket.AF_INET6, _sockaddr_in6('2001:db8::1', 80)))

    def test_connect_dns_aracisina_engellenir(self):
        """Kapı: yerel DNS aracısına connect ENETUNREACH üretir, bağlantı kurulmaz."""
        for aile, adres, ham in (
                (socket.AF_INET, '127.0.0.53', _sockaddr_in('127.0.0.53', self.DNS)),
                (socket.AF_INET, '127.0.0.54', _sockaddr_in('127.0.0.54', self.DNS)),
                (socket.AF_INET6, '::1', _sockaddr_in6('::1', self.DNS)),
                (socket.AF_INET6, '::ffff:127.0.0.53',
                 _sockaddr_in6('::ffff:127.0.0.53', self.DNS))):
            for tip in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
                kova = self._kova(aile, tip)
                try:
                    with self.subTest(adres=adres, tip=tip):
                        self.assertEqual(
                            self._karar(self.ad['SYS_connect'], ham, kova.fileno()),
                            errno.ENETUNREACH)
                        # Kapı bağlantıyı yerine KOYMADI: soket bağlı değil.
                        with self.assertRaises(OSError):
                            kova.getpeername()
                finally:
                    kova.close()

    def test_connect_dis_adres_yine_engellenir(self):
        """Dış IP davranışı korunur: ENETUNREACH."""
        kova = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.assertEqual(
                self._karar(self.ad['SYS_connect'],
                            _sockaddr_in('198.51.100.1', 80), kova.fileno()),
                errno.ENETUNREACH)
        finally:
            kova.close()

    def test_connect_loopback_izinli(self):
        """53 olmayan loopback bağlantısı kapıdan geçer (loopback HTTP korunur)."""
        if not self._pidfd_getfd_var():
            self.skipTest('pidfd_getfd yok: kapı yerine koyma yolu çalışmaz')
        sunucu = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sunucu.settimeout(5)
        sunucu.bind(('127.0.0.1', 0))
        sunucu.listen(1)
        port = sunucu.getsockname()[1]
        kova = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.assertEqual(
                self._karar(self.ad['SYS_connect'],
                            _sockaddr_in('127.0.0.1', port), kova.fileno()), 0)
            self.assertEqual(kova.getpeername(), ('127.0.0.1', port))
            baglanti, _ = sunucu.accept()
            baglanti.close()
        finally:
            kova.close()
            sunucu.close()


class GercekSurecTestleri(unittest.TestCase):
    """İzolasyon başlatıcısını GERÇEK alt süreçlerle koşar (takılma regresyonu).

    Regresyon: bildirim dinleme fd'si sahibi (test süreci) sonlandığında veya
    bekleyen bildirimi üreten iş parçacığı öldüğünde select fd'yi "hazır"
    gösterebiliyor; bekleyen bildirim olmadığı için NOTIF_RECV sonsuza kadar
    bloklanıyordu. Bu testler süpervizörün bu durumda takılmadan çıkıp DOĞRU
    çıkış kodunu döndürdüğünü gerçek süreçlerle doğrular.

    Yetenek yoksa (Landlock, seccomp kullanıcı bildirimi, pidfd_getfd) testler
    atlanır; kısıtlı modun çalışabilirlik sözleşmesi ayrı testlerde sınanır.
    """

    ZAMAN_ASIMI = 90

    @classmethod
    def setUpClass(cls):
        eksikler = []
        if guncelleme_islemi._landlock_surumu() < 1:
            eksikler.append('landlock')
        if not guncelleme_islemi._seccomp_kapisi_var():
            eksikler.append('seccomp-kapisi')
        if not hasattr(os, 'pidfd_open'):
            eksikler.append('pidfd_open')
        if eksikler:
            raise unittest.SkipTest('izolasyon mekanizması yok: ' + ', '.join(eksikler))

    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix='otx-gercek-'))
        self.arac = self.kok / 'arac'
        self.arac.mkdir()
        (self.kok / 'tests').mkdir()
        (self.arac / 'izolasyon.py').write_text(
            guncelleme_islemi.IZOLASYON_BASLATICI, encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.kok, ignore_errors=True)

    def _ortam(self) -> dict:
        return {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(self.kok),
                'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
                'OTOXTRA_IZOLASYON': 'kisitli'}

    def _test_yaz(self, kaynak: str) -> None:
        (self.kok / 'tests' / 'test_gecici.py').write_text(
            textwrap.dedent(kaynak), encoding='utf-8')

    def _kos(self, kaynak: str, betik: str | None = None) -> tuple[int, str]:
        """Başlatıcıyı ayrı süreçte koş; (çıkış kodu, çıktı). Takılırsa hata."""
        self._test_yaz(kaynak)
        yol = self.arac / 'izolasyon.py' if betik is None else self.kok / betik
        try:
            surec = subprocess.run(
                [sys.executable, str(yol)], cwd=str(self.kok), env=self._ortam(),
                capture_output=True, text=True, timeout=self.ZAMAN_ASIMI)
        except subprocess.TimeoutExpired:
            self.fail('izolasyon süpervizörü takıldı: %d saniyede çıkmadı'
                      % self.ZAMAN_ASIMI)
        return surec.returncode, surec.stdout + surec.stderr

    def _hazir_olana_kadar_bekle(self, surec: subprocess.Popen) -> None:
        """Çocuk 'HAZIR' yazana kadar bekle (süpervizör çıktısını okuyarak)."""
        satirlar: list[str] = []

        def oku():
            for satir in surec.stdout:
                satirlar.append(satir)
                if 'HAZIR' in satir or 'IZOLASYON_HATA' in satir:
                    return
        oku_parcasi = threading.Thread(target=oku, daemon=True)
        oku_parcasi.start()
        oku_parcasi.join(60)
        self.assertTrue(any('HAZIR' in s for s in satirlar),
                        'çocuk süreç hazır olmadı: ' + ''.join(satirlar)[-800:])

    @staticmethod
    def _durdur(surec: subprocess.Popen) -> None:
        # Çocuklar ayrı oturumda başlatılır; KENDİ süreç grubumuzu asla
        # öldürmemek için yalnızca grup lideri ise killpg kullanılır.
        if surec.poll() is None:
            try:
                if os.getpgid(surec.pid) == surec.pid:
                    os.killpg(surec.pid, signal.SIGKILL)
                else:
                    surec.kill()
            except OSError:
                try:
                    surec.kill()
                except OSError:
                    pass
        try:
            surec.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        for akis in (surec.stdout, surec.stderr):
            if akis is not None:
                try:
                    akis.close()
                except OSError:
                    pass

    def test_cocuk_bildirim_beklerken_olunce_surevizor_takilmaz(self):
        """Bildirim bekleyen çocuk SIGKILL ile ölür: süpervizör takılmadan çıkar.

        Çocuk, seccomp filtresi altında connect() ile bildirim üretir ve
        süpervizör onu almadan öldürülür. Süpervizör çocuğun gerçek çıkış
        durumunu (SIGKILL -> -9) döndürmeli ve bunu ölçülebilir sürede
        yapmalıdır.

        Not: bu yolda pidfd açılabildiği için döngü çocuğun ölümünü select
        üzerinden görür; test "takılmama + doğru çıkış kodu" sözleşmesini
        korur. Özgün kilitlenmenin (pidfd YOKKEN bildirim bekleyen çocuğun
        ölmesi) birebir yeniden üretimi
        test_pidfd_alinamazsa_takilmaz_ve_2_doner testindedir.
        """
        kaynak = '''
            import os, signal, socket, sys, threading
            import unittest

            class BekleyenBildirim(unittest.TestCase):
                def test_bildirim_beklerken_surec_olur(self):
                    os.kill(os.getppid(), signal.SIGSTOP)   # süpervizörü durdur
                    def baglan():
                        deneme = socket.socket()
                        deneme.settimeout(60)
                        try:
                            deneme.connect(("198.51.100.1", 80))
                        except OSError:
                            pass
                    threading.Thread(target=baglan, daemon=True).start()
                    print("HAZIR", flush=True)
                    os.kill(os.getppid(), signal.SIGCONT)   # süpervizörü sürdür
                    # Süreç, süpervizör bildirimi almadan ölür.
                    os.kill(os.getpid(), signal.SIGKILL)
            '''
        self._test_yaz(kaynak)
        surec = subprocess.Popen(
            [sys.executable, str(self.arac / 'izolasyon.py')], cwd=str(self.kok),
            env=self._ortam(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, start_new_session=True)
        self.addCleanup(self._durdur, surec)
        self._hazir_olana_kadar_bekle(surec)
        basladi = time.monotonic()
        try:
            kod = surec.wait(timeout=self.ZAMAN_ASIMI)
        except subprocess.TimeoutExpired:
            self.fail('bildirim beklerken ölen çocuktan sonra süpervizör takıldı')
        # Takılma yok: bildirim bekleyen çocuk öldükten sonra süpervizör kısa
        # sürede çıkmalı (yoklama aralığı 0.5 sn + süpervizör turu).
        self.assertLess(time.monotonic() - basladi, 20.0,
                        'süpervizör çocuğun ölümünden sonra çok yavaş çıktı')
        # _supervizor çocuğun gerçek durumunu (SIGKILL -> -9) döndürür; betik
        # bu değerle çıkınca kabuk kodu (-9) & 0xFF = 247 olur. Önemli olan
        # süpervizörün TAKILMADAN çıkması ve kodu sıfır olmayan (başarısız)
        # bildirmesidir.
        self.assertNotEqual(kod, 0)
        self.assertEqual(kod, -signal.SIGKILL & 0xFF)
        self.assertEqual(kod, 247)

    def test_cocuk_normal_biter_exit_kodu_korunur(self):
        kod, cikti = self._kos('''
            import unittest

            class Gecen(unittest.TestCase):
                def test_gecer(self):
                    self.assertTrue(True)
            ''')
        self.assertEqual(kod, 0, cikti[-800:])
        self.assertIn('OK', cikti)

    def test_cocuk_hata_ile_biter_exit_kodu_1_doner(self):
        kod, cikti = self._kos('''
            import unittest

            class Kalan(unittest.TestCase):
                def test_kalar(self):
                    self.fail('bilerek basarisiz')
            ''')
        self.assertEqual(kod, 1, cikti[-800:])
        self.assertIn('FAILED', cikti)

    def test_bildirim_uretmeden_biten_cocuk_takilmaz(self):
        """Hiç bildirim üretmeyen çocuk biter: dinleme fd'sinin sahibi ölür."""
        kod, cikti = self._kos('''
            import unittest

            class Bos(unittest.TestCase):
                def test_bos(self):
                    pass
            ''')
        self.assertEqual(kod, 0, cikti[-800:])

    def test_bekleyen_bildirim_yokken_recv_zaman_asimiyla_kesilir(self):
        """Tasarımın dayandığı çekirdek sözleşmesi gerçek fd ile doğrulanır.

        Bekleyen bildirim yokken NOTIF_RECV süresiz bloklanır (O_NONBLOCK bu
        fd'de yok sayılır); SIGALRM onu EINTR ile keser. Bekleyen bildirim
        kesilme ile tüketilmez; bu yüzden süpervizör turu kaybetmez.
        """
        ad = _izolasyon_ad_alani()
        self.assertEqual(ad['NOTIF_RECV'], SECCOMP_IOCTL_NOTIF_RECV)
        self.assertEqual(ad['ID_VALID'], SECCOMP_IOCTL_NOTIF_ID_VALID)
        self.assertIn('_bildirim_al(', guncelleme_islemi.IZOLASYON_BASLATICI)
        self.assertLessEqual(ad['_NOTIF_ZAMAN_ASIMI'], 1.0)

        betik = '''
            import ctypes, os, sys, time
            ad = {}
            exec(compile(open(%r, encoding='utf-8').read(), 'izolasyon.py', 'exec'), ad)
            ad['libc'].prctl(38, 1, 0, 0, 0)   # NO_NEW_PRIVS
            dinleme = ad['_seccomp_kur']()
            if dinleme < 0:
                raise SystemExit(1)
            print(dinleme, flush=True)
            time.sleep(30)                      # sahip sağ, bekleyen bildirim yok
            ''' % str(self.arac / 'izolasyon.py')
        (self.kok / 'sahip.py').write_text(textwrap.dedent(betik), encoding='utf-8')
        sahip = subprocess.Popen([sys.executable, str(self.kok / 'sahip.py')],
                                 cwd=str(self.kok), env=self._ortam(),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, start_new_session=True)
        self.addCleanup(self._durdur, sahip)
        try:
            satir = sahip.stdout.readline().strip()
        finally:
            pass
        self.assertTrue(satir.isdigit(), 'seccomp dinleyicisi kurulamadı: ' + satir)
        import ctypes as c
        libc = c.CDLL('libc.so.6', use_errno=True)
        pidfd = os.pidfd_open(sahip.pid)
        dinleme = libc.syscall(c.c_long(438), c.c_int(pidfd), c.c_int(int(satir)),
                               c.c_uint(0))
        try:
            self.assertGreaterEqual(dinleme, 0, 'pidfd_getfd başarısız')
            kesildi = []

            def isleyici(sayi, _cerceve):
                kesildi.append(sayi)

            onceki = signal.signal(signal.SIGALRM, isleyici)
            basladi = time.monotonic()
            try:
                signal.setitimer(signal.ITIMER_REAL, 0.3)
                tampon = c.create_string_buffer(80)
                c.set_errno(0)
                sonuc = libc.ioctl(dinleme, SECCOMP_IOCTL_NOTIF_RECV,
                                   c.byref(tampon))
                hata = c.get_errno()
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, onceki)
            self.assertLess(time.monotonic() - basladi, 5.0,
                            'NOTIF_RECV zaman aşımıyla kesilmedi (bloklandı)')
            self.assertEqual(sonuc, -1)
            self.assertEqual(hata, errno.EINTR)
            self.assertEqual(kesildi, [signal.SIGALRM])
        finally:
            if dinleme >= 0:
                os.close(dinleme)
            os.close(pidfd)

    def _surucu_kos(self, satir_eski: str, satir_yeni: str, betik: str) -> subprocess.CompletedProcess:
        """Başlatıcıyı bir tanım satırı değiştirilmiş halde gerçek süreçte koşar.

        Çocuk süreçlerin zombi kalmadığını süpervizör süreci çıkmadan önce
        sayar ('KALAN 0').
        """
        surucu = self.kok / ('%s.py' % betik)
        surucu.write_text(textwrap.dedent('''
            import os, sys
            kaynak = open(%r, encoding='utf-8').read()
            eski, yeni = %r, %r
            assert eski in kaynak and yeni != eski
            ad = {}
            exec(compile(kaynak.replace(eski, yeni), 'izolasyon.py', 'exec'), ad)
            print('SURUCU_HAZIR', flush=True)
            kod = ad['main']()

            def anne_babasi(pid):
                try:
                    for satir in open('/proc/%%s/status' %% pid):
                        if satir.startswith('PPid:'):
                            return int(satir.split()[1])
                except OSError:
                    return None
                return None

            kalan = [p for p in os.listdir('/proc') if p.isdigit()
                     and anne_babasi(p) == os.getpid()]
            for pid in kalan:
                try:
                    os.kill(int(pid), 9)
                except OSError:
                    pass
            print('KALAN', len(kalan), flush=True)
            sys.exit(kod)
            ''') % (str(self.arac / 'izolasyon.py'), satir_eski, satir_yeni),
            encoding='utf-8')
        return subprocess.run([sys.executable, str(surucu)], cwd=str(self.kok),
                              env=self._ortam(), capture_output=True, text=True,
                              timeout=self.ZAMAN_ASIMI)

    def test_pidfd_alinamazsa_takilmaz_ve_2_doner(self):
        """pidfd açılamazsa bildirim dinlemesi kurulamaz: TAKILMADAN 2 dönülür.

        Regresyonun çekirdeği: pidfd yokken döngü yalnızca dinleme fd'sini
        izler; çocuk bir bildirim üretip öldüğünde fd "hazır" görünür ve
        süresiz bloklanan NOTIF_RECV süpervizörü kilitler. Süpervizör
        dinleyiciyi ödünç alamıyorsa testler BAŞLATILMAZ (kapalı yönde
        başarısız olur) ve çocuk toplanır.
        """
        self._test_yaz('''
            import os, socket, unittest

            class BildirimBekleyen(unittest.TestCase):
                def test_bildirim_beklerken_ol(self):
                    s = socket.socket()
                    s.settimeout(30)
                    try:
                        s.connect(("198.51.100.1", 80))
                    except OSError:
                        pass
                    os._exit(0)
            ''')
        surec = self._surucu_kos(
            'SYS_seccomp, SYS_pidfd_open, SYS_pidfd_getfd, SYS_process_vm_readv = '
            '317, 434, 438, 310',
            'SYS_seccomp, SYS_pidfd_open, SYS_pidfd_getfd, SYS_process_vm_readv = '
            '317, 4000, 438, 310',          # pidfd_open geçersiz syscall
            'surucu_pidfdsiz')
        cikti = surec.stdout + surec.stderr
        self.assertIn('SURUCU_HAZIR', surec.stdout, cikti)
        self.assertEqual(surec.returncode, 2, cikti)
        self.assertIn('bildirim dinleyicisi alinamadi', surec.stderr)
        self.assertIn('KALAN 0', surec.stdout, cikti)

    def test_dinleyici_alinamazsa_cocuk_zombi_birakilmaz(self):
        """Bildirim dinleyicisi alınamazsa süpervizör 2 döner ve çocuğu toplar."""
        self._test_yaz('''
            import unittest, time

            class Yavas(unittest.TestCase):
                def test_yavas(self):
                    time.sleep(60)
            ''')
        surec = self._surucu_kos(
            'SYS_seccomp, SYS_pidfd_open, SYS_pidfd_getfd, SYS_process_vm_readv = '
            '317, 434, 438, 310',
            'SYS_seccomp, SYS_pidfd_open, SYS_pidfd_getfd, SYS_process_vm_readv = '
            '317, 434, 4000, 310',          # pidfd_getfd geçersiz syscall
            'surucu_getfdsiz')
        cikti = surec.stdout + surec.stderr
        self.assertIn('SURUCU_HAZIR', surec.stdout, cikti)
        self.assertEqual(surec.returncode, 2, cikti)
        self.assertIn('bildirim dinleyicisi alinamadi', surec.stderr)
        self.assertIn('KALAN 0', surec.stdout, cikti)

