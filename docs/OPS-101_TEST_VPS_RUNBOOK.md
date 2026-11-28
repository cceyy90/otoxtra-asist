# OPS-101 — Test VPS doğrulama runbook'u (insan)

**Amaç:** Faz 1 testlerini (plan §11.1) **yayın yapamayan** bir test VPS'inde çalıştırıp kanıt
toplamak. Bu runbook'un çıktısı OTX-106'nın **girdisidir**: yalnızca burada çıkan **engelleyici**
bulgular için başmimar ayrı kart yazar.

**Kurallar (ihlal edilmemeli):**
- Test VPS'ine **gerçek yayın token'ı konmaz** (FB/Threads/IG). Konursa test "yayın yeteneği
  olmayan ortam" şartını kaybeder.
- Gerçek üretim `.env`'i, gerçek kayıtlar, gerçek yedek parolası **kullanılmaz**; sahte değerler.
- Üretim VPS'ine bu runbook'ta hiçbir adım uygulanmaz.
- Her adımın **ham çıktısı** `kanit/` altına kaydedilir: `kanit/T8-<tarih>.txt` gibi.

**Ön koşul:** `sunucu/kur.sh` ile temiz kurulum (T1) tamamlanmış; zamanlayıcı **kapalı**.

---

## 0. Hazırlık (tek sefer, ~10 dk)

```bash
# 0.1 Test VPS'inde kurulum
sudo bash /root/otoxtra-kurulum/sunucu/kur.sh

# 0.2 .env'i SAHTE değerlerle doldur (yayın token'ları BOŞ kalacak)
sudo -u otoxtra nano /home/otoxtra/otoxtra-bot/.env
#   GEMINI_API_KEY / GROQ_* / FB_* / THREADS_*  -> test için sahte ya da boş
#   TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID       -> test botu (gerçek sohbet olmasın)
#   YEDEK_SIFRESI                               -> SAHTE, en az 12 karakter (not al!)

# 0.3 Zamanlayıcıyı KAPALI tut (Faz 1 başlangıcı)
sudo rm -f /etc/cron.d/otoxtra
```

**Kanıt:** `kur.sh` çıktısı, `.env` içindeki **boş** yayın token'ları (`grep -E "^(FB|THREADS|IG)_" .env`).

---

## 1. T1 — Temiz kurulum & T2 — Kurulumu tekrar çalıştırma

```bash
sudo bash /root/otoxtra-kurulum/sunucu/kur.sh          # 2. kez
sha256sum /home/otoxtra/otoxtra-bot/.env /home/otoxtra/otoxtra-bot/data/*.json > kanit/T2-once.txt
sudo bash /root/otoxtra-kurulum/sunucu/kur.sh
sha256sum -c kanit/T2-once.txt
```
**Beklenen:** "Zaten var (atlandı)"; `.env` ve `data/` sha256 **aynı**.

---

## 2. T11 — Aynı anda iki çalışma (kilit)

```bash
cd /home/otoxtra/otoxtra-bot
sudo -u otoxtra bash sunucu/calistir.sh --simdi --tum-test &   # A
sleep 2
sudo -u otoxtra bash sunucu/calistir.sh --simdi --tum-test     # B -> kilidi alamaz
wait
```
**Beklenen:** B "kilit" nedeniyle atlar/çıkar; çift yayın yok.

---

## 3. T-UPD-RUN — Güncelleme sırasında runner çalışıyor

```bash
# 3.1 Sahte uzun çalışma: kilidi elle tut
sudo -u otoxtra flock /home/otoxtra/otoxtra-bot/data/.calisiyor.lock sleep 300 &
KILIT_PID=$!
sleep 1
# 3.2 Güncellemeyi tetikle
sudo -u otoxtra bash /home/otoxtra/otoxtra-bot/sunucu/calistir.sh --simdi --tum-test
```
**Beklenen:** `Bot çalışıyor (runner kilidi dolu); kod güncellemesi atlandı.` ve
`git -C /home/otoxtra/otoxtra-bot rev-parse HEAD` **değişmemiş**.
**Kanıt:** önce/sonra `rev-parse HEAD`.

---

## 4. T4 / T5 — İyi ve bozuk sürüm güncellemesi

```bash
# T4: gerçek bir iyi sürümü çalışma yokken uygula
sudo -u otoxtra bash sunucu/calistir.sh --simdi --tum-test     # "Kod güncellendi: a -> b"

# T5: bozuk sürüm (test kıran) — ayrı bir dalda test dosyasını kasten boz, main'e geçici push YAPMA;
#     bunun yerine test VPS'inde yerel klonda dene:
cd /home/otoxtra/otoxtra-bot && git checkout -q -b bozuk-test
printf 'import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.fail("kasitli")\n' > tests/test_kasitli_bozuk.py
git add -A && git commit -qm "kasitli bozuk" && git push -q origin bozuk-test:main
```
**Beklenen (T5):** "Yeni sürüm testleri geçemedi, ESKİ sürüme dönüldü", `logs/.bozuk_surum` yazılır,
bir sonraki çalışma **tekrar denemez**, Telegram bildirimi gelir.
**Temizlik:** `git push -f origin <iyi-sha>:main` ile geri al **veya** yeni kurulumla devam et.

