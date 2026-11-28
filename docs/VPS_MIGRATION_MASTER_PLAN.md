# VPS Geçişi ve Çoklu Bot Mimarisi: Ana Plan

| Alan | Değer |
|---|---|
| Sürüm | **2.0 (taslak, onay bekliyor)** |
| Konum | `docs/VPS_MIGRATION_MASTER_PLAN.md` (**tek kaynak**) |
| Baz çizgi | `main` @ `2d967e9c0d55e4c34f8b4f3611eee9a24ba6f2ee` (2026-11-26 itibarıyla uzak `main` ile aynı, 112 test geçiyor) |
| Durum | Hiçbir kodlama görevi başlamadı. Bu belge dışında hiçbir dosya değişmedi. |
| Önceki belgeler | «Nihai Uygulama Planı» ve «Mühendislik Görev Paketleri» (Claude Docs) bu belgeyle **yürürlükten kalktı**. Kapsamlarının tamamı burada, düzeltilmiş hâliyle durur (eşleme: Bölüm 17.2). |

---

## 0. Bu belge nasıl kullanılır ve güncellenir

1. **Tek kaynak.** Plan sohbette yeniden üretilmez. Her güncelleme bu dosyada yapılır, sürüm numarası artar, Bölüm 17.1'e bir satır eklenir ve kullanıcıya yalnızca **değişiklik özeti** sunulur.
2. **Sürümleme:** major (kapsam veya faz sırası değişir, açık onay ister), minor (görev ekleme/revizyon), patch (yazım/düzeltme).
3. **Güncelleme de bir görevdir:** Ürün koduna, testlere, konfigürasyona ve çalışma verisine dokunmaz. Branch, commit, push, PR ve merge yalnızca açık talimatla yapılır.
4. **Ajanlar bu belgeyi şöyle kullanır:** Bölüm 14 (Ortak Kurallar) + kendilerine verilen **tek görev kartı** + gerekiyorsa Bölüm 8 (Teslim kutusu sözleşmesi). Belge ile kod çelişirse «mevcut durum» için kod esastır, «hedef» için belge esastır. Çelişki görülürse uygulama durur, Durdurma Raporu yazılır (Bölüm 14.3).
5. **Varlık etiketleri:** `[VAR@sha]` kodda doğrulandı, `[YOK]` mevcut değil, `[PLANLI]` bu planda yazılacak, `[DOĞRULANMADI]` henüz kanıtlanmadı. Plan hiçbir varlığı etiketsiz var saymaz (Bölüm 3).
6. **Onay kayıtları** Bölüm 16'dadır. Onaylanmamış hiçbir karar uygulanmaz.

---

## 1. Amaç, kapsam ve değişmez ilkeler

**Amaç:** Dört bağımsız botun (Otoxtra, indtkp-asist, RLS, STR) her birini kolayca kurup güncelleyebildiğimiz, VPS değişiminde veri kaybetmeden taşıyabildiğimiz ve gerektiğinde birbirleriyle kontrollü çalıştırabildiğimiz sürdürülebilir bir altyapı kurmak. İlk hedef: **Otoxtra'yı mevcut işleyişi bozulmadan VPS'ye taşımak.**

**Kapsam (hiçbiri çıkarılamaz):**
1. Otoxtra'nın mevcut hâliyle VPS'ye taşınması ve en az 7 gün gözlemlenmesi.
2. Altyapının sağlamlaştırılması: veri/secret/log/yedek ayrımı, systemd, sürüm dizinli güvenli güncelleme ve geri alma, yedek ve felaket kurtarma.
3. Dosya tabanlı **teslim kutusu** ve **hikâye (story) kuyruğu**.
4. **STR** entegrasyonu.
5. **Reels** altyapısı ve **RLS** entegrasyonu.
6. Diğer botlarla **ortak VPS standardı** (indtkp-asist, RLS, STR).

**Kapsam dışı (bu planda):** Mevcut haber üretim mantığının (puanlama, yazım tonu, kaynak seçimi) yeniden tasarımı, yeni yayın platformları, bot içi refactor.

**Değişmez ilkeler:**
- İ-1 Mevcut çalışan özellikler kaybolmaz, davranışları değişmez (Bölüm 4.2).
- İ-2 Her aşama küçük, ayrı ve geri alınabilir.
- İ-3 Bir seferde **tek görev**. Kapsam dışı refactor yok.
- İ-4 Test edilmeden ve regresyon kontrolü yapılmadan değişiklik yapılmaz. Her görev bağımsız incelemeden geçer.
- İ-5 Secret hiçbir zaman GitHub'a, rapora, loga veya komut geçmişine yazılmaz.
- İ-6 **PR yalnızca «PR oluştur», merge yalnızca «merge et» açık talimatıyla yapılır.**
- İ-7 Veri kaybı riski taşıyan her iş `[V]` ile işaretlenir ve ayrıca denetlenir.
- İ-8 Faz sırası değişmez: önce mevcut hâliyle taşıma ve gözlem, sonra sağlamlaştırma, sonra teslim kutusu/STR, sonra Reels/RLS. Erken refactor ve erken entegrasyon yoktur.
- İ-9 Plan koda aykırı çıkarsa uygulama durur, gerekçeli rapor hazırlanır.
- İ-10 Yayın yapan sistem riske atılmaz: emin olunmayan işlem yapılmaz, güvenli duruş (yayını durdurma) her zaman kabul edilebilir bir sonuçtur.

---

## 2. Çalışma sırası ve kapılar (özet)

| Faz | Ad | Ürün davranışı | Giriş kapısı | Çıkış kapısı |
|---|---|---|---|---|
| **0** | Hazırlık ve doğrulama | Değişmez, kod yok | Bu planın onayı | Envanter, baz çizgi, çalıştırıcı envanteri, yeniden deneme raporu onaylı; D-01, D-02 kararları verilmiş |
| **1** | Mevcut hâliyle taşıma + **≥ 7 gün gözlem** | Değişmez. Yalnızca sunucu betikleri ve izleme araçları | Faz 0 çıkışı | Test VPS'inde Faz 1 testleri geçti, KP-1 kesim yapıldı, 7 gün gözlem eşikleri sağlandı (Bölüm 12), yazılı onay |
| **2** | Altyapı sağlamlaştırma | Değişmez (OTX-210 hariç, ayrıca onaylı) | Faz 1 çıkışı + OTX-111..115 incelenmiş | Faz 2 Ubuntu testleri ve DR tatbikatı geçti, yazılı onay |
| **3** | Teslim kutusu + STR/hikâye | Yeni özellik, bayrakla kapalı başlar | Faz 2 çıkışı | 72 sa kuru gözlem, açık mod canary, yazılı onay |
| **4** | Reels + RLS | Yeni özellik, bayrakla kapalı başlar | Faz 3 çıkışı + REL-000 onayı | Reels canary ve gözlem, yazılı onay |
| **5** | Ortak VPS standardı, diğer botlar | Diğer botların kendi planları | Faz 2 çıkışı (standart), ilgili bot planları | Standart belge onaylı |

**Kural:** Önceki fazın çıkış kapısı ve yazılı onay olmadan sonraki faz başlamaz. **İstisna:** Güvence testleri (OTX-111..115) yalnızca test eklediği için Faz 1 gözlemi sırasında **paralel** yürüyebilir. Faz 5'in standart belgesi (STD-001) Faz 2 çıkışından sonra yazılır.

---

## 3. Repo envanteri ve varlık durumu

### 3.1 İlke
Plan, bir betiğin, aracın veya modülün var olduğunu **varsaymaz**. Her varlık etiketlidir. Her görev kartı «Varlık doğrulaması» ile başlar: kartın dayandığı her `[VAR]` varlığın baz commit'te gerçekten bulunduğunu ajan kendisi doğrular. Yoksa **durur**. Bu envanter OTX-000 ile yeni depoda yeniden doğrulanır (kod yeni bir hesaba/depoya taşınırsa baz sha'nın aynı olduğu da kanıtlanır).

### 3.2 Envanter (baz `2d967e9`, salt okunur inceleme, 2026-11-26)

