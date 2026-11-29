"""
tests/test_guncelle.py — sunucu/guncelle.sh (Telegram /guncelle ve /geri_al) davranışı.

Doğrulanan davranış:
  - Yeni sürüm yoksa hiçbir şey değişmez ve yeniden başlatma sinyali yoktur (ZATEN_GUNCEL).
  - Yeni ve testleri geçen sürüm uygulanır; önceki sürüm geri alma noktası olarak kaydedilir.
  - Testleri geçmeyen sürüm uygulanmaz, eski sürüme dönülür, sürüm işaretlenir ve tekrar denenmez.
  - Bot çalışıyorsa (kilit dolu) güncelleme yapılmaz.
  - İzlenen dosyalarda yerel değişiklik varsa güncelleme reddedilir.
  - Git dışı dosyalar (data/, .env) güncelleme ve geri almada değişmez.
  - /geri_al önceki sürüme döner; ikinci kez çağrılırsa güvenle reddeder.
  - Son satır her zaman "SONUC: <etiket>" biçimindedir.

Yalnızca geçici dizinler ve yerel bare depo kullanılır. Ağ, gerçek .env, gerçek Telegram
ve gerçek üretim sanal ortamı kullanılmaz (her test geçici bir venv kurar).
"""

import fcntl
import json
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

    # ------------------------------------------------------------------ #
    def test_yeni_surum_yoksa_hicbir_sey_degismez(self):
        """Uzakta yeni sürüm yok: kod aynı, durum 'ZATEN_GUNCEL', yeniden başlatma sinyali yok."""
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._etiket(sonuc), "ZATEN_GUNCEL")
        self.assertEqual(self._head(), self.surum1)
        self.assertFalse((self.state / 'onceki.json').exists())
        self.assertNotIn("SURUM: ", sonuc.stdout)

    def test_yeni_ve_testli_surum_uygulanir_veri_korunur(self):
        """Testleri geçen sürüm uygulanır; geri alma noktası kaydedilir; .env, data/, queue/ aynı kalır."""
        self._surum2_yayinla()
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._etiket(sonuc), "GUNCELLENDI")
        self.assertEqual(self._head(), self.surum2)
        self.assertEqual(json.loads((self.state / 'onceki.json').read_text())['commit'], self.surum1)
        self.assertIn("SURUM: ", sonuc.stdout)
        # Git dışı veriler dokunulmadan kalmalı
        self.assertEqual((self.kurulum / ".env").read_text(), "TELEGRAM_BOT_TOKEN=\nYEDEK_KOD_ADRESI=\n")
        self.assertEqual((self.kurulum / "data" / "posted_news.json").read_text(), '{"posts": [1, 2, 3]}')
        self.assertEqual((self.kurulum / "queue" / "pipeline.json").read_text(), '{"kayitlar": ["a"]}')

    def test_testleri_gecmeyen_surum_geri_alinir_ve_tekrar_denenmez(self):
        """Bozuk sürüm uygulanmaz, eski sürüm kalır, sürüm işaretlenir; ikinci denemede reddedilir."""
        self._surum2_yayinla(TEST_BOZUK)
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 2, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._etiket(sonuc), "TESTLER_BASARISIZ")
        self.assertEqual(self._head(), self.surum1, msg="testleri geçmeyen sürüm uygulanmamalı")
        self.assertEqual(json.loads((self.state / 'bozuk.json').read_text())['commit'], self.surum2)
        self.assertEqual((self.kurulum / "data" / "posted_news.json").read_text(), '{"posts": [1, 2, 3]}')

        ikinci = self._calistir()
        self.assertEqual(ikinci.returncode, 3)
        self.assertEqual(self._etiket(ikinci), "BOZUK_SURUM")
        self.assertEqual(self._head(), self.surum1)

    def test_bot_calisirken_guncelleme_yapilmaz(self):
        """Runner kilidi doluyken kod değişmez; BOT_CALISIYOR (75) döner."""
        self._surum2_yayinla()
        self._kilit_tut()
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 75, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._etiket(sonuc), "BOT_CALISIYOR")
        self.assertEqual(self._head(), self.surum1)

    def test_yerel_izlenen_degisiklik_reddedilir(self):
        """Elle değiştirilmiş izlenen dosya ezilmez; YEREL_DEGISIKLIK (3) döner."""
        self._surum2_yayinla()
        (self.kurulum / "REHBER.txt").write_text("elle yapilan degisiklik\n")
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 3, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._etiket(sonuc), "YEREL_DEGISIKLIK")
        self.assertEqual(self._head(), self.surum1)
        self.assertEqual((self.kurulum / "REHBER.txt").read_text(), "elle yapilan degisiklik\n")

    def test_ag_yoksa_guvenli_cikis(self):
        """Uzak depo erişilemezse AG_HATASI (3); kod değişmez."""
        self._surum2_yayinla()
        self._git(self.kurulum, "remote", "set-url", "origin", str(self.kok / "yok.git"))
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 3, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._etiket(sonuc), "AG_HATASI")
        self.assertEqual(self._head(), self.surum1)

    def test_geri_al_onceki_surume_doner_ve_otomatik_guncellemeyi_engeller(self):
        """/geri_al: önceki sürüme döner, sürüm işaretlenir (calistir.sh tekrar uygulamaz), ikinci çağrı reddedilir."""
        self._surum2_yayinla()
        self.assertEqual(self._calistir().returncode, 0)
        self.assertEqual(self._head(), self.surum2)

        geri = self._calistir("--geri-al")
        self.assertEqual(geri.returncode, 0, msg=geri.stdout + geri.stderr)
        self.assertEqual(self._etiket(geri), "GERI_ALINDI")
        self.assertEqual(self._head(), self.surum1)
        self.assertEqual(json.loads((self.state / 'bozuk.json').read_text())['commit'], self.surum2)
        self.assertTrue((self.state / 'onceki.json').exists())
        self.assertEqual((self.kurulum / ".env").read_text(), "TELEGRAM_BOT_TOKEN=\nYEDEK_KOD_ADRESI=\n")

        # Sürüm 2 hâlâ uzakta: otomatik akış ve /guncelle tekrar uygulamaz.
        tekrar = self._calistir()
        self.assertEqual(tekrar.returncode, 3)
        self.assertEqual(self._etiket(tekrar), "BOZUK_SURUM")
        self.assertEqual(self._head(), self.surum1)

        yok = self._calistir("--geri-al")
        self.assertEqual(yok.returncode, 3)
        self.assertEqual(self._etiket(yok), "GERI_ALINACAK_YOK")

    def test_yarida_kalan_guncelleme_eski_surume_doner(self):
        """Merge'den sonra test öncesi kesilen güncelleme: sonraki çalıştırma kodu eski sürüme alır (test edilmemiş kod kalmaz)."""
        self._surum2_yayinla()
        self._git(self.kurulum, "fetch", "-q", "origin", "main")
        self._git(self.kurulum, "merge", "--ff-only", "-q", "FETCH_HEAD")  # kesilen güncellemenin durumu
        from sunucu.surum_kurtarma import Kurtarma
        self._git(self.kurulum, "reset", "--hard", self.surum1)
        k = Kurtarma(self.kurulum, self.venv, self.state)
        sid = k.olustur()
        k.gunluk_baslat(sid, self.surum2)
        self._git(self.kurulum, "merge", "--ff-only", "-q", self.surum2)
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 2, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._etiket(sonuc), "YARIDA_KALDI")
        self.assertEqual(self._head(), self.surum1, msg="test edilmemiş sürüm kalmamalı")
        self.assertFalse((self.state / 'islem.json').exists())
        self.assertFalse((self.state / 'bozuk.json').exists(),
                         msg="kesinti bozuk sürüm sayılmamalı; yeniden denenebilmeli")
        # Yeniden deneme başarılı olabilmeli
        ikinci = self._calistir()
        self.assertEqual(self._etiket(ikinci), "GUNCELLENDI")
        self.assertEqual(self._head(), self.surum2)

    def test_basarili_guncelleme_isaretini_kaldirir(self):
        self._surum2_yayinla()
        sonuc = self._calistir()
        self.assertEqual(self._etiket(sonuc), "GUNCELLENDI")
        self.assertFalse((self.state / 'islem.json').exists())
        self.assertEqual(json.loads((self.state / 'onceki.json').read_text())['commit'], self.surum1)

    def test_bozuk_surumde_isaret_kalmaz(self):
        self._surum2_yayinla(TEST_BOZUK)
        sonuc = self._calistir()
        self.assertEqual(self._etiket(sonuc), "TESTLER_BASARISIZ")
        self.assertFalse((self.state / 'islem.json').exists())


    def test_son_satir_her_zaman_sonuc_etiketi(self):
        """Ops servisi son satırı okur: çıktının son satırı 'SONUC: ...' olmalı."""
        self._surum2_yayinla()
        sonuc = self._calistir()
        self.assertTrue(sonuc.stdout.rstrip().splitlines()[-1].startswith("SONUC: "), msg=sonuc.stdout)


if __name__ == "__main__":
    unittest.main()
