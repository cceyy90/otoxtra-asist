"""Güncelleme ve geri alma işlemleri; runner ile ortak kilit kullanır."""
from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

from sunucu.surum_kurtarma import Kurtarma, KurtarmaHatasi


class IslemHatasi(RuntimeError):
    def __init__(self, etiket: str, mesaj: str):
        super().__init__(mesaj)
        self.etiket = etiket


class GuncellemeIslemi:
    """Doğrulanmış snapshot ve kalıcı günlükle çalışan işlem."""
    def __init__(self, repo: Path, venv: Path, durum: Path,
                 hook: Callable[[str], None] | None = None,
                 paket_kur: Callable[[], None] | None = None,
                 saglik: Callable[[], None] | None = None):
        self.repo = Path(repo).resolve()
        self.venv = Path(venv).absolute()
        self.durum = Path(durum).absolute()
        self.hook = hook or (lambda _stage: None)
        self.paket_kur_hook = paket_kur
        self.saglik_hook = saglik
        self.fd: int | None = None
        self.surum: tuple[str, str] | None = None

    def _run(self, args: list[str], *, cwd: Path | None = None, env: dict | None = None,
             timeout: int = 900) -> subprocess.CompletedProcess:
        process = subprocess.Popen(args, cwd=cwd or self.repo, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, start_new_session=True,
                                   pass_fds=(self.fd,) if self.fd is not None else ())
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # pip veya test süreç ağacı zaman aşımında venv'i değiştirmeyi
            # sürdürmemeli. Tüm süreç grubunu durdur; fd kilidi de miras alınır.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise
        return subprocess.CompletedProcess(args, process.returncode, output)

    def _git(self, *args: str) -> str:
        p = self._run(['git', *args])
        if p.returncode:
            raise IslemHatasi('GIT_HATASI', p.stdout[-1000:])
        return p.stdout.strip()

    def _kilit_al(self) -> int:
        (self.repo / 'data').mkdir(exist_ok=True)
        path = self.repo / 'data/.calisiyor.lock'
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise IslemHatasi('BOT_CALISIYOR', 'Runner veya başka bir işlem kilidi tutuyor')
        return fd

    def _kur(self) -> None:
        if self.paket_kur_hook:
            self.paket_kur_hook()
            return
        p = self._run([str(self.venv / 'bin/python'), '-m', 'pip', 'install', '-r', 'requirements.txt'])
        if p.returncode:
            raise IslemHatasi('PAKET_HATASI', p.stdout[-1000:])

    def _saglik(self) -> None:
        if self.saglik_hook:
            self.saglik_hook()
            return
        p = self._run([str(self.venv / 'bin/python'), '-m', 'pip', 'check'])
        if p.returncode:
            raise IslemHatasi('PAKET_HATASI', p.stdout[-1000:])
        # Testler Git arşivinden ayrı bir çalışma ağacında, gerçek .env ve
        # veri erişimi olmadan; ağ ad alanı altında ve temiz ortamla çalışır.
        with tempfile.TemporaryDirectory(prefix='otx-saglik-') as temp:
            stage = Path(temp)
            archive = stage / 'code.tar'
            git = self._run(['git', 'archive', '--format=tar', '-o', str(archive), 'HEAD'])
            if git.returncode:
                raise IslemHatasi('TESTLER_BASARISIZ', 'Test ağacı oluşturulamadı')
            extract = self._run(['tar', '-xf', str(archive), '-C', str(stage)])
            if extract.returncode:
                raise IslemHatasi('TESTLER_BASARISIZ', 'Test ağacı açılamadı')
            env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(stage),
                   'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
            # Üretim deposu ve veri alanı süreç için gizlenir; sanal ortam
            # salt-okunur bind mount ile erişilir. Sadece loopback açık kalır.
            isolate = r'''set -eu
mount --make-rprivate /
ip link set lo up
mkdir -p "$1/venv-ro"
mount --bind "$2" "$1/venv-ro"
mount -o remount,bind,ro "$1/venv-ro"
mount -t tmpfs tmpfs /opt
if [ -d /var/lib/otoxtra ]; then mount -t tmpfs tmpfs /var/lib/otoxtra; fi
exec "$1/venv-ro/bin/python" -m unittest discover -s tests -p 'test_*.py'
'''
            result = self._run(['unshare', '-Urnm', '/bin/sh', '-c', isolate, 'sh',
                                str(stage), str(self.venv)], cwd=stage, env=env)
            if result.returncode:
                raise IslemHatasi('TESTLER_BASARISIZ', result.stdout[-1500:])

    def _bozuk(self, k: Kurtarma) -> str | None:
        if not k.bozuk.exists():
            return None
        try:
            data = json.loads(k.bozuk.read_text(encoding='utf-8'))
            if data.get('format') != 1 or not isinstance(data['commit'], str):
                raise ValueError('bozuk sürüm kaydı')
            return data['commit']
        except (OSError, ValueError, KeyError) as exc:
            raise IslemHatasi('KAYIT_HATASI', str(exc)) from exc

    def uygula(self, geri_al: bool = False) -> tuple[str, int]:
        try:
            self.fd = self._kilit_al()
        except IslemHatasi as exc:
            return exc.etiket, 75
        try:
            k = Kurtarma(self.repo, self.venv, self.durum, self.hook, lock_fd=self.fd)
            if k.gunluk.exists():
                k.kurtar()
                return 'YARIDA_KALDI', 2
            if self._git('status', '--porcelain', '--untracked-files=no'):
                return 'YEREL_DEGISIKLIK', 3
            eski = self._git('rev-parse', 'HEAD')
            if geri_al:
                sid = k.onceki_oku()
                if sid is None or k.dogrula(sid)['commit'] == eski:
                    return 'GERI_ALINACAK_YOK', 3
                onceki = k.dogrula(sid)['commit']
                k.gunluk_baslat(sid, eski, islem='geri_al')
                k.reddet()
                k.kurtar()
                self.surum = (eski, onceki)
                return 'GERI_ALINDI', 0
            try:
                self._git('fetch', '-q', 'origin', 'main')
            except IslemHatasi:
                return 'AG_HATASI', 3
            hedef = self._git('rev-parse', 'FETCH_HEAD')
            if hedef == eski:
                return 'ZATEN_GUNCEL', 0
            if hedef == self._bozuk(k):
                return 'BOZUK_SURUM', 3
            if self._run(['git', 'merge-base', '--is-ancestor', eski, hedef]).returncode:
                return 'YEREL_FARK', 3
            k._guvenli_agac(hedef)
            # Açılış kurtarıcısı Git ağacından bağımsız kurulur. Değişen
            # kurtarıcıyı yalnızca yönetici, kurulumla güncelleyebilir.
            helper_change = self._run(['git', 'diff', '--quiet', eski, hedef,
                                       '--', 'sunucu/surum_kurtarma.py'])
            if helper_change.returncode != 0:
                return 'KURTARICI_UYUMSUZ', 3
            # Önceki işaretçiye dokunmadan eksiksiz ve doğrulanmış snapshot.
            try:
                sid = k.olustur()
            except (KurtarmaHatasi, OSError, subprocess.SubprocessError):
                return 'SNAPSHOT_HATASI', 3
            self.hook('snapshot_dogrulandi')
            k.gunluk_baslat(sid, hedef)
            try:
                k.asama_yaz('kod')
                self._git('merge', '--ff-only', '-q', hedef)
                self.hook('kod_degisti')
                requirements = self._run(['git', 'diff', '--quiet', eski, hedef, '--', 'requirements.txt'])
                if requirements.returncode not in (0, 1):
                    raise IslemHatasi('GIT_HATASI', requirements.stdout)
                k.asama_yaz('paket')
                if requirements.returncode == 1:
                    self._kur()
                self.hook('paket_degisti')
                k.asama_yaz('saglik')
                self._saglik()
                self.hook('saglik_tamam')
                k.basariyla_bitir()
                self.surum = (eski, hedef)
                return 'GUNCELLENDI', 0
            except subprocess.TimeoutExpired:
                # Çocuk/grandchild süreçler kilidi miras almış olabilir.
                # Günlük korunur; başlangıç kurtarması bağımsız kilitle bekler.
                return 'YARIDA_KALDI', 2
            except Exception as exc:
                if not k.gunluk.exists():
                    raise
                if isinstance(exc, IslemHatasi) and exc.etiket in ('PAKET_HATASI', 'TESTLER_BASARISIZ'):
                    k.reddet()
                k.kurtar()
                return (exc.etiket if isinstance(exc, IslemHatasi) else 'GUNCELLEME_HATASI'), 2
        except (KurtarmaHatasi, IslemHatasi, OSError, subprocess.SubprocessError):
            return 'GERI_ALMA_HATASI', 3
        finally:
            os.close(self.fd)
            self.fd = None


