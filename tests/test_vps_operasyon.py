"""
tests/test_vps_operasyon.py — VPS servis yapısı ve operasyon sözleşmesi.

Doğrulanan davranış:
  - systemd birimleri tutarlı: her ExecStart'taki betik/modül depoda var; zamanlayıcılar doğru
    servise bağlı; yedek 03:30; ops servisi sürekli çalışır (Restart=always) ve hata bildirimine bağlı.
  - kur.sh birimleri kurar, eski cron dosyasını kaldırır ve cron dosyası yazmaz (çift çalışma yok).
  - kontrol.py beklenen timer adını arar.
  - yedek.sh beklenmeyen hatada Telegram'a bildirir (sahte stat ile tetiklenir; gerçek yedek yok).
  - geri_yukle.sh yeni zamanlayıcıları da denetler (çalışırken geri yükleme reddedilir).

Yalnızca depo dosyaları okunur ve geçici dizinlerde betik çalışır. Gerçek sunucu, systemd, ağ yok.
"""

import configparser
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

DEPO = Path(__file__).resolve().parent.parent
SYSTEMD = DEPO / "sunucu" / "systemd"
KUR = DEPO / "sunucu" / "kur.sh"
YEDEK = DEPO / "sunucu" / "yedek.sh"
GERI = DEPO / "sunucu" / "geri_yukle.sh"
GUNCELLE = DEPO / "sunucu" / "guncelle.sh"
KONTROL = DEPO / "core" / "kontrol.py"
BIRIMLER = [
    "otoxtra.service", "otoxtra.timer",
    "otoxtra-yedek.service", "otoxtra-yedek.timer",
    "otoxtra-ops.service", "otoxtra-hata.service",
]


def _birim(ad: str) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str  # büyük/küçük harf korunur (systemd anahtarları)
    cp.read_string((SYSTEMD / ad).read_text(encoding="utf-8"))
    return cp


class SystemdBirimTestleri(unittest.TestCase):
    def test_tum_birimler_var(self):
        for ad in BIRIMLER:
            self.assertTrue((SYSTEMD / ad).is_file(), msg=ad)

    def test_execstart_hedefleri_depoda_var(self):
        """ExecStart'taki her betik veya Python modülü depoda gerçekten bulunmalı."""
        for ad in BIRIMLER:
            if not ad.endswith(".service"):
                continue
            exec_start = _birim(ad).get("Service", "ExecStart")
            if "sunucu/" in exec_start:
                betik = exec_start.split("/opt/otoxtra/", 1)[1].split()[0]
                self.assertTrue((DEPO / betik).is_file(), msg=f"{ad}: {betik}")
            if " -m " in exec_start:
                modul = exec_start.split(" -m ", 1)[1].split()[0]
                self.assertTrue((DEPO / (modul.replace(".", "/") + ".py")).is_file(), msg=f"{ad}: {modul}")

    def test_servisler_otoxtra_kullanicisi_ile_calisir(self):
        for ad in BIRIMLER:
            if ad.endswith(".service"):
                self.assertEqual(_birim(ad).get("Service", "User"), "otoxtra", msg=ad)
                self.assertEqual(_birim(ad).get("Service", "WorkingDirectory"), "/opt/otoxtra", msg=ad)
                self.assertEqual(_birim(ad).get("Service", "Group"), "otoxtra", msg=ad)
                self.assertIn("Environment=HOME=/var/lib/otoxtra", (SYSTEMD / ad).read_text(), msg=ad)

    def test_zamanlayici_baglari_ve_zamanlari(self):
        saatlik = _birim("otoxtra.timer")
        self.assertEqual(saatlik.get("Timer", "Unit"), "otoxtra.service")
        self.assertEqual(saatlik.get("Timer", "OnCalendar"), "*-*-* *:00:00")
        self.assertEqual(saatlik.get("Timer", "Persistent"), "false")

        yedek = _birim("otoxtra-yedek.timer")
        self.assertEqual(yedek.get("Timer", "Unit"), "otoxtra-yedek.service")
        self.assertEqual(yedek.get("Timer", "OnCalendar"), "*-*-* 03:30:00")
        self.assertEqual(yedek.get("Timer", "Persistent"), "true")

    def test_ops_surekli_calisir_ve_hata_bildirimine_bagli(self):
        ops = _birim("otoxtra-ops.service")
        self.assertEqual(ops.get("Service", "Restart"), "always")
        self.assertEqual(ops.get("Service", "Type"), "simple")
        self.assertEqual(ops.get("Unit", "OnFailure"), "otoxtra-hata.service")
        self.assertIn("multi-user.target", ops.get("Install", "WantedBy"))
        hata = _birim("otoxtra-hata.service")
        self.assertIn("--hata-bildir otoxtra-ops.service", hata.get("Service", "ExecStart"))

    def test_timer_ve_servis_kur_listesinde(self):
        kur = KUR.read_text(encoding="utf-8")
        for ad in BIRIMLER:
            self.assertIn(ad, kur, msg=f"kur.sh bu birimi kurmuyor: {ad}")
        self.assertNotRegex(kur, r"(?m)^\s*systemctl\s+(?:enable|start|restart|reenable)\b[^\n]*otoxtra(?:-yedek)?\.timer\b")
        self.assertIn("systemctl enable --now otoxtra-ops.service", kur)

    def test_kur_cron_dosyasi_yazmaz_eskisini_kaldirir(self):
        kur = KUR.read_text(encoding="utf-8")
        self.assertNotIn("cat > /etc/cron.d/otoxtra", kur)
        self.assertIn("rm -f /etc/cron.d/otoxtra", kur)

    def test_kontrol_beklenen_timer_adini_arar(self):
        kontrol = KONTROL.read_text(encoding="utf-8")
        self.assertIn('Path("/etc/systemd/system/otoxtra.timer")', kontrol)
        self.assertTrue((SYSTEMD / "otoxtra.timer").is_file())

    def test_geri_yukle_yeni_zamanlayicilari_denetler(self):
        geri = GERI.read_text(encoding="utf-8")
        self.assertIn("otoxtra-yedek.timer", geri)
        self.assertIn("otoxtra-ops.service", geri)


