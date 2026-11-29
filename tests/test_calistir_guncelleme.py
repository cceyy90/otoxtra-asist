"""
tests/test_calistir_guncelleme.py — calistir.sh artık KOD GÜNCELLEMEZ (otomatik güncelleme kaldırıldı).

Doğrulanan davranış:
  - calistir.sh git fetch/merge/reset/pull yapmaz; origin'de yeni sürüm olsa bile kod değişmez.
  - Runner, TELEGRAM_TUKETICI=ops ortamıyla başlar (getUpdates tek tüketici: operasyon servisi).
  - Kilit doluyken (güncelleme/yedek sürüyor) bu tur atlanır; runner başlamaz.
  - Kilidi exec boyunca runner'a devreder; iki işlem arasında boşluk yoktur.

Yalnızca geçici dizinler ve sahte depo/python. Gerçek VPS, .env, Telegram ve ağ yok.
"""
import fcntl
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

DEPO = Path(__file__).resolve().parent.parent
CALISTIR = DEPO / "sunucu" / "calistir.sh"

SAHTE_PYTHON = """#!/usr/bin/env bash
echo "PY_ARGS: $*" >> "$FAKE_LOG"
echo "TUKETICI: ${TELEGRAM_TUKETICI:-yok}" >> "$FAKE_LOG"
if [ "$1" = "-m" ] && [ "$2" = "core.runner" ]; then
  if [ "${OTOXTRA_RUNNER_LOCK_FD:-}" = 9 ] && flock -n 9; then
    exec 8>>"$FAKE_KILIT"
    if flock -n 8; then
      echo "RUNNER_KILIT: HATALI_BOSLUK" >> "$FAKE_LOG"
    else
      echo "RUNNER_KILIT: devralindi" >> "$FAKE_LOG"
    fi
    exec 8>&-
  else
    echo "RUNNER_KILIT: ALINAMADI" >> "$FAKE_LOG"
  fi
fi
exit 0
"""


