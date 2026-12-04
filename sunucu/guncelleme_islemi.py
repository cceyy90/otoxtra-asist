"""Güncelleme ve geri alma işlemleri; runner ile ortak kilit kullanır."""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from sunucu.surum_kurtarma import Kurtarma, KurtarmaHatasi
from sunucu.islem_agaci import komut_agaci


class BekciKaybi(RuntimeError):
    """Temizlik doğrulanamadı; inline kurtarma değil, dış bekçiye devir gerekir."""


class IslemHatasi(RuntimeError):
    def __init__(self, etiket: str, mesaj: str):
        super().__init__(mesaj)
        self.etiket = etiket


class GuncellemeIslemi:
    """Doğrulanmış snapshot ve kalıcı günlükle çalışan işlem."""
    def __init__(self, repo: Path, venv: Path, durum: Path,
                 hook: Callable[[str], None] | None = None,
                 paket_kur: Callable[[], None] | None = None):
        self.repo = Path(repo).resolve()
        self.venv = Path(venv).absolute()
        self.durum = Path(durum).absolute()
        self.hook = hook or (lambda _stage: None)
        self.paket_kur_hook = paket_kur
        self.fd: int | None = None
        self.surum: tuple[str, str] | None = None

    def _run(self, args: list[str], *, cwd: Path | None = None, env: dict | None = None,
             timeout: int = 900) -> subprocess.CompletedProcess:
        # Bekçi her komut için ayrı subreaper'dır; setsid torunlarını da toplar.
        # Dış ops bekçisi bu bekçiyi de sahiplenir. Timeout sonucu ancak ECHILD
        # sonrasında gelir; dolayısıyla kurtarma canlı paket kurulumuyla yarışmaz.
        oku, yaz = os.pipe()
        try:
            try:
                process = subprocess.Popen(komut_agaci(args, timeout, tamam_fd=yaz),
                                           cwd=cwd or self.repo, env=env,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                           text=True, start_new_session=True,
                                           pass_fds=(yaz,) + ((self.fd,) if self.fd is not None else ()))
            finally:
                os.close(yaz)
            output, _ = process.communicate()
            os.set_blocking(oku, False)
            try:
                makbuz = os.read(oku, 1)
            except BlockingIOError:
                makbuz = b''
        finally:
            os.close(oku)
        if makbuz != b'1' or process.returncode < 0:
            raise BekciKaybi('İç bekçi temizliği doğrulamadı; dış kurtarmaya devrediliyor')
        if process.returncode == 124:
            raise subprocess.TimeoutExpired(args, timeout, output=output)
        return subprocess.CompletedProcess(args, process.returncode, output)

    def _git(self, *args: str) -> str:
        p = self._run(['git', *args])
        if p.returncode:
            raise IslemHatasi('GIT_HATASI', p.stdout[-1000:])
        return p.stdout.strip()

    def _kilit_al(self) -> int:
        (self.repo / 'data').mkdir(exist_ok=True)
        path = self.repo / 'data/.calisiyor.lock'
        inherited = os.environ.pop('OTOXTRA_ISLEM_KILIT_FD', '')
        if inherited:
            try:
                kaynak = int(inherited)
                if kaynak < 3:
                    raise ValueError('Geçersiz kilit FD')
                st, hedef = os.fstat(kaynak), os.stat(path, follow_symlinks=False)
                if (st.st_dev, st.st_ino) != (hedef.st_dev, hedef.st_ino):
                    raise ValueError('Kilit inode uyuşmazlığı')
                # Aynı OFD'de flock tekrar almak bloklamaz; bağımsız bir kilit açılmaz.
                fcntl.flock(kaynak, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fd = os.dup(kaynak)
                os.close(kaynak)
                return fd
            except (OSError, ValueError) as exc:
                raise IslemHatasi('BOT_CALISIYOR', 'Devredilen kilit doğrulanamadı') from exc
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
                # Günlük protokolünün son aşaması kurulu açılış kurtarıcısı
                # (surum_kurtarma.py) ile sabittir; kurtarıcı sürümü kilitli
                # olduğundan aşama adı korunur. Bu adımda HİÇBİR test paketi,
                # bekleme ya da ayrı süreç çalışmaz: paket kurulumundan
                # doğrudan güncelleme onayına geçilir.
                k.asama_yaz('saglik')
                k.basariyla_bitir()
                self.surum = (eski, hedef)
                return 'GUNCELLENDI', 0
            except (subprocess.TimeoutExpired, BekciKaybi):
                # Çocuk/grandchild süreçler kilidi miras almış olabilir.
                # Günlük korunur; başlangıç kurtarması bağımsız kilitle bekler.
                return 'YARIDA_KALDI', 2
            except Exception as exc:
                if not k.gunluk.exists():
                    raise
                if isinstance(exc, IslemHatasi) and exc.etiket in ('PAKET_HATASI',):
                    k.reddet()
                k.kurtar()
                # Otomatik geri dönüş tamamlandı: Telegram bildirimi için
                # (denenen -> geri dönülen) sürüm çifti kaydedilir.
                self.surum = (hedef, eski)
                return (exc.etiket if isinstance(exc, IslemHatasi) else 'GUNCELLEME_HATASI'), 2
        except BekciKaybi:
            return 'YARIDA_KALDI', 2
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
