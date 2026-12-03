# Güncelleme denetimi ve geçiş kararı

## 1. Mevcut gerçek durum: KISMEN ÇALIŞIR

Bu çalışma VPS'ye bağlanmadan, geçici Git depoları/venv'ler ve sahte verilerle yapıldı.
Yerel HEAD `c7256df`; önceki konuşmada `05ef424` adıyla belirtilen DNS değişikliği
çalışma ağacında mevcut, ancak bu checkout'ta o Git nesnesi bulunmuyor. Bu rapor
olmayan bir commit'in yeniden üretildiğini iddia etmez.

Kod: `sunucu/guncelleme_islemi.py`, `surum_kurtarma.py`, `core/ops_bot.py`,
`calistir.sh`, `guncelle.sh`, `kur.sh`, yedek/geri yükleme betikleri ve bütün systemd birimleri.

### On sorunun cevabı

1. `/guncelle`: Yerel bare origin -> Telegram komut işleyicisi -> bash -> gerçek
   güncelleme -> sağlık -> rollback zinciri desteklenen dış ortamda geçiyor.
   Gerçek Telegram, systemd ve VPS uçtan uca kanıtlanmış değil. Kısıtlı modun içinde
   tekrar güncelleme testi çalıştırılması yeniden izolasyon kuramadığından başarısız.
2. Ön yedek: doğrulanan Git bundle + venv arşivi, SHA256 manifesti, atomik yayınlama,
   arşivi açıp pip check yapma var. Bu **veri yedeği değil**, kod/ortam snapshot'ıdır.
   `.env/data/queue` yerinde kalır. Tam şifreli veri yedeği ayrı yedek.sh işidir;
   her güncelleme öncesi otomatik çalıştırılmıyor.
3. Kod/dependency: ff-only, temiz izlenen ağaç, korunan veri yolları, untracked çakışma
   kontrolü var. requirements değişince mevcut venv'e pip install uygulanıyor;
   hata halinde arşivden geri dönülüyor. Paketler sürüm/hash kilitli değil.
   pip kurulumu sağlık izolasyonunun DIŞINDA ve servis kullanıcısıyla çalışıyor.
4. Başarı: sağlık sonrası HEAD hedef doğrulaması, onceki.json ve günlük silme/fsync var.
   Ops kod 0 ile çıkıp Restart=always ile yeni sürümde başlıyor. Canlı servis sağlığı
   ve Telegram'a yeniden bağlanma, onaylanan işlemin SONRASINDA; buna otomatik rollback yok.
5. Başarısız sağlık: kod ve venv kurtarılır; başarısız hedef kaydıyla tekrar engellenir.
   Kurtarma başarısızsa günlük korunur; servis açılışı fail-closed olur.
6. Kesinti: atomik kalıcı günlük; bağımsız kurulu açılış kurtarıcısı; idempotent
   geri yükleme. SIGKILL ve kurtarmayı yeniden kesme testleri var/geçiyor.
7. Kilit: ortak flock nonblocking güncelleme/runner/yedek için; dosyanın varlığı tek
   başına kilit değil. FD çocuklara miras kalıyor. Ops'un dış zaman aşımı yalnız
   ana güncelleyiciyi öldürdüğünde torun kilidi tutabilir (aşağıdaki gerçek deney).
   Kurtarma CLI flock'u blocking, Git/pip alt çağrıları timeout'suz: sınırsız bekleme
   iddiası reddedilemez. systemd üst sınırı servisleri sınırlasa da manuel çalıştırma sınırsız.
8. Servisler: güncelleme timer'ları durdurmuyor; ortak kilit runner/yedeği dışlıyor.
   Ops aynı anda komut beklemiyor; başarı/geri dönüşte kontrollü çıkıyor.
   Yeni unit dosyaları otomatik kurulmaz/daemon-reload edilmez; kur.sh yönetici işidir.
9. Kalıcı veri: reset hedefinde `.env/data/queue/logs/backups` izlenmesi reddedilir;
   snapshot bu veriyi eski haline döndürmez. Testler sahte içerik/özetleri koruyor.
   Yeni kodun gelecekte yapacağı şema migrasyonunu kod rollback'i tersine çeviremez.
   config/ Git ile sürümlüdür: oradaki kullanıcı değişikliği güncellemeyi durdurur.
