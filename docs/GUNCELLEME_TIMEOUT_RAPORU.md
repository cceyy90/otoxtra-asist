# Güncelleme timeout ve süreç ağacı temizliği

## 1. Kesin kök neden

Telegram `_betik_calistir()` doğrudan `subprocess.run(timeout=1500)` kullanıyordu.
Python timeout'ta doğrudan çocuğu öldürüp bekliyordu; çocuğun torunlarını sahiplenmiyordu.
Güncelleyici `_run()` komutları `start_new_session=True` ile ayrı oturum açıyordu.
Torun ayrıca `setsid()`/fork ile işlem grubundan da ayrılabiliyordu. `pass_fds`
üzerinden devralınan `.calisiyor.lock` FD'si, ana güncelleyici ölse bile açık kalıyordu.
Ana PID'nin reap edilmesi ne torunların bittiğinin ne de flock'un bırakıldığının kanıtıydı.
İç `_run()` timeout'unda kullanılan tek `killpg(SIGKILL)` de ayrı session torununu kapsamıyordu.

## 2. Uygulanan değişiklikler

- **sunucu/islem_agaci.py (yeni):** Linux/stdlib-only bağımsız bekçi kaynağı ve komut
  oluşturucu. Kaynak `python3 -c` ile aktarılır; checkout sırasında dosya değişmesi
  çalışan bekçiyi değiştirmez. Depodan yeni bir script import etmek zorunda değildir.
- **core/ops_bot.py:** dış `run(timeout=...)` yerine timeout'u bekçinin içinde uygular.
  Çıktı hâlâ dosyaya yazılır, shell=True yoktur, sabit bash komutu/argümanları korunur.
  Dış timeout sonucu ancak bekçi temizliği tamamlayıp 124 döndüğünde bildirilir.
- **sunucu/guncelleme_islemi.py, yalnız _run:** her komut için aynı bekçiyi kullanır.
  `pass_fds` korunur; 124 ancak temizlenmiş ağaçtan sonra TimeoutExpired'e çevrilir.
  Önceki günlük/kurtarma sözleşmesi aynıdır: timeout'ta günlük kalır, sonraki açılış
  veya güncelleme çağrısı ortak kilit altında kurtarır; yeni sürümü uygulamaya devam etmez.
- **tests/test_islem_agaci.py (yeni):** gerçek fork, setsid, SIGTERM/SIGKILL, PID,
  inode/flock ve gerçek güncelleme/snapshot/kurtarma entegrasyonu için 10 test.
- **tests/test_ops_bot.py:** güvenlik beklentisi yeni sabit bekçi argümanlarını da
  denetler; shell kapalı, doğrudan çocuk-kesen dış timeout yok, bash ve geri-al
  argümanları hâlâ sabit. Beklenti gevşetilmedi.
- **tests/test_guncelle.py, test_guncelle_geri_al_e2e.py:** geçici kurulum fixture'ına
  yeni stdlib modülü kopyalanır; aksi halde gerçek main yeni import'u bulamazdı.

Bu oturumun öncesinden kalan DNS ve sağlık-bağlamı değişiklikleri korunmuştur.
`surum_kurtarma.py`, izolasyon başlatıcısının supervisor/pidfd/SIGALRM kodu ve
systemd birimleri bu timeout yaması için değiştirilmemiştir. Haber/SQLite/yazım/
görsel/yayınlama kodu değiştirilmemiştir. Kod/venv snapshot'ı tam veri yedeği değildir.

## 3. Süreçlerin sahipliği ve temizleme sırası

1. Bekçi, komutu başlatmadan önce `PR_SET_CHILD_SUBREAPER`, `PR_SET_PDEATHSIG`,
   pidfd sinyal desteği ve kendi `/proc/.../children` erişimini doğrular.
   Eksikse **komut başlamadan** 125 ile reddeder.
2. Bekçi komutu fork/exec ile başlatır. Torunlar ayrı session açsa da soy ağacından
   çıkmaz; yetimleşenler en yakın canlı subreaper'a yeniden ebeveynlenir.
3. Süre dolunca veya SIGTERM/SIGINT/ebeveyn ölümü gelince iptal bayrağı konur.
   Sinyal işleyicisi cleanup içinde istisna fırlatmaz; tekrar iptal bütçeyi sıfırlamaz.
