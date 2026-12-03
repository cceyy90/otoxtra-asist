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
from sunucu.islem_agaci import komut_agaci


class BekciKaybi(RuntimeError):
    """Temizlik doğrulanamadı; inline kurtarma değil, dış bekçiye devir gerekir."""


class IslemHatasi(RuntimeError):
    def __init__(self, etiket: str, mesaj: str):
        super().__init__(mesaj)
        self.etiket = etiket


# ---------------------------------------------------------------------------
# Sağlık testi izolasyonu. Hiyerarşi: (1) tam izolasyon — kullanıcı ve mount
# ad alanları (kapsamlar uid eşlemesiyle kazanılır); (2) kısıtlı mod — ad alanı
# olmayan ortamlar (ör. NoNewPrivileges=true altındaki servis): geçici çalışma
# ağacı + canlı venv yerine kopya venv + ZORUNLU Landlock (dosya sistemi) +
# ZORUNLU seccomp-BPF kapısı (ağ). Gerekli çekirdek mekanizmaları yoksa
# testler BAŞLATILMAZ ve işlem başarısızlık koduyla durur; üretim dosyalarının
# okunabildiği bir çalışma modu YOKTUR. Üçüncü bir seçenek (izolasyonsuz
# çalıştırma) da YOKTUR.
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


def _kisitli_uyarisi() -> str:
    return '\n'.join([
        'UYARI: Sağlık testleri KISITLI izolasyonda çalıştırıldı '
        '(kullanıcı/mount ad alanı kurulamadı).',
        '  ETKİN: temiz süreç ortamı, geçici çalışma ağacı (git arşivi), '
        'canlı venv yerine kopya venv.',
        '  ETKİN: dosya sistemi — Landlock izin listesi '
        '(/opt/otoxtra ve /var/lib/otoxtra gizli).',
        '  ETKİN: ağ — seccomp-BPF çekirdek kapısı; yalnız loopback açık '
        '(yerel DNS aracısı/53 hariç), dış ağ her alt süreçte kapalı.',
    ])


# Kısıtlı mod için ZORUNLU iki çekirdek mekanizması yoklaması. Filtre kalıcı
# olduğu için seccomp yoklaması ayrı bir süreçte yapılır.
_SECCOMP_KAPI_YOKLAMA = '''
import ctypes
import os

libc = ctypes.CDLL('libc.so.6', use_errno=True)
if libc.prctl(38, 1, 0, 0, 0) != 0:
    raise SystemExit(1)


class F(ctypes.Structure):
    _fields_ = [('kod', ctypes.c_uint16), ('jt', ctypes.c_uint8),
                ('jf', ctypes.c_uint8), ('k', ctypes.c_uint32)]


class P(ctypes.Structure):
    _fields_ = [('u', ctypes.c_uint16), ('f', ctypes.POINTER(F))]


class I(ctypes.Structure):
    _fields_ = [('t', ctypes.c_void_p), ('u', ctypes.c_size_t)]


dizi = (F * 1)(F(0x06, 0, 0, 0x7fff0000))
fd = libc.syscall(ctypes.c_long(317), ctypes.c_uint(1), ctypes.c_uint(8),
                  ctypes.byref(P(1, dizi)))
if fd < 0:
    raise SystemExit(1)
pfd = libc.syscall(ctypes.c_long(434), ctypes.c_int(os.getpid()), ctypes.c_uint(0))
if pfd < 0:
    raise SystemExit(1)
kopuk = libc.syscall(ctypes.c_long(438), ctypes.c_int(pfd), ctypes.c_int(1),
                     ctypes.c_uint(0))
if kopuk < 0:
    raise SystemExit(1)
tam = ctypes.create_string_buffer(b'X')
okunan = libc.syscall(ctypes.c_long(310), ctypes.c_int(os.getpid()),
                      ctypes.byref(I(ctypes.addressof(tam), 1)), ctypes.c_ulong(1),
                      ctypes.byref(I(ctypes.addressof(tam), 1)), ctypes.c_ulong(1),
                      ctypes.c_ulong(0))
if okunan != 1:
    raise SystemExit(1)
print('TAMAM')
'''


