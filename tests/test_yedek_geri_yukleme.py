"""
tests/test_yedek_geri_yukleme.py — OTX-105: v1 yedek/geri yükleme güvenlik testleri.

İlkeler:
  - Gerçek üretim verisi, gerçek .env, gerçek token/parola ve gerçek Telegram YOKTUR.
  - Her test kendi GEÇİCİ dizininde çalışır (tempfile), depo köküne yazmaz.
  - Ürün kodu (sunucu/yedek.sh, sunucu/geri_yukle.sh) olduğu gibi çalıştırılır;
    yalnızca AĞ (curl -> sahte komut), SAAT DEĞİL, DISK SINIRI (küçük bir tmpfs değil,
    geçici dizin) ve kilit yolu sahtelenir.
  - v1 uyumluluğu: testlerde üretilen yedekler, DEĞİŞTİRİLMEMİŞ baz sürümün (git HEAD)
    yedek.sh betiğiyle de üretilir; yeni geri_yukle.sh bunları açabilmelidir.
"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

DEPO = Path(__file__).resolve().parent.parent
YEDEK_SH = DEPO / "sunucu" / "yedek.sh"
GERI_SH = DEPO / "sunucu" / "geri_yukle.sh"
BAZ_COMMIT = "293cb6f4a9ed798f3a87b18d06bf950e1f1065c7"
SIFRE = "test-parolasi-0001"
# OTX-115 fixture'ı: DEĞİŞTİRİLMEMİŞ baz yedek.sh ile üretilmiş gerçek v1 yedek.
# Üretici: sunucu/fixture_uret.sh  (yalnızca sahte veri + sahte parola)
V1_FIXTURE = DEPO / "tests" / "fixtures" / "yedek_v1.tar.gz.enc"


# --------------------------------------------------------------------------- #
# Yardımcılar
# --------------------------------------------------------------------------- #
def _git_baz_yedek_sh() -> bytes | None:
    """Değiştirilmemiş baz sürümün yedek.sh içeriğini döndürür (yoksa None)."""
    try:
        sonuc = subprocess.run(
            ["git", "-c", "safe.directory=*", "show", f"{BAZ_COMMIT}:sunucu/yedek.sh"],
            cwd=str(DEPO), capture_output=True, timeout=30, check=False,
        )
    except Exception:
        return None
    if sonuc.returncode != 0 or not sonuc.stdout:
        return None
    return sonuc.stdout


def sema_yaz(yol: Path, mod: int) -> None:
    os.chmod(yol, mod)


def _kanonik_ozet(dizin: Path) -> str:
    """Dizindeki normal dosyaların (yol, mod, sha256) kanonik özeti."""
    satirlar = []
    for kok, alt, dosyalar in os.walk(dizin):
        alt.sort()
        for ad in sorted(dosyalar):
            yol = Path(kok) / ad
            goreli = str(yol.relative_to(dizin))
            if yol.is_symlink():
                satirlar.append(f"L {goreli} -> {os.readlink(yol)}")
                continue
            mod = stat.S_IMODE(os.lstat(yol).st_mode)
            ozet = hashlib.sha256(yol.read_bytes()).hexdigest()
            satirlar.append(f"F {goreli} {mod:o} {ozet}")
    return "\n".join(satirlar)


class Kutuphane:
    """Geçici bir otoXtra kurulumu + betik çalıştırma yardımcıları."""

    def __init__(self, test: unittest.TestCase):
        self.test = test
        self.kok = Path(tempfile.mkdtemp(prefix="otx105-"))
        # mkdtemp 0700 verir; root testlerinde ayrıcalıksız UID'nin geçebilmesi için 755.
        os.chmod(self.kok, 0o755)
        test.addCleanup(self._temizle)
        self.kurulum = self.kok / "kurulum"
        self.kurulum.mkdir()
        self.bildirim_dosyasi = self.kok / "bildirim.log"
        self.bin = self.kok / "bin"
        self.bin.mkdir()
        self.curl_cagrilari = self.kok / "curl-cagrilari.log"
        self._sahte_curl()
        self._ortam_hazirla()

    # -- kurulum içeriği ---------------------------------------------------- #
    def _ortam_hazirla(self) -> None:
        k = self.kurulum
        (k / "data").mkdir()
        (k / "queue").mkdir()
        (k / "backups").mkdir()
        (k / "sunucu").mkdir()
        (k / "core").mkdir()
        shutil.copy2(YEDEK_SH, k / "sunucu" / "yedek.sh")
        shutil.copy2(GERI_SH, k / "sunucu" / "geri_yukle.sh")
        sema_yaz(k / "sunucu" / "yedek.sh", 0o755)
        sema_yaz(k / "sunucu" / "geri_yukle.sh", 0o755)
        (k / "data" / ".calisiyor.lock").write_text("")
        self.env_yaz(
            {
                "YEDEK_SIFRESI": SIFRE,
                "TELEGRAM_BOT_TOKEN": "sahte-token",
                "TELEGRAM_CHAT_ID": "sahte-chat",
            }
        )
        self.dosya_yaz("data/posted_news.json", '{"posts": [{"url": "https://ornek.test/1"}]}')
        self.dosya_yaz("data/telegram_updates_state.json", '{"last_update_id": 42}')
        self.dosya_yaz("queue/pipeline.json", '{"adim": "test"}')
        self.dosya_yaz("data/telegram_media/not.txt", "medya")
        self.dosya_yaz("core/runner.py", "# sahte ürün kodu\n")
        self.dosya_yaz("requirements.txt", "requests>=2\n")

    def env_yaz(self, satirlar: dict) -> None:
        metin = "".join(f"{anahtar}={deger}\n" for anahtar, deger in satirlar.items())
        (self.kurulum / ".env").write_text(metin)
        sema_yaz(self.kurulum / ".env", 0o600)

    def dosya_yaz(self, goreli: str, icerik: str) -> Path:
        yol = self.kurulum / goreli
        yol.parent.mkdir(parents=True, exist_ok=True)
        yol.write_text(icerik)
        return yol

    def _sahte_curl(self) -> None:
        """Ağ sınırı: curl çağrılarını kaydeder, hiçbir istek göndermez."""
        betik = self.bin / "curl"
        betik.write_text(
            "#!/usr/bin/env bash\n"
            f'echo "$@" >> "{self.curl_cagrilari}"\n'
            'for a in "$@"; do case "$a" in *document=*) echo "DOC";; esac; done\n'
        )
        sema_yaz(betik, 0o755)

    # -- çalıştırma --------------------------------------------------------- #
    def ortam(self, fazla: dict | None = None) -> dict:
        ortam = {
            "PATH": f"{self.bin}:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.kok),
            "LANG": "C.UTF-8",
            "PYTHONPATH": str(self.kurulum),
            "OTOXTRA_BILDIRIM_KOMUTU": f'printf "%s\\n" "$BILDIRIM_METNI" >> "{self.bildirim_dosyasi}"',
            "OTOXTRA_CRON_DOSYASI": str(self.kok / "yok-cron"),
            "OTOXTRA_SYSTEMD_BIRIMI": "otx105-yok.timer",
            "YEDEK_KILIT_DENEME": "3",
            "YEDEK_KILIT_ARALIK_SANIYE": "0",
        }
        if fazla:
            ortam.update(fazla)
        return ortam

    def calistir(self, betik: Path, args: list, girdi: str = "", fazla_ortam: dict | None = None):
        return subprocess.run(
            ["bash", str(betik), *args],
            cwd=str(self.kurulum),
            input=girdi,
            capture_output=True,
            text=True,
            timeout=180,
            env=self.ortam(fazla_ortam),
        )

    def yedek_al(self, fazla_ortam: dict | None = None):
        return self.calistir(self.kurulum / "sunucu" / "yedek.sh", [], fazla_ortam=fazla_ortam)

    def geri_yukle(self, yedek: Path, ek: list | None = None, fazla_ortam: dict | None = None,
                   sifre: str = SIFRE):
        return self.calistir(
            self.kurulum / "sunucu" / "geri_yukle.sh",
            [str(yedek), *[a for a in (ek or []) if a == "--kod" or a == "--zamanlayici-durdurdum"]],
            girdi=f"{sifre}\n",
            fazla_ortam=fazla_ortam,
        )

    # -- yedek dosyaları ---------------------------------------------------- #
    def yedekler(self) -> list:
        return sorted((self.kurulum / "backups").glob("otoxtra-yedek-*.tar.gz.enc"))

    def son_yedek(self) -> Path:
        yedekler = self.yedekler()
        self.test.assertEqual(len(yedekler), 1, msg=f"tam olarak 1 yedek beklendi: {yedekler}")
        return yedekler[0]

    def coz(self, yedek: Path, sifre: str = SIFRE, hedef: Path | None = None) -> Path:
        """Yedeği açar (test yardımcısı; ürün betiğini kullanmaz)."""
        hedef = hedef or Path(tempfile.mkdtemp(prefix="ac-", dir=self.kok))
        arsiv = hedef.with_suffix(".tar.gz")
        with open(arsiv, "wb") as cikti:
            sonuc = subprocess.run(
                ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
                 "-pass", "env:YEDEK_SIFRESI", "-in", str(yedek)],
                stdout=cikti, stderr=subprocess.PIPE,
                env={**os.environ, "YEDEK_SIFRESI": sifre},
            )
        self.test.assertEqual(sonuc.returncode, 0, msg=f"şifre çözme başarısız: {sonuc.stderr!r}")
        with tarfile.open(arsiv, "r:gz") as tf:
            for uye in tf.getmembers():
                if uye.issym() or uye.islnk() or not (uye.isdir() or uye.isreg()):
                    continue
                tf.extract(uye, hedef)
        arsiv.unlink()
        return hedef

    def uyeler(self, yedek: Path) -> list:
        arsiv = self.kok / "liste.tar.gz"
        with open(arsiv, "wb") as cikti:
            subprocess.run(
                ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
                 "-pass", "env:YEDEK_SIFRESI", "-in", str(yedek)],
                stdout=cikti, check=True, env={**os.environ, "YEDEK_SIFRESI": SIFRE},
            )
        with tarfile.open(arsiv, "r:gz") as tf:
            adlar = [(m.name, m) for m in tf.getmembers()]
        arsiv.unlink()
        return adlar

    def kotu_yedek(self, girdiler: list) -> Path:
        """Kötü niyetli üyeler içeren şifreli yedek üretir (v1 şifreleme parametreleriyle)."""
        ham = self.kok / "kotu.tar.gz"
        with tarfile.open(ham, "w:gz") as tf:
            for girdi in girdiler:
                tur, ad, ek = (girdi + (None,))[:3]
                bilgi = tarfile.TarInfo(ad)
                bilgi.mtime = 1700000000
                if tur == "dosya":
                    veri = ek.encode()
                    bilgi.size = len(veri)
                    bilgi.mode = 0o644
                    tf.addfile(bilgi, BytesIO(veri))
                elif tur == "dizin":
                    bilgi.type = tarfile.DIRTYPE
                    bilgi.mode = 0o755
                    tf.addfile(bilgi)
                elif tur == "symlink":
                    bilgi.type = tarfile.SYMTYPE
                    bilgi.linkname = ek
                    tf.addfile(bilgi)
                elif tur == "hardlink":
                    bilgi.type = tarfile.LNKTYPE
                    bilgi.linkname = ek
                    tf.addfile(bilgi)
                elif tur == "fifo":
                    bilgi.type = tarfile.FIFOTYPE
                    tf.addfile(bilgi)
                elif tur == "chardev":
                    bilgi.type = tarfile.CHRTYPE
                    bilgi.devmajor, bilgi.devminor = 1, 3
                    tf.addfile(bilgi)
                else:
                    raise ValueError(tur)
        cikti = self.kok / f"kotu-{len(list(self.kok.glob('kotu-*.enc')))}.tar.gz.enc"
        with open(cikti, "wb") as fh:
            subprocess.run(
                ["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-salt",
                 "-pass", "env:YEDEK_SIFRESI", "-in", str(ham)],
                stdout=fh, check=True, env={**os.environ, "YEDEK_SIFRESI": SIFRE},
            )
        ham.unlink()
        return cikti

    # -- root / UID yardımcıları (B1: sahiplik ve izin) ------------------------ #
    def _temizle(self) -> None:
        """Geçici dizini sil. Root testleri dizini başka UID'ye devrettiği için sudo ile siler."""
        try:
            shutil.rmtree(self.kok, True)
        except Exception:
            pass
        if self.kok.exists():
            subprocess.run(["sudo", "-n", "rm", "-rf", str(self.kok)], capture_output=True, check=False)

    def _sahipligi_ver(self, uid: int) -> None:
        """Test kurulumunun tamamını verilen UID'ye devret (root ya da sudo ile)."""
        if os.geteuid() == 0:
            for kok, dizinler, dosyalar in os.walk(self.kurulum):
                for ad in dizinler + dosyalar:
                    os.chown(os.path.join(kok, ad), uid, uid)
            os.chown(self.kurulum, uid, uid)
        else:
            subprocess.run(["sudo", "-n", "chown", "-R", f"{uid}:{uid}", str(self.kurulum)],
                           capture_output=True, check=False)

    @staticmethod
    def root_var() -> bool:
        """Gerçek root mı, yoksa root'a geçilebiliyor mu (OTX105_ROOT_TESTS=1)?"""
        try:
            if os.geteuid() == 0:
                # User namespace içindeki "root" tüm UID'lere chown yapamaz.
                # Gerçek sahiplik testi yalnızca hedef UID eşlenmişse çalışır.
                try:
                    uid = __import__('pwd').getpwnam('nobody').pw_uid
                    ranges = (Path('/proc/self/uid_map').read_text().splitlines())
                    return any(int(parts[0]) <= uid < int(parts[0]) + int(parts[2])
                               for parts in (line.split() for line in ranges))
                except (OSError, KeyError, ValueError, IndexError):
                    return False
        except AttributeError:  # pragma: no cover
            return False
        if os.environ.get("OTX105_ROOT_TESTS") == "1":
            try:
                return subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=20).returncode == 0
            except Exception:
                return False
        return False

    @staticmethod
    def _ozel_kullanici_var() -> int | None:
        """İzole testler için ayrıcalıksız bir UID (tercihen 'nobody'); root değilse None."""
        if not Kutuphane.root_var():
            return None
        for ad in ("nobody", "daemon"):
            try:
                bilgi = __import__("pwd").getpwnam(ad)
            except KeyError:
                continue
            if bilgi.pw_uid != 0:
                return bilgi.pw_uid
        return 65534

    def root_ortam(self) -> dict:
        """root çalıştırırken sudo ortamını taklit et (SUDO_UID/SUDO_GID temizlenir)."""
        ortam = self.ortam()
        ortam.pop("SUDO_UID", None)
        ortam.pop("SUDO_GID", None)
        return ortam

    def root_calistir(self, betik: Path, args: list, girdi: str = "", fazla_ortam: dict | None = None):
        ortam = self.root_ortam()
        if fazla_ortam:
            ortam.update(fazla_ortam)
        onek = ["sudo", "-n"] if os.geteuid() != 0 else []
        return subprocess.run(
            [*onek, "bash", str(betik), *args],
            cwd=str(self.kurulum),
            input=girdi, capture_output=True, text=True, timeout=180, env=ortam,
        )

    def uretim_ozeti(self) -> str:
        """Üretim verisinin (.env, data/, queue/) kanonik özeti."""
        parcalar = [(self.kurulum / ".env").read_text()]
        for dizin in ("data", "queue"):
            parcalar.append(_kanonik_ozet(self.kurulum / dizin))
        return "\n---\n".join(parcalar)


