"""Telegram /guncelle ve /geri_al için uçtan uca testler (gerçek zincir).

Zincir: core.ops_bot.komutu_calistir -> sunucu/guncelle.sh ->
sunucu.guncelleme_islemi (gerçek main) -> surum_kurtarma. Her test kendi
geçici kurulumunda çalışır; dış ağ, Telegram ve VPS yoktur. Kalıcı veriler
(.env, data, queue, yayın geçmişi) her adımda doğrulanır.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

DEPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DEPO))

from core import ops_bot  # noqa: E402

# platforms.telegram (requests'e bağımlı) bu testin konusu değil; hata özeti
# yolunun token maskelemesi test_telegram_token_redaction kapsamındadır.
SAHTE_TELEGRAM = types.ModuleType('platforms.telegram')
SAHTE_TELEGRAM._sanitize_log_text = (
    lambda metin, bot_token='', limit=400: metin[-limit:])

# pip bu satiri ag olmadan, saniyesinde reddeder (PAKET_HATASI icin guvenilir tetik).
BOZUK_REQUIREMENTS = 'gecersiz-istek!!!bozuk\n'
GECER_TEST = (
    'import unittest\n'
    'class Gecer(unittest.TestCase):\n'
    '    def test_gecer(self):\n'
    '        pass\n'
)
KESME_ANAHTARI = '''
import os, signal, sys
sys.path.insert(0, sys.argv[1])
from sunucu.guncelleme_islemi import GuncellemeIslemi

def hook(asama):
    if asama == 'kod_degisti':
        os.kill(os.getpid(), signal.SIGKILL)

islem = GuncellemeIslemi(sys.argv[2], sys.argv[3], sys.argv[4], hook=hook)
print(islem.uygula(), flush=True)
'''


def git(cwd, *args):
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_AUTHOR_NAME': 'e2e', 'GIT_AUTHOR_EMAIL': 'e2e@yerel',
           'GIT_COMMITTER_NAME': 'e2e', 'GIT_COMMITTER_EMAIL': 'e2e@yerel'}
    return subprocess.run(['git', *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipIf(os.environ.get('OTOXTRA_SAGLIK_ICINDE') == '1',
                 'Güncelleme E2E: sağlık içinde değil, dış tam test koşusunda zorunlu')
class TelegramGuncelleGeriAlE2E(unittest.TestCase):
    """Uçtan uca: Telegram komutu -> güvenli güncelleme/geri alma."""

    def _fixture(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='otx-e2e-')
        self.addCleanup(self.tmp.cleanup)
        kok = Path(self.tmp.name)
        self.remote = kok / 'origin.git'
        self.source = kok / 'source'
        self.repo = kok / 'repo'
        git(kok, 'init', '--bare', '-q', str(self.remote))
        self.source.mkdir()
        git(self.source, 'init', '-q', '-b', 'main')
        (self.source / 'app.py').write_text('v1\n')
        (self.source / 'requirements.txt').write_text('# v1\n')
        (self.source / 'tests').mkdir()
        (self.source / 'tests' / 'test_gecer.py').write_text(GECER_TEST)
        (self.source / 'sunucu').mkdir()
        for ad in ('guncelle.sh', 'guncelleme_islemi.py', 'surum_kurtarma.py', 'islem_agaci.py'):
            shutil.copy2(DEPO / 'sunucu' / ad, self.source / 'sunucu' / ad)
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', 'v1')
        git(self.source, 'push', '-q', str(self.remote), 'HEAD:main')
        self.v1 = git(self.source, 'rev-parse', 'HEAD')
        git(kok, 'clone', '-q', '-b', 'main', str(self.remote), str(self.repo))
        self.venv = kok / 'venv'
        subprocess.run(['/usr/bin/python3', '-m', 'venv', str(self.venv)],
                       check=True, capture_output=True)
        self.state = kok / 'durum'
        (self.repo / '.env').write_text('SECRET=untouched\n')
        (self.repo / 'data').mkdir()
        (self.repo / 'data' / 'news.json').write_text('{"news": 1}')
        (self.repo / 'queue').mkdir()
        (self.repo / 'queue' / 'pipeline.json').write_text('{"queue": 1}')

    def surum_ekle(self, etiket, icerik, test_ekle=None, paket_icerigi=None):
        (self.source / 'app.py').write_text(icerik)
        if test_ekle:
            (self.source / 'tests' / 'test_bilerek_basarisiz.py').write_text(test_ekle)
        if paket_icerigi is not None:
            (self.source / 'requirements.txt').write_text(paket_icerigi)
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', etiket)
        git(self.source, 'push', '-q', str(self.remote), 'HEAD:main')
        return git(self.source, 'rev-parse', 'HEAD')

    def komut(self, ad):
        mesajlar = []
        ortam = {'OTOXTRA_GUNCELLEME_DURUMU': str(self.state),
                 'OTOXTRA_VENV': str(self.venv),
                 'OTOXTRA_KURTARICI': str(self.repo / 'sunucu' / 'surum_kurtarma.py')}
        with mock.patch.dict(os.environ, ortam), \
                mock.patch.dict(sys.modules, {'platforms.telegram': SAHTE_TELEGRAM}), \
                mock.patch.object(ops_bot, '_ROOT', self.repo):
            yeniden = ops_bot.komutu_calistir(ad, mesajlar.append)
        return yeniden, '\n'.join(mesajlar)

    def kalici_korundu(self):
        """Canlı .env, data, queue ve yayın geçmişi bozulmamalı."""
        self.assertEqual((self.repo / '.env').read_text(), 'SECRET=untouched\n')
        self.assertEqual((self.repo / 'data' / 'news.json').read_text(), '{"news": 1}')
        self.assertEqual((self.repo / 'queue' / 'pipeline.json').read_text(), '{"queue": 1}')

    # -- 1) başarılı güncelleme ------------------------------------------------
    def test_1_guncelle_basarili_guncelleme(self):
        self._fixture()
        hedef = self.surum_ekle('v2', 'v2\n')
        yeniden, mesaj = self.komut('guncelle')
        self.assertIn('Güncelleme tamam', mesaj)
        self.assertIn('Sürüm:', mesaj)
        self.assertTrue(yeniden)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), hedef)
        self.assertEqual((self.repo / 'app.py').read_text(), 'v2\n')
        self.assertFalse((self.state / 'islem.json').exists())
        self.assertTrue((self.state / 'onceki.json').exists())  # geri dönüş noktası
        self.kalici_korundu()

    # -- 2) zaten güncel -------------------------------------------------------
    def test_2_guncelle_zaten_guncel(self):
        self._fixture()
        self.surum_ekle('v2', 'v2\n')
        self.komut('guncelle')
        hedef = git(self.repo, 'rev-parse', 'HEAD')
        yeniden, mesaj = self.komut('guncelle')
        self.assertIn('Zaten güncel', mesaj)
        self.assertFalse(yeniden)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), hedef)
        self.kalici_korundu()

    # -- 3) başarısız paket kurulumu -> otomatik geri dönüş -------------
    def test_3_guncelle_paket_hatasi_otomatik_geri_donus(self):
        self._fixture()
        self.surum_ekle('v2', 'v2\n')
        self.komut('guncelle')
        v2 = git(self.repo, 'rev-parse', 'HEAD')
        v3 = self.surum_ekle('v3', 'v3\n', paket_icerigi=BOZUK_REQUIREMENTS)
        yeniden, mesaj = self.komut('guncelle')
        self.assertIn('ESKİ sürüme dönüldü', mesaj)
        self.assertIn('Sürüm:', mesaj)          # denenen -> geri dönülen sürüm
        self.assertIn('/kontrol', mesaj)                # haber toplama denemesi ipucu
        self.assertTrue(yeniden)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), v2)   # otomatik geri dönüş
        self.assertEqual((self.repo / 'app.py').read_text(), 'v2\n')
        self.assertFalse((self.state / 'islem.json').exists())
        bozuk = json.loads((self.state / 'bozuk.json').read_text())
        self.assertEqual(bozuk['commit'], v3)                       # tekrar uygulanmaz
        self.kalici_korundu()

    # -- 4) /geri_al manuel dönüş ---------------------------------------------
    def test_4_geri_al_manuel_eski_surume_donus(self):
        self._fixture()
        self.surum_ekle('v2', 'v2\n')
        self.komut('guncelle')
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD') != self.v1, True)
        yeniden, mesaj = self.komut('geri_al')
        self.assertIn('Önceki sürüme dönüldü', mesaj)
        self.assertTrue(yeniden)
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
        self.assertEqual((self.repo / 'app.py').read_text(), 'v1\n')
        self.assertFalse((self.state / 'islem.json').exists())
        self.kalici_korundu()

    # -- 5) kesinti + açılış kurtarması (index.lock kalıntısı dahil) ----------
    def test_5_kesinti_ve_acilis_kurtarmasi(self):
        self._fixture()
        self.surum_ekle('v2', 'v2\n')
        ortam = {**os.environ,
                 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1',
                 'GIT_AUTHOR_NAME': 'e2e', 'GIT_AUTHOR_EMAIL': 'e2e@yerel',
                 'GIT_COMMITTER_NAME': 'e2e', 'GIT_COMMITTER_EMAIL': 'e2e@yerel'}
        proc = subprocess.Popen(
            ['/usr/bin/python3', '-c', KESME_ANAHTARI, str(self.repo),
             str(self.repo), str(self.venv), str(self.state)],
            env=ortam)
        self.assertEqual(proc.wait(timeout=180), -signal.SIGKILL)
        # Güncelleme kod adımında öldü: yarım işlem günlüğü kalmalı.
        self.assertTrue((self.state / 'islem.json').exists())
        # Aynı anda Git arkasında index.lock kalmış olsun (yazılımın ölüm anı).
        lock = self.repo / '.git/index.lock'
        lock.write_text('stale')
        eski = time.time() - 3600
        os.utime(lock, (eski, eski))
        # Açılış kurtarması (systemd ExecStartPre'nin çalıştırdığı gerçek yardımcı).
        helper = DEPO / 'sunucu' / 'surum_kurtarma.py'
        sonuc = subprocess.run(
            ['/usr/bin/python3', str(helper), '--repo', str(self.repo),
             '--venv', str(self.venv), '--durum', str(self.state)],
            capture_output=True, text=True, timeout=180)
        self.assertEqual(sonuc.returncode, 0, sonuc.stdout + sonuc.stderr)
        self.assertIn('kurtarıldı', sonuc.stdout)
        self.assertIn('karantina', (sonuc.stdout + sonuc.stderr).lower())
        self.assertFalse((self.state / 'islem.json').exists())
        self.assertFalse(lock.exists())
        karantina = sorted((self.repo / '.git').glob('index.lock.kurtarma-*'))
        self.assertEqual(len(karantina), 1, 'kilit silinmemeli, karantinaya alınmalı')
        self.assertEqual(karantina[0].read_text(), 'stale')
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
        self.kalici_korundu()

    # -- 6) kalıcı veriler döngü boyunca korunur ------------------------------
    def test_6_kalici_veriler_dongu_boyunca_korunur(self):
        self._fixture()
        self.surum_ekle('v2', 'v2\n')
        self.komut('guncelle')
        self.kalici_korundu()
        self.komut('geri_al')
        self.kalici_korundu()
        self.surum_ekle('v3', 'v3\n', paket_icerigi=BOZUK_REQUIREMENTS)
        self.komut('guncelle')
        self.kalici_korundu()
        self.assertFalse((self.state / 'islem.json').exists())


if __name__ == '__main__':
    unittest.main()
