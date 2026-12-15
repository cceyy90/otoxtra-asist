# O2 — Canlı Mükerrer Haber Eşleştirme İncelemesi

**Tarih:** 2026-12-15 (üretim ölçümü güncellemesi) · **Baz:** `main` @ `8dcd9d84dcccb5823ef418ab998b4db90621008b` · **Dal:** `arena/380c4ef8-otoxtra-asist`

## Sonuç özeti

Bu rapor **yalnızca inceleme/ölçüm** içerir; **uygulama koduna, testlere, eşiklere ve canlı mükerrer kararlarına dokunulmadı.**
15.12.2026'da VDS üzerinde üretim `news_cache.json` (112 gözlem) ve `posted_news.json`'in **salt-okunur kopyalarıyla** ölçüm
yapıldı (girdi hash'leri öncesi/sonrası değişmedi, üretim dosyalarına yazılmadı). Ölçüm, önceki etiketli bulguları
doğruluyor: `high` = 0, otomatik birleştirme yok, `medium` sınıfı karışık. Aldılan kararlar:

1. **Fuzzy `same` otomatik birleştirme için yeterli kanıt yok.** Üretimde shadow `high` = 0 ve
   `auto_merged_cluster_count` = 0; güvenle otomatik birleştirilecek bir eşik kanıtlanmadı.
2. **`medium` adaylar otomatik engelleme için yeterli kanıt değil.** 19 medium çiftin başlık incelemesi hem güçlü
   mükerrer adayları (Nissan Skyline, Hyundai Bayon, KYMCO, Hyundai Tucson, BMW M3, Maserati CEO ataması) hem de
   yanlış eşleşme taşıyan kalıpları (Maserati Levante vs Nissan Skyline) gösterdi; sınıf karışık.
3. **Önerilen mantığın 11 kaydı yeniden geçirmesi (legacy engeller → öneri geçirir) mükerrer kaçırma riski taşıyor.**
   Bu kayıtların bir kısmı (Nissan Skyline, Hyundai Bayon, KYMCO) görünüşe göre gerçek mükerrer; otomatik geçirme
   mevcut kaçağı artırır.
4. **Exact URL kontrolü dar ve güvenli bir olasılık olsa da `source_variants` alanı boş olduğu için henüz
   uygulanabilirliği kanıtlanmış değil.** 112 cache kaydının hiçbirinde `source_variants` alanı dolu değil; hiçbir
   kayıtta varyant URL'si bulunmuyor; mevcut cache üzerinde kanıtlanmış bir katkısı yok.
5. **Sonraki araştırma adımı:** `source_variants` alanının üretim akışında neden dolmadığını ve hangi aşamada
   kaybolduğunu bulmak.
6. **Şimdilik canlı karar mekanizması değiştirilmemeli.**

---

## 1. Canlı duplicate kontrolünün mevcut akışı

`core/orchestrator.py` bir tetiklemede ardışık aşamalar çalıştırır: `fetch → score → write → image → publish`
(hedef saatler `settings.json`: 8,9,10,12,13,14,19,20,21; `max_posts_per_run: 1`, günlük limit 10).

Mükerrerliğe karşı kontroller `agents/agent_fetcher.fetch_and_filter_news()` içinde **şu sırayla**:

1. **Cache/haber havuzu:** `core/news_cache.read_articles()` `data/news_cache.json`'u **salt-okunur** okur.
   Her kayıt; cache birleştirmesinden gelen `source_variants` (aynı canonical key'a farklı URL'ler) taşıyabilir.
2. **Keyword filtresi:** `apply_keyword_filter` (include/exclude, alıntı/yanıt/sigorta kısa kök kuralları).
3. **Zaman filtresi:** `apply_time_filter` (son paylaşım ankı + grace; fallback gevşetmesi).
4. **Posted-history kontrolü** (yalnızca `not _is_test_mode()`): `remove_already_posted` →
   `core.helpers.is_already_posted(link, title, posted_data)`:
   - `url == post.url` veya `url == post.original_url`,
   - `url == post.variants[].url`,
   - `difflib(title) >= 0.62` (`posted_title_similarity_threshold`),
   - `difflib(topic_fingerprint) >= 0.60` (`posted_fingerprint_similarity_threshold`).
   **Adayın kendi `source_variants` alanı burada okunmaz** (yalnızca `article["link"]` ve `title`).
5. **Cooldown kontrolü** (yalnızca `not _is_test_mode()`): `apply_shared_variant_cooldown_filter` →
   `is_shared_variant_in_cooldown(link, title, ...)`; anahtar `fp:<topic_fingerprint>` (çıplak URL fallback).
   Varsayılan 48 saat (`news.shared_variant_cooldown_hours`), liste boşalırsa 36h/24h gevşetme var.
6. **Batch duplicate:** `remove_duplicates` → ikili `is_duplicate_article` (exact URL, `difflib(title) >= 0.45`,
   keyword Jaccard `>= 0.40`). Gruplanır, en yüksek `source_priority` temsilci olur, varyantlar korunur.
7. **Trend:** `_detect_trends` (`_fingerprint_similarity >= _TREND_FINGERPRINT_THRESHOLD` → bonus).

Seçim ve kayıt:

- `agents/scorer_engine.filter_and_score` adayları puanlar, eşikten yüksek ilkini seçer; `cooldown_candidates`
  (seçilen dışında en fazla 50 aday) üretir.
- `agents/agent_publisher.run` başarılı Facebook yayınının ardından `_record_posted` ile `posts[]` kaydı
  (`variants` dahil) yazar ve `_record_shared_variant_cooldowns` ile her aday için `is_duplicate_article` geçirse
  cooldown kaydeder.

Özetle: **geçmiş kontrolü (0.62/0.60) batch'ten önce, cooldown history'den sonra, batch dedup ise history ve cooldown'dan sonra**
çalışır; çapraz kaynaklı mükerrerlerin hiçbiri bir önceki aşamanın ürününden yararlanamaz.

## 2. Offline matcher / replay'in kanıtladığı ve kanıtlayamadığı şeyler

**`core/news_matcher.py` (PR #25):** `compare()` yalnızca **exact URL** (batch) ya da **URL/variant URL** (history)
için `same` üretir; tek marka/model çelişkisi `different`; geri kalan her şey `uncertain`
(`insufficient_calibrated_evidence`). Canlı publisher import etmez. Yani **kalibre fuzzy `same` yok.**
`tools/news_dedup_replay.py` bu öneriyi kalıtsal (legacy) kontrollerle, açık cache/girdi dosyalarına karşı read-only karşılaştırır.

**Doğrulanan eşikler:** `tools/news_dedup_replay.DEFAULT_SETTINGS` = `config/settings.json` ve
`core/helpers.py` varsayılanları ile birebir aynı: `title 0.45`, `keyword 0.40`, `posted_title 0.62`, `posted_fp 0.60`.
`legacy_thresholds`, replay'ın o koşuda kullandığı **sanitize edilmiş** ayar anlık görüntüsüdür (canlı yapılandırma değil).

**Kanıtlanan:**

- Etiketli 14 çiftlik sette (`tests/fixtures/o1-shadow-matcher-baseline.json`, bağımsız etiketler) legacy
  `is_already_posted` **9 çifti engelliyor: 5'i "AYNI KONU, FARKLI HABER" (yanlış pozitif), 4'ü gerçek mükerrer**.
  `news_matcher` önerisi **0 çifti engelliyor** (hepsi exact URL dışı).
- `core/shadow_matcher.py` (kalibre, yıkıcı olmayan/gölge): `medium+high` → **TP 7, FP 6, FN 1**; `high`/auto-merge → **TP 0, FP 0**.
  Yani `medium` sınıfı gerçek mükerrerlerle ("Berlingo vs Rifter" gibi) aynı sınıfta karışık ve otomatik `same` yapılamaz.
- Üretim geçmişi örneği `sunucu/baslangic/posted_news.json` (215 kayıt, 24 Oct–23 Nov 2026):
  - `variants` alanı **0**, `shared_variant_cooldowns` **0**, `ambiguous` **0**.
  - Sıralı (her kayıt, kendinden önceki herkese) `is_already_posted` → **0 engelleme**.
  - `is_duplicate_article` (0.45/0.40) → 215 kayıt içinde **64 ikili** eşleşiyor; bunların çoğu açıkça farklı haber.

**Kanıtlanamayan:**

- Fuzzy bir eşiğin üretim verisinde precision/recall'u yok. Etiketli set 14 çiftlik, harici sağlanmış ve üretim dışı;
  üretim cache/history dosyaları depoda yok (`data/` gitignored).
- `0.62/0.60` geçmiş eşiğinin 22k "farklı çift" ölçümü, bu etiketli sette tutmuyor (kalıp basın başlıkları 0.67'e çıkabiliyor).
- `news_matcher`'ın üretimdeki etkisi (kaç aday engeller/kaç yanlış engelleme) ölçülemedi.

## 3. Gerçek duplicate örnekleri

Etiketli set — **FARKLI KAYNAKLARDA AYNI HABER** (8): Citroën Berlingo ×4, ZF ısıtmalı emniyet kemeri, Tesla Model Y zam,
Dacia Striker fiyat listesi. Bunlardan **4'ü legacy 0.62/0.60 ile engelleniyor, 4'ü (14, 16, 23, 46) kaçıyor**.

Üretim geçmişi örneği — **gerçek mükerrer seriler** (ikisi de geçmiş kontrolünden kaçmış):

| Kayıt | Zaman | Kaynak | Başlık | Çapraz benzerlik | Geçmiş kontrolü |
|---|---|---|---|---|---|
| 115 | 07 Kas 06:06 | Donanimhaber | Tesla'nın büyük hayal kırıklığı: Cybertruck üretimden kalkıyor! | — (serinin ilk kaydı) | geçiyor |
| 116 | 07 Kas 07:04 | LogDergisi | Tesla, Teksas'taki Cybertruck üretimini kademeli olarak sonlandıracak | 115'e ts=0.530 / fp=0.561 | geçiyor |
| 119 | 07 Kas 15:03 | ShiftDelete | Tesla Cybertruck üretimi 2027 ortasında bitiyor | 116'ya ts=0.569 / fp=0.583 | geçiyor |
| 166 | 13 Kas 15:03 | Donanimhaber | Mercedes Almanya'da yatırımları durdurdu, fabrikalar kapanabilir | — (serinin ilk kaydı) | geçiyor |
| 173 | 14 Kas 11:03 | Log | Mercedes-Benz, Almanya'daki tesislerine yönelik tüm yeni yatırımları askıya aldı | 166'ya ts=0.538 / fp=0.526 | geçiyor |

*Değerler canlı kontrol yönündedir: sonraki kayıt (aday) → önceki kayıt (geçmiş).*

Tesla üçlüsü **aynı gün, 3 farklı kaynak, aynı gelişme**; geçmiş kontrolünün hiçbir eşiğini geçmez (kronolojik
yönde en yüksek ts=0.569, fp=0.583). Etiketli sette batan 4 çiftte aynı örüntü: eşikler gerçek mükerrerleri kaçırıyor.

Exact-URL örneği: `tests/fixtures/posted_news_ornek.json` kayıt 2 ve 3 aynı URL → legacy `is_already_posted` engeller.

## 4. Yanlış pozitif / yanlış negatif riskleri

**Yanlış pozitif (farklı haberi engelleme) — 0.62 geçmiş eşiği:**

- Etiketli set: aynı konu/farklı haber **6 çiftin 5'i** engelliyor (2, 3, 5, 6, 7). Örnek: "Yerli üretim Citroën Berlingo
  satışa sunuldu" vs "Yerli üretim Peugeot Rifter satışa sunuldu" — title 0.671 (kalıp basın).
- Üretim geçmiğinde 0.45 batch eşiğini geçen çok sayıda açıkça farklı haber: Yamaha NMAX E vs Yamaha XENTER E
  (ts 0.583, farklı model), Leapmotor A10 vs BYD Denza N8 (0.583, farklı ürün), VW Golf vs Yamaha (0.571),
  Honda CBR500R vs ABT Audi RS5 (0.566), Fiat Punto vs Ford Mustang (0.460, "geri dönüyor" kalıbı).

**Yanlış negatif (gerçek mükerrer kaçması):**

- Tesla üçlüsü, Mercedes ikilisi ve etiketli 14/16/23/46 (bkz. bölüm 3).
- **Varyant açığı:** `remove_already_posted` yalnızca temsilci URL/başlığına bakar. Çevrimdışı doğrulama: temsilci
  URL yeni + başlık farklı + `source_variants[0].url` geçmişte yayınlanmış → `is_already_posted(rep)=False`,
  `is_already_posted(variant)=True`; yani `remove_already_posted` grubu **geçirir**. Cache'in koruduğu varyant URL'
  geçmiş kayıtla eşleşse de engelleme olmaz.

**Farklı gelişmeleri aynı sanma riski (en kritik):**

- Fiat Fastback/Grizzly: [36] 29 Oct "Aralık'ta satışta" vs [203] 22 Nov "24 Kasım'da showroom" vs [214] 23 Nov
  "1.499.000 TL'den" — üç farklı gelişme; 0.45/0.40 bunları tek grup sayar.
- VW: [21] "Avrupa'da Çin yazılımına geçebilir" vs [67] "Türkiye'de Çin modellerini üretebilir" — farklı gelişme, ts 0.491.
- Tesla Cybercab: [57] "Üretimi nasıl yapılıyor" vs [176] "satışa çıkıyor, fiyatı" — farklı gelişme.
- Cooldown, `is_duplicate_article` (0.45) çıktısına ve **yalnız fingerprint** anahtarına bağlı: hem yanlış pozitif
  üretir hem aynı konuyu farklı başlıkla kaçırır. Liste tamamen boşalırsa 36h/24h gevşetme devreye girer.

**Belirsizlik sınıfı:** `shadow_matcher` `medium`'si gerçek mükerrer (7) ve farklı haber (6) ile karışık; otomatik
karar için kullanılamayacağı kanıtlanmış. `high` hiç tetiklenmiyor.

## 5. Canlı entegrasyon için en küçük güvenli tasarım

**Bu aşamada öneri: canlı davranışı DEĞİŞTİRME.** Gerekçe: hem yanlış pozitif hem yanlış negatif kanıtlanmış;
etiketli set küçük; üretim verisi mevcut değil. "Fuzzy eşiği otomatik `same` yapmak" veya "belirsiz eşleşmeleri
birleştirmek/elemek" kanıta aykırı.

En küçük **sonraki aday** tasarım (önce ölçüm, sonra uygulamaya doğru):

1. **Ölçüm bağlantısı:** mevcut `core/shadow_matcher_measure.py` (cache'i salt-okunur) ve
   `tools/news_dedup_replay.py` (açık snapshot) üretimden dışarı alınmış cache/history üzerinde koşulsuz;
   kalibrasyonunu `medium/high` üretim adaylarına karşı etiketli bir numuneyle doğrula.
2. **Exact-URL varyant kontrolü (tek mantıklı canlı uzantı, ancak ön koşullu):** `remove_already_posted` adayın
   `link`'ine ek olarak `source_variants[].url`'leri **exact URL** olarak geçmişe karşı kontrol etsin (fuzzy/threshold
   yok, yalnız URL). Ancak üretimde 112 cache kaydının 0'ında `source_variants` dolu/URL yok; **uygulanabilirlik
   kanıtlanmadan** (alanın neden boş olduğu çözülmeden) bu değişiklik yapılmamalı.
3. Fuzzy eşik değişikliği (0.62/0.60 veya yeni eşik) **önerilmez** — mevcut veri her iki yönü de hatalı gösteriyor.

## 6. Gerekli regresyon testleri

Adım 2 uygulanırsa:

- Temsilci URL yeni + `source_variants[].url` geçmişteyse aday `remove_already_posted` tarafından engellenir;
  alakasız varyantlar engellemez.
- Varyant listesi ve temsilci URL'si korunur; batch dedup sonrası `source_variants` çıktısı değişmez.
- `variants` alanı olmayan eski kayıtlar değişmeden çalışır; test modu posted/cooldown aşamlarını atlaymaya devam eder.
- Mevcut `tests/test_kaynak_varyant_koruma.py`, `tests/test_news_dedup_shadow.py`, `tests/test_shadow_matcher_*.py`
  yeşil kalır.

Kalibrasyon (değişiklik olmasa da ölçüm sonrası):

- `tools/news_dedup_replay` etikli 14 çifti için kesin sonuçları sabitleyen bir test (şu an: legacy 9 engelleme,
  öneri 0) — gelecek bir eşik değişikliği yanlış pozitifi/kaçağı görünür kılar.
- `shadow_matcher` üzerinde `high` auto-merge yine **0** ve `medium` karışık sınıfı korunur; 14 çiftin geçtiği
  `tests/test_shadow_matcher_targeted.py` genişletilebilir.

## 7. Tahmini dosya ve değişiklik kapsamı

**Bu iş:** yalnızca bu rapordan ibaret. Kod dosyası değişmedi; `core/`, `agents/`, `tools/` dokunulmadı.

**Sonraki PR (kanıt sonrası):** `agents/agent_fetcher.py::remove_already_posted` (~5-10 satır, exact-URL varyant
kontrolü), `tests/test_kaynak_varyant_koruma.py` veya yeni test dosyası (~30-60 satır). Ayar/servis/bağımlılık yok;
cache/history'ye yazma yok.

## 8. Üretim snapshot ölçümü (15.12.2026, VDS)

**Yöntem:** VDS repo SHA `8dcd9d84dcccb5823ef418ab998b4db90621008b` (bu raporun baz commit'i). Üretim
`news_cache.json` ve `posted_news.json` `/tmp/o2-prod-20261215-115805` altına **salt-okunur kopya** olarak alındı;
girdi hash'leri ölçüm öncesi ve sonrası değişmedi; üretim dosyalarına yazılmadı. Shadow ölçümü ~4 dk sürdü
(tekrar çalıştırma gereksiz).

| Ölçüm | Değer |
|---|---|
| Cache gözlem (haber) | 112 |
| History kaydı | sağlanan özetten sayı gelmedi |
| Shadow çift | 6.216 |
| Shadow `high` / `medium` / `low` | 0 / 19 / 6.197 |
| Otomatik birleştirilen küme | 0 |
| Birleştirilmemiş aday | 19 |
| Replay: legacy geçen / engellenen | 88 / 24 |
| Replay: öneri geçen / engellenen | 99 / 13 |
| Replay: legacy engeller, öneri geçirir (1→0) | 11 |
| `source_variants` dolu / URL içeren cache kaydı | 0 / 112 · 0 / 112 |

**Replay geçişleri:** 24 legacy engelleme = 13 (ikisi de engeller) + 11 (yalnız legacy). 13 öneri engelleme **tamamen**
legacy engellemelerinin alt kümesi (öneri yeni engelleme getirmiyor). Yani öneri (fuzzy'siz) mantık, legacy'nin
engellediği 11 kaydı geçiriyor.

**`medium` sınıfı (19 çift) — başlık incelemesi** (etiketlenmemiş; "görülen" sınıflandırma, kesin TP/FP değil):

- **Güçlü mükerrer adayları:** Nissan Skyline, Hyundai Bayon, KYMCO üretim hazırlığı, Hyundai Tucson, BMW M3 haber
  aileleri; Maserati CEO ataması (aynı haberin farklı kaynaklardaki kopyası).
- **Yanlış eşleşme riski:** Maserati Levante vs Nissan Skyline — farklı haber; benzer başlık kalıbının yanlış
  eşleşmeye yol açabildiği örneği.
- **Belirsiz:** Siri AI / Türkçe desteği çifti — ayrı gelişme olasılığı var; içerik doğrulaması olmadan kesin karar
  verilmedi.

**11 karar değişikliği (legacy engeller → öneri geçirir):** mükerrer kaçırma riski taşır. Aşağıda 11 kaydın tamamı
VDS ölçüm çıktısından alınmıştır; kaynak için tam URL yerine alan adı kullanılmıştır. **Doğrulanmamış sınıflandırma
kesin mükerrer olarak sunulmuyor.**

| # | Başlık / konu | Kaynak (alan adı / URL) | Not |
|---|---|---|---|
| 1 | Nissan Skyline (tam başlık özetten gelmedi) | sağlanmadı | görünüşe göre mükerrer adayı |
| 2 | Hyundai Bayon (tam başlık özetten gelmedi) | sağlanmadı | görünüşe göre mükerrer adayı |
| 3 | KYMCO üretim hazırlığı (tam başlık özetten gelmedi) | sağlanmadı | görünüşe göre mükerrer adayı |
| 4 | Otomobil üretimi Türkiye'de ne durumda? | shiftdelete.net | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |
| 5 | Apartmana şarj istasyonu nasıl kurulur? | shiftdelete.net | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |
| 6 | İşte Tofaş fabrikasında üretilecek yeni modeller | otopodyum.com.tr | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |
| 7 | Yeni Nissan Skyline Tanıtıldı: V6 ve Manuel Vites | otomobilkolik.com | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |
| 8 | Yeni Nissan Skyline manuel vites ile tanıtıldı | shiftdelete.net | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |
| 9 | KYMCO'nun Türkiye'de üretim hazırlıkları Adana'da başladı | otopodyum.com.tr | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |
| 10 | Yeni Audi Q7, Türkiye'de satışa sunuldu | log.com.tr | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |
| 11 | Elektrikli Otomobiller En Geç 2028'de Daha Ucuz Olacak | otomobilkolik.com | görünüşe göre mükerrer adayı; sınıflandırma kesin değil |

**Exact URL / `source_variants`:** 112 cache kaydının hiçbirinde `source_variants` alanı dolu değil; hiçbir kayıtta
varyant URL'si bulunmuyor. Bu yüzden
exact URL varyant kontrolü mevcut cache üzerinde **kanıtlanmış bir katkı göstermiyor**; yakalayacağı/kaçıracağı
üretim örneği yok. Tek exact-URL kanıtı, repo seed'indeki aynı URL'li kayıttır
(`tests/fixtures/posted_news_ornek.json`, bkz. bölüm 3). Önce alanın neden boş kaldığı araştırılmalı.

**Önceki raporla karşılaştırma:** Etiketli 14 çiftlik sette `high` = 0 ve `medium` karışık (7 TP / 6 FP) bulgusu üretimde
tekrarlandı (`high` = 0; 19 medium, başlık incelemesi aynı karışıklığı gösterdi). Etiketli sette legacy history
9 engelleme (5 FP + 4 TP) üretmişti; üretimde legacy 24 engelleme yapıyor ve öneri 11'ini geçiriyor — yani öneri
gerçek mükerrerleri kaçırıyor. İki ölçüm de "otomatik fuzzy kararına geçilemez" sonucunu destekliyor.

## Kanıt üretim sınırları ve sonraki ölçüm adımı

- Bu rapor **canlı API, sosyal medya, VPS servis/timer değişikliği veya üretim cache/history yazma** içermez.
  Üretim ölçümü VDS'de **salt-okunur kopya** üzerinde yapıldı; girdi hash'leri ve üretim dosyaları değişmedi.
- Ölçüm etiketli numune içermiyor: 19 medium ve 11 karar değişikliği, başlık incelemesine dayalı "görülen"
  sınıflamadır; kesin TP/FP için içerik/etiket doğrulaması gerekir (Siri AI örneğinde olduğu gibi).
- **Sonraki araştırma adımı:** `source_variants` alanının üretim akışında neden dolmadığını ve hangi aşamada
  kaybolduğunu bulmak (0/112 dolu). Bu, exact URL varyant kontrolünün uygulanabilirliğini belirler.
- Altın eşik önerisi: otomatik engellemede "farklı haberde yeni FP yok + mevcut mükerrer kapanma oranı korunur"
  koşulu; bu koşul kanıtlanmadıkça canlı değişiklik yapılmaz.

## Doğrulama (bu güncelleme)

- Bu güncelleme **yalnızca bu dokümanı** değiştirir; kod/test/eşik/canlı karar değişmediği için tam test paketini
  çalıştırmak zorunlu değil. `git diff --check` temiz.
- Kod bazındaki önceki tam paket: **935 passed, 4 skipped, 361 subtests passed, 0 failed**
  (JUnit `tests=1300, failures=0, errors=0, skipped=4`).
