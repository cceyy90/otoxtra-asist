"""Gerçek yerel Git, venv ve SIGKILL kullanan kurtarma çekirdeği testleri.

Her test yalnızca geçici dosyalar kullanır; dış ağ, Telegram ve yayın yoktur.
Üretimdeki /guncelle bu çekirdeğe henüz bağlanmadığı için bu testler onu açmaz.
"""
import multiprocessing
import os
import shutil
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

from sunucu.surum_kurtarma import Kurtarma, KurtarmaHatasi


def git(repo, *args):
    env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
           'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
           'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid'}
    return subprocess.run(['git', *args], cwd=repo, env=env, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


def yarida_kes(repo, venv, state, phase, event):
    def hook(current):
        if current == phase:
            event.set()
            signal.pause()
    Kurtarma(repo, venv, state, hook).kurtar()


def snapshot_ornegi(repo, venv, state, event):
    def hook(current):
        if current == 'snapshot_arsiv_yazildi':
            event.set()
            signal.pause()
    Kurtarma(repo, venv, state, hook).olustur()


def guncelleme_ornegi(repo, venv, state, snapshot, hedef, event):
    k = Kurtarma(repo, venv, state)
    k.gunluk_baslat(snapshot, hedef)
    k.asama_yaz('kod')
    git(repo, 'reset', '--hard', hedef)
    k.asama_yaz('paket')
    site = subprocess.check_output([str(venv / 'bin/python'), '-c',
                                    'import sysconfig; print(sysconfig.get_path("purelib"))'], text=True).strip()
    (Path(site) / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
    event.set()
    signal.pause()


class KurtarmaTestleri(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='otx-kurtarma-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        (self.repo / 'app.py').write_text('version = 1\n')
        git(self.repo, 'add', 'app.py')
        git(self.repo, 'commit', '-qm', 'v1')
        self.v1 = git(self.repo, 'rev-parse', 'HEAD')
        self.venv = self.root / 'venv'
        subprocess.run(['/usr/bin/python3', '-m', 'venv', str(self.venv)], check=True,
                       capture_output=True)
        # Harici ağ gerektirmeyen gerçek bir import edilebilir dağıtım.
        site = subprocess.check_output([str(self.venv / 'bin/python'), '-c',
                                        'import sysconfig; print(sysconfig.get_path("purelib"))'], text=True).strip()
        self.site = Path(site)
        (self.site / 'ornek_bagimlilik').mkdir()
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "old"\n')
        (self.site / 'ornek_bagimlilik-1.0.dist-info').mkdir()
        (self.site / 'ornek_bagimlilik-1.0.dist-info/METADATA').write_text(
            'Metadata-Version: 2.1\nName: ornek-bagimlilik\nVersion: 1.0\n')
        self.state = self.root / 'durum'
        self.k = Kurtarma(self.repo, self.venv, self.state)
        (self.repo / '.env').write_text('secret=unchanged\n')
        (self.repo / 'data').mkdir()
        (self.repo / 'data/news.json').write_text('{"news": 1}')
        (self.repo / 'queue').mkdir()
        (self.repo / 'queue/pipeline.json').write_text('{"queue": 1}')

    def yeni_surum(self):
        (self.repo / 'app.py').write_text('version = 2\n')
        git(self.repo, 'add', 'app.py')
        git(self.repo, 'commit', '-qm', 'v2')
        return git(self.repo, 'rev-parse', 'HEAD')

    def veri_korundu(self):
        self.assertEqual((self.repo / '.env').read_text(), 'secret=unchanged\n')
        self.assertEqual((self.repo / 'data/news.json').read_text(), '{"news": 1}')
        self.assertEqual((self.repo / 'queue/pipeline.json').read_text(), '{"queue": 1}')

    def test_snapshot_dogrulama_ve_kurtarma(self):
        sid = self.k.olustur()
        self.assertEqual(self.k.dogrula(sid)['commit'], self.v1)
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        self.assertTrue(self.k.kurtar())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
        self.assertEqual(subprocess.check_output([str(self.venv / 'bin/python'), '-c',
                                                    'import ornek_bagimlilik; print(ornek_bagimlilik.VERSION)'],
                                                   text=True).strip(), 'old')
        self.assertFalse(self.k.gunluk.exists())
        self.assertFalse(self.k.kurtar())
        self.veri_korundu()

    def test_bozuk_yeni_snapshot_eskiyi_silmez(self):
        sid = self.k.olustur()
        second = self.k.olustur()
        (self.k.snapshotlar / second / 'venv.tar.gz').write_bytes(b'corrupt')
        with self.assertRaises(KurtarmaHatasi):
            self.k.dogrula(second)
        self.assertEqual(self.k.dogrula(sid)['commit'], self.v1)
        self.veri_korundu()

    def test_yeni_snapshot_sigkill_eski_snapshoti_korur(self):
        previous = self.k.olustur()
        event = multiprocessing.Event()
        child = multiprocessing.Process(target=snapshot_ornegi,
                                        args=(self.repo, self.venv, self.state, event))
        child.start()
        try:
            self.assertTrue(event.wait(30), 'snapshot arşivi oluşturulamadı')
            os.kill(child.pid, signal.SIGKILL)
            child.join(10)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertEqual(self.k.dogrula(previous)['commit'], self.v1)
            complete = [p.name for p in self.k.snapshotlar.iterdir()
                        if len(p.name) == 32 and not p.name.startswith('.')]
            self.assertEqual(complete, [previous])
            self.veri_korundu()
        finally:
            if child.is_alive():
                child.kill()
                child.join()

    def test_bozuk_snapshotta_gunluk_kalinir_ve_koda_dokunulmaz(self):
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        (self.k.snapshotlar / sid / 'venv.tar.gz').write_bytes(b'corrupt')
        with self.assertRaises(KurtarmaHatasi):
            self.k.kurtar()
        self.assertTrue(self.k.gunluk.exists())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), target)
        self.veri_korundu()

    def test_head_degismeden_yarim_checkout_ekledigi_dosyayi_temizler(self):
        sid = self.k.olustur()
        (self.repo / 'new_module.py').write_text('new code\n')
        git(self.repo, 'add', 'new_module.py')
        git(self.repo, 'commit', '-qm', 'v2')
        target = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'reset', '--hard', self.v1)
        self.k.gunluk_baslat(sid, target)
        # Checkout HEAD'i değiştirmeden kesilirse hedefin yeni dosyası izlenmez kalabilir.
        (self.repo / 'new_module.py').write_text('new code\n')
        self.assertTrue(self.k.kurtar())
        self.assertFalse((self.repo / 'new_module.py').exists())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
        self.veri_korundu()

    def test_yarim_checkout_sonrasi_degismis_dosyayi_silmez(self):
        sid = self.k.olustur()
        (self.repo / 'new_module.py').write_text('new code\n')
        git(self.repo, 'add', 'new_module.py')
        git(self.repo, 'commit', '-qm', 'v2')
        target = git(self.repo, 'rev-parse', 'HEAD')
        git(self.repo, 'reset', '--hard', self.v1)
        self.k.gunluk_baslat(sid, target)
        (self.repo / 'new_module.py').write_text('local edit\n')
        with self.assertRaises(KurtarmaHatasi):
            self.k.kurtar()
        self.assertEqual((self.repo / 'new_module.py').read_text(), 'local edit\n')
        self.assertTrue(self.k.gunluk.exists())
        self.veri_korundu()

    def test_kalan_git_index_lock_kurtarmayi_guvenli_durdurur(self):
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        lock = self.repo / '.git/index.lock'
        lock.write_text('stale')
        helper = Path(__file__).resolve().parent.parent / 'sunucu/surum_kurtarma.py'
        result = subprocess.run(['/usr/bin/python3', str(helper), '--repo', str(self.repo),
                                 '--venv', str(self.venv), '--durum', str(self.state)],
                                capture_output=True, text=True, timeout=120)
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(lock.exists())
        self.assertTrue(self.k.gunluk.exists())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), target)
        self.veri_korundu()

    def test_islemden_once_varolan_git_kilidi_silinmez(self):
        sid = self.k.olustur()
        lock = self.repo / '.git/index.lock'
        lock.write_text('existing')
        with self.assertRaises(KurtarmaHatasi):
            self.k.gunluk_baslat(sid, self.v1)
        self.assertEqual(lock.read_text(), 'existing')
        self.assertFalse(self.k.gunluk.exists())

    def test_bozuk_gunluk_servis_baslangicini_engeller(self):
        self.k.gunluk.write_text('{broken', encoding='utf-8')
        helper = Path(__file__).resolve().parent.parent / 'sunucu/surum_kurtarma.py'
        result = subprocess.run(['/usr/bin/python3', str(helper), '--repo', str(self.repo),
                                 '--venv', str(self.venv), '--durum', str(self.state)],
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('servis başlatılmayacak', result.stderr)
        self.assertTrue(self.k.gunluk.exists())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
        self.veri_korundu()

    def test_kalici_veri_gitte_izleniyorsa_snapshot_reddedilir(self):
        git(self.repo, 'add', '.env')
        git(self.repo, 'commit', '-qm', 'unsafe')
        with self.assertRaises(KurtarmaHatasi):
            self.k.olustur()
        self.veri_korundu()

    def test_izlenmeyen_dosya_cakismasinda_kurtarma_durur(self):
        sid = self.k.olustur()
        git(self.repo, 'rm', '-q', 'app.py')
        git(self.repo, 'commit', '-qm', 'remove app')
        target = git(self.repo, 'rev-parse', 'HEAD')
        (self.repo / 'app.py').write_text('local untracked content')
        self.k.gunluk_baslat(sid, target)
        with self.assertRaises(KurtarmaHatasi):
            self.k.kurtar()
        self.assertTrue(self.k.gunluk.exists())
        self.assertEqual((self.repo / 'app.py').read_text(), 'local untracked content')
        self.veri_korundu()

    def test_yarida_kesilen_islemden_yeni_surecte_acilis_kurtarmasi(self):
        sid = self.k.olustur()
        target = self.yeni_surum()
        git(self.repo, 'reset', '--hard', self.v1)
        event = multiprocessing.Event()
        child = multiprocessing.Process(target=guncelleme_ornegi,
                                        args=(self.repo, self.venv, self.state, sid, target, event))
        child.start()
        try:
            self.assertTrue(event.wait(30), 'örnek güncelleme paket aşamasına ulaşmadı')
            os.kill(child.pid, signal.SIGKILL)
            child.join(10)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), target)
            helper = Path(__file__).resolve().parent.parent / 'sunucu/surum_kurtarma.py'
            result = subprocess.run(['/usr/bin/python3', str(helper), '--repo', str(self.repo),
                                     '--venv', str(self.venv), '--durum', str(self.state)],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
            value = subprocess.check_output([str(self.venv / 'bin/python'), '-c',
                                             'import ornek_bagimlilik; print(ornek_bagimlilik.VERSION)'], text=True)
            self.assertEqual(value.strip(), 'old')
            self.assertFalse(self.k.gunluk.exists())
            self.veri_korundu()
        finally:
            if child.is_alive():
                child.kill()
                child.join()

    def test_kurtarma_sirasinda_sigkill_sonrasi_yeniden_kurtarilir(self):
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        event = multiprocessing.Event()
        child = multiprocessing.Process(target=yarida_kes,
                                        args=(self.repo, self.venv, self.state, 'venv_ayrildi', event))
        child.start()
        try:
            self.assertTrue(event.wait(30), 'çocuk süreç kritik aşamaya ulaşmadı')
            os.kill(child.pid, signal.SIGKILL)
            child.join(10)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertTrue(self.k.gunluk.exists())
            self.assertFalse(self.venv.exists())
            # Yeni bir Python süreci/nesnesi, açılışta kalıcı günlükten kurtarır.
            fresh = Kurtarma(self.repo, self.venv, self.state)
            helper = Path(__file__).resolve().parent.parent / 'sunucu/surum_kurtarma.py'
            result = subprocess.run(['/usr/bin/python3', str(helper), '--repo', str(self.repo),
                                     '--venv', str(self.venv), '--durum', str(self.state)],
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Yarım işlem kurtarıldı', result.stdout)
            self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
            self.assertEqual(subprocess.check_output([str(self.venv / 'bin/python'), '-c',
                                                    'import ornek_bagimlilik; print(ornek_bagimlilik.VERSION)'],
                                                   text=True).strip(), 'old')
            self.assertFalse(fresh.gunluk.exists())
            self.veri_korundu()
        finally:
            if child.is_alive():
                child.kill()
                child.join()


if __name__ == '__main__':
    unittest.main()