4. Yalnız kendi `/proc/PID/task/*/children` ağacını yürür. Tüm sistem süreçlerini
   ad/komut satırıyla eşleştirmez. Her hedef için pidfd açar, soy bağını doğrular,
   sonra pidfd üzerinden sinyaller. PID yeniden kullanımında yabancı PID'yi öldürmez.
5. Önce SIGTERM; varsayılan **3 saniye** grace; ardından kalanlara SIGKILL.
   Tarama ve reap tekrarlanır: ebeveynin ölmesiyle sonradan sahiplenilen torunlar da
   temizlenir. `waitpid(-1,WNOHANG)` **ECHILD** vermeden 124 dönülmez.
6. Normal komut bittikten sonra daemon/torun kaldıysa da temizlenir ve başarı gibi
   gösterilmez (125). Normal, artık bırakmayan komutun çıkış kodu korunur.
7. Ops ebeveyni ölürse bekçi PDEATHSIG ile iptale geçer. Başlangıçtaki parent-death
   yarışında PID değişimi ayrıca kontrol edilir. İç bekçi ölürse dış bekçi onun
   yetimlerini sahiplenir. Böylece güncelleyici SIGTERM ile ölmüş olsa da dış katman
   gerideki paket/test yazarları bitmeden sonuç vermez.

Bu, aynı Linux kullanıcısı/yetkileri altında çalışan güvenilir güncelleme komutları
ve kernelin sonlandırabildiği süreçler için süreç yaşam döngüsü güvencesidir;
yeni bir düşmanca-kod güvenlik sandbox'ı değildir.

## 4. Kilit kanıtı

Bekçi lock dosyasını açmaz, silmez, truncate etmez, yeniden oluşturmaz veya unlink
etmez. Güncelleyicinin mevcut FD devri korunur. Bekçi ve sahip olduğu bütün canlı
alt süreçler sonlanınca onların açık dosya tanıtıcıları çekirdek tarafından kapanır.
Bekçinin ECHILD sonrası çıkması ve çağıranın onu wait etmesi bu sıralamayı sağlar.

Kontrollü dış ops timeout deneyinin somut çıktısı:

```json
{
  "result": [124, "SONUC: ZAMAN_ASIMI"],
  "pids": {"parent": 61169, "grandchild": 61170},
  "inode_before": 544121,
  "proc_exists_after": {"parent": false, "grandchild": false},
  "inode_after": 544121,
  "exclusive_lock_after": "acquired"
}
```

Bu PID/inode değerleri yalnız geçici sandbox deneyine aittir. `/proc` kayıtlarının
kaybolması zombie'lerin de toplandığını gösterir; aynı inode üzerinde nonblocking
exclusive flock alımı kilidin serbest kaldığını ayrıca doğrular. SIGTERM'i yok sayan
setsid torunu bu deneye dahildir. Başka bir ilgisiz test sürecinin hayatta kaldığı
ayrıca sınanmıştır.

Üretimde kurtarma öncesi ayrı bir 'kilit boş mu' sorgusu yapıp bırakmak yarış yaratır.
Mevcut kurtarma ortak kilidi **gerçekten alıp işlemin tamamında tutar**. Başka meşru
bir işlem o anda kilidi almışsa onun sahipliği bozulmaz; dosya silinerek aşılmaz.

## 5. Kurtarma sırasının kanıtı

`test_real_update_cancel_then_serial_recovery`:

- Gerçek geçici Git origin/repo ve venv hazırlanır; fake `.env`, data ve queue yazılır.
- Yeni hedef yayımlanır, gerçek doğrulanmış snapshot/günlük oluşturulur, kod değişir.
- Paket hook'u venv'deki yerel bağımlılığı 'new' yapar. `_run` ile başlatılan çocuk
  ve setsid torunu güncelleyicinin **gerçek ortak lock FD'sini** devralır.
- Dış bekçiye iptal gönderilir; 124 sonrasında iki süreç `/proc`ta yoktur; lock'un
  inode'u aynı kalmış ve exclusive lock alınabilmiştir. İşlem günlüğü hâlâ vardır.
- Sonraki `uygula()` pending günlüğü görür ve yeni güncelleme yerine kurtarır.
  Kurtarma kodu geri yükledikten sonra kontrollü bir hook'ta bekletilir.
