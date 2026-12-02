# OTX — Sağlık testi izolasyon süpervizörü takılma düzeltmesi

Dal: `arena/94337fe4-otoxtra-asist` (taban: `9485117`, `main`)
Kapsam: yalnızca `sunucu/guncelleme_islemi.py` içindeki izolasyon başlatıcısı ve
`tests/test_saglik_izolasyon.py`. Landlock, seccomp filtresi, dış ağ engeli ve
test akışı DEĞİŞTİRİLMEDİ.

## 1. Kanıtlanan hata

`IZOLASYON_BASLATICI` içindeki `_supervizor()` döngüsü, `select()` "hazır" dediği
sürece `SECCOMP_IOCTL_NOTIF_RECV`'i **zaman aşımı olmadan** çağırıyordu.

Bu korumasızdı, çünkü iki gerçek durumda `select` dinleme fd'sini "hazır"
gösterirken **bekleyen bildirim yoktur** ve `NOTIF_RECV` süresiz bloklanır:

| Durum | Çekirdek davranışı (bu sandbox'ta ölçüldü, 6.1.158) |
|---|---|
| Bildirim üreten iş parçacığı öldü, süreç yaşıyor | `RECV` bloklar |
| Dinleme fd'sinin sahibi süreç öldü, `pidfd` YOK (`pidfd_open` başarısız) | `select` hazır der, `RECV` **sonsuza kadar** bloklar |
| Dinleme fd'sinin sahibi süreç öldü, `pidfd` VAR | `select` pidfd'yi de hazır gösterir (eski döngü kurtulur) |

Ek ölçüm: **`O_NONBLOCK` bu fd'de yok sayılıyor** — `F_SETFL(O_NONBLOCK)`
uygulanıyor ama bekleyen bildirim yokken `ioctl` yine `EAGAIN` yerine blokluyor
(3 saniyelik alarmla kesildi). Bu yüzden "non-blocking + EAGAIN" tek başına
yeterli değildir.

### Yeniden üretim (eski kod, gerçek süreçler)

```
ESKI     TAKILDI (15s) <-- hata      # pidfd_open geçersiz syscall yapılmış
YENI     kod=2    sure= 0.05s        # takılmadan çıkıyor
```

Ayrıca uçtan uca `IzolasyonUcUcaTestleri.test_kisitli_mod_zorunlu_mekanizmalarla_calisir`
eski kodda **600 saniyede tamamlanmadı**, yeni kodda ~4 s'de geçti.

## 2. Düzeltme

`sunucu/guncelleme_islemi.py` → `IZOLASYON_BASLATICI`

1. **`_bildirim_al(fd, notf, zaman_asimi)`** (yeni): `NOTIF_RECV` yalnızca kısa
   bir `SIGALRM` (`setitimer`) kurulmuşken çağrılır (`_NOTIF_ZAMAN_ASIMI = 0.25`).
   Süre dolarsa çağrı `EINTR` ile kesilir; **kesilen çağrı bekleyen bildirimi
   tüketmez** (gerçek fd ile doğrulandı: kesintiden sonra gelen bildirim normal
   alındı). `EAGAIN`/`EINTR` "bildirim yok" sayılır; dışarıdan kurulmuş bir
   alarm varsa aynen geri konur; sinyal kurulamazsa bloklayan yola girilmez.
2. **`_guvenli_waitpid`**: `(bitti, durum)` yerine doğrudan `çıkış kodu | None`.
   `ECHILD` (zaten reap edilmiş) → güvenli başarısızlık `1`; `waitstatus_to_exitcode`
   tek yerde. Normal bitiş `0`, test başarısızlığı `1`, sinyalle ölüm negatif kod
   (ör. `-9`) olarak döner.
3. **`_cocugu_topla`** (yeni): hata yollarında çocuk `SIGKILL` ile durdurulup
   sınırlı sürede reap edilir — zombi kalmaz, toplama ikinci bir takılma noktası
   olmaz.
4. **`main()`**: `r_kanal` her yolda kapanır; `pidfd_getfd` başarısızsa `pidfd`
   kapatılır, çocuk toplanır, dönüş kodu `2` (testler BAŞLATILMAZ — kapalı yönde
   başarısız).
5. Süpervizör döngüsü: pidfd varsa `select` onu da izler; her `NOTIF_RECV`
   zaman aşımlıdır; picture hatasında döngü `waitpid`'e döner.

## 3. Eklenen testler (7, hepsi gerçek alt süreç)

`tests/test_saglik_izolasyon.py` → `GercekSurecTestleri`
(yetenek yoksa `SkipTest`; Landlock/seccomp/pidfd_getfd yoklamasıyla)

| Test | Ne doğrular |
|---|---|
| `test_cocuk_bildirim_beklerken_olunce_surevizor_takilmaz` | Çocuk `connect()` ile bildirim üretip `SIGKILL` alır; süpervizör takılmadan çıkar, kod `247` (`-9 & 0xFF`), sıfır değil |
| `test_pidfd_alinamazsa_takilmaz_ve_2_doner` | `pidfd_open` yok → süpervizör **takılmadan** `2` döner, `KALAN 0` (zombi yok) |
| `test_dinleyici_alinamazsa_cocuk_zombi_birakilmaz` | `pidfd_getfd` yok → `2` + çocuk toplanır |
| `test_bekleyen_bildirim_yokken_recv_zaman_asimiyla_kesilir` | Gerçek seccomp dinleyicisi: bekleyen bildirim yokken `RECV` bloklar, `SIGALRM` `EINTR` ile keser (< 5 s) |
| `test_cocuk_normal_biter_exit_kodu_korunur` | Normal bitiş → `0` |
| `test_cocuk_hata_ile_biter_exit_kodu_1_doner` | Test başarısızlığı → `1` |
| `test_bildirim_uretmeden_biten_cocuk_takilmaz` | Hiç bildirim üretmeyen çocuk → `0` |

**Regresyon kanıtı:** aynı 7 test, `HEAD`'deki eski başlatıcı ile koşulduğunda
3 tanesi başarısız oluyor — ikisi gerçek takılma (`TimeoutExpired`), biri
zaman aşımı yardımcısının yokluğu. Yeni kodda 7/7 geçiyor.

## 4. Test sonuçları

### Odak dosyası

```
python3 -m unittest tests.test_saglik_izolasyon
Ran 22 tests in 12.700s
OK
```
(15 mevcut + 7 yeni; hepsi geçti, uyarı yok)

### Tam paket (önce/sonra)

```
baz çizgi (HEAD)        : Ran 293 tests — FAILED (failures=2, errors=31, skipped=4)
değişiklik sonrası      : Ran 300 tests — FAILED (failures=2, errors=31, skipped=4)
```

- Başarısız/hata veren test kümesi **birebir aynı** (`diff` boş, 33 satır).
- Fark yalnızca **+7 yeni geçen test**.
- Mevcut 33 sorun bu sandbox'ta eksik üçüncü taraf bağımlılıklarından
  (`feedparser`, `requests`, `bs4` → `ImportError`: `test_kayit_yok`,
  `test_orchestrator_flow`, `test_fetch_resilience`, `test_olcum` …); izolasyon
  düzeltmesiyle ilgili tek bir satır yok (`grep -icE "izolasyon|surevizor"` = 0).
  Dal değişikliği bu hataları ne artırdı ne azalttı.

## 5. Kısıt durumu

- VPS'e bağlanılmadı, VPS üzerinde işlem yapılmadı.
- Mevcut güncelleme süreci durdurulmadı/öldürülmedi.
- Merge yapılmadı, PR açılmadı. Yalnızca `main`'den açılan bu çalışma dalında
  değişiklik hazır.
