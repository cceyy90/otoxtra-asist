# otoXtra Sunucu Rehberi

Bu rehber kod bilmeden sunucuyu kurmak, yedek almak ve başka sunucuya geçmek içindir. Komutları aynen kopyalayıp yapıştır.

**Sözlük:** *Sunucu* = 7/24 açık uzak bilgisayar. *SSH* = ona bağlanıp komut yazma yolu. *.env* = gizli anahtarların durduğu dosya (sadece sunucuda durur).

---

## 0) Başlamadan hazır olsun
1. Sunucu: **Ubuntu 24.04**, en az 1 GB RAM. Sağlayıcı sana **IP adresi** ve **root şifresi** verir.
2. Kodun GitHub adresi, örn. `https://github.com/KULLANICI/otoXtra-bot.git`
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
git clone https://github.com/KULLANICI/otoXtra-bot.git /root/otoxtra-kurulum
bash /root/otoxtra-kurulum/sunucu/kur.sh
```
Betik her şeyi kurar. Sonunda ".env boş" diyebilir. Normaldir, devam et.

## 3) Anahtarları gir (.env)
```
nano /home/otoxtra/otoxtra-bot/.env
```
Her satırda `ISIM=` yanına değeri yaz, boşluk ve tırnak koyma. `YEDEK_SIFRESI` satırını da doldur.
Kaydet: **Ctrl+O**, Enter. Çık: **Ctrl+X**. (Termius'ta Ctrl tuşu klavyenin üstündeki ek tuş sırasındadır.)

Sonra kurulumu **tekrar** çalıştır, zamanlayıcıyı bu kurar:
```
bash /root/otoxtra-kurulum/sunucu/kur.sh
```
"KURULUM TAMAM" yazısını görmelisin.

## 4) Deneme (paylaşım yapmaz)
```
sudo -u otoxtra /home/otoxtra/otoxtra-bot/sunucu/calistir.sh --simdi --tum-test
```
Telegram'a mesaj geliyorsa ve hata görmüyorsan tamam. Bundan sonra bot hedef saatlerde (06, 07, 08, 09, 11, 13, 15, 17, 19, 20) kendi çalışır. Kurulum klasörünü silebilirsin: `rm -rf /root/otoxtra-kurulum`

---

## Günlük kullanım
| Ne yapmak istiyorsun | Komut |
|---|---|
| Son logları gör | `tail -n 60 /home/otoxtra/otoxtra-bot/logs/otoxtra.log` |
| Bot hemen çalışsın (gerçek paylaşım) | `sudo -u otoxtra /home/otoxtra/otoxtra-bot/sunucu/calistir.sh --simdi` |
| Paylaşmadan tam deneme | `sudo -u otoxtra /home/otoxtra/otoxtra-bot/sunucu/calistir.sh --simdi --tum-test` |
| Anahtar değiştir | `nano /home/otoxtra/otoxtra-bot/.env` |
| Zamanlayıcıyı geçici durdur | `mv /etc/cron.d/otoxtra /root/otoxtra.cron.kapali` |
| Zamanlayıcıyı tekrar aç | `mv /root/otoxtra.cron.kapali /etc/cron.d/otoxtra` |

**Kod güncellemesi otomatiktir.** GitHub'da bir PR Merge edilince sunucu en geç bir sonraki saat başında yeni kodu çeker ve testlerden geçirir. Testler geçmezse **eski sürüme döner** ve Telegram'a "Güncelleme geri alındı" mesajı atar. Senin bir şey yapmana gerek yok.

---

## Yedekleme (anahtarlar + kodlar + haber geçmişi tek dosyada)
- **Otomatik:** Her gün 03:30'da şifreli yedek alınır ve **Telegram sohbetine dosya olarak** gelir. Telefondan indirip bir yere (Drive, bilgisayar) kaydet. İçinde `.env` (anahtarlar), kodlar ve haber geçmişi var. Şifrelidir, `YEDEK_SIFRESI` olmadan açılmaz.
- **Elle iste:** `sudo -u otoxtra bash /home/otoxtra/otoxtra-bot/sunucu/yedek.sh` (Telegram'a da gönderir)
- **Sunucuda durur:** son 7 yedek `/home/otoxtra/otoxtra-bot/backups/` içindedir.
- **Bot çalışırken yedek alınmaz:** Yedek, botla **aynı kilidi** kullanır. Bot çalışıyorsa **toplam 3 deneme** yapılır: ilk deneme + 15 dakika arayla 2 tekrar (en kötü durumda ilk denemeden sonra 30 dakika beklenir). Yine alınamazsa yedek **alınmaz**, çıkış kodu 75 ile biter ve Telegram'a uyarı gelir (yarım/tutarsız yedek üretilmez). **Otomatik yedek günde yalnızca 03:30'da bir kez çalışır**; bu durumda o günün otomatik yedeği atlanır. Uyarıyı görürsen yedeği elle al: `sudo -u otoxtra bash /home/otoxtra/otoxtra-bot/sunucu/yedek.sh`.
- **Sembolik bağlar:** `.env`, `data/` veya `queue/` başka bir diske **link** ise yedek linki değil **arkasındaki gerçek içeriği** saklar. Başka yerlerdeki linkler arşive link olarak girer ve **geri yükleme bunları reddeder**; yedek alınırken bu linkler ekranda uyarı olarak listelenir.
- **Dosyayı bilgisayara indirmek için:** WinSCP (PC) veya Termius SFTP (telefon) ile `backups/` klasöründen sürükle.
- **Hosting panelindeki "ücretsiz günlük yedek"** sunucunun tamamının kopyasıdır ve genelde sadece aynı sağlayıcıda geri yüklenir. Başka sunucuya taşımak için bizim yedeği kullan. İkisini birlikte tut.

---

## Başka sunucuya geçmek
**Önemli:** Eski ve yeni sunucu aynı anda çalışırsa haberler iki kez paylaşılır. Yeni sunucu çalışmaya başlayınca eskisinin zamanlayıcısını kapat: `rm /etc/cron.d/otoxtra`

### Yol A: GitHub'a ulaşılıyorsa (en kolay)
1. Yeni sunucuyu al, bağlan, **2. adımdaki ilk iki komutu** çalıştır (`apt-get...` ve `git clone...`).
2. En son yedek dosyasını (`.enc`) yeni sunucuya yükle (WinSCP/Termius SFTP ile `/root/` içine).
3. Kurulumu yap, sonra yedeği geri yükle:
```
bash /root/otoxtra-kurulum/sunucu/kur.sh
bash /home/otoxtra/otoxtra-bot/sunucu/geri_yukle.sh /root/DOSYA_ADI.tar.gz.enc
bash /root/otoxtra-kurulum/sunucu/kur.sh
```
(Şifreyi sorar. İlk kur ".env boş" diyerek durabilir, geri yükleme `.env`'yi getirir, ikinci kur zamanlayıcıyı kurar.)

**Geri yükleme güvenlik kuralları (OTX-105):**
- **Zamanlayıcı açıksa geri yükleme reddedilir.** Önce zamanlayıcıyı kendin durdur:
  `rm -f /etc/cron.d/otoxtra` (cron) veya `systemctl disable --now otoxtra.timer` (systemd),
  sonra `pgrep -af core.runner` ile çalışan bot olmadığını doğrula.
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

### Yol B: GitHub hiç yoksa, sadece yedek dosyası varsa
Yedek kodları da içerir. Yeni sunucuda root olarak:
```
apt-get update && apt-get install -y openssl
mkdir /root/otoxtra-kurulum
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -in /root/DOSYA_ADI.tar.gz.enc -out /root/yedek.tar.gz
tar xzf /root/yedek.tar.gz -C /root/otoxtra-kurulum
rm -f /root/yedek.tar.gz
bash /root/otoxtra-kurulum/sunucu/kur.sh
```
Şifreyi sorar. İçinde `.env` ve haber geçmişi geldiği için kurulum tamamlanır. Bu yolda sunucu GitHub'dan güncelleme almaz. Sonradan almak istersen aşağıdaki "Kod adresini değiştirme" bölümüne bak.

---

## Kod adresini değiştirme (yeni GitHub hesabına geçince)
Sunucuda tek komut:
```
sudo -u otoxtra bash /home/otoxtra/otoxtra-bot/sunucu/adres_degistir.sh https://github.com/YENI_KULLANICI/otoXtra-bot.git
```
Yedek adres: `.env` içindeki `YEDEK_KOD_ADRESI` satırına ikinci bir adres (örn. GitLab) yazarsan, ana adres açılmazsa sunucu kodu oradan çeker.

---

## Sorun giderme
| Belirti | Ne yap |
|---|---|
| Hiç paylaşım yok | `tail -n 60 .../logs/otoxtra.log` ile bak. Saat hedef saatlerde mi? `.env` doğru mu? |
| Telegram'a "Paylaşım yapılmadı" geldi | Mesajdaki sebebe bak. `timeout` ise bot takılmış demek, bir sonraki saat yeniden dener. |
| "Güncelleme geri alındı" geldi | Son merge edilen PR testleri geçemedi. Ajana söyle, düzeltme PR'ı açtırsın. Bot eski sürümle çalışmaya devam eder. |
| Facebook paylaşmıyor | `FB_ACCESS_TOKEN` 60 günde bir yenilenmeli. `.env`'yi güncelle. |
| `.env` değiştirdim ama etkisi yok | Bir sonraki çalışmada devreye girer, `--simdi` ile hemen dene. |
| Sunucuya giremiyorum | Hosting panelindeki konsol/VNC ile gir veya paneldeki yeniden kur seçeneğiyle sıfırla, sonra yedekten geri yükle. |