- Bu sırada eşzamanlı ikinci `uygula()` `BOT_CALISIYOR,75` döndürür; günlük silinmemiştir.
- Hook serbest bırakılır; kurtarma tamamlanınca `YARIDA_KALDI` sonucu alınır;
  günlük yoktur; HEAD eski commit, bağımlılık 'old', fake kullanıcı verileri aynıdır.

Mevcut rollback/SIGKILL ve bozuk snapshot testleri dış tam pakette zorunlu kalmıştır.
Bu yeni test yalnız production sağlık sürecinin *içinde* atlanır; diğer yeni süreç
ve kilit testleri gerçek kısıtlı sağlık sürecinde de çalıştırılmıştır.

## 6. Test sonuçları

Aynı `/tmp/otx-audit-venv` ortamı kullanıldı; bağımlılıklar değiştirilmedi, pip check temiz.
Önceki bağımlılıklı baz çizgi: **577 test, OK (4 skip)**.

| Koşu | Sonuç |
|---|---|
| Baz çizgi (önceki denetim, aynı bağımlılıklar) | 577 test, OK (4 skip) |
| Son dış tam paket: `python -m unittest discover -s tests -p 'test_*.py' -v` | **587 test, 627.618 sn, OK (4 skip)** |
| Yeni süreç testleri + ops birim testleri | 35 test, 24.215 sn, OK |
| Yeni süreç testleri ardışık tekrar 1 | 10 test, 29.222 sn, OK |
| Yeni süreç testleri ardışık tekrar 2 | 10 test, 29.734 sn, OK |
| Yeni süreç testleri ardışık tekrar 3 | 10 test, 29.251 sn, OK |
| Gerçek Landlock/seccomp, tam sağlık bağlamı | **580 test, 444.674 sn, OK (24 skip)** |
| Son test-harness hazır olma/cleanup düzenlemesiyle kısıtlı mod odak koşusu | 35 test, 12.960 sn, OK (1 skip) |
| pip check, py_compile, git diff --check | Başarılı |

Tam dış koşuda 577 mevcut teste 10 yeni test eklendi; önceki 4 ortam skip'i aynı
kaldı, failure/error yok. Bunlar root gerektiren iki sahiplik ve bu checkout'ta
293cb6f nesnesi bulunmayan iki tarihsel yedek uyumluluk testidir.
Tam koşunun içinde ayrıca 11 güncelleme, 6 Telegram->gerçek güncelleme E2E,
8 aday entegrasyon, 38 kurtarma, 25 ops ve 27 izolasyon testi çalıştı.
Yeni 10 testin tamamı dış koşuda çalıştı.

Kısıtlı koşudaki 24 skip = önceki 23 + yeni gerçek güncelleme/kurtarma entegrasyonu.
GercekSurecTestleri'nin 8 testi iç içe seccomp kurulamadığından class-level tek skip
olarak sayılır; bu nedenle iç toplam 580, dış toplam 587'dir. Bu 8 test dış tam
koşuda geçti. Kısıtlı tam koşudan sonra yalnız test-harness'in hazır olma süresi ve
hata-temizliği değişti; son haliyle 35 testlik odak paket kısıtlı modda tekrar geçti.
Üretim kaynakları iki koşuda aynıdır.

Eski doğrudan `subprocess.run(timeout=0.5)` deseni aynı fork/setsid fixture'ında
ayrıca yeniden üretildi: `OLD_PATTERN_GRANDCHILD_ALIVE True`, `OLD_LOCK_STILL_HELD`.
Bu deneyin DIŞINDA ayrı bir güvenlik bekçisi çalıştırıldı; eski desenin bıraktığı
torunu deney bitince temizledi (125); sandbox'ta bilerek orphan bırakılmadı.

İlk geliştirme koşusunda güvenlik testi doğrudan bash yerine artık bekçi çağrıldığından
argüman düzeni için başarısız oldu; test yeni sarmalayıcıyı da doğrulayacak şekilde
güçlendirildi. Yoğun paralel test yükünde yeni fixture'ın 10 saniyelik hazır olma
beklemesi bir kez doldu; gerçek güncelleme fixture'ına 60 saniyelik hazır olma
bütçesi ve hata halinde terminate+wait temizliği eklendi. Üretim timeout'u veya
process/lock beklentileri gevşetilmedi. Ardından tekrarlı koşular yeşil geçti.
Kaynak geliştirilirken başlatılan ön tam koşular kesildi; bunlar bitmiş test kanıtı
olarak sayılmamıştır.