| Varlık | Durum | Not |
|---|---|---|
| `core/runner.py` (saat kapısı, kilit, 35 dk zaman aşımı, Telegram bildirimi, `--bildir`, log dosyası) | `[VAR@2d967e9]` | Kilit: `data/.calisiyor.lock` |
| `core/env_loader.py`, `config/runtime.env`, `.env.ornek` | `[VAR@2d967e9]` | |
| `sunucu/kur.sh` (100 satır), `calistir.sh` (40), `yedek.sh` (51), `geri_yukle.sh` (44), `adres_degistir.sh` (12), `REHBER.md` | `[VAR@2d967e9]` | Betikler **gerçek bir Ubuntu'da hiç çalıştırılmadı** `[DOĞRULANMADI]`. Kurulum zamanlayıcısı cron |
| `sunucu/baslangic/` (4 durum dosyası) | `[VAR@2d967e9]` | 23 Kasım anlık görüntüsü |
| `tests/` 5 dosya, **112 test** | `[VAR@2d967e9]` | `test_fetch_resilience`, `test_image_search`, `test_runner`, `test_safety_net`, `test_writer_tone` |
| `tools/diagnose_article_image.py` | `[VAR@2d967e9]` | |
| `requirements.txt` | `[VAR@2d967e9]` | 9 paket, hepsi `>=`; **kilit dosyası yok** |
| `docs/` klasörü | `[YOK]` | Bu belge ilk dosyadır |
| `.github/`, `cloudflare/` | `[YOK]` | Bilinçli silindi (PR #55). Diğer dallarda (`arena/*`, `mainbackup-*`) kalmış olabilir `[DOĞRULANMADI]` |
| `core/kontrol.py`, `tools/olcum.py`, `core/paths.py`, systemd birimleri, `sunucu/surum.sh`, `otoxtra` komutu, yedek v2 / MANIFEST, geri yükleme provası, `requirements.lock`, olay günlüğü, `core/teslim/*`, `tools/teslim_uret.py`, kurtarma kitabı | `[YOK]` `[PLANLI]` | Bu belgenin görevleri |
| **indtkp-asist** | Repoda VPS için yalnızca `deploy/telegram-filter.service`. Kurulum, güncelleme, yedek betiği `[YOK]`. Durum `config.json` git ile depoya yazılıyor | Sunucudaki gerçek düzen `[DOĞRULANMADI]` (D-15) |
| **rlstg-asist** | Actions + Cloudflare webhook yapısı. VPS yapısı `[YOK]`. RLS ve STR'nin ayrı mı aynı repoda mı çalıştığı `[DOĞRULANMADI]` | STR-001, RLS-001 |

### 3.3 Koddan doğrulanmış kusurlar ve boşluklar

| Kod | Bulgu | Etki | Çözüm görevi |
|---|---|---|---|
| K-1 | `sunucu/calistir.sh` kodu, çalışan bir runner olup olmadığına **bakmadan** `git merge` ile günceller. Python modülleri tembel içe aktarıldığı için çalışan bir süreç yarı eski yarı yeni kodla koşabilir | Rastgele çökme, bozuk paylaşım | OTX-104 (Faz 1), kalıcı çözüm OTX-205 |
| K-2 | `geri_yukle.sh` ve `yedek.sh` çalışma kilidi almıyor, zamanlayıcıyı durdurmuyor. Geri yükleme çalışan bota veri ezebilir, yedek dosyalar arası **tutarsız** anlık görüntü alabilir | Veri bozulması, sessiz tutarsızlık | OTX-105, OTX-208 |
| K-3 | `platforms/facebook.py::_post_with_retry` yayın isteğini **zaman aşımı ve bağlantı hatasında yeniden deniyor**. Facebook isteği kabul etmiş ama yanıt gelmemişse mükerrer paylaşım olur. Bu risk **bugün** mevcut. Instagram story yayın isteğinin yeniden deneme davranışı `[DOĞRULANMADI]` | Çift paylaşım | OTX-003 (analiz), OTX-114 (kayıt), OTX-210 (düzeltme, ayrı onay) |
| K-4 | Bağımlılıklar sabit değil (`>=`) | Felaket kurtarmada farklı sürüm, farklı davranış | OTX-207 |
| K-5 | Yedek şifreleme `openssl enc` CBC: bütünlük doğrulaması yok. Yedek şifresi `.env` içinde (arşivin içinde de) | Bozulma/müdahale geç fark edilir, kayıp şifre = kayıp yedek | D-05, OTX-208 |
| K-6 | `posted_news.json` yazıları (`title, url, topic_fingerprint, source, score, hook, fb_post_id, image_source, image_count, posted_at, trend_count`) **story'yi ve Telegram öncelikli paylaşımı ayrı alanla kaydetmiyor** | Ölçüm güvenilir değil, 7 gün gözlem kanıtı eksik | OTX-102 (günlük/kayıt tabanlı ölçüm), OTX-203 (olay günlüğü) |
| K-7 | Test kapsamı: orchestrator, publisher, telegram, state_manager **testsiz** | «Testler gerçek davranışı korusun» şartı sağlanamaz | OTX-111..115 |
| K-8 | Yol üretimi 8 yerde dağınık; `data/telegram_media/` gerçekten var (geçici, çalışma sonunda siliniyor) | Veri ayrımı zor, yedeğe girmemeli | OTX-201, OTX-208 |
| K-9 | Mevcut GitHub hesabı kısıtlı: repolar anonim erişime kapalı | Sunucu kod çekemeyebilir | D-01, `YEDEK_KOD_ADRESI`, DR |
| K-10 | Yayın yapabilen **eski çalıştırıcılar** (Actions'ın diğer dallardaki workflow'ları, Cloudflare'de kurulu Worker, eski modem/PC) hâlâ var olabilir | Kesimde çift yayın | OTX-002, KP-1 |
| K-11 | `yedek.sh` her gün 03:30'da çalışır, runner kilidini beklemez. `calistir.sh` ile aynı kilit kuralına tabi değil | Yedek-çalışma yarışı | OTX-105, OTX-208 |

---

## 4. Mevcut mimari ve korunacak davranışlar

### 4.1 Akış özeti `[VAR@2d967e9]`
Saatlik çalışma: `core/runner.py` → `core/orchestrator.py`. (Eski plan metni; B-06 ile Telegram içerik girişi kapsam dışıdır, kuyruk ve öncelikli paylaşım yoktur.) Sıra: haftalık rapor, günlük limit ve minimum aralık kontrolü, pipeline aşamaları `fetch → score → write → image → publish`. Yayın yerleri: Facebook sayfası, Threads, Instagram/Facebook Story (haber kartı). Reels **yok**. Telegram yalnızca operasyonel kanaldır (bildirim, `/guncelle`, `/geri_al`, `/surum`, `/yardim`); fotoğraf ve açıklama içerik olarak alınmaz, kuyruğa girmez.

### 4.2 Korunacak davranışlar (B-kodları)

| Kod | Davranış |
|---|---|
| B-01 | `posting.target_hours_tr` dışındaki saatte çalışma atlanır (çıkış 0). `--simdi` kapıyı atlar |
| B-02 | Aynı anda ikinci çalışma kilitle atlanır (çıkış 0) |
| B-03 | 35 dk zaman aşımı: durdurulur, Telegram bildirimi, çıkış 124. `BotTimeout` `BaseException` |
| B-04 | Hata/zaman aşımında Telegram bildirimi («Paylaşım yapılmadı. Sebep: …»), `--bildir` |
| B-05 | `posted_news.json` şeması (`posts, daily_counts, last_check_time, stats, shared_variant_cooldowns`), günlük limit, minimum aralık, atomik yazım |
| B-06 | **Telegram'ın rolü (2026-11-28, sahip onayı; PR #5 ile netleştirildi).** Otoxtra bir haber üretim ve otomatik yayın botudur: haber toplama → aşamalı AI değerlendirme → puanlama ve eleme → haber yazımı → görsel hazırlama → Instagram/Facebook/Threads yayını. Bu iş akışı kararın kapsamında **değildir** ve değiştirilmez. Kapsam yalnızca **Telegram kanalına** aittir: Telegram bu aşamada yalnızca operasyonel kanaldır (`/guncelle`, `/geri_al`, `/surum`, `/yardim`, çalışma ve hata bildirimleri, durum sorguları). Telegram'dan gelen fotoğraf ve açıklamalar haber üretim akışını tetiklemez, içerik kuyruğuna alınmaz ve otomatik yayınlanmaz; yeni bir Telegram içerik alma sistemi eklenmez. Eski ana koddaki içerik yardımcıları (`consume_pending_shareable_content` vb.) çağrılmıyor; mevcut testleri nedeniyle silinmedi. **Gelecek plan (kapsam dışı):** Otoxtra'ya iki yan bot eklenmesi planlanıyor, Otoxtra ana işlem botu olacak; bu PR'da yeni entegrasyon veya altyapı yoktur. |
| B-07 | Pipeline sırası ve soft-skip nedenleri, `_send_no_share_report` |
| B-08 | AI model yedek zinciri (Gemini → Groq → OpenRouter → HuggingFace), düşünme ayarları, zaman aşımları |
| B-09 | Görsel zinciri: haber görseli (vision) → akıllı arama (+soft-accept) → AI URL → başlık kartı. `MAX_IMAGES_PER_NEWS=1` |
| B-10 | Yazı tonu ve kural denetimleri (`tests/test_writer_tone.py`) |
| B-11 | Yayın: Facebook, Threads, Instagram/Facebook Story, görsel yükleme yedek zinciri. **Mevcut yeniden deneme davranışı (K-3) OTX-210 onaylanana kadar aynen kalır.** Sahip kararı (2026-11-28): mükerrer yayın riski **yalnızca OTX-210 kapsamında** ele alınır; o kart onaylanana kadar yayın kodu değiştirilmez. |
| B-12 | Haftalık rapor ve token süresi satırı |
| B-13 | Yedek: AES-256 şifreli, doğrulanmış, son 7, Telegram'a gönderim. Geri yükleme **v1 yedekleri** açabilir |
| B-14 | Güncelleme: testten geçmeyen sürüm uygulanmaz, bozuk sürüm tekrar denenmez |
| B-15 | `save_json` atomik yazım (geçici dosya + `os.replace`) |
| B-16 | Test bayrakları: `--tum-test`, `--kayit-yok`, `--gecikme-yok` vb., rastgele gecikme |

---

## 5. Kalıcı veri, secret ve veri taşıma protokolü

### 5.1 Veri sınıfları

| Veri | Bugünkü konum | Sınıf | Kaybolursa |
|---|---|---|---|
| Secret (`.env`) | `<kod>/.env` | **KRİTİK** | Bot çalışmaz, FB/IG/Threads token yenilenmesi gerekir |
| `posted_news.json` | `data/` | **KRİTİK** | Eski haberler tekrar paylaşılabilir, günlük sayaç sıfırlanır |
| `telegram_updates_state.json` | `data/` | **KRİTİK** | Bekleyen Telegram içerikleri kaybolur, eski güncellemeler yeniden işlenebilir |
| Teslim defteri, teslim paketleri (Faz 3) | `teslim/` | **KRİTİK** | Mükerrer yayın, içerik kaybı (üreticiden yeniden üretilemeyebilir) |
| `nitter_health.json` | `data/` | Yeniden üretilebilir | Öğrenilen sağlık durumu sıfırlanır |
| `queue/pipeline.json` | `queue/` | Geçici | Bir sonraki çalışmada yeniden oluşur |
| `telegram_media/` | `data/` | Geçici (**yedeğe girmez**) | Etki yok |
| Loglar, yedekler | `logs/`, `backups/` | Geçici / yedek | Tanılama kaybı |

### 5.2 Tek yazıcı kuralı
Kalıcı veriyi **aynı anda yalnızca tek sunucuda tek süreç** yazar. Yazıcı: zamanlayıcı + runner kilidi. Taşıma, geri yükleme ve kesim sırasında bir «yazıcı yok» penceresi bilinçli olarak açılır ve kapanışı kanıtlanır.

### 5.3 Veri Taşıma Protokolü (VTP)
OTX-202 (düzen taşıma), KP-1, KP-2 ve DR geri yüklemesi bu protokolü kullanır. Her adım idempotenttir. İlerleme `.tasima_durum` dosyasında (`basladi → dondu → kopyalandi → dogrulandi → etkin`) tutulur. Kesinti (yeniden başlatma, ağ kopması, elle durdurma) sonrası **en son tamamlanan adımdan** devam edilir, baştan başlanmaz.

1. **Dondur:** Zamanlayıcıyı durdur ve **maskele** (yeniden başlamasın). Çalışan süreç olmadığını kanıtla (runner kilidi alınabiliyor). Kanıt çıktısı kaydedilir.
2. **Anlık görüntü:** Kaynak veri için sha256 manifesti ve kayıt sayıları (`posts` sayısı, `last_update_id`, `last_check_time`) çıkarılır.
3. **Kopyala:** **Kopyalama** yapılır (`cp -a`), taşıma (`mv`) yapılmaz. Kaynağa yazılmaz.
4. **Doğrula:** Dosya bazlı sha256 eşitliği, JSON dosyaları `json.load` ile geçerli, kayıt sayıları eşit.
5. **Etkinleştir:** Yeni yol/sunucu yapılandırması yazılır.
6. **Doğrula (çalışma):** `kontrol` + `--tum-test` yeni yerde geçmeli.
7. **Yazıcıyı aç:** Yalnızca 4. ve 6. adımlar geçtiyse.
8. **Eski veri 7 gün korunur**, silinmez. Silme ayrı onay ve ayrı görevdir.

**Çakışma (split-brain):** İki tarafta da yeni kayıt varsa **otomatik birleştirme yapılmaz.** Kayıt zaman damgaları ve sayıları karşılaştırılır, güncel olan seçilir, karar insana sorulur. **Yarım işlem:** `.tasima_durum` hangi adımda kaldığını söyler. Doğrulanmamış bir kopya asla etkinleştirilmez. **Geri dönüş:** Eski veri dokunulmamış olduğu için eski düzene dönülür. Yeni düzende kesimden sonra yazılmış kayıt varsa **ters kopyalama** önce eski veriyi `*.geri_al_oncesi` olarak saklayarak ve insan onayıyla yapılır.

---

## 6. Hedef mimari (Faz 2 sonu) ve ortak VPS standardı

### 6.1 Sunucu düzeni

| Ne | Yol | Sahip / izin |
|---|---|---|
| Kod sürümleri | `/opt/otomasyon/otoxtra/{surumler/<sha>, guncel, onceki, venvler/<req-sha>}` | root yazar, servis salt okur |
| Veri (kalıcı) | `/var/lib/otomasyon/otoxtra/` | `otoxtra` |
| Secret | `/etc/otomasyon/otoxtra.env` | `root:otoxtra`, 640 |
| Yol değişkenleri (secret değil) | `/etc/otomasyon/otoxtra-yollar.env` | `root:root`, 644 |
| Günlükler | `/var/log/otomasyon/otoxtra/` (+ journald) | `otoxtra` |
| Yedekler | `/var/backups/otomasyon/otoxtra/` | `otoxtra`, 700 |
| Teslim kutusu (ortak, Faz 3) | `/var/lib/otomasyon/teslim/` | grup `otomasyon-teslim`, setgid |

Her bot ayrı Linux kullanıcısıyla çalışır (`otoxtra`, `str`, `rls`, `indtkp`). **Faz 1'de bugünkü düzen korunur** (`/home/otoxtra/otoxtra-bot/…`); bu düzene geçiş Faz 2'dedir (OTX-201, OTX-202).

### 6.2 Çalışma tipleri (ortak standart ikisini de kapsar)
- **A. Periyodik iş (oneshot + timer):** Otoxtra. Saat başı tetiklenir, iş bitince süreç kapanır. Kilit, zaman aşımı, bildirim runner'dadır.
- **B. Sürekli servis (`Restart=always`):** indtkp-asist. Otoxtra'ya **kopyalanmaz**.
- **C. Olay/webhook:** rlstg-asist'in Telegram girişi `[DOĞRULANMADI]` (RLS-001/STR-001).
Ortak olan: dizin düzeni, env dosyası, bot başına kullanıcı, yedek ve geri yükleme sözleşmesi, güncelleme/geri alma arayüzü, `otomasyon <bot> <komut>` yönetim komutu (STD-004).

### 6.3 systemd çalışma modeli (Faz 2, OTX-204)
`otoxtra.service` (`Type=oneshot`) + `otoxtra.timer` (saat başı, `Persistent=true`). Hedef saat kararı yalnızca runner'da kalır (`posting.target_hours_tr`, B-01). `TimeoutStartSec` runner'ın 35 dk sınırından büyüktür. Sertleştirme: `NoNewPrivileges`, `ProtectSystem=strict`, `PrivateTmp`, yalnızca gereken dizinlere yazma. `OnFailure` ile Telegram bildirimi. Zamanlayıcı geçişinde cron ve timer birlikte aktif kalamaz (kanıtlanır).

### 6.4 Güncelleme ve geri alma (çalışan sürüm sabit kalır)
**İlke:** Çalışan bir süreç, ömrü boyunca **tek bir sürümün** kodunu kullanır.

- **Güncel karar (PR #5):** Otomatik güncelleme **tamamen kaldırıldı** (saatlik güncelleme yok, `calistir.sh` git işlemi yapmaz). Güncelleme yalnızca Telegram `/guncelle` ile manuel başlar; `/geri_al` önceki sürüme döner. Telegram `getUpdates` tek tüketici (`otoxtra-ops.service`) olarak yeniden tasarlandı.
- **Faz 1 (geçici kural, tarihçe):** K-1 giderilene kadar otomatik güncelleme **kapalıdır**. Güncelleme yalnızca insanın elle başlattığı, çalışma olmadığı doğrulanmış bir işlemdir. K-1, OTX-104 ile düzeltilir (güncelleme yalnızca runner kilidi alınabiliyorsa yapılır, kilit tutulurken değil `exec` öncesi bırakılır).
- **Faz 2 (kalıcı):** Her sürüm `surumler/<sha>/` içinde değişmez bir dizindir. `guncel` bağlantısı **atomik** değiştirilir. Süreç başlarken `realpath` ile **gerçek sürüm dizinini çözer** ve `cwd`/`PYTHONPATH`'i o gerçek yola sabitler. Böylece bağlantı değişse de çalışan süreç sonradan yeni sürümden modül yüklemez. Sürüm başına `venv` yerine `requirements` özetli ortak venv kullanılır.
- **Durum şeması uyumu:** Durum dosyalarında yeni alan ekleme geriye uyumludur. Sürüm N+1'in yazdığı durum, sürüm N tarafından **okunabilmelidir** (rollback testi: eski kod + yeni durum). Şema bozan değişiklik ayrı major onayı ister.
- **Rollback:** `guncel` ↔ `onceki` takası, git ve ağ gerektirmez. Otomatik geri alma: güncellemeden sonra ardışık 2 çalışmanın hata koduyla bitmesi (skip ve limit çıkışları hata sayılmaz). Bozuk sürüm işaretlenir, aynı sha tekrar denenmez (B-14).
- **Veri geri alma ayrıdır:** Kod geri alınınca veri geri alınmaz. Veri geri yükleme yalnızca Bölüm 6.5 prosedürüyle ve insan onayıyla yapılır.

### 6.5 Yedek, geri yükleme ve GitHub'sız felaket kurtarma (DR)
**Yedek içeriği (v2):** secret, veri dizini (**`telegram_media/` hariç**), queue, **kod anlık görüntüsü**, `surum.txt` (sha), `requirements.lock`, `MANIFEST.json` (her dosya için yol, sha256, bayt, `format_surumu`).
**Tutarlılık:** Yedek, runner kilidi **alınarak** (alınamazsa sonra tekrar denenerek) çıkarılır. Çalışma sırasında yarım anlık görüntü alınmaz (K-2, K-11).
**Şifreleme:** Mevcut parametreler (v1 uyumu) korunur. Bütünlük korumalı yönteme geçiş D-05'e bağlıdır. MANIFEST doğrulaması her durumda zorunludur.
**İkinci hedef:** Telegram **tek başına yedek garantisi değildir.** Telegram'dan başka en az bir harici kopya gerekir (D-06): en azından haftalık elle indirme rutini (runbook), sonra otomatik harici hedef.
**Güvenli geri yükleme:** (1) zamanlayıcıyı durdur, çalışma yok kanıtı, kilidi tut; (2) arşivi **geçici dizine** aç, her üye için mutlak yol, `..`, sembolik/sert bağlantı, aygıt dosyası reddi; (3) MANIFEST sha256 doğrula, JSON dosyalarını `json.load` ile doğrula; (4) mevcut veriyi `geri_yukleme_oncesi_*` altına kopyala; (5) uygula, izinleri ayarla (`.env` 600/640); (6) `kontrol` + `--tum-test`; (7) ancak sonra zamanlayıcıyı aç. Doğrulama başarısızsa **hiçbir şey uygulanmaz.**
**GitHub'sız DR:** (a) yedek kod anlık görüntüsü içerir; (b) bağımlılıklar `requirements.lock` ile sabit; (c) **Kurtarma Kitabı** (çevrimdışı çalışan, adım adım) hazırdır; (d) yedek parolası sunucudan **bağımsız** (kullanıcının notunda) saklanır; (e) **DR tatbikatı** düzenli yapılır: GitHub erişimi kapalıymış gibi boş VPS'e yalnızca yedek dosyasıyla kurulum (OPS-201, T-DR). **Hedefler (öneri, D-14):** RPO ≤ 24 saat, RTO ≤ 2 saat.

---

## 7. Kesim protokolleri: çift yayını engelleme

**Amaç:** Hiçbir anda iki ortamın aynı hesaba yayın yapabilmesini imkânsız kılmak.

### 7.1 Yayın yapabilen tüm çalıştırıcıların envanteri (OTX-002)
Her kesimden önce şu liste tek tek «kapalı, kanıtı şu» diye doldurulur: GitHub Actions (`schedule` ve `workflow_dispatch`, **tüm dallar** dahil), Cloudflare Worker ve cron tetikleyicisi (hesapta kurulu hâliyle), eski modem/Keenetic, kişisel bilgisayarlar, **test VPS**, eski VPS. Secret'ın bulunduğu her yer (GitHub Secrets, Cloudflare ortam değişkenleri) listelenir. Bir çalıştırıcı silinemiyorsa **secret'ı oradan kaldırılır.**

### 7.2 Tasarım ilkeleri
- **Önce keser, sonra bağlarsın (break-before-make):** Eski ortam kapanır ve **kanıtlanır**, ancak sonra yenisi açılır.
- **Test ortamı yayın yapamaz:** Test VPS'ine FB/Threads/IG yayın token'ları **hiç konmaz** (veya sahte konur). `--tum-test` yanında yapısal engel.
- **Sessiz pencere:** Kesim, hedef saatler dışında yapılır (şu an 21:00–05:59 TR arası; bir sonraki hedef saat 06:00).
- **Kanıt kaydı:** Her kritik adımın komut çıktısı rapora eklenir.

### 7.3 KP-1: İlk geçiş (GitHub Actions dönemi → VPS)
1. OTX-002 envanteri tamam: Actions (tüm dallar) kapalı, Cloudflare Worker silinmiş veya secret'sız, GitHub Secrets silinmiş.
2. Test VPS'inde Faz 1 testleri geçti (yayın yeteneği olmayan ortamda, OPS-101).
3. Üretim VPS'inde temiz kurulum, **zamanlayıcı kapalı**, secret'lar yerinde.
4. Durum dosyaları `sunucu/baslangic` yerine **son bilinen gerçek durumdan** alınır (VTP adım 2-4). Baz: `posted_news.json` son kayıt 2026-11-23.
5. `kontrol` (4 seviye) + `--tum-test` tam çalıştırma, çıktı incelenir.
6. Sessiz pencerede zamanlayıcıyı aç. Bir sonraki hedef saatteki ilk gerçek çalışma **izlenir** (insan hazır).
7. İlk 3 çalışma boyunca: çift paylaşım, hata, zaman aşımı kontrolü.

### 7.4 KP-2: VPS → VPS
1. Yeni VPS'te temiz kurulum, zamanlayıcı **kapalı** (T1). Yedekten geri yükleme provası (T8, T-DR).
2. **Sessiz pencere** başlar. Eski sunucuda zamanlayıcıyı **durdur ve maskele** (`systemctl disable --now`, `mask` ya da cron dosyasını kaldır). Çalışan süreç yok kanıtı (kilit alınabilir, `pgrep` boş).
3. Eski sunucuda **taze yedek** al ve doğrula (MANIFEST). İndir, yeni sunucuya yükle.
4. Yeni sunucuda geri yükleme (Bölüm 6.5) ve VTP adım 4 (kayıt sayıları eşit).
5. `kontrol` + `--tum-test` yeni sunucuda temiz.
6. **Eski sunucudan secret'ı kaldır** (`.env` güvenli silme) ve sunucuyu kapat. Kapanma kanıtı alınır.
7. Yeni sunucuda zamanlayıcıyı aç, ilk gerçek çalışmayı izle.
8. Eski sunucu veriyle birlikte **7 gün kapalı bekler**, sonra silinir (ayrı onay).
**Eski sunucu açık kalamaz.** Geri dönüş gerekirse önce yeni sunucu aynı protokolle kapatılır.

### 7.5 Çift yayın tespiti ve acil müdahale
- **Tespit:** Olay günlüğü (OTX-203) ve ölçüm aracı (OTX-102) aynı `url`/`topic_fingerprint` için iki yayın kaydını **alarm** olarak işaretler. Faz 1'de elle kontrol: her çalışma sonrası Facebook sayfası ve `posted_news.json` karşılaştırması.
- **Acil durdurma:** Tek komut (Faz 1: zamanlayıcıyı kapat; Faz 2: `otoxtra kapat`). Bir ortamın kimliği belirsizse **iki ortam da** durdurulur.
- **İsteğe bağlı sert koruma (D-07, OTX-211):** Yerel «yayın kapısı» işareti. Ortamlar arası koordinasyon sağlamaz, ancak kapatılmış ortamın yanlışlıkla yeniden başlamasını engeller.

---

## 8. Teslim kutusu sözleşmesi (bağlayıcı kurallar, v1.1)

Ajanlar bu bölümü değiştiremez. Çelişki veya boşluk durumunda DUR.

**v1 → v1.1 farkları:** (1) tüketici durumu `.durum/` altında, kilitler `.kilitler/` altında (paket klasörü tüketici için salt okunur); (2) durum makinesi tamamlandı (`iptal`, `karantina`, doğrulama sırası düzeltildi); (3) **üç ayrı kimlik** (`paket_id`, `uretici_anahtari`, `icerik_anahtari`); (4) hedef dizine `mkdir` + `rename` ile ezmesiz taşıma; (5) JSONL onarımı ve satır sağlama toplamı; (6) medya kopyalayarak doğrulama (TOCTOU); (7) belirsiz yayın için sınıflandırma ve **otomatik tekrar yasağı**.

### 8.1 Dizin düzeni ve dosya sistemi
`<TESLIM>/<tur>/{.hazirlik, gelen, isleniyor, yayinlandi, hatali, karantina, iptal, .durum, .kilitler}`. `<TESLIM>` = `OTOXTRA_TESLIM_DIZINI` (varsayılan `/var/lib/otomasyon/teslim`). `tur` = `story` veya `reels` (Faz 3'te yalnızca `story` işlenir). **Hepsi aynı dosya sisteminde ve bağlama noktasında olmak zorundadır** (`st_dev` eşit). Ağ dosya sistemi (NFS vb.) desteklenmez. Her çalışma başında kontrol edilir, değilse teslim aşaması çalışmaz.

### 8.2 Durum makinesi (izinli geçişler, **başka geçiş yok**)

| Geçiş | Kim | Koşul |
|---|---|---|
| `.hazirlik` → `gelen` | üretici | Paket tamamen yazılmış, `fsync` yapılmış |
| `gelen` → `isleniyor` | tüketici | Kilit alınmış (8.4). **Sahiplenme** her işlemden önce gelir |
| `isleniyor` → `karantina` | tüketici | Doğrulama hatası (deterministik, otomatik tekrar yok) |
| `isleniyor` → `yayinlandi` | tüketici | Tüm hedeflerde **kesin** yayın kimliği var |
| `isleniyor` → `yayinlandi` (`tekrar_atlandi`) | tüketici | `icerik_anahtari` politikası gereği yayınlanmadı (8.5) |
| `isleniyor` → `gelen` | tüketici | Kesin yayınlanmadı, yeniden deneme hakkı var (`deneme+1`, `sonraki_deneme`) |
| `isleniyor` → `hatali` | tüketici | Deneme sınırı, süresi doldu, **belirsiz yayın** |
| `gelen`/`hatali`/`karantina` → `iptal` | **yalnızca insan** | Komutla, onayla |
| `hatali` → `gelen` | **yalnızca insan** | `yeniden-dene` komutu (belirsizse önce platformda doğrulama) |
| `karantina` → `gelen` | **yalnızca insan** | Üretici düzeltmiş paketi yeni `paket_id` ile yeniden teslim eder, eski paket `iptal` olur |
| `.hazirlik` → `iptal` | **yalnızca insan** (bakım) | 24 saati geçmiş yarım paket (OTX-310) |
`yayinlandi` ve `iptal` **sonlu** durumlardır. Her geçişte defter olayı yazılır. **Silme bu fazda yoktur.**

### 8.3 Atomik taşıma ve yarışlar
- Yalnızca `os.rename` (aynı dosya sistemi). `shutil.move`, kopyala-sil yasak.
- **Ezmesiz taşıma:** POSIX'te `rename` boş bir hedef dizini sessizce ezer. Bu yüzden hedef için önce `os.mkdir(hedef)` (atomik, varsa hata verir) yapılır, sonra `rename(kaynak, hedef)` bu boş dizin üzerine uygulanır. `mkdir` hata verirse taşıma **iptal** edilir. Bu davranış test edilir.
- `EXDEV` (farklı dosya sistemi) hatası kesin hata sayılır, yeniden denenmez.
- Üretici, paketin tüm dosyalarını ve dizinini `fsync` eder, **tüm dosya tanıtıcılarını kapatır**, sonra `rename` yapar. Taşıma sonrası hedef üst dizin `fsync` edilir.
- Taşıma sonrası geç yazılan bayt, sha256 doğrulamasıyla yakalanır.
- Tarama sırasında yalnızca `gelen/` listelenir, `.hazirlik/` hiç okunmaz.

### 8.4 Sahiplik ve kilit (yarışsız sıra)
1. `.kilitler/<paket_id>.kilit` üzerinde `flock(LOCK_EX|LOCK_NB)`. Alınamazsa paket atlanır.
2. Kilit **elde tutulurken** `gelen → isleniyor` yapılır. Kaybeden süreç `FileNotFoundError` alır ve geçer.
3. İş bitince geçiş yapılır, kilit bırakılır.
4. **Kurtarma** yalnızca `isleniyor/` altındakilere bakar ve kilidi **alabiliyorsa** (sahibi ölmüş demektir) devam eder.
Kilit paket klasörünün **dışında** olduğu için taşıma ile kilit arasında boşluk yoktur. Runner'ın tek-çalışma kilidi (B-02) ayrıca korunur.

### 8.5 Üç kimlik ve tekilleştirme politikası

| Kimlik | Ne | Kim üretir | Ne için |
|---|---|---|---|
| `paket_id` | Tek bir **teslimatın** kimliği (ULID/UUID, `[0-9A-Za-z-]`, 26-36 karakter) | Üretici | Aynı teslimatın tekrar kutuya girmesini engeller. Aynı `paket_id` ikinci kez kabul edilmez (yok sayılır) |
| `uretici_anahtari` | `kaynak.bot` + `kaynak.kaynak_mesaj_id` | Üretici | Aynı kaynak mesajının üretici tarafından **tekrar işlenip tekrar teslim edilmesini** yakalar. Yeni `paket_id` ile gelse bile **yinelenen teslimat** sayılır, atlanır |
| `icerik_anahtari` | **Yalnızca içeriğin** özeti: sıralı medya sha256 listesi + normalize edilmiş metin | Üretici (tüketici yeniden hesaplar ve **doğrular**) | Aynı fotoğrafın **farklı mesajla** yeniden gönderilmesini yakalar. Kaynak mesaj kimliğini **içermez** |

**İçerik tekrar politikası (varsayılan, D-10):**
- Aynı `icerik_anahtari` kuyrukta (`gelen`/`isleniyor`) varsa: yeni paket `yayinlandi` altına `tekrar_atlandi` olarak alınır, bildirim gider.
- Aynı `icerik_anahtari` `icerik_tekrar_penceresi_gun` (varsayılan **90**) içinde yayınlanmışsa: aynı şekilde atlanır.
- Pencere dışındaysa yeniden kabul edilir.
- Yakın-kopya (algısal özet) bu fazda **yoktur** (kapsam dışı, ileride mevcut `perceptual_hash` yardımcıları değerlendirilebilir).
Tüketici `icerik_anahtari` ve medya sha256'larını **kendisi yeniden hesaplar**, uyuşmazlık `SHA256_UYUSMAZ`/`ICERIK_ANAHTARI_UYUSMAZ` ile karantinadır.

### 8.6 Manifest ve durum dosyası
**Manifest v1 (değişmez, üretici yazar, 0440):** zorunlu `sema_surumu` (1), `paket_id`, `uretici_anahtari`, `icerik_anahtari`, `kaynak` {`bot` (`str`/`rls`), `kaynak_mesaj_id`}, `tur`, `olusturma_zamani` (UTC ISO 8601), `medya[]` {`dosya`, `tur` (`image`/`video`), `sha256`, `bayt`, `genislik`, `yukseklik`, `sure_sn`}; isteğe bağlı `oncelik` (0-9, varsayılan 5), `metin` {`baslik`, `aciklama`}, `yayin_penceresi`, `son_kullanma`, `hedefler`. Bilinmeyen üst düzey alan yok sayılır ve loglanır. Bilinmeyen `sema_surumu` karantinadır (`SEMA_SURUMU`).
**Durum (`.durum/<paket_id>.json`, tüketici yazar, atomik):** `deneme_sayisi`, `sonraki_deneme`, `son_hata`, `sahip` {`pid`, `boot_id`, `baslangic`, `nabiz`}, `platform_kayitlari` {platform → {`kimlik`, `yayin_kimligi`, `zaman`, `sonuc`}}, `gecmis[]`.

### 8.7 Doğrulama ve TOCTOU
**Hata kodları (sabit):** `SEMA_SURUMU`, `ALAN_EKSIK`, `PAKET_ID_GECERSIZ`, `ID_KLASOR_UYUSMAZ`, `YOL_GUVENSIZ`, `SEMBOLIK_BAGLANTI`, `FAZLA_DOSYA`, `EKSIK_DOSYA`, `BOYUT_ASIMI`, `SHA256_UYUSMAZ`, `TUR_UYUSMAZ`, `GORSEL_ACILAMADI`, `ORAN_UYGUN_DEGIL`, `SURESI_DOLMUS`, `METIN_GECERSIZ`, `ICERIK_ANAHTARI_UYUSMAZ`, `ICERIK_TEKRAR`.
**Sıra (sahiplendikten sonra):** şema ve alanlar → `paket_id`/klasör eşleşmesi → dosya adı güvenliği → boyut → sha256 → gerçek tür (dosya imzası, görselde Pillow ile açma, video için `ffprobe`, yoksa video reddi) → oran/çözünürlük → zaman damgası ve `son_kullanma` → metin → tekrar politikası.
**TOCTOU:** Tüketici medyayı **kendi alanına (`.durum/<id>/medya/`) kopyalarken** sha256'yı kopya üzerinden hesaplar ve doğrular. Yayın **yalnızca bu kopyadan** yapılır. Üretici, doğrulamadan sonra kendi dosyasını değiştirse de yayını etkilemez.

### 8.8 Defter (JSONL) ve onarım
`<VERI>/teslim_defteri.jsonl`, yalnızca ekleme. Satır: `{sg, zaman, paket_id, uretici_anahtari, icerik_anahtari, olay, ayrinti}`. `sg` = satır geri kalanının CRC32'si. Olaylar: `alindi`, `dogrulandi`, `karantina`, `yayin_basladi`, `platform_kaydi`, `yayinlandi`, `hata`, `yeniden_deneme`, `kurtarildi`, `belirsiz`, `tekrar_atlandi`, `iptal`, `onarim`.
- **Yazım:** tek `os.write` çağrısı (satır bölünmez), `O_APPEND`, `flock`, `fsync`.
- **Yarım satır onarımı:** Açılışta son bayt `\n` değilse **sonuna ekleme yapılmaz** (iki kaydı birleştirir). Yarım kuyruk `<VERI>/teslim_defteri.onarim/` altına kopyalanır, sonra dosya yalnızca son tam satıra kadar kısaltılır, `onarim` olayı yazılır.
- **Ortada bozuk satır:** `sg` tutmayan satır atlanır, sayılır, loglanır, orijinal dosya korunur. `defter-onar` komutu temiz kopyayı atomik üretir, orijinali bırakır.
- **Kayıp defter:** Defter bozulur veya kaybolursa dizin yapısı ve `.durum/` dosyalarından yeniden kurulur (`defter-yeniden-kur`). Dizin dizini tek başına yetmeyen durumlarda yeni yayın **durdurulur** ve insana sorulur.
- Defter ve `.durum/` yedeğe girer (KRİTİK).

### 8.9 Yayın sonucu sınıflandırması ve belirsiz yayın
**Her platform çağrısı üç sonuçtan birine ayrılır:**
- **KESIN_YAYINLANDI:** Platform başarı ve yayın kimliği döndü.
- **KESIN_YAYINLANMADI:** İstek hiç gönderilmedi (DNS/bağlantı kurulamadı) **veya** platform, hiçbir şeyin yayınlanmadığını belgelenmiş bir hata koduyla bildirdi.
- **BELIRSIZ:** İstek gönderildikten sonra yanıt alınamadı (zaman aşımı, bağlantı kopması), açıklaması garanti vermeyen 5xx/429 yanıtı, ayrıştırılamayan yanıt.
**Kurallar:** (1) Yayın isteğinden **önce** platform kimliği (varsa, ör. kap kimliği) `.durum`'a yazılır, ardından **`yayin_istegi_zamani`** yazılır (istek gönderilmeden hemen önce). İstek zamanı yazılmış ama sonuç yazılmamışsa istek gönderilmiş olabilir ve durum **BELIRSIZ** sayılır. (2) `KESIN_YAYINLANMADI` → yeniden deneme hakkı. (3) `BELIRSIZ` → paket `hatali` (`belirsiz`), **otomatik tekrar yoktur**, Telegram bildirimi gider. (4) Çözüm yalnızca **insanla**: platformda yayını doğrula, ardından `yayinlandi-isaretle` veya `yeniden-dene` komutu. (5) İki aşamalı platformlarda (kap oluştur, yayınla) aynı kap kimliğiyle devam etmek güvenlidir, yeni kap oluşturmak **değildir**. Hangi platform çağrısının hangi sınıfa girdiği OTX-308A raporuyla **kanıtlanır**, tahmin edilmez.

### 8.10 Yeniden deneme, kota, yalıtım, izinler
- **Deneme:** `max_deneme` 3, bekleme 1 sa / 3 sa / 12 sa. Süresi dolan `hatali/suresi_doldu`.
- **Kota ve varsayılanlar** (`config/settings.json` → `teslim`, **proje varsayılanı, platform uyumu doğrulanmadı**, D-09): `max_medya_bayt` 8 MB, oran 9:16 ±%5, `min_genislik` 720, `max_story_gunluk` 2, kutu başına 200 paket, `icerik_tekrar_penceresi_gun` 90. Platform sınırı olarak sabit sayı koda yazılmaz.
- **Yalıtım:** Teslim aşaması haber akışını etkilemez: ayrı `try/except`, 60 sn bütçe, hata yalnızca log/bildirim, çıkış kodu değişmez.
- **İzin modeli:** Her paket klasörü üretici sahipli, 0750, dosyalar 0440. Tüketici paket **içine yazmaz**, yalnızca taşır. Üst dizinler grup `otomasyon-teslim`, 2770.
- **Kapsam dışı (bu fazda):** `yayinlandi/` paketlerinin saklama süresi ve silme (ayrı `[V]` görev), yakın-kopya tespiti, Reels yayını.

---

## 9. Fazlar: hedef, kabul kriterleri, riskler, geri dönüş, onaylar

### Faz 0: Hazırlık ve doğrulama (kod yok)
- **Hedef:** Gerçek durumu kanıtla, plan varsayımlarını doğrula, kesim güvenliğini hazırla.
- **Görevler:** OTX-000, OTX-001, OTX-002, OTX-003.
- **Kabul kriterleri:** (1) Envanter raporu baz sha ile birebir uyumlu, farklar listeli. (2) Baz çizgi: 112 test, iki yöntemle kayıtlı, test adı listesi donmuş. (3) Çalıştırıcı envanterinde **hiçbir satır «bilinmiyor» değil**. (4) Her yayın çağrısı için yeniden deneme sınıfı raporlanmış.
- **Riskler:** R-01 (yeni depoda sha farkı), R-02 (eski çalıştırıcılar), R-03 (K-3).
- **Geri dönüş:** Belge işi, geri dönüş gerekmez.
- **Sizden beklenen onaylar:** Bu planın onayı, D-01 (kod kaynağı), D-02 (VPS ve test VPS'i), D-12 (bağımsız inceleyici), D-13 (ajan PR ayarı).

### Faz 1: Mevcut hâliyle taşıma ve ≥ 7 gün gözlem
- **Hedef:** Otoxtra'yı **davranışı değiştirmeden** VPS'ye taşımak, kanıtlarla gözlemlemek.
- **Görevler:** OTX-101..OTX-106 (araç, belge ve **ön tespitli blocker düzeltmeleri**), OPS-101 (test VPS doğrulaması), OPS-102 (KP-1 kesim), OPS-103 (7 gün gözlem). Paralel güvence: OTX-111..115 (yalnızca test).
- **Kabul kriterleri:** (1) Faz 1 Ubuntu testleri (Bölüm 11) test VPS'inde geçti, raporlar kayıtlı. (2) KP-1 kesim protokolü kanıtlarıyla uygulandı. (3) 7 gün kesintisiz gözlemde Bölüm 12 eşikleri sağlandı. (4) Gözlem sırasında ürün kodu değişmedi (değiştiyse sayaç sıfırlandı). (5) Yedek ve geri yükleme provası geçti.
- **Riskler:** R-02, R-03, R-05 (K-1), R-06 (K-2), R-07 (IP engeli), R-08 (token süresi), R-09 (betikler gerçek Ubuntu'da ilk kez), R-14 (insan hatası).
- **Geri dönüş:** **Eski üretim ortamı yoktur** (Actions kapalı). Geri dönüş = güvenli duruş (zamanlayıcıyı kapat) + düzeltme veya yedekten başka VPS'e kurulum (DR). Veri taşınmasında kaynak veriler dokunulmaz kalır.
- **Sizden beklenen onaylar:** D-03 (otomatik güncelleme kapalı), D-04 (gözlem eşikleri), Faz 1 çıkış onayı (yazılı).

### Faz 2: Altyapı sağlamlaştırma
- **Hedef:** Veri/secret/log/yedek ayrımı, systemd, sürüm dizinli güvenli güncelleme ve geri alma, yedek v2 ve DR, olay günlüğü.
- **Görevler:** OTX-201..OTX-211, OPS-201 (DR tatbikatı), OPS-202 (KP-2 provası).
- **Kabul kriterleri:** (1) Her görev kendi testleriyle ve ilgili Ubuntu testleriyle geçti. (2) Mevcut 112 test + OTX-111..115 testleri **değişmeden** geçiyor, `test_adlari.txt` ile fark yok. (3) Güncelleme sırasında çalışan süreç sabit sürümde kalıyor (T-UPD-RUN). (4) Rollback saniyeler içinde, eski kod + yeni durum uyumlu (T-ROLLBACK-STATE). (5) **GitHub'sız DR tatbikatı** hedef RTO içinde başarılı. (6) 24 saat timer ile kesintisiz çalışma.
- **Riskler:** R-09, R-10 (yol hatası sessizce boş veriye başlama), R-11 (bağımlılık sürümü), R-12 (rollback ve durum uyumsuzluğu), R-13 (veri taşıma).
- **Geri dönüş:** Her görev kendi `git revert` ve anahtarıyla döner (`--zamanlayici=cron`, `OTX_SURUM_MODU=yerinde`, `OTOXTRA_*` değişkenlerini kaldırma, `--geri-al`).
- **Sizden beklenen onaylar:** D-05, D-06, D-07, D-08 (OTX-210 davranış değişikliği), D-14, Faz 2 çıkış onayı.

### Faz 3: Teslim kutusu ve STR/hikâye entegrasyonu
- **Hedef:** Dosya tabanlı teslim kutusu, hikâye kuyruğu, STR'den Otoxtra'ya kontrollü içerik akışı.
- **Görevler:** OTX-301..OTX-310, STR-001..STR-003, OPS-301 (Telegram token ayrımı), OPS-302 (STR canary).
- **Kabul kriterleri:** (1) Sözleşme v1.1 donduruldu. (2) `TESLIM_KUTUSU=kapali` iken davranış **birebir aynı** (golden testler). (3) 72 saat `kuru` gözlem: metrikler etkilenmedi. (4) Çökme/yarış/yarım JSONL/belirsiz yayın testleri geçti (T16..T30). (5) Canary tek paketle, insan onaylı, başarılı veya bilinçli ertelendi. (6) Haber akışı teslim aşaması hatasından etkilenmiyor.
- **Riskler:** R-15 (çift yayın), R-16 (paket kaybı), R-17 (platform sınırları), R-18 (TOCTOU), R-19 (JSONL bozulması).
- **Geri dönüş:** `TESLIM_KUTUSU=kapali` (anında), kod için `git revert`. Paketler silinmez, kutuda kalır.
- **Sizden beklenen onaylar:** D-09, D-10, D-11, sözleşme dondurma onayı, canary onayı, Faz 3 çıkış onayı.

### Faz 4: Reels ve RLS entegrasyonu
- **Hedef:** Reels kuyruğu, gün/saat takvimi, Reels yayıncısı, RLS'den Otoxtra'ya içerik akışı.
- **Görevler:** REL-000, OTX-401..OTX-404, RLS-001..RLS-003, OPS-401 (RLS canary).
- **Kabul kriterleri:** (1) Platform gereksinimleri resmi belgeyle doğrulandı (REL-000). (2) Reels yayını belirsiz-güvenli (8.9). (3) Takvim kuralları testle kanıtlı. (4) Canary ve gözlem geçti. (5) Haber ve story akışları etkilenmedi.
- **Riskler:** R-17, R-20 (video boyutu/disk), R-15.
- **Geri dönüş:** Reels bayrağı kapatılır. Kod için `git revert`.
- **Sizden beklenen onaylar:** Reels gün/saat takvimi, REL-000 raporu, canary, Faz 4 çıkış onayı.

### Faz 5: Ortak VPS standardı ve diğer botlar
- **Hedef:** Otoxtra'dan çıkan standardı belgelemek, indtkp-asist, RLS ve STR'ye uyarlamak.
- **Görevler:** STD-001..STD-004.
- **Kabul kriterleri:** Standart belge onaylı, her bot için ayrı ve bağımsız bir geçiş planı var, `otomasyon` komutu iki çalışma tipini de destekliyor.
- **Riskler:** R-21 (botlar arası bağımlılık), R-22 (indtkp'nin git tabanlı durumu).
- **Geri dönüş:** Her bot kendi planıyla bağımsızdır.
- **Sizden beklenen onaylar:** D-15, standart onayı, her bot planının onayı.

---

## 10. Görev kartları

**Kart biçimi:** `Tür | Etiket | Bağımlı | Korunan davranışlar`; **Varlık doğrulaması**; **Dosyalar** (yalnızca bunlara dokunulur); **Kapsam ve yöntem**; **Dokunulmaz**; **Başarı**; **Testler**; **Geri dönüş**; **İnceleme**; **Geçiş koşulu**. Her kart Bölüm 14 Ortak Kuralları'yla birlikte uygulanır.

### 10.1 Faz 0

#### OTX-000: Repo envanteri doğrulaması
**Belge, salt okunur | Bağımlı: — | Korunan: —**
- **Dosyalar:** yeni `docs/baseline/ENVANTER.md`.
- **Kapsam:** Bölüm 3.2 tablosunun her satırını kullanılacak depoda yeniden doğrula (komut ve ham çıktıyla): `git rev-parse HEAD` = baz sha, `git ls-files`, satır sayıları, `sha256sum` (baz betik özetleri, ilk 16 hane: `adres_degistir.sh 959698bdd9017648`, `calistir.sh 5d6ebf5d1f53a3e4`, `geri_yukle.sh 97247f39558b238b`, `kur.sh c1cd47be804c421c`, `yedek.sh ef7e548a9d50fb44`), `requirements.txt` içeriği, tüm uzak dallarda `.github/workflows` ve `cloudflare` taraması. Planda `[VAR]` yazan ama bulunmayan ya da `[YOK]` yazan ama bulunan her şeyi raporla.
- **Dokunulmaz:** Hiçbir dosya. Sunucuya erişim yok.
- **Başarı:** Tablo ile gerçek durum arasındaki **her fark** listeli.
- **Testler:** Yok (belge). **Geri dönüş:** Dosya silinir.
- **Geçiş:** İnceleyici onayı, fark varsa plan major/minor güncellenir.

#### OTX-001: Baz çizgi sabitleme
**Belge | Bağımlı: OTX-000 | Korunan: tümü**
- **Dosyalar:** yeni `docs/baseline/BAZ_CIZGI.md`, `docs/baseline/test_adlari.txt`, `docs/baseline/ortam.txt`.
- **Kapsam:** Baz sha. Ham çıktılarıyla `python -m pytest -q tests` ve `python -m unittest discover -s tests -p "test_*.py"` (iki yöntemde sayı farkı varsa nedeniyle birlikte raporlanır). Test adlarının **sıralı tam listesi** (112). `tests/` dosyalarının sha256'ları. Python ve işletim sistemi sürümü, `pip freeze`. Test süreleri.
- **Koruma kuralı:** Sonraki **her** görev, `test_adlari.txt` ile karşılaştırır. Adı silinen, değişen veya atlanan (`skip`) test ihlaldir. Yeni testler listeye **eklenir**, mevcutlar değişmez.
- **Etiket:** Baz için git etiketi (`otx-baz-2d967e9`) önerilir, **yalnızca açık talimatla** oluşturulur.
- **Dokunulmaz:** `tests/` ve ürün kodu.
- **Başarı:** İki yöntem aynı sonucu verir, liste tam. **Geri dönüş:** Dosya silinir.
- **Geçiş:** İnceleyici onayı. OTX-111..115 bu çıktıya dayanır.

#### OTX-002: Yayın yapabilen çalıştırıcıların envanteri
**Belge + insan işi | Bağımlı: OTX-000 | Korunan: —**
- **Dosyalar:** yeni `docs/baseline/CALISTIRICI_ENVANTERI.md`.
- **Kapsam:** Bölüm 7.1 listesi. Ajan kısmı: tüm uzak dallarda `.github/workflows` taraması, workflow'ların `schedule`/`workflow_dispatch` tetikleyicileri, GitHub Secrets **isimleri** (değer yok). İnsan kısmı (talimat yazılır): Cloudflare Worker ve cron, eski modem/PC/VPS. Her satır: çalıştırıcı | yayın yapabilir mi | durum | kapatma yöntemi | **kapalı olduğunun kanıtı**.
- **Dokunulmaz:** Hiçbir sistem değişmez, yalnızca envanter.
- **Başarı:** **Hiçbir satır «bilinmiyor» kalmaz** (kalıyorsa insan görevi olarak açılır).
- **Geri dönüş:** Dosya silinir. **Geçiş:** KP-1'den önce tamam ve onaylı.

#### OTX-003: Yayın yolu yeniden deneme ve zaman aşımı envanteri
**Belge, salt okunur analiz | Bağımlı: OTX-000 | Korunan: B-11**
- **Dosyalar:** yeni `docs/baseline/YAYIN_YOLU_DENEME_ENVANTERI.md`.
- **Kapsam:** `platforms/facebook.py` (`_post_with_retry`, `_should_retry_response`, `_RETRY_ATTEMPTS`, `_REQUEST_TIMEOUT`, çağrı noktaları), `platforms/threads.py` ve `threads_api.py`, `platforms/instagram.py` (kap oluşturma, durum sorgusu, yayın isteği), `platforms/telegram.py` gönderimleri. Her çağrı için tablo: ne yayınlar | yeniden deneme var mı | hangi hatada | bekleme | **aynı çağrının tekrarı mükerrer yayın yaratır mı** (evet/hayır/bilinmiyor) | Bölüm 8.9 sınıfı (KESIN_YAYINLANDI/KESIN_YAYINLANMADI/BELIRSIZ) hangi durumda doğar.
- **Dokunulmaz:** Kod. Düzeltme önerisi yazılmaz, yalnızca bulgu.
- **Başarı:** Her yayın çağrısı tabloda, «bilinmiyor» olan her şeyin nedeni yazılı. **Geri dönüş:** Dosya silinir.
- **Geçiş:** İnceleyici onayı. OTX-114 ve OTX-210 bu rapora dayanır.

### 10.2 Faz 1

#### OTX-101: `kontrol` sağlık denetimi (4 seviye, salt okunur)
**Araç | Bağımlı: OTX-001 | Korunan: B-01, B-02 (okur, değiştirmez)**
- **Dosyalar:** yeni `core/kontrol.py`, `sunucu/kontrol.sh` (ince sarmalayıcı), `tests/test_kontrol.py`.
- **Kapsam ve yöntem:** Dört seviye **ayrı satırlar ve ayrı etiketlerle** raporlanır. Bir seviyenin başarısı sonrakinin başarısı sayılmaz.
  - **S1 Yerel sağlık:** Python ≥ 3.10, paket içe aktarma, dizin ve izinler (`.env` 600/640), `.env` zorunlu anahtarların **dolu/boş** olması (değer asla yazılmaz), zamanlayıcı varlığı (cron veya timer, **ikisi birden aktifse uyarı**), disk, saat dilimi, kod sürümü (sha) ve temizliği, son yedek yaşı, `telegram_media` boyutu, kilit durumu.
  - **S2 Ağ erişilebilirliği** (`--ag`): DNS, TCP ve TLS el sıkışması (Telegram, Facebook Graph, Threads, Gemini, Groq, OpenRouter, ayarlardaki Nitter örnekleri). **Yalnızca erişilebilirlik.**
  - **S3 Kimlik ve yetki geçerliliği** (`--kimlik`): yalnızca **salt okunur**, mesaj/yayın göndermeyen çağrılar (Telegram `getMe`, token geçerlilik/süre sorgusu). Değer yazılmaz.
  - **S4 Yayın kanıtı:** «Son başarılı yayın» **yalnızca kayıtlardan** (`posted_news.json` `posted_at`, log) okunur; kayıt yoksa `BILINMIYOR`. **Erişilebilirlik veya token geçerliliği «yayın çalışıyor» anlamına gelmez**, çıktıda bu cümle açıkça yazar. Canlı yayın doğrulaması yalnızca insan onaylı canary'dir.
  - Etiketler: `OK`, `UYARI`, `HATA`, `ATLANDI`, `BILINMIYOR`. Çıkış kodu: 0 / 1 (uyarı veya bilinmiyor) / 2 (hata).
- **Dokunulmaz:** Dosya yazmaz (yalnızca stdout), servis başlatmaz/durdurmaz, mesaj veya yayın göndermez. Yollar bu aşamada mevcut düzenden okunur (`core.paths` geçişi OTX-209).
- **Başarı:** Bozuk kurulumda (eksik anahtar, 777 izin, çift zamanlayıcı) doğru etiket. **«Ağ OK + token geçersiz»** ve **«token OK + yayın kaydı yok»** senaryoları ayrı ayrı doğru raporlanır. Çıktıda secret yok.
- **Testler:** Geçici dizinler, ağ ve kimlik çağrıları sınırda sahte; **secret sızıntı testi** (sahte secret çıktıda yok); seviye karışmama testleri; mutasyon kanıtı.
- **Geri dönüş:** Dosyaları silmek. **İnceleme:** Çıktıda hiçbir secret yok mu, seviyeler karışıyor mu?
- **Geçiş:** Test VPS'inde elle çalıştırılıp çıktısı runbook raporuna eklenir.

#### OTX-102: `olcum` ölçüm aracı (salt okunur, genişletilmiş)
**Araç | Bağımlı: OTX-001 | Korunan: B-05 (okur, yazmaz)**
- **Dosyalar:** yeni `tools/olcum.py`, `tests/test_olcum.py`, `tests/fixtures/posted_news_ornek.json` (anonim), `tests/fixtures/log_ornek.log`.
- **Kapsam ve yöntem:** Veri kaynakları: `posted_news.json` (`posts`, `daily_counts`, `stats.daily_actions`, `stats.weekly` {`actions`, `shares`, `error_total`, `errors`, `skip_total`, `skips`}), `logs/otoxtra.log` ve `logs/cron.log`. **Log satır kalıpları baz koddan çıkarılır ve testle sabitlenir.** Metrikler: (1) günlük çalışma sayısı (başladı / saat dışı atlandı / kilit nedeniyle atlandı), (2) tamamlanan çalışma, (3) **zaman aşımı** (çıkış 124, log), (4) hata kodlu çalışma, (5) **atlama nedenleri dağılımı** (`stats.weekly.skips`), (6) haber paylaşım sayısı, (7) **Telegram öncelikli paylaşım sayısı**, (8) **story sayısı** (FB/IG), (9) platform başına başarı/başarısızlık, (10) `image_source` dağılımı (`no_image` ve `headline_card` ayrı), (11) **mükerrer paylaşım alarmı** (aynı `url` veya `topic_fingerprint` iki kez), (12) token gün sayısı.
  - K-6 gereği (7) ve (8) kayıt yoksa log'dan okunur, o da yoksa **`OLCULEMIYOR`** yazılır. **Sıfır yazılmaz.** Her metrik `kaynak:` etiketiyle (`posted_news`/`log`/`olay`/`yok`) gelir.
  - Seçenekler: `--son N`, `--json`, `--baz <dosya>` (iki dönem karşılaştırma). OTX-203 sonrası olay günlüğünden okur (OTX-209).
- **Dokunulmaz:** Hiçbir veri/log dosyası yazılmaz.
- **Başarı:** Gerçek şemalı örnekte doğru sayılar. Eksik veride çökmez. Story/Telegram için kaynak yoksa `OLCULEMIYOR`.
- **Testler:** Birim, log kalıbı sabitleme, mutasyon kanıtı. **Geri dönüş:** Dosyaları silmek.
- **Geçiş:** Aracın çıktısı Faz 1 gözleminde Bölüm 12 eşiklerine karşı kullanılır.

#### OTX-103: Ubuntu doğrulama, kesim ve DR runbook'u
**Belge | Bağımlı: OTX-001, OTX-002 | Korunan: —**
- **Dosyalar:** yeni `docs/dogrulama/RUNBOOK_FAZ1.md`, `RAPOR_SABLONU.md`, `KESIM_KP1_KP2.md`, `KURTARMA_KITABI.md` (taslak, Faz 2'de DR tatbikatıyla tamamlanır).
- **Kapsam:** Bölüm 11'in Faz 1 testlerinin kopyala-yapıştır adımları, beklenen çıktılar, geçti/kaldı kutuları, kanıt çıktıları. KP-1 ve KP-2 adım adım. Haftalık **harici yedek indirme rutini**. GitHub'sız kurulum adımları. **Faz 1 boyunca otomatik güncellemeyi kapatma adımı** (D-03): kurulumdan sonra zamanlayıcı satırının `calistir.sh` yerine doğrudan `python -m core.runner` çağırması için elle düzenleme.
- **Dokunulmaz:** Betikler ve kod. Runbook mevcut betiği **olduğu gibi** anlatır, çelişki rapor edilir.
- **Başarı:** İnceleyici runbook'u soru sormadan baştan sona uygulayabilir.
- **Geçiş:** İnsan runbook'u test VPS'inde uygular ve doldurulmuş raporu getirir.

#### OTX-104: `calistir.sh` güncelleme–çalışma yarışı düzeltmesi (K-1)
**Betik düzeltme | Etiket: ön tespitli blocker | Bağımlı: OPS-101 (T-UPD-RUN ile kusurun önce yeniden üretilmesi) | Korunan: B-14, B-02**
- **Varlık doğrulaması:** Baz `calistir.sh` runner kilidine bakmadan güncelliyor (40 satır, `git merge --ff-only`).
- **Dosyalar:** `sunucu/calistir.sh`, yeni `tests/test_calistir_guncelleme.py`.
- **Kapsam ve yöntem:** Güncelleme bloğundan önce runner kilit dosyası üzerinde **non-blocking `flock`**. Alınamazsa güncelleme **atlanır** (log), çalışma normal ilerler (runner kendisi atlar). Alınırsa güncelle, **kilidi `exec` öncesi bırak** (kilidi tutarak `exec` edilmez, runner kendi kilidini alamaz). Kilit yolu runner'la **aynı** olmalı.
- **Dokunulmaz:** B-14 (testten geçmeyen uygulanmaz, bozuk sürüm tekrar denenmez), runner davranışı, güncelleme kaynağı sırası.
- **Başarı:** Runner çalışırken `calistir.sh` **kodu değiştirmez**. Runner yokken güncelleme çalışır. Ardışık çağrılar bozulmaz.
- **Testler:** Sahte uzak depo + tutulan kilit; mutasyon kanıtı. Ubuntu: T-UPD-RUN.
- **Geri dönüş:** `git revert`; ayrıca Faz 1'de otomatik güncelleme zaten kapalıdır.
- **Geçiş:** T-UPD-RUN geçti. (Not: PR #5 ile otomatik güncelleme ayrıca tamamen kaldırıldı; açılmayacak, yalnızca manuel `/guncelle` kalır.)

#### OTX-105: Yedek ve geri yükleme güvenlik düzeltmeleri (K-2, K-11) [V]
**Betik düzeltme | Etiket: ön tespitli blocker | Bağımlı: OTX-115 (v1 fixture) | Korunan: B-13, B-05**
- **Varlık doğrulaması:** Baz `yedek.sh` (51 satır) ve `geri_yukle.sh` (44 satır) kilit/zamanlayıcı kontrolü içermiyor.
- **Dosyalar:** `sunucu/yedek.sh`, `sunucu/geri_yukle.sh`, yeni `tests/test_yedek_geri_yukleme.py`.
- **Kapsam ve yöntem:** **Yedek:** runner kilidini non-blocking al. Alınamazsa 15 dk arayla en fazla 3 kez dene, yine alınamazsa Telegram bildirimi ve çıkış. **Yedek biçimi (v1) aynı kalır.** **Geri yükleme:** (1) zamanlayıcı etkinse **reddet**, insan önce durdurur ve `--zamanlayici-durdurdum` ile onaylar (betik kendiliğinden sistem servisini durdurmaz); (2) kilidi tüm işlem boyunca tut; (3) arşivi geçici dizine aç, her üyeyi denetle (mutlak yol, `..`, sembolik/sert bağlantı, aygıt dosyası reddi); (4) JSON durum dosyalarını `json.load` ile doğrula; (5) mevcut veriyi `geri_yukleme_oncesi_*` altına kopyala (mevcut davranış korunur); (6) uygula, `.env` izni 600; (7) çıktıda `kontrol` ve `--tum-test` çalıştırma uyarısı.
- **Dokunulmaz:** v1 arşiv biçimi ve şifreleme, v1 yedeklerin açılması, geri yükleme öncesi kopya.
- **Başarı:** Kilit tutulurken geri yükleme reddedilir. Kötü üyeli arşiv ve geçersiz JSON reddedilir ve **hiçbir şey uygulanmaz**. Çalışma sırasında alınan yedek tutarlıdır.
- **Testler:** Sahte dizinler; kötü arşiv fixture'ları (mutlak yol, `..`, sembolik bağlantı); baz betikle üretilmiş v1 yedek; mutasyon kanıtı. Ubuntu: T8, T9, T-RESTORE-RUN.
- **Geri dönüş:** `git revert`.
- **İnceleme [V]:** Her yazma, ezme, kopyalama adımı satır satır.
- **Geçiş:** Ubuntu testleri geçti.

#### OTX-106: Faz 1 diğer bulgu düzeltmeleri (koşullu)
**Bu kart şimdi verilmez.** OPS-101 raporundaki her **engelleyici** bulgu için başmimar ayrı kart yazar, ayrı onaylanır. Yalnızca canlıya geçişi engelleyen hatalar düzeltilir. Her düzeltme: tek hata, tek dal, yeniden üretme adımları, düzeltme, regresyon testi. **Ürün davranışını değiştiren düzeltme yapılırsa gözlem sayacı sıfırlanır.**

#### OPS-101: Test VPS doğrulaması (insan, runbook)
Yayın token'ı **olmayan** test VPS'inde Faz 1 testleri (Bölüm 11) uygulanır, kanıt çıktıları rapora eklenir. Bulgular OTX-104/105/106'ya girdi olur. **Kabul:** Faz 1 testleri geçti veya bulgular düzeltildi ve yeniden geçti.

#### OPS-102: KP-1 kesim (insan, runbook)
Bölüm 7.3 protokolü. **Kabul:** Her adımın kanıtı kayıtlı, ilk 3 çalışmada çift paylaşım ve hata yok.

#### OPS-103: ≥ 7 gün gözlem (insan + `olcum`)
Bölüm 12 prosedürü. **Kabul:** Eşikler 7 gün kesintisiz sağlandı.

#### Güvence testleri (yalnızca test, Faz 1'de paralel yürüyebilir)
**Ortak ilke (OTX-111..115):** Test, **gerçek ürün fonksiyonlarını** çalıştırır, yalnızca ağ, saat ve disk sınırı sahtelenir. Fixture'lar **gerçek kayıtlardan türetilir** (anonimleştirilmiş `sunucu/baslangic/*.json` kayıtları, gerçek Telegram metin biçimleri). Beklenen değer **bugünkü gerçek çıktıdır**. Ajanın «doğru olmalı» dediği değil. Şüpheli görünen davranış **düzeltilmez, raporlanır**. Her yeni test dosyası mutasyon kanıtı taşır. Ürün koduna dokunulmaz. Test için ürün kodunda diki gerekiyorsa **DUR**. `docs/baseline/test_adlari.txt` korunur, yeni adlar eklenir. Tümü baz commit'te geçer. Faz 2 başlamadan **hepsi** tamamlanmış ve incelenmiş olmalıdır.

**OTX-111: Orchestrator karar akışı.** Dosyalar: `tests/test_orchestrator_flow.py`, `tests/fakes/`. Kapsam: günlük limit, minimum aralık, fetch/score soft-skip, publish skip, `_send_no_share_report` nedenleri, sıra (haftalık rapor → Telegram öncelikli → limit → pipeline). Korunan: B-05, B-06, B-07.

**OTX-112: posted_news ve state.** Dosyalar: `tests/test_posted_news_state.py`, `tests/test_state_manager.py`. Kapsam: kayıt alanları, `daily_counts`, `stats.daily_actions`, haftalık rapor haftada bir, cooldown, `--kayit-yok`, **yazımın yarıda kesilmesinde (`os.replace` öncesi hata) eski dosyanın bozulmaması**, pipeline aşama geçişleri. Korunan: B-05, B-12, B-15, B-16.

**OTX-113: Telegram kuyruğu (tamamlandı, `d1b4119`).** Dosya: `tests/test_telegram_priority.py`. Kapsam: `last_update_id` ilerlemesi, `pending_groups`, medya indirme ve temizliği, kuyruk metni biçimleri (snapshot). Korunan: B-06. **Not:** Kart adı "öncelikli paylaşım" idi; sahip kararı (B-06) gereği Telegram girişi kapalıdır, bu nedenle öncelik sırası değil **mevcut davranış** (orchestrator Telegram içeriğini tüketmez) kaydedildi.

**OTX-114: Publisher ve platform çağrıları.** Dosyalar: `tests/test_publisher_calls.py`, `tests/test_platform_retry_kaydi.py`. Kapsam: Facebook, Threads, story çağrı sırası ve argümanları, görsel yükleme yedek zinciri, **mevcut yeniden deneme davranışının olduğu gibi kaydı** (K-3: zaman aşımında aynı istek tekrarlanır, test bunu **mevcut davranış olarak belgeler**, düzeltmez). OTX-003 raporuyla tutarlı. Korunan: B-11.

**OTX-115: Runner `main()` ve sunucu betikleri.** Dosyalar: `tests/test_runner_main.py`, `tests/test_sunucu_betikleri.py`, `tests/fixtures/yedek_v1.tar.gz.enc` (baz `yedek.sh` ile üretilen, **sahte veri ve sahte parola** içeren). Kapsam: saat kapısı, kilit, zaman aşımı yolu, `--bildir`; betiklerin sahte dizinlerde davranışı (v1 yedeğin açılması, bozuk sürüm geri alma). Korunan: B-01..B-04, B-13, B-14.

### 10.3 Faz 2: Altyapı sağlamlaştırma

**Faz 2'ye giriş:** Faz 1 çıkış onayı + OTX-111..115 incelenmiş. Kural: OTX-111..115 testlerinin `assert` satırları değiştirilemez. Bir görev, testin yalnızca **yamalama hedefini** (patch yolu) değiştirmeyi gerektiriyorsa bu raporda ayrıca gerekçelendirilir ve inceleyici onayı alınır. Tek istisna OTX-210'dur (kendi kartında).

#### OTX-201: Merkezi yol çözümleyici [V]
**Kod | Bağımlı: Faz 1 çıkışı | Korunan: B-01, B-02, B-05, B-06, B-15, B-16**
- **Varlık doğrulaması:** `core/paths.py` yok. Yol üretimi baz kodda şu noktalarda: `core/helpers.py` (posted_news, 2 yer), `core/state_manager.py`, `agents/fetcher_utils.py`, `platforms/telegram.py` (durum dosyası ve medya klasörü), `core/runner.py` (kilit, log), `core/env_loader.py`.
- **Dosyalar:** yeni `core/paths.py`, `tests/test_paths.py`. Değişen (**yalnızca yol üreten satırlar**): yukarıdaki dosyalar. `get_project_root()` ile okunan `config/`, `assets/`, `config/runtime.env` yolları **değişmez**.
- **Kapsam ve yöntem:** `veri_dizini()`, `queue_dizini()`, `telegram_medya_dizini()`, `kilit_dosyasi()`, `env_dosyasi()`, `log_dizini()`, `yedek_dizini()`. Ortam değişkenleri `OTOXTRA_VERI_DIZINI`, `OTOXTRA_ENV_DOSYASI`, `OTOXTRA_LOG_DIZINI`, `OTOXTRA_YEDEK_DIZINI`. **Değişken yoksa yollar bugünküyle birebir aynı.** `OTOXTRA_VERI_DIZINI` varsa queue, telegram_media ve kilit onun altındadır. Mutlak yol zorunlu. Yollar **çağrı anında** hesaplanır (`.env` modüller içe aktarıldıktan sonra yüklenebilir).
- **Veri kaybı koruması [V]:** Runner başında çözülen veri dizininde `posted_news.json` yoksa ve varsayılan eski konumda **varsa** çalışma reddedilir (çıkış 3, Telegram bildirimi). İki yerde de yoksa (ilk kurulum) devam. Yanlış yol sessizce boş veriyle başlayıp mükerrer paylaşıma yol açamaz.
- **Dokunulmaz:** Varsayılan yollar, `save_json`, kilit davranışı. Gerekirse modül sabitlerinin geçiş yolu için DUR.
- **Başarı:** Değişken yokken tüm yollar eski değerlerle bire bir eşit (sabit metin). Değişken varken doğru. `.env`'den sonradan gelen değişken de çalışır. `grep` kanıtı: listelenen noktalar dışında yol üretimi kalmadı. Eşdeğerlik testi: aynı tohum veriyle varsayılan ve `OTOXTRA_VERI_DIZINI` ile iki çalışma, çıkan durum dosyaları eşdeğer. Tüm mevcut ve OTX-111..115 testleri değişmeden geçer.
- **Testler:** Tam paket + `tests/test_paths.py` + eşdeğerlik. Mutasyon kanıtı.
- **Geri dönüş:** `git revert`; değişkenler tanımsızsa davranış zaten eski.
- **İnceleme [V]:** Her değişen satır yalnızca yol üretimi mi? Veri kaybı koruması ilk kurulumu yanlışlıkla engelliyor mu?

#### OTX-202: Düzen taşıma komutu [V] (VTP uygulaması)
**Betik | Bağımlı: OTX-201 | Korunan: B-05, B-06, B-13**
- **Dosyalar:** yeni `sunucu/duzene_gec.sh`, `tests/test_duzene_gec.py`.
- **Kapsam ve yöntem:** Bölüm 5.3 VTP'nin birebir uygulaması. Mevcut düzenden (`/home/otoxtra/otoxtra-bot/{.env,data,queue,logs,backups}`) Bölüm 6.1 hedef düzenine **kopyalama**. Hedefler: `/var/lib/otomasyon/otoxtra`, `/etc/otomasyon/otoxtra.env` (`root:otoxtra`, 640), `/var/log/otomasyon/otoxtra`, `/var/backups/otomasyon/otoxtra`, `/etc/otomasyon/otoxtra-yollar.env` (secret içermez, `OTOXTRA_*` satırları; cron kullanılıyorsa aynı satırlar `/etc/cron.d/otoxtra` içine ortam satırı olarak da yazılır). Modlar: `--kuru` (varsayılan), `--uygula`, `--devam` (kesintiden sonra), `--geri-al`.
  - `--uygula`: dondur (zamanlayıcıyı durdur **ve maskele**, çalışan süreç yok kanıtı) → anlık görüntü manifesti → kopyala → doğrula (sha256, `json.load`, `posts` sayısı, `last_update_id`) → izinler → yol değişkenleri → `.tasima_durum=etkin` → `kontrol` + `--tum-test` → zamanlayıcıyı aç. Her adım `.tasima_durum`'a yazılır, **kesinti sonrası son tamamlanan adımdan devam edilir.**
  - `--geri-al`: yol değişkenlerini kaldırır, zamanlayıcıyı eskiye döndürür. Yeni dizinde taşımadan sonra yazılmış kayıt varsa **önce** eski veriyi `*.geri_al_oncesi` olarak saklar, sonra insan onayıyla ters kopyalar. **Split-brain:** iki tarafta da yeni kayıt varsa **birleştirme yapılmaz**, durur ve sorar.
- **Dokunulmaz:** **Eski dizinlerde hiçbir şey silinmez, taşınmaz, ezilmez.** Betikte `rm`, `mv` ve mevcut dosyayı ezen yönlendirme bulunmaz (denetlenir). Kod dizini bu görevde yerinde kalır.
- **Başarı:** `--kuru` hiçbir dosyayı değiştirmez (önce/sonra sha256 aynı). `--uygula` sonrası bot yeni yollarla `--tum-test` geçer. **Kopya sırasında kesinti (`kill`, hedef dolu, yeniden başlatma) sonrası `--devam` doğru sonuç verir.** `--geri-al` sonrası eski düzenle çalışır. İkinci `--uygula` zarar vermez.
- **Testler:** Geçici dizinli (test için kök öneki parametresi): kuru, uygula, tekrar uygula, devam, geri al, hedef dolu, kopya sırasında hata/`kill`, bozuk JSON, split-brain. Mutasyon kanıtı. Ubuntu: T21, T22, T-MIG-KES.
- **Geri dönüş:** `--geri-al`; eski dizinler dokunulmadığı için elle de dönülebilir.
- **İnceleme [V]:** Her `rm`/`mv`/`cp`/yönlendirme satır satır. Kuru çalıştırma kanıtı.

#### OTX-203: Olay günlüğü ve ortak JSONL katmanı
**Kod (ek, davranışı değiştirmez) | Bağımlı: OTX-201 | Korunan: **tümü**
- **Neden:** K-6: story ve Telegram paylaşımı kayıtlı değil, ölçüm ve çift yayın alarmı güvenilir değil.
- **Dosyalar:** yeni `core/jsonl_log.py` (Bölüm 8.8 kuralları: `sg` CRC, tek `os.write`, `O_APPEND`, `flock`, `fsync`, yarım satır onarımı), yeni `core/olaylar.py`, `tests/test_jsonl_log.py`, `tests/test_olaylar.py`. Değişen (**yalnızca tek satırlık `olay_yaz` çağrıları**): `core/runner.py`, `core/orchestrator.py`, `agents/agent_publisher.py`.
- **Kapsam ve yöntem:** `<VERI>/olaylar.jsonl`. Olaylar: `calisma_basladi`, `calisma_atlandi` (neden: `saat_disi`/`kilit`), `calisma_bitti` (çıkış kodu, süre), `zaman_asimi`, `telegram_oncelikli_paylasildi`, `haber_paylasildi`, `atlandi` (neden), `story_sonucu` (FB, IG), `platform_sonucu` (platform, mevcut dönüş değerine göre başarılı/başarısız). Yeni sınıflandırma **yoktur**. `olay_yaz` hiçbir koşulda istisna fırlatmaz (hata yutulur ve loglanır), disk doluysa atlar. Anahtar `OLAY_GUNLUGU=kapali` ile kapatılır. Ortak JSONL katmanı OTX-304 tarafından yeniden kullanılır.
- **Dokunulmaz:** Akış sonuçları, çıkış kodları, mesaj metinleri, `posted_news.json`. Hiçbir `return` dalı veya sıra değişmez.
- **Başarı:** Tüm mevcut ve OTX-111..115 testleri değişmeden geçer. Olay yazımı hata verse de akış sonucu aynı. Her olay türü kendi testiyle kanıtlı. Yarım satır ve bozuk satır senaryoları testli.
- **Testler:** Tam paket + yeni testler + çökme enjeksiyonu. Mutasyon kanıtı. **Geri dönüş:** `OLAY_GUNLUGU=kapali` (anında), `git revert`.
- **İnceleme:** Üç ürün dosyasındaki diff yalnızca `olay_yaz` satırı mı?
- **Geçiş:** Test VPS'inde 24 saat olay yazımı, `olcum` uyumu (OTX-209).

#### OTX-204: systemd servis ve timer
**Betik | Bağımlı: OTX-202 | Korunan: B-01..B-04, B-14, B-16**
- **Dosyalar:** yeni `sunucu/systemd/otoxtra.service`, `otoxtra.timer`, `otoxtra-yedek.service`, `otoxtra-yedek.timer`, `otoxtra-bildir@.service`; değişen `sunucu/kur.sh`; yeni `tests/test_systemd_dosyalari.py`.
- **Kapsam ve yöntem:** Bölüm 6.3. Birimler `@KOD@`, `@VERI@`, `@LOG@`, `@YEDEK@` yer tutuculu **şablondur**, `kur.sh` doldurur. `Type=oneshot`, `User=otoxtra`, `EnvironmentFile=-/etc/otomasyon/otoxtra-yollar.env`, `ExecStart=@KOD@/sunucu/calistir.sh`, `TimeoutStartSec=2400`, `NoNewPrivileges=yes`, `ProtectSystem=strict`, `PrivateTmp=yes`, `ReadWritePaths` (veri, log, yedek ve OTX-205'e kadar kod dizini), `PYTHONDONTWRITEBYTECODE=1`, `OnFailure=otoxtra-bildir@%n.service`. Secret `EnvironmentFile` ile verilmez (runner `.env`'yi kendisi yükler, tek ayrıştırıcı). Timer: saat başı, `Persistent=true`. `kur.sh --zamanlayici=timer|cron` (varsayılan `timer`); `cron` mevcut davranışı **aynen** korur (geri dönüş yolu). Timer `enabled` ve `list-timers`'ta görünmeden cron kaldırılmaz. İkisi birlikte aktif kalamaz.
- **Dokunulmaz:** Runner kilit/zaman aşımı/bildirim (B-01..B-04), `calistir.sh` mantığı.
- **Başarı:** Statik doğrulama (yer tutucu kalıntısı yok, `Type=oneshot`, `Persistent=true`, `TimeoutStartSec` > 2100, `NoNewPrivileges`), `systemd-analyze verify` (varsa) temiz. Gerçek VPS: reboot sonrası timer geri gelir ve kaçan çalışma telafi edilir (T7), çift çalışma yok (T11), `kur.sh` tekrar çalıştırma zararsız (T2), cron'a geri dönüş çalışır.
- **Testler:** Tam paket, `tests/test_systemd_dosyalari.py`, `bash -n`, Ubuntu T2, T7, T11, T-CRON-GERI.
- **Geri dönüş:** `kur.sh --zamanlayici=cron` veya `systemctl disable --now otoxtra.timer`.
- **Geçiş:** Test VPS'inde timer ile 24 saat kesintisiz, `kontrol` çift zamanlayıcı uyarısı vermiyor.

#### OTX-205: Sürüm dizinli güncelleme ve geri alma (çalışan sürüm sabit) [V-silme]
**Betik | Bağımlı: OTX-204, OTX-207 | Korunan: B-14, B-01..B-04**
- **Dosyalar:** yeni `sunucu/surum.sh`; değişen `sunucu/calistir.sh`, `sunucu/kur.sh`, `sunucu/systemd/otoxtra.service`; yeni `tests/test_surum.py`.
- **Kapsam ve yöntem:** Bölüm 6.4. `surum.sh guncelle`: ana adresten `main` getir (olmazsa `YEDEK_KOD_ADRESI`) → yeni sha bozuk listesindeyse atla → `git archive` ile `surumler/<sha>` → `requirements.lock` özetine göre venv → **kontrol** (içe aktarma, ayar yükleme, tüm testler) → başarılıysa `guncel` bağlantısını **atomik** değiştir (geçici bağlantı + `mv -T`), eskisini `onceki` yap → başarısızsa bozuk listesine yaz ve bildir. `geri-al`: `guncel` ↔ `onceki`. `durdur`/`devam`. Otomatik geri alma: ardışık 2 çalışma hata koduyla bitince (`ExecStopPost` çıkış durumu `surum_durum.json`'a). **Gerçek yol sabitleme:** servis `realpath` ile gerçek sürüm dizinini çözüp `cwd` ve `PYTHONPATH`'i o yola sabitler, süreç ömrü boyunca bağlantıya bağlı değildir. Güncelleme çalışma kilidini **bekler/atlar** (OTX-104 ilkesi). Son 5 sürüm saklanır. Temizlik **yalnızca** `^/opt/otomasyon/otoxtra/surumler/[0-9a-f]{40}$` desenine uyan dizinleri siler, `guncel` ve `onceki` hedeflerine asla dokunmaz. `OTX_SURUM_MODU=dizin|yerinde` (varsayılan `dizin`, `yerinde` eski yöntemi **aynen** korur).
- **Dokunulmaz:** Veri, secret, log, yedek dizinleri. B-14 anlamı. Runner davranışı.
- **Başarı:** İyi sürüm uygulanır. Test kıran sürüm uygulanmaz ve tekrar denenmez. `geri-al` saniyeler içinde döner. **Güncelleme sırasında çalışan süreç eski sürümden modül yüklemeye devam eder** (T-UPD-RUN). **Eski kod, yeni sürümün yazdığı durumu okuyabilir** (T-ROLLBACK-STATE). Bağlantı hiçbir anda yok veya kırık görünmez. Temizlik desen dışına çıkmaz.
- **Testler:** Geçici dizinli: iyi/bozuk sürüm, `requirements` değişimi, güncelleme sırasında uzun süren sahte süreç (tembel içe aktarmayla), bağlantı değişiminin yarıda kesilmesi (`kill`), temizlik desen **negatif** testleri (veri dizini ve geçersiz yollar), otomatik geri alma sayacı, eski kod + yeni durum. Ubuntu: T4, T5, T14, T-UPD-RUN, T-ROLLBACK-STATE.
- **Geri dönüş:** `surum.sh geri-al`; `OTX_SURUM_MODU=yerinde`.
- **İnceleme [V-silme]:** Her `rm -rf` hedefi satır satır, desen koruması test edilir.
- **Geçiş:** İlgili Ubuntu testleri geçti.

#### OTX-206: `otoxtra` yönetim komutu
**Betik | Bağımlı: OTX-205 | Korunan: yönlendirdiği betiklerin davranışı**
- **Dosyalar:** yeni `sunucu/otoxtra`, değişen `sunucu/kur.sh` (`/usr/local/bin/otoxtra`), yeni `tests/test_menu.py`.
- **Kapsam ve yöntem:** `durum`, `log [n]`, `guncelle`, `geri-al`, `guncelleme-durdur`, `guncelleme-devam`, `test`, `calistir`, `kapat` (`--kalici` OTX-211 ile), `ac`, `yedek`, `geri-yukle <dosya>`, `surum`, `kontrol`, `yardim`. Argümansız: numaralı menü. Yıkıcı komutlar (`geri-al`, `geri-yukle`, `kapat`) `evet` onayı ister. **İş mantığı yazılmaz**, yalnızca mevcut betikleri çağırır. Çıktıda secret yok.
- **Başarı:** Her komut doğru betiği doğru argümanla çağırır, onay yoksa işlem yapılmaz. **Testler:** `bash -n`, `shellcheck` (varsa), sahte betiklerle yönlendirme ve onay testi. Ubuntu: her komut kayıtlı.
- **Geri dönüş:** `/usr/local/bin/otoxtra` silinir. **Geçiş:** Ubuntu'da tüm komutlar denendi.

#### OTX-207: Bağımlılık sabitleme
**Yapılandırma + betik | Bağımlı: OTX-001 | Korunan: B-08, B-09, B-10 (aynı sürümlerle aynı davranış)**
- **Dosyalar:** yeni `requirements.lock`, `tests/test_bagimlilik.py`; değişen `sunucu/kur.sh` (kilitten kurulum). **`requirements.txt` değişmez.**
- **Kapsam ve yöntem:** Kilit, `docs/baseline/ortam.txt` (112 testin geçtiği ortam) temel alınarak üretilir. Her satır `==`. Kilit, `requirements.txt`'teki tüm paketleri ve geçişli bağımlılıklarını kapsar. Kilidin güncellenmesi ayrı görev ve testlidir.
- **Dokunulmaz:** `requirements.txt` aralıkları, ürün kodu.
- **Başarı:** Temiz bir Ubuntu 24.04 venv'inde kilitten kurulum yapılır ve **112 test + OTX-111..115 geçer** (T-LOCK). Kilit dışı paket kalmaz.
- **Geri dönüş:** `kur.sh` eski yönteme (anahtarla) döner, `git revert`. **Risk:** PyPI erişimi gerekir (DR'de wheel önbelleği ayrı karar).

#### OTX-208: Yedek v2 ve felaket kurtarma [V]
**Betik | Bağımlı: OTX-105, OTX-202, OTX-207 | Korunan: B-13**
- **Dosyalar:** değişen `sunucu/yedek.sh`, `sunucu/geri_yukle.sh`; yeni `sunucu/yedek_prova.sh`, `sunucu/systemd/otoxtra-yedek-prova.service`, `.timer`; yeni `tests/test_yedek_v2.py`.
- **Kapsam ve yöntem:** Bölüm 6.5. v2 arşiv: secret, veri (**`telegram_media/` hariç**), queue, **kod anlık görüntüsü**, `surum.txt`, `requirements.lock`, `MANIFEST.json`. Kilit altında yedek (OTX-105 mekanizması). Şifreleme: **D-05 kararına göre** (karar öncesi bu kart uygulanmaz, şifreleme sekmesi güncellenir). Telegram gönderimi (49 MB üstü yalnızca mesaj), son 7 yerel yedek. **İkinci hedef (D-06):** en azından haftalık elle indirme rutini runbook'ta, otomatik harici hedef ayrı karar. `geri_yukle.sh`: MANIFEST varsa v2, yoksa v1 (**v1 yedekler eksiksiz açılır, B-13**), güvenli geri yükleme akışı (Bölüm 6.5: durdur kanıtı, geçici dizine aç, üye denetimi, MANIFEST ve JSON doğrulama, mevcut veriyi kopyala, uygula, `kontrol`). `yedek_prova.sh`: son yedeği geçici dizine açar, MANIFEST + JSON + zorunlu dosya denetimi, Telegram'a rapor. Aylık timer.
- **Dokunulmaz:** v1 yedeklerin açılabilmesi, geri yükleme öncesi kopya, v1 şifreleme parametreleri (v1 okuma için).
- **Veri kaybı denetimi [V]:** Doğrulama geçmeden **hiçbir şey uygulanmaz**. MANIFEST uyuşmazlığında durulur. Uygulama öncesi mevcut dosyalar kopyalanır.
- **Başarı:** v2 gidiş-dönüş eksiksiz. **Baz `yedek.sh`'nin ürettiği v1 yedek yeni `geri_yukle.sh` ile açılır.** Bozuk arşiv, yanlış parola, MANIFEST uyuşmazlığı güvenle reddedilir. `telegram_media` yedekte yok. 49 MB sınırı davranışı doğru.
- **Testler:** v1 fixture (OTX-115), v2 gidiş-dönüş, bozuk arşiv, yanlış parola, MANIFEST uyuşmazlığı, kötü üye adı, kilit altında yedek, 49 MB (sahte boyut). Ubuntu: T8, T9, T-PROVA, **T-DR**.
- **Geri dönüş:** `git revert`, eski yedekler geçerli kalır. **İnceleme [V]:** geri yükleme yolundaki her yazma/ezme adımı.

#### OTX-209: `kontrol` ve `olcum` yeni düzene uyum
**Araç güncelleme | Bağımlı: OTX-201, OTX-203 | Korunan: OTX-101/102 çıktı sözleşmesi**
- **Dosyalar:** `core/kontrol.py`, `tools/olcum.py`, ilgili testler. **Kapsam:** yollar `core.paths`'ten; `olcum` metriklerini önce olay günlüğünden okur (`kaynak: olay`), yoksa eski kaynaklara düşer; `kontrol` S4 kanıtı olay günlüğünü de kullanır; S1'e olay günlüğü ve teslim dizini (Faz 3'te) sağlık denetimi. Çıktı biçimi ve etiketler **değişmez**.

#### OTX-210: Mevcut yayın yolunda belirsiz sonuçta mükerrer yayın koruması (K-3)
**Kod | Etiket: DAVRANIŞ DEĞİŞTİRİR, D-08 onayı gerekir | Bağımlı: OTX-003, OTX-114, OTX-203 | Korunan: B-11 (başarı yolları)**
- **Dosyalar:** `platforms/facebook.py` ve OTX-003 raporunun işaret ettiği diğer platform dosyaları; testler. Başka dosya yok.
- **Kapsam ve yöntem:** **Yayın (durum değiştiren) isteği**nde zaman aşımı veya bağlantı kopması sonrası **otomatik tekrar yapılmaz**. Bu sonuç **BELIRSIZ** sayılır (Bölüm 8.9). Çağırana bugünkü başarısızlık dönüşü aynen verilir, ayrıca Telegram uyarısı ve olay günlüğü kaydı (`belirsiz`). **Yayın öncesi güvenle tekrarlanabilen** çağrılar (örn. yayınlanmamış medya yükleme, durum sorgusu) **bugünkü yeniden deneme davranışını korur.** Hangi çağrı hangi gruba girer OTX-003 raporuna göre belirlenir, ajan tahmin etmez.
- **İstisna kuralı:** OTX-114'ün «yayın isteği yeniden denenir» kaydı bu kartla **bilinçli** değişir. Yalnızca bu kayıtlar güncellenir, diff kapsamı inceleyiciyle doğrulanır. Başka hiçbir test değişmez.
- **Başarı:** Sahte sunucuda zaman aşımı sonrası **tek** yayın isteği görülür. Başarı yolları ve yayın öncesi yeniden denemeler eskisi gibi. Telegram uyarısı ve olay kaydı üretilir.
- **Geri dönüş:** `git revert`; anahtar `YAYIN_TEKRAR_KORUMASI=kapali` (varsayılan `acik`, anında eski davranışa döner).
- **D-08 reddedilirse:** K-3 **kabul edilmiş kalıntı risk** olarak R-03'e yazılır, çift paylaşım alarmı (OTX-102, OTX-203) tek savunma olarak kalır.

#### OTX-211: Yerel yayın kapısı (opsiyonel, D-07)
**Kod + betik | Bağımlı: OTX-206 | Korunan: B-01..B-04**
- **Dosyalar:** `core/runner.py`, `sunucu/otoxtra`, `tests/test_yayin_kapisi.py`.
- **Kapsam:** `<VERI>/.yayin_kapisi` dosyasında `KAPALI` varsa runner çalışmayı reddeder (çıkış 0, log, günde en fazla 1 bildirim). `otoxtra kapat --kalici` yazar, `otoxtra ac` siler. Bu koruma **yalnızca yerel**dir, ortamlar arası koordinasyon sağlamaz. Amacı KP-2'de kapatılmış eski sunucunun yanlışlıkla yeniden başlamasını engellemektir.
- **Dokunulmaz:** Kapı dosyası yokken davranış **birebir aynı**. **Başarı/testler:** kapı var/yok, bozuk içerik (güvenli tarafta **çalışmaz**), mutasyon kanıtı. **Geri dönüş:** `git revert`, kapı dosyası silinir.

#### OPS-201: DR tatbikatı (GitHub'sız)
İnsan, runbook: boş VPS'te **yalnızca yedek dosyası ve parolayla** kurulum, GitHub erişimi kapalı varsayımıyla. Süre ölçülür. **Kabul:** RTO hedefi içinde, kayıt sayıları eşit, `kontrol` ve `--tum-test` temiz. Kurtarma Kitabı eksikleri düzeltilir.

#### OPS-202: KP-2 provası
İnsan, runbook: **yayın token'ı olmayan iki test VPS'i** arasında Bölüm 7.4 protokolü. **Kabul:** Her adım kanıtlı ve süreli, kayıt sayıları eşit, kapatılan sunucunun gerçekten durduğu kanıtlı.

### 10.4 Faz 3: Teslim kutusu ve STR/hikâye

**Faz 3'e giriş:** Faz 2 çıkış onayı. Teslim aşaması bayrakla kapalı gelir (`TESLIM_KUTUSU=kapali`). Sıra: 301 → 302/303/306 (paralel olabilir ama tek tek verilir) → 304 → 305 → 307 → (72 sa kuru gözlem) → 308A → 308B → 309, 310.

#### OTX-301: Teslim kutusu sözleşmesi v1.1 (belge)
**Belge | Bağımlı: Faz 2 çıkışı**
- **Dosyalar:** yeni `docs/teslim-kutusu/sozlesme-v1.1.md`, `manifest.schema.json`, `ornekler/`.
- **Kapsam:** Bölüm 8'i üretici ve tüketici için **test edilebilir cümlelere** çevirir (`K-01`...). Her hata koduna bozuk paket örneği, durum makinesinin **her geçişine** örnek, üç kimlik için politika örnekleri, JSONL onarım örnekleri, üretici ve tüketici kontrol listeleri.
- **Dokunulmaz:** **Yeni karar eklenmez.** Bölüm 8 ile çelişen veya eksik kalan her nokta için DUR.
- **Başarı:** Şema geçerli örneği kabul eder, bozukları beklenen kodla reddeder (yalnızca standart kütüphaneli küçük doğrulama betiğiyle kanıtlanır).
- **Geçiş:** Başmimar + bağımsız inceleyici. Sözleşme **dondurulur** (`teslim-sozlesme-v1.1` etiketi, açık onayla). Sonraki kartlar donmuş sözleşmeye dayanır.

#### OTX-302: Çekirdek: yollar, ezmesiz atomik taşıma, kilit [V]
**Kod | Bağımlı: OTX-301**
- **Dosyalar:** yeni `core/teslim/__init__.py`, `yollar.py`, `tasima.py`, `kilit.py`, `tests/test_teslim_tasima.py`, `tests/test_teslim_kilit.py`. **Bu modüllerde silme fonksiyonu bulunmaz.** Mevcut hiçbir dosya değişmez.
- **Kapsam ve yöntem:** `teslim_koku()`, `tur_dizinleri()`, `ayni_dosya_sistemi()` (`FarkliDosyaSistemi`), `sahiplen()` (kilit → `mkdir` + `rename`), `birak()`, `kilit_alinabilir_mi()`, izinli geçişlerin **zorlanması** (`GecisYasak`). Yalnızca `os.rename`, `os.mkdir`, `fcntl.flock`, `os.fsync`. Sembolik bağlantı reddi (`lstat`).
- **Başarı:** 8 süreç aynı paketi sahiplenmeye çalışınca **tam 1 kazanan**. Hedef doluyken hata, veri ezilmez. **Boş hedef dizin sessizce ezilmez** (`mkdir` hatası). Farklı dosya sistemi reddedilir. İzinsiz geçiş reddedilir. `kill`/`os._exit` ile kesilen süreç sonrası paket **her zaman tam olarak bir yerdedir**.
- **Testler:** `multiprocessing` yarış, çökme enjeksiyonu (kilit sonrası, `mkdir` sonrası, `rename` sonrası), `st_dev` yamalama, `fsync` sırası, sembolik bağlantı, boş hedef. Mutasyon kanıtı. Ubuntu: T19, T26, T27.
- **Geri dönüş:** `core/teslim/` silinir (kullanan yok). **İnceleme [V]:** taşıma ve kilit mantığı, yarış senaryoları tek tek.

#### OTX-303: Çekirdek: manifest, doğrulama, kimlik politikası
**Kod | Bağımlı: OTX-301**
- **Dosyalar:** yeni `core/teslim/manifest.py`, `dogrulama.py`, `kimlik.py`, `tests/test_teslim_dogrulama.py`, `tests/test_teslim_kimlik.py`; değişen `config/settings.json` (yeni `teslim` bloğu) ve `core/config_loader.py` (**yalnızca** bu bloğu geçirir; `config_loader` bilinmeyen anahtarları düşürdüğü için gereklidir).
- **Kapsam ve yöntem:** Bölüm 8.7 sırasının eksiksiz uygulaması, her hata için sabit kod. **Üç kimlik (8.5):** tüketici `icerik_anahtari` ve medya sha256'larını **yeniden hesaplar**. **TOCTOU (8.7):** medyayı `.durum/<id>/medya/`'ya kopyalayıp kopyayı doğrulayan yardımcı. Metin kurallarında mevcut Otoxtra metin denetimleri yeniden kullanılır. Doğrulama kaynak dizini **değiştirmez**. `ffprobe` yoksa video paketi reddedilir ve belgelenir. İçerik tekrar politikası arayüzü (defter sorgusu 304'te).
- **Dokunulmaz:** Mevcut ayar anahtarları ve normalizasyonları. Yeni bağımlılık eklenmez (doğrulama elle yazılır).
- **Başarı:** Sözleşme örneklerinin hepsi beklenen koda ulaşır: yol kaçırma, sembolik bağlantı, fazla dosya, uyumsuz sha256, imzası PNG olup `.jpg` adlı dosya, oran dışı, süresi dolmuş, **yanlış `icerik_anahtari`**. **Doğrulamadan sonra üretici dosyayı değiştirse yayın kopyadan yapılır** (T29). Mevcut ayar testleri değişmeden geçer.
- **Testler:** 301 örnekleri + fuzz benzeri bozuk manifestler. Mutasyon kanıtı. **Geri dönüş:** `git revert`.
- **İnceleme:** `config_loader` diff'i yalnızca `teslim` bloğuna mı dokunuyor?

#### OTX-304: Çekirdek: defter ve JSONL onarımı [V]
**Kod | Bağımlı: OTX-302, OTX-303, OTX-203 (ortak JSONL katmanı)**
- **Dosyalar:** yeni `core/teslim/defter.py`, `defter_onar.py`, `tests/test_teslim_defter.py`.
- **Kapsam ve yöntem:** Bölüm 8.8'in uygulaması. Ortak `core/jsonl_log.py` yeniden kullanılır. Olay türleri, `sg` doğrulaması, indeks (`paket_id`, `uretici_anahtari`, `icerik_anahtari`). **Yarım son satır:** ekleme **yapılmaz**, kuyruk `teslim_defteri.onarim/` altına kopyalanıp dosya son tam satıra kısaltılır, `onarim` olayı yazılır. **Ortada bozuk satır:** atlanır, sayılır, orijinal korunur. `defter-onar` (temiz kopyayı atomik üretir), `defter-yeniden-kur` (dizin ve `.durum/`'dan yeniden kurar, yetmezse yayını **durdurur**).
- **Başarı:** **Yarım satırın üstüne ekleme iki kaydı birleştirmez** (T23). Ortada bozuk satır sistemi durdurmaz (T24). Kayıp defter yeniden kurulabilir (T25). Çift yazıcı `flock` ile sıralanır.
- **Testler:** Yarım satır, bozuk orta satır, kayıp defter, `os._exit` ile kesilen yazım, çift yazıcı, indeks eşitliği. Mutasyon kanıtı.
- **Geri dönüş:** Modülleri silmek (kullanan henüz yok). **İnceleme [V]:** defter yazım ve onarım yollarındaki veri kaybı olasılıkları.

#### OTX-305: Çekirdek: durum, kurtarma, yeniden deneme, belirsiz yayın [V]
**Kod | Bağımlı: OTX-304**
- **Dosyalar:** yeni `core/teslim/durum.py`, `kurtar.py`, `politika.py`, `tests/test_teslim_kurtar.py`.
- **Kapsam ve yöntem:** `.durum/<id>.json` (atomik). Yayın akışının **yazma sırası (8.9)**: platform kimliği → **`yayin_istegi_zamani`** → istek → sonuç. **Kurtarma matrisi** (`isleniyor/` altında, kilit alınabiliyorsa):

| Durum kanıtı | Eylem |
|---|---|
| Yayın izi yok | `gelen`'e geri, `deneme+1`, ileri `sonraki_deneme` |
| Kimlik var, `yayin_istegi_zamani` **yok** | Paket `isleniyor`'da kalır, `devam_gerekli` olarak döner (aynı kimlikle yayın katmanı tamamlar) |
| `yayin_istegi_zamani` **var**, sonuç yok | **BELIRSIZ**: `hatali` (`belirsiz`), otomatik tekrar yok, bildirim |
| Tüm hedeflerde **kesin** yayın kimliği var | `yayinlandi` |
| Deneme sınırı aşıldı / süresi doldu | `hatali` |

  Yeniden deneme: `max_deneme` 3, bekleme 1 sa / 3 sa / 12 sa.
- **Dokunulmaz:** `posted_news.json` ve mevcut şemalar. **Hiçbir paket silinmez.**
- **Başarı:** Matrisin her dalı kendi testiyle kanıtlı. Aynı `icerik_anahtari` farklı `paket_id`/mesajla gelse **ikinci yayın olmaz** (T30, T31). İstek zamanı yazıldıktan sonra kesilen süreç **otomatik tekrar yapmaz** (T28).
- **Testler:** Her kurtarma dalı, backoff (sahte saat), çökme enjeksiyonu, belirsiz senaryolar. Mutasyon kanıtı. **Geri dönüş:** Modülleri silmek. **İnceleme [V]:** kurtarma matrisinin eksiksizliği ve çift yayın yolları.

#### OTX-306: Sahte üretici aracı
**Araç | Bağımlı: OTX-301**
- **Dosyalar:** yeni `tools/teslim_uret.py`, `tests/test_teslim_uret.py`.
- **Kapsam:** Sözleşmeye uygun geçerli story paketi üretir (rastgele PNG, manifest, sha256). `--bozuk <KOD>`, `--yarim` (`.hazirlik`'te yarım paket), `--ayni-icerik` (farklı mesaj/aynı içerik), `--tekrar-kaynak` (aynı kaynak mesaj, yeni `paket_id`).
- **Dokunulmaz:** `core/teslim/` modüllerini **içe aktarmaz**. Üretici protokolünü sözleşmeden bağımsız uygular (sözleşmenin tek başına yeterli olduğunun kanıtı).
- **Başarı:** Ürettiği geçerli paket OTX-303 doğrulamasından geçer, her `--bozuk` kodu beklenen hatayı verir. **Testler:** bağımsızlık (içe aktarma yok), geçerli/bozuk doğrulama. **Geri dönüş:** Silmek.

#### OTX-307: Otoxtra tüketici entegrasyonu (kuru mod)
**Kod | Bağımlı: OTX-305, OTX-306 | Korunan: B-05, B-06, B-07 ve diğer tümü**
- **Dosyalar:** yeni `core/teslim/tuketici.py`, `tests/test_teslim_entegrasyon.py`; değişen `core/orchestrator.py` (yalnızca kanca), `config/runtime.env` (`TESLIM_KUTUSU=kapali`).
- **Kapsam:** Bayrak `TESLIM_KUTUSU` ∈ `kapali` (varsayılan) | `kuru` | `acik`. Bu kartta yalnızca `kuru`: `gelen/story` taranır, her paket doğrulanır, sonuç loglanır, olay günlüğüne `teslim_kuru` yazılır ve günde en fazla 1 Telegram özeti gider. **Hiçbir taşıma, kopyalama veya yayın yapılmaz.**
- **Kanca (zorunlu yöntem, başka yöntem yok):** `orchestrator.py`'de modül düzeyi `_HABER_PAYLASILDI = False`. Yalnızca iki yerde `True` olur: Telegram öncelikli paylaşım dalı ve «Paylaşım yapıldı» noktası. `main()`'in `finally` bloğunda, `_save_check_time()` çağrısından **önce**, bayrak `False` ve `TESLIM_KUTUSU != kapali` ise `_teslim_asamasi_calistir()` çağrılır (`try/except` içinde, 60 sn bütçe, hata yalnızca log). Mevcut `return` dallarına, `_send_no_share_report` çağrılarına veya akış sırasına **dokunulmaz**.
- **Dokunulmaz:** `kapali` iken davranış **birebir aynı** ve `core.teslim` **içe aktarılmaz** (tembel içe aktarma). Çıkış kodları, mesaj metinleri, `posted_news.json` şeması.
- **Başarı:** (a) `kapali`: tüm testler değişmeden geçer, içe aktarılmadığı kanıtlı. (b) `kuru`: klasörler değişmez (önce/sonra sha256 aynı). (c) Teslim aşamasında istisna veya disk dolu olsa da çıkış kodu ve haber akışı aynı (T32). (d) 60 sn bütçe aşımı akışı etkilemez.
- **Testler:** Tam paket + entegrasyon testleri. Mutasyon: kancayı `finally` dışına almak testi kırmalı.
- **Geri dönüş:** Bayrak `kapali` (anında), `git revert`.
- **İnceleme:** `orchestrator.py` diff'i kanca dışında satır içeriyor mu? `return` akışı aynı mı?
- **Geçiş:** Test VPS'inde **72 saat** `kuru` gözlemi (Bölüm 12 metrikleri etkilenmedi), sahte üreticiyle T16..T18, T26..T32 geçti.

#### OTX-308A: Platform ön koşul incelemesi (salt rapor)
**İnceleme | Bağımlı: OTX-307 | Kod değişikliği yok**
- **Dosyalar:** yalnızca rapor (`docs/teslim-kutusu/PLATFORM_ON_KOSUL.md`).
- **Kapsam:** `platforms/instagram.py` (`post_story`, `_create_story_container`, durum sorgusu, yayın isteği) ve `platforms/facebook.py` (`post_story`): (1) yayın iki aşamalı mı; (2) Bölüm 8.9 yazma sırasındaki **üç noktanın** (kimlik, istek zamanı, sonuç) kod karşılıkları ve **en küçük** geri çağrım değişikliği (varsayılan `None` ile çağrı dizisi aynı kalacak biçimde); (3) her çağrı için **KESIN_YAYINLANDI / KESIN_YAYINLANMADI / BELIRSIZ sınıflandırma tablosu**; (4) platformda **yayının doğrulanabilirliği** (belirsiz yayını çözmek için yol var mı); (5) story görsel boyut, oran, çözünürlük sınırları resmi belgeden **bağlantılı** doğrulanır, doğrulanamazsa «doğrulanmadı».
- **Başarı:** Rapor kod satırlarına ve resmi belgelere dayanır, tahmin yok.
- **Geçiş:** Başmimar değerlendirir. Kimlik/istek zamanı saklama **uygulanamıyorsa 308B yazılmaz**, plan yeniden düşünülür.

#### OTX-308B: Story yayın entegrasyonu (açık mod) [V]
**Kod | Bağımlı: OTX-308A onayı | Korunan: B-11 (mevcut story akışı), B-05**
- **Dosyalar:** değişen `core/teslim/tuketici.py`, `platforms/instagram.py`, `platforms/facebook.py` (**yalnızca** 308A'nın belirlediği en küçük değişiklik), `config/settings.json` (`teslim.max_story_gunluk`); yeni `tests/test_teslim_yayin.py`, `tests/test_platform_story_uyum.py`.
- **Kapsam:** `acik` modda, haber veya Telegram paylaşımı yapılmayan çalışmada (**D-11**): `oncelik` yüksek, eşitlikte `olusturma_zamani` eski olan uygun paket → kilit → sahiplen → doğrula → medya kopyası → yayın. **Yazma sırası (8.9):** platform kimliği → `yayin_istegi_zamani` → istek → sonuç. Sonuç sınıfı: `KESIN_YAYINLANMADI` → `deneme+1` ile `gelen`'e; `BELIRSIZ` → `hatali/belirsiz` + bildirim, **otomatik tekrar yok**; `KESIN_YAYINLANDI` → `yayinlandi`. Günlük story kotası defterden sayılır (**`posted_news.json` şeması değişmez**). `TUM_PLATFORMLAR_TEST=true` iken paket **tüketilmez**, davranış `kuru` gibidir.
- **Dokunulmaz:** Haber kuyruğu ve kotaları, Telegram öncelikli yol, mevcut story kartı üretimi. Platform fonksiyonlarına eklenen isteğe bağlı parametre `None` iken çağrı dizisi **aynıdır**.
- **Başarı:** `None` ile önceki çağrı dizisi (karakterizasyon testiyle kanıtlı). Yayın sırasında kesilen süreç: istek öncesi kesilirse aynı kimlikle tamamlanır, **istek sonrası kesilirse belirsiz sayılır ve tekrar edilmez** (T18, T28). Aynı `icerik_anahtari` ikinci kez yayınlanmaz. Haber paylaşılan çalışmada story kuyruğuna dokunulmaz.
- **Testler:** Sahte platformla normal yayın, kimlik sonrası/istek öncesi/istek sonrası çökme, belirsiz hata, kota, öncelik sırası, test bayrağı. Mutasyon kanıtı. Mevcut tüm testler.
- **Canary:** Gerçek yayın **yalnızca insan onayıyla** tek paketle. Hangi hesap, ne zaman, silinecek mi kararı sizde. Canary öncesi `kuru` ve sahte platform testleri geçmiş olmalı.
- **Geri dönüş:** `TESLIM_KUTUSU=kuru`/`kapali` (anında), `git revert`.
- **İnceleme [V]:** Çift yayın ve paket kaybı yolları, yazma sırası, platform değişikliğinin sıfır etkisi.

#### OTX-309: Teslim durum, rapor, bildirim ve çözüm komutları
**Kod | Bağımlı: OTX-307 | Korunan: B-12, B-04**
- **Dosyalar:** yeni `core/teslim/__main__.py`, `komut.py`, `tests/test_teslim_komut.py`; değişen `core/orchestrator.py` (haftalık rapora tek satır, bayrak `kapali` iken **eklenmez**), `sunucu/otoxtra` (`teslim` komutu).
- **Kapsam:** `python -m core.teslim durum|listele|incele <id>|yeniden-dene <id>|yayinlandi-isaretle <id>|iptal <id>|defter-onar|defter-yeniden-kur`. `yeniden-dene`, `belirsiz` pakette önce `--platformda-dogruladim` onayı ister. `yayinlandi-isaretle` belirsiz çözümüdür (platformda yayın görüldü). Tüm geçişler Bölüm 8.2'ye uyar, onay ister. Bildirimler: karantina, hatalı, belirsiz, **tür başına günde ≤ 1**.
- **Dokunulmaz:** Bayrak `kapali` iken haftalık rapor metni **birebir aynı** (snapshot testi). Komutlar paket içeriğini değiştirmez, hiçbir şey silmez.
- **Başarı/testler:** Sayılar gerçek klasör durumuyla eşit. Geçiş tablosuna aykırı komut reddedilir. Bildirim sınırı çalışır. Mutasyon kanıtı. **Geri dönüş:** `git revert`.

#### OTX-310: Teslim bakım komutları [V]
**Kod | Bağımlı: OTX-309**
- **Dosyalar:** `core/teslim/komut.py`, `tests/test_teslim_bakim.py`. **Kapsam:** 24 saati geçen `.hazirlik` yarım paketlerini **raporlar** ve yalnızca insan onayıyla `iptal`'e taşır. Kutu kotası denetimi, `kontrol` S1'e teslim dizini ve disk denetimi. **Silme yoktur.** **Dokunulmaz:** Üreticinin `.hazirlik` içeriği, paket dosyaları.

#### OTX-311: `yayinlandi` saklama ve temizlik (çerçeve kart) [V]
Faz 3 gözleminden sonra ayrı yazılır. Kapsam özeti: saklama süresi, medya silme, manifest/durum/defter **kalıcı korunur**, silmeden önce yedek ve **kuru çalıştırma**, silme yalnızca insan onayıyla. Bu kart ayrıca onaylanmadan Faz 3'te silme yoktur.

#### STR-001: STR repo envanteri (salt okunur)
`rlstg-asist` ve STR'nin çalıştığı depo/depolar: dosya envanteri, RLS ve STR ayrımı, Telegram girişi (webhook/worker), çıktı biçimleri, bağımlılıklar, çalışma ortamı (Actions + Cloudflare), secret **isimleri**, mevcut story üretim mantığı. Bölüm 3.2'deki `[DOĞRULANMADI]` satırlarını kapatır. Çıktı ilgili depoda `docs/ENVANTER.md`. **Kod değişmez.**

#### STR-002: STR üretici uygulaması (STR reposunda, kendi planıyla)
STR, sözleşme v1.1 **üretici kontrol listesine** uyar. STR **bağımsız çalışır** (Otoxtra yokken de). Mevcut STR üretim mantığı değişmez. Kendi Telegram bot token'ı (OPS-301). `paket_id` üretir, `uretici_anahtari` = `str` + Telegram mesaj kimliği, `icerik_anahtari` hesaplar, paketi `.hazirlik` → `gelen` ile atomik teslim eder, kendi tarafında yinelenen mesajı yakalar. Otoxtra tarafında **kod değişikliği beklenmez**. STR deposunun kendi görev kartları STR-001 sonrası yazılır.

#### STR-003: Uçtan uca doğrulama
Telegram → STR → teslim kutusu → Otoxtra (`kuru` sonra `acik`). Yayın yeteneği olmayan test ortamında. Kabul: STR ve Otoxtra birbirinden bağımsız durdurulup başlatılabiliyor, kutu bekleyen paketi koruyor, hiçbir bot diğerini bozmuyor.

#### OPS-301 / OPS-302
**OPS-301 (insan):** Her bot kendi BotFather token'ını kullanır. Otoxtra'nınki değişmez, STR yenisini alır. İki bot aynı anda çalışırken hiçbiri diğerinin güncellemesini almaz (kanıt). **OPS-302 (insan):** STR canary: tek gerçek story, insan onayı, sonuç kaydı.

### 10.5 Faz 4: Reels ve RLS

**Faz 4'e giriş:** Faz 3 çıkış onayı + REL-000 onayı. Aşağıdaki kartlar **çerçevedir**, REL-000 raporu sonrası ayrıntılandırılır. Bu aşamadan önce hiçbir Reels kodu yazılmaz.

#### REL-000: Reels platform araştırması (salt rapor)
Instagram/Facebook Reels yayın gereksinimleri: video yükleme yöntemi (herkese açık URL mu yükleme oturumu mu), süre/oran/boyut/codec sınırları, yayın durumu sorgusu, iki aşamalı kimlik, **belirsiz yayın çözümü**, hız sınırları, mevcut token izinlerinin (scope) yeterliliği. Resmi belge bağlantılarıyla, **doğrulanmayan her şey «doğrulanmadı»**.

#### OTX-401..404: Otoxtra Reels
- **OTX-401 Reels kuyruğu ve gün/saat takvimi:** `reels` türü etkinleşir, takvim ayarı (gün ve saat listesi), sırası gelen paket yayına alınır, kota, bayrak `REELS=kapali|kuru|acik`, haber ve story akışlarından **bağımsız**.
- **OTX-402 Reels medya doğrulama ve disk:** `ffprobe` gereksinimi (`kur.sh`), codec/süre/oran/boyut denetimi, disk kotası ve uyarısı, büyük medyanın yedeği (haftalık, yerel/harici) [V], `kontrol` S1 genişlemesi.
- **OTX-403 Reels yayıncı modülü:** İki aşamalı (kap, durum sorgusu, yayın), Bölüm 8.9 ile birebir (kimlik, istek zamanı, sonuç; belirsizde otomatik tekrar yok), REL-000 raporuna dayalı, sahte platformla testler.
- **OTX-404 Reels canary ve gözlem (OPS):** Tek Reels, insan onayı, ardından 7 gün gözlem.

#### RLS-001..003, OPS-401
- **RLS-001 RLS repo envanteri (salt okunur).**
- **RLS-002 RLS üretici uygulaması:** Video üretim ve düzenleme mantığı **değişmez**, çıktı sözleşmeye uygun `reels` paketi. RLS bağımsız çalışır, kendi token'ı.
- **RLS-003 Uçtan uca doğrulama:** Telegram → RLS → kutu → Otoxtra (`kuru` sonra `acik`), yayın yeteneği olmayan ortamda.
- **OPS-401 RLS canary (insan):** Tek gerçek Reels, onay, sonuç.

### 10.6 Faz 5: Ortak VPS standardı ve diğer botlar

- **STD-001 Ortak VPS standardı belgesi** (`docs/VPS_STANDARD.md`): Otoxtra Faz 2 sonuçlarından türetilir. Dizin düzeni, kullanıcı ve izinler, env dosyası, çalışma tipleri (A/B/C), yedek ve DR sözleşmesi, güncelleme ve geri alma arayüzü, teslim kutusu sözleşmesine referans, bot kimlik kartı (`bot.conf`: ad, tip, kullanıcı, yollar), test matrisi şablonu, **her bot için uyumluluk kontrol listesi**.
- **STD-002 indtkp-asist:** Sunucudaki gerçek düzen envanteri (D-15) ve **kendi** göç planı: sürekli servis tipi, durumun git'ten (`gitops.py`) ayrılması, session güvenliği, yedek. Kendi ana planı dosyasında.
- **STD-003 RLS ve STR VPS göç planları:** Actions + Cloudflare webhook yapısından VPS'ye. Kendi planlarında, Otoxtra'dan bağımsız.
- **STD-004 `otomasyon` ortak yönetim komutu:** Bot kayıtları `/etc/otomasyon/botlar.d/*.conf`, her botun `sunucu/` betik arayüzü, iki çalışma tipini de destekler.

---

## 11. Zorunlu Ubuntu test matrisi

Tüm testler **gerçek Ubuntu 24.04** sunucuda, **temiz kurulumdan** yapılır. Her test: koşul, beklenen sonuç, gerçek sonuç, geçti/kaldı, kanıt çıktısı. Faz 1 testleri yayın token'ı **olmayan** test VPS'inde koşulur. Bir faz, kendi testleri geçmeden bitmiş sayılmaz. Test için ayrı kısa süreli ucuz bir VPS önerilir, canlı sunucuda deneme yapılmaz.

### 11.1 Faz 1 (mevcut hâliyle taşıma)

| # | Test | Beklenen |
|---|---|---|
| T1 | Temiz kurulum (`kur.sh`) | Tek seferde tamam, Telegram'a deneme mesajı gider |
| T2 | Kurulumu tekrar çalıştırma | Veriye ve `.env`'ye dokunmaz, zarar vermez |
| T3 | 24-48 sa gölge çalışma (`--tum-test`, yayın yok) | Hata yok, çalışma/atlama olayları beklenen saatlerde |
| T4 | İyi sürüm güncellemesi (elle) | Çalışma yokken uygulanır, veri/secret aynı |
| T5 | Bozuk sürüm güncellemesi | Test yakalar, eski sürüm sürer, tekrar denenmez, bildirim |
| T6 | Çalışma ortasında `kill -9` | Durum dosyaları bozulmaz, sonraki çalışma sağlıklı, **çift paylaşım yok** |
| T8 | Yedek al, **yeni boş VPS'e geri yükle** | Süre ölçülür, veri/secret eksiksiz, ilk çalışma başarılı |
| T9 | Yanlış parola, bozuk yedek | Reddedilir, mevcut veri korunur, hiçbir şey uygulanmaz |
| T10 | Disk dolu | Net hata, veri bozulmaz |
| T11 | Aynı anda iki çalışma | Kilit ikinciyi engeller |
| T12 | Secret güvenliği | `.env` izni 600/640, depoda, logda, komut geçmişinde, yedek içinde düz metin secret yok |
| T13 | Dış bağlantı: **S2 ve S3 ayrı** | Erişilebilirlik ve kimlik geçerliliği ayrı raporlanır, ikisi birbirini ima etmez |
| **T-UPD-RUN** | Güncelleme tetiklenirken runner çalışıyor | **Kod değişmez**, güncelleme atlanır (Faz 1: OTX-104 sonrası; kusurun önce yeniden üretilmesi gerekir) |
| **T-RESTORE-RUN** | Çalışırken/zamanlayıcı etkinken geri yükleme | Reddedilir |
| **T-BACKUP-RUN** | Çalışma sürerken yedek | Kilit alınamazsa beklenir/tekrar denenir, tutarsız anlık görüntü yok |
| **T-DR1** | GitHub erişimi kapalıyken yalnızca yedekle kurulum (ilk deneme) | Kurulum tamamlanır, eksikler Kurtarma Kitabı'na işlenir |
| T-KP1 | KP-1 kesim prosedürü (prova) | Her adımın kanıtı kayıtlı |

### 11.2 Faz 2 (sağlamlaştırma)

| # | Test | Beklenen |
|---|---|---|
| T2, T7 | systemd: reboot sonrası timer geri gelir, kaçan çalışma telafi | Çift çalışma yok |
| T-CRON-GERI | `kur.sh --zamanlayici=cron` | Cron düzenine **kayıpsız** dönüş |
| T-MIG | Düzen taşıma (`--uygula`) | Veri eşit (sha256), bot yeni yolla çalışır |
| **T-MIG-KES** | Taşıma sırasında kesinti (`kill`, reboot, hedef dolu) ve `--devam` | Veri bozulmaz, `--devam` doğru adımdan sürer |
| T-MIG-GERI | `--geri-al`, split-brain senaryosu | Eski veri korunur, yeni kayıt kaybolmaz, birleştirme yapılmaz |
| T14 | `geri-al` (sürüm) | Saniyeler içinde önceki sürüm |
| **T-UPD-RUN (Faz 2)** | Güncelleme sırasında uzun süren çalışma | Süreç **eski sürümden** modül yüklemeye devam eder |
| **T-ROLLBACK-STATE** | Yeni sürümün yazdığı durumu eski kod okur | Okunur, bozulmaz |
| T-LOCK | `requirements.lock`'tan temiz kurulum | **112 test + OTX-111..115** geçer |
| T-PROVA | Yedek geri yükleme provası (zamanlanmış) | Rapor Telegram'a gelir |
| **T-DR** | **GitHub'sız**, yalnızca yedek + parola ile boş VPS | RTO hedefi içinde, kayıt sayıları eşit |
| T-KP2 | KP-2 (yayın token'sız iki VPS) | Eski sunucunun durduğu kanıtlı, veri eşit |
| T-OLAY | Olay günlüğü: yarım satır, bozuk satır, kapatma anahtarı | Akış etkilenmez |
| T-BELIRSIZ-MEVCUT | OTX-210: sahte sunucuda zaman aşımı | **Tek** yayın isteği, bildirim |
| T-KAPI | OTX-211 kapı dosyası | `KAPALI` iken çalışma reddedilir |

### 11.3 Faz 3 (teslim kutusu)

| # | Test | Beklenen |
|---|---|---|
| T16 | Aynı paket (`paket_id`) iki kez | İkincisi yok sayılır |
| T17 | Yarım paket, bozuk medya, sha256 uyuşmazlığı, yol kaçırma | Karantina + bildirim |
| T18 | İşlem sırasında `kill -9` (kimlik öncesi, istek öncesi, istek sonrası) | Kurtarma doğru dala gider, paket kaybolmaz, **çift yayın yok** |
| T19 | Farklı dosya sistemi | Reddedilir |
| T20 | Deneme sınırı ve bekleme | Sınırda `hatali`, bildirim |
| T23 | Yarım JSONL satırının üstüne kayıt | İki kayıt **birleşmez** |
| T24 | Ortada bozuk satır, `defter-onar` | Sistem durmaz, orijinal korunur |
| T25 | Kayıp defter, `defter-yeniden-kur` | Yeniden kurulur ya da yayın durdurulup insana sorulur |
| T26 | 8 süreç aynı paketi sahiplenir | **Tam 1** kazanan |
| T27 | Ezmesiz taşıma: boş hedef dizin | Hedef sessizce ezilmez |
| **T28** | Belirsiz yayın (sahte platform zaman aşımı) | **Otomatik tekrar yok**, `hatali/belirsiz`, bildirim |
| T29 | TOCTOU: doğrulamadan sonra üretici dosyayı değiştirir | Yayın **kopyadan**, değişiklik etkilemez |
| T30 | Aynı fotoğraf, farklı mesaj | `icerik_anahtari` ile tekrar atlanır |
| T31 | Aynı kaynak mesaj, yeni `paket_id` | `uretici_anahtari` ile yinelenen teslim atlanır |
| T32 | Teslim aşamasında istisna/disk dolu | Haber akışı ve çıkış kodu aynı |
| T-KAPALI | `TESLIM_KUTUSU=kapali` | Davranış **birebir aynı**, `core.teslim` içe aktarılmaz |
| T-KANARYA | Tek paket canary (insan onaylı) | Beklenen yayın, defter ve durum doğru |

### 11.4 Faz 4: Reels testleri
REL-000 raporundan türetilir: video doğrulama (`ffprobe`), iki aşamalı yayın, **belirsiz yayında otomatik tekrar yok**, takvim kuralları, disk kotası, haber/story akışının etkilenmemesi. Ayrıntı REL-000 sonrası bu bölüme eklenir.

---

## 12. Gözlem ve ölçüm

### 12.1 Faz 1 gözlem prosedürü (OPS-103)
- **Süre:** En az **7 gün (168 saat) kesintisiz**.
- **Sayaç sıfırlama:** (a) kritik olay (çift paylaşım, veri kaybı, açıklanamayan çökme), (b) **ürün davranışını etkileyen** kod değişikliği. Yalnızca sunucu betiği veya izleme aracı değişikliği sayacı sıfırlamaz, ancak raporda belirtilir.
- **Günlük kontrol (insan, 5 dk):** `kontrol` çıktısı (S1, S4), `olcum --son 1`, Telegram bildirimleri, Facebook sayfasında son paylaşımlar ile `posted_news.json` karşılaştırması. Sonuç günlük tabloya işlenir.
- **Karar:** Eşiklerin hepsi sağlanırsa Faz 1 çıkış onayı istenir. Biri sağlanmazsa neden analiz edilir, düzeltme sonrası sayaç sıfırlanır.

### 12.2 Tarihsel referans (`posted_news.json`, 24 Eki – 23 Kas 2026, 28 gün, 215 paylaşım)

| Ölçü | Değer |
|---|---|
| Günlük paylaşım | ortalama **7,7**, en az 2, en çok 10 (hedef saat sayısı 10) |
| Günlük tetikleme (`daily_actions`) | 10 |
| Görselsiz (`no_image`) oranı | ilk 90 paylaşım **%3**, orta dönem **%28**, son 30 paylaşım **%53** (Gemini model kapanması dönemi). Düzeltme sonrası canlı değer **doğrulanmadı** |
| Referans hafta (`2026-W32`) | 95 tetikleme, 44 paylaşım, 50 atlama (`no_article_found` 42), 1 hata |
| Story, Telegram öncelikli paylaşım | **Kayıtlı değil** `OLCULEMIYOR` (K-6) |

### 12.3 Önerilen kabul eşikleri (D-04, onayınız gerekir)

| Ölçü | Eşik |
|---|---|
| Günlük paylaşım (7 gün ortalaması) | ≥ 6,0, hiçbir gün < 2 (nedeni kayıtlı gün hariç) |
| Görselsiz (`no_image`) oranı | ≤ %10 (`headline_card` ayrı sayılır) |
| Zaman aşımı | **0** |
| Çift paylaşım | **0** |
| Açıklanamayan atlama | **0** (her hedef saatte paylaşım ya da nedenli atlama olayı var) |
| Hata kodlu çalışma | ≤ %5 |
| Veri kaybı | **0** |
| Günlük yedek | 7/7 alındı, doğrulandı, Telegram'a ulaştı |
| Güncelleme kaynaklı geri alma | 0 (Faz 1'de güncelleme kapalı) |

---

## 13. Risk kaydı

| ID | Risk | Olasılık | Etki | Önlem | Görev |
|---|---|---|---|---|---|
| R-01 | Yeni depoda baz sha farklı | Orta | Yüksek | Sha doğrulaması, farkların raporu | OTX-000 |
| R-02 | Eski çalıştırıcı (Actions dalları, Cloudflare Worker) hâlâ yayın yapabilir | Orta | **Çok yüksek** (çift yayın) | Çalıştırıcı envanteri, secret kaldırma, KP-1 | OTX-002 |
| R-03 | Yayın isteği zaman aşımında yeniden deneniyor (K-3) | Orta | Yüksek | Analiz, kayıt, düzeltme (D-08), çift paylaşım alarmı | OTX-003/114/210 |
| R-04 | Test VPS yanlışlıkla yayın yapar | Düşük | Yüksek | Test ortamında token yok (7.2) | OPS-101 |
| R-05 | Güncelleme çalışan süreci bozar (K-1) | Yüksek | Yüksek | Faz 1'de güncelleme kapalı, OTX-104, OTX-205 | OTX-104/205 |
| R-06 | Geri yükleme çalışan sistemi ezer (K-2) | Orta | Yüksek | OTX-105, güvenli geri yükleme akışı | OTX-105/208 |
| R-07 | Sunucu IP'si bazı kaynaklarca engellenir | Orta | Orta | T13 ile önceden ölçülür | OTX-101 |
| R-08 | FB/IG/Threads token süresi dolar | Orta | Yüksek | Haftalık rapor satırı mevcut, `kontrol` S3 | OTX-101 |
| R-09 | Betikler gerçek Ubuntu'da ilk kez çalışıyor | Yüksek | Orta | Test VPS, runbook, ön tespitli düzeltmeler | OPS-101 |
| R-10 | Yanlış veri yolu sessizce boş veriyle başlar | Orta | Yüksek | Veri kaybı koruması (çıkış 3) | OTX-201 |
| R-11 | Bağımlılık sürümü değişir | Orta | Orta | `requirements.lock`, T-LOCK | OTX-207 |
| R-12 | Rollback sonrası durum uyumsuzluğu | Orta | Yüksek | Şema uyumu kuralı, T-ROLLBACK-STATE | OTX-205 |
| R-13 | Veri taşıma yarıda kalır | Orta | Yüksek | VTP, `.tasima_durum`, `--devam`, T-MIG-KES | OTX-202 |
| R-14 | İnsan hatası (yanlış sunucuda komut) | Orta | Yüksek | Onay istemleri, `kontrol`, kanıt kaydı | OTX-206 |
| R-15 | Teslim kutusunda çift yayın | Düşük | Yüksek | Üç kimlik, defter, belirsiz = tekrar yok | OTX-305/308B |
| R-16 | Paket kaybı | Düşük | Yüksek | Atomik taşıma, silme yok, yedek | OTX-302/208 |
| R-17 | Platform sınırları doğrulanmamış | Orta | Orta | Ayarlanabilir sınırlar, 308A, REL-000 | OTX-308A |
| R-18 | TOCTOU | Düşük | Orta | Kopyala-doğrula-yayınla | OTX-303 |
| R-19 | JSONL bozulması | Orta | Orta | CRC, onarım, yeniden kurma | OTX-304 |
| R-20 | Video boyutu / disk dolması | Orta | Orta | Disk kotası, `kontrol` | OTX-402 |
| R-21 | Botlar birbirini bozar | Düşük | Yüksek | Dosya sözleşmesi, ayrı kullanıcı/token | Bölüm 8 |
| R-22 | indtkp-asist durumunun git'e yazılması | Yüksek | Orta | Kendi planında ayrılır | STD-002 |
| R-23 | Ajan kart dışına çıkar | Orta | Yüksek | Bölüm 14, Durdurma Raporu, bağımsız inceleme | tümü |
| R-24 | Yedek parolası kaybolur | Düşük | Çok yüksek | Sunucudan bağımsız saklama, ayda bir prova | OTX-208 |

---

## 14. Ortak kurallar (her göreve eklenir)

### 14.1 Kurallar
**Kapsam**
1. Yalnızca kartın «Dosyalar» listesindeki dosyalara dokun. Başka dosya gerekiyorsa DUR.
2. Kartta olmayan mimari karar verme: yeni bağımlılık, dizin düzeni, ayar anahtarı, isim değişikliği, «bu arada düzelttim» yok. Gereksiz refactoring yok.
3. Kartın varsayımı kodla çelişiyorsa **DUR**, kendi çözümünü uygulama.
4. **Varlık doğrulaması:** Kartın dayandığı her `[VAR]` varlığı baz commit'te kendin doğrula. Bulunmayan bir betiği/aracı **var sayma**. Yoksa DUR.
5. Bir görev, bir dal. Aynı anda ikinci göreve başlama.

**Git**
6. Dal adı `otx/<görev-id>-<kısa-ad>`, yalnızca baz commit'ten. Küçük, anlamlı commit'ler.
7. **PR oluşturma, merge etme, `main`'e push, force-push, başka dalı değiştirme, dal silme: yasak.**

**Secret ve veri**
8. Gerçek secret, token, `.env` içeriği; kod, test, log, rapor, commit mesajı ve ekran çıktısında **asla** bulunmaz. Testlerde yalnızca açıkça sahte değerler.
9. Testler ve araçlar gerçek `data/`, `queue/`, `.env` dosyalarına dokunmaz. Geçici dizin kullanılır.
10. **[V]** etiketli işler raporda ayrı «Veri Kaybı Denetimi» bölümü taşır. Silme, taşıma, ezme içeren her komut açıkça listelenir.

**Test**
11. `docs/baseline/test_adlari.txt`'teki **hiçbir test** silinemez, atlanamaz (`skip`), yeniden adlandırılamaz, beklenen değeri değiştirilemez. Yeni testler listeye eklenir.
12. Yeni testler **gerçek davranışı** doğrular. Mock yalnızca ağ, saat ve disk sınırında. «Mock'un kendisini test eden» test kabul edilmez.
13. Her yeni test dosyası için **mutasyon kanıtı**: ilgili davranışı yerelde kasıtlı bozup testin kırıldığını göster (en az 2 deneme, ham çıktıyla), sonra geri al.
14. Testler ağ ve gerçek platform çağrısı yapmaz. Gerçek yayın yalnızca insan onaylı canary'dedir.
15. Test çıktıları **ham** rapora eklenir. «Geçti» demek yetmez.
16. `requirements.txt` değişmez. Yeni Python paketi eklenemez (kartta açıkça yazılmadıkça).
17. Emin olmadığın platform kuralı, API sınırı veya sistem davranışını tahmin etme, «doğrulanmadı» yaz.

### 14.2 Teslim Raporu
1. Görev ID, dal, baz commit, son commit. 2. Değişen dosyalar (satır sayıları, tek cümle neden). 3. Kapsam uyumu (kartın her maddesi: yapıldı/yapılmadı/durduruldu + kanıt). 4. **Varlık doğrulaması** sonuçları. 5. Test sonuçları: mevcut testler (sayı önce/sonra, `test_adlari.txt` farkı **boş** olmalı) ve yeni testler, ham çıktı. 6. Mutasyon kanıtı. 7. Korunan B-kodları ve nasıl doğrulandığı. 8. **[V] Veri Kaybı Denetimi.** 9. Geri dönüş (tek komut/adım, denendi mi). 10. Bilinen sınırlar ve «doğrulanmadı» listesi. 11. Plan dışı bulgular (düzeltilmeden).

### 14.3 Durdurma Raporu
1. Hangi kart maddesi, hangi dosya ve satır. 2. Kodda bulunan durum (dosya:satır ve kısa özet). 3. Kartın neden uygulanamadığı/tehlikeli olduğu. 4. En fazla 2 seçenek ve riskleri. **Uygulama yapılmaz.** 5. O ana kadarki değişiklikler ve nasıl geri alınacağı.

### 14.4 Bağımsız inceleme kontrol listesi
- [ ] Değişen dosyalar kartın listesiyle birebir aynı mı?
- [ ] `test_adlari.txt` farkı boş mu, mevcut testler değişmeden geçiyor mu (`git diff` ile test dosyaları)?
- [ ] Yeni testler gerçek davranışı mı doğruluyor, mutasyon kanıtı var mı?
- [ ] Kartın «Dokunulmaz» davranışları için kanıt var mı?
- [ ] Varlık doğrulaması yapılmış mı, var sayılan şey var mı?
- [ ] `requirements.txt` değişmedi mi?
- [ ] Diff'te secret, token, gerçek kimlik, `.env` içeriği var mı?
- [ ] [V]: her silme/taşıma/ezme komutu okundu mu, kuru çalıştırma kanıtı var mı?
- [ ] Geri dönüş denendi mi?
- [ ] Rapor «doğrulanmadı» maddelerini dürüstçe listeliyor mu?
- [ ] PR açılmadı, merge yapılmadı, başka dallara dokunulmadı mı?

---

## 15. Son bağımsız incelemenin izlenebilirlik matrisi

| # | İnceleme bulgusu | Planda nerede |
|---|---|---|
| 1 | Gerçek repo envanteri, olmayan betikleri var sayma | Bölüm 3, OTX-000, Kural 14.1/4 |
| 2 | Veri taşımada kesinti, yarım işlem, çakışma, geri dönüş | Bölüm 5.3 (VTP), OTX-202, T-MIG-KES |
| 3 | Güncellemede çalışan sürümün sabit kalması, rollback | K-1, Bölüm 6.4, OTX-104, OTX-205, T-UPD-RUN, T-ROLLBACK-STATE |
| 4 | Yedeklerin güvenli geri yüklenmesi, GitHub'sız DR | K-2, K-4, K-5, Bölüm 6.5, OTX-105, OTX-207, OTX-208, OPS-201, T-DR |
| 5 | Teslim kutusunda eksik durum geçişleri, taşıma yarışları, yarım JSONL | Bölüm 8.2, 8.3, 8.4, 8.8, OTX-302, OTX-304, T19..T27 |
| 6 | `paket_id` ile içerik tekilleştirmesinin ayrılması | Bölüm 8.5, OTX-303, T30, T31 |
| 7 | Belirsiz yayında otomatik tekrarın önlenmesi | K-3, Bölüm 8.9, OTX-003, OTX-210, OTX-305, OTX-308A/B, T28 |
| 8 | OTX-101 öncesinde 112 test ve baz commit'in sabitlenmesi, yeni testlerin gerçek davranışı güvencesi | OTX-001, Kural 14.1/11-13, OTX-111..115 |
| 9 | Sağlık kontrolü bağlantı testiyle yayın başarısını karıştırmasın | OTX-101 (S1..S4) |
| 10 | Ölçüme Telegram öncelikli, story, atlama nedeni, zaman aşımı | K-6, OTX-102, OTX-203, OTX-209, Bölüm 12 |
| 11 | Eski/yeni VPS'nin aynı anda yayın yapmasını engelleyen kesin geçiş | Bölüm 7 (KP-1, KP-2), OTX-002, OTX-211, OPS-202, T-KP2 |

---

## 16. Onaylar ve açık kararlar

### 16.1 Onaylanmış kararlar (kullanıcı, sohbette)
| Kod | Karar |
|---|---|
| O-01 | Önce Otoxtra mevcut hâliyle VPS'ye taşınır, entegrasyon sonra |
| O-02 | Botlar arası iletişim dosya tabanlı teslim kutusuyla |
| O-03 | Her bot kendi Telegram bot token'ıyla bağımsız çalışır |
| O-04 | Kalıcı veri koddan ayrılır (veri, secret, günlük, yedek ayrı) |
| O-05 | Otoxtra için systemd oneshot + timer, indtkp'nin sürekli servisi kopyalanmaz |
| O-06 | Gerçek Ubuntu'da kurulum, güncelleme, geri alma, yedekleme, geri yükleme testleri **zorunlu** |
| O-07 | PR yalnızca «PR oluştur», merge yalnızca «merge et» ile |
| O-08 | Geçici token işimiz bitince iptal edilir, değeri hiçbir yere yazılmaz |

### 16.2 Açık kararlar (onayınızı bekler)
| Kod | Karar | Önerim | Gerekli olduğu an |
|---|---|---|---|
| D-01 | Kod kaynağı: yeni GitHub hesabı/depo, baz sha doğrulaması, `YEDEK_KOD_ADRESI` | Yeni hesap + GitLab yedeği, import sonrası sha kontrolü | Faz 0 |
| D-02 | Üretim VPS ve **ayrı test VPS** (yayın token'ı yok) | Ubuntu 24.04, 2 çekirdek/4 GB üretim, test için kısa süreli ucuz VPS | Faz 0 |
| D-03 | Otomatik güncelleme **kaldırıldı** (PR #5); güncelleme yalnızca manuel Telegram `/guncelle` | Evet | Faz 1 |
| D-04 | Gözlem eşikleri (Bölüm 12.3) | Olduğu gibi | Faz 1 |
| D-05 | Yedek şifrelemesi: mevcut `openssl` CBC + MANIFEST mi, bütünlük korumalı yönteme geçiş mi | Bütünlük korumalı yönteme geçiş (v1 okuma korunur) | OTX-208 öncesi |
| D-06 | İkinci yedek hedefi | Önce haftalık elle indirme (runbook), sonra otomatik harici hedef | Faz 2 |
| D-07 | Yerel yayın kapısı (OTX-211) isteniyor mu | Evet | Faz 2 |
| D-08 | OTX-210: mevcut yayın yolunda belirsiz sonuçta otomatik tekrarı **kaldırma** (davranış değişikliği) | Evet, Faz 2'de ayrı onayla | Faz 2 |
| D-09 | Teslim kutusu varsayılanları (8 MB, 9:16 ±%5, min 720 px, günlük 2 story, kutu başına 200) | Olduğu gibi, 308A'da platform doğrulaması | Faz 3 |
| D-10 | İçerik tekrar politikası (aynı içerik 90 gün içinde atlanır) ve `uretici_anahtari` | Olduğu gibi | Faz 3 |
| D-11 | Story yedek aşaması: haber veya Telegram paylaşımı **yapılmayan** çalışmada | Olduğu gibi | Faz 3 |
| D-12 | Bağımsız inceleyici kim | Siz veya ayrı bir ajan/kişi, **kod yazan ajandan farklı** olmalı | Faz 0 |
| D-13 | Ajan platformunun PR'ı kendiliğinden açmaması | Kapatılmalı | Faz 0 |
| D-14 | RPO ≤ 24 saat, RTO ≤ 2 saat | Olduğu gibi | Faz 2 |
| D-15 | indtkp-asist sunucudaki gerçek düzen (`ls /opt`, `systemctl list-units`, yedek/güncelleme biçimi) | Çıktıyı paylaşın | Faz 5 (STD-002) |

---

## 17. Revizyon günlüğü ve eşleme

### 17.1 Revizyon günlüğü
| Sürüm | Tarih | Değişiklik |
|---|---|---|
| 1.0 | 2026-11-25 | İlk plan ve görev paketleri (Claude Docs, sohbet içi) |
| **2.0** | 2026-11-26 | Repoya **tek ana belge** olarak taşındı. Son bağımsız incelemenin 11 bulgusu işlendi (Bölüm 15). Faz yapısı yeniden düzenlendi: **Faz 0 (hazırlık)** ve **Faz 1 (mevcut hâliyle taşıma + 7 gün gözlem)** eklendi, sağlamlaştırma Faz 2, teslim kutusu/STR Faz 3, Reels/RLS Faz 4, ortak standart Faz 5. Yeni bölümler: repo envanteri ve kusurlar (K-1..K-11), VTP, kesim protokolleri, risk kaydı, onay kayıtları. Teslim kutusu sözleşmesi v1.1: üç kimlik, tam durum makinesi, ezmesiz taşıma, JSONL onarımı, TOCTOU, belirsiz yayın. Yeni görevler: OTX-000..003, 104, 105, 111..115, 203, 207, 209..211, 308A, 310, 311 ve OPS/STR/RLS/REL/STD çerçeveleri. `kontrol` dört seviyeye ayrıldı, `olcum` genişletildi |

### 17.2 Eski görev kimliklerinden yeni kimliklere

| Eski (v1.0) | Yeni (v2.0) |
|---|---|
| OTX-101 (karakterizasyon testleri) | OTX-111..115 (beş ayrı görev) |
| OTX-102 (`kontrol`) | OTX-101 (dört seviyeli) |
| OTX-103 (`olcum`) | OTX-102 (genişletilmiş) |
| OTX-104 (runbook) | OTX-103 (kesim ve DR ile genişletildi) |
| OTX-105 (Faz 1 bulgu düzeltmeleri) | OTX-106 (+ ön tespitli OTX-104, OTX-105) |
| OTX-201 | OTX-201 |
| OTX-202 | OTX-202 (VTP ile) |
| OTX-203 (systemd) | OTX-204 |
| OTX-204 (sürüm dizinli güncelleme) | OTX-205 |
| OTX-205 (`otoxtra` komutu) | OTX-206 |
| OTX-206 (yedek v2) | OTX-208 (+ OTX-105, OTX-207) |
| OTX-301 | OTX-301 (v1.1) |
| OTX-302 | OTX-302 |
| OTX-303 | OTX-303 (+ kimlik politikası) |
| OTX-304 | OTX-304 (defter) + OTX-305 (durum/kurtarma) |
| OTX-305 (sahte üretici) | OTX-306 |
| OTX-306 (kuru mod) | OTX-307 |
| OTX-307A / 307B | OTX-308A / 308B |
| OTX-308 | OTX-309 (+ OTX-310) |
