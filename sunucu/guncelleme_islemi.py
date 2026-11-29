"""Güncelleme ve geri alma işlemleri; runner ile ortak kilit kullanır."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from sunucu.surum_kurtarma import Kurtarma, KurtarmaHatasi


class IslemHatasi(RuntimeError):
    def __init__(self, etiket: str, mesaj: str):
        super().__init__(mesaj)
        self.etiket = etiket


# ---------------------------------------------------------------------------
# Sağlık testi izolasyonu. Hiyerarşi: (1) tam izolasyon — kullanıcı ve mount
# ad alanları (kapsamlar uid eşlemesiyle kazanılır); (2) kısıtlı mod — ad alanı
# olmayan ortamlar (ör. NoNewPrivileges=true altındaki servis): geçici çalışma
# ağacı + canlı venv yerine kopya venv + denetim kancaları + Landlock.
# Kısıtlı modun zayıf noktaları her çalıştırışta AÇIKÇA raporlanır; sessizce
# güvenlik düşürülmez. Üçüncü bir seçenek (izolasyonsuz çalıştırma) YOKTUR.
# ---------------------------------------------------------------------------

IZOLASYON_AD_ALANI = (
    ('unshare', '-Urnm'),   # uid eşlemesi + kullanıcı/mount/net ad alanları
    ('unshare', '-mn'),     # gerçek kök için ad alanları (uid eşlemesi olmadan)
)


def _ad_alani_dene(komut: tuple) -> bool:
    """Verilen ad alanı komutunun tam izolasyon için yeterli olup olmadığını yoklar."""
    try:
        with tempfile.TemporaryDirectory(prefix='otx-iz-') as deneme_yolu:
            deneme = subprocess.run(
                [*komut, '/bin/sh', '-c',
                 'mount --make-rprivate / && mkdir -p "$1/nt" && '
                 'mount -t tmpfs tmpfs "$1/nt" && ip link set lo up',
                 'sh', deneme_yolu],
                capture_output=True, text=True, timeout=20)
        return deneme.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def izolasyon_bul(dene=None) -> tuple[str, tuple[str, ...] | None]:
    """Çalışabilir izolasyon biçimini seç: 'ad-alani' ya da 'kisitli'."""
    dene = _ad_alani_dene if dene is None else dene
    for komut in IZOLASYON_AD_ALANI:
        if dene(komut):
            return 'ad-alani', komut
    return 'kisitli', None


def _landlock_surumu() -> int:
    """Çekirdek Landlock ABI sürümü; kullanılamıyorsa 0."""
    import ctypes
    try:
        libc = ctypes.CDLL('libc.so.6', use_errno=True)
        # landlock_create_ruleset; x86_64 ve asm-generic mimarilerde 444.
        sonuc = libc.syscall(ctypes.c_long(444), None, ctypes.c_size_t(0),
                             ctypes.c_uint(1))
        return sonuc if sonuc > 0 else 0
    except Exception:
        return 0


def _kisitli_uyarisi(landlock: bool) -> str:
    satirlar = [
        'UYARI: Sağlık testleri KISITLI izolasyonda çalıştırıldı '
        '(kullanıcı/mount ad alanı kurulamadı).',
        '  ETKİN: temiz süreç ortamı, geçici çalışma ağacı (git arşivi), '
        'canlı venv yerine kopya venv.',
    ]
    if landlock:
        satirlar.append('  ETKİN: dosya sistemi — Landlock izin listesi '
                        '(/opt/otoxtra ve /var/lib/otoxtra gizli).')
    else:
        satirlar.append('  ZAYIF: dosya sistemi — Landlock yok; /opt/otoxtra ve '
                        '/var/lib/otoxtra yollarındaki canlı veri testlerden okunabilir.')
    satirlar.append('  ZAYIF: ağ — çekirdek ağ ad alanı yerine yalnız denetim '
                    'kancaları; Python dışı alt süreçler dış ağa çıkabilir.')
    return '\n'.join(satirlar)


# Denetim kancası gövdesi: hem ana yürüteçte hem Python alt süreçlerinde
# (sitecustomize) kullanılır. Dış ağ ad çözümü socket.gaierror, dış bağlantı ve
# gönderim ise ENETUNREACH ile reddedilir; ağ ad alanı altında görülen davranışla
# aynıdır, böylece test sonuçları iki modda da aynı anlama gelir.
_KANCA_GOVDE = r'''
import errno
import socket
import sys


def _yerel_mi(adres) -> bool:
    if not isinstance(adres, tuple) or not adres:
        return True  # AF_UNIX ve benzeri: dış ağa çıkmaz
    ilk = adres[0]
    if ilk is None or ilk in ('', 'localhost', '::1', '0.0.0.0'):
        return True
    metin = str(ilk)
    return metin.startswith('127.') or metin == '::1'


def _kanca(olay: str, argumanlar) -> None:
    if olay == 'socket.connect':
        if not _yerel_mi(argumanlar[1]):
            raise OSError(errno.ENETUNREACH, 'Network is unreachable (izolasyon)')
    elif olay == 'socket.sendto':
        adres = argumanlar[-1]
        if not _yerel_mi(adres):
            raise OSError(errno.ENETUNREACH, 'Network is unreachable (izolasyon)')
    elif olay in ('socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyaddr'):
        host = argumanlar[0]
        if host is not None and not _yerel_mi((host, None)):
            raise socket.gaierror(socket.EAI_NONAME,
                                  'Name or service not known (izolasyon)')
    elif olay == 'http.client.connect':
        if not _yerel_mi((argumanlar[1], None)):
            raise OSError(errno.ENETUNREACH, 'Network is unreachable (izolasyon)')
'''

SITECUSTOMIZE_KOD = (
    '"""Alt süreçler için ağ koruması (PYTHONPATH ile yüklenir)."""\n'
    + _KANCA_GOVDE
    + '\nsys.addaudithook(_kanca)\n'
)

IZOLASYON_BASLATICI = (
    '''"""Sağlık testi izolasyon başlatıcısı (guncelleme_islemi tarafından yazılır).