## 7. Kalan sınırlar

- Bekçinin kendisine doğrudan SIGKILL verilirse kendi cleanup kodunu çalıştıramaz.
  Normal ops ebeveyninin SIGKILL ile ölmesi test edilmiştir; bekçi bu durumda
  hayatta kalarak temizler. İç bekçinin ölümü dış subreaper tarafından kapsanır.
  Tüm dış bekçinin zorla öldürülmesi için tam kernel containment/cgroup gerekir;
  bu dar yama systemd/cgroup mimarisini değiştirmemiştir.
- Kernelde kesilemeyen D-state süreç SIGKILL'e rağmen bitmiyorsa bekçi sahte başarı
  dönmez, kurtarmayı başlatacak temizlendi sonucu üretmez. Böyle bir kernel/disk
  arızasında sonlu sürede güvenli işlem tamamlanmasını kullanıcı-uzayı garanti edemez.
- pidfd/subreaper ve /proc gerektirir. Desteklenmeyen platformda güncelleme komutu
  başlamadan fail-closed olur; kurulumun kernel destek koşulu devam eder.
- Doğrudan elle çağrılan standalone kurtarıcının iç Git/pip çağrılarına bu yamada
  yeni timeout eklenmedi. Telegram yolu bütün işlem için dış bekçi altındadır;
  standalone startup kurtarmasının systemd üst zaman sınırı/deployment doğrulaması
  ayrı operasyon koşuludur. Kurtarıcı hash sözleşmesi değiştirilmemiştir.
- Gerçek VPS/systemd reboot veya canlı Telegram testi yapılmadı. AF_UNIX/DNS
  kapsamı yeniden genişletilmedi. Daha önce belgelenen güven sınırı aynıdır.

## 8. Geçiş kararı