def _seccomp_kapisi_var() -> bool:
    """seccomp kullanıcı bildirimi + pidfd + process_vm_readv kullanılabilir mi?"""
    try:
        deneme = subprocess.run([sys.executable, '-c', _SECCOMP_KAPI_YOKLAMA],
                                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return deneme.returncode == 0 and 'TAMAM' in deneme.stdout


def _kisitli_eksikleri() -> list[str]:
    """Kısıtlı mod için zorunlu çekirdek mekanizmalarından eksik olanlar."""
    eksik = []
    if _landlock_surumu() < 1:
        eksik.append('landlock')
    if not _seccomp_kapisi_var():
        eksik.append('seccomp-kapisi')
    return eksik


IZOLASYON_BASLATICI = r'''"""Sağlık testi izolasyon başlatıcısı (guncelleme_islemi tarafından yazılır).

Kısıtlı modda çalışır. Dosya sistemi koruması Landlock izin listesinden, ağ
koruması seccomp-BPF çekirdek kapısından oluşur; ikisi de ZORUNLUDUR ve
kurulamazsa testler BAŞLATILMAZ. Filtre yalnızca test süreç ağacına kurulur;
süpervizör (ebeveyn) filtresizdir ve connect/bind çağrılarını kopyalanmış
adresle yerine koyar (TOCTOU yok). Dış ağ her süreçte kapalıdır. Loopback
üzerindeki yerel DNS aracısına (UDP/TCP 53) erişim de kapalıdır: aksi halde
izole süreç aracı üzerinden dış ad çözümlemesi yaptırabilir (DNS kaçışı).
"""
import ctypes
import errno
import os
import select
import signal
import struct
import sys
import time
import unittest

sys.path.insert(0, os.getcwd())

libc = ctypes.CDLL('libc.so.6', use_errno=True)

SYS_connect, SYS_bind, SYS_sendto = 42, 49, 44
SYS_sendmsg, SYS_sendmmsg = 46, 303
SYS_io_uring_setup, SYS_io_uring_enter, SYS_io_uring_register = 425, 426, 427
SYS_bpf = 321
SYS_seccomp, SYS_pidfd_open, SYS_pidfd_getfd, SYS_process_vm_readv = 317, 434, 438, 310
PR_SET_NO_NEW_PRIVS = 38
EPERM, ENETUNREACH, EADDRNOTAVAIL, ESRCH = 1, 101, 99, 3
# Yerel DNS aracisi (systemd-resolved vb.) loopback'ta UDP/TCP 53 dinler.
DNS_PORTU = 53
# NOTIF_RECV'in bloklanabilecegi tek cagri bicimi zaman asimli olandir; sure
# dolunca SIGALRM cagriyi EINTR ile keser (bildirim tuketilmez).
_NOTIF_ZAMAN_ASIMI = 0.25


AUDIT_ARCH_X86_64 = 0xc000003e
BPF_LD_W_ABS, BPF_JMP_JEQ_K, BPF_RET_K = 0x20, 0x15, 0x06
RET_KILL_PROCESS = 0x80000000
RET_USER_NOTIF = 0x7fc00000
RET_ERRNO = 0x00050000
RET_ALLOW = 0x7fff0000
NEW_LISTENER = 1 << 3


class _Filtre(ctypes.Structure):
    _fields_ = [('kod', ctypes.c_uint16), ('jt', ctypes.c_uint8),
                ('jf', ctypes.c_uint8), ('k', ctypes.c_uint32)]


class _Prog(ctypes.Structure):
    _fields_ = [('uzunluk', ctypes.c_uint16), ('filtre', ctypes.POINTER(_Filtre))]


class _Notif(ctypes.Structure):
    _fields_ = [('id', ctypes.c_uint64), ('pid', ctypes.c_uint32),
                ('flags', ctypes.c_uint32), ('nr', ctypes.c_int32),
                ('arch', ctypes.c_uint32), ('ip', ctypes.c_uint64),
                ('args', ctypes.c_uint64 * 6)]


class _Resp(ctypes.Structure):
    _fields_ = [('id', ctypes.c_uint64), ('val', ctypes.c_int64),
                ('error', ctypes.c_int32), ('flags', ctypes.c_uint32)]


class _Iov(ctypes.Structure):
    _fields_ = [('taban', ctypes.c_void_p), ('uzunluk', ctypes.c_size_t)]


def _io(yon, tip, nr, boyut):
    return (yon << 30) | (boyut << 16) | (tip << 8) | nr


NOTIF_RECV = _io(3, 0x21, 0, 80)
NOTIF_SEND = _io(3, 0x21, 1, 24)
ID_VALID = _io(1, 0x21, 2, 8)

# Landlock: x86_64 ve asm-generic mimarilerde 444/445/446.
SYS_CREATE, SYS_ADD, SYS_RESTRICT = 444, 445, 446
ERISIM_OKUMA = (1 << 0) | (1 << 2) | (1 << 3)  # EXECUTE | READ_FILE | READ_DIR


class _Attr(ctypes.Structure):
    _fields_ = [('handled_access_fs', ctypes.c_uint64)]


class _Alt(ctypes.Structure):
    _fields_ = [('allowed_access', ctypes.c_uint64), ('parent_fd', ctypes.c_int32)]


def _landlock_kur(kok: str) -> bool:
    try:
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


def _seccomp_kur() -> int:
    """Ağ filtresini kur, bildirim dinleyicisi fd'sini döndür (başarısızsa -1)."""
    p = []

    def ekle(kod, jt, jf, k):
        p.append(_Filtre(kod, jt, jf, k))

    ekle(BPF_LD_W_ABS, 0, 0, 4)                                # 0: arch
    ekle(BPF_JMP_JEQ_K, 1, 0, AUDIT_ARCH_X86_64)               # 1: x86_64 -> 3
    ekle(BPF_RET_K, 0, 0, RET_KILL_PROCESS)                    # 2: yabancı mimari
    ekle(BPF_LD_W_ABS, 0, 0, 0)                                # 3: nr
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_connect)                     # 4: -> 5 / 6
    ekle(BPF_RET_K, 0, 0, RET_USER_NOTIF)                      # 5: connect
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_bind)                        # 6: -> 7 / 8
    ekle(BPF_RET_K, 0, 0, RET_USER_NOTIF)                      # 7: bind
    ekle(BPF_JMP_JEQ_K, 0, 4, SYS_sendto)                      # 8: -> 9 / 13
    ekle(BPF_LD_W_ABS, 0, 0, 48)                               # 9: args[4] = hedef
    ekle(BPF_JMP_JEQ_K, 1, 0, 0)                               # 10: NULL -> 12
    ekle(BPF_RET_K, 0, 0, RET_ERRNO | ENETUNREACH)             # 11: sendto(adres)
    ekle(BPF_RET_K, 0, 0, RET_ALLOW)                           # 12: send()
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_sendmsg)                     # 13: -> 14 / 15
    ekle(BPF_RET_K, 0, 0, RET_ERRNO | ENETUNREACH)             # 14
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_sendmmsg)                    # 15: -> 16 / 17
    ekle(BPF_RET_K, 0, 0, RET_ERRNO | ENETUNREACH)             # 16
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_io_uring_setup)              # 17: -> 18 / 19
    ekle(BPF_RET_K, 0, 0, RET_ERRNO | EPERM)                   # 18
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_io_uring_enter)              # 19: -> 20 / 21
    ekle(BPF_RET_K, 0, 0, RET_ERRNO | EPERM)                   # 20
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_io_uring_register)           # 21: -> 22 / 23
    ekle(BPF_RET_K, 0, 0, RET_ERRNO | EPERM)                   # 22
    ekle(BPF_JMP_JEQ_K, 0, 1, SYS_bpf)                         # 23: -> 24 / 25
    ekle(BPF_RET_K, 0, 0, RET_ERRNO | EPERM)                   # 24
    ekle(BPF_RET_K, 0, 0, RET_ALLOW)                           # 25
    dizi = (_Filtre * len(p))(*p)
    prog = _Prog(len(p), dizi)
    return libc.syscall(ctypes.c_long(SYS_seccomp), ctypes.c_uint(1),
                        ctypes.c_uint(NEW_LISTENER), ctypes.byref(prog))


def _yerel_mi(aile: int, ham: bytes) -> bool:
    if aile in (0, 1):            # AF_UNSPEC (bağlantı kesme) veya AF_UNIX
        return True
    if aile == 2 and len(ham) >= 8:    # AF_INET: 127.0.0.0/8
        return ham[4] == 127
    if aile == 10 and len(ham) >= 24:  # AF_INET6: ::1 veya ::ffff:127.0.0.0/8
        adres = ham[8:24]
        return adres == b'\x00' * 15 + b'\x01' or (
            adres[:12] == b'\x00' * 10 + b'\xff\xff' and adres[12] == 127)
    return False


def _dns_portu_mu(aile: int, ham: bytes) -> bool:
    """Yerel (loopback) hedefin portu DNS portu mu (UDP/TCP 53)?

    systemd-resolved gibi aracılar 127.0.0.53:53, 127.0.0.54:53 ve ::1:53
    üzerinde dinler. Loopback'a izin vermek, izole sürecin aracı üzerinden
    dış ad çözümlemesi yaptırmasına yol açar. Port alanı hem sockaddr_in hem
    sockaddr_in6'da 2. bayttan başlar (ağ bayt sırası); UDP ve TCP aynı
    port numarasını kullanır.
    """
    if aile == 2 and len(ham) >= 8:        # AF_INET
        return struct.unpack_from('!H', ham, 2)[0] == DNS_PORTU
    if aile == 10 and len(ham) >= 24:      # AF_INET6
        return struct.unpack_from('!H', ham, 2)[0] == DNS_PORTU
    return False


def _karar_ve_yerine_koy(notf) -> int:
    """Bildirimi karara bağla; connect/bind'i KOPYALANMIŞ adresle yerine koy.

    Çocuğun işaret ettiği bellek asla kullanılmaz (TOCTOU yok); karar ve
    çalıştırma aynı kopya üzerinde yapılır. Dönen değer errno'dur (0 = tamam).
    """
    if notf.nr not in (SYS_connect, SYS_bind):
        return ENETUNREACH
    uz = min(int(notf.args[2]), 128)
    if uz < 2:
        return EADDRNOTAVAIL
    tampon = ctypes.create_string_buffer(128)
    okunan = libc.syscall(ctypes.c_long(SYS_process_vm_readv),
                          ctypes.c_int(notf.pid),
                          ctypes.byref(_Iov(ctypes.addressof(tampon), uz)),
                          ctypes.c_ulong(1),
                          ctypes.byref(_Iov(notf.args[1], uz)),
                          ctypes.c_ulong(1), ctypes.c_ulong(0))
    if okunan != uz:
        return ESRCH
    ham = tampon.raw[:uz]
    aile = struct.unpack_from('=H', ham, 0)[0]
    if not _yerel_mi(aile, ham):
        return ENETUNREACH if notf.nr == SYS_connect else EADDRNOTAVAIL
    if notf.nr == SYS_connect and _dns_portu_mu(aile, ham):
        # Yerel DNS aracısına erişim yok: ad çözümlemesi dışarı sızdırılamaz.
        return ENETUNREACH
    pidfd = libc.syscall(ctypes.c_long(SYS_pidfd_open),
                         ctypes.c_int(notf.pid), ctypes.c_uint(0))
    if pidfd < 0:
        return ESRCH
    try:
        kopuk = libc.syscall(ctypes.c_long(SYS_pidfd_getfd), ctypes.c_int(pidfd),
                             ctypes.c_int(notf.args[0]), ctypes.c_uint(0))
        if kopuk < 0:
            return EPERM
        try:
            ctypes.set_errno(0)
            if notf.nr == SYS_connect:
                sonuc = libc.connect(kopuk, ham, uz)
            else:
                sonuc = libc.bind(kopuk, ham, uz)
            return ctypes.get_errno() if sonuc < 0 else 0
        finally:
            os.close(kopuk)
    finally:
        os.close(pidfd)


def _cocugu_topla(cocuk: int, zaman_asimi: float = 5.0) -> None:
    """Hata yolunda cocugu durdur ve zombie birakmadan topla.

    Bildirim dinleyicisi alinamadiginda cocuk, filtresinin urettigi
    bildirimleri sonsuza kadar bekleyebilir; bu yuzden SIGKILL ile durdurulur
    ve sinirli bir sure icinde reap edilir. Sure dolsa bile surevizor
    kapanir (zombi toplama ikinci bir takilma noktasi olmaz).
    """
    try:
        os.kill(cocuk, signal.SIGKILL)
    except ProcessLookupError:
        pass
    bitis = time.monotonic() + zaman_asimi
    while _guvenli_waitpid(cocuk) is None:
        if time.monotonic() >= bitis:
            return
        time.sleep(0.01)


def _guvenli_waitpid(cocuk: int) -> int | None:
    """Cocugun cikis kodunu dondur; cocuk hala calisiyorsa None.

    waitpid(WNOHANG) ECHILD ile donerse (cocuk baska bir yerde reap edilmis)
    surevizor sonsuza kadar dongude kalmamalidir: bilinmeyen cikis kodu
    basarili (0) sayilmaz, guvenli basarisizlik (1) donulur. Gercek bir reapa
    ugrayan cocugun kodu yalnizca bir kez okunur.
    """
    try:
        bitti, durum = os.waitpid(cocuk, os.WNOHANG)
    except ChildProcessError:
        return 1  # bilinmeyen cikis kodu -> saglik/test basarisizligi
    return os.waitstatus_to_exitcode(durum) if bitti else None


def _zaman_asimi_isleyici(_sayi, _cerceve):
    """SIGALRM: bloklanmis NOTIF_RECV'i EINTR ile kesmekten baska is yapmaz."""
    return None


def _bildirim_al(dinleme_fd: int, notf, zaman_asimi: float) -> tuple[int | None, bool]:
    """NOTIF_RECV'i zaman asimsiz cagirma; (cikis kodu, bildirim alindi mi).

    Bildirim dinleme fd'si sahibi (cocuk) oldugunde veya bekleyen bildirimi
    ureten is parcacigi sonlandiginda select fd'yi HAZIR gosterebilir; o anda
    yapilan NOTIF_RECV bekleyen bildirim olmadigi icin SONSUZA KADAR bloklanir
    (O_NONBLOCK bu fd'de yok sayilir). Bu yuzden cagri yalnizca kisa bir
    SIGALRM zaman asimi kurulmusken yapilir: sure dolarsa cagri EINTR ile
    kesilir ve dongu basa donup cocugu waitpid ile yoklar. Kesilen cagri
    bekleyen bildirimi tuketmez; bildirim varsa sonraki turda normal alinir.
    EAGAIN da ayni sekilde "bildirim yok" sayilir. Donus: (cikis kodu,
    bildirim alindi mi); cikis kodu yalnizca sinyal kurulamazsa (1) doludur.
    """
    try:
        onceki = signal.signal(signal.SIGALRM, _zaman_asimi_isleyici)
    except (OSError, ValueError):
        # Sinyal kurulamiyorsa NOTIF_RECV'i bloklayan yola GIRILMEZ.
        return 1, False
    try:
        onceki_sayac = signal.setitimer(signal.ITIMER_REAL, zaman_asimi)
    except (OSError, ValueError):
        # Zamanlayici kurulamadi: isleyici MUTLAKA geri yuklenir, aksi halde
        # surevizorun zaman asimi isleyicisi surecte kalirdi.
        signal.signal(signal.SIGALRM, onceki)
        return 1, False
    basladi = time.monotonic()
    try:
        ctypes.set_errno(0)
        sonuc = libc.ioctl(dinleme_fd, NOTIF_RECV, ctypes.byref(notf))
        kod = ctypes.get_errno()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, onceki)
        if onceki_sayac[0]:
            # Disaridan kurulmus zamanlayiciyi, bu cagride gecen sureyi
            # duserek (en az 1 us) geri koy.
            kalan = max(onceki_sayac[0] - (time.monotonic() - basladi), 1e-6)
            signal.setitimer(signal.ITIMER_REAL, kalan, onceki_sayac[1])
    if sonuc == 0:
        return None, True
    if kod not in (errno.EINTR, errno.EAGAIN):
        # Beklenmeyen hata (or. EBADF/ENOENT): dongu bloke olmadan waitpid'e
        # doner; cocuk yasiyorsa kisa uykuyla yeniden denenir.
        time.sleep(0.01)
    return None, False


def _supervizor(dinleme_fd: int, cocuk: int, pidfd: int = -1) -> int:
    """seccomp-BPF bildirimlerini ve cocuk cikisini izleyen surevizor dongusu.

    NOTIF_RECV icinde asla sonsuza kadar bloke olunmaz: dinleme_fd ile
    birlikte cocugun pidfd'si de select ile izlenir ve her NOTIF_RECV kisa bir
    zaman asimiyla cagrilir. Cocuk sonlandiginda (pidfd hazir, waitpid/ECHILD
    ya da zaman asimi yoklamasi) dogru cikis kodu dondurulur. Seccomp
    filtresi, dis ag engeli ve Landlock korumasi degistirilmez.
    """
    resp = _Resp()
    while True:
        # 1. Cocuk zaten zombi halindeyse hemen reap et ve cikis kodunu dondur.
        kod = _guvenli_waitpid(cocuk)
        if kod is not None:
            return kod
        # 2. Bildirim fd'si ve cocuk cikis fd'sini birlikte izle; en uzun
        #    0.5 saniye bloke olunur, sonra tepeden waitpid'e donulur.
        izlenen = [dinleme_fd] + ([pidfd] if pidfd >= 0 else [])
        hazir, _, _ = select.select(izlenen, [], [], 0.5)
        if not hazir:
            continue  # zaman asimi: tepeden waitpid kontrolune don
        if pidfd >= 0 and pidfd in hazir:
            # Cocuk cikti (veya hata): reap edip cikis kodunu dondur.
            kod = _guvenli_waitpid(cocuk)
            if kod is not None:
                return kod
            continue
        # 3. Bildirim hazir gorunuyor; NOTIF_RECV yine de zaman asimiyla
        #    cagrilir. Alinamazsa cocuk yoklanir.
        notf = _Notif()
        kod, alindi = _bildirim_al(dinleme_fd, notf, _NOTIF_ZAMAN_ASIMI)
        if kod is not None:
            return kod
        if not alindi:
            continue
        kim = ctypes.c_uint64(notf.id)
        if libc.ioctl(dinleme_fd, ID_VALID, ctypes.byref(kim)) != 0:
            continue
        hata = _karar_ve_yerine_koy(notf)
        resp.id = notf.id
        resp.val = 0
        # Çekirdek yanıt error alanını aynen dönüş değerine yazar: hata
        # NEGATİF errno olmalı (0 = başarı, val geçerli).
        resp.error = -hata if hata else 0
        resp.flags = 0
        kim = ctypes.c_uint64(notf.id)
        if libc.ioctl(dinleme_fd, ID_VALID, ctypes.byref(kim)) == 0:
            libc.ioctl(dinleme_fd, NOTIF_SEND, ctypes.byref(resp))


def main() -> int:
    r_kanal, w_kanal = os.pipe()
    cocuk = os.fork()
    if cocuk == 0:
        # Çocuk: izolasyonu kur ve testleri çalıştır. Filtre bu süreçte ve
        # tüm alt süreçlerinde kalıcıdır.
        os.close(r_kanal)
        if not _landlock_kur(os.getcwd()):
            os.write(w_kanal, b'HATA:Landlock kurulamadi')
            os._exit(2)
        dinleme_fd = _seccomp_kur()
        if dinleme_fd < 0:
            os.write(w_kanal, b'HATA:seccomp kapisi kurulamadi')
            os._exit(2)
        os.write(w_kanal, str(dinleme_fd).encode())
        dizi = unittest.TestLoader().discover('tests', pattern='test_*.py')
        sonuc = unittest.TextTestRunner(verbosity=1).run(dizi)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0 if sonuc.wasSuccessful() else 1)
    # Süpervizör: filtresiz; çocuğun bildirim dinleyicisini ödünç alır.
    os.close(w_kanal)
    try:
        ilk = os.read(r_kanal, 64).decode(errors='replace')
    finally:
        os.close(r_kanal)
    if not ilk.isdigit():
        sys.stderr.write('IZOLASYON_HATA: ' + (ilk or 'çocuk izolasyonu kuramadı') + '\n')
        _cocugu_topla(cocuk)
        return 2
    pidfd = libc.syscall(ctypes.c_long(SYS_pidfd_open),
                         ctypes.c_int(cocuk), ctypes.c_uint(0))
    dinleme_fd = -1
    if pidfd >= 0:
        dinleme_fd = libc.syscall(ctypes.c_long(SYS_pidfd_getfd),
                                  ctypes.c_int(pidfd),
                                  ctypes.c_int(int(ilk)), ctypes.c_uint(0))
    if dinleme_fd < 0:
        sys.stderr.write('IZOLASYON_HATA: bildirim dinleyicisi alinamadi\n')
        if pidfd >= 0:
            os.close(pidfd)
        _cocugu_topla(cocuk)
        return 2
    try:
        return _supervizor(dinleme_fd, cocuk, pidfd)
    finally:
        os.close(dinleme_fd)
        if pidfd >= 0:
            os.close(pidfd)


if __name__ == '__main__':
    sys.exit(main())
'''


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
        # Bekçi her komut için ayrı subreaper'dır; setsid torunlarını da toplar.
        # Dış ops bekçisi bu bekçiyi de sahiplenir. Timeout sonucu ancak ECHILD
        # sonrasında gelir; dolayısıyla kurtarma canlı paket/test yazarıyla yarışmaz.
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
                   'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
                   # Güncelleyicinin E2E testleri dış test koşusuna aittir;
                   # sağlık içinde tekrar sağlık izolasyonu kurulamaz.
                   'OTOXTRA_SAGLIK_ICINDE': '1'}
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
                # NoNewPrivileges=true altındaki servis). Landlock (dosya
                # sistemi) ve seccomp-BPF kapısı (ağ) ZORUNLUDUR; kurulamazsa
                # testler BAŞLATILMAZ. Üretim verilerinin okunabildiği bir
                # kısım-izolasyon modu BIRAKILMAZ.
                eksik = _kisitli_eksikleri()
                if eksik:
                    raise IslemHatasi(
                        'IZOLASYON_YOK',
                        'Güvenli izolasyon kurulamadı (' + ', '.join(eksik) +
                        '); sağlık testleri BAŞLATILMADI.')
                shutil.copytree(self.venv, stage / 'venv-ro', symlinks=True)
                arac = kok / 'arac'
                arac.mkdir()
                (arac / 'izolasyon.py').write_text(IZOLASYON_BASLATICI, encoding='utf-8')
                env['OTOXTRA_IZOLASYON'] = 'kisitli'
                print(_kisitli_uyarisi(), file=sys.stderr)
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
            except (subprocess.TimeoutExpired, BekciKaybi):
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
