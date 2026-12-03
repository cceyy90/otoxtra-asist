"""Henüz güvenlik kilidinin arkasındaki aday işlemin yerel entegrasyon testleri.

Sahte yayımlama ve gerçek olmayan Telegram yoktur. Gerçek Git ve venv kullanılır.
Servis başlatma ve gerçek VPS reboot bu testlerin kapsamı değildir.
"""
import json
import multiprocessing
import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
import sys

try:
    from netguard import no_network as _no_network
except ModuleNotFoundError:  # `python -m unittest tests.test_x` (kökten) çağrısı
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from netguard import no_network as _no_network

from sunucu.guncelleme_islemi import GuncellemeIslemi, IslemHatasi
from sunucu.surum_kurtarma import Kurtarma


def git(cwd, *args):
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
           'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid'}
    return subprocess.run(['git', *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def child_update(repo, venv, state, phase, event):
    site = subprocess.check_output([str(venv / 'bin/python'), '-c',
                                    'import sysconfig; print(sysconfig.get_path("purelib"))'], text=True).strip()
    def install():
        (Path(site) / 'localdependency.py').write_text('VERSION = "new"\n')
    def hook(stage):
        if stage == phase:
            event.set()
            signal.pause()
    update = GuncellemeIslemi(repo, venv, state, hook=hook, paket_kur=install, saglik=lambda: None)
    update.uygula()


def child_slow_update(repo, venv, state, ready, release):
    class SlowUpdate(GuncellemeIslemi):
        def _kur(self):
            script = ('import pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text("ready"); '
                      'p=pathlib.Path(sys.argv[2]); '
                      'exec("while not p.exists():\\n time.sleep(0.05)")')
            result = self._run(['/usr/bin/python3', '-c', script, str(ready), str(release)], timeout=60)
            if result.returncode:
                raise IslemHatasi('PAKET_HATASI', result.stdout)
    SlowUpdate(repo, venv, state, saglik=lambda: None).uygula()


class AdayEntegrasyon(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='otx-aday-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / 'origin.git'
        self.source = self.root / 'source'
        self.repo = self.root / 'repo'
        git(self.root, 'init', '--bare', '-q', str(self.remote))
        self.source.mkdir()
        git(self.source, 'init', '-q', '-b', 'main')
        (self.source / 'app.py').write_text('v1\n')
        (self.source / 'requirements.txt').write_text('# v1\n')
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', 'v1')
        git(self.source, 'push', '-q', str(self.remote), 'HEAD:main')
        self.v1 = git(self.source, 'rev-parse', 'HEAD')
        git(self.root, 'clone', '-q', '-b', 'main', str(self.remote), str(self.repo))
        self.venv = self.root / 'venv'
        subprocess.run(['/usr/bin/python3', '-m', 'venv', str(self.venv)], check=True, capture_output=True)
        self.site = Path(subprocess.check_output([str(self.venv / 'bin/python'), '-c',
                            'import sysconfig; print(sysconfig.get_path("purelib"))'], text=True).strip())
        (self.site / 'localdependency.py').write_text('VERSION = "old"\n')
        self.state = self.root / 'state'
        (self.repo / '.env').write_text('SECRET=untouched\n')
        (self.repo / 'data').mkdir()
        (self.repo / 'data/news.json').write_text('{"news": 1}')
        (self.repo / 'queue').mkdir()
        (self.repo / 'queue/pipeline.json').write_text('{"queue": 1}')

    def publish(self, n):
        (self.source / 'app.py').write_text(f'v{n}\n')
        (self.source / 'requirements.txt').write_text(f'# v{n}\n')
        git(self.source, 'add', '.')
        git(self.source, 'commit', '-qm', f'v{n}')
        git(self.source, 'push', '-q', str(self.remote), 'HEAD:main')
        return git(self.source, 'rev-parse', 'HEAD')

    def install(self):
        (self.site / 'localdependency.py').write_text('VERSION = "new"\n')

    def update(self, *, health=lambda: None, hook=None):
        return GuncellemeIslemi(self.repo, self.venv, self.state,
                                 hook=hook, paket_kur=self.install, saglik=health)

    def version(self):
        return (self.site / 'localdependency.py').read_text()

    def assert_data(self):
        self.assertEqual((self.repo / '.env').read_text(), 'SECRET=untouched\n')
        self.assertEqual((self.repo / 'data/news.json').read_text(), '{"news": 1}')
        self.assertEqual((self.repo / 'queue/pipeline.json').read_text(), '{"queue": 1}')

    def boot_recover(self):
        helper = Path(__file__).resolve().parent.parent / 'sunucu/surum_kurtarma.py'
        p = subprocess.run(['/usr/bin/python3', str(helper), '--repo', str(self.repo),
                            '--venv', str(self.venv), '--durum', str(self.state)],
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    @unittest.skipIf(os.environ.get('OTOXTRA_SAGLIK_ICINDE') == '1',
                     'İç içe sağlık izolasyonu desteklenmez; dış entegrasyon testi')
    def test_gercek_saglik_kontrolu_ag_ve_env_yalitiminda_calisir(self):
        (self.source / 'tests').mkdir()
        (self.source / 'tests/test_isolated.py').write_text(
            'import os, pathlib, socket, sys, unittest\n'
            'class T(unittest.TestCase):\n'
            ' def test_isolated(self):\n'
            '  self.assertFalse(pathlib.Path(".env").exists())\n'
            '  self.assertNotIn("SECRET", os.environ)\n'
            '  self.assertTrue(sys.prefix.endswith("venv-ro"))\n'
            '  sock = socket.socket(); sock.bind(("127.0.0.1", 0)); sock.close()\n')
        v2 = self.publish(2)
        update = GuncellemeIslemi(self.repo, self.venv, self.state, paket_kur=self.install)
        self.assertEqual(update.uygula(), ('GUNCELLENDI', 0))
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), v2)
        self.assert_data()

    def test_basarili_guncelleme_ve_geri_al(self):
        v2 = self.publish(2)
        self.assertEqual(self.update().uygula(), ('GUNCELLENDI', 0))
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), v2)
        self.assertEqual(self.version(), 'VERSION = "new"\n')
        k = Kurtarma(self.repo, self.venv, self.state)
        sid = k.onceki_oku()
        self.assertEqual(k.dogrula(sid)['commit'], self.v1)
        self.assertEqual(self.update().uygula(geri_al=True), ('GERI_ALINDI', 0))
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
        self.assertEqual(self.version(), 'VERSION = "old"\n')
        self.assertEqual(k.onceki_oku(), sid)
        self.assertEqual(self.update().uygula(), ('BOZUK_SURUM', 3))
        self.assert_data()

    def test_snapshot_olusturulamazsa_kod_ve_onceden_saklanan_nokta_korunur(self):
        v2 = self.publish(2)
        self.assertEqual(self.update().uygula(), ('GUNCELLENDI', 0))
        previous = Kurtarma(self.repo, self.venv, self.state).onceki_oku()
        self.publish(3)
        with mock.patch.object(Kurtarma, 'olustur', side_effect=OSError('disk full')):
            self.assertEqual(self.update().uygula(), ('SNAPSHOT_HATASI', 3))
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), v2)
        self.assertEqual(Kurtarma(self.repo, self.venv, self.state).onceki_oku(), previous)
        self.assertFalse((self.state / 'islem.json').exists())
        self.assert_data()

    def test_ikinci_guncellemede_saglik_hatasi_onceki_noktayi_korur(self):
        v2 = self.publish(2)
        self.assertEqual(self.update().uygula(), ('GUNCELLENDI', 0))
        k = Kurtarma(self.repo, self.venv, self.state)
        previous = k.onceki_oku()
        self.publish(3)
        def failed():
            raise IslemHatasi('TESTLER_BASARISIZ', 'controlled failure')
        self.assertEqual(self.update(health=failed).uygula(), ('TESTLER_BASARISIZ', 2))
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), v2)
        self.assertEqual(self.version(), 'VERSION = "new"\n')
        self.assertEqual(k.onceki_oku(), previous)
        self.assertFalse(k.gunluk.exists())
        self.assert_data()

    def test_sigkill_kod_ve_paket_asamalari(self):
        v2 = self.publish(2)
        for phase in ('kod_degisti', 'paket_degisti'):
            with self.subTest(phase=phase):
                event = multiprocessing.Event()
                p = multiprocessing.Process(target=child_update,
                                            args=(self.repo, self.venv, self.state, phase, event))
                p.start()
                try:
                    self.assertTrue(event.wait(60), f'{phase} aşamasına ulaşılamadı')
                    os.kill(p.pid, signal.SIGKILL)
                    p.join(10)
                    self.assertEqual(p.exitcode, -signal.SIGKILL)
                    self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), v2)
                    self.assertTrue((self.state / 'islem.json').exists())
                    self.boot_recover()
                    self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
                    self.assertEqual(self.version(), 'VERSION = "old"\n')
                    self.assertFalse((self.state / 'islem.json').exists())
                    self.assert_data()
                finally:
                    if p.is_alive():
                        p.kill()
                        p.join()

    def test_alt_surec_zaman_asimi_grubun_tumunu_durdurur(self):
        pidfile = self.root / 'child.pid'
        script = ('import pathlib,subprocess,sys,time; '
                  'p=subprocess.Popen(["/bin/sleep","90"]); '
                  'pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(90)')
        update = self.update()
        with self.assertRaises(subprocess.TimeoutExpired):
            update._run(['/usr/bin/python3', '-c', script, str(pidfile)], timeout=1)
        pid = int(pidfile.read_text())
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            status = Path(f'/proc/{pid}/status')
            if not status.exists() or '\nState:\tZ' in status.read_text():
                break
            time.sleep(0.05)
        else:
            self.fail('Zaman aşımından sonra paket alt süreci çalışıyor')

    def test_sigkill_sonrasi_cocuk_paket_sureci_kilidi_tutar(self):
        self.publish(2)
        ready, release = self.root / 'ready', self.root / 'release'
        p = multiprocessing.Process(target=child_slow_update,
                                    args=(self.repo, self.venv, self.state, ready, release))
        p.start()
        helper = None
        try:
            deadline = time.monotonic() + 60
            while not ready.exists() and time.monotonic() < deadline and p.is_alive():
                time.sleep(0.05)
            self.assertTrue(ready.exists(), 'Paket alt süreci başlamadı')
            os.kill(p.pid, signal.SIGKILL)
            p.join(10)
            script = Path(__file__).resolve().parent.parent / 'sunucu/surum_kurtarma.py'
            helper = subprocess.Popen(['/usr/bin/python3', str(script), '--repo', str(self.repo),
                                       '--venv', str(self.venv), '--durum', str(self.state)],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.5)
            self.assertIsNone(helper.poll(), 'Alt süreç çalışırken kurtarma kilidi aldı')
            release.write_text('continue')
            stdout, stderr = helper.communicate(timeout=120)
            self.assertEqual(helper.returncode, 0, stdout + stderr)
            self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
            self.assertFalse((self.state / 'islem.json').exists())
            self.assert_data()
        finally:
            release.write_text('continue')
            if p.is_alive():
                p.kill()
                p.join()
            if helper is not None and helper.poll() is None:
                helper.kill()
                helper.communicate()

    def test_ikinci_guncelleme_isaretci_yazilirken_sigkill(self):
        # Gerçek DNS/HTTP çıkışı yok: parent soket katmanı patch'lenir,
        # alt süreçlere PYTHONPATH ile sitecustomize guard enjekte edilir.
        with _no_network():
            v2 = self.publish(2)
            self.assertEqual(self.update().uygula(), ('GUNCELLENDI', 0))
            previous = Kurtarma(self.repo, self.venv, self.state).onceki_oku()
            self.publish(3)
            event = multiprocessing.Event()
            p = multiprocessing.Process(target=child_update,
                                        args=(self.repo, self.venv, self.state, 'onceki_isaretci_yazildi', event))
            p.start()
            try:
                self.assertTrue(event.wait(60))
                os.kill(p.pid, signal.SIGKILL)
                p.join(10)
                self.assertEqual(p.exitcode, -signal.SIGKILL)
                self.boot_recover()
                self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), v2)
                self.assertEqual(Kurtarma(self.repo, self.venv, self.state).onceki_oku(), previous)
                self.assert_data()
            finally:
                if p.is_alive():
                    p.kill()
                    p.join()


if __name__ == '__main__':
    unittest.main()
