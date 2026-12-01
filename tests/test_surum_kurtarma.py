"""Gerçek yerel Git, venv ve SIGKILL kullanan kurtarma çekirdeği testleri.

Her test yalnızca geçici dosyalar kullanır; dış ağ, Telegram ve yayın yoktur.
Üretimdeki /guncelle bu çekirdeğe henüz bağlanmadığı için bu testler onu açmaz.
"""
import contextlib
import hashlib
import io
import json
import multiprocessing
import os
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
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


def bozuk_venv_uret(venv):
    """Yeni ortamı kasıtlı sağlıksız yap: bin/python artık pip çalıştıramaz."""
    python = venv / 'bin/python'
    python.unlink()
    python.write_text('#!/bin/sh\nexit 1\n')
    python.chmod(0o755)


def bozuk_venv_kes(repo, venv, state, phase, event):
    """Yeni ortamı sağlıksız yapıp geri dönüşün istenen fazında kes."""
    def hook(current):
        if current == 'venv_yuklendi':
            bozuk_venv_uret(venv)
        if current == phase:
            event.set()
            signal.pause()
    Kurtarma(repo, venv, state, hook).kurtar()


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

    def artik_yok(self):
        kalan = sorted(p.name for p in self.venv.parent.iterdir()
                       if p.name.startswith('.otoxtra-'))
        self.assertEqual(kalan, [], 'kurtarma artığı kalmamalı')

    def eski_venvler(self):
        return sorted(p for p in self.venv.parent.iterdir()
                      if p.name.startswith('.otoxtra-eski-venv-'))

    def surum_yaz(self):
        return subprocess.check_output([str(self.venv / 'bin/python'), '-c',
                                        'import ornek_bagimlilik; print(ornek_bagimlilik.VERSION)'],
                                       text=True).strip()

    def boot_recover(self):
        helper = Path(__file__).resolve().parent.parent / 'sunucu/surum_kurtarma.py'
        result = subprocess.run(['/usr/bin/python3', str(helper), '--repo', str(self.repo),
                                 '--venv', str(self.venv), '--durum', str(self.state)],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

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

    # ------------------------------------------------------------------ #
    # Güvenlik tamamlama: geri dönüş, kesinti sürekliliği, arşiv denetimi  #
    # ------------------------------------------------------------------ #

    def test_sagliksiz_yeni_ortamda_eski_ortam_guvenle_geri_getirilir(self):
        """Yeni ortam pip check'te başarısızsa ayrılan eski ortam geri gelir.

        Kapsanan hata: yeniden adlandırılan .otoxtra-eski-venv-* geri
        getirilmeden bırakılıyor ve bozuk yeni ortam canonical yolda kalıyordu.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        (self.site / 'isaret.txt').write_text('eski ortam\n')

        def hook(current):
            if current == 'venv_yuklendi':
                bozuk_venv_uret(self.venv)

        k = Kurtarma(self.repo, self.venv, self.state, hook)
        for deneme in (1, 2):
            with self.subTest(deneme=deneme), self.assertRaises(KurtarmaHatasi) as cm:
                k.kurtar()
            self.assertIn('eski ortam geri getirildi', str(cm.exception))
            self.assertEqual(self.surum_yaz(), 'new')
            self.assertEqual((self.site / 'isaret.txt').read_text(), 'eski ortam\n')
            self.assertTrue(self.k.gunluk.exists())
            self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
            self.artik_yok()
        # Ortam düzeldiğinde kurtarma yeniden denenip tamamlanabilir.
        self.assertTrue(Kurtarma(self.repo, self.venv, self.state).kurtar())
        self.assertEqual(self.surum_yaz(), 'old')
        self.assertFalse((self.site / 'isaret.txt').exists())
        self.assertFalse(self.k.gunluk.exists())
        self.artik_yok()
        self.veri_korundu()

    def test_geri_getirme_sigkill_sonrasi_acilista_devam_edebilir(self):
        """Geri dönüş ortasında SIGKILL olursa sonraki açılış güvenle devam eder.

        Kapsanan hata: eski ortam silindikten sonra yeni ortam henüz yerine
        getirilmeden kesilirse sistemin ortamsız kalması.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        (self.site / 'isaret.txt').write_text('eski ortam\n')
        event = multiprocessing.Event()
        child = multiprocessing.Process(target=bozuk_venv_kes,
                                        args=(self.repo, self.venv, self.state,
                                              'venv_geri_aliniyor', event))
        child.start()
        try:
            self.assertTrue(event.wait(30), 'geri dönüş fazına ulaşılamadı')
            os.kill(child.pid, signal.SIGKILL)
            child.join(10)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertTrue(self.k.gunluk.exists())
            self.boot_recover()
            self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
            self.assertEqual(self.surum_yaz(), 'old')
            self.assertFalse((self.site / 'isaret.txt').exists())
            self.assertFalse(self.k.gunluk.exists())
            self.artik_yok()
            self.veri_korundu()
        finally:
            if child.is_alive():
                child.kill()
                child.join()

    def test_saglik_hatasi_sigkill_sonrasi_yeni_ortam_eski_yerine_gecmez(self):
        """Sağlık hatası kesilirse yeni ortam eski ortam sanılmaz.

        Kapsanan hata: yarım kalmış denemede yerindeki (bozuk) yeni ortam ile
        kayıtlı eski ortamın karıştırılması; artıkların sahipsiz kalması.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        (self.site / 'isaret.txt').write_text('eski ortam\n')
        event = multiprocessing.Event()
        child = multiprocessing.Process(target=bozuk_venv_kes,
                                        args=(self.repo, self.venv, self.state,
                                              'venv_sagliksiz', event))
        child.start()
        try:
            self.assertTrue(event.wait(30), 'sağlık hatası fazına ulaşılamadı')
            os.kill(child.pid, signal.SIGKILL)
            child.join(10)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertEqual((self.venv / 'bin/python').read_text(), '#!/bin/sh\nexit 1\n')
            kayit = json.loads(self.k.gunluk.read_text(encoding='utf-8'))
            eski = self.eski_venvler()
            self.assertEqual([p.name for p in eski],
                             ['.otoxtra-eski-venv-' + kayit['eski_venv']])
            rel = self.site.relative_to(self.venv)
            self.assertEqual((eski[0] / rel / 'isaret.txt').read_text(), 'eski ortam\n')
            self.boot_recover()
            self.assertTrue((self.venv / 'bin/python').is_symlink())
            self.assertEqual(self.surum_yaz(), 'old')
            self.assertFalse((self.site / 'isaret.txt').exists())
            self.assertFalse(self.k.gunluk.exists())
            self.artik_yok()
            self.veri_korundu()
        finally:
            if child.is_alive():
                child.kill()
                child.join()

    def test_yarim_kurtarmada_eski_venv_kayitli_ve_sahipsiz_kalmaz(self):
        """Yarım kurtarmada eski venv günlükteki adıyla durur ve temizlenir.

        Kapsanan hata: kesilen her denemenin yeni bir .otoxtra-eski-venv-*
        adı üretmesi; önceki denemelerin ortamının sahipsiz kalması.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        (self.site / 'isaret.txt').write_text('eski ortam\n')
        event = multiprocessing.Event()
        child = multiprocessing.Process(target=yarida_kes,
                                        args=(self.repo, self.venv, self.state,
                                              'venv_ayrildi', event))
        child.start()
        try:
            self.assertTrue(event.wait(30), 'venv_ayrildi fazına ulaşılamadı')
            os.kill(child.pid, signal.SIGKILL)
            child.join(10)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertFalse(self.venv.exists())
            self.assertTrue(any(p.name.startswith('.otoxtra-restore-')
                                for p in self.venv.parent.iterdir()))
            kayit = json.loads(self.k.gunluk.read_text(encoding='utf-8'))
            self.assertTrue(re.fullmatch(r'[a-f0-9]{32}', kayit['eski_venv']))
            eski = self.eski_venvler()
            self.assertEqual([p.name for p in eski],
                             ['.otoxtra-eski-venv-' + kayit['eski_venv']])
            rel = self.site.relative_to(self.venv)
            self.assertEqual((eski[0] / rel / 'isaret.txt').read_text(), 'eski ortam\n')
            self.boot_recover()
            self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
            self.assertEqual(self.surum_yaz(), 'old')
            self.assertFalse(eski[0].exists())
            self.assertFalse((self.site / 'isaret.txt').exists())
            self.assertFalse(self.k.gunluk.exists())
            self.artik_yok()
            self.veri_korundu()
        finally:
            if child.is_alive():
                child.kill()
                child.join()

    def test_yeni_ortam_eski_ortam_yerine_gecmez(self):
        """Yerindeki yeni ortam, eski ortam sanılıp geri getirilmez.

        Kapsanan hata: venv_yuklendi sonrası kesilen denemede yerindeki
        snapshot ortamının silinip yanlışlıkla eski ortamın getirilmesi.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        (self.site / 'isaret.txt').write_text('eski ortam\n')
        event = multiprocessing.Event()
        child = multiprocessing.Process(target=yarida_kes,
                                        args=(self.repo, self.venv, self.state,
                                              'venv_yuklendi', event))
        child.start()
        try:
            self.assertTrue(event.wait(30), 'venv_yuklendi fazına ulaşılamadı')
            os.kill(child.pid, signal.SIGKILL)
            child.join(10)
            self.assertEqual(child.exitcode, -signal.SIGKILL)
            self.assertEqual(self.surum_yaz(), 'old')
            kayit = json.loads(self.k.gunluk.read_text(encoding='utf-8'))
            eski = self.eski_venvler()
            self.assertEqual([p.name for p in eski],
                             ['.otoxtra-eski-venv-' + kayit['eski_venv']])
            rel = self.site.relative_to(self.venv)
            self.assertEqual((eski[0] / rel / 'isaret.txt').read_text(), 'eski ortam\n')
            self.boot_recover()
            self.assertEqual(self.surum_yaz(), 'old')
            self.assertFalse((self.site / 'isaret.txt').exists())
            self.assertFalse(self.k.gunluk.exists())
            self.artik_yok()
            self.veri_korundu()
        finally:
            if child.is_alive():
                child.kill()
                child.join()

    def test_gunlukteki_eski_venv_adi_yol_gecisi_reddedilir(self):
        """Günlükteki eski ortam adı yalnızca tek parça hex olabilir.

        Kapsanan hata: günlükteki adın yola açılarak venv'in istenilen
        yola taşınabilmesi (yol geçişi).
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        kayit = json.loads(self.k.gunluk.read_text(encoding='utf-8'))
        self.assertTrue(re.fullmatch(r'[a-f0-9]{32}', kayit['eski_venv']))
        for bozuk in ('../../kacis', 'Z' * 32, 'kisa', 'ab/cd' + 'e' * 28):
            with self.subTest(bozuk=bozuk):
                veri = json.loads(self.k.gunluk.read_text(encoding='utf-8'))
                veri['eski_venv'] = bozuk
                self.k.gunluk.write_text(json.dumps(veri), encoding='utf-8')
                with self.assertRaises(KurtarmaHatasi):
                    self.k.kurtar()
                self.assertTrue(self.k.gunluk.exists())
                self.assertTrue(self.venv.exists())
                self.assertFalse((self.root / 'kacis').exists())
                self.artik_yok()
        self.veri_korundu()

    def test_geri_getirilecek_eski_ortam_yoksa_guvenli_durur(self):
        """Eski ortam geri getirilemeyecek durumdaysa net hatayla durulur.

        Kapsanan hata: geri dönüş hedefi yokken silme veya taşıma denenmesi.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        shutil.rmtree(self.venv)

        def hook(current):
            if current == 'venv_yuklendi':
                bozuk_venv_uret(self.venv)

        with self.assertRaises(KurtarmaHatasi) as cm:
            Kurtarma(self.repo, self.venv, self.state, hook).kurtar()
        self.assertIn('Eski sanal ortam yok', str(cm.exception))
        self.assertTrue(self.k.gunluk.exists())
        self.assertTrue(self.venv.exists())
        self.artik_yok()

    def test_bozuk_arsiv_snapshot_dogrulamasinda_durdurulur(self):
        """Takma adla sembolik bağ içeren arşiv doğrulamada durur.

        Kapsanan hata: venv arşivinde sembolik bağ üzerinden kök dışına
        yazma; hash güncellense bile _arsiv_denetle çıkarmadan önce durdurur.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        disari = self.root / 'kacis.txt'
        arsiv = self.k.snapshotlar / sid / 'venv.tar.gz'
        with tarfile.open(arsiv, 'w:gz') as tar:
            kok = tarfile.TarInfo('venv')
            kok.type = tarfile.DIRTYPE
            tar.addfile(kok)
            lnk = tarfile.TarInfo('venv/./lnk')
            lnk.type = tarfile.SYMTYPE
            lnk.linkname = str(disari)
            tar.addfile(lnk)
            veri = b'PWNED\n'
            dosya = tarfile.TarInfo('venv/lnk')
            dosya.type = tarfile.REGTYPE
            dosya.size = len(veri)
            tar.addfile(dosya, io.BytesIO(veri))
        manifest = self.k.snapshotlar / sid / 'manifest.json'
        meta = json.loads(manifest.read_text(encoding='utf-8'))
        meta['venv_sha256'] = hashlib.sha256(arsiv.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(meta, sort_keys=True) + '\n', encoding='utf-8')
        with self.assertRaises(KurtarmaHatasi):
            self.k.kurtar()
        self.assertFalse(disari.exists())
        self.assertTrue(self.k.gunluk.exists())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), target)
        self.assertTrue(self.venv.exists())
        self.veri_korundu()
    def test_kayit_disi_eski_venvler_korunur_ve_raporlanir(self):
        """Kayıt dışı eski ortamlar silinmez; korunur ve uyarı raporlanır.

        Kapsanan hata: temizliğin eşleşen bütün .otoxtra-eski-venv-*
        dizinlerini silip kayıt dışı ortamları yok etmesi.
        """
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        kayit_ad = '.otoxtra-eski-venv-' + json.loads(
            self.k.gunluk.read_text(encoding='utf-8'))['eski_venv']
        yabanci = self.venv.parent / ('.otoxtra-eski-venv-' + 'f' * 32)
        (yabanci / 'lib').mkdir(parents=True)
        (yabanci / 'isaret.txt').write_text('koru beni\n')
        hafiza = io.StringIO()
        with contextlib.redirect_stderr(hafiza):
            self.assertTrue(self.k.kurtar())
        self.assertEqual(self.surum_yaz(), 'old')
        self.assertFalse(self.k.gunluk.exists())
        # Günlüğe kayıtlı eski ortam temizlendi...
        self.assertFalse((self.venv.parent / kayit_ad).exists())
        # ...kayıt dışı olan korundu ve raporlandı.
        self.assertTrue(yabanci.exists())
        self.assertEqual((yabanci / 'isaret.txt').read_text(), 'koru beni\n')
        self.assertIn(yabanci.name, hafiza.getvalue())
        self.assertEqual([p.name for p in self.eski_venvler()], [yabanci.name])
        self.veri_korundu()

    def test_kayit_disi_eski_venv_geri_donusumde_korunur(self):
        """Geri dönüş yolunda da kayıt dışı eski ortamlar silinmez."""
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        self.k.asama_yaz('paket')
        (self.site / 'ornek_bagimlilik/__init__.py').write_text('VERSION = "new"\n')
        (self.site / 'isaret.txt').write_text('eski ortam\n')
        yabanci = self.venv.parent / ('.otoxtra-eski-venv-' + 'e' * 32)
        yabanci.mkdir()
        (yabanci / 'isaret.txt').write_text('koru beni\n')

        def hook(current):
            if current == 'venv_yuklendi':
                bozuk_venv_uret(self.venv)

        hafiza = io.StringIO()
        k = Kurtarma(self.repo, self.venv, self.state, hook)
        with contextlib.redirect_stderr(hafiza), self.assertRaises(KurtarmaHatasi):
            k.kurtar()
        # Kayıtlı eski ortam geri getirildi; kayıt dışı olan korunup raporlandı.
        self.assertEqual((self.site / 'isaret.txt').read_text(), 'eski ortam\n')
        self.assertTrue(yabanci.exists())
        self.assertEqual((yabanci / 'isaret.txt').read_text(), 'koru beni\n')
        self.assertIn(yabanci.name, hafiza.getvalue())
        self.assertTrue(self.k.gunluk.exists())
        self.veri_korundu()