10. Reboot: ExecStartPre bağımsız kurtarıcıyı ortak kilitle çalıştırır; bozuk snapshot,
   şüpheli index.lock veya uyuşmayan HEAD'de hizmeti açmaz. Bu güvenli duruş, otomatik
   kullanılabilirlik garantisi değildir. Gerçek güç kesilmesi/reboot test edilmedi.

## 2. Kesin engeller / yeniden üretilenler

- **Kısıtlı sağlık içinde recursive entegrasyon**: değişmemiş Landlock+seccomp altında
  test_guncelle_geri_al_e2e.test_1 ve AdayEntegrasyon'un gerçek sağlık testi:
  2 test / 2 failure; ikinci sonuç `IZOLASYON_YOK,2`. Dış ortamda ikisi de geçiyor.
  Bu production güncelleme başarısızlığı değil; production içine CI güncelleme
  entegrasyonunu tekrar sokmanın ortam uyuşmazlığı. Test silmek yerine bağlam ayırımı gerekir.
- **Ops dış timeout**: _betik_calistir süresi 1 saniyeye indirilmiş geçici betikte
  setsid sleep torunu ortak flock FD'sini devraldı. Sonuç `(124, SONUC: ZAMAN_ASIMI)`;
  dönüşten sonra ayrı flock denemesi reddedildi. Deney sonunda torun öldürülüp temizlendi.
  Gerçek _run da yeni session açıyor; kendi timeout'u grubu öldürüyor, ama dış katman
  ana güncelleyiciyi öldürürse bu cleanup'a ulaşması garanti değil. 1500 sn toplam ops
  bütçesi, birden çok 900 sn alt aşama ve timeout'suz snapshot/kurtarmadan kısa kalabilir.
- Kurulu bağımsız kurtarıcı hash'i ve yeni hedefte helper değişimi otomatik güncellemeyi
  bilinçli durdurur. Sadece Git kodunu elle taşımak helper/unit kurulumunu kanıtlamaz.

## 3. Test kararı

Bağımlılıksız önceki koşu: 305 test, 2 failure/31 error/4 skip. Bu sayıyı üretim
kodu bozuk diye okumak yanlış. Ayrı venv'e requirements.txt kuruldu; pip check temiz;
aynı çalışma ağacında tam discovery: **577 test, 578.813 sn, OK (skipped=4)**.
Eksik bağımlılıklar modül import'unu engellediğinden önceki discovery daha az test sayıyordu.
Önceki 33 hata satırını bu koşuda birebir yeniden eşlemedik; bağımlılıklı koşuda hata yok.

A/B/C/D birbirini dışlayan modül isimleri değil, testin rolü ve yürütme bağlamıdır:

- **A zorunlu:** test_calistir_guncelleme, test_guncelle, test_guncelle_geri_al_e2e,
  test_guncelleme_aday, test_surum_kurtarma, test_ops_bot, test_runner, test_runner_main,
  test_sunucu_betikleri, test_vps_operasyon, test_vps_yol_guvenlik,
  test_yedek_geri_yukleme, test_kontrol; tüm veri/kuyruk/yayın durum regresyonları.
- **A ürün uyumluluğu:** test_fetch_resilience, test_final_verification,
  test_image_search, test_kayit_yok, test_news_cache, test_olcum,
  test_orchestrator_flow, test_platform_retry_kaydi, test_posted_news_state,
  test_publication_filter, test_publisher_calls, test_safety_net,
  test_telegram_operational_only, test_telegram_priority,
  test_telegram_token_redaction, test_telegram_tuketim, test_writer_tone.
  Bunlar güncellemeyi değiştirmenin haber/yayınlama uyumluluğunu bozmadığını sınar;
  gerçek API'lere yayın yapıldığının kanıtı değildir.
- **A/D izolasyon:** test_saglik_izolasyon içindeki gizli veri, dış ağ, DNS,
  fail-closed, loopback ve supervisor/SIGALRM regresyonları korunur.
  DNS testi eski kodda başarısız olabilen gerçek güvenlik testidir.
- **B ortam:** önceki import/dependency hataları requirements venv'inde kayboldu.
  Normal koşudaki iki sahiplik testi root olmadığı için atlandı. İki tarihsel v1
  uyumluluk testi 293cb6f nesnesi checkout'ta bulunmadığı için atlandı.
  Depodaki şifreli fixture ile geri yükleme testleri ayrıca çalışıyor; tarihsel
  skip'ler v1'in tamamen kanıtlandığı anlamına gelmez.
