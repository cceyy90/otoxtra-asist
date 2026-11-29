"""
tests/test_guncelle.py — sunucu/guncelle.sh (Telegram /guncelle ve /geri_al) davranışı.

Doğrulanan davranış:
  - /guncelle ve /geri_al her depo durumunda güvenli biçimde kapalıdır.
  - Kod, Git durumu, venv, günlük, işaretler ve kalıcı veriler değişmez.
  - Çıkış kodu ve son sonuç etiketi sabittir; tekrar deneme de yan etkisizdir.

Yalnızca geçici dizinler ve yerel bare depo kullanılır. Ağ, gerçek .env, gerçek Telegram
ve gerçek üretim sanal ortamı kullanılmaz (her test geçici bir venv kurar).
"""

import fcntl
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

DEPO = Path(__file__).resolve().parent.parent
GUNCELLE = DEPO / "sunucu" / "guncelle.sh"

TEST_OK = (
    "import unittest\n\n"
    "class T(unittest.TestCase):\n"
    "    def test_ok(self):\n"
    "        self.assertTrue(True)\n"
)
TEST_BOZUK = (
    "import unittest\n\n"
    "class T(unittest.TestCase):\n"
    "    def test_bozuk(self):\n"
    "        self.assertTrue(False)\n"
)


class GuncelleTestleri(unittest.TestCase):
    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix="guncelle-test-"))
        self.addCleanup(shutil.rmtree, self.kok, True)
        self.git_ortam = {
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.t",
            "GIT_CONFIG_GLOBAL": str(self.kok / "gitconfig"),
        }
        (self.kok / "gitconfig").write_text("[safe]\n\tdirectory = *\n[init]\n\tdefaultBranch = main\n")
        self._depo_kur()

    # ------------------------------------------------------------------ #
    def _git(self, cwd: Path, *args: str) -> str:
        sonuc = subprocess.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=True,
            env={**os.environ, **self.git_ortam},
        )
        return sonuc.stdout.strip()

    def _depo_kur(self) -> None:
        """Uzak (bare) depo: sürüm 1. Yerel kurulum sürüm 1'de. Uzakta sonra sürüm 2 hazırlanır."""
        self.uzak = self.kok / "uzak.git"
        self._git(self.kok, "init", "--bare", "-q", str(self.uzak))

        hazir = self.kok / "hazir"
        hazir.mkdir()
        self._git(hazir, "init", "-q")
        (hazir / "tests").mkdir()
        (hazir / "tests" / "test_ornek.py").write_text(TEST_OK)
        (hazir / "REHBER.txt").write_text("surum 1\n")
        self._git(hazir, "add", "-A")
        self._git(hazir, "commit", "-qm", "surum 1")
        self.surum1 = self._git(hazir, "rev-parse", "HEAD")
        self._git(hazir, "remote", "add", "origin", str(self.uzak))
        self._git(hazir, "push", "-q", "origin", "HEAD:main")
        self.hazir = hazir

        self.kurulum = self.kok / "kurulum"
        subprocess.run(["git", "clone", "-q", str(self.uzak), str(self.kurulum)],
                       capture_output=True, check=True, env={**os.environ, **self.git_ortam})
        (self.kurulum / "sunucu").mkdir(exist_ok=True)
        shutil.copy2(GUNCELLE, self.kurulum / "sunucu" / "guncelle.sh")
        for name in ("surum_kurtarma.py", "guncelleme_islemi.py"):
            shutil.copy2(DEPO / "sunucu" / name, self.kurulum / "sunucu" / name)
        self.helper = self.kok / "installed-recovery.py"
        shutil.copy2(DEPO / "sunucu" / "surum_kurtarma.py", self.helper)
        self.venv = self.kok / "venv"
        subprocess.run(["/usr/bin/python3", "-m", "venv", str(self.venv)], check=True,
                       capture_output=True)
        self.state = self.kok / "state"
        os.chmod(self.kurulum / "sunucu" / "guncelle.sh", 0o755)
        (self.kurulum / "data").mkdir(exist_ok=True)
        (self.kurulum / "logs").mkdir(exist_ok=True)
        # Git dışı, korunması gereken dosyalar
        (self.kurulum / ".env").write_text("TELEGRAM_BOT_TOKEN=\nYEDEK_KOD_ADRESI=\n")
        (self.kurulum / "data" / "posted_news.json").write_text('{"posts": [1, 2, 3]}')
        (self.kurulum / "queue").mkdir()
        (self.kurulum / "queue" / "pipeline.json").write_text('{"kayitlar": ["a"]}')

    def _surum2_yayinla(self, test_icerigi: str = TEST_OK) -> str:
        (self.hazir / "tests" / "test_ornek.py").write_text(test_icerigi)
        (self.hazir / "REHBER.txt").write_text("surum 2\n")
        self._git(self.hazir, "add", "-A")
        self._git(self.hazir, "commit", "-qm", "surum 2")
        self.surum2 = self._git(self.hazir, "rev-parse", "HEAD")
        self._git(self.hazir, "push", "-q", "origin", "HEAD:main")
        return self.surum2

    def _calistir(self, *args: str, fazla: dict | None = None) -> subprocess.CompletedProcess:
        ortam = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.kok),
            "LANG": "C.UTF-8",
            "GUNCELLE_KILIT_DENEME": "1",
            "GUNCELLE_KILIT_ARALIK": "0",
            "OTOXTRA_VENV": str(self.venv),
            "OTOXTRA_GUNCELLEME_DURUMU": str(self.state),
            "OTOXTRA_KURTARICI": str(self.helper),
            **self.git_ortam,
        }
        if fazla:
            ortam.update(fazla)
        return subprocess.run(
            ["bash", str(self.kurulum / "sunucu" / "guncelle.sh"), *args],
            cwd=str(self.kurulum), capture_output=True, text=True, timeout=300, env=ortam,
        )

    def _head(self) -> str:
        return self._git(self.kurulum, "rev-parse", "HEAD")

    def _etiket(self, sonuc: subprocess.CompletedProcess) -> str:
        satirlar = [s for s in sonuc.stdout.splitlines() if s.startswith("SONUC: ")]
        self.assertTrue(satirlar, msg=f"SONUC satırı yok:\n{sonuc.stdout}\n{sonuc.stderr}")
        return satirlar[-1][len("SONUC: "):]

    def _kilit_tut(self) -> None:
        tutamac = open(self.kurulum / "data" / ".calisiyor.lock", "a+")
        fcntl.flock(tutamac, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(tutamac.close)

    def _durum_ozeti(self):
        """Tüm kurulum, Git, venv ve işlem dosyalarının içeriğini ve türünü kaydet."""
        sonuc = {}
        for root in (self.kurulum, self.venv, self.state):
            if not root.exists():
                sonuc[str(root)] = None
                continue
            for path in [root, *sorted(root.rglob('*'))]:
                key = str(path)
                if path.is_symlink():
                    sonuc[key] = ('link', os.readlink(path))
                elif path.is_file():
                    sonuc[key] = ('file', path.stat().st_mode, hashlib.sha256(path.read_bytes()).hexdigest())
                elif path.is_dir():
                    sonuc[key] = ('dir', path.stat().st_mode)
                else:
                    self.fail(f'Beklenmeyen dosya türü: {path}')
        return sonuc

    def _kapali_ve_degismedi(self):
        before = self._durum_ozeti()
        head = self._head()
        for args in ((), ('--geri-al',), (), ('--geri-al',)):
            result = self._calistir(*args)
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            self.assertEqual(result.stdout.rstrip().splitlines()[-1],
                             'SONUC: GUVENLI_GUNCELLEME_HAZIR_DEGIL')
            self.assertNotIn('SURUM: ', result.stdout)
            self.assertEqual(self._head(), head)
            self.assertEqual(self._durum_ozeti(), before)

    def test_yeni_surum_yoksa_komutlar_kapali(self):
        self._kapali_ve_degismedi()

    def test_yeni_surum_varsa_komutlar_kod_ve_veriyi_degistirmez(self):
        self._surum2_yayinla()
        self._kapali_ve_degismedi()

    def test_bozuk_uzak_surumde_tekrar_deneme_yan_etkisizdir(self):
        self._surum2_yayinla(TEST_BOZUK)
        self._kapali_ve_degismedi()

    def test_runner_kilitliyken_komutlar_kapali(self):
        self._surum2_yayinla()
        self._kilit_tut()
        self._kapali_ve_degismedi()

    def test_yerel_izlenen_degisiklik_korunur(self):
        self._surum2_yayinla()
        (self.kurulum / 'REHBER.txt').write_text('elle yapilan degisiklik\n')
        self._kapali_ve_degismedi()

    def test_uzak_depo_erisim_durumundan_bagimsiz_kapali(self):
        self._surum2_yayinla()
        self._git(self.kurulum, 'remote', 'set-url', 'origin', str(self.kok / 'yok.git'))
        self._kapali_ve_degismedi()

    def test_geri_al_mevcut_onceki_kaydini_degistirmez(self):
        self._surum2_yayinla()
        self._git(self.kurulum, 'fetch', '-q', 'origin', 'main')
        self._git(self.kurulum, 'merge', '--ff-only', '-q', 'FETCH_HEAD')
        self.state.mkdir()
        (self.state / 'onceki.json').write_text('{"commit": "' + self.surum1 + '"}')
        self._kapali_ve_degismedi()

    def test_yarim_gunluk_varsa_komutlar_kurtarma_yapmaz(self):
        self._surum2_yayinla()
        self._git(self.kurulum, 'fetch', '-q', 'origin', 'main')
        from sunucu.surum_kurtarma import Kurtarma
        k = Kurtarma(self.kurulum, self.venv, self.state)
        sid = k.olustur()
        k.gunluk_baslat(sid, self.surum2)
        self._git(self.kurulum, 'merge', '--ff-only', '-q', self.surum2)
        self._kapali_ve_degismedi()
        self.assertTrue((self.state / 'islem.json').exists())

    def test_mevcut_basari_isaretleri_korunur(self):
        self._surum2_yayinla()
        self.state.mkdir()
        (self.state / 'onceki.json').write_text('{"commit": "' + self.surum1 + '"}')
        self._kapali_ve_degismedi()

    def test_mevcut_bozuk_surum_isareti_korunur(self):
        self._surum2_yayinla(TEST_BOZUK)
        self.state.mkdir()
        (self.state / 'bozuk.json').write_text('{"commit": "' + self.surum2 + '"}')
        self._kapali_ve_degismedi()

    def test_son_satir_her_zaman_sonuc_etiketi(self):
        """Ops servisi son satırı okur: çıktının son satırı 'SONUC: ...' olmalı."""
        self._surum2_yayinla()
        sonuc = self._calistir()
        self.assertTrue(sonuc.stdout.rstrip().splitlines()[-1].startswith("SONUC: "), msg=sonuc.stdout)


if __name__ == "__main__":
    unittest.main()
