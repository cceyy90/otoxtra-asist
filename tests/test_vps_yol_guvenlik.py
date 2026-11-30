"""Dış ağa veya gerçek yayın servislerine erişmeyen yol ve güvenlik kontrolleri."""
import configparser
import fcntl
import subprocess
import os
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

class VpsYolGuvenlik(unittest.TestCase):
    def test_birim_yollari(self):
        for name in ('otoxtra.service', 'otoxtra-ops.service', 'otoxtra-hata.service', 'otoxtra-yedek.service'):
            c = configparser.ConfigParser(strict=False)
            c.read(ROOT / 'sunucu/systemd' / name)
            service = c['Service']
            self.assertEqual(service['User'], 'otoxtra')
            self.assertEqual(service['Group'], 'otoxtra')
            self.assertEqual(service['WorkingDirectory'], '/opt/otoxtra')
            self.assertEqual(service['ExecStartPre'], '/usr/bin/python3 /usr/local/libexec/otoxtra/surum_kurtarma.py')
            self.assertIn('HOME=/var/lib/otoxtra', service.get('Environment', '') if name != 'otoxtra-ops.service' else (ROOT / 'sunucu/systemd' / name).read_text())
            self.assertNotIn('/home/otoxtra', (ROOT / 'sunucu/systemd' / name).read_text())
        for name in ('otoxtra-ops.service', 'otoxtra-hata.service'):
            self.assertIn('/var/lib/otoxtra/venv/bin/python', (ROOT / 'sunucu/systemd' / name).read_text())

    def test_bekleyen_islem_yoksa_ops_baslangici_runner_kilidini_beklemez(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'data').mkdir()
            with (root / 'data/.calisiyor.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                p = subprocess.run(['/usr/bin/python3', str(ROOT / 'sunucu/surum_kurtarma.py'),
                                    '--repo', str(root), '--venv', str(root / 'venv'),
                                    '--durum', str(root / 'state')],
                                   capture_output=True, text=True, timeout=5)
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn('Bekleyen işlem yok', p.stdout)

    def test_adres_degistirmek_kodu_guncellemez(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            remote, source, checkout = root / 'remote.git', root / 'source', root / 'checkout'
            env = {**os.environ, 'GIT_CONFIG_GLOBAL': '/dev/null',
                   'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
                   'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid',
                   'GIT_CONFIG_NOSYSTEM': '1'}
            def git(cwd, *args):
                return subprocess.run(['git', *args], cwd=cwd, env=env, check=True,
                                      capture_output=True, text=True).stdout.strip()
            git(root, 'init', '--bare', '-q', str(remote))
            source.mkdir()
            git(source, 'init', '-q', '-b', 'main')
            (source / 'tracked').write_text('v1')
            git(source, 'add', 'tracked')
            git(source, 'commit', '-qm', 'v1')
            git(source, 'push', '-q', str(remote), 'HEAD:main')
            git(root, 'clone', '-q', '-b', 'main', str(remote), str(checkout))
            (checkout / 'sunucu').mkdir()
            shutil.copy2(ROOT / 'sunucu/adres_degistir.sh', checkout / 'sunucu/adres_degistir.sh')
            old = git(checkout, 'rev-parse', 'HEAD')
            (source / 'tracked').write_text('v2')
            git(source, 'commit', '-qam', 'v2')
            git(source, 'push', '-q', str(remote), 'HEAD:main')
            subprocess.run(['bash', str(checkout / 'sunucu/adres_degistir.sh'), str(remote)],
                           cwd=checkout, env=env, check=True, capture_output=True, text=True)
            self.assertEqual(git(checkout, 'rev-parse', 'HEAD'), old)
            self.assertEqual((checkout / 'tracked').read_text(), 'v1')

    def test_yarim_islemde_yedek_almadan_durur(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'sunucu').mkdir()
            (root / 'data').mkdir()
            shutil.copy2(ROOT / 'sunucu/yedek.sh', root / 'sunucu/yedek.sh')
            (root / '.env').write_text('YEDEK_SIFRESI=test\n')
            state = root / 'state'
            state.mkdir()
            (state / 'islem.json').write_text('pending')
            env = {**os.environ, 'OTOXTRA_GUNCELLEME_DURUMU': str(state)}
            result = subprocess.run(['bash', str(root / 'sunucu/yedek.sh')], cwd=root,
                                    env=env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Yarım güncelleme', result.stderr)
            self.assertFalse((root / 'backups').exists())

    def test_kritik_kurtarma_eksiginde_komutlar_kilitli(self):
        # Kritik kurtarma yardımcısı yoksa her iki komut da kilitli kalmalı.
        with tempfile.TemporaryDirectory() as temp:
            env = {**os.environ, 'OTOXTRA_KURTARICI': str(Path(temp) / 'missing.py'),
                   'OTOXTRA_GUNCELLEME_DURUMU': str(Path(temp) / 'state')}
            for args in ([], ['--geri-al']):
                p = subprocess.run(['bash', str(ROOT / 'sunucu/guncelle.sh'), *args],
                                   capture_output=True, text=True, env=env)
                self.assertEqual(p.returncode, 3)
                self.assertEqual(p.stdout.splitlines()[-1], 'SONUC: KURTARICI_UYUMSUZ')

    def test_kurtarici_eksiginde_iki_komut_da_guvenli_durur(self):
        with tempfile.TemporaryDirectory() as temp:
            env = {**os.environ, 'OTOXTRA_KURTARICI': str(Path(temp) / 'missing.py'),
                   'OTOXTRA_GUNCELLEME_DURUMU': str(Path(temp) / 'state')}
            for args in ([], ['--geri-al']):
                p = subprocess.run(['/usr/bin/python3', '-m', 'sunucu.guncelleme_islemi', *args],
                                   cwd=ROOT, capture_output=True, text=True, env=env)
                self.assertEqual(p.returncode, 3)
                self.assertEqual(p.stdout.splitlines()[-1], 'SONUC: KURTARICI_UYUMSUZ')
                self.assertFalse((Path(temp) / 'state').exists())

if __name__ == '__main__':
    unittest.main()