- **C yalnız CI/dış ortam:** tam güncelleme/geri-al E2E'leri ve gerçek sağlık içinde
  yeniden sağlık kuran aday test. Bunlar gereksiz DEĞİL; üretim sağlık kontrolünün
  *içinde* zorunlu olmaları gereksiz. Dış tam pakette zorunlu kalmalı. Sağlık
  bağlamında açık gerekçeyle skip; veri kaybı/kurtarma testleri silinmez.
- **D açık kalan:** AF_UNIX aracı erişimi kontrollü deneyle doğrulandı; repoda bunu
  kapandığı iddiasıyla doğrulayan test yok. Mevcut DNS testlerinin yeşilliği AF_UNIX'i
  güvenli yapmaz. Gerçek veri kaybı/rollback/takılma testi hiçbir sınıftan silinmez.

## 4. Güvenlik sınırı

Minimum: yetkili Telegram sohbeti, sabit komutlar, temiz/ff-only Git, doğrulanmış
snapshot, kalıcı veriye dokunmama, tek writer kilidi, testlere üretim secret'ı
vermeme, sağlık izolasyonu kurulamazsa fail-closed, zaman sınırlı süreç ağacı.

DNS/53 yaması yerinde tutulmalı; AF_UNIX bulgusu gizlenmemeli. Mevcut Landlock/seccomp
kısıtlı modu **kötücül depoya karşı tam güvenlik sınırı değildir**. Yerel aracıya
ulaşabilir; /run izin listesi ve AF_UNIX kabulü mevcut. Gerçek nss-resolve zinciri
bu ortamda yoktu; kontrollü Unix aracıyla çözümleme yapılabildiği daha önce doğrulandı.
Bu açığı kapatmak güncelleyicinin işlevsel çalışmasının teknik önkoşulu değildir.
Yalnızca gözden geçirilmiş güvenilir main ve bağımlılıklarla, sınırlı izolasyon
olarak kabul edilebilir; düşmanca kod çalıştırma güvencesi verilemez. Kullanıcı bu
sınırı kabul etmeden 'tam ağ izolasyonu sağlandı' denmemeli. Yeni izolasyon araştırması
ve mimari dönüşümü bu denetimin hedefi değildir.

## 5. VPS öncesi zorunlu

1. Recursive sağlık testlerini dış entegrasyon bağlamına ayırıp iki izolasyon modunda kanıtlamak.
2. Ops dış timeout/iptal ile güncelleyicinin alt süreç grupları için tek, kontrollü
   sonlandırma sözleşmesi kurmak; snapshot/kurtarma beklemelerini de sınırlandırmak.
   KillMode=process'ı körlemesine değiştirmek veya kilit dosyasını silmek çözüm değildir.
3. Kurulu helper hash, unit içerikleri, otoxtra sahipliği, yazma izinleri,
   venv pip check, Git kimliği/erişimi ve kernel yeteneklerini yönetici doğrulamalı.
   Bu çalışma VPS'nin bunları sağladığı iddiasında bulunmaz.
4. Güncel şifreli veri yedeği ve boş hedefe geri açma deneyi; disk kapasitesi:
   snapshot + canlı venv + doğrulama açılımı + sağlık kopyası + kurtarma staging.
5. Haber/veri şeması değişikliği yok varsayımı ve sınırlı AF_UNIX güven sınırı belgelenmeli.

## 6. Sonraya bırakılabilir

