"""
tests/test_guncelle.py — sunucu/guncelle.sh (Telegram /guncelle ve /geri_al) davranışı.

Doğrulanan davranış (kapı AÇIK sözleşmesi):
  - /guncelle yeni sürüm varsa güvenli biçimde uygular; yoksa ZATEN_GUNCEL.
  - Güncelleme akışında SAĞLIK TESTİ ÇALIŞMAZ: başarısız test dosyaları içeren
    sürümler bile sorunsuz uygulanır (test paketi güncelleme sırasında hiç koşmaz).
  - Bağımlılık kurulumu (pip) başarısızsa otomatik eski sürüme dönülür ve sürüm
    reddedilir; retler yan etkisizdir.
  - Retler (kilit dolu, yerel değişiklik, ağ hatası, bozuk sürüm, yarım günlük)
    yan etkisizdir: kod, Git durumu ve kalıcı veriler değişmez.
  - Çıkış kodu ve son sonuç etiketi sözleşmesi sabittir; tekrar denemeler güvenlidir.
  - .env, data/, queue/ (yayın geçmişi dahil) hiçbir senaryoda değişmez.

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
GUNCELLEME_ISLEMI = DEPO / "sunucu" / "guncelleme_islemi.py"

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
# pip bu satırı ağ olmadan, saniyesinde reddeder (PAKET_HATASI için güvenilir tetik).
BOZUK_REQUIREMENTS = "gecersiz-istek!!!bozuk\n"


@unittest.skipIf(os.environ.get('OTOXTRA_SAGLIK_ICINDE') == '1',
                 'Güncelleme E2E: sağlık içinde değil, dış tam test koşusunda zorunlu')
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
        for name in ("surum_kurtarma.py", "guncelleme_islemi.py", "islem_agaci.py"):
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

    def _surum2_yayinla(self, test_icerigi: str = TEST_OK,
                        paket_icerigi: str | None = None) -> str:
        (self.hazir / "tests" / "test_ornek.py").write_text(test_icerigi)
        (self.hazir / "REHBER.txt").write_text("surum 2\n")
        if paket_icerigi is not None:
            (self.hazir / "requirements.txt").write_text(paket_icerigi)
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

    def _durum_kontrol(self) -> dict:
        """Korunması gereken durum: kod, kalıcı veriler ve işlem işaretleri.

        (Güncelleme mekanizmasının kendi kilit/durum dizini bu özete dahil
        değildir; bunlar kapı açıkken meşru olarak oluşur.)
        """
        o = {'head': self._head()}
        for ad in ('REHBER.txt', '.env', 'data/posted_news.json', 'queue/pipeline.json'):
            yol = self.kurulum / ad
            o[ad] = yol.read_bytes() if yol.exists() else None
        for ad in ('onceki.json', 'bozuk.json', 'islem.json'):
            yol = self.state / ad
            o['state/' + ad] = yol.read_bytes() if yol.exists() else None
        return o

    def _ret_ve_degismedi(self, beklenen_etiket: str, beklenen_kod: int) -> None:
        """Ret senaryosu: komut iki kez denenir, durum hiç değişmez."""
        before = self._durum_kontrol()
        for _i in range(2):
            result = self._calistir()
            self.assertEqual(result.returncode, beklenen_kod, result.stdout + result.stderr)
            self.assertEqual(self._etiket(result), beklenen_etiket)
            self.assertNotIn('SURUM: ', result.stdout)
            self.assertEqual(self._durum_kontrol(), before)

    # -- senaryolar ---------------------------------------------------------- #
    def test_yeni_surum_yoksa_zaten_guncel_degisiklik_yok(self):
        before = self._durum_kontrol()
        for _i in range(2):
            result = self._calistir()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(self._etiket(result), 'ZATEN_GUNCEL')
            self.assertEqual(self._durum_kontrol(), before)
        result = self._calistir('--geri-al')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(self._etiket(result), 'GERI_ALINACAK_YOK')
        self.assertEqual(self._durum_kontrol(), before)

    def test_yeni_surum_varsa_guncellenir_veri_korunur(self):
        self._surum2_yayinla()
        veri = self._durum_kontrol()
        result = self._calistir()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self._etiket(result), 'GUNCELLENDI')
        self.assertIn('SURUM: ', result.stdout)
        self.assertEqual(self._head(), self.surum2)
        self.assertEqual((self.kurulum / 'REHBER.txt').read_text(), 'surum 2\n')
        sonra = self._durum_kontrol()
        for ad in ('.env', 'data/posted_news.json', 'queue/pipeline.json'):
            self.assertEqual(sonra[ad], veri[ad], ad)
        self.assertIsNone(sonra['state/islem.json'])

    def test_basarisiz_testler_guncellemeyi_durdurmaz(self):
        """Sağlık testi mekanizması kaldırıldı: başarısız test içeren sürüm uygulanır.

        Eski davranışta bu sürüm TESTLER_BASARISIZ ile reddedilirdi; artık
        güncelleme akışında hiçbir test paketi koşmadığı için engel değildir.
        """
        self._surum2_yayinla(TEST_BOZUK)
        veri = self._durum_kontrol()
        result = self._calistir()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self._etiket(result), 'GUNCELLENDI')
        self.assertEqual(self._head(), self.surum2)
        self.assertEqual((self.kurulum / 'REHBER.txt').read_text(), 'surum 2\n')
        self.assertNotIn('TESTLER_BASARISIZ', result.stdout)
        sonra = self._durum_kontrol()
        for ad in ('.env', 'data/posted_news.json', 'queue/pipeline.json'):
            self.assertEqual(sonra[ad], veri[ad], ad)
        self.assertIsNone(sonra['state/islem.json'])

    def test_paket_kurulumu_hatasi_otomatik_geri_donus_ve_bozuk_isareti(self):
        """pip kurulumu başarısızsa mevcut geri alma mekanizması çalışır."""
        self._surum2_yayinla(paket_icerigi=BOZUK_REQUIREMENTS)
        veri = self._durum_kontrol()
        result = self._calistir()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self._etiket(result), 'PAKET_HATASI')
        # Otomatik geri dönüş: kod eski sürümde, veri bozulmadı.
        self.assertEqual(self._head(), self.surum1)
        self.assertEqual((self.kurulum / 'REHBER.txt').read_text(), 'surum 1\n')
        # Bildirim için (denenen -> geri dönülen) sürümü kayıtlı.
        self.assertIn('SURUM: ', result.stdout)
        sonraki = self._durum_kontrol()
        for ad in ('.env', 'data/posted_news.json', 'queue/pipeline.json'):
            self.assertEqual(sonraki[ad], veri[ad], ad)
        self.assertIsNone(sonraki['state/islem.json'])
        # Tekrar deneme: sürüm artık REDDEDİLMİŞTİR, yan etkisizdir.
        self._ret_ve_degismedi('BOZUK_SURUM', 3)

    def test_runner_kilitliyken_islem_yapmaz(self):
        self._surum2_yayinla()
        self._kilit_tut()
        self._ret_ve_degismedi('BOT_CALISIYOR', 75)

    def test_yerel_izlenen_degisiklik_korunur(self):
        self._surum2_yayinla()
        (self.kurulum / "REHBER.txt").write_text('elle yapilan degisiklik\n')
        before = self._durum_kontrol()
        for _i in range(2):
            result = self._calistir()
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            self.assertEqual(self._etiket(result), 'YEREL_DEGISIKLIK')
            self.assertEqual(self._durum_kontrol(), before)
        self.assertEqual((self.kurulum / 'REHBER.txt').read_text(),
                         'elle yapilan degisiklik\n')

    def test_uzak_depo_erisilemezse_guvenli_durur(self):
        self._surum2_yayinla()
        self._git(self.kurulum, 'remote', 'set-url', 'origin', str(self.kok / 'yok.git'))
        self._ret_ve_degismedi('AG_HATASI', 3)

    def test_geri_al_mevcut_onceki_kaydini_degistirmez(self):
        self._surum2_yayinla()
        self._git(self.kurulum, 'fetch', '-q', 'origin', 'main')
        self._git(self.kurulum, 'merge', '--ff-only', '-q', 'FETCH_HEAD')
        self.state.mkdir()
        (self.state / 'onceki.json').write_text('{"commit": "' + self.surum1 + '"}')
        before = self._durum_kontrol()
        # Biçimi tanınmayan kayıt: komutlar onu değiştirmez; geri_al güvenli
        # biçimde GERI_ALMA_HATASI ile durur, güncelleme ZATEN_GUNCEL der.
        for args, (kod, etiket) in (((), (0, 'ZATEN_GUNCEL')),
                                    (('--geri-al',), (3, 'GERI_ALMA_HATASI')),
                                    ((), (0, 'ZATEN_GUNCEL')),
                                    (('--geri-al',), (3, 'GERI_ALMA_HATASI'))):
            result = self._calistir(*args)
            self.assertEqual(result.returncode, kod, result.stdout + result.stderr)
            self.assertEqual(self._etiket(result), etiket)
            self.assertEqual(self._durum_kontrol(), before)

    def test_yarim_gunluk_varsa_acilista_kurtarilir(self):
        self._surum2_yayinla()
        self._git(self.kurulum, 'fetch', '-q', 'origin', 'main')
        from sunucu.surum_kurtarma import Kurtarma
        k = Kurtarma(self.kurulum, self.venv, self.state)
        sid = k.olustur()
        k.gunluk_baslat(sid, self.surum2)
        self._git(self.kurulum, 'merge', '--ff-only', '-q', self.surum2)
        veri = self._durum_kontrol()
        result = self._calistir()
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self._etiket(result), 'YARIDA_KALDI')
        # Yarım işlem kurtarıldı: günlük temiz, kod eski sürümde.
        self.assertFalse((self.state / 'islem.json').exists())
        self.assertEqual(self._head(), self.surum1)
        sonraki = self._durum_kontrol()
        for ad in ('.env', 'data/posted_news.json', 'queue/pipeline.json'):
            self.assertEqual(sonraki[ad], veri[ad], ad)

    def test_mevcut_basari_isaretleri_korunur(self):
        self._surum2_yayinla()
        self.state.mkdir()
        (self.state / 'onceki.json').write_text('{"commit": "' + self.surum1 + '"}')
        before = self._durum_kontrol()
        for _i in range(2):
            result = self._calistir()
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            self.assertEqual(self._etiket(result), 'GERI_ALMA_HATASI')
            self.assertEqual(self._durum_kontrol(), before)

    def test_mevcut_bozuk_surum_isareti_korunur(self):
        self._surum2_yayinla()
        self.state.mkdir()
        (self.state / 'bozuk.json').write_text(
            '{"format": 1, "commit": "' + self.surum2 + '"}')
        before = self._durum_kontrol()
        for _i in range(2):
            result = self._calistir()
            self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
            self.assertEqual(self._etiket(result), 'BOZUK_SURUM')
            self.assertEqual(self._durum_kontrol(), before)

    def test_son_satir_her_zaman_sonuc_etiketi(self):
        """Ops servisi son satırı okur: çıktının son satırı 'SONUC: ...' olmalı."""
        self._surum2_yayinla()
        sonuc = self._calistir()
        self.assertTrue(sonuc.stdout.rstrip().splitlines()[-1].startswith("SONUC: "), msg=sonuc.stdout)


class SaglikTestiMekanizmasiKaldirildi(unittest.TestCase):
    """Güncelleme kodunun hiçbir aşamada sağlık testi/izolasyon başlatmadığının
    kod üzerinden doğrulanması (süreç başlatmadan, statik kanıt)."""

    def _kod(self, yol: Path) -> str:
        # Yorum satırları tarama dışı: açıklama metinleri koda kanıt sayılmaz.
        satirlar = []
        for s in yol.read_text(encoding="utf-8").splitlines():
            kirp = s.strip()
            if kirp.startswith("#"):
                continue
            satirlar.append(s)
        return "\n".join(satirlar).lower()

    def test_guncelleme_kodunda_test_veya_izolasyon_izi_yok(self):
        kod = self._kod(GUNCELLEME_ISLEMI)
        yasaklar = [
            "izolasyon", "landlock", "seccomp", "unshare", "prctl",
            "unittest", "discover", "izolasyon_baslatici", "izolasyon.py",
            "otx-saglik", "otoxtra_saglik", "saglik_hook", "def _saglik",
            "ad-alani", "kisitli", "venv-ro", "pidfd", "process_vm_readv",
            "test_*.py", "test_", "copytree", "pip', 'check",
        ]
        for yasak in yasaklar:
            self.assertNotIn(yasak, kod,
                             msg=f"guncelleme_islemi.py hâlâ '{yasak}' izi taşıyor")

    def test_guncelleme_modulu_izolasyon_ve_saglik_apisini_tasimaz(self):
        import sunucu.guncelleme_islemi as gi
        for ad in ("izolasyon_bul", "IZOLASYON_BASLATICI", "IZOLASYON_AD_ALANI",
                   "_landlock_surumu", "_seccomp_kapisi_var", "_kisitli_eksikleri",
                   "_kisitli_uyarisi", "_ad_alani_dene"):
            self.assertFalse(hasattr(gi, ad), ad)
        self.assertFalse(hasattr(gi.GuncellemeIslemi, "_saglik"))
        import inspect
        ozellik = inspect.signature(gi.GuncellemeIslemi.__init__).parameters
        self.assertNotIn("saglik", ozellik)

    def test_guncelleme_akisi_icin_bekleme_zaman_asimi_yok(self):
        """Sağlık testine ait bekleme/zaman aşımı/bekçi bağlantıları akışta yok.

        (Komut ağacı bekçisi yalnız genel süreç yönetimi içindir; git/pip
        komutlarını sarar ve bilinçli olarak korunmuştur.)
        """
        kod = self._kod(GUNCELLEME_ISLEMI)
        self.assertIn("komut_agaci", kod)  # korunan genel süreç yönetimi
        self.assertNotIn("timeout=test", kod)
        self.assertNotIn("signal.alarm", kod)
        self.assertNotIn("signal.pause", kod)


if __name__ == "__main__":
    unittest.main()
