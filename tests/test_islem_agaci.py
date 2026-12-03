"""Gerçek PID/session/flock ile timeout regresyonları; yalnız geçici kurulumlar."""
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from core import ops_bot
from sunucu.islem_agaci import komut_agaci
from sunucu.guncelleme_islemi import GuncellemeIslemi

# Her iki süreç de kilit FD'sini tutar; torun setsid ile grup dışına çıkar.
TREE = r'''
import fcntl, os, pathlib, signal, sys, time
root = pathlib.Path(sys.argv[1])
fd = os.open(root/'lock', os.O_WRONLY | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
os.set_inheritable(fd, True)
(root/'inode').write_text(str(os.fstat(fd).st_ino))
(root/'parent').write_text(str(os.getpid()))
child = os.fork()
if child == 0:
    os.setsid()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (root/'grandchild').write_text(str(os.getpid()))
    while True: time.sleep(0.02)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
while True: time.sleep(0.02)
'''


class IslemAgaciTestleri(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='otx-agac-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root/'sunucu').mkdir()
        (self.root/'tree.py').write_text(TREE)
        (self.root/'sunucu/guncelle.sh').write_text(
            'exec /usr/bin/python3 "'+str(self.root/'tree.py')+'" "'+str(self.root)+'"\n')
        self.addCleanup(self.emergency_cleanup)

    @staticmethod
    def finish(process):
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)

    def emergency_cleanup(self):
        for name in ('parent', 'grandchild'):
            try:
                pid = int((self.root/name).read_text())
                if str(self.root).encode() in Path('/proc/%d/cmdline' % pid).read_bytes():
                    os.kill(pid, signal.SIGKILL)
            except (FileNotFoundError, ProcessLookupError):
                pass

    def ready(self, timeout=10):
        deadline = time.monotonic()+timeout
        while time.monotonic()<deadline:
            if (self.root/'grandchild').exists():
                return
            time.sleep(0.01)
        self.fail('test süreçleri hazır olmadı')

    def assert_clean(self):
        for name in ('parent', 'grandchild'):
            pid = int((self.root/name).read_text())
            self.assertFalse(Path('/proc/%d'%pid).exists(), (name, pid))
        fd = os.open(self.root/'lock', os.O_WRONLY)
        try:
            self.assertEqual(os.fstat(fd).st_ino, int((self.root/'inode').read_text()))
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_dis_ops_timeout_setsid_torun_ve_kilit(self):
        for _ in range(2):
            with mock.patch.object(ops_bot, '_ROOT', self.root), mock.patch.object(ops_bot, 'GUNCELLEME_ZAMAN_ASIMI', 0.5):
                self.assertEqual(ops_bot._betik_calistir([]), (124, 'SONUC: ZAMAN_ASIMI'))
            self.assert_clean()

    def test_inner_timeout_cleans_before_return(self):
        update = GuncellemeIslemi(self.root, self.root/'venv', self.root/'state')
        with self.assertRaises(subprocess.TimeoutExpired):
            update._run(['/usr/bin/python3', str(self.root/'tree.py'), str(self.root)], timeout=0.5)
        self.assert_clean()

    def test_repeated_cancel_and_sigkill_escalation(self):
        p = subprocess.Popen(komut_agaci(['/usr/bin/python3', str(self.root/'tree.py'), str(self.root)], 30, 0.2))
        self.addCleanup(self.finish, p)
        self.ready()
        p.send_signal(signal.SIGTERM)
        time.sleep(0.03)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=10),124)
        self.assert_clean()

    def test_success_and_already_exited_child(self):
        for code in (0,7):
            p=subprocess.run(komut_agaci(['/usr/bin/python3','-c','raise SystemExit(%d)'%code],10,0.1),timeout=10)
            self.assertEqual(p.returncode,code)

    def test_normal_exit_does_not_leave_daemon(self):
        script = TREE
        # Ana çocuk, torun hazır olduktan sonra doğal olarak çıkar.
        script = script.rsplit('while True: time.sleep(0.02)',1)[0] + "while not (root/'grandchild').exists(): time.sleep(0.01)\n"
        p=subprocess.run(komut_agaci(['/usr/bin/python3','-c',script,str(self.root)],10,0.1),timeout=10)
        self.assertEqual(p.returncode,125)
        self.assert_clean()

    def test_recovery_lock_and_second_update(self):
        p=subprocess.Popen(komut_agaci(['/usr/bin/python3',str(self.root/'tree.py'),str(self.root)],0.5,0.1))
        self.ready()
        update=GuncellemeIslemi(self.root,self.root/'venv',self.root/'state')
        # Aynı inode, gerçek üretim yoluna değil geçici fixture'a ait.
        (self.root/'data').mkdir()
        os.link(self.root/'lock', self.root/'data/.calisiyor.lock')
        self.assertEqual(update.uygula(),('BOT_CALISIYOR',75))
        self.assertEqual(p.wait(timeout=10),124)
        self.assert_clean()
        fd=update._kilit_al()  # Kurtarmanın alacağı gerçek ortak kilit.
        try:
            self.assertEqual(GuncellemeIslemi(self.root,self.root/'venv',self.root/'state').uygula(),('BOT_CALISIYOR',75))
        finally:
            os.close(fd)
        fd=update._kilit_al()
        os.close(fd)

    def test_parent_death_still_cleans(self):
        script = 'import subprocess,time; from sunucu.islem_agaci import komut_agaci; subprocess.Popen(komut_agaci(%r,30,0.1)); time.sleep(60)' % ['/usr/bin/python3',str(self.root/'tree.py'),str(self.root)]
        parent=subprocess.Popen([sys.executable,'-c',script])
        self.addCleanup(self.finish, parent)
        self.ready()
        parent.kill();parent.wait(timeout=10)
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            pid=int((self.root/'grandchild').read_text())
            if not Path('/proc/%d'%pid).exists():break
            time.sleep(0.02)
        self.assert_clean()

    @unittest.skipIf(os.environ.get('OTOXTRA_SAGLIK_ICINDE') == '1',
                     'Gerçek güncelleme/iptal/kurtarma zinciri dış entegrasyon koşusuna aittir')
    def test_real_update_cancel_then_serial_recovery(self):
        self._update_then_serial_recovery()

    @unittest.skipIf(os.environ.get('OTOXTRA_SAGLIK_ICINDE') == '1',
                     'Gerçek güncelleme/bekçi ölümü/kurtarma dış entegrasyon koşusuna aittir')
    def test_inner_guard_death_defers_recovery_until_outer_cleanup(self):
        self._update_then_serial_recovery(bekci_kaybi=True)

    def _update_then_serial_recovery(self, bekci_kaybi=False):
        from tests.test_guncelleme_aday import AdayEntegrasyon, git
        fixture = AdayEntegrasyon()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.publish(2)
        # _run FD'yi devreder; torun ayrı session'a geçse bile aynı flock'u tutar.
        payload = TREE.replace("fd = os.open(root/'lock', os.O_WRONLY | os.O_CREAT, 0o600)\nfcntl.flock(fd, fcntl.LOCK_EX)", "fd = int(sys.argv[2])")
        if bekci_kaybi:
            payload = payload.replace("child = os.fork()", "os.close(1); os.close(2)\nchild = os.fork()")
            payload = payload.rsplit('while True: time.sleep(0.02)', 1)[0] + (
                "while not (root/'grandchild').exists(): time.sleep(0.01)\n"
                "os.kill(os.getppid(), signal.SIGKILL)\n"
                "while True: time.sleep(0.02)\n")
        (self.root/'inherited.py').write_text(payload)
        source_root = str(Path(__file__).resolve().parent.parent)
        driver = '''
import sys, json, os
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from sunucu.guncelleme_islemi import GuncellemeIslemi, IslemHatasi
u=GuncellemeIslemi(Path(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]))
def install():
    Path(sys.argv[5]).write_text('VERSION = "new"\\n')
    result=u._run(['/usr/bin/python3',sys.argv[6],sys.argv[7],str(u.fd)],timeout=60)
    Path(sys.argv[7], 'ordinary-return').touch()
    if result.returncode:
        raise IslemHatasi('PAKET_HATASI', 'test komut hatası')
def hook(stage):
    if stage=='kod_geri_yuklendi':
        Path(sys.argv[7], 'inline-recovery').touch()
u.hook=hook
u.paket_kur_hook=install
u.saglik_hook=lambda:None
result=u.uygula()
root=Path(sys.argv[7])
(root/'updater-result').write_text(json.dumps({
    'result':result,
    'descendants_alive':[(Path('/proc')/(root/name).read_text()).exists()
                         for name in ('parent','grandchild')]}))
print(result,flush=True)
'''
        args=['/usr/bin/python3','-c',driver,source_root,str(fixture.repo),str(fixture.venv),str(fixture.state),str(fixture.site/'localdependency.py'),str(self.root/'inherited.py'),str(self.root)]
        process=subprocess.Popen(komut_agaci(args,120,0.2))
        self.addCleanup(self.finish, process)
        self.ready(timeout=60)
        if bekci_kaybi:
            self.assertEqual(process.wait(timeout=15),125)  # dış bekçi kalanları temizledi
            import json
            evidence=json.loads((self.root/'updater-result').read_text())
            self.assertEqual(evidence['result'], ['YARIDA_KALDI', 2])
            self.assertEqual(evidence['descendants_alive'], [True, True])
            self.assertFalse((self.root/'ordinary-return').exists())
            self.assertFalse((self.root/'inline-recovery').exists())
        else:
            process.terminate()
            self.assertEqual(process.wait(timeout=15),124)
        for name in ('parent','grandchild'):
            self.assertFalse(Path('/proc/%s'%(self.root/name).read_text()).exists())
        lock=fixture.repo/'data/.calisiyor.lock'
        with lock.open('a') as handle:
            self.assertEqual(os.fstat(handle.fileno()).st_ino,int((self.root/'inode').read_text()))
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        journal=fixture.state/'islem.json'
        self.assertTrue(journal.exists())
        if bekci_kaybi:
            import json
            self.assertEqual(json.loads(journal.read_text())['asama'], 'paket')
        ready=self.root/'recovering';release=self.root/'release'
        recover='''
import sys,time
sys.path.insert(0,sys.argv[1])
from pathlib import Path
from sunucu.guncelleme_islemi import GuncellemeIslemi
def hook(stage):
    if stage=='kod_geri_yuklendi':
        Path(sys.argv[5]).touch()
        while not Path(sys.argv[6]).exists():time.sleep(0.01)
print(GuncellemeIslemi(Path(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]),hook=hook).uygula(),flush=True)
'''
        p=subprocess.Popen(['/usr/bin/python3','-c',recover,source_root,str(fixture.repo),str(fixture.venv),str(fixture.state),str(ready),str(release)],stdout=subprocess.PIPE,text=True)
        self.addCleanup(self.finish, p)
        try:
            deadline=time.monotonic()+15
            while not ready.exists() and time.monotonic()<deadline:time.sleep(0.02)
            self.assertTrue(ready.exists())
            self.assertTrue(journal.exists())
            self.assertEqual(fixture.update().uygula(),('BOT_CALISIYOR',75))
        finally:
            release.touch()
        output,_=p.communicate(timeout=30)
        self.assertEqual(p.returncode,0)
        self.assertIn('YARIDA_KALDI',output)
        self.assertFalse(journal.exists())
        self.assertEqual(git(fixture.repo,'rev-parse','HEAD'),fixture.v1)
        self.assertIn('old',fixture.version())
        fixture.assert_data()

    def test_missing_pidfd_fails_before_command(self):
        from sunucu.islem_agaci import YURUTUCU
        marker = self.root/'must-not-start'
        source = YURUTUCU.replace('probe = os.pidfd_open(os.getpid())', 'raise OSError("pidfd unavailable")')
        result = subprocess.run(['/usr/bin/python3','-c',source,'5','0.1',
                                 '/usr/bin/touch',str(marker)],timeout=10)
        self.assertEqual(result.returncode,125)
        self.assertFalse(marker.exists())

    def test_unrelated_process_is_not_signalled(self):
        unrelated=subprocess.Popen(['/usr/bin/sleep','30'])
        try:
            p=subprocess.Popen(komut_agaci(['/usr/bin/python3',str(self.root/'tree.py'),str(self.root)],0.5,0.1))
            self.assertEqual(p.wait(timeout=10),124)
            self.assert_clean()
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=5)

    def test_unverified_zero_exit_is_not_success(self):
        from sunucu.guncelleme_islemi import BekciKaybi
        update=GuncellemeIslemi(self.root,self.root/'venv',self.root/'state')
        with mock.patch('sunucu.guncelleme_islemi.komut_agaci',
                        return_value=['/usr/bin/python3','-c','pass']):
            with self.assertRaises(BekciKaybi):
                update._run(['/usr/bin/true'])

    @unittest.skipIf(os.environ.get('OTOXTRA_SAGLIK_ICINDE') == '1',
                     'Bağımsız açılış kurtarma bariyeri dış entegrasyon testidir')
    def test_lockless_grandchild_blocks_startup_recovery_until_echild(self):
        import json
        from tests.test_guncelleme_aday import AdayEntegrasyon, git
        fixture=AdayEntegrasyon();fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.publish(2)
        lock=fixture.repo/'data/.calisiyor.lock'
        root=self.root
        payload=TREE.replace("fd = os.open(root/'lock', os.O_WRONLY | os.O_CREAT, 0o600)\nfcntl.flock(fd, fcntl.LOCK_EX)", 'fd = int(sys.argv[2])')
        payload=payload.replace('child = os.fork()', 'os.close(fd); os.close(1); os.close(2)\nchild = os.fork()')
        payload=payload.rsplit('while True: time.sleep(0.02)',1)[0]+(
            "while not (root/'kill-inner').exists():time.sleep(0.01)\n"
            "os.kill(os.getppid(),signal.SIGKILL)\n"
            "while True:time.sleep(0.02)\n")
        (root/'lockless.py').write_text(payload)
        source_root=str(Path(__file__).resolve().parent.parent)
        driver='''
import sys,json
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from sunucu.guncelleme_islemi import GuncellemeIslemi
root=Path(sys.argv[5])
def hook(stage):
    if stage=='kod_geri_yuklendi':(root/'inline').touch()
u=GuncellemeIslemi(Path(sys.argv[2]),Path(sys.argv[3]),Path(sys.argv[4]),hook=hook)
def install():
    Path(sys.argv[6]).write_text('VERSION = "new"\\n')
    u._run(['/usr/bin/python3',str(root/'lockless.py'),str(root),str(u.fd)])
u.paket_kur_hook=install
u.saglik_hook=lambda:None
result=u.uygula()
(root/'updater-done').write_text(json.dumps({'result':result,'fd_closed':u.fd is None}))
'''
        args=['/usr/bin/python3','-c',driver,source_root,str(fixture.repo),str(fixture.venv),str(fixture.state),str(root),str(fixture.site/'localdependency.py')]
        cmd=komut_agaci(args,120,0.2,kilit_yolu=str(lock))
        # Yalnız testte: ana güncelleyici reap edildikten sonra cleanup'ı kapıda
        # beklet. Böylece scheduler hızına dayanmadan canlı, FD'siz torunla sınanır.
        cmd[2]=cmd[2].replace('        sweep(signal.SIGTERM',
            "        if status is not None and not os.path.exists(%r):\n            open(%r,'w').close()\n            time.sleep(0.01)\n            continue\n        sweep(signal.SIGTERM" % (str(root/'release-cleanup'),str(root/'cleanup-paused')))
        cmd[2]=cmd[2].replace('# Bariyer yalnız ECHILD', "open(%r,'w').close()\n# Bariyer yalnız ECHILD" % str(root/'echild'))
        outer=subprocess.Popen(cmd)
        self.addCleanup(self.finish,outer)
        self.addCleanup(lambda:(root/'release-cleanup').touch())
        self.ready(timeout=60)
        inode=int((root/'inode').read_text())
        for name in ('parent','grandchild'):
            pid=int((root/name).read_text())
            for fd in Path('/proc/%d/fd'%pid).iterdir():
                try:st=fd.stat()
                except FileNotFoundError:continue
                self.assertNotEqual((st.st_dev,st.st_ino),(lock.stat().st_dev,inode))
        recover='''
import sys,fcntl,json,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from sunucu import surum_kurtarma as m
root=Path(sys.argv[5]);original=fcntl.flock
old=m.Kurtarma.kurtar
def flock(fd,mode):
    (root/'recovery-waiting').touch()
    return original(fd,mode)
fcntl.flock=flock
def kurtar(self):
    (root/'recovery-entered').write_text(json.dumps({'echild':(root/'echild').exists()}))
    while not (root/'release-recovery').exists():time.sleep(0.01)
    return old(self)
m.Kurtarma.kurtar=kurtar
sys.argv=['surum_kurtarma.py','--repo',sys.argv[2],'--venv',sys.argv[3],'--durum',sys.argv[4]]
raise SystemExit(m.main())
'''
        rec=subprocess.Popen(['/usr/bin/python3','-c',recover,source_root,str(fixture.repo),str(fixture.venv),str(fixture.state),str(root)])
        self.addCleanup(self.finish,rec)
        self.addCleanup(lambda:(root/'release-recovery').touch())
        def wait_file(name):
            deadline=time.monotonic()+60
            while not (root/name).exists() and time.monotonic()<deadline:time.sleep(0.01)
            self.assertTrue((root/name).exists(),name)
        wait_file('recovery-waiting')
        (root/'kill-inner').touch()
        wait_file('updater-done');wait_file('cleanup-paused')
        self.assertEqual(json.loads((root/'updater-done').read_text()),{'result':['YARIDA_KALDI',2],'fd_closed':True})
        self.assertFalse((root/'inline').exists())
        self.assertFalse((root/'echild').exists())
        self.assertFalse((root/'recovery-entered').exists())
        self.assertIsNone(rec.poll())
        self.assertTrue(Path('/proc/%s'%(root/'grandchild').read_text()).exists())
        self.assertEqual(fixture.update().uygula(),('BOT_CALISIYOR',75))
        with lock.open('a') as probe:
            self.assertEqual(os.fstat(probe.fileno()).st_ino,inode)
            with self.assertRaises(BlockingIOError):fcntl.flock(probe,fcntl.LOCK_EX|fcntl.LOCK_NB)
        (root/'release-cleanup').touch()
        self.assertEqual(outer.wait(timeout=15),125)
        wait_file('recovery-entered')
        self.assertEqual(json.loads((root/'recovery-entered').read_text()),{'echild':True})
        for name in ('parent','grandchild'):
            self.assertFalse(Path('/proc/%s'%(root/name).read_text()).exists())
        self.assertEqual(fixture.update().uygula(),('BOT_CALISIYOR',75))
        (root/'release-recovery').touch()
        self.assertEqual(rec.wait(timeout=30),0)
        self.assertFalse((fixture.state/'islem.json').exists())
        self.assertEqual(lock.stat().st_ino,inode)
        self.assertEqual(git(fixture.repo,'rev-parse','HEAD'),fixture.v1)
        self.assertIn('old',fixture.version());fixture.assert_data()
