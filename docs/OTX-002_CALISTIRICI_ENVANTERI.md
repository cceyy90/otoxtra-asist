# OTX-002: Yayın Yapabilen Tüm Çalıştırıcıların Envanteri

**Kapsam:** `docs/VPS_MIGRATION_MASTER_PLAN.md` §7.1 ve OTX-002 kartı.  
**Amaç:** VPS kesimi öncesinde paralel/çift yayın riskini sıfırlamak için yayın yapabilen tüm çalıştırıcıları, tetikleyicileri ve secret konumlarını tek tek belgelemek.  
**Not:** Bu belge yalnızca envanter ve durum tespiti içerir; çalışan sistemler kapatılmamış veya silinmemiştir. Secret değerleri okunmamış, yazdırılmamış ve değiştirilmemiştir.

---

## 1. Depo İçi Yayın Çalıştırıcıları ve Tetikleyiciler (Doğrulandı)

| Bileşen | Rol | Tetiklenme Yolu | Durum |
|---|---|---|---|
| `core/runner.py` | Ana çalıştırıcı (`python -m core.runner`) | Zamanlayıcı veya elle (`--simdi`, `--tum-test` hariç yayın yapabilir) | Depoda aktif kaynak kod |
| `sunucu/calistir.sh` | Sunucu sarmalayıcısı (`exec "$PY" -m core.runner "$@"`) | `cron` veya `systemd timer` tarafından saatlik çağrılır | Kurulum betiğiyle (`sunucu/kur.sh`) etkinleşir |
| `sunucu/baslangic/` + `sunucu/kur.sh` | Zamanlayıcı kurulumu (`/etc/cron.d/otoxtra` veya `otoxtra.timer`) | Yalnızca kurulum yapılan sunucuda çalışır | Depoda şablon olarak duruyor |

> **Özet:** Depo içinde bulut tabanlı otomatik bir tetikleyici (workflow/worker) yoktur; yayın yalnızca `core.runner` üzerinden ve sunucu zamanlayıcısı kurulu olan ortamda gerçekleşir.

---

## 2. GitHub Actions (Depo Doğrulandı / Ayarlar İnsan Doğrulaması Bekliyor)

- **Workflow dosyaları (`.github/workflows/*.yml` / `.yaml`):**
  - Depodaki **15 uzak dalın tamamında** (`main`, `sunucu-modu`, `sunucu-paketi`, `mainbackup-v5..v10`, `arena/*`) yapılan taramada **0 workflow dosyası** bulundu.
  - `schedule` veya `workflow_dispatch` ile çalışan hiçbir GitHub Actions tanımı depoda mevcut değildir.
- **GitHub Secrets / Ortam Değişkenleri:**
  - **Durum:** `[İNSAN DOĞRULAMASI GEREKLİ]`
  - **Gerekli envanter bilgisi:** Repo `Settings → Secrets and variables → Actions` altında tanımlı secret'ların eski bir otomasyon tarafından kullanılıp kullanılmadığı kontrol edilmeli. **Hiçbir secret silinmeyecek veya değiştirilmeyecek;** secret bulunması tek başına aktif bir yayın çalıştırıcısı olduğu anlamına gelmez. *(Değerler okunmaz/yazdırılmaz.)*

---

## 3. Cloudflare Worker ve Cron Tetikleyicisi

- **Depo içi iz:** Tüm dallarda `cloudflare`, `wrangler`, `worker` aramasında **0 dosya** bulundu.
- **Cloudflare hesabı:**
  - **Durum:** `[İNSAN DOĞRULAMASI GEREKLİ]`
  - **Doğrulanacaklar:** Cloudflare panelinde kurulu eski bir Worker, Cron Trigger veya Environment Variable (secret) bulunup bulunmadığı; varsa kapalı/silinmiş veya secret'larının kaldırılmış olduğu.

---

## 4. Eski Makine (Modem / Keenetic ve Kişisel Bilgisayarlar)

- **Eski modem / Keenetic:**
  - **Durum:** `[İNSAN DOĞRULAMASI GEREKLİ]`
  - **Doğrulanacaklar:** Keenetic/modem üzerinde çalışan eski bir cron, script veya container olmadığı.
- **Kişisel bilgisayarlar:**
  - **Durum:** `[İNSAN DOĞRULAMASI GEREKLİ]`
  - **Doğrulanacaklar:** Yerel bilgisayarda `cron`, Görev Zamanlayıcı (Task Scheduler) veya açık terminalde çalışan `core.runner` bulunmadığı; yerel `.env` kopyalarının otomatik çalışmadığı.

---

## 5. VPS (Test VPS ve Eski VPS)

- **Test VPS:**
  - **Durum:** `[İNSAN DOĞRULAMASI GEREKLİ]`
  - **Doğrulanacaklar:** Test VPS üzerinde `/etc/cron.d/otoxtra` veya `otoxtra.timer` aktif değil; `pgrep -af core.runner` boş. (Test sırasında canlı yayın yapılmayacaksa zamanlayıcı kapalı tutulur.)
- **Eski VPS (varsa):**
  - **Durum:** `[İNSAN DOĞRULAMASI GEREKLİ]`
  - **Doğrulanacaklar:** Eski VPS'te zamanlayıcının durdurulmuş/kaldırılmış olduğu ve çalışan `core.runner` süreci bulunmadığı.

---

## 6. İnsan Tarafından Yapılacak Doğrulama Adımları (Kısa ve Sıralı)

1. **GitHub Actions & Secrets:** Repo `Settings → Secrets and variables → Actions` ekranında aktif bir workflow/otomasyon tarafından kullanılan eski bir secret bağlantısı olmadığını doğrulayın (hiçbir secret silinmez/değiştirilmez).
2. **Cloudflare:** Cloudflare hesabında `Workers & Pages` altında otoXtra'ya ait aktif Worker veya Cron Trigger olmadığını (varsa kapatıldığını/secret'ının silindiğini) onayla.
3. **Eski makine (Keenetic / PC):** Eski modemde ve kişisel bilgisayarda zamanlanmış görev / çalışan `core.runner` olmadığını onayla.
4. **Test VPS / Eski VPS:** Sunucuda zamanlayıcının (`cron` / `otoxtra.timer`) kapalı olduğunu ve `pgrep -af core.runner` çıktısının boş olduğunu onayla.

---

## 7. OTX-103'e Geçiş İçin Kalan Engeller

Plan bağımlılık sırasına göre `OTX-103` (`OTX-001` + `OTX-002` bağımlı):
- `OTX-001`: Tamamlandı.
- `OTX-002`: Depo envanteri çıkarıldı; **yukarıdaki 4 insan doğrulama adımının onayı** bekleniyor.
- **Sonuç:** Bu 4 adım onaylandığında `OTX-002` tamamen kapanır ve `OTX-103` kilidi açılır.