Tam düşmanca-kod ağ sandbox'ı; yeni haber toplama mimarisi; hash'li bağımlılık kilidi
(önce desteklenen sürümleri CI'da sabitlemek yararlı); snapshot retention/kota;
OnFailure bildiriminin kurtarma hatasında aynı ExecStartPre yüzünden gönderilememesi;
geri_yukle.sh içindeki calistir.sh otomatik Git günceller diyen eski yardım metni.
Şifreli yedek biçimi CBC kullanır, authenticated encryption değildir; bu çalışmada
uyumluluk gerekçesiyle biçim değiştirilmiyor. Güvenilmeyen yedek kabul edilmemeli.

## 7. En küçük değişiklik listesi (uygulama öncesi plan)

- Sağlık yürütücüsüne yalnız bağlamı belirten env işareti; recursive integration
  testlerini yalnız bu bağlamda skip et. Ürün kodu, rollback, supervisor ve veri
  güvenliği testlerini silme. Tam dış discovery değişmeden çalışsın.
- Sonraki ayrı dar yama: iptal/timeout protokolü ve alt süreç temizliği regresyonu;
  kurtarıcı değişirse hash engeli nedeniyle yönetici kurulum gereksinimini koru.
- Hataları gizlemek için unittest hatalarını yutma, DNS beklentisini kaldırma veya
  Landlock/seccomp gerekliliğini gevşetme.

## 8. Test planı

Bağımlılıklı dış tam paket; gerçek güncelleme/geri-al E2E + SIGKILL matrisleri;
production sağlık bağlamında tüm uygun testler (özellikle kısıtlı mod);
namespace sağlık; eski-yeni Python/venv modül sürümü ve veri hash karşılaştırması;
aktif runner/yedek/güncelleme yarışları; dış timeout sırasında kilidin ve torun
süreçlerin sınırlı sürede kapanması; kurtarma sırasında tekrar kesinti;
bozuk snapshot ve disk doluluğunda fail-closed; gerçek systemd'li geçici VM'de
NoNewPrivileges/PrivateTmp/KillMode/ExecStartPre ve reboot senaryosu.
Son VM testi VPS değildir; sahte anahtarlarla ve yayın yapmadan çalıştırılmalı.

## 9. Tamamlanma kanıtı / karar

Yerel yeşil testler gerçek servis/reboot kanıtı değildir. İki health modu, failure
rollback, SIGKILL/reboot recovery, kilitlerin sonlu temizliği, venv sürüm geri dönüşü,
kalıcı veri hash'lerinin korunması ve ops'un tekrar komut alması birlikte kanıtlanınca
VPS geçişine onay verilebilir. Bugünkü karar **VPS OTOMATİK GÜNCELLEME İÇİN HENÜZ GO YOK**.
Bu rapor, işlevsel happy path'i kanıtlar; açık timeout engelini tamamlandı saymaz.

## Uygulama sonrası sonuçlar

Uygulanan dar yama: `_saglik()` temiz ortamına `OTOXTRA_SAGLIK_ICINDE=1` eklenir.
`GuncelleTestleri` ve `TelegramGuncelleGeriAlE2E` sınıfları ile aday testin yalnız
`test_gercek_saglik_kontrolu_ag_ve_env_yalitiminda_calisir` metodu bu bağlamda atlanır.
Toplam 18 test yalnız bu bağlamda atlanıyor. Dış koşuda bu 25 entegrasyon testinin
hiçbirinde bağlam skip'i yok; aday sınıfın diğer 7 testi sağlık içinde de aktiftir.
Kanarya, gerçek sağlık sürecinde bağlam işaretinin varlığını da doğruluyor.
Kurtarma çekirdeği, supervisor, pidfd, SIGALRM, servis dosyaları değiştirilmedi.
Haber/yayınlama mantığı veya kalıcı veriler değiştirilmedi.

### Test sonuçları ve kapsam

Ortam: Python 3.11.2, Linux 6.1.158+, x86_64, glibc 2.36. Bağımlılıklar geçici
`/tmp/otx-audit-venv` içine kuruldu; sistem Python'una paket yüklenmedi.

| Koşu | Sonuç |
|---|---|
| requirements kurulumu + `pip check` | Başarılı; No broken requirements found |
| Yama öncesi bağımlılıklı dış `unittest discover -s tests -p 'test_*.py' -v` | 577 test / 578.813 sn / OK (4 skip) |
| Yama öncesi gerçek `_saglik()` (HEAD arşivi c7256df, namespace modu) | HEALTH_OK; metot test çıktısını başarıda dışarı basmadığından ayrı test sayısı yok |
| Recursive sorunu göstermek için gerçek kısıtlı başlatıcıda iki seçili test | 2 test / 21.782 sn / FAILED (2 failure) |
| Ops dış timeout + torunda inherited flock deneyi | Beklenen kusur yeniden üretildi: dış dönüş 124, torun yaşarken kilit hâlâ dolu; deney temizlendi |
| Yama sonrası `tests.test_saglik_izolasyon -v` | 27 test / 14.819 sn / OK |
| Yama sonrası gerçek kısıtlı başlatıcı, tam paket, sağlık bağlamı | 570 test / 397.212 sn / OK (23 skip) |
| Yama sonrası bağımlılıklı dış tam paket | 577 test / 573.327 sn / OK (4 skip) |
| Root sahiplik testleri ayrıca, sadece geçici kurulumlar | 2 test / 1.339 sn / OK |
| `bash -n sunucu/*.sh` (her betik ayrı) | Başarılı |
| `git diff --check` | Başarılı |
| `systemd-analyze verify` | Bu sandbox'ta /var/lib/otoxtra/venv/bin/python yok uyarısı; gerçek unit çalışabilirliği kanıtı sayılmadı |

Kısıtlı koşu: Git HEAD arşivine çalışma ağacındaki beş ilgili Python dosyası
kopyalandı; değişmemiş `IZOLASYON_BASLATICI` bu geçici kökte gerçek Landlock/seccomp
kurdu ve tam discovery çalıştırdı. Sağlık bağlamı ve kısıtlı mod env'de ayarlandı.
Yama öncesi iki testlik deneyde yalnız suite seçimi daraltıldı; izolasyon mekanizması
mock'lanmadı. Yama sonrası tam koşuda suite seçimi daraltılmadı.

23 skip = 18 bağlam ayrımı + normal 4 ortam skip'i + iç içe seccomp kapısı
kurulamayan GercekSurecTestleri sınıfı. Bu sınıftaki 8 test dış tam koşuda çalıştı;
class-level skip iç koşuda tek kayıt olduğu için discovery toplamı 577 yerine 570.
Normal 4 skip'in iki sahiplik testi ayrıca root ile geçti. Diğer iki tarihsel
293cb6f uyumluluk testi hâlâ kanıt açığıdır; Git nesnesi yok diye atlanıyor.

### Açık kalan iş / teslim sınırı

Recursive test engeli için yama ve hem dış hem iç test kanıtı tamamlandı.
**Ops dış zaman aşımı/torun süreç temizliği henüz düzeltilmedi.** Bu yama yalnız
bir test bağlamı düzeltmesidir; tüm güncelleme güvenilirliği tamamlandı iddiası yoktur.
Bu sorunu bir timeout sayısını büyüterek veya bütün süreçleri isme göre öldürerek
örtmek yerine, güncelleyiciye kontrollü iptal ve kurtarmaya devir sözleşmesiyle
ayrı regresyon testi altında çözmek gerekir. Zaman sınırlı snapshot/kurtarma da
bu sözleşmenin parçasıdır; kurulu bağımsız helper sürüm uyumluluğu korunmalıdır.
Bu nedenle otomatik VPS geçişine **NO-GO** kararı değişmedi.

Yeni commit oluşturulmadı; push, PR, merge ve VPS işlemi yapılmadı. Başlangıçtaki
DNS yaması korundu. Yerel Git nesnesi bulunmayan 05ef424 adına yeni commit üretip
geçmişi sessizce düzeltme girişimi yapılmadı.

### Denetimde kurulan bağımlılıklar (üretim sürüm kilidi değildir)

```text
annotated-types==0.8.0
anyio==4.16.0
beautifulsoup4==4.15.0
certifi==2026.11.20
cffi==2.1.1
charset-normalizer==3.5.3
click==8.5.1
cryptography==51.0.0
ddgs==9.16.1
distro==1.9.0
feedparser==6.0.14
feedparser-sgmllib==2.1.0
filelock==4.3.2
fsspec==2026.9.0
google-auth==2.63.2
google-genai==3.7.0
groq==1.7.0
h11==0.16.0
hf-xet==1.8.0
httpcore==1.0.9
httpcore2==2.17.0
httpx==0.29.0
httpx2==2.17.0
huggingface_hub==2.5.0
idna==3.20
lxml==6.2.1
packaging==26.4
pillow==13.0.0
primp==2.0.2
pyasn1==0.6.5
pyasn1_modules==0.4.2
pycparser==3.12
pydantic==2.14.4
pydantic_core==2.50.5
python-dateutil==4.0.0
PyYAML==6.0.4
requests==2.34.2
sniffio==1.3.1
soupsieve==2.10
tenacity==9.1.4
tqdm==4.70.1
truststore==0.10.5
typing-inspection==0.4.5
typing_extensions==4.16.0
tzdata==2026.6
urllib3==2.8.0
websockets==17.4

```

## Timeout takip çalışması

Bu rapordaki dış timeout/torun kilidi açık işi için sonraki yama ve kanıtlar
[GUNCELLEME_TIMEOUT_RAPORU.md](GUNCELLEME_TIMEOUT_RAPORU.md) içindedir. Yukarıdaki
NO-GO ve "henüz düzeltilmedi" ifadeleri ilk denetimin tarihsel durumunu anlatır;
bu belirli engelin güncel kararı takip raporundadır. Diğer VPS operasyon
önkoşulları ve kod/venv snapshot'ı ile tam veri yedeği ayrımı geçerlidir.