class GuncelleBetigiTestleri(unittest.TestCase):
    def test_guncelle_betigi_calistirilabilir(self):
        self.assertTrue(os.access(GUNCELLE, os.X_OK) or GUNCELLE.stat().st_mode & stat.S_IXUSR)

    def test_guncelle_sonuc_etiketleri_ops_tablolariyla_uyumlu(self):
        """Uretilebilen her SONUC etiketi core/ops_bot.py tablosunda karsiligi olmali.

        Etiketler artik guncelleme_islemi.py'den uretilir (guncelle.sh ince
        sarmalayicidir); saglik testi etiketleri (TESTLER_BASARISIZ vb.)
        kaldirildigi icin tablolarda da yer almaz.
        """
        import re
        from core import ops_bot

        kaynak = (DEPO / "sunucu" / "guncelleme_islemi.py").read_text(encoding="utf-8")
        etiketler = set(re.findall(r"return '([A-Z_]+)', \d", kaynak))
        etiketler.update(re.findall(r"else '([A-Z_]+)'", kaynak))
        etiketler.add("DEPO_YOK")      # guncelle.sh depo yok kontrolu
        etiketler.add("ZAMAN_ASIMI")   # ops dis bekci zamani asimi
        self.assertIn("GUNCELLENDI", etiketler)  # tarama calisiyor mu dogrulamasi
        for etiket in sorted(etiketler):
            self.assertTrue(
                etiket in ops_bot.GUNCELLE_SONUCLARI or etiket in ops_bot.GERI_AL_SONUCLARI,
                msg=f"ops_bot tablosunda yok: {etiket}",
            )
        # Kaldirilan saglik testi etiketi artik uretilmez ve tabloda yer almaz.
        self.assertNotIn("TESTLER_BASARISIZ", ops_bot.GUNCELLE_SONUCLARI)
        self.assertNotIn("IZOLASYON_YOK", ops_bot.GUNCELLE_SONUCLARI)