---

## 5. T9 / T-RESTORE-RUN — Geri yükleme güvenliği

```bash
# 5.1 Yanlış parola
echo "yanlis-parola" | sudo -u otoxtra bash sunucu/geri_yukle.sh backups/otoxtra-yedek-*.tar.gz.enc
#   Beklenen: "Şifre yanlış ya da dosya bozuk. Hiçbir şey değiştirilmedi." + data/ sha256 AYNI

# 5.2 Bozuk yedek
cp backups/otoxtra-yedek-X.tar.gz.enc /tmp/bozuk.enc && printf '\xff' | dd of=/tmp/bozuk.enc bs=1 seek=100 conv=notrunc
echo "$YEDEK_SIFRESI" | sudo -u otoxtra bash sunucu/geri_yukle.sh /tmp/bozuk.enc
#   Beklenen: ret + veri AYNI

# 5.3 Zamanlayıcı açıkken red
sudo cp /dev/null /tmp/x; echo "0 * * * * otoxtra true" | sudo tee /etc/cron.d/otoxtra >/dev/null
echo "$YEDEK_SIFRESI" | sudo -u otoxtra bash sunucu/geri_yukle.sh backups/otoxtra-yedek-X.tar.gz.enc
#   Beklenen: çıkış 3, "Zamanlayıcı etkin görünüyor"; --zamanlayici-durdurdum ile devam
sudo rm -f /etc/cron.d/otoxtra
```

---

## 6. T-BACKUP-RUN — Çalışma sürerken yedek

```bash
sudo -u otoxtra flock /home/otoxtra/otoxtra-bot/data/.calisiyor.lock sleep 60 &
sleep 1
time sudo -u otoxtra bash sunucu/yedek.sh     # YEDEK_KILIT_ARALIK_SANIYE=900 (varsayılan) ile
```
**Beklenen:** 15 dk arayla en fazla 3 deneme (toplam ≈30 dk) → yedek **alınmaz**, bildirim gelir,
`backups/` içinde **yarım dosya kalmaz**.
Hızlı varyant (kanıt için): `YEDEK_KILIT_ARALIK_SANIYE=2 sudo -u otoxtra bash sunucu/yedek.sh`.

---

## 7. T8 / T-DR1 — Boş VPS'e geri yükleme (GitHub'sız)

```bash
# 7.1 Yedek al ve indir
sudo -u otoxtra bash sunucu/yedek.sh
#     Telegram'daki .enc dosyasını bilgisayara indir (ikinci kopya!)

# 7.2 YENİ boş VPS'te (ayrı sunucu!), GitHub erişimi yok varsayımıyla
apt-get update && apt-get install -y openssl python3 python3-venv git curl tar gzip
mkdir -p /root/otoxtra-kurulum
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass pass:"$YEDEK_SIFRESI" \
    -in /root/yedek.enc -out /root/yedek.tar.gz
tar xzf /root/yedek.tar.gz -C /root/otoxtra-kurulum
bash /root/otoxtra-kurulum/sunucu/kur.sh          # .env dolu geldiği için zamanlayıcıyı da kurar
sudo rm -f /etc/cron.d/otoxtra                    # otomatik çalışmayı KAPAT
# 7.3 Sahiplik/izin kontrolü (OTX-105 B1)
stat -c '%U:%G %a %n' /home/otoxtra/otoxtra-bot/.env /home/otoxtra/otoxtra-bot/data
#     Beklenen: otoxtra:otoxtra, .env 600
sudo -u otoxtra bash sunucu/calistir.sh --simdi --tum-test
python3 -c "import json;print(len(json.load(open('data/posted_news.json'))['posts']))"  # 7.4 kayıt sayısı eşit
```
**Ölçülecek:** toplam süre (RTO hedefi ≤ 2 saat). **Beklenen:** kayıt sayıları **eşit**, testler temiz.
**Kanıt:** süre, `stat` çıktısı, kayıt sayısı, `--tum-test` çıktısı → `kanit/T8-*.txt`.

---

## 8. T12 — Secret güvenliği

```bash
stat -c '%a %n' /home/otoxtra/otoxtra-bot/.env                  # 600
grep -rIl "AIza\|FB_ACCESS_TOKEN=." /home/otoxtra/otoxtra-bot/logs/ 2>/dev/null   # BOŞ olmalı
```
**Bilinen bulgu (raporlanmış, düzeltilmedi):** Telegram token'ı yedek gönderimi sırasında
`ps` çıktısında görünür (OTX-105 raporu §1.3, B2). Bu test VPS'inde kabul edilen risk olarak
kaydedilir; düzeltme ayrı kart konusudur.

---

## 9. Rapor

Her test için: **tarih, komut, ham çıktı yolu, beklenen/gerçek, sonuç (GEÇTİ/KALDI)**.
Kalanlar için: yeniden üretme adımı + hangi dosya/satır. Bu tablo OTX-106'nın girdisidir.
