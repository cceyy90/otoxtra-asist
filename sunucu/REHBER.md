# otoXtra Sunucu Rehberi

Bu rehber kod bilmeden sunucuyu kurmak, yedek almak ve başka sunucuya geçmek içindir. Komutları aynen kopyalayıp yapıştır.

**Sözlük:** *Sunucu* = 7/24 açık uzak bilgisayar. *SSH* = ona bağlanıp komut yazma yolu. *.env* = gizli anahtarların durduğu dosya (sadece sunucuda durur).

---

## 0) Başlamadan hazır olsun
1. Sunucu: **Ubuntu 24.04**, en az 1 GB RAM. Sağlayıcı sana **IP adresi** ve **root şifresi** verir.
2. Kodun GitHub adresi, örn. `https://github.com/cceyy90/otoxtra-asist.git`
3. API anahtarların (kendi notunda): Gemini, Groq, OpenRouter, HuggingFace, Facebook (sayfa ID + token), Threads (kullanıcı ID + token), Telegram (bot token + chat ID). İsteğe bağlı: ImgBB, Instagram.
4. Kendi uydurduğun bir **yedek şifresi** (en az 12 karakter). Bunu notuna da yaz, kaybedersen yedek açılmaz.
5. Bağlanma aracı: PC'de **Windows Terminal** (Başlat'a "terminal" yaz), telefonda **Termius** uygulaması.

## 1) Sunucuya bağlan
PC'de Terminal'e yaz (IP'yi kendi IP'inle değiştir), şifreyi gir:
```
ssh root@IP_ADRESI
```
Şifre yazarken ekranda hiçbir şey görünmez, normaldir. İlk bağlanışta "yes" yaz.

## 2) Kurulum (5 komut)
```
apt-get update && apt-get install -y git
git clone https://github.com/cceyy90/otoxtra-asist.git /opt/otoxtra
bash /opt/otoxtra/sunucu/kur.sh
```
Betik her şeyi kurar. Sonunda ".env boş" diyebilir. Normaldir, devam et.

### Özel depo / Deploy Key
Özel depoyu ilk kez klonlamadan önce `otoxtra` kullanıcısı ve anahtarı hazırlanmalıdır; HTTPS klon örneği yalnızca erişilebilir bir depo içindir:

1. `git`, `openssh-client` ve `sudo` kurun. Kullanıcı yoksa `useradd -m -d /var/lib/otoxtra -s /bin/bash otoxtra` ile oluşturun; varsa HOME değerinin `/var/lib/otoxtra` olduğunu doğrulayın.
2. `install -d -m 700 -o otoxtra -g otoxtra /var/lib/otoxtra/.ssh` çalıştırın. Anahtar yoksa `sudo -u otoxtra -H ssh-keygen -t ed25519 -f /var/lib/otoxtra/.ssh/id_ed25519` ile oluşturun; mevcut anahtarı ezmeyin. Public anahtarı GitHub depo ayarlarına salt okunur Deploy Key olarak ekleyin.
3. GitHub SSH host anahtarını GitHub'ın yayımladığı parmak iziyle doğrulayın ve `otoxtra` kullanıcısının `known_hosts` dosyasına kaydedin. Özel anahtar izinleri 600, `.ssh` dizini 700 olmalıdır.
4. `/opt/otoxtra` mevcut değilse `install -d -o otoxtra -g otoxtra /opt/otoxtra`, ardından `sudo -u otoxtra -H git clone git@github.com:cceyy90/otoxtra-asist.git /opt/otoxtra` çalıştırın. **Mevcut depoyu tekrar klonlamayın.** Sonra `bash /opt/otoxtra/sunucu/kur.sh` çalıştırın.

Güncelleme ve geri alma yalnızca Telegram `/guncelle` ve `/geri_al` komutlarıyla yapılır; güncelleme akışında sağlık testi çalışmaz.

