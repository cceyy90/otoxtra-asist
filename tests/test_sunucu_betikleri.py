"""
tests/test_sunucu_betikleri.py — OTX-115 (2/2): sunucu betiklerinin sahte dizinlerde davranışı.

Kapsam (kart OTX-115):
  - v1 yedeğin açılması: depodaki GERÇEK fixture (tests/fixtures/yedek_v1.tar.gz.enc,
    değiştirilmemiş baz `yedek.sh` ile üretilmiş) yeni `geri_yukle.sh` ile açılır.
  - bozuk sürüm geri alma: `calistir.sh` testleri geçmeyen sürümü uygulamaz, kaydeder,
    tekrar denemez (B-14).

Korunan: B-13 (yedekten geri yükleme), B-14 (bozuk sürüm).
Yalnızca geçici dizinler; gerçek `.env`, gerçek veri, ağ ve Telegram yok.
"""
import fcntl
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

DEPO = Path(__file__).resolve().parent.parent
FIXTURE = DEPO / "tests" / "fixtures" / "yedek_v1.tar.gz.enc"
SIFRE = "test-parolasi-0001"          # fixture'ın SAHTE parolası
GERI_YUKLE = DEPO / "sunucu" / "geri_yukle.sh"
CALISTIR = DEPO / "sunucu" / "calistir.sh"