class YedekHataBildirimTestleri(unittest.TestCase):
    """Açıkça yakalanmayan bir hata Telegram bildirimi üretmeli (ERR tuzağı)."""

    def setUp(self):
        self.kok = Path(tempfile.mkdtemp(prefix="yedek-err-"))
        self.addCleanup(shutil.rmtree, self.kok, True)
        self.kurulum = self.kok / "kurulum"
        (self.kurulum / "sunucu").mkdir(parents=True)
        (self.kurulum / "data").mkdir()
        (self.kurulum / "queue").mkdir()
        shutil.copy2(YEDEK, self.kurulum / "sunucu" / "yedek.sh")
        os.chmod(self.kurulum / "sunucu" / "yedek.sh", 0o755)
        (self.kurulum / ".env").write_text("YEDEK_SIFRESI=test-parolasi-0001\n")
        (self.kurulum / "data" / "posted_news.json").write_text("{}")
        (self.kurulum / "queue" / "pipeline.json").write_text("{}")
        self.bildirim = self.kok / "bildirim.txt"
        self.shim = self.kok / "shim"
        self.shim.mkdir()
        # Sahte stat: yedek.sh'deki BOYUT=$(stat ...) satırında başarısız olur (ERR tetikler).
        sahte = self.shim / "stat"
        sahte.write_text("#!/bin/sh\necho sahte-stat-hatasi >&2\nexit 1\n")
        os.chmod(sahte, 0o755)

    def test_beklenmeyen_hata_telegram_bildirimi_uretir(self):
        ortam = {
            "PATH": f"{self.shim}:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.kok),
            "LANG": "C.UTF-8",
            "OTOXTRA_BILDIRIM_KOMUTU": f"printf '%s' \"$BILDIRIM_METNI\" > '{self.bildirim}'",
        }
        sonuc = subprocess.run(
            ["bash", str(self.kurulum / "sunucu" / "yedek.sh")],
            cwd=str(self.kurulum), capture_output=True, text=True, timeout=120, env=ortam,
        )
        self.assertNotEqual(sonuc.returncode, 0, msg=sonuc.stdout + sonuc.stderr)
        self.assertTrue(self.bildirim.exists(), msg="ERR tuzağı bildirim göndermedi\n" + sonuc.stderr)
        self.assertIn("beklenmedik bir hatayla durdu", self.bildirim.read_text(encoding="utf-8"))
        # Geçici (.part) dosyalar temizlenmiş olmalı
        self.assertEqual(list((self.kurulum / "backups").glob(".tmp-*")), [])


class OtomatikGuncellemeYokTestleri(unittest.TestCase):
    """Saatlik zamanlayıcı yalnızca runner'ı çalıştırır; kod güncellemesi yalnızca /guncelle ile."""

    def _oku(self, yol: Path) -> str:
        return yol.read_text(encoding="utf-8")

    def test_saatlik_birim_yalnizca_calistir_sh_calistirir(self):
        exec_satirlari = [s for s in self._oku(SYSTEMD / "otoxtra.service").splitlines() if s.startswith("ExecStart=")]
        self.assertEqual(len(exec_satirlari), 1)
        self.assertTrue(exec_satirlari[0].endswith("sunucu/calistir.sh"))
        self.assertNotIn("guncelle", " ".join(exec_satirlari))

    def test_guncelle_betigi_yalnizca_ops_servisinden_cagrilir(self):
        for yol in SYSTEMD.glob("*.service"):
            metin = self._oku(yol)
            if yol.name == "otoxtra-ops.service":
                continue
            self.assertNotIn("guncelle.sh", metin, msg=yol.name)
        self.assertIn("core.ops_bot", self._oku(SYSTEMD / "otoxtra-ops.service"))

    def test_ops_servisi_yeniden_baslatmada_guncellemeyi_oldurmez(self):
        metin = self._oku(SYSTEMD / "otoxtra-ops.service")
        self.assertIn("KillMode=process", metin)
        self.assertIn("Restart=always", metin)

    def test_calistir_sh_git_guncellemesi_yapmaz(self):
        kod = "\n".join(s for s in self._oku(DEPO / "sunucu" / "calistir.sh").splitlines()
                        if not s.lstrip().startswith("#"))
        for desen in ("git fetch", "git merge", "git pull", "git reset", "git checkout"):
            self.assertNotIn(desen, kod)

    def test_zamanlayici_saatlik_ve_yedek_gunluk(self):
        cp = configparser.ConfigParser(strict=False, interpolation=None)
        cp.read(SYSTEMD / "otoxtra.timer", encoding="utf-8")
        self.assertIn("*:00:00", cp["Timer"].get("OnCalendar", ""))
        cp.read(SYSTEMD / "otoxtra-yedek.timer", encoding="utf-8")
        self.assertIn("03:30", cp["Timer"].get("OnCalendar", ""))

if __name__ == "__main__":
    unittest.main()
