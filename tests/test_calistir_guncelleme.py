"""
tests/test_calistir_guncelleme.py — OTX-104: `calistir.sh` güncelleme–çalışma yarışı (K-1).

Doğrulanan davranış (kart OTX-104):
  - Runner çalışırken (data/.calisiyor.lock dolu) `calistir.sh` KODU DEĞİŞTİRMEZ.
  - Runner yokken güncelleme çalışır (fast-forward uygulanır).
  - Kilidi `exec` öncesi bırakır (bot kendi kilidini alabilir).
  - Ardışık çağrılar bozulmaz; bozuk sürüm tekrar denenmez (B-14 korunur).

Yalnızca geçici dizinler ve sahte depolar kullanılır. Gerçek VPS'e, gerçek `.env`'e,
gerçek Telegram'a ve gerçek `.venv`'e dokunulmaz. Ağ yoktur (yerel bare depo).
"""
import fcntl
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

DEPO = Path(__file__).resolve().parent.parent
CALISTIR = DEPO / "sunucu" / "calistir.sh"

# Sahte .venv/bin/python: ağ yok, ürün kodu yok; yalnız çağrıyı kaydeder.
SAHTE_PYTHON = """#!/usr/bin/env bash
# Sahte python: -m unittest -> FAKE_TEST_EXIT, -m core.runner -> runner gibi kilidi dener.
echo "PY_ARGS: $*" >> "$FAKE_LOG"
if [ "$1" = "-m" ] && [ "$2" = "unittest" ]; then
  exit "${FAKE_TEST_EXIT:-0}"
fi
if [ "$1" = "-m" ] && [ "$2" = "core.runner" ]; then
  exec 8>>"$FAKE_KILIT"
  if flock -n 8; then
    echo "RUNNER_KILIT: alindi" >> "$FAKE_LOG"
  else
    echo "RUNNER_KILIT: ALINAMADI" >> "$FAKE_LOG"
  fi
  flock -u 8 2>/dev/null || true
  exit 0
fi
exit 0
"""


