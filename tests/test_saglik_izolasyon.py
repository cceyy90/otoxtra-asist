"""Sağlık testi izolasyonu denemeleri: tam (ad alanı) ve kısıtlı mod.

Kısıtlı modun sözleşmesi: temiz ortam, git arşivi çalışma ağacı, canlı venv
yerine kopya venv, ağ koruması ve (varsa) Landlock izin listesi. Zayıf noktalar
her çalıştırışta açıkça raporlanır; canlı venv'e hiçbir modda dokunulmaz.
"""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sunucu import guncelleme_islemi
from sunucu.guncelleme_islemi import GuncellemeIslemi, izolasyon_bul

# İzolasyon içinde koşacak kanarya paketi. Bilinen zayıflıklar (ör. kısıtlı
# modda yolların gizlenememesi) mod bilgisine göre AÇIKÇA sınanır.
KANARYA = '''"""İzolasyon kanıtı: sağlık izolasyonu içinde koşar."""
import os
import pathlib
import socket
import subprocess
import sys
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer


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
                "http://127.0.0.1:%d/" % sunucu.server_port, timeout=10)
            self.assertEqual(yanit.read(), b"ok")
        finally:
            sunucu.shutdown()
            sunucu.server_close()

    def test_dis_baglanti_engelli(self):
        kova = socket.socket()
        kova.settimeout(5)
        try:
            with self.assertRaises(OSError):
                kova.connect(("198.51.100.1", 80))
        finally:
            kova.close()

    def test_dis_ad_cozumu_engelli(self):
        with self.assertRaises(socket.gaierror):
            socket.getaddrinfo("example.com", 80)

    def test_alt_surec_dis_baglanti_engelli(self):
        p = subprocess.run(
            [sys.executable, "-c",
             "import socket; s = socket.socket(); s.settimeout(5); "
             "s.connect(('198.51.100.1', 80))"],
            capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)

    def test_gizli_yol_davranisi(self):
        yol = pathlib.Path(__file__).with_name("izolasyon_yolu.txt").read_text().strip()
        mod = os.environ.get("OTOXTRA_IZOLASYON")
        if mod == "kisitli":
            # Bilinen zayıflık: yollar gizlenemez (uyarı ile raporlanır).
            self.assertTrue(pathlib.Path(yol).read_text().startswith("gizli"))
        elif mod == "kisitli-landlock":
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
            self.assertIsNone(mod)

    def test_landlock_var_tmp_yazma_engelli(self):
        mod = os.environ.get("OTOXTRA_IZOLASYON")
        if mod == "kisitli-landlock":
            # /var/tmp hiçbir izolasyon katmanının izin listesinde değildir.
            with self.assertRaises(OSError):
                pathlib.Path("/var/tmp/otox-kanarya-%d" % os.getpid()).write_text("x")

    def test_opt_otoxtra_gizli(self):
        mod = os.environ.get("OTOXTRA_IZOLASYON")
        if mod != "kisitli":
            self.assertFalse(pathlib.Path("/opt/otoxtra/.env").exists())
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

    def test_uyari_metni_zayif_noktalari_acik_listeler(self):
        uyari = guncelleme_islemi._kisitli_uyarisi(False)
        self.assertIn('KISITLI', uyari)
        self.assertIn('Landlock yok', uyari)
        self.assertIn('ZAYIF: ağ', uyari)
        uyari = guncelleme_islemi._kisitli_uyarisi(True)
        self.assertIn('Landlock izin listesi', uyari)
        self.assertIn('ZAYIF: ağ', uyari)  # ağ zayıflığı her durumda raporlanır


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

    def _saglik_calistir(self, mod: str | None = None) -> str:
        """Sağlık kontrolünü çalıştır; stderr çıktısını döndür."""
        islem = GuncellemeIslemi(repo=self.repo, venv=self.venv, durum=self.durum)
        hata = io.StringIO()
        yamalar = []
        if mod in ('kisitli', 'kisitli-saf'):
            yamalar.append(mock.patch.object(guncelleme_islemi, 'izolasyon_bul',
                                             return_value=('kisitli', None)))
        if mod == 'kisitli-saf':
            yamalar.append(mock.patch.object(guncelleme_islemi, '_landlock_surumu',
                                             return_value=0))
        with contextlib.ExitStack() as yigin:
            for yama in yamalar:
                yigin.enter_context(yama)
            with contextlib.redirect_stderr(hata):
                islem._saglik()
        # Sözleşme: canlı venv hiçbir modda değişmez.
        self.assertEqual((self.venv / 'SAGLIK_SENTINEL.txt').read_text(encoding='utf-8'),
                         'canli-venv')
        return hata.getvalue()

    def test_kisitli_mod_sozlesmeyi_korur_zayifligi_raporlar(self):
        cikti = self._saglik_calistir('kisitli')
        self.assertIn('KISITLI', cikti)
        self.assertIn('ZAYIF: ağ', cikti)
        if guncelleme_islemi._landlock_surumu() > 0:
            # Landlock kanıtı kanaryada gizli yolun okunamamasıyla sınanır.
            self.assertIn('Landlock izin listesi', cikti)
        else:
            self.assertIn('Landlock yok', cikti)
            self.assertIn('okunabilir', cikti)

    def test_landlock_yoksun_mod_zayifligi_acik_raporlar(self):
        cikti = self._saglik_calistir('kisitli-saf')
        self.assertIn('KISITLI', cikti)
        self.assertIn('Landlock yok', cikti)
        self.assertIn('okunabilir', cikti)
        self.assertIn('ZAYIF: ağ', cikti)

    def test_kendi_ortamindaki_mod_secimi(self):
        # Yamalama yok: gerçek yoklama hangi kademe uygunsa onu kullanır.
        mod, _komut = izolasyon_bul()
        cikti = self._saglik_calistir()
        if mod == 'ad-alani':
            self.assertNotIn('KISITLI', cikti)
        else:
            self.assertIn('KISITLI', cikti)