class SunucuBetikleriTestleri(unittest.TestCase):
    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix="otx115-"))
        os.chmod(self.kok, 0o755)
        self.addCleanup(shutil.rmtree, self.kok, True)
        self.kurulum = self.kok / "kurulum"
        # Betik BASE'i kendi üst dizini sayar -> <kurulum>/sunucu/geri_yukle.sh olmalı
        (self.kurulum / "sunucu").mkdir(parents=True)

    def _ortam(self, fazla: dict | None = None) -> dict:
        ortam = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.kok),
            "LANG": "C.UTF-8",
            "OTOXTRA_CRON_DOSYASI": str(self.kok / "yok-cron"),
            "OTOXTRA_SYSTEMD_BIRIMI": "otx115-yok.timer",
        }
        if fazla:
            ortam.update(fazla)
        return ortam

    # ------------------------------------------------------------------ #
    # v1 yedek fixture'ı (B-13)
    # ------------------------------------------------------------------ #
    def test_v1_fixture_yeni_betikle_acilir(self):
        """Depodaki v1 fixture yeni geri_yukle.sh ile açılır; .env 600, veri tam."""
        self.assertTrue(FIXTURE.is_file(), msg=f"fixture yok: {FIXTURE}")
        shutil.copy2(GERI_YUKLE, self.kurulum / "sunucu" / "geri_yukle.sh")
        os.chmod(self.kurulum / "sunucu" / "geri_yukle.sh", 0o755)
        (self.kurulum / "data").mkdir()
        (self.kurulum / "data" / "posted_news.json").write_text('{"posts": []}')

        sonuc = subprocess.run(
            ["bash", str(self.kurulum / "sunucu" / "geri_yukle.sh"), str(FIXTURE)],
            cwd=str(self.kurulum), input=f"{SIFRE}\n", capture_output=True,
            text=True, timeout=180, env=self._ortam(),
        )
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertIn("Geri yükleme tamam", sonuc.stdout + sonuc.stderr)

        env_dosyasi = self.kurulum / ".env"
        self.assertTrue(env_dosyasi.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(env_dosyasi).st_mode), 0o600)
        self.assertIn("test-parolasi-0001", env_dosyasi.read_text())
        pn = (self.kurulum / "data" / "posted_news.json").read_text()
        self.assertIn("ornek.test/haber/1", pn)
        self.assertIn("ornek.test/haber/2", pn)
        self.assertTrue((self.kurulum / "queue" / "pipeline.json").is_file())
        # Kullanıcıya zorunlu sonraki adım bildirilmeli
        self.assertIn("--tum-test", sonuc.stdout)

    def test_v1_fixture_bozuk_arsivle_reddedilir(self):
        """Bozuk arşiv: ret, mevcut veri DEĞİŞMEZ, ön kopya bile oluşmaz."""
        shutil.copy2(GERI_YUKLE, self.kurulum / "sunucu" / "geri_yukle.sh")
        (self.kurulum / "data").mkdir()
        once = '{"posts": [{"url": "https://canli.test/1"}]}'
        (self.kurulum / "data" / "posted_news.json").write_text(once)
        bozuk = self.kok / "bozuk.enc"
        veri = bytearray(FIXTURE.read_bytes())
        veri[len(veri) // 2] ^= 0xFF
        bozuk.write_bytes(bytes(veri))

        sonuc = subprocess.run(
            ["bash", str(self.kurulum / "sunucu" / "geri_yukle.sh"), str(bozuk)],
            cwd=str(self.kurulum), input=f"{SIFRE}\n", capture_output=True,
            text=True, timeout=180, env=self._ortam(),
        )
        self.assertNotEqual(sonuc.returncode, 0)
        self.assertEqual((self.kurulum / "data" / "posted_news.json").read_text(), once)
        self.assertEqual(list((self.kurulum / "backups").glob("geri_yukleme_oncesi_*"))
                         if (self.kurulum / "backups").exists() else [], [])

    def test_v1_fixture_yanlis_parola(self):
        shutil.copy2(GERI_YUKLE, self.kurulum / "sunucu" / "geri_yukle.sh")
        (self.kurulum / "data").mkdir()
        (self.kurulum / "data" / "posted_news.json").write_text('{"posts": []}')
        sonuc = subprocess.run(
            ["bash", str(self.kurulum / "sunucu" / "geri_yukle.sh"), str(FIXTURE)],
            cwd=str(self.kurulum), input="yanlis-parola-xyz\n", capture_output=True,
            text=True, timeout=180, env=self._ortam(),
        )
        self.assertNotEqual(sonuc.returncode, 0)
        self.assertIn("Şifre yanlış", sonuc.stderr)
        self.assertFalse((self.kurulum / ".env").exists(), msg="hiçbir şey uygulanmamalı")

    # ------------------------------------------------------------------ #
    # bozuk sürüm geri alma (B-14)
    # ------------------------------------------------------------------ #
    def _git(self, cwd: Path, *args: str) -> str:
        ortam = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.t",
            "GIT_CONFIG_GLOBAL": str(self.kok / "gitconfig"),
        }
        return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                              text=True, check=True, env=ortam).stdout.strip()

    def test_bozuk_surum_uygulanmaz_ve_bir_daha_denenmez(self):
        """B-14: testleri geçmeyen sürüm uygulanmaz, logs/.bozuk_surum'a yazılır, tekrar denenmez."""
        (self.kok / "gitconfig").write_text("[safe]\n\tdirectory = *\n[init]\n\tdefaultBranch = main\n")
        uzak = self.kok / "uzak.git"
        self._git(self.kok, "init", "--bare", "-q", str(uzak))

        hazir = self.kok / "hazir"
        hazir.mkdir()
        self._git(hazir, "init", "-q")
        (hazir / "tests").mkdir()
        (hazir / "tests" / "test_ok.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        pass\n")
        (hazir / "R.txt").write_text("v1\n")
        self._git(hazir, "add", "-A")
        self._git(hazir, "commit", "-qm", "v1")
        iyi = self._git(hazir, "rev-parse", "HEAD")
        self._git(hazir, "remote", "add", "origin", str(uzak))
        self._git(hazir, "push", "-q", "origin", "HEAD:main")

        calisma = self.kok / "calisma"
        subprocess.run(["git", "clone", "-q", str(uzak), str(calisma)], check=True,
                       capture_output=True, env={**os.environ,
                                                 "GIT_CONFIG_GLOBAL": str(self.kok / "gitconfig")})
        (calisma / "sunucu").mkdir(exist_ok=True)
        shutil.copy2(CALISTIR, calisma / "sunucu" / "calistir.sh")
        (calisma / "data").mkdir()
        (calisma / "logs").mkdir()
        (calisma / ".env").write_text("TELEGRAM_BOT_TOKEN=\nTELEGRAM_CHAT_ID=\n")
        sahte_py = calisma / ".venv" / "bin" / "python"
        sahte_py.parent.mkdir(parents=True)
        sahte_py.write_text("#!/usr/bin/env bash\n"
                            'if [ "$1" = "-m" ] && [ "$2" = "unittest" ]; then exit 1; fi\n'
                            "exit 0\n")
        os.chmod(sahte_py, 0o755)

        # Uzakta BOZUK sürüm (testleri geçmez)
        (hazir / "R.txt").write_text("v2-bozuk\n")
        self._git(hazir, "add", "-A")
        self._git(hazir, "commit", "-qm", "v2 bozuk")
        bozuk = self._git(hazir, "rev-parse", "HEAD")
        self._git(hazir, "push", "-q", "origin", "HEAD:main")

        ortam = self._ortam({"FAKE": "1", "GIT_CONFIG_GLOBAL": str(self.kok / "gitconfig")})
        ilk = subprocess.run(["bash", str(calisma / "sunucu" / "calistir.sh"), "--simdi"],
                             cwd=str(calisma), capture_output=True, text=True,
                             timeout=180, env=ortam)
        self.assertEqual(ilk.returncode, 0, msg=ilk.stdout + ilk.stderr)
        self.assertIn("ESKİ sürüme dönüldü", ilk.stdout)
        self.assertEqual((calisma / "R.txt").read_text(), "v1\n", msg="bozuk sürüm uygulanmamalı")
        self.assertEqual((calisma / "logs" / ".bozuk_surum").read_text().strip(), bozuk)

        # İkinci çalışma: aynı bozuk sürüm denenmez
        ikinci = subprocess.run(["bash", str(calisma / "sunucu" / "calistir.sh"), "--simdi"],
                                cwd=str(calisma), capture_output=True, text=True,
                                timeout=180, env=ortam)
        self.assertEqual(ikinci.returncode, 0, msg=ikinci.stdout + ikinci.stderr)
        self.assertNotIn("Kod güncellendi", ikinci.stdout)
        self.assertEqual((calisma / "R.txt").read_text(), "v1\n")
        self.assertEqual(self._git(calisma, "rev-parse", "HEAD"), iyi)


if __name__ == "__main__":
    unittest.main()