def _uye(ad, tur, bag=None, veri=None):
    uye = tarfile.TarInfo(ad)
    uye.type = tur
    if tur in (tarfile.SYMTYPE, tarfile.LNKTYPE):
        uye.linkname = bag
    if tur == tarfile.DIRTYPE:
        uye.mode = 0o755
    if veri is not None:
        uye.size = len(veri)
    return uye


class ArsivDenetimTestleri(unittest.TestCase):
    """_arsiv_denetle yol geçişi ve sembolik bağ denetimleri."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='otx-arsiv-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.disari = self.root / 'disari.txt'

    def arsiv_uret(self, *uyeler, kok=True):
        yol = self.root / 'test.tar.gz'
        with tarfile.open(yol, 'w:gz') as tar:
            if kok:
                k = tarfile.TarInfo('venv')
                k.type = tarfile.DIRTYPE
                tar.addfile(k)
            for uye in uyeler:
                if uye.size:
                    tar.addfile(uye, io.BytesIO(b'PWNED\n'))
                else:
                    tar.addfile(uye)
        return yol

    def denetle(self, yol):
        with tarfile.open(yol, 'r:gz') as tar:
            Kurtarma._arsiv_denetle(tar)

    def test_takma_adli_semliik_bag_disari_yazamiyor(self):
        """venv/./lnk sembolik bağı + venv/lnk dosyası kök dışına yazardı.

        Kapsanan hata: ham adların yinelenen sanılmaması; sembolik bağ
        açıldıktan sonra aynı yola yazılarak dışarı yazma.
        """
        yol = self.arsiv_uret(
            _uye('venv/./lnk', tarfile.SYMTYPE, bag=str(self.disari)),
            _uye('venv/lnk', tarfile.REGTYPE, veri=b'PWNED\n'))
        # Kanıt: denetimsiz çıkarma gerçekten kök dışına yazar.
        st = self.root / 'st'
        st.mkdir()
        with tarfile.open(yol, 'r:gz') as tar:
            tar.extractall(st)
        self.assertEqual(self.disari.read_text(), 'PWNED\n')
        self.disari.unlink()
        with self.assertRaises(KurtarmaHatasi):
            self.denetle(yol)
        self.assertFalse(self.disari.exists())

    def test_takma_adli_yinelenen_yol_kapatildi(self):
        """venv/x/ ile venx/x aynı yola açılır; biri sembolik bağ olamaz."""
        yol = self.arsiv_uret(
            _uye('venv/x/', tarfile.SYMTYPE, bag=str(self.disari)),
            _uye('venv/x', tarfile.REGTYPE, veri=b'PWNED\n'))
        with self.assertRaises(KurtarmaHatasi):
            self.denetle(yol)
        self.assertFalse(self.disari.exists())

    def test_gercek_venv_baglanti_yapisi_kabul_edilir(self):
        """Gerçek venv arşivindeki bağıl ve mutlak sembolik bağlar geçerlidir."""
        yol = self.arsiv_uret(
            _uye('venv/bin', tarfile.DIRTYPE),
            _uye('venv/bin/python', tarfile.SYMTYPE, bag='python3'),
            _uye('venv/bin/python3', tarfile.SYMTYPE, bag='/usr/bin/python3'),
            _uye('venv/bin/python3.11', tarfile.SYMTYPE, bag='python3'),
            _uye('venv/bin/activate', tarfile.REGTYPE, veri=b'#\n'),
            _uye('venv/lib', tarfile.DIRTYPE),
            _uye('venv/lib64', tarfile.SYMTYPE, bag='lib'),
            _uye('venv/lib/x.py', tarfile.REGTYPE, veri=b'pass\n'))
        self.denetle(yol)

    def test_semliik_bag_icinden_gecen_uye_reddedilir(self):
        """Sembolik bağın altına yazan üye reddedilir."""
        yol = self.arsiv_uret(
            _uye('venv/lnk', tarfile.SYMTYPE, bag=str(self.root)),
            _uye('venv/lnk/disari.txt', tarfile.REGTYPE, veri=b'PWNED\n'))
        with self.assertRaises(KurtarmaHatasi):
            self.denetle(yol)
        self.assertFalse(self.disari.exists())

    def test_bag_hedefi_kok_disina_cikamaz(self):
        """Bağıl sembolik bağ hedefleri venv kökü içinde kalmalı.

        Kapsanan hata: '..' ile kök dışına çıkan hedeflerin (ör. kalıcı
        veriye veya sistem yollarına) kabul edilmesi.
        """
        for hedef in ('../../etc', '../..', 'python3/../../..'):
            with self.subTest(hedef=hedef):
                yol = self.arsiv_uret(_uye('venv/bin/x', tarfile.SYMTYPE, bag=hedef))
                with self.assertRaises(KurtarmaHatasi):
                    self.denetle(yol)
        # Kontrol: kök içindeki bağıl hedefler geçerli.
        yol = self.arsiv_uret(
            _uye('venv/lib', tarfile.DIRTYPE),
            _uye('venv/bin', tarfile.DIRTYPE),
            _uye('venv/bin/x', tarfile.SYMTYPE, bag='../lib/y'))
        self.denetle(yol)

    def test_bag_zinciri_dongusu_reddedilir(self):
        """Döngüsel sembolik bağ zincirleri güvenli değildir."""
        yol = self.arsiv_uret(
            _uye('venv/a', tarfile.SYMTYPE, bag='b'),
            _uye('venv/b', tarfile.SYMTYPE, bag='a'))
        with self.assertRaises(KurtarmaHatasi):
            self.denetle(yol)
        yol = self.arsiv_uret(_uye('venv/c', tarfile.SYMTYPE, bag='c'))
        with self.assertRaises(KurtarmaHatasi):
            self.denetle(yol)

    def test_bag_zinciri_ara_atlamada_kok_disina_cikamaz(self):
        """Zincirin ortasından dışarı çıkmak tehlikelidir; sonu çıkabilir.

        Kapsanan hata: tek başına geçerli mutlak bağın (venv/a -> /etc)
        başka bir hedefin ara atlamasından geçilerek kök dışına yazılması
        (venv/b -> a/passwd = /etc/passwd).
        """
        yol = self.arsiv_uret(
            _uye('venv/a', tarfile.SYMTYPE, bag='/etc'),
            _uye('venv/b', tarfile.SYMTYPE, bag='a/passwd'))
        with self.assertRaises(KurtarmaHatasi):
            self.denetle(yol)

    def test_mutlak_bag_hedefleri_topluca_reddedilmez(self):
        """Gerçek venv yorumlayıcı zinciri geçerli kalmalı."""
        yol = self.arsiv_uret(
            _uye('venv/bin', tarfile.DIRTYPE),
            _uye('venv/bin/python3', tarfile.SYMTYPE, bag='/usr/bin/python3'),
            _uye('venv/bin/python', tarfile.SYMTYPE, bag='python3'))
        self.denetle(yol)

    def test_tehlikeli_bag_hedefleri_reddedilir(self):
        vakalar = {
            'boş hedef': '',
            'gizlenmiş mutlak kaçış': '/usr/bin/../../etc/passwd',
        }
        for ad, hedef in vakalar.items():
            with self.subTest(vaka=ad):
                yol = self.arsiv_uret(_uye('venv/x', tarfile.SYMTYPE, bag=hedef))
                with self.assertRaises(KurtarmaHatasi):
                    self.denetle(yol)

    def test_kok_icinde_bag_zinciri_kabul_edilir(self):
        """Kök içindeki ara atlamalar (lib64 -> lib gibi) geçerli kalmalı."""
        yol = self.arsiv_uret(
            _uye('venv/lib', tarfile.DIRTYPE),
            _uye('venv/lib64', tarfile.SYMTYPE, bag='lib'),
            _uye('venv/ust', tarfile.SYMTYPE, bag='lib64/dosya'))
        self.denetle(yol)

    def test_kotu_niyetli_yol_ve_turler_reddedilir(self):
        vakalar = {
            'mutlak yol': ([_uye('/etc/crontab', tarfile.REGTYPE, veri=b'x\n')], True),
            'üst dizin': ([_uye('venv/../../kacis', tarfile.REGTYPE, veri=b'x\n')], True),
            'kök dışı': ([_uye('other/f', tarfile.REGTYPE, veri=b'x\n')], True),
            'bağ dosyası': ([_uye('venv/lnk', tarfile.LNKTYPE, bag='venv')], True),
            'fifo': ([_uye('venv/fifo', tarfile.FIFOTYPE)], True),
            'kök dizin yok': ([_uye('venv/f', tarfile.REGTYPE, veri=b'x\n')], False),
        }
        for ad, (uyeler, kok) in vakalar.items():
            with self.subTest(vaka=ad):
                yol = self.arsiv_uret(*uyeler, kok=kok)
                with self.assertRaises(KurtarmaHatasi):
                    self.denetle(yol)
        self.assertFalse((self.root / 'kacis').exists())


class IndexLockGuvenlikTestleri(unittest.TestCase):
    """index.lock yeni davranışı: aktif kilide ASLA dokunulmaz; yalnızca
    sahipsizliği kanıtlanan kilit silinmeden karantinaya alınır ve raporlanır.

    Mevcut testler (taze kilit = dur) aynen geçerlidir; bu sınıf yeni
    davranışı AYRICA test eder.
    """

    def setUp(self):
        # KurtarmaTestleri ile aynı geçici kurulum (ayrı kod yok).
        KurtarmaTestleri.setUp(self)
        self.yeni_surum = lambda: KurtarmaTestleri.yeni_surum(self)
        self.veri_korundu = lambda: KurtarmaTestleri.veri_korundu(self)

    def _yardimci_calistir(self):
        helper = Path(__file__).resolve().parent.parent / 'sunucu' / 'surum_kurtarma.py'
        return subprocess.run(
            ['/usr/bin/python3', str(helper), '--repo', str(self.repo),
             '--venv', str(self.venv), '--durum', str(self.state)],
            capture_output=True, text=True, timeout=120)

    @staticmethod
    def _yaslandir(lock: Path, saniye: int = 3600) -> None:
        eski = time.time() - saniye
        os.utime(lock, (eski, eski))

    def test_sahipsiz_eski_index_lock_karantinaya_alinir_ve_kurtarma_tamamlanir(self):
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        lock = self.repo / '.git/index.lock'
        lock.write_text('stale-lock')
        self._yaslandir(lock)
        sonuc = self._yardimci_calistir()
        self.assertEqual(sonuc.returncode, 0, sonuc.stdout + sonuc.stderr)
        self.assertIn('karantina', (sonuc.stdout + sonuc.stderr).lower())
        self.assertFalse(lock.exists())
        karantina = sorted((self.repo / '.git').glob('index.lock.kurtarma-*'))
        self.assertEqual(len(karantina), 1, 'kilit silinmedi, karantinaya alınmalı')
        self.assertEqual(karantina[0].read_text(), 'stale-lock')
        self.assertFalse(self.k.gunluk.exists())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), self.v1)
        KurtarmaTestleri.veri_korundu(self)

    def test_sahipsiz_eski_index_lock_yeni_islemi_engellemez(self):
        lock = self.repo / '.git/index.lock'
        lock.write_text('eski-kilit')
        self._yaslandir(lock)
        sid = self.k.olustur()
        self.k.gunluk_baslat(sid, self.v1)  # fırlatmamalı
        self.assertFalse(lock.exists())
        karantina = sorted((self.repo / '.git').glob('index.lock.kurtarma-*'))
        self.assertEqual(len(karantina), 1)
        self.assertEqual(karantina[0].read_text(), 'eski-kilit')
        self.assertTrue(self.k.gunluk.exists())
        KurtarmaTestleri.veri_korundu(self)

    def test_canli_git_islemi_varken_index_locka_dokunulmaz(self):
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        lock = self.repo / '.git/index.lock'
        lock.write_text('canli-kilit')
        self._yaslandir(lock)
        surec = subprocess.Popen(['/usr/bin/git', 'hash-object', '--stdin'],
                                 cwd=self.repo, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: (surec.kill(), surec.wait()))
        time.sleep(0.5)
        with self.assertRaises(KurtarmaHatasi):
            self.k.kurtar()
        self.assertEqual(lock.read_text(), 'canli-kilit')  # dokunulmadı
        self.assertEqual(list((self.repo / '.git').glob('index.lock.kurtarma-*')), [])
        self.assertTrue(self.k.gunluk.exists())
        self.assertEqual(git(self.repo, 'rev-parse', 'HEAD'), target)  # geri alınmadı
        KurtarmaTestleri.veri_korundu(self)

    def test_kilidi_acik_tutan_surec_varken_index_locka_dokunulmaz(self):
        sid = self.k.olustur()
        target = self.yeni_surum()
        self.k.gunluk_baslat(sid, target)
        lock = self.repo / '.git/index.lock'
        lock.write_text('acik-kilit')
        self._yaslandir(lock)
        tutucu = subprocess.Popen(
            ['/usr/bin/python3', '-c',
             'import os, sys, time; os.open(sys.argv[1], os.O_RDONLY); time.sleep(60)',
             str(lock)])
        self.addCleanup(lambda: (tutucu.kill(), tutucu.wait()))
        time.sleep(0.5)
        with self.assertRaises(KurtarmaHatasi):
            self.k.kurtar()
        self.assertEqual(lock.read_text(), 'acik-kilit')  # dokunulmadı
        self.assertEqual(list((self.repo / '.git').glob('index.lock.kurtarma-*')), [])
        KurtarmaTestleri.veri_korundu(self)


if __name__ == '__main__':
    unittest.main()