def main() -> int:
    import argparse
    import hashlib
    import sys

    parser = argparse.ArgumentParser(description='Güvenli güncelleme / geri alma')
    parser.add_argument('--geri-al', action='store_true')
    args = parser.parse_args()
    repo = Path(__file__).resolve().parent.parent
    venv = Path(os.environ.get('OTOXTRA_VENV', '/var/lib/otoxtra/venv'))
    durum = Path(os.environ.get('OTOXTRA_GUNCELLEME_DURUMU', '/var/lib/otoxtra/guncelleme'))
    helper = Path(os.environ.get('OTOXTRA_KURTARICI', '/usr/local/libexec/otoxtra/surum_kurtarma.py'))
    try:
        expected = hashlib.sha256((repo / 'sunucu/surum_kurtarma.py').read_bytes()).digest()
        installed = hashlib.sha256(helper.read_bytes()).digest()
        if expected != installed:
            print('HATA: Açılış kurtarıcısı sürümü uyuşmuyor; kurulum güncellenmeli.')
            print('SONUC: KURTARICI_UYUMSUZ')
            return 3
        islem = GuncellemeIslemi(repo, venv, durum)
        etiket, kod = islem.uygula(args.geri_al)
        if islem.surum:
            print(f'SURUM: {islem.surum[0][:7]} -> {islem.surum[1][:7]}')
    except (OSError, ValueError) as exc:
        print(f'HATA: İşlem başlatılamadı: {exc}', file=sys.stderr)
        print('SONUC: KURTARICI_UYUMSUZ')
        return 3
    print(f'SONUC: {etiket}')
    return kod


if __name__ == '__main__':
    raise SystemExit(main())