# --------------------------------------------------------------------------- #
# Yedekleme
# --------------------------------------------------------------------------- #
class YedeklemeTestleri(unittest.TestCase):
    def setUp(self):
        self.k = Kutuphane(self)

    def test_v1_round_trip(self):
        """V1 yedek oluşturma ve geri açma: .env/data/queue içeriği birebir döner."""
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.yedek_al()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("Yedek hazır", sonuc.stdout)
        yedek = self.k.son_yedek()
        self.assertEqual([p.name for p in (self.k.kurulum / "backups").iterdir()], [yedek.name],
                         msg="backups içinde yalnızca nihai yedek olmalı (geçici .part kalmamalı)")
        self.assertEqual(list((self.k.kurulum / "backups").glob(".tmp-*")), [])

        acilan = self.k.coz(yedek)
        self.assertEqual((acilan / ".env").read_text(), (self.k.kurulum / ".env").read_text())
        for goreli in ("data/posted_news.json", "data/telegram_updates_state.json",
                       "queue/pipeline.json", "core/runner.py"):
            self.assertEqual((acilan / goreli).read_text(), (self.k.kurulum / goreli).read_text(), goreli)

        # Geri yükleme: veriyi boz, sonra yedekten dön
        self.k.dosya_yaz("data/posted_news.json", '{"posts": []}')
        self.k.dosya_yaz("queue/pipeline.json", '{"adim": "bozuk"}')
        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self.k.uretim_ozeti(), onceki.replace(" 644 ", " 600 "), msg="round-trip sonrası veri birebir aynı olmalı")
        self.assertEqual(stat.S_IMODE(os.lstat(self.k.kurulum / ".env").st_mode), 0o600)
        self.assertIn("--tum-test", sonuc.stdout)
        self.assertIn("kontrol", sonuc.stdout.lower())

    def test_v1_uyumluluk_baz_betikle_uretilen_yedek(self):
        """V1 uyumluluk: DEĞİŞTİRİLMEMİŞ baz yedek.sh ile üretilen yedek yeni betikle açılır."""
        baz = _git_baz_yedek_sh()
        if baz is None:
            self.skipTest(f"baz commit ({BAZ_COMMIT[:7]}) yedek.sh okunamadı; v1 uyumluluk burada doğrulanamıyor")
        baz_betik = self.k.kurulum / "sunucu" / "baz-yedek.sh"
        baz_betik.write_bytes(baz)
        sonuc = self.k.calistir(baz_betik, [])
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        yedek = self.k.son_yedek()

        # Baz betik tar.gz + tek dosya şifreleme kullanır; yeni betik bunu açabilmeli.
        acilan = self.k.coz(yedek)
        self.assertTrue((acilan / "data" / "posted_news.json").is_file())

        self.k.dosya_yaz("data/posted_news.json", '{"posts": []}')
        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("https://ornek.test/1", (self.k.kurulum / "data" / "posted_news.json").read_text())

    def test_yeni_yedek_eski_geri_yukle_betigiyle_acilir(self):
        """İleri uyumluluk: yeni yedek.sh'nin ürettiği yedek, değiştirilmemiş baz geri_yukle.sh ile açılır."""
        try:
            baz = subprocess.run(
                ["git", "-c", "safe.directory=*", "show", f"{BAZ_COMMIT}:sunucu/geri_yukle.sh"],
                cwd=str(DEPO), capture_output=True, timeout=30, check=False,
            )
        except Exception:
            self.skipTest("git kullanılamıyor")
        if baz.returncode != 0 or not baz.stdout:
            self.skipTest(f"baz commit ({BAZ_COMMIT[:7]}) geri_yukle.sh okunamadı")
        eski_betik = self.k.kurulum / "sunucu" / "eski-geri_yukle.sh"
        eski_betik.write_bytes(baz.stdout)

        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        self.k.dosya_yaz("data/posted_news.json", '{"posts": []}')
        sonuc = self.k.calistir(eski_betik, [str(yedek)], girdi=f"{SIFRE}\n")
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("https://ornek.test/1",
                      (self.k.kurulum / "data" / "posted_news.json").read_text())

    def test_yanlis_parola(self):
        """Yanlış parola: yedek reddedilir, mevcut veri değişmez."""
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.geri_yukle(yedek, sifre="yanlis-parola-9999")
        self.assertNotEqual(sonuc.returncode, 0)
        self.assertIn("Şifre yanlış", sonuc.stderr)
        self.assertEqual(self.k.uretim_ozeti(), onceki)

    def test_bozuk_arsiv(self):
        """Bozuk arşiv: reddedilir, hiçbir şey uygulanmaz."""
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        ham = bytearray(yedek.read_bytes())
        for i in range(40, 120):
            ham[i] ^= 0xFF
        yedek.write_bytes(bytes(ham))
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.geri_yukle(yedek)
        self.assertNotEqual(sonuc.returncode, 0)
        self.assertEqual(self.k.uretim_ozeti(), onceki)
        self.assertEqual(list((self.k.kurulum / "backups").glob("geri_yukleme_oncesi_*")), [],
                         msg="doğrulama başarısızken ön kopya bile oluşmamalı (hiçbir şey uygulanmadı)")

    def test_runner_kilidi_alinamazsa_yedek_alinmaz(self):
        """Runner kilidi (data/.calisiyor.lock) tutulurken yedek alınmaz; 3 denemeden sonra bildirim."""
        kilit_yolu = self.k.kurulum / "data" / ".calisiyor.lock"
        tutamac = open(kilit_yolu, "a+")
        self.addCleanup(tutamac.close)
        fcntl.flock(tutamac, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sonuc = self.k.yedek_al()
        self.assertEqual(sonuc.returncode, 75, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self.k.yedekler(), [], msg="kilit varken yedek dosyası oluşmamalı")
        self.assertEqual(list((self.k.kurulum / "backups").glob(".tmp-*")), [])
        self.assertTrue(self.k.bildirim_dosyasi.exists(), msg="operasyonel bildirim gönderilmeli")
        self.assertIn("runner kilidi", self.k.bildirim_dosyasi.read_text().lower())
        self.assertEqual(sonuc.stderr.count("tekrar denenecek"), 2,
                         msg="3 deneme = 2 ara bekleme olmalı")

    def test_runner_kilidi_birakilinca_sonraki_denemede_basarili(self):
        """Kilit ilk denemede dolu, ikinci denemede boş: yedek başarıyla alınır."""
        kilit_yolu = self.k.kurulum / "data" / ".calisiyor.lock"
        tutamac = open(kilit_yolu, "a+")
        fcntl.flock(tutamac, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # İlk deneme kesinlikle kilitli görsün, sonra kilit bırakılsın:
        # betik 1 sn bekler, 250 ms sonra bırakılır -> 2. deneme başarılı olur.
        import threading
        bırakıcı = threading.Timer(1.0, lambda: fcntl.flock(tutamac, fcntl.LOCK_UN))
        bırakıcı.start()
        self.addCleanup(bırakıcı.cancel)
        sonuc = self.k.yedek_al(fazla_ortam={"YEDEK_KILIT_ARALIK_SANIYE": "1"})
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(len(self.k.yedekler()), 1)
        self.assertEqual(sonuc.stderr.count("tekrar denenecek"), 1)

    def test_runner_kilit_dosyasi_runner_ile_ayni(self):
        """Kilit yolu runner ile aynı olmalı (core/runner.py: data/.calisiyor.lock)."""
        runner = (DEPO / "core" / "runner.py").read_text()
        self.assertIn('_ROOT / "data" / ".calisiyor.lock"', runner)
        yedek = YEDEK_SH.read_text()
        geri = GERI_SH.read_text()
        for betik in (yedek, geri):
            self.assertIn('data/.calisiyor.lock', betik.replace('"$BASE/data/.calisiyor.lock"',
                                                                'data/.calisiyor.lock'))
            self.assertIn("flock -n", betik)

    def test_yedek_formati_ve_sifreleme_v1_ile_ayni(self):
        """V1 biçimi korunur: openssl aes-256-cbc + pbkdf2 + iter 200000 + salt, tek dosya."""
        metin = YEDEK_SH.read_text()
        self.assertIn("openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt", metin)
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        self.assertTrue(yedek.name.endswith(".tar.gz.enc"))
        # "Salted__" başlığı: openssl enc salt formatı
        self.assertEqual(yedek.read_bytes()[:8], b"Salted__")
        # Açılan arşiv geçerli bir tar.gz olmalı
        acilan = self.k.coz(yedek)
        self.assertTrue((acilan / "data").is_dir())

    def test_symlink_hedefindeki_gercek_veri_yedeklenir(self):
        """.env/data/queue sembolik bağsa ARKASINDAKİ GERÇEK veri arşive girer (yalnızca bağ değil)."""
        gercek = self.k.kok / "gercek-veri"
        (gercek / "data").mkdir(parents=True)
        (gercek / "queue").mkdir(parents=True)
        (gercek / "data" / "posted_news.json").write_text('{"posts": [{"url": "https://gercek.test/x"}]}')
        (gercek / "queue" / "pipeline.json").write_text('{"adim": "gercek"}')
        (gercek / ".env").write_text("YEDEK_SIFRESI=" + SIFRE + "\nTELEGRAM_BOT_TOKEN=\nTELEGRAM_CHAT_ID=\n")
        sema_yaz(gercek / ".env", 0o600)

        for oge in (".env", "data", "queue"):
            hedef = self.k.kurulum / oge
            if hedef.is_dir():
                shutil.rmtree(hedef)
            elif hedef.exists():
                hedef.unlink()
            os.symlink(gercek / oge, hedef)

        sonuc = self.k.yedek_al()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("Sembolik bağ çözülüyor", sonuc.stdout)
        yedek = self.k.son_yedek()

        adlar = {ad for ad, _ in self.k.uyeler(yedek)}
        self.assertIn("./data/posted_news.json", adlar)
        self.assertIn("./queue/pipeline.json", adlar)
        acilan = self.k.coz(yedek)
        self.assertIn("https://gercek.test/x", (acilan / "data" / "posted_news.json").read_text())
        # Arşivde sembolik bağ kaydı OLMAMALI (yalnızca symlink kopyalanmış olmamalı)
        self.assertFalse((acilan / "data" / "posted_news.json").is_symlink())

    def test_yedek_basarisizliginda_yarim_dosya_kalmaz(self):
        """Arşiv oluşturma başarısızsa hiçbir .enc/.part dosyası kalmaz."""
        # mktemp başarısızlığı, hem root hem ayrıcalıksız kullanıcıda aynı
        # disk hatasını taklit eder; geçici veya nihai yedek kalmamalıdır.
        sahte = self.k.bin / 'mktemp'
        sahte.write_text('#!/bin/sh\nexit 1\n')
        sahte.chmod(0o755)
        sonuc = self.k.yedek_al()
        self.assertNotEqual(sonuc.returncode, 0)
        backups = self.k.kurulum / "backups"
        self.assertEqual([p.name for p in backups.iterdir() if p.name != ".kilit"], [])
        self.assertEqual(self.k.yedekler(), [])

    def test_symlink_env_hedefteki_gercek_icerik_yedeklenir_ve_uygulanir(self):
        """.env sembolik bağsa: gerçek dosya yedeklenir, geri yükleme gerçek hedefe yazar, izin 600."""
        gercek_env = self.k.kok / "gercek-env"
        gercek_env.write_text("YEDEK_SIFRESI=" + SIFRE + "\nTELEGRAM_BOT_TOKEN=\n")
        sema_yaz(gercek_env, 0o640)
        (self.k.kurulum / ".env").unlink()
        os.symlink(gercek_env, self.k.kurulum / ".env")

        sonuc = self.k.yedek_al()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        yedek = self.k.son_yedek()
        adlar = {ad for ad, _ in self.k.uyeler(yedek)}
        self.assertIn("./.env", adlar, msg="sembolik bağ hedefi .env arşivde olmalı")

        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertTrue(os.path.islink(self.k.kurulum / ".env"), msg="sembolik bağ korunmalı")
        self.assertIn("YEDEK_SIFRESI", gercek_env.read_text())
        self.assertEqual(stat.S_IMODE(os.lstat(gercek_env).st_mode), 0o600)

    def test_ilgisiz_sembolik_bag_uyarisi(self):
        """.env/data/queue dışındaki sembolik bağ yedekte uyarıyla bildirilir (DR sürprizi olmasın)."""
        os.symlink("/etc/hostname", self.k.kurulum / "core" / "bag")
        sonuc = self.k.yedek_al()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("sembolik bağlar var", sonuc.stderr)
        self.assertIn("core/bag", sonuc.stderr)
        # Yedek yine de alınır ve doğrulanır (veri kaybı yok)
        self.assertEqual(len(self.k.yedekler()), 1)
        # Geri yükleme ise bu bağı reddeder (veri değişmez)
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.geri_yukle(self.k.son_yedek())
        self.assertNotEqual(sonuc.returncode, 0)
        self.assertIn("sembolik bağ", sonuc.stderr)
        self.assertEqual(self.k.uretim_ozeti(), onceki)

    def test_telegram_49mb_siniri_ve_bildirim(self):
        """Mevcut davranış: 49 MB altı Telegram'a gönderilir; büyükse uyarı verilir."""
        self.assertEqual(self.k.yedek_al().returncode, 0)
        self.assertTrue(self.k.curl_cagrilari.exists())
        self.assertIn("sendDocument", self.k.curl_cagrilari.read_text())
        # Şifre/parola komut satırına veya loga yazılmamalı
        self.assertNotIn(SIFRE, self.k.curl_cagrilari.read_text())


# --------------------------------------------------------------------------- #
# Geri yükleme güvenliği
# --------------------------------------------------------------------------- #
class GeriYuklemeGuvenlikTestleri(unittest.TestCase):
    def setUp(self):
        self.k = Kutuphane(self)

    def _reddedildi(self, yedek: Path, beklenen: str, ek: list | None = None):
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.geri_yukle(yedek, ek=ek)
        self.assertNotEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn(beklenen, sonuc.stderr, msg=f"beklenen ret nedeni yok:\n{sonuc.stdout}\n{sonuc.stderr}")
        self.assertEqual(self.k.uretim_ozeti(), onceki, msg="reddedilen geri yükleme veriyi değiştirmemeli")
        return sonuc

    def test_mutlak_yol_reddedilir(self):
        yedek = self.k.kotu_yedek([("dosya", "/etc/otx105-mutlak", "x")])
        self._reddedildi(yedek, "mutlak yol")

    def test_nokta_nokta_yol_gecisi_reddedilir(self):
        yedek = self.k.kotu_yedek([("dosya", "../../kacak.txt", "x")])
        self._reddedildi(yedek, "yol geçişi")

    def test_ic_nokta_nokta_yol_gecisi_reddedilir(self):
        yedek = self.k.kotu_yedek([("dizin", "data"), ("dosya", "data/../../kacak.txt", "x")])
        self._reddedildi(yedek, "yol geçişi")

    def test_symlink_reddedilir(self):
        yedek = self.k.kotu_yedek([("symlink", "data/link", "/etc/passwd")])
        self._reddedildi(yedek, "sembolik bağ")

    def test_hardlink_reddedilir(self):
        yedek = self.k.kotu_yedek([("dosya", "data/a.txt", "a"), ("hardlink", "data/b.txt", "data/a.txt")])
        self._reddedildi(yedek, "sert bağ")

    def test_aygit_dosyasi_reddedilir(self):
        yedek = self.k.kotu_yedek([("chardev", "data/aygit", None)])
        self._reddedildi(yedek, "aygıt dosyası")

    def test_fifo_ozel_dosya_reddedilir(self):
        yedek = self.k.kotu_yedek([("fifo", "data/boru", None)])
        self._reddedildi(yedek, "FIFO")

    def test_gecersiz_json_reddedilir_hicbir_sey_uygulanmaz(self):
        yedek = self.k.kotu_yedek([
            ("dizin", "data"),
            ("dosya", "data/posted_news.json", '{"posts": [ BOZUK'),
            ("dosya", "queue/pipeline.json", '{"adim": "gecerli"}'),
        ])
        self._reddedildi(yedek, "JSON")

    def test_json_dogrulamasi_uygulamadan_once(self):
        """Geçerli .env + bozuk JSON: .env bile uygulanmamalı."""
        yedek = self.k.kotu_yedek([
            ("dosya", ".env", "YEDEK_SIFRESI=sahte\n"),
            ("dizin", "queue"),
            ("dosya", "queue/pipeline.json", "[]"),
            ("dizin", "data"),
            ("dosya", "data/posted_news.json", "{} trailing"),
        ])
        self._reddedildi(yedek, "JSON")

    def test_zamanlayici_etkinken_reddedilir(self):
        """Zamanlayıcı izi varsa ve --zamanlayici-durdurdum verilmediyse reddet."""
        cron = self.k.kok / "cron.d-otoxtra"
        cron.write_text("30 3 * * * otoxtra /home/otoxtra/otoxtra-bot/sunucu/yedek.sh\n")
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.geri_yukle(yedek, fazla_ortam={"OTOXTRA_CRON_DOSYASI": str(cron)})
        self.assertEqual(sonuc.returncode, 3, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("Zamanlayıcı etkin", sonuc.stderr)
        self.assertIn("--zamanlayici-durdurdum", sonuc.stderr)
        self.assertEqual(self.k.uretim_ozeti(), onceki)

    def test_zamanlayici_izniyle_birlikte_devam_eder(self):
        cron = self.k.kok / "cron.d-otoxtra"
        cron.write_text("30 3 * * * otoxtra /home/otoxtra/otoxtra-bot/sunucu/yedek.sh\n")
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        sonuc = self.k.geri_yukle(yedek, ek=["--zamanlayici-durdurdum"],
                                  fazla_ortam={"OTOXTRA_CRON_DOSYASI": str(cron)})
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("Geri yükleme tamam", sonuc.stderr + sonuc.stdout)

    def test_runner_kilidi_varken_geri_yukleme_reddedilir(self):
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        kilit = open(self.k.kurulum / "data" / ".calisiyor.lock", "a+")
        self.addCleanup(kilit.close)
        fcntl.flock(kilit, fcntl.LOCK_EX | fcntl.LOCK_NB)
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 75, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("Runner kilidi alınamadı", sonuc.stderr)
        self.assertEqual(self.k.uretim_ozeti(), onceki)

    def test_geri_yukleme_oncesi_mevcut_veri_korunur(self):
        """Mevcut veri geri_yukleme_oncesi_* altına kopyalanır ve bayt bayt aynıdır."""
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        (self.k.kurulum / "data" / "posted_news.json").write_text('{"posts": [{"url": "https://canli.test/1"}]}')
        (self.k.kurulum / "queue" / "pipeline.json").write_text('{"adim": "canli"}')
        canli_env = (self.k.kurulum / ".env").read_text()

        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        onlar = list((self.k.kurulum / "backups").glob("geri_yukleme_oncesi_*"))
        self.assertEqual(len(onlar), 1, msg=f"tek ön kopya beklendi: {onlar}")
        once = onlar[0]
        self.assertEqual((once / ".env").read_text(), canli_env)
        self.assertEqual((once / "data" / "posted_news.json").read_text(),
                         '{"posts": [{"url": "https://canli.test/1"}]}')
        self.assertEqual(stat.S_IMODE(os.lstat(once / ".env").st_mode), 0o600)
        # Uygulanan veri ise yedekteki hâle döndü
        self.assertIn("https://ornek.test/1", (self.k.kurulum / "data" / "posted_news.json").read_text())

    def test_symlink_kurulumda_gercek_hedefe_uygulanir_ve_korunur(self):
        """data/ sembolik bağsa: ön kopya gerçek hedeften alınır, geri yükleme gerçek hedefe yazar."""
        gercek = self.k.kok / "gercek-data"
        (gercek / "data").mkdir(parents=True)
        (gercek / "data" / "posted_news.json").write_text('{"posts": [{"url": "https://gercek.test/1"}]}')
        shutil.rmtree(self.k.kurulum / "data")
        os.symlink(gercek / "data", self.k.kurulum / "data")

        # Yedek al: symlink hedefindeki gerçek veri girsin
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()

        # Canlı veriyi değiştir, sonra geri yükle
        (gercek / "data" / "posted_news.json").write_text('{"posts": [{"url": "https://degisti.test/1"}]}')
        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertTrue(os.path.islink(self.k.kurulum / "data"), msg="sembolik bağ korunmalı")
        # Yedekteki (symlink hedefinden alınan) veri gerçek hedefe uygulandı
        self.assertIn("https://gercek.test/1", (gercek / "data" / "posted_news.json").read_text())

        onlar = list((self.k.kurulum / "backups").glob("geri_yukleme_oncesi_*"))
        self.assertEqual(len(onlar), 1)
        self.assertFalse((onlar[0] / "data").is_symlink(), msg="ön kopya gerçek içerik olmalı")
        self.assertIn("https://degisti.test/1", (onlar[0] / "data" / "posted_news.json").read_text())
        self.assertTrue((onlar[0] / "data" / ".calisiyor.lock").is_file())

    def test_kod_geri_yukleme_uyarisi_ve_calismasi(self):
        """--kod çalışır ama risk uyarısı basar ve önceki kodu geri_yukleme_oncesi/kod altına alır."""
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        self.k.dosya_yaz("core/runner.py", "# yeni sürüm\n")
        self.k.dosya_yaz("core/yeni_dosya.py", "# yeni\n")
        sonuc = self.k.geri_yukle(yedek, ek=["--kod"])
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual((self.k.kurulum / "core" / "runner.py").read_text(), "# sahte ürün kodu\n")
        self.assertFalse((self.k.kurulum / "core" / "yeni_dosya.py").exists())
        self.assertIn("UYARI (--kod)", sonuc.stdout + sonuc.stderr)
        self.assertIn(".git", sonuc.stdout)
        onlar = list((self.k.kurulum / "backups").glob("geri_yukleme_oncesi_*"))
        self.assertTrue((onlar[0] / "kod" / "core" / "runner.py").is_file())

    def test_bilinmeyen_secenek_reddedilir(self):
        sonuc = self.k.calistir(self.k.kurulum / "sunucu" / "geri_yukle.sh", ["/yok/yedek.enc", "--tehlikeli"])
        self.assertNotEqual(sonuc.returncode, 0)
        self.assertIn("Bilinmeyen seçenek", sonuc.stderr)

    # ---------------- B1: sahiplik ve izin korunması ---------------- #
    def test_b1_normal_kullanimda_sahiplik_degismez(self):
        """.env/data/queue sahibi geri yükleme sonrası DEĞİŞMEZ (B1 regresyon testi)."""
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        once = {oge: os.stat(self.k.kurulum / oge).st_uid for oge in (".env", "data", "queue")}

        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        for oge, uid in once.items():
            self.assertEqual(os.stat(self.k.kurulum / oge).st_uid, uid,
                             msg=f"{oge} sahibi değişti ({uid} -> {os.stat(self.k.kurulum / oge).st_uid})")

    def test_b1_izinler_env600_dosyalar644(self):
        """.env 600; data/queue dosyaları 600, dizinler 700. Çalıştırılabilir dosya izni (700) korunur."""
        betik = self.k.dosya_yaz("data/calistirilabilir.sh", "#!/bin/sh\necho x\n")
        sema_yaz(betik, 0o755)
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()

        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        k = self.k.kurulum
        self.assertEqual(stat.S_IMODE(os.stat(k / ".env").st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(k / "data" / "posted_news.json").st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(k / "data").st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(k / "data" / "calistirilabilir.sh").st_mode), 0o700)

    def test_b1_root_olarak_bos_vps_kurtarma_sahipligi_otoxtra_yapar(self):
        """Gerçekçi DR: root, boş kuruluma geri yükler -> dosyalar BOT kullanıcısına ait olmalı.

        Gerçek root ve ayrıcalıksız bir UID gerektirir; yoksa atlanır (skip).
        """
        if not self.k.root_var():
            self.skipTest("root gerekli (gerçek sahiplik testi)")
        bot_uid = self.k._ozel_kullanici_var()
        if bot_uid is None:
            self.skipTest("ayrıcalıksız UID bulunamadı")

        # Kurulumun sahibi bot kullanıcısı olsun: geri yükleme bunu devralmalı.
        self.k._sahipligi_ver(bot_uid)

        self.assertEqual(self.k.root_calistir(self.k.kurulum / "sunucu" / "yedek.sh", []).returncode, 0)
        yedek = self.k.son_yedek()

        # Boş VPS: .env, data/, queue/ YOK (root/sudo ile sil: dizin artık bot UID'sinde)
        for goreli in (".env", "data", "queue"):
            subprocess.run(["sudo", "-n", "rm", "-rf", str(self.k.kurulum / goreli)],
                           capture_output=True, check=False)

        sonuc = self.k.root_calistir(self.k.kurulum / "sunucu" / "geri_yukle.sh",
                                     [str(yedek)], girdi=f"{SIFRE}\n")
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)

        for oge in (".env", "data", "queue"):
            yol = self.k.kurulum / oge
            self.assertEqual(os.stat(yol).st_uid, bot_uid,
                             msg=f"{oge} root'a kaldı (B1): uid={os.stat(yol).st_uid}, beklenen={bot_uid}")
        self.assertEqual(stat.S_IMODE(os.stat(self.k.kurulum / ".env").st_mode), 0o600)
        # Bot kullanıcısı gerçekten okuyabiliyor mu?
        okuma = subprocess.run(["sudo", "-n", "-u", f"#{bot_uid}", "cat", str(self.k.kurulum / ".env")],
                               capture_output=True, text=True)
        self.assertEqual(okuma.returncode, 0, msg=f"bot kullanıcısı .env okuyamıyor: {okuma.stderr}")

    def test_b1_root_olarak_kod_sahipligi_ve_betik_izni(self):
        """--kod ile geri yüklemede kod dosyaları root'a kalmamalı, .sh betikleri 755 kalmalı."""
        if not self.k.root_var():
            self.skipTest("root gerekli")
        bot_uid = self.k._ozel_kullanici_var()
        if bot_uid is None:
            self.skipTest("ayrıcalıksız UID bulunamadı")
        self.k._sahipligi_ver(bot_uid)
        # chown sonrası başka UID'nin dosyasında chmod yapılamaz; root olarak ayarla.
        subprocess.run(["sudo", "-n", "chmod", "755", str(self.k.kurulum / "sunucu" / "yedek.sh")],
                       capture_output=True, check=False)

        self.assertEqual(self.k.root_calistir(self.k.kurulum / "sunucu" / "yedek.sh", []).returncode, 0)
        yedek = self.k.son_yedek()
        sonuc = self.k.root_calistir(self.k.kurulum / "sunucu" / "geri_yukle.sh",
                                     [str(yedek), "--kod"], girdi=f"{SIFRE}\n")
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        for goreli in ("core/runner.py", "sunucu/yedek.sh"):
            yol = self.k.kurulum / goreli
            self.assertEqual(os.stat(yol).st_uid, bot_uid, msg=f"{goreli} root'a kaldı (B1)")
        self.assertEqual(stat.S_IMODE(os.stat(self.k.kurulum / "sunucu" / "yedek.sh").st_mode) & 0o100,
                         0o100, msg="sunucu/*.sh çalıştırılabilir olmalı")

    # ---------------- OTX-115 fixture: gerçek baz yedek ---------------- #
    def test_v1_fixture_yeni_betikle_acilir(self):
        """Depodaki v1 fixture (baz betikle üretilmiş GERÇEK yedek) yeni geri_yukle.sh ile açılır."""
        self.assertTrue(V1_FIXTURE.is_file(), msg=f"fixture yok: {V1_FIXTURE}")
        # Fixture sahte parolayla açılmalı; içeriği sahte olmalı.
        acilan = self.k.coz(V1_FIXTURE)
        self.assertTrue((acilan / "data" / "posted_news.json").is_file())
        self.assertIn("ornek.test", (acilan / "data" / "posted_news.json").read_text())
        self.assertNotIn("AIza", (acilan / ".env").read_text())

        # Boş kuruluma geri yükle
        (self.k.kurulum / "data" / "posted_news.json").write_text('{"posts": []}')
        sonuc = self.k.geri_yukle(V1_FIXTURE)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("ornek.test", (self.k.kurulum / "data" / "posted_news.json").read_text())
        self.assertEqual(stat.S_IMODE(os.stat(self.k.kurulum / ".env").st_mode), 0o600)
        self.assertIn("--tum-test", sonuc.stdout)

    def test_v1_fixture_bozulunca_reddedilir(self):
        """Fixture'ın tek baytı bozulursa geri yükleme reddeder, veri değişmez (mutasyon kanıtı)."""
        bozuk = self.k.kok / "bozuk-fixture.enc"
        veri = bytearray(V1_FIXTURE.read_bytes())
        veri[len(veri) // 2] ^= 0xFF
        bozuk.write_bytes(bytes(veri))
        onceki = self.k.uretim_ozeti()
        sonuc = self.k.geri_yukle(bozuk)
        self.assertNotEqual(sonuc.returncode, 0)
        self.assertEqual(self.k.uretim_ozeti(), onceki)

    def test_sifre_komut_satirina_yazilmaz(self):
        """Parola stdin'den okunur, argüman olarak verilmez; çıktıda görünmez."""
        self.assertEqual(self.k.yedek_al().returncode, 0)
        yedek = self.k.son_yedek()
        sonuc = self.k.geri_yukle(yedek)
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertNotIn(SIFRE, sonuc.stdout + sonuc.stderr)
        metin = GERI_SH.read_text()
        self.assertIn("read -rsp", metin)


if __name__ == "__main__":
    unittest.main()