**Kanıtlanan dış timeout/torunda kilit kalması engeli için KABUL.** Yerel test
kriterleri sağlandı; yama inceleme ve kontrollü devreye almaya adaydır. Bu, gerçek
VPS/kernel/unit/Telegram doğrulamasının yapıldığı anlamına gelmez. Önceki denetimdeki
bu engel için NO-GO gerekçesi giderildi; belgelenen diğer operasyon önkoşulları
(helper hash'i, sahiplik, güncel tam veri yedeği ve servis doğrulaması) devam eder.

Yeni kodu
çalıştırmayan eski ops süreci bu korumayı geriye dönük kazanmaz: ilk devreye alma
kontrollü olmalı ve yeni ops sürecinin başladığı doğrulanmalıdır. Bu çalışma VPS'ye
bağlanma, otomatik dağıtım veya üretim yayın izni değildir.

Commit oluşturulmadı; push, PR, merge yapılmadı. Başlangıçtaki çalışma ağacı
korundu; yeni değişiklikler incelemeye sunulur.

Not: Tam koşu sırasında bazı mevcut kurtarma/yedek testlerinde kapatılmamış dosya
handle'ları için ResourceWarning logları görüldü; test failure/error oluşmadı.
Bunları gizlemek için warning filtresi eklenmedi veya ilgisiz test refactor'u yapılmadı.

## Bağımsız inceleme sonrası: iç bekçi kaybı düzeltmesi

Önceki bölümdeki kabul, bağımsız incelemede bir kusurla sınırlandırıldı: iç bekçi
beklenmedik öldüğünde `_run()` sıradan komut hatası döndürebiliyor, dış bekçi ana
güncelleyicinin bitmesini beklerken güncelleyici inline rollback yapabiliyordu.
Bu takip yaması yalnız bu somut kusuru ele alır; bekçi mimarisi yeniden yazılmadı.

### Kök neden ve dar düzeltme

`communicate()` sonunda bekçi PID'sinin bitmesi, komut ağacının toplandığını
kanıtlamıyordu. Özellikle komut stdout/stderr'i kapatıp iç bekçiyi SIGKILL ile
öldürünce `_run()` -9 ile dönebiliyordu; yaşayan çocuk/torun ortak lock FD'sini
koruyabiliyordu. Sıradan komut hatası yolundaki `k.kurtar()` bununla yarışıyordu.

Bu takipte değiştirilen üretim dosyaları yalnız:

- `sunucu/islem_agaci.py`: isteğe bağlı ayrı tamamlanma pipe'ı. Yazıcı FD komutun
  exec'inde kapanır; stdout/stderr'den bağımsızdır. Bekçi ancak reap döngüsü
  **ECHILD** gördükten sonra tek baytlık makbuzu yazar. Mevcut TERM/grace/KILL,
  subreaper, pidfd ve parent-death sırası değiştirilmedi.
- `sunucu/guncelleme_islemi.py`: `_run()` bu kanalı kurar, parent yazıcısını kapatır,
  bekçiyi wait eder, makbuzu nonblocking okur. Makbuz yoksa veya bekçi sinyalle
  sonlanmışsa `BekciKaybi` yükseltir; sıradan CompletedProcess döndürmez.
  `uygula()` bunu inline rollback'ten önce yakalar, `YARIDA_KALDI,2` ile durur;
  henüz mutation başlamamış erken aşamalarda da ayrı dış handler aynı davranışı
  sağlar. Günlük varsa korunur, bozuk sürüm diye işaretlenmez, k.kurtar çağrılmaz.

Ek test değişikliği `tests/test_islem_agaci.py` içindedir. Mevcut gerçek
iptal/kurtarma senaryosu ortak yardımcıya taşındı; normal iptal testi ayrı test
olarak aynı beklentileri koruyor. İki yeni test eklendi:

1. `test_inner_guard_death_defers_recovery_until_outer_cleanup`
2. `test_unverified_zero_exit_is_not_success`

İkinci test makbuz vermeden 0 ile sonlanan sahte bekçinin bile başarı sayılamadığını
sınar. Yalnız negatif çıkış kodunu kontrol etmekle yetinilmemiştir.
Telegram entegrasyonu, bağımsız kurtarıcı, supervisor/SIGALRM, servis birimleri,
DNS/AF_UNIX, haber/yayın mantığı bu takip yaması için değiştirilmedi.

### Zorunlu regresyonun somut kanıtları

Gerçek geçici Git, venv, snapshot, işlem günlüğü ve lock ile:

- Paket komutu ortak flock FD'sini devralıyor; stdout/stderr'i kapatıyor.
- Torun ayrı session'a geçip SIGTERM'i yok sayıyor; komut iç bekçiyi SIGKILL ile
  öldürüyor ve kendisi de yaşamaya devam ediyor.
- `_run()`'dan normal dönüş işareti yazılmıyor; inline `kod_geri_yuklendi` hook'u
  çalışmıyor. Güncelleyici `YARIDA_KALDI,2` döndüğü anda test kanıt dosyasında
  çocuk ve torun hâlâ hayatta: bu, temizliği yanlışlıkla varsaymadığını gösteriyor.
- Güncelleyici durduktan sonra dış subreaper kalanları TERM/KILL ile temizliyor;
  dış sonuç 125 (artık süreç temizlendi). Her iki PID de `/proc`tan kayboluyor.
- Lock inode'u kaydedilen inode ile aynı; nonblocking exclusive flock alınabiliyor.
  Lock dosyası silinmedi, yenilenmedi veya truncate edilmedi.
- Günlük hâlâ var ve `asama=paket`. Sonraki `uygula()` güncelleme yerine kurtarıyor.
- Kurtarma kontrollü hook'ta beklerken ikinci güncelleme `BOT_CALISIYOR,75` dönüyor.
- Kurtarma tamamlanınca günlük siliniyor; eski commit, eski bağımlılık ve sahte
  `.env/data/queue` içerikleri doğrulanıyor.

Geçici kopyada yalnız `_run()`'ın eski davranışı geri getirildiğinde aynı test
**1 test / 1 failure** verdi: beklenen `YARIDA_KALDI` yerine `PAKET_HATASI` ile
inline rollback yoluna girildi. Bu deney de dış güvenlik bekçisi altında yapıldı;
yaşayan süreç bilerek geride bırakılmadı. Çalışma ağacı bu deney için değiştirilmedi.

### Son doğrulama

Aynı `/tmp/otx-audit-venv` kullanıldı; bağımlılıklar değiştirilmedi.

| Koşu | Sonuç |
|---|---|
| Önceki ilk baz çizgi | 577 test, OK (4 skip) |
| Önceki süreç bekçisi baz çizgisi | 587 test, 627.618 sn, OK (4 skip) |
| Son tam discovery, mevcut 587 + 2 yeni test | **589 test, 653.132 sn, OK (4 skip)** |
| Süreç temizliği + kurtarma + Telegram E2E + aday entegrasyon | **64 test, 533.714 sn, OK** |
| Yeni kritik regresyon tekrar 1 | 1 test, 15.239 sn, OK |
| Yeni kritik regresyon tekrar 2 | 1 test, 16.681 sn, OK |
| Yeni kritik regresyon tekrar 3 | 1 test, 15.951 sn, OK |
| Gerçek kısıtlı Landlock/seccomp altında süreç + ops odak paketi | 37 test, 13.418 sn, OK (2 skip) |
| Eski `_run()` geçici kopyasında aynı regresyon | 1 test, 16.975 sn, FAILED (1 failure), beklenen |
| pip check, py_compile, git diff --check | Başarılı |

Normal timeout, iptal, başarı, rollback ve mevcut süreç testleri korunmuştur.
Dış tam pakette önceki 4 skip değişmedi; yeni iki test dış koşuda çalıştı.
Kısıtlı odak koşusunda yalnız iki gerçek güncelleme/kurtarma entegrasyonu, mevcut
sağlık bağlamı ayrımı gereği atlandı; diğer 35 test gerçek çekirdek kapıları altında geçti.

Ayrı bir başarılı regresyon koşusundan alınan somut kanıt (yalnız geçici test PID/inode'ları):

```text
updater sonucu: YARIDA_KALDI,2
updater dururken çocuk/torun hayatta: true,true
_run sıradan dönüş işareti: false
inline rollback işareti: false
çocuk/torun PID: 89457 / 89458
son temizlikte /proc kayıtları: false / false
lock inode önce / kurtarma sonrası: 547240 / 547240
kurtarma sonrası exclusive flock: acquired
kurtarma sonrası bekleyen günlük: false
```

Bu koşuda kurtarma devam ederken ikinci güncellemenin BOT_CALISIYOR,75 döndüğü,
eski HEAD/bağımlılık ve sahte kalıcı verinin korunduğu da test assertion'larıyla doğrulandı.
Geliştirme sırasında test fixture'ı güçlendirilmeden başlatılmış ön koşular durduruldu;
bunlar tamamlanmış test sonucu olarak sayılmadı. Tablodaki son tam ve odak koşular
aynı son kaynakla tamamlandı.

**Sonuç:** Bağımsız incelemede bulunan iç bekçi kaybı/erken inline rollback kusuru
bu dar yama ve regresyon kanıtlarıyla giderildi. Önceki 587 test korunarak iki yeni
test eklendi. Değişiklik, kullanıcı incelemesine hazırdır; gerçek VPS/Telegram/systemd
üretim doğrulaması yapılmış sayılmaz.

### Güvenli devir sınırı

Bu yama temizlik kanıtlanamadığında kurtarmayı aynı güncelleyicide başlatmaz.
Telegram yolunda mevcut dış bekçi, ana güncelleyici çıkınca yetim komutları toplar;
ops çağrısı dönmeden temizlik tamamlanır. Bekleyen günlük nedeniyle ops yeniden
başlatılır ve mevcut açılış kurtarıcısı ortak kilidi alarak kurtarır. Ayrı bir
'kilit boş mu' kontrolünü kurtarmadan önce bırakıp TOCTOU yarışı oluşturulmadı.

Dış bekçi olmadan elle kullanılan güncelleyicide de inline rollback yapılmaz;
ancak orphan temizliğini otomatik yapacak dış bekçi yoktur. Mevcut flock, sonraki
kurtarmanın canlı yazara paralel ilerlemesini engeller; böyle bir kullanımda
manuel süreç incelemesi gerekebilir. Bu, doğrulanmamış temizliği başarı sayma
veya lock dosyasını silerek kurtarmayı zorlama izni değildir.
Dış bekçinin de zorla SIGKILL ile öldürülmesi ve kernel D-state sınırları önceki
gibi geçerlidir; bunlar için yeni mimari veya araştırma eklenmedi.

Commit/push/PR/merge/VPS işlemi yapılmadı. Kod/venv snapshot'ı ile tam veri yedeği
ayrımı korunmuştur. Değişiklikler inceleme için çalışma ağacında bırakılmıştır.

## Bağımsız kurtarma yarışı: dış bekçinin flock bariyeri

Bu ek yalnız süreç temizliği ile bağımsız kurtarmanın sıralanmasını düzeltir.
Önceki FD mirası tek başına yeterli değildi: FD taşımayan canlı torun varken
updater'ın son FD'sini kapatması bağımsız kurtarmayı erken başlatabiliyordu.

Bu adımın kod/test dosyaları:
- `sunucu/islem_agaci.py`: isteğe bağlı `kilit_yolu`; fork öncesi ortak lock
  inode'unda exclusive flock, dış bekçide ECHILD sonrasına kadar açık FD.
- `sunucu/guncelleme_islemi.py`: ortamdan gelen FD'nin numara ve inode/device
  doğrulaması; aynı open-file-description üzerinden kilidi devralma/dup.
- `core/ops_bot.py`: gerçek dış komutta ortak lock yolu; busy 75 sonucu.
- `tests/test_ops_bot.py`: yeni bariyer argümanları için kesin argv beklentileri.
- `tests/test_islem_agaci.py`: FD'siz torunla gerçek açılış kurtarma regresyonu.

`surum_kurtarma.py` değiştirilmedi: mevcut blocking flock artık dış bekçinin
bariyerini de bekler. Lock dosyası silinmez/değiştirilmez. Updater kendisindeki
FD'yi kapatsa da dış bekçinin aynı OFD referansı yaşamaya devam eder.

Somut test:
`IslemAgaciTestleri.test_lockless_grandchild_blocks_startup_recovery_until_echild`.
Test parent/setsid torun FD tablolarında lock inode'ının olmadığını doğrular,
iç bekçiyi SIGKILL ile öldürür, updater'ın `YARIDA_KALDI,2` ile kendi FD'sini
kapattığını görür. Dış cleanup test kapısında beklerken gerçek startup main
flock girişindedir; kurtarma gövdesi çalışmamıştır, torun canlıdır, bağımsız
update 75 döner. Kapı açılınca ECHILD işaretinden sonra kurtarma başlar; PID'ler
yoktur, gerçek rollback tamamlanır, journal kalkar ve inode/veri korunur.
Test kapısı yalnız testte kaynak metne eklenir; üretimde böyle bir kapı yoktur.
Geçici kopyada yalnız dış `kilit_yolu` kaldırılarak negatif kontrol yapıldı:
`recovery-entered` ECHILD öncesi oluştuğu için test beklendiği gibi FAIL verdi
(1 test, 14.519s, exit 1). Çalışma ağacındaki bariyer kaldırılmadı.

Yeni bariyerle doğrulamalar (önceki koşulardan ayrı):
- Süreç + ops: 38 test / 46.215s, OK.
- Kritik yeni regresyon üç tekrar: 14.488s / 16.328s / 14.595s, hepsi OK.
- Süreç + kurtarma + rollback E2E + aday: 65 test / 539.197s, OK, exit 0.
- Tam paket: 590 test / 659.897s, OK (skipped=4), exit 0.
- İzolasyon başlatıcısı altında süreç + ops: 38 test / 13.458s,
  OK (skipped=3); dış entegrasyon testleri bu iç sağlık koşusunda atlanır.
- `pip check`, değişen beş Python dosyasının `py_compile` kontrolü ve
  `git diff --check`: başarılı.

Sınır: dış bekçinin kendisi SIGKILL ile yok edilirse veya bekçi beklenmedik
şekilde çökerse FD kapanabilir; bu çözüm o durumda ECHILD güvencesi vermez.
Güvence, dış bekçinin mevcut normal yaşam döngüsü/timeout/iptal ve ops ölümü
cleanup yolları içindir; iç bekçi SIGKILL durumu yeni testle kapsanır.
Commit/push/PR/merge/VPS/servis/deploy işlemi yapılmadı.