## 3) Anahtarları gir (.env)
```
nano /var/lib/otoxtra/.env
```
Her satırda `ISIM=` yanına değeri yaz, boşluk ve tırnak koyma. `YEDEK_SIFRESI` satırını da doldur.
Kaydet: **Ctrl+O**, Enter. Çık: **Ctrl+X**. (Termius'ta Ctrl tuşu klavyenin üstündeki ek tuş sırasındadır.)

Sonra kurulumu **tekrar** çalıştır; zamanlayıcı birimleri kurulur ama ilk kurulumda etkinleştirilmez veya başlatılmaz:
```
bash /opt/otoxtra/sunucu/kur.sh
```
"KURULUM TAMAM" yazısını görmelisin. Daha önce etkinleştirilmiş zamanlayıcılar tekrar kurulumda otomatik kapatılmaz; gerektiğinde önce kendin durdur.

## 4) Sağlık kontrolü ve deneme
Önce `sudo -u otoxtra /opt/otoxtra/sunucu/kontrol.sh` ile yerel salt okunur raporu incele. Yeni kurulumda yedek veya yayın kaydı olmaması uyarı/bilinmiyor verebilir; bunlar gerçek yayın kanıtı değildir. Ağ ve kimlik denetimleri için sırasıyla `--ag` ve `--kimlik` kullanılabilir. Servis durumunu `systemctl status otoxtra-ops` ve `systemctl list-timers 'otoxtra*'` ile kontrol et.

Aşağıdaki adımlar önce ana haber havuzunu doldurur, ardından sosyal medyada paylaşım yapmadan deneme çalıştırır (Telegram bildirimi gönderebilir):
```
sudo -u otoxtra bash /opt/otoxtra/sunucu/golge_topla.sh
sudo -u otoxtra /opt/otoxtra/sunucu/calistir.sh --simdi --tum-test
```
Telegram'a deneme bildirimi gelebilir; hata olup olmadığını incele. Yapılandırma ve sağlık kontrolünü onayladıktan sonra zamanlayıcıları ayrıca etkinleştir:
```
sudo systemctl enable --now otoxtra-golge.timer otoxtra.timer otoxtra-yedek.timer
```
İlk kurulumdan sonra ancak bu komut verilirse `otoxtra-golge.timer` gündüz/gece ritmiyle haber havuzunu (`data/news_cache.json`) doldurur ve `otoxtra.timer` hedef saatlerde (`config/settings.json` → `posting.target_hours_tr`) havuzdan okuyarak kendi çalışır. Yeniden başlatmada kaçırılmış toplama ve yayın turları telafi edilmez (`Persistent=false`); etkin zamanlayıcılar sonraki planlı saatte çalışır. Etkin yedek zamanlayıcısı ise kaçırılmış yedeği açılışta telafi edebilir. `/opt/otoxtra` çalışma deposudur; silmeyin.

---

## Günlük kullanım
| Ne yapmak istiyorsun | Komut |
|---|---|
| Son logları gör | `tail -n 60 /opt/otoxtra/logs/otoxtra.log` |
| Haber havuzunu hemen güncelle (yayın yapmaz) | `sudo -u otoxtra bash /opt/otoxtra/sunucu/golge_topla.sh` |
| Bot hemen çalışsın (gerçek paylaşım) | `sudo -u otoxtra /opt/otoxtra/sunucu/calistir.sh --simdi` |
| Paylaşmadan tam deneme | `sudo -u otoxtra /opt/otoxtra/sunucu/calistir.sh --simdi --tum-test` |
| Anahtar değiştir | `nano /var/lib/otoxtra/.env` |
| Zamanlayıcıları geçici durdur | `sudo systemctl stop otoxtra.timer otoxtra-golge.timer otoxtra-yedek.timer otoxtra-ops.service` |
| Zamanlayıcıları tekrar aç | `sudo systemctl start otoxtra-golge.timer otoxtra.timer otoxtra-yedek.timer otoxtra-ops.service` |
| Zamanlayıcı durumu ve sonraki çalışma | `systemctl list-timers 'otoxtra*'` |
| Servis günlüğü (Telegram komutları, saatlik çalışma) | `journalctl -u otoxtra-ops -n 100` / `journalctl -u otoxtra -n 100` |
| Yedek günlüğü | `journalctl -u otoxtra-yedek -n 100` |

**Kod güncellemesi OTOMATİK DEĞİLDİR.** Sunucu GitHub'dan kendiliğinden kod çekmez; saatlik çalıştırıcı kodu değiştirmez. Güncelleme yalnızca Telegram `/guncelle` ile yapılır: önce doğrulanmış geri dönüş yedeği alınır; bağımlılık kurulumu dışında sağlık testi/otomatik test paketi çalıştırılmaz.

---

## Telegram komutları (sunucu yönetimi)
Bot sohbetine (yalnızca kendi sohbetinden) şu komutları yazabilirsin. Başka hiçbir metin sunucuda çalıştırılmaz.

| Komut | Ne yapar |
|---|---|
| `/guncelle` | GitHub `main`'deki yeni sürümü güvenli biçimde uygular. Önce geri dönüş noktası (kod + sanal ortam) oluşturulur ve doğrulanır; bağımlılık kurulumu başarısız olursa otomatik eski sürüme dönülür. Güncelleme sırasında sağlık testi çalışmaz. |
| `/geri_al` | Son güncellemeden önceki sürüme döner. |
| `/kontrol` | 5 alanı ayrı ayrı raporlar: (1) gerçek haber çekimi (gölge toplama altyapısı, kaynak başına sonuç), (2) küçük yan etkisiz AI API denemesi, (3) yalnız YEREL görsel üretimi, (4) Instagram SALT OKUNUR API, (5) yerel yayın önkoşul denetimi. Harici görsel yüklenmez, yayın yapılmaz; yayın geçmişi/kuyruk/yayın durumu değişmez. Yayınla doğrulanamayan koşullar asla başarılı gösterilmez; "gerçek yayınla doğrulanmadı" etiketiyle listelenir. |
| `/surum` | Çalışan sürümü, son commit'i ve geri alınabilir sürümü gösterir (salt okunur). |
| `/yardim` | Komut listesi. |

**Önemli:** Yarım kalmış bir işlem kaydı varsa servisler açılışta otomatik kurtarılır. Git `index.lock` kalıntısında: kilidi açık tutan veya depo üzerinde çalışan bir Git işlemi varsa kilide **asla dokunulmaz** ve işlem durdurulur; sahipsizliği güvenilir biçimde kanıtlanan kilit **silinmez**, `.git/index.lock.kurtarma-<tarih>` adıyla karantinaya alınır ve raporlanır. Emin olunamayan durumda işlem güvenli biçimde durur; bu durumda dosyayı çalışan Git işlemi ihtimali varken silmeyin ve elle inceleyin. `.env`, `data/`, `queue/`, `logs/`, `backups/` kalıcı veridir.

**Servis:** `otoxtra-ops.service` açılışta kendiliğinden başlar, çökerse 30 sn sonra yeniden başlar. 10 dakikada 5'ten fazla başarısız başlatmada durur ve Telegram'a uyarı gönderir. Bu durumda: `sudo systemctl restart otoxtra-ops` ve `journalctl -u otoxtra-ops -n 100`.

**Telegram tek okuyucu kuralı:** Telegram güncellemelerini (`getUpdates`) yalnızca `otoxtra-ops.service` okur ve **onaylar** (offset = son işlenen güncelleme + 1). Onaylanan son güncelleme `data/telegram_updates_state.json` dosyasında tutulur. Çalıştırıcı (`otoxtra.service`) Telegram'ı hiç okumaz; böylece iki süreç aynı bot tokenıyla yarışmaz (409 çakışması oluşmaz). Telegram operasyonel kanaldır: gelen fotoğraf ve metinler içerik olarak işlenmez, kuyruğa alınmaz ve haber üretimini tetiklemez; yalnızca `/guncelle`, `/geri_al`, `/kontrol`, `/surum`, `/yardim` komutları çalışır. Servis ilk başladığında bekleyen eski mesajlar yok sayılır. Güncelleme ve geri alma sırasında bot çalışıyorsa işlem yapılmaz ve birkaç dakika sonra tekrar denenmesi istenir.

---

## Yedekleme (anahtarlar + kodlar + haber geçmişi tek dosyada)
- **Otomatik:** Her gün 03:30'da (`otoxtra-yedek.timer`) şifreli yedek alınır ve **Telegram sohbetine dosya olarak** gelir. Alınamazsa Telegram'a uyarı gelir. Telefondan indirip bir yere (Drive, bilgisayar) kaydet. İçinde `.env` (anahtarlar), kodlar ve haber geçmişi var. Şifrelidir, `YEDEK_SIFRESI` olmadan açılmaz.
- **Elle iste:** `sudo -u otoxtra bash /opt/otoxtra/sunucu/yedek.sh` (Telegram'a da gönderir)
- **Sunucuda durur:** son 7 yedek `/opt/otoxtra/backups/` içindedir.
- **Bot çalışırken yedek alınmaz:** Yedek, botla **aynı kilidi** kullanır. Bot çalışıyorsa **toplam 3 deneme** yapılır: ilk deneme + 15 dakika arayla 2 tekrar (en kötü durumda ilk denemeden sonra 30 dakika beklenir). Yine alınamazsa yedek **alınmaz**, çıkış kodu 75 ile biter ve Telegram'a uyarı gelir (yarım/tutarsız yedek üretilmez). **Otomatik yedek günde yalnızca 03:30'da bir kez çalışır**; bu durumda o günün otomatik yedeği atlanır. Uyarıyı görürsen yedeği elle al: `sudo -u otoxtra bash /opt/otoxtra/sunucu/yedek.sh`.
- **Sembolik bağlar:** `.env`, `data/` veya `queue/` başka bir diske **link** ise yedek linki değil **arkasındaki gerçek içeriği** saklar. Başka yerlerdeki linkler arşive link olarak girer ve **geri yükleme bunları reddeder**; yedek alınırken bu linkler ekranda uyarı olarak listelenir.
- **Dosyayı bilgisayara indirmek için:** WinSCP (PC) veya Termius SFTP (telefon) ile `backups/` klasöründen sürükle.
- **Yedek şifresini güvenli sakla (çok önemli):** `YEDEK_SIFRESI` yedeğin şifresidir ve `.env` içinde durur. Yedeğin içinde de `.env` bulunduğu için **şifreyi yalnızca yedek dosyasının yanında tutma**. Şifreyi bir parola yöneticisine (ör. Bitwarden) ayrıca kaydet. Yeni sunucuya geçerken yedeği açmak için bu şifre gerekir; kaybedilirse yedek açılamaz.
- **Hosting panelindeki "ücretsiz günlük yedek"** sunucunun tamamının kopyasıdır ve genelde sadece aynı sağlayıcıda geri yüklenir. Başka sunucuya taşımak için bizim yedeği kullan. İkisini birlikte tut.

---

## Başka sunucuya geçmek
**Önemli:** Eski ve yeni sunucu aynı anda çalışırsa haberler iki kez paylaşılır. Yeni sunucu çalışmaya başlayınca eskisinin zamanlayıcılarını kapat: `sudo systemctl disable --now otoxtra.timer otoxtra-golge.timer otoxtra-yedek.timer otoxtra-ops.service`

### Yol A: GitHub'a ulaşılıyorsa (en kolay)
1. Yeni sunucuyu al, bağlan, **2. adımdaki ilk iki komutu** çalıştır (`apt-get...` ve `git clone...`).
2. En son yedek dosyasını (`.enc`) yeni sunucuya yükle (WinSCP/Termius SFTP ile `/root/` içine).
3. Kurulumu yap, sonra yedeği geri yükle:
```
bash /opt/otoxtra/sunucu/kur.sh
bash /opt/otoxtra/sunucu/geri_yukle.sh /root/DOSYA_ADI.tar.gz.enc
bash /opt/otoxtra/sunucu/kur.sh
```
(Şifreyi sorar. İlk kur ".env boş" diyerek durabilir, geri yükleme `.env`'yi getirir, ikinci kur zamanlayıcıyı kurar.)

**Geri yükleme güvenlik kuralları (OTX-105):**
- **Zamanlayıcı açıksa geri yükleme reddedilir.** Önce zamanlayıcıyı kendin durdur:
  `sudo systemctl disable --now otoxtra.timer otoxtra-golge.timer otoxtra-yedek.timer otoxtra-ops.service`,
  sonra `pgrep -af 'core\.(runner|shadow_collector)'` ile çalışan bot veya toplayıcı olmadığını doğrula.
  Ardından komutu `--zamanlayici-durdurdum` ile çalıştır:
  `bash .../sunucu/geri_yukle.sh /root/DOSYA.tar.gz.enc --zamanlayici-durdurdum`
- **Doğrulama önce gelir:** arşivdeki her dosya (mutlak yol, `..`, sembolik/sert bağ, aygıt/FIFO) ve
  tüm `.json` dosyaları denetlenir. Denetim geçmezse **hiçbir şey uygulanmaz**, mevcut veri değişmez.
- **Önceki hâl saklanır:** `.env`, `data/`, `queue/` (link ise gerçek hedefleri) geri yüklemeden önce
  `backups/geri_yukleme_oncesi_<tarih>/` içine kopyalanır (sahipliği ve izinleriyle birlikte).
- **Sahiplik ve izinler:** Geri yükleme root ile çalıştırılsa bile dosyalar **bot kullanıcısına**
  (kurulum dizininin sahibi, yani `otoxtra`) ait olur — root'a kalmaz. İzinler: `.env` **600**,
  `data/`+`queue/` dizinleri 755, dosyalar 644 (çalıştırılabilir dosyalar 755).
  Arşivden **asla** setuid/setgid/sticky izni taşınmaz.
- **`--kod` uyarısı:** Kod dosyalarını geri yükler ama `.git` geçmişini değiştirmez; sonraki otomatik
  güncelleme bu geri yüklemeyi sessizce bozabilir. Yalnızca GitHub erişimi yokken kullan.
- **Sonrası zorunlu:** önce `--tum-test` ile paylaşım yapmadan dene; temiz geçmeden zamanlayıcıyı açma.

### GitHub erişimi yoksa
Kurulum GitHub çalışma deposu gerektirir. Şifreli yedeği doğrudan `/opt/otoxtra` üzerine açmayın; önce GitHub erişimini ve depoyu geri sağlayın, ardından yukarıdaki geri yükleme adımlarını kullanın.

---

## Kod adresini değiştirme (yeni GitHub hesabına geçince)
Bu betik yalnızca uzak adresi ayarlar ve kontrol eder; kod güncellemez. Sunucuda tek komut:
```
sudo -u otoxtra bash /opt/otoxtra/sunucu/adres_degistir.sh https://github.com/YENI_KULLANICI/otoXtra-bot.git
```
Yedek adres: `.env` içindeki `YEDEK_KOD_ADRESI` satırına ikinci bir adres (örn. GitLab) yazarsan, ana adres açılmazsa sunucu kodu oradan çeker.

---

## Sorun giderme
### Bozuk haber önbelleğini kurtarma

`[NEWS_CACHE] Onbellek okunamadi` veya gölge toplayıcıda JSON hatası görülürse
`news_cache.json` otomatik silinmez veya karantinaya taşınmaz. Toplayıcı tekrar
çalışsa da bozuk dosya düzelmez; yayın adayı bulunamayabilir. Bu dosya yeniden
üretilebilir yardımcı veridir; **`posted_news.json` yayın geçmişini değiştirmeyin**.

1. Yayın ve gölge zamanlayıcılarını durdurun: `sudo systemctl stop otoxtra.timer otoxtra-golge.timer`.
   `systemctl status otoxtra.service otoxtra-golge.service` ile başlamış işler bitene kadar bekleyin;
   elle başlatılmış runner, collector veya cache yazıcısı olmadığını da doğrulayın.
   Diğer yönetim/geri yükleme işlemlerini başlatmayın. `data/` sembolik bağsa gerçek hedefi ve
   sahipliği kontrol edin (`readlink -f /opt/otoxtra/data`).
2. Güvenilir bir yedekten **yalnızca** doğrulanmış `news_cache.json` dosyasını otoxtra kullanıcısının
   okuyabileceği bir yere hazırlayın. Uygun kopya yoksa dosyayı silmeyin; operasyon sorumlusundan
   kontrollü yeniden oluşturma kararı alın. Eski bir kopya eski adaylar içerebilir; yayın geçmişiyle
   birlikte değerlendirilmeden zamanlayıcıları açmayın.
3. İki kilidi sırayla alarak otoxtra kullanıcısıyla bir kabuk açın. Komut başarısızsa veya kilit
   meşgulse durun; kilit dosyalarını **silmeyin**:
   ```bash
   sudo -u otoxtra flock -n /opt/otoxtra/data/.calisiyor.lock flock -n /opt/otoxtra/data/news_cache.json.lock bash --noprofile --norc
   ```
   Açılan kabukta önce bozuk dosyayı benzersiz bir adla koruyun; sonra aşağıdaki `ADAY` yolunu
   hazırladığınız dosyanın gerçek yolu ile değiştirin. Doğrulama başarısızsa dosyayı uygulamayın:
   ```bash
   set -e
   D=/opt/otoxtra/data
   ADAY=/onaylanmis/yol/news_cache.json
   KORUNAN=$(mktemp "$D/news_cache.corrupt.XXXXXX")
   cp -- "$D/news_cache.json" "$KORUNAN"
   TMP=$(mktemp "$D/.news_cache.recovery.XXXXXX")
   cp -- "$ADAY" "$TMP"
   python3 -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8")); assert isinstance(d, dict) and isinstance(d.get("items"), dict)' "$TMP"
   mv -f -- "$TMP" "$D/news_cache.json"
   exit
   ```
   Hata olursa kabuktan çıkıp geçici dosyayı inceleyin; bozuk dosyanın korunan kopyasını saklayın.
   JSON kontrolü içeriğin güncel veya yayın açısından uygun olduğunu garanti etmez.
4. Kilitli kabuktan çıktıktan sonra `sudo -u otoxtra bash /opt/otoxtra/sunucu/golge_topla.sh`
   ile toplama sonucunu ve logları kontrol edin. Paylaşım yapmayan `--simdi --tum-test` denemesini
   ve yayın geçmişini kontrol ettikten sonra yalnızca önceden etkin olan zamanlayıcıları yeniden açın.

| Belirti | Ne yap |
|---|---|
| Hiç paylaşım yok | `tail -n 60 .../logs/otoxtra.log` ile bak. Saat hedef saatlerde mi? `.env` doğru mu? |
| Telegram'a "Paylaşım yapılmadı" geldi | Mesajdaki sebebe bak. `timeout` ise bot takılmış demek, bir sonraki saat yeniden dener. |
| "Güncelleme geri alındı" geldi | Son merge edilen PR testleri geçemedi. Ajana söyle, düzeltme PR'ı açtırsın. Bot eski sürümle çalışmaya devam eder. |
| Facebook paylaşmıyor | `FB_ACCESS_TOKEN` 60 günde bir yenilenmeli. `.env`'yi güncelle. |
| `.env` değiştirdim ama etkisi yok | Bir sonraki çalışmada devreye girer, `--simdi` ile hemen dene. |
| `/guncelle` yanıt vermiyor | `sudo systemctl status otoxtra-ops` ile servisin çalıştığına bak. Değilse `sudo systemctl restart otoxtra-ops`, sonra `journalctl -u otoxtra-ops -n 100`. |
| "Yeni sürümün testleri geçmedi" geldi | Bot eski sürümle çalışıyor, yapman gereken bir şey yok. Bozuk sürüm işaretlendi ve tekrar uygulanmaz. Ajana bildir. |
| `/geri_al` sonrası "Geri alınacak önceki sürüm kayıtlı değil" | Son güncellemeden önce geri alınacak kayıt yok. Yapılacak bir şey yok. |
| Sunucuya giremiyorum | Hosting panelindeki konsol/VNC ile gir veya paneldeki yeniden kur seçeneğiyle sıfırla, sonra yedekten geri yükle. |