Kısıtlı modda çalışır: ad alanı yoktur. Ağ koruması denetim kancalarından,
dosya sistemi koruması Landlock izin listesinden oluşur; canlı venv yerine
geçici bir kopya kullanılır. Kancanın gerçekten etkin olduğu doğrulanmadan
hiçbir test çalıştırılmaz.
"""
import ctypes
import os
import sys

sys.path.insert(0, os.getcwd())
'''
    + _KANCA_GOVDE
    + r'''

sys.addaudithook(_kanca)

# Landlock: x86_64 ve asm-generic mimarilerde 444/445/446.
SYS_CREATE, SYS_ADD, SYS_RESTRICT = 444, 445, 446
PR_SET_NO_NEW_PRIVS = 38
ERISIM_OKUMA = (1 << 0) | (1 << 2) | (1 << 3)  # EXECUTE | READ_FILE | READ_DIR


class _Attr(ctypes.Structure):
    _fields_ = [('handled_access_fs', ctypes.c_uint64)]


class _Alt(ctypes.Structure):
    _fields_ = [('allowed_access', ctypes.c_uint64), ('parent_fd', ctypes.c_int32)]


def _landlock_kur(kok: str) -> bool:
    try:
        libc = ctypes.CDLL('libc.so.6', use_errno=True)
        surum = libc.syscall(ctypes.c_long(SYS_CREATE), None,
                             ctypes.c_size_t(0), ctypes.c_uint(1))
        if surum < 1:
            return False
        fd = -1
        maske = 0
        for bit_sayisi in (15, 14, 13):
            maske = (1 << bit_sayisi) - 1
            fd = libc.syscall(ctypes.c_long(SYS_CREATE),
                              ctypes.byref(_Attr(maske)), ctypes.c_size_t(8),
                              ctypes.c_uint(0))
            if fd >= 0:
                break
        if fd < 0:
            return False

        def kural(yol: str, erisim: int) -> bool:
            if not os.path.exists(yol):
                return True
            yol_fd = os.open(yol, os.O_PATH | getattr(os, 'O_CLOEXEC', 0))
            try:
                sonuc = libc.syscall(ctypes.c_long(SYS_ADD), ctypes.c_int(fd),
                                     ctypes.c_uint(1),
                                     ctypes.byref(_Alt(erisim, yol_fd)),
                                     ctypes.c_uint(0))
                return sonuc == 0
            finally:
                os.close(yol_fd)

        if not kural(kok, maske):
            return False
        for yol in ('/usr', '/lib', '/lib64', '/bin', '/sbin', '/etc', '/sys', '/run'):
            if not kural(yol, ERISIM_OKUMA):
                return False
        for yol in ('/proc', '/dev', '/tmp'):
            if not kural(yol, maske):
                return False
        libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
        return libc.syscall(ctypes.c_long(SYS_RESTRICT), ctypes.c_int(fd),
                            ctypes.c_uint(0)) == 0
    except Exception:
        return False


def main() -> int:
    mod = os.environ.get('OTOXTRA_IZOLASYON', 'kisitli-landlock')
    # Kanca gerçekten etkin mi? Engelin bizim kancamızdan geldiğini mesaj
    # işaretleyicisiyle doğrula; değilse testleri ASLA çalıştırma.
    try:
        kova = socket.socket()
        kova.settimeout(1)
        try:
            kova.connect(('198.51.100.1', 80))
        finally:
            kova.close()
    except OSError as hata:
        gecti_baglanti = 'izolasyon' in str(hata)
    else:
        gecti_baglanti = False
    try:
        socket.getaddrinfo('example.com', 80)
    except socket.gaierror as hata:
        gecti_ad = 'izolasyon' in str(hata)
    else:
        gecti_ad = False
    if not (gecti_baglanti and gecti_ad):
        print('IZOLASYON_HATA: ag korumasi etkin degil', file=sys.stderr)
        return 2
    if mod == 'kisitli-landlock' and not _landlock_kur(os.getcwd()):
        print('IZOLASYON_HATA: Landlock kurulamadi', file=sys.stderr)
        return 2
    import unittest
    dizi = unittest.TestLoader().discover('tests', pattern='test_*.py')
    sonuc = unittest.TextTestRunner(verbosity=1).run(dizi)
    return 0 if sonuc.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
'''
)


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
            kok = Path(temp)
            stage = kok / 'calisma'
            stage.mkdir()
            archive = kok / 'code.tar'
            git = self._run(['git', 'archive', '--format=tar', '-o', str(archive), 'HEAD'])
            if git.returncode:
                raise IslemHatasi('TESTLER_BASARISIZ', 'Test ağacı oluşturulamadı')
            extract = self._run(['tar', '-xf', str(archive), '-C', str(stage)])
            if extract.returncode:
                raise IslemHatasi('TESTLER_BASARISIZ', 'Test ağacı açılamadı')
            env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(stage),
                   'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
            mod, ad_komut = izolasyon_bul()
            if mod == 'ad-alani':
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
                result = self._run([*ad_komut, '/bin/sh', '-c', isolate, 'sh',
                                    str(stage), str(self.venv)], cwd=stage, env=env)
            else:
                # Kısıtlı mod: kullanıcı/mount ad alanı kurulamıyor (ör.
                # NoNewPrivileges=true altındaki servis). İzolasyon: canlı venv
                # yerine kopya, denetim kancaları ve varsa Landlock izin listesi.
                # Zayıf noktalar AÇIKÇA raporlanır; sessizce güvenlik düşürülmez.
                shutil.copytree(self.venv, stage / 'venv-ro', symlinks=True)
                arac = kok / 'arac'
                arac.mkdir()
                (arac / 'sitecustomize.py').write_text(SITECUSTOMIZE_KOD, encoding='utf-8')
                (arac / 'izolasyon.py').write_text(IZOLASYON_BASLATICI, encoding='utf-8')
                landlock = _landlock_surumu() > 0
                mod = 'kisitli-landlock' if landlock else 'kisitli'
                env['PYTHONPATH'] = str(arac)
                env['OTOXTRA_IZOLASYON'] = mod
                print(_kisitli_uyarisi(landlock), file=sys.stderr)
                result = self._run([str(stage / 'venv-ro' / 'bin' / 'python'),
                                    str(arac / 'izolasyon.py')], cwd=stage, env=env)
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
