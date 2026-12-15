# O2 — Canlı Mükerrer Haber Eşleştirme İncelemesi

**Tarih:** 2026-12-15 · **Baz:** `main` @ `8dcd9d84dcccb5823ef418ab998b4db90621008b` · **Dal:** `arena/380c4ef8-otoxtra-asist`

## Sonuç özeti

Bu iş **yalnızca inceleme** yapılır; **kod değişikliği yapılmadı, canlı yayın davranışı değiştirilmedi**.
Kanıt, fuzzy (bulanık) eşleşmeyi otomatik `same` kararı olarak canlı akışa bağlamanın **güvenli olmadığını** gösteriyor:
etiketli 14 çiftlik sete `medium+high` sınıfı **7 gerçek mükerrer + 6 yanlış pozitif** üretiyor; `high`/auto-merge ise **hiç tetiklenmiyor**.
Üretim geçmişi örneğinde (215 kayıt) kalıtımsal geçmiş kontrolü **0 engelleme** yapıyor ve gerçek bir üç kaynaklı mükerrer serisi
(Tesla Cybertruck) buradan kaçıyor. Bu eşiklerde otomatik bir değişiklik hem orta sayıda yanlış engelleme hem daha çok kaçak demek, yani
kanıt **yetersiz**. Önerilen en küçük güvenli tasarım bir sonraki ölçüm sonrasına bırakılmıştır (bkz. bölüm 5).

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
2. **Exact-URL varyant kontrolü (tek mantıklı canlı uzantı):** `remove_already_posted` adayın `link`'ine ek olarak
   `source_variants[].url`'leri **exact URL** olarak geçmişe karşı kontrol etsin (fuzzy/threshold yok, yalnız URL).
   Kaynak varyantları ve doğrudan URL'ler korunur; cooldown/trend/sıra dokunulmaz. Ancak bu bile bir canlı davranıştır
   değişikliği olduğu için önce (1) ile sıklığı ölçülmeli.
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

## Kanıt üretim sınırları ve sonraki ölçüm adımı

- Bu inceleme **canlı API, sosyal medya, VPS veya üretim cache/history dosyası yazma** yapmadı. Girdiler
  (`tests/fixtures/*`, `sunucu/baslangic/posted_news.json`) salt-okunur kullanıldı; tüm replay çıktıları `/tmp` altında.
- Eksik kanıt: üretim `data/news_cache.json` + `data/posted_news.json`'in etiketli numunesi. Sonraki ölçüm:
  kullanıcı onayıyla **dışarı alınmış snapshot** üzerinde `python -m tools.news_dedup_replay` ve
  `python -m core.shadow_matcher_measure` koşmak; (a) varyant açığı sıklığı, (b) gerçek mükerrerlerin
  0.62/0.60 altında kalma oranı, (c) `medium` sınıfının oluşturulması.
- Altın eşik önerisi (ölçüm sonrası karar için): otomatik engellemede "farklı haberde yeni FP yok + mevcut mükerrer
  kapanma oranı korunur" koşulu; bu koşul sağlanmadıkça canlı değişiklik beklenmez.

## Test ve doğrulama (bu iş)

- Tam paket: `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider --junitxml=...`
  → **935 passed, 4 skipped, 361 subtests passed, 0 failed** (11m36s; JUnit `tests=1300, failures=0, errors=0, skipped=4`).
- `git diff --check`: temiz (değişiklik yok). İlgili dosyalarda AST/`py_compile` kontrolü de geçiyor.
