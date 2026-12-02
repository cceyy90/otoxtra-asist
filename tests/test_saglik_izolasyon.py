"""Sağlık testi izolasyonu denemeleri: tam (ad alanı) ve kısıtlı mod.

Kısıtlı modun sözleşmesi: temiz ortam, git arşivi çalışma ağacı, canlı venv
yerine kopya venv ve ZORUNLU iki çekirdek mekanizması — Landlock (dosya
sistemi) ve seccomp-BPF kapısı (ağ). Bunlardan biri yoksa testler
BAŞLATILMAZ; üretim verilerinin okunabildiği bir çalışma modu yoktur.
"""
from __future__ import annotations

import contextlib
import io
import os
import select
import shutil
import subprocess
import sys
import tempfile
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
        # Yürüteç iki çekirdek kapısını da içerir.
        govde = guncelleme_islemi.IZOLASYON_BASLATICI
        self.assertIn('_landlock_kur', govde)
        self.assertIn('_seccomp_kur', govde)
        self.assertIn('RET_USER_NOTIF', govde)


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