class CalistirGuncellemeTestleri(unittest.TestCase):
    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix="calistir-"))
        self.addCleanup(shutil.rmtree, self.kok, True)
        self.git_ortam = {
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.t",
            "GIT_CONFIG_GLOBAL": str(self.kok / "gitconfig"),
        }
        (self.kok / "gitconfig").write_text("[safe]\n\tdirectory = *\n[init]\n\tdefaultBranch = main\n")
        self.log = self.kok / "fake.log"

        uzak = self.kok / "uzak.git"
        self._git(self.kok, "init", "--bare", "-q", str(uzak))
        hazir = self.kok / "hazir"
        hazir.mkdir()
        self._git(hazir, "init", "-q")
        (hazir / "REHBER.txt").write_text("sürüm 1\n")
        self._git(hazir, "add", "-A")
        self._git(hazir, "commit", "-qm", "surum 1")
        self.surum1 = self._git(hazir, "rev-parse", "HEAD")
        self._git(hazir, "remote", "add", "origin", str(uzak))
        self._git(hazir, "push", "-q", "origin", "HEAD:main")

        self.kurulum = self.kok / "kurulum"
        subprocess.run(["git", "clone", "-q", str(uzak), str(self.kurulum)], check=True,
                       capture_output=True, env={**os.environ, **self.git_ortam})
        (self.kurulum / "sunucu").mkdir(exist_ok=True)
        shutil.copy2(CALISTIR, self.kurulum / "sunucu" / "calistir.sh")
        os.chmod(self.kurulum / "sunucu" / "calistir.sh", 0o755)
        (self.kurulum / "data").mkdir(exist_ok=True)
        (self.kurulum / "logs").mkdir(exist_ok=True)
        sahte = self.kurulum / ".venv" / "bin" / "python"
        sahte.parent.mkdir(parents=True)
        sahte.write_text(SAHTE_PYTHON)
        os.chmod(sahte, 0o755)

        # Uzakta yeni sürüm (yerelde henüz yok)
        (hazir / "REHBER.txt").write_text("sürüm 2\n")
        self._git(hazir, "add", "-A")
        self._git(hazir, "commit", "-qm", "surum 2")
        self._git(hazir, "push", "-q", "origin", "HEAD:main")

    def _git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                              check=True, env={**os.environ, **self.git_ortam}).stdout.strip()

    def _calistir(self):
        ortam = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(self.kok), "LANG": "C.UTF-8",
                 "OTOXTRA_VENV": str(self.kurulum / ".venv"),
                 "OTOXTRA_GUNCELLEME_DURUMU": str(self.kok / "durum"),
                 "FAKE_LOG": str(self.log),
                 "FAKE_KILIT": str(self.kurulum / "data" / ".calisiyor.lock"),
                 **self.git_ortam}
        return subprocess.run(["bash", str(self.kurulum / "sunucu" / "calistir.sh"), "--simdi"],
                              cwd=str(self.kurulum), capture_output=True, text=True,
                              timeout=60, env=ortam)

    def _log_metni(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def test_betik_git_guncelleme_komutu_icermez(self):
        """Otomatik güncelleme kaldırıldı: calistir.sh git fetch/merge/reset/pull çağırmaz."""
        metin = CALISTIR.read_text(encoding="utf-8")
        satirlar = [s for s in metin.splitlines() if not s.lstrip().startswith("#")]
        kod = "\n".join(satirlar)
        for desen in (r"\bgit\s+fetch\b", r"\bgit\s+merge\b", r"\bgit\s+reset\b", r"\bgit\s+pull\b",
                      r"\bgit\s+checkout\b", r"\bpip\s+install\b", r"\bunittest\b"):
            self.assertIsNone(re.search(desen, kod), msg=desen)

    def test_yeni_surum_olsa_bile_kod_degismez(self):
        """origin'de yeni sürüm var; calistir.sh onu çekmez, runner yine çalışır."""
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertEqual(self._git(self.kurulum, "rev-parse", "HEAD"), self.surum1)
        self.assertEqual((self.kurulum / "REHBER.txt").read_text(), "sürüm 1\n")
        self.assertIn("PY_ARGS: -m core.runner --simdi", self._log_metni())

    def test_kilit_doluyken_tur_atlanir(self):
        """Güncelleme/yedek kilidi tutarken runner başlamaz."""
        tutamac = open(self.kurulum / "data" / ".calisiyor.lock", "a+")
        self.addCleanup(tutamac.close)
        fcntl.flock(tutamac, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sonuc = self._calistir()
        self.assertEqual(sonuc.returncode, 0)
        self.assertNotIn("PY_ARGS", self._log_metni())
        self.assertIn("kilit dolu", sonuc.stdout)

    def test_kilit_exec_boyunca_korunur(self):
        """Runner fd 9'u devralırken bağımsız fd üzerinden kilit alınamaz."""
        self._calistir()
        self.assertIn("RUNNER_KILIT: devralindi", self._log_metni())
        self.assertNotIn("RUNNER_KILIT: HATALI_BOSLUK", self._log_metni())

    def test_gercek_runner_miras_kilit_devralir(self):
        import sys
        lock = self.kurulum / 'data' / '.calisiyor.lock'
        code = (
            'import os,pathlib,subprocess,sys; from core import runner; '
            'runner._LOCK_PATH=pathlib.Path(os.environ["LOCK"]); '
            'h=runner.acquire_lock(); assert h is not None; '
            'p=subprocess.run(["flock","-n",os.environ["LOCK"],"true"]); '
            'assert p.returncode != 0; h.close()'
        )
        env = {**os.environ, 'LOCK': str(lock), 'PY': sys.executable, 'CODE': code}
        command = 'exec 9>>"$LOCK"; flock -n 9; export OTOXTRA_RUNNER_LOCK_FD=9; exec "$PY" -c "$CODE"'
        result = subprocess.run(['bash', '-c', command], cwd=str(DEPO), env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        with open(lock, 'a+') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_yarim_guncellemede_runner_baslatilmaz(self):
        durum = self.kok / "durum"
        durum.mkdir()
        (durum / "islem.json").write_text("pending")
        result = self._calistir()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Yarım güncelleme", result.stdout)
        self.assertFalse(self.log.exists())

    def test_ardisik_cagrilar_bozulmaz(self):
        """Art arda iki tur da runner'ı başlatır, kod değişmez."""
        self.assertEqual(self._calistir().returncode, 0)
        self.assertEqual(self._calistir().returncode, 0)
        self.assertEqual(self._git(self.kurulum, "rev-parse", "HEAD"), self.surum1)
        self.assertEqual(self._log_metni().count("PY_ARGS: -m core.runner"), 2)


if __name__ == "__main__":
    unittest.main()
