"""Linux güncelleme komutları için bağımsız, stdlib-only süreç ağacı bekçisi.

Kaynak -c ile aktarılır: checkout sırasında dosya değişse bile çalışan bekçi
aynı kodu kullanır. Yalnız kendi çocuk/torunlarını sinyaller; PID adı taramaz.
"""
YURUTUCU = r'''
import ctypes, errno, fcntl, os, signal, sys, time

limit, grace = float(sys.argv[1]), float(sys.argv[2])
command = sys.argv[3:]
tamam_fd = None
if command[:1] == ['--tamam-fd']:
    tamam_fd = int(command[1])
    command = command[2:]
    # Komut ve torunları makbuz yazıcısını exec üzerinden devralamaz.
    os.set_inheritable(tamam_fd, False)
kilit_yolu = None
if command[:1] == ['--kilit-yolu']:
    kilit_yolu = command[1]
    command = command[2:]
kilit_fd = None
cancelled = False
def cancel(*_):
    global cancelled
    cancelled = True
for sig in (signal.SIGTERM, signal.SIGINT):
    signal.signal(sig, cancel)
libc = ctypes.CDLL(None, use_errno=True)
parent = os.getppid()
# SUBREAPER: setsid/double-fork ile ayrılan yetimler de bize döner.
if libc.prctl(36, 1, 0, 0, 0) != 0:
    sys.exit(125)
# Ops ölürse bekçi cleanup'a geçer; kurulum yarışını ayrıca denetle.
if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
    sys.exit(125)
if os.getppid() != parent or parent == 1:
    sys.exit(125)
# Yeteneği komuttan ÖNCE doğrula; eksik çekirdekte iş başlatıp sahipsiz bırakma.
try:
    probe = os.pidfd_open(os.getpid())
    try:
        signal.pidfd_send_signal(probe, 0)
        with open('/proc/self/task/%d/children' % os.getpid()) as stream:
            stream.read()
    finally:
        os.close(probe)
except (OSError, AttributeError):
    sys.exit(125)
# Aynı open-file-description hem bekçide hem güncelleyicide kalır.
# Bekçi FD'si komutun close_fds davranışından bağımsız olarak ECHILD'e dek yaşar.
if kilit_yolu is not None:
    os.makedirs(os.path.dirname(kilit_yolu), exist_ok=True)
    kilit_fd = os.open(kilit_yolu, os.O_WRONLY | os.O_CREAT | os.O_APPEND |
                       getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        fcntl.flock(kilit_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(kilit_fd)
        sys.exit(75)
child = os.fork()
if child == 0:
    if kilit_fd is not None:
        os.set_inheritable(kilit_fd, True)
        os.environ['OTOXTRA_ISLEM_KILIT_FD'] = str(kilit_fd)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        print('Komut başlatılamadı: ' + str(exc), file=sys.stderr, flush=True)
        os._exit(127)

status = None
started = time.monotonic()
cleanup = None
aborted = False
strays = False

def children(pid):
    # Bu ağaca ait görevlerin çocukları; başka kullanıcının süreçleri taranmaz.
    found = set()
    try:
        tasks = os.listdir('/proc/%d/task' % pid)
    except FileNotFoundError:
        return found
    for task in tasks:
        try:
            with open('/proc/%d/task/%s/children' % (pid, task)) as stream:
                found.update(map(int, stream.read().split()))
        except FileNotFoundError:
            pass
    return found

def reap():
    global status
    while True:
        try:
            pid, value = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return False
        if pid == 0:
            return True
        if pid == child:
            status = os.waitstatus_to_exitcode(value)

def owned(pid):
    # Alt ebeveyn kendi çocuğunu arada reap etmiş olabilir. pidfd açıldıktan
    # sonra soy bağını doğrula; yeniden kullanılan yabancı PID'yi sinyalleme.
    visited = set()
    while pid != os.getpid():
        if pid <= 1 or pid in visited:
            return False
        visited.add(pid)
        try:
            with open('/proc/%d/stat' % pid) as stream:
                pid = int(stream.read().rsplit(')', 1)[1].split()[1])
        except FileNotFoundError:
            return False
    return True

def sweep(sig):
    # pidfd PID yeniden kullanımına karşı kimliği sabitler. Ebeveyn ölünce
    # yeniden ebeveynlenen çocuklar sonraki turda tekrar bulunur.
    pending = list(children(os.getpid()))
    seen = set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            continue
        try:
            if not owned(pid):
                continue
            pending.extend(children(pid))
            try:
                signal.pidfd_send_signal(fd, sig)
            except ProcessLookupError:
                pass
        finally:
            os.close(fd)

while True:
    alive = reap()
    now = time.monotonic()
    if cancelled or now - started >= limit:
        aborted = True
    if not alive:
        # ECHILD: sahip olunan ağacın tamamı waitpid ile toplanmıştır.
        break
    if aborted or status is not None:
        if cleanup is None:
            cleanup = now
            strays = status is not None and not aborted
        sweep(signal.SIGTERM if now - cleanup < grace else signal.SIGKILL)
    time.sleep(0.02)
# Bariyer yalnız ECHILD sonrasında bırakılır; torunların FD taşıması gerekmez.
if kilit_fd is not None:
    os.close(kilit_fd)
# Bu makbuz yalnız ECHILD sonrasında yazılır; çıkış kodu tek başına kanıt değildir.
if tamam_fd is not None:
    os.write(tamam_fd, b'1')
    os.close(tamam_fd)
if aborted:
    print('ISLEM_AGACI: temizlendi (timeout/iptal; ECHILD)', file=sys.stderr, flush=True)
    sys.exit(124)
if strays:
    print('ISLEM_AGACI: komutun bıraktığı torunlar temizlendi', file=sys.stderr, flush=True)
    sys.exit(125)
sys.exit(status if status is not None and status >= 0 else 128 + abs(status or 0))
'''


def komut_agaci(args: list[str], timeout: float, grace: float = 3,
                 *, tamam_fd: int | None = None, kilit_yolu: str | None = None) -> list[str]:
    kanal = [] if tamam_fd is None else ['--tamam-fd', str(tamam_fd)]
    bariyer = [] if kilit_yolu is None else ['--kilit-yolu', str(kilit_yolu)]
    return ['/usr/bin/python3', '-c', YURUTUCU, str(timeout), str(grace), *kanal, *bariyer, *args]
