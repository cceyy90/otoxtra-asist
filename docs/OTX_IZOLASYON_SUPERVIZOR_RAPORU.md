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
- İnceleme düzeltmelerinden sonra yeniden koşuldu: **300 test, failures=2,
  errors=31, skipped=4** — hata kümesi yine bit bit aynı (`diff` boş, 33 satır),
  izolasyon/süpervizörle ilgili günlük satırı 0.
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

---

# Ek: PR #11 teknik incelemesi (bağımsız gözden geçirme)

Altı madde, her biri ölçümle. Bulunan tek gerçek kusur düzeltildi ve bu dala
commit'lendi; diğer maddeler temiz.

## 1. SIGALRM / setitimer koruması — **BİR KUSUR BULUNDU ve DÜZELTİLDİ**

Ölçülen davranışlar (önceki hâli):

| Senaryo | Önce | Sonra |
|---|---|---|
| Önceden kurulmuş kullanıcı işleyicisi | korunuyor | korunuyor |
| Önceden kurulmuş `ITIMER_REAL` (30 s) | 29.99 s'e geri konuyor | geçen süre düşülerek geri konuyor |
| Kendi sayacımızın kapanması | kapalı (`interval 0`) | kapalı |
| **`setitimer` hata verirse işleyici** | **kullanıcı işleyicisi kayboluyordu (sızıntı)** | **geri yükleniyor** |

`signal.signal()` başarılı olup `setitimer()` hata verdiğinde eski kod tek
`try/except` içinde olduğu için işleyici geri yüklenmiyor, süreçte süpervizörün
zaman aşımı işleyicisi kalıyordu. Düzeltme: `signal()` ve `setitimer()` ayrı
`try` bloklarında; `setitimer` başarısızsa işleyici mutlaka geri yüklenir, çağrı
`(1, False)` döner (bloklayan yola girilmez).

Ayrıca timer geri yüklenirken çağrıda geçen süre düşülüyor; önceden tam süre
geri konduğu için kullanıcı alarmı kısa miktarda gecikebiliyordu.

Ek doğrulamalar: çağrı anında `SIGALRM` **maskeli değil** (timer `EINTR`
üretebilir) ve işleyici gerçekten `_zaman_asimi_isleyici`.

## 2. EINTR güvenliği — temiz

- Bekleyen bildirim yokken çağrı 0.25 s'de `EINTR` ile dönüyor, tüm timer/işleyici
  durumu geri yükleniyor.
- **Bildirim kaybı yok:** gerçek seccomp dinleyicisiyle önce iki kez zaman
  aşımına uğratıldı, sonra bildirim üretildi → bildirim normal alındı,
  `ID_VALID` başarılı, `_karar_ve_yerine_koy` `ENETUNREACH` döndürdü (dış ağ hâlâ
  kapalı) ve `NOTIF_SEND` başarılı oldu.
- `EAGAIN`, `EINTR` ile aynı "bildirim yok" yolunu izliyor; beklenmeyen hata
  (`EBADF`/`ENOENT`) döngüyü kilitlemiyor, kısa uykuyla `waitpid`'e dönüyor.
- Sinyal kurulamıyorsa bloklayabilecek çağrıya hiç girilmiyor.

## 3. Zombi / sahipsiz süreç — temiz

| Senaryo | Sonuç |
|---|---|
| Var olmayan / zaten reap edilmiş çocuk (`ECHILD`) | `1` (0 değil — bilinmeyen kod başarı sayılmaz) |
| Yaşayan çocuk | `None` |
| `_cocugu_topla` | 0.010 s'de topluyor, `/proc` kaydı kalmıyor |
| Uçtan uca: normal bitiş / `pidfd_getfd` yok / `pidfd_open` yok | `/proc`'ta kalan süreç **YOK** |

## 4. Dosya tanıtıcıları — temiz

`fd` kümesi `main()` öncesi/sonrası karşılaştırıldı (işaret fd'leriyle):
normal bitiş, test başarısızlığı, `pidfd_open` yok, `pidfd_getfd` yok,
Landlock kurulamadı, seccomp kurulamadı — hepsinde `yeni=[]`,
`kapanan=[]`, işaret fd'leri canlı. Sızıntı yok.

## 5. 7 entegrasyon testi — deterministik; eski kodda 3'ü yakalıyor

10 ardışık koşum: 10/10 geçti, ~0.65 s (sapma yok).

Eski başlatıcıyla izole koşum (her test tek tek):

| Test | Eski kodda |
|---|---|
| `test_pidfd_alinamazsa_takilmaz_ve_2_doner` | **YAKALADI** (takılma/zaman aşımı) |
| `test_dinleyici_alinamazsa_cocuk_zombi_birakilmaz` | **YAKALADI** (takılma/zaman aşımı) |
| `test_bekleyen_bildirim_yokken_recv_zaman_asimiyla_kesilir` | **YAKALADI** (zaman aşımlı yardımcı yok) |
| `test_cocuk_bildirim_beklerken_olunce_surevizor_takilmaz` | geçti (bkz. not) |
| `test_cocuk_normal_biter_exit_kodu_korunur` | geçti (doğru kod zaten vardı) |
| `test_cocuk_hata_ile_biter_exit_kodu_1_doner` | geçti (doğru kod zaten vardı) |
| `test_bildirim_uretmeden_biten_cocuk_takilmaz` | geçti |

**Dürüst not:** manşet senaryo (bildirim beklerken çocuğun ölmesi) pidfd
açılabildiği için eski kodda da geçiyordu; orada döngü ölümü `select` üzerinden
görüyor. Özgün kilitlenme yalnızca **pidfd yokken** oluşuyor ve onu
`test_pidfd_alinamazsa_takilmaz_ve_2_doner` birebir yakalıyor (eski kod 15 s'de
takılıyor, yeni kod 0.05 s'de `2` dönüyor). Testin belgesi bu ayrımı açıkça
yazacak şekilde güncellendi ve test artık çıkış süresine de üst sınır (20 s)
koyuyor.

## 6. İlgisiz değişiklik — yok

- `IZOLASYON_BASLATICI` **dışındaki** modül kodu bit bit aynı (`GuncellemeIslemi`,
  `_saglik`, `uygula`, `izolasyon_bul`, `_landlock_surumu` vb.).
- Gömülü betikte değişen fonksiyonlar yalnızca: `_guvenli_waitpid`, `_supervizor`,
  `main`. Yeni eklenenler: `_bildirim_al`, `_cocugu_topla`,
  `_zaman_asimi_isleyici`.
- **Değişmeyenler:** `_landlock_kur`, `_seccomp_kur`, `_karar_ve_yerine_koy`,
  `_yerel_mi`, `_io` ve tüm yapılar (Landlock/seccomp/ağ kapısı aynı).
- Test dosyasından **0 satır silindi**; 15 mevcut testin tamamı korundu, yalnızca
  ekleme yapıldı.
- Değişen dosyalar: `sunucu/guncelleme_islemi.py`, `tests/test_saglik_izolasyon.py`,
  bu rapor. Başka dosya yok.