class CalistirGuncellemeTestleri(unittest.TestCase):
    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix="otx104-"))
        self.addCleanup(shutil.rmtree, self.kok, True)
        self.log = self.kok / "fake.log"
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
        """Uzak (bare) + yerel klon. Uzakta 2 commit var; yerel ilk commit'te kalır."""
        self.uzak = self.kok / "uzak.git"
        self._git(self.kok, "init", "--bare", "-q", str(self.uzak))

        hazir = self.kok / "hazir"
        hazir.mkdir()
        self._git(hazir, "init", "-q")
        (hazir / "tests").mkdir()
        (hazir / "tests" / "test_ornek.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n"
            "        self.assertTrue(True)\n"
        )
        (hazir / "core").mkdir()
        (hazir / "core" / "runner.py").write_text("# sahte runner\n")
        (hazir / "REHBER.txt").write_text("sürüm 1\n")
        self._git(hazir, "add", "-A")
        self._git(hazir, "commit", "-qm", "surum 1")
        self.surum1 = self._git(hazir, "rev-parse", "HEAD")
        self._git(hazir, "remote", "add", "origin", str(self.uzak))
        self._git(hazir, "push", "-q", "origin", "HEAD:main")

        # Yerel kurulum: sürüm 1'e kadar olan klon + calistir.sh + sahte python
        self.kurulum = self.kok / "kurulum"
        subprocess.run(["git", "clone", "-q", str(self.uzak), str(self.kurulum)],
                       capture_output=True, check=True, env={**os.environ, **self.git_ortam})
        (self.kurulum / "sunucu").mkdir(exist_ok=True)
        shutil.copy2(CALISTIR, self.kurulum / "sunucu" / "calistir.sh")
        os.chmod(self.kurulum / "sunucu" / "calistir.sh", 0o755)
        (self.kurulum / "data").mkdir(exist_ok=True)
        (self.kurulum / "logs").mkdir(exist_ok=True)
        (self.kurulum / ".env").write_text("TELEGRAM_BOT_TOKEN=\nTELEGRAM_CHAT_ID=\nYEDEK_KOD_ADRESI=\n")
        sahte_py = self.kurulum / ".venv" / "bin" / "python"
        sahte_py.parent.mkdir(parents=True)
        sahte_py.write_text(SAHTE_PYTHON)
        os.chmod(sahte_py, 0o755)

        # Uzakta sürüm 2'yi hazırla (henüz yerelde yok)
        (hazir / "REHBER.txt").write_text("sürüm 2\n")
        self._git(hazir, "add", "-A")
        self._git(hazir, "commit", "-qm", "surum 2")
        self.surum2 = self._git(hazir, "rev-parse", "HEAD")
        self._git(hazir, "push", "-q", "origin", "HEAD:main")

    def _calistir(self, fazla_ortam: dict | None = None):
        ortam = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.kok),
            "LANG": "C.UTF-8",
            "FAKE_LOG": str(self.log),
            "FAKE_KILIT": str(self.kurulum / "data" / ".calisiyor.lock"),
            **self.git_ortam,
        }
        if fazla_ortam:
            ortam.update(fazla_ortam)
        return subprocess.run(
            ["bash", str(self.kurulum / "sunucu" / "calistir.sh"), "--simdi", "--tum-test"],
            cwd=str(self.kurulum), capture_output=True, text=True, timeout=180, env=ortam,
        )

    def _head(self) -> str:
        return self._git(self.kurulum, "rev-parse", "HEAD")

    def _log_metni(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def _kilidi_tut(self):
        tutamac = open(self.kurulum / "data" / ".calisiyor.lock", "a+")
        fcntl.flock(tutamac, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(tutamac.close)
        return tutamac

    # ------------------------------------------------------------------ #
    def test_runner_calisirken_kod_degismez(self):
        """T-UPD-RUN: kilit dolu iken kod DEĞİŞMEZ, güncelleme atlanır, çalışma sürer."""
        self._kilidi_tut()
        once = self._head()
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._head(), once, msg="runner çalışırken kod değişmemeli")
        self.assertEqual(self._head(), self.surum1)
        self.assertIn("kod güncellemesi atlandı", sonuc.stdout)
        # Çalışma normal ilerledi: runner çağrıldı (ve kilidi kendisi alamadı -> atlar).
        self.assertIn("PY_ARGS: -m core.runner", self._log_metni())

    def test_runner_yokken_guncelleme_calisir(self):
        """Kilit boşken güncelleme uygulanır (fast-forward) ve çalışma sürer."""
        self.assertEqual(self._head(), self.surum1)
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._head(), self.surum2, msg="runner yokken kod güncellenmeli")
        self.assertIn("Kod güncellendi", sonuc.stdout)
        self.assertIn("PY_ARGS: -m core.runner", self._log_metni())

    def test_kilit_exec_oncesi_birakilir(self):
        """Kilit `exec` öncesi bırakılmalı; yoksa runner kendi kilidini alamaz (bot hiç çalışmaz)."""
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        metin = self._log_metni()
        self.assertIn("RUNNER_KILIT: alindi", metin,
                      msg="runner kilidi alamadı: calistir.sh kilidi exec öncesi bırakmıyor")
        self.assertNotIn("RUNNER_KILIT: ALINAMADI", metin)

    def test_ardisik_cagrilar_bozulmaz(self):
        """İki ardışık çağrı: ikincisi güncelleme yapmaz, kilit artığı kalmaz."""
        ilk = self._calistir()
        ikinci = self._calistir()
        self.assertEqual(ilk.returncode, 0, msg=ilk.stdout + ilk.stderr)
        self.assertEqual(ikinci.returncode, 0, msg=ikinci.stdout + ikinci.stderr)
        self.assertEqual(self._head(), self.surum2)
        self.assertNotIn("Kod güncellendi", ikinci.stdout, msg="aynı sürüm tekrar uygulanmamalı")
        # Kilit dosyası serbest olmalı (artık kilit kalmamış)
        tutamac = open(self.kurulum / "data" / ".calisiyor.lock", "a+")
        self.addCleanup(tutamac.close)
        fcntl.flock(tutamac, fcntl.LOCK_EX | fcntl.LOCK_NB)  # hata verirse test kırılır

    def test_bozuk_surum_uygulanmaz_ve_tekrar_denenmez(self):
        """B-14 korunur: testleri geçmeyen sürüm uygulanmaz, kaydedilir, tekrar denenmez."""
        sonuc = self._calistir({"FAKE_TEST_EXIT": "1"})
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._head(), self.surum1, msg="testleri geçmeyen sürüm uygulanmamalı")
        self.assertIn("ESKİ sürüme dönüldü", sonuc.stdout)
        self.assertEqual((self.kurulum / "logs" / ".bozuk_surum").read_text().strip(), self.surum2)

        # İkinci çalışma: bozuk sürüm tekrar DENENMEZ
        ikinci = self._calistir()
        self.assertEqual(ikinci.returncode, 0, msg=ikinci.stdout + ikinci.stderr)
        self.assertEqual(self._head(), self.surum1)
        self.assertNotIn("Kod güncellendi", ikinci.stdout)

    def test_kilit_yolu_runner_ile_ayni(self):
        """Kilit yolu runner ile aynı olmalı (core/runner.py: data/.calisiyor.lock)."""
        runner = (DEPO / "core" / "runner.py").read_text()
        self.assertIn('_ROOT / "data" / ".calisiyor.lock"', runner)
        metin = CALISTIR.read_text()
        self.assertIn('data/.calisiyor.lock', metin.replace('"$BASE/data/.calisiyor.lock"',
                                                            "data/.calisiyor.lock"))
        self.assertIn("flock -n", metin)
        # Kilit exec öncesi bırakılmalı: fd kapatma satırı exec'ten ÖNCE gelmeli
        self.assertLess(metin.index("exec 9>&-"), metin.index('exec "$PY"'))


if __name__ == "__main__":
    unittest.main()
