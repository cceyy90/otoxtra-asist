#!/usr/bin/env python3
"""Güncelleme kurtarma çekirdeği (/guncelle ve /geri_al akışının parçası).

Git çalışma ağacı temizken commit'i bir bundle'a, sanal ortamı bir arşive alır.
Her iki dosya doğrulanmadan snapshot tamamlanmış sayılmaz. Kalıcı çalışma
verileri (.env, data, queue) yerinde bırakılır; eski içerikle ÜZERİNE YAZILMAZ.
Bu modül tek başına servisleri başlatmaz ve ağ veya Telegram kullanmaz.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Callable


class KurtarmaHatasi(RuntimeError):
    pass


# .git/index.lock güvenlik penceresi: bundan genç kilide dokunulmaz (şüpheli
# sayılır). Tarama yarışı ihtimalini elemek içindir; sahiplik kanıtının parçasıdır.
KILIT_GUVEN_PENCERESI = 15


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_file(path: Path) -> None:
    with path.open('rb') as stream:
        os.fsync(stream.fileno())


def _atomic_json(path: Path, data: dict) -> None:
    fd, name = tempfile.mkstemp(prefix='.tmp-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        _fsync_dir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


class Kurtarma:
    """Tek işlemci tarafından, runner ile ortak kilit tutulurken kullanılmalıdır."""

    def __init__(self, repo: Path, venv: Path, durum: Path,
                 hook: Callable[[str], None] | None = None, lock_fd: int | None = None):
        self.repo = Path(repo).resolve()
        self.venv = Path(venv).absolute()
        self.durum = Path(durum).absolute()
        self.durum.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.snapshotlar = self.durum / 'snapshots'
        self.snapshotlar.mkdir(mode=0o700, exist_ok=True)
        self.gunluk = self.durum / 'islem.json'
        self.onceki = self.durum / 'onceki.json'
        self.bozuk = self.durum / 'bozuk.json'
        self.hook = hook or (lambda _asama: None)
        self.pass_fds = (lock_fd,) if lock_fd is not None else ()

    def _git(self, *args: str) -> str:
        result = subprocess.run(['git', *args], cwd=self.repo, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=self.pass_fds)
        if result.returncode:
            raise KurtarmaHatasi(f"git {args[0]} başarısız: {result.stderr.strip()}")
        return result.stdout.strip()

    def _guvenli_agac(self, commit: str) -> None:
        # Git reset --hard, hedefte izlenen bir dosyanın üstüne yazabilir.
        # Kalıcı dosyalar Git ağacında ise ya da izlenmeyen bir dosya hedefle
        # çakışıyorsa kurtarma yapılmaz; günlük güvenli biçimde yerinde kalır.
        protected = {'.env', 'data', 'queue', 'logs', 'backups'}
        target = set(filter(None, self._git('ls-tree', '-rz', '--name-only', commit).split('\0')))
        current_commit = self._git('rev-parse', 'HEAD')
        current = set(filter(None, self._git('ls-tree', '-rz', '--name-only', current_commit).split('\0')))
        for name in target | current:
            if name.split('/', 1)[0] in protected:
                raise KurtarmaHatasi('Git ağacı kalıcı veri içeriyor: ' + name)
        for name in target - current:
            path = self.repo / name
            if os.path.lexists(path):
                raise KurtarmaHatasi('İzlenmeyen dosya geri yükleme ile çakışıyor: ' + name)
            for parent in path.parents:
                if parent == self.repo:
                    break
                if os.path.lexists(parent) and (parent.is_symlink() or not parent.is_dir()):
                    raise KurtarmaHatasi('Geri yükleme yolu çakışıyor: ' + name)

    def _yarim_eklemeleri_temizle(self, eski: str, hedef: str) -> None:
        """Kesilen checkout'un HEAD güncellenmeden bıraktığı yeni dosyaları temizle.

        İşlem öncesi hedefteki yeni yolların varlığı reddedilmiştir. Yine de
        sonradan değiştirilmiş dosyayı silmemek için Git nesnesi ve türü
        eşleşmiyorsa kurtarmayı durdurur; kalıcı veriye dokunmaz.
        """
        eklenen = self._git('diff', '--no-renames', '--diff-filter=A',
                            '--name-only', '-z', eski, hedef).split('\0')
        for name in filter(None, eklenen):
            path = self.repo / name
            if not os.path.lexists(path):
                continue
            entry = self._git('ls-tree', '-z', hedef, '--', name).split('\t', 1)[0].split()
            if len(entry) != 3 or entry[1] != 'blob':
                raise KurtarmaHatasi('Eklenen yol doğrulanamadı: ' + name)
            mode, _, expected = entry
            if mode == '120000' and path.is_symlink():
                result = subprocess.run(['git', 'hash-object', '--stdin'], cwd=self.repo,
                                        input=os.fsencode(os.readlink(path)), stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, pass_fds=self.pass_fds)
                actual = result.stdout.decode('ascii').strip() if result.returncode == 0 else ''
            elif mode in ('100644', '100755') and path.is_file() and not path.is_symlink():
                executable = bool(path.stat().st_mode & 0o111)
                if executable != (mode == '100755'):
                    raise KurtarmaHatasi('Eklenen dosya izinleri değişmiş: ' + name)
                actual = self._git('hash-object', '--path=' + name, '--', name)
            else:
                raise KurtarmaHatasi('Eklenen yolun türü değişmiş: ' + name)
            if actual != expected:
                raise KurtarmaHatasi('Eklenen dosya değişmiş; silinmedi: ' + name)
            path.unlink()
            for parent in path.parents:
                if parent == self.repo:
                    break
                try:
                    parent.rmdir()
                except OSError:
                    break

    @staticmethod
    def _yol_duzet(p: PurePosixPath) -> PurePosixPath:
        """'.' ve '..' parçalarını sözlüksel olarak topla."""
        parcalar: list[str] = []
        for x in p.parts:
            if x in ('.', ''):
                continue
            if x == '..':
                if parcalar and parcalar[-1] != '..':
                    parcalar.pop()
                else:
                    parcalar.append('..')
            else:
                parcalar.append(x)
        return PurePosixPath(*parcalar) if parcalar else PurePosixPath('.')

    @staticmethod
    def _bag_yolu_coz(symlinks: dict[str, str], bilesenler: tuple[str, ...],
                      taban: PurePosixPath, ziyaret: frozenset[str],
                      son_serbest: bool) -> None:
        """Bağ hedefi yolunu bileşen bileşen yürüterek denetle.

        son_serbest=True yalnızca hedef yolunun SON bileşenine uygulanır;
        orada zincir mutlak hedefle kök dışına çıkabilir (gerçek venv
        yapısı: python -> python3 -> /usr/bin/python3). Ara atlamalarda
        kök dışına çıkmak ve döngüsel zincirler güvenli değildir.
        """
        if not bilesenler:
            return
        ilk, kalan = bilesenler[0], bilesenler[1:]
        yol = taban / ilk
        son = not kalan
        ad = str(yol)
        if ad in symlinks:
            if ad in ziyaret:
                raise KurtarmaHatasi('Arşivde döngüsel sembolik bağ zinciri')
            hedef = symlinks[ad]
            if not hedef:
                raise KurtarmaHatasi('Arşivde boş sembolik bağ hedefi')
            if PurePosixPath(hedef).is_absolute():
                if not (son and son_serbest):
                    raise KurtarmaHatasi('Arşivde güvenli olmayan sembolik bağ zinciri')
                return
            yeni = Kurtarma._yol_duzet(yol.parent / hedef)
            if not yeni.parts or yeni.parts[0] != 'venv' or '..' in yeni.parts:
                raise KurtarmaHatasi('Arşivde kök dışına çıkan sembolik bağ hedefi')
            Kurtarma._bag_yolu_coz(symlinks, yeni.parts[1:] + kalan, PurePosixPath('venv'),
                                   ziyaret | {ad}, son_serbest)
        else:
            Kurtarma._bag_yolu_coz(symlinks, kalan, yol, ziyaret, son_serbest)

    @staticmethod
    def _arsiv_denetle(arsiv: tarfile.TarFile) -> None:
        """Çıkarma sırasında arşiv üyelerinin başka dizinlere yazmasını engelle.

        Gerçek venv arşivleri kök dışına çıkan sembolik bağlar içerir
        (bin/python -> python3, bin/python3 -> /usr/bin/python3, lib64 -> lib);
        bunlar tek başına dışarı yazmaz. Tehdit, bir üyenin yazı yolu bir
        sembolik bağdan geçtiğinde ortaya çıkar. Bu yüzden hiçbir üye bir
        sembolik bağın altına giremez ve hiçbir üye bir sembolik bağın adını
        üstlenemez. Yinelenen ad denetimi takma adları da kapatır: 'venv/./x'
        veya 'venv/x/' gibi adlar 'venv/x' ile aynı yola açılır; aksi hâlde
        sembolik bağ açıldıktan sonra aynı yola düzenli dosya yazılarak
        kök dışına çıkılabilirdi.

        Bağ hedefleri (linkname) ayrıca denetlenir: boş hedefler, '..' ile
        venv kökü dışına çıkan bağıl hedefler, '..' içeren gizlenmiş mutlak
        hedefler, döngüsel zincirler ve zincirin ortasından dışarı çıkan
        bağlantılar reddedilir. Mutlak hedefler topluca reddedilmez; gerçek
        venv yorumlayıcı zincirinin kök dışı mutlak bitişi (python3 ->
        /usr/bin/python3) geçerlidir.
        """
        symlinks: dict[str, str] = {}
        members = arsiv.getmembers()
        names: set[str] = set()
        for item in members:
            p = PurePosixPath(item.name)
            if p.is_absolute() or '..' in p.parts or not p.parts or p.parts[0] != 'venv':
                raise KurtarmaHatasi('Arşivde güvensiz yol')
            ad = str(p)
            if ad in names:
                raise KurtarmaHatasi('Arşivde yinelenen yol')
            names.add(ad)
            if not (item.isdir() or item.isfile() or item.issym()):
                raise KurtarmaHatasi('Arşivde desteklenmeyen tür')
            if item.issym():
                symlinks[ad] = item.linkname
        if not any(str(PurePosixPath(item.name)) == 'venv' and item.isdir() for item in members):
            raise KurtarmaHatasi('Arşiv kökü bir dizin değil')
        for item in members:
            p = PurePosixPath(item.name)
            if any(str(parent) in symlinks for parent in p.parents):
                raise KurtarmaHatasi('Arşiv üyesi sembolik bağ içinden geçiyor')
        for ad, hedef in symlinks.items():
            if not hedef:
                raise KurtarmaHatasi('Arşivde boş sembolik bağ hedefi')
            hedef_yolu = PurePosixPath(hedef)
            if hedef_yolu.is_absolute():
                # Mutlak hedefler (ör. /usr/bin/python3) tek başına geçerli;
                # ancak '..' ile gizlenmiş kaçışlar tehlikeli hedeftir.
                if '..' in hedef_yolu.parts:
                    raise KurtarmaHatasi('Arşivde güvenli olmayan sembolik bağ hedefi')
                continue
            yol = Kurtarma._yol_duzet(PurePosixPath(ad).parent / hedef)
            if not yol.parts or yol.parts[0] != 'venv' or '..' in yol.parts:
                raise KurtarmaHatasi('Arşivde kök dışına çıkan sembolik bağ hedefi')
            Kurtarma._bag_yolu_coz(symlinks, yol.parts[1:], PurePosixPath('venv'),
                                   frozenset({ad}), True)

    @staticmethod
    def _kaldir(path: Path) -> None:
        """Sembolik bağı izlemeden kaldır; dizinse tamamen sil."""
        if not os.path.lexists(path):
            return
        if path.is_symlink():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()

    def _artiklari_temizle(self, korunan: Path) -> None:
        """Kurtarma artıklarını temizle, kayıt dışı eski ortamları raporla.

        '.otoxtra-restore-*' çıkarma artıkları snapshot'tan yeniden
        üretilebilir; silinir. '.otoxtra-eski-venv-*' kayıtları asla burada
        silinmez: yalnızca günlükte kayıtlı ve artık geri dönüş için
        gerekmeyen eski ortam (korunan) kurtarma sonunda ayrıca kaldırılır.
        Kayıt dışı eski ortamlar korunur ve uyarı olarak raporlanır.
        Canlı sanal ortama dokunulmaz.
        """
        canli = self.venv.absolute()
        korunan_ad = korunan.absolute()
        for ad in os.listdir(self.venv.parent):
            yol = self.venv.parent / ad
            if yol.absolute() in (canli, korunan_ad):
                continue
            if ad.startswith('.otoxtra-restore-'):
                self._kaldir(yol)
            elif ad.startswith('.otoxtra-eski-venv-'):
                print(f'UYARI: Kayıt dışı eski sanal ortam korunuyor: {ad}',
                      file=sys.stderr)

    def _eski_ortami_geri_getir(self, eski_venv: Path) -> None:
        """Sağlıksız yeni ortamı kaldırıp ayrılan eski ortamı yerine getir.

        Kesintiye dayanıklıdır: yeni ortam silindikten sonra eski ortam
        taşınırsa günlük yerinde kalır; sonraki kurtarma eksik kalan adımdan
        güvenle devam edebilir.
        """
        if not os.path.lexists(eski_venv):
            raise KurtarmaHatasi('Eski sanal ortam yok; elle inceleme gerekli')
        if os.path.lexists(self.venv):
            self._kaldir(self.venv)
        self.hook('venv_geri_aliniyor')
        os.rename(eski_venv, self.venv)
        _fsync_dir(self.venv.parent)
        self.hook('venv_geri_alindi')

    def olustur(self) -> str:
        """Önceki snapshotlara dokunmadan doğrulanmış yeni bir snapshot üret."""
        if self._git('status', '--porcelain', '--untracked-files=no'):
            raise KurtarmaHatasi('İzlenen dosyalarda yerel değişiklik var')
        commit = self._git('rev-parse', 'HEAD')
        if not re.fullmatch(r'[0-9a-f]{40,64}', commit):
            raise KurtarmaHatasi('Geçersiz commit')
        self._guvenli_agac(commit)
        if self.venv.is_symlink() or not (self.venv / 'bin/python').is_file():
            raise KurtarmaHatasi('Sanal ortam Python yorumlayıcısı eksik')
        check = subprocess.run([str(self.venv / 'bin/python'), '-m', 'pip', 'check'],
                               cwd=self.repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               pass_fds=self.pass_fds)
        if check.returncode:
            raise KurtarmaHatasi('Mevcut bağımlılıklar sağlıklı değil: ' + check.stdout[-1000:])
        kimlik = uuid.uuid4().hex
        gecici = Path(tempfile.mkdtemp(prefix='.hazirlik-', dir=self.snapshotlar))
        try:
            bundle = gecici / 'kod.bundle'
            self._git('bundle', 'create', str(bundle), 'HEAD')
            self._git('bundle', 'verify', str(bundle))
            _fsync_file(bundle)
            arsiv = gecici / 'venv.tar.gz'
            with tarfile.open(arsiv, 'w:gz', dereference=False) as tar:
                tar.add(self.venv, arcname='venv')
            _fsync_file(arsiv)
            self.hook('snapshot_arsiv_yazildi')
            with tarfile.open(arsiv, 'r:gz') as tar:
                self._arsiv_denetle(tar)
                # getmembers yalnızca başlıkları okur; her dosyanın da sonuna kadar okunması gerekir.
                for member in tar:
                    if member.isfile():
                        stream = tar.extractfile(member)
                        if stream is None:
                            raise KurtarmaHatasi('Arşiv üyesi okunamadı')
                        with stream:
                            while stream.read(1024 * 1024):
                                pass
            # Açılabilirlik ve bağımlılık tutarlılığını yalıtılmış bir açma alanında
            # doğrula; yalnızca arşivin başlıklarını okumak yeterli değildir.
            with tempfile.TemporaryDirectory(prefix='denetim-', dir=gecici) as staging:
                with tarfile.open(arsiv, 'r:gz') as tar:
                    self._arsiv_denetle(tar)
                    tar.extractall(staging)
                python = Path(staging) / 'venv/bin/python'
                check = subprocess.run([str(python), '-m', 'pip', 'check'], cwd=self.repo,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       pass_fds=self.pass_fds)
                if check.returncode:
                    raise KurtarmaHatasi('Snapshot bağımlılık denetimi başarısız: ' + check.stdout[-1000:])
            meta = {'format': 1, 'commit': commit, 'bundle_sha256': _sha256(bundle),
                    'venv_sha256': _sha256(arsiv)}
            _atomic_json(gecici / 'manifest.json', meta)
            self._dogrula_yol(gecici)
            hedef = self.snapshotlar / kimlik
            os.rename(gecici, hedef)
            _fsync_dir(self.snapshotlar)
            return kimlik
        finally:
            if gecici.exists():
                shutil.rmtree(gecici)

    def _dogrula_yol(self, path: Path) -> dict:
        try:
            meta = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
            if meta.get('format') != 1 or not re.fullmatch(r'[0-9a-f]{40,64}', meta['commit']):
                raise ValueError('manifest')
            if _sha256(path / 'kod.bundle') != meta['bundle_sha256']:
                raise ValueError('bundle hash')
            if _sha256(path / 'venv.tar.gz') != meta['venv_sha256']:
                raise ValueError('venv hash')
            self._git('bundle', 'verify', str(path / 'kod.bundle'))
            heads = self._git('bundle', 'list-heads', str(path / 'kod.bundle')).splitlines()
            if not any(line.split() == [meta['commit'], 'HEAD'] for line in heads):
                raise ValueError('bundle commit')
            with tarfile.open(path / 'venv.tar.gz', 'r:gz') as tar:
                self._arsiv_denetle(tar)
            return meta
        except (OSError, ValueError, KeyError, tarfile.TarError, json.JSONDecodeError) as exc:
            raise KurtarmaHatasi(f'Snapshot doğrulanamadı: {exc}') from exc

    def dogrula(self, kimlik: str) -> dict:
        if not re.fullmatch(r'[a-f0-9]{32}', kimlik):
            raise KurtarmaHatasi('Geçersiz snapshot kimliği')
        return self._dogrula_yol(self.snapshotlar / kimlik)

    def onceki_oku(self) -> str | None:
        if not self.onceki.exists():
            return None
        try:
            data = json.loads(self.onceki.read_text(encoding='utf-8'))
            sid = data['snapshot']
            meta = self.dogrula(sid)
            if data.get('format') != 1 or data['commit'] != meta['commit']:
                raise ValueError('önceki snapshot bilgisi hatalı')
            return sid
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise KurtarmaHatasi(f'Önceki snapshot okunamadı: {exc}') from exc

    def _index_kilidi_durumu(self) -> str:
        """'.git/index.lock' için sahiplik denetimi.

        Dönen değer: 'yok' | 'canli' | 'supheli' | 'sahipsiz'. Yalnızca
        sahipsizliği güvenilir biçimde KANITLANAN kilit 'sahipsiz' sayılır:
        kilit yaşı güvenlik penceresini doldurmalı, kilidi açık tutan süreç
        bulunmamalı ve depo üzerinde çalışan bir Git işlemi görülmemelidir.
        Her şüphe 'supheli' döndürür.
        """
        yol = self.repo / '.git/index.lock'
        if not os.path.lexists(yol):
            return 'yok'
        try:
            kilic = yol.stat()
            yas = time.time() - kilic.st_mtime
        except OSError:
            return 'supheli'
        repo_yolu = str(self.repo)
        try:
            surecler = os.listdir('/proc')
        except OSError:
            return 'supheli'
        for girdi in surecler:
            if not girdi.isdigit():
                continue
            # (a) Kilidi açık tutan süreç (aynı kullanıcının fd'leri görünür).
            try:
                for fd in os.listdir(f'/proc/{girdi}/fd'):
                    try:
                        st = os.stat(f'/proc/{girdi}/fd/{fd}')
                    except OSError:
                        continue
                    if st.st_ino == kilic.st_ino and st.st_dev == kilic.st_dev:
                        return 'canli'
            except OSError:
                pass  # fd listesi okunamıyor (başka kullanıcı); ad denetimi yeterli
            # (b) Git süreçleri.
            try:
                comm = Path(f'/proc/{girdi}/comm').read_text().strip()
                cmdline = Path(f'/proc/{girdi}/cmdline').read_bytes() \
                    .replace(b'\x00', b' ').decode('utf-8', 'replace')
            except OSError:
                continue
            git_gibi = (comm == 'git' or comm.startswith('git-')
                        or cmdline.startswith('git ') or '/git ' in cmdline)
            if not git_gibi:
                continue
            try:
                cwd = os.readlink(f'/proc/{girdi}/cwd')
            except OSError:
                return 'supheli'  # başka kullanıcının Git'i; emin değiliz
            if cwd == repo_yolu or repo_yolu in cmdline:
                return 'canli'
        if yas < KILIT_GUVEN_PENCERESI:
            return 'supheli'  # çok taze: tarama yarışı ihtimali
        return 'sahipsiz'

    def _index_kilidi_denetle(self) -> None:
        """index.lock politikası: aktif kilide ASLA dokunulmaz.

        Yalnızca sahipsizliği kanıtlanan kilit SİLİNMEZ; karantinaya alınır
        (yeniden adlandırılır) ve raporlanır. Canlı veya şüpheli durumda
        işlem durdurulur; kilit olduğu gibi bırakılır.
        """
        yol = self.repo / '.git/index.lock'
        durum = self._index_kilidi_durumu()
        if durum == 'yok':
            return
        if durum == 'canli':
            raise KurtarmaHatasi('Git index.lock aktif bir işleme ait; '
                                 'dokunulmadı, işlem durduruldu')
        if durum == 'supheli':
            raise KurtarmaHatasi('Git index.lock sahibi doğrulanamadı (şüpheli); '
                                 'elle inceleme gerekli, dokunulmadı')
        damga = time.strftime('%Y%m%d-%H%M%S')
        hedef = yol.parent / f'index.lock.kurtarma-{damga}'
        try:
            os.rename(yol, hedef)
        except OSError as exc:
            raise KurtarmaHatasi(f'Git index.lock karantinaya alınamadı: {exc}') from exc
        print(f'UYARI: Sahipsiz Git index.lock karantinaya alındı (silinmedi): '
              f'{hedef}', file=sys.stderr)

    def gunluk_baslat(self, kimlik: str, hedef: str, islem: str = 'guncelle') -> None:
        if self.gunluk.exists():
            raise KurtarmaHatasi('Kurtarılması gereken işlem zaten var')
        meta = self.dogrula(kimlik)
        self._index_kilidi_denetle()
        if not re.fullmatch(r'[0-9a-f]{40,64}', hedef) or islem not in ('guncelle', 'geri_al'):
            raise KurtarmaHatasi('Geçersiz hedef commit veya işlem')
        # Önceki işaretçi de kaydedilir. Başarı işaretçisi yazıldıktan sonra
        # günlük silinmeden kesinti olursa, kurtarma eski işaretçiyi geri kurar.
        # Eski venv için sabit bir ad da kaydedilir; böylece yarım kalmış her
        # deneme aynı adı kullanır, ortam sahipsiz kalmaz veya yanlış adlı bir
        # artığa geri dönülmez.
        onceki = self.onceki_oku()
        _atomic_json(self.gunluk, {'format': 1, 'snapshot': kimlik, 'eski': meta['commit'],
                                  'hedef': hedef, 'asama': 'hazir', 'islem': islem,
                                  'onceki': onceki, 'reddet': False,
                                  'eski_venv': uuid.uuid4().hex})

    def reddet(self) -> None:
        data = self._gunluk_oku()
        data['reddet'] = True
        _atomic_json(self.gunluk, data)

    def basariyla_bitir(self) -> None:
        data = self._gunluk_oku()
        if data.get('islem') != 'guncelle' or data['asama'] != 'saglik':
            raise KurtarmaHatasi('Sağlık kontrolü tamamlanmadan işlem onaylanamaz')
        if self._git('rev-parse', 'HEAD') != data['hedef']:
            raise KurtarmaHatasi('Başarılı sürüm HEAD ile uyuşmuyor')
        self.dogrula(data['snapshot'])
        os.sync()
        _atomic_json(self.onceki, {'format': 1, 'snapshot': data['snapshot'], 'commit': data['eski']})
        self.hook('onceki_isaretci_yazildi')
        self.gunluk.unlink()
        _fsync_dir(self.durum)

    def asama_yaz(self, asama: str) -> None:
        if asama not in ('hazir', 'kod', 'paket', 'saglik', 'geri_yukleniyor'):
            raise KurtarmaHatasi('Geçersiz işlem aşaması')
        data = self._gunluk_oku()
        data['asama'] = asama
        _atomic_json(self.gunluk, data)

    def _gunluk_oku(self) -> dict:
        try:
            data = json.loads(self.gunluk.read_text(encoding='utf-8'))
            if data.get('format') != 1 or data['asama'] not in ('hazir', 'kod', 'paket', 'saglik', 'geri_yukleniyor'):
                raise ValueError('geçersiz aşama')
            meta = self.dogrula(data['snapshot'])
            if data['eski'] != meta['commit'] or not re.fullmatch(r'[0-9a-f]{40,64}', data['hedef']):
                raise ValueError('geçersiz commit')
            if 'islem' in data and data['islem'] not in ('guncelle', 'geri_al'):
                raise ValueError('geçersiz işlem')
            if 'eski_venv' in data and not re.fullmatch(r'[a-f0-9]{32}', str(data['eski_venv'])):
                raise ValueError('geçersiz eski ortam kaydı')
            if 'onceki' in data and data['onceki'] is not None:
                self.dogrula(data['onceki'])
            if 'reddet' in data and not isinstance(data['reddet'], bool):
                raise ValueError('geçersiz ret kaydı')
            return data
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise KurtarmaHatasi(f'İşlem günlüğü okunamadı: {exc}') from exc

    def kurtar(self) -> bool:
        """Günlük varsa doğrulanmış snapshotı geri yükle; tekrar çağırmak güvenlidir.

        Hata durumunda günlük yerinde kalır; çağıran servisleri başlatmamalıdır.
        Yeni ortam sağlıksız çıkarsa ayrılan eski ortam geri getirilir.
        Başarıda yalnızca geri yükleme tamamlandıktan sonra günlük kaldırılır.
        """
        if not os.path.lexists(self.gunluk):
            return False
        data = self._gunluk_oku()
        self._index_kilidi_denetle()
        mevcut = self._git('rev-parse', 'HEAD')
        if mevcut not in (data['eski'], data['hedef']):
            raise KurtarmaHatasi('Git HEAD işlemle uyuşmuyor; elle inceleme gerekli')
        self._guvenli_agac(data['eski'])
        self.asama_yaz('geri_yukleniyor')
        snapshot = self.snapshotlar / data['snapshot']
        self._git('fetch', '--no-tags', str(snapshot / 'kod.bundle'), 'HEAD')
        self._git('reset', '--hard', data['eski'])
        self._yarim_eklemeleri_temizle(data['eski'], data['hedef'])
        self.hook('kod_geri_yuklendi')
        # Eski venv'in adı günlükte sabittir; her deneme aynı adı kullanır.
        # Eski günlüklerde ad yoksa kullanılmadan önce kaydedilir.
        if 'eski_venv' not in data:
            data['eski_venv'] = uuid.uuid4().hex
            _atomic_json(self.gunluk, data)
        eski_venv = self.venv.parent / ('.otoxtra-eski-venv-' + data['eski_venv'])
        if self.venv.absolute() == eski_venv.absolute():
            raise KurtarmaHatasi('Sanal ortam yolu eski ortam kaydıyla çakışıyor')
        # Kesilmiş denemelerden kalan yeniden üretilebilir çıkarma artıkları;
        # kayıt dışı eski ortamlar silinmez, korunur ve raporlanır.
        self._artiklari_temizle(eski_venv)
        stage = Path(tempfile.mkdtemp(prefix='.otoxtra-restore-', dir=self.venv.parent))
        try:
            with tarfile.open(snapshot / 'venv.tar.gz', 'r:gz') as tar:
                self._arsiv_denetle(tar)
                tar.extractall(stage)
            if not (stage / 'venv/bin/python').is_file():
                raise KurtarmaHatasi('Snapshot Python yorumlayıcısı eksik')
            self.hook('venv_cikarildi')
            if self.venv.exists() or self.venv.is_symlink():
                if os.path.lexists(eski_venv):
                    # Önceki denemenin yeni ortamı yerinde kalmış; snapshot'tan
                    # yeniden üretilebilir. Eski ortam değildir, doğrudan kaldır.
                    self._kaldir(self.venv)
                else:
                    os.rename(self.venv, eski_venv)
                _fsync_dir(self.venv.parent)
            self.hook('venv_ayrildi')
            os.rename(stage / 'venv', self.venv)
            _fsync_dir(self.venv.parent)
            self.hook('venv_yuklendi')
            result = subprocess.run([str(self.venv / 'bin/python'), '-m', 'pip', 'check'],
                                    cwd=self.repo, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, pass_fds=self.pass_fds)
            if result.returncode:
                self.hook('venv_sagliksiz')
                # Yeni ortam sağlıksızsa ayrılan eski ortam geri getirilir;
                # günlük kalır ve sonraki kurtarma yeniden deneyebilir.
                self._eski_ortami_geri_getir(eski_venv)
                raise KurtarmaHatasi('Yeni sanal ortam sağlık denetimi başarısız; '
                                     'eski ortam geri getirildi: ' + result.stdout[-1000:])
            # Yarıda kalan başarı işaretçisini eski haline getir. Geri yükleme
            # tamamlanmadıkça veya bu adım kesilirse günlük kalır ve tekrar denenir.
            if 'onceki' in data:
                if data['onceki'] is None:
                    if self.onceki.exists():
                        self.onceki.unlink()
                        _fsync_dir(self.durum)
                else:
                    previous = self.dogrula(data['onceki'])
                    _atomic_json(self.onceki, {'format': 1, 'snapshot': data['onceki'],
                                               'commit': previous['commit']})
            if data.get('reddet'):
                _atomic_json(self.bozuk, {'format': 1, 'commit': data['hedef']})
            os.sync()
            # Eski ortam ve artıklar günlük silinmeden önce kaldırılır; kesinti
            # olursa kayıt durur ve sonraki kurtarma tamamlanana kadar hiçbir
            # ortam sahipsiz kalmaz. Yalnızca günlüğe kayıtlı eski ortam
            # temizlenir; kayıt dışı olanlar korunur ve raporlanır.
            self._kaldir(eski_venv)
            self._artiklari_temizle(eski_venv)
            self.gunluk.unlink()
            _fsync_dir(self.durum)
            return True
        finally:
            if stage.exists():
                shutil.rmtree(stage)


def main() -> int:
    import argparse
    import fcntl
    import sys

    parser = argparse.ArgumentParser(description='Açılış öncesi yarım işlemi kurtar')
    parser.add_argument('--repo', type=Path, default=Path('/opt/otoxtra'))
    parser.add_argument('--venv', type=Path, default=Path('/var/lib/otoxtra/venv'))
    parser.add_argument('--durum', type=Path, default=Path('/var/lib/otoxtra/guncelleme'))
    args = parser.parse_args()
    try:
        # Güncelleme komutları kapalıyken normal açılışın çalışan runnerı
        # beklemesine gerek yok. Yarım işlem varsa eski güvenli yol korunur.
        if not os.path.lexists(args.durum / 'islem.json'):
            print('Bekleyen işlem yok.')
            return 0
        (args.repo / 'data').mkdir(parents=True, exist_ok=True)
        lock_path = args.repo / 'data/.calisiyor.lock'
        fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND |
                     getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'a') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            recovered = Kurtarma(args.repo, args.venv, args.durum, lock_fd=lock.fileno()).kurtar()
        print('Yarım işlem kurtarıldı.' if recovered else 'Bekleyen işlem yok.')
        return 0
    except (OSError, KurtarmaHatasi) as exc:
        print(f'Kurtarma başarısız; servis başlatılmayacak: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
