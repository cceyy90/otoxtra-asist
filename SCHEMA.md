# otoXtra BOT — ANA ŞEMA v6.0 (MODÜLER MİMARİ)
> **BU DOSYA NEDİR?**
> Projenin tam haritası. Her yeni YZ sohbetinde SADECE BU DOSYAYI yapıştır.
> YZ bunu okuyunca projeyi tanır, senden neye ihtiyacı olduğunu söyler.
> Bir şeyi değiştirmeden önce buraya bak.
> 
> **v6.0 GÜNCELLEME NOTU:**
> Devasa boyutlara ulaşan agent dosyaları (threads, fetcher, scorer, image)
> DRY (Kendini Tekrar Etme) prensibiyle alt modüllere bölünmüştür. 
> Artık proje çok daha hızlı, yönetilebilir ve hata ayıklamaya açıktır.
---
## PROJE DURUMU
```
Proje Adı      : otoXtra Facebook/Threads/Instagram Haber Botu
Mimari         : Modüler Ajan Sistemi v6.0 (DRY Refactoring)
Son Güncelleme : 2024-05-21
Aktif Branch   : main
Bot Durumu     : Çalışıyor
```
---
## DOSYA YAPISI (Tam ve Güncel)
```
otoXtra-bot/
├── SCHEMA.md                         ← Proje haritası (bu dosya)
├── README.md                         ← Kurulum kılavuzu
├── requirements.txt                  ← Python bağımlılıkları
│
├── config/                           ← Kod bilmeden düzenlenebilir ayarlar
│   ├── sources.json                  ← RSS + Nitter feed kaynakları
│   ├── settings.json                 ← Tüm bot ayarları (posting/images/ai/threads)
│   ├── keywords.json                 ← Dahil/hariç kelime listeleri
│   ├── scoring.json                  ← YZ puan eşikleri
│   └── prompts.json                  ← YZ prompt metinleri (viral_scorer + post_writer + story_card_writer)
│
├── core/                             ← Ana motor katmanı (iş mantığı burada)
│   ├── runner.py                     ← Sunucu giriş noktası: saat kontrolü, kilit, zaman aşımı, Telegram hata bildirimi, log dosyası
│   ├── env_loader.py                 ← .env ve config/runtime.env dosyalarını okur
│   ├── orchestrator.py               ← v4.2 — Tüm ajanları sırayla çalıştırır
│   ├── ai_client.py                  ← v5.3 — Çok sağlayıcılı YZ istemcisi (Gemini/Groq/OpenRouter/HF)
│   ├── config_loader.py              ← JSON okuma/yazma + config doğrulama
│   ├── logger.py                     ← Merkezi log sistemi (UTC+3 Türkiye saati)
│   ├── helpers.py                    ← Genel yardımcılar (tekrar kontrolü, istatistik, tarih)
│   ├── state_manager.py              ← pipeline.json yöneticisi (aşama takibi)
│   ├── image_uploader.py             ← Görsel upload fallback servisi (Catbox/0x0/Telegraph/ImgBB)
│   └── image_generator.py            ← Sosyal medya kartı (IG Story) üreticisi
│
├── agents/                           ← Her ajan bir boru hattı aşamasını yönetir
│   ├── agent_fetcher.py              ← v8.0 — RSS çekme ve Filtreleme (ANA KÖPRÜ)
│   ├── fetcher_utils.py              ← v8.0 — URL/İstek yardımcıları, Nitter çevirici, tip dönüşümleri
│   ├── fetcher_nitter.py             ← v8.0 — Nitter HTML, FxTwitter API ve x.com og:image çekme
│   ├── fetcher_scrape.py             ← v8.0 — Makale sayfası HTML tarama ve metin çıkarma
│   │
│   ├── agent_scorer.py               ← v6.0 — YZ viral puanlama (ANA KÖPRÜ)
│   ├── scorer_contract.py            ← PR-3 — Üretim ve offline replay için ortak C/batch/başlık sözleşmesi
│   ├── scorer_helpers.py             ← v6.0 — AI cevaplarını makalelerle eşleştirme, puan dökümü
│   ├── scorer_engine.py              ← v6.0 — Batch puanlama motoru, tazelik/trend bonus hesaplama
│   │
│   ├── agent_writer.py               ← v5.7 — YZ ile Türkçe post yazma + kalite kontrolü + story card metni
│   │
│   ├── agent_image.py                ← v9.2 — Görsel işleme ana orkestratör (fail-closed yedek görsel)
│   ├── image_utils.py                ← v9.0 — Görsel URL doğrulama, limit kontrolü, perceptual hash
│   ├── image_nitter.py               ← v9.0 — Nitter/Twitter görsel adayları toplama
│   ├── image_processor.py            ← v9.0 — PIL ile boyutlandırma, logo watermark, fallback üretimi
│   ├── image_search.py               ← v3.1 — Akıllı yedek görsel: Wikipedia/Commons/CarAPI/Openverse + 'marka model yıl' + VISION kapısı
│   ├── image_scraper.py              ← v2.1 — HTML parse, JSON-LD, Script tag, retry+header, bg-image aday bulma
│   │
│   └── agent_publisher.py            ← v6.5 — Facebook + Threads + IG Story + Telegram yayıncısı
│
├── platforms/                        ← Platform API katmanları (karar vermez, sadece API çağrısı yapar)
│   ├── facebook.py                   ← v3.3 — Graph API v25.0 (tek/çoklu görsel)
│   ├── threads.py                    ← v6.0 — Threads API köprü dosyası (fallback zinciri)
│   ├── threads_api.py                ← v6.0 — Threads API iletişimi, token, container oluşturma
│   ├── threads_uploader.py           ← v6.0 — Görsel URL çözümleme ve public URL'ye çevirme
│   └── telegram.py                   ← Telegram mesaj gönderimi + görsel kuyruğu yönetimi
│
├── queue/
│   └── pipeline.json                 ← ⚠️ ELLE DOKUNMA — Bot her çalışmada yazar/okur
│
├── data/
│   ├── posted_news.json              ← ⚠️ ELLE DOKUNMA — Paylaşılan haberler + istatistikler
│   ├── news_cache.json               ← Ana haber havuzu (core.shadow_collector): tam haber nesnesi, zenginleştiren birleştirme (yeniden üretilebilir, 36 saat budanır)
│   ├── shadow_metrics.json           ← Ana haber toplama ölçümleri (sınırlı büyüyen kayıt; python -m core.shadow_collector --rapor)
│   ├── shadow_metrics.json.lock      ← Ölçüm yazma kilidi (flock; .calisiyor.lock'tan ayrı; --rapor modu dokunmaz)
│   ├── shadow_nitter_health.json     ← Ana haber toplayıcıya ÖZEL bağımsız Nitter sağlık/öncelik kaydı (`nitter_health.json`'a dokunmaz)
│   ├── nitter_health.json            ← ⚠️ ELLE DOKUNMA — Nitter instance sağlık/ban durumu (run'lar arası)
│   └── telegram_updates_state.json   ← ⚠️ ELLE DOKUNMA — Telegram güncelleme durumu
│
├── assets/
│   └── logo.png                      ← Şeffaf PNG, 500×500px önerilir
│
└── sunucu/
    └── baslangic/                    ← İlk kurulum için durum dosyası örnekleri (data/ ve queue/ boşsa buradan kopyalanır)
```
---
## BORU HATTI (Pipeline) — Çalışma Akışı
```
python -m core.orchestrator
         │
         ├─ 0. Başlangıç kontrolleri
         │   ├─ Günlük limit doldu mu? (max_daily_posts)
         │   ├─ Son paylaşımdan yeterli süre geçti mi? (min_post_interval)
         │   └─ Haftalık rapor gönderilecek mi? (Pazartesi kontrolü)
         │
         ├─ 1. FETCH — agent_fetcher.py (ve alt modülleri)
         │   ├─ [Ayrı zamanlayıcı: otoxtra-golge.timer] core.shadow_collector gündüz/gece ritmiyle
         │   │    fetch_all_feeds() çalıştırır (X profil HTML + bağımsız shadow_nitter_health
         │   │    failover + RSS) ve ham haberleri data/news_cache.json havuzuna yazar
         │   ├─ Yayıncı (orchestrator -> fetch_and_filter_news) ağ isteği yapmaz; doğrudan
         │   │    data/news_cache.json havuzunu ve shadow_metrics kaynak sağlığını okur
         │   ├─ Zaman filtresi (max_article_age_hours)
         │   ├─ Keyword filtresi (include/exclude keywords)
         │   ├─ Tekrar kontrolü (URL + başlık benzerliği + topic fingerprint)
         │   └─ Çıktı: pipeline.json → stages.fetch.output.articles[]
         │
         ├─ 2. SCORE — agent_scorer.py (ve alt modülleri)
         │   ├─ scorer_engine.py ile Haberleri 8'lik gruplar (batch) halinde YZ'ye gönder
         │   ├─ scorer_helpers.py ile AI yanıtlarını makalelerle eşleştir
         │   ├─ Viral puanlama: 0-100 arası tam sayı
         │   ├─ Tazelik bonusu eklenir (+4/+1/-4; nominal ve gerçek katkı ayrı)
         │   ├─ Trend bonusu eklenir (aynı konudan birden fazla kaynak varsa)
         │   ├─ F2: final ve base + gerçek trend eşiği birlikte sağlamalı
         │   └─ Çıktı: selected_article, top_articles, cooldown_candidates (puanlı)
         │
         ├─ 3. WRITE — agent_writer.py
         │   ├─ En yüksek puanlı haber seçilir
         │   ├─ YZ'ye post yazdırılır (post_writer promptu = otoXtra'nın TEK sesi:
         │   │    Threads/X dili; Facebook'ta da AYNI metin, AYNI dil yayınlanır)
         │   ├─ Prompta son 3 paylaşımın açılış cümlesi eklenir (tekrar kırma)
         │   ├─ Kalite kontrol: uzunluk, satır sayısı, yabancı alfabe, İngilizce oran
         │   ├─ Ezber açılış kalıbı ('asıl mesele' vb.) varsa → 1 kez yeniden yazım
         │   │    (başarısızsa ORİJİNAL metin korunur, paylaşım durmaz)
         │   ├─ Başarısız olursa → otomatik onarım denemesi (1 kez, aynı Threads sesi)
         │   ├─ O da başarısız olursa → fallback post (başlık + özet + iddia kapanışı)
         │   ├─ Story card için ÖZEL başlık + alt metin üretilir (story_card_writer)
         │   └─ Çıktı: pipeline.json → stages.write.output{post_text, story_card_title, story_card_subtitle}
         │
         ├─ 4. IMAGE — agent_image.py (ve alt modülleri)
         │   ├─ image_scraper.py ile görsel aday listesi derlenir
         │   ├─ Nitter/Twitter haberlerde image_nitter.py (FxTwitter API) kullanılır
         │   ├─ image_utils.py ile profil fotosu URL'leri ve gürültü filtrelenir
         │   ├─ Boyut/oran kontrolü (min 738×400, oran 0.7-2.3)
         │   ├─ Perceptual hash ile duplikasyon elenir
         │   ├─ image_processor.py ile Logo watermark eklenir (sağ-alt köşe, %12 boyut)
         │   ├─ Görsel yoksa image_search.py devreye girer: AI marka+model sorguları
         │   │   ile DDG adayları toplanır, her aday Gemini VISION ile doğrulanır;
         │   │   alakasız görseller REDDEDİLİR, hiç uygun görsel yoksa text-only
         │   ├─ Görsel yine yoksa → image_source="no_image" (publisher text-only geçer)
         │   └─ Çıktı: pipeline.json → stages.image.output{image_path, image_paths[], image_source}
         │
         └─ 5. PUBLISH — agent_publisher.py
             ├─ Puan eşiği ve rastgele atlama kontrolü
             ├─ Facebook paylaşımı (tek/çoklu görsel veya text-only)
             ├─ Threads paylaşımı (mode'a göre: text_only/text_and_image/carousel)
             │   └─ Görsel fallback zinciri (bkz. aşağıdaki bölüm)
             ├─ Telegram bildirim gönderimi
             ├─ posted_news.json güncellenir (kayıt + istatistik)
             └─ Çıktı: pipeline.json → stages.publish.output.fb_post_id
```
---
## THREADS GÖRSEL FALLBACK ZİNCİRİ
```
post_with_image(message, image_path, article)  [threads.py üzerinden başlar]
  │
  ├─ ADIM 1: Orijinal URL (article dict'inden) ← threads_uploader.py ile çözümlenir
  │   └─ article["image_candidates"], article["image_url"], article["rss_image_url"]
  │   └─ Başarılı → BİTİR ✅
  │   └─ Başarısız → ADIM 2
  │
  ├─ ADIM 2: Catbox.moe upload ← core/image_uploader.py üzerinden
  │   └─ Başarılı → BİTİR ✅
  │   └─ Başarısız → ADIM 3
  │
  ├─ ADIM 3: 0x0.st upload ← core/image_uploader.py üzerinden
  │   └─ Başarılı → BİTİR ✅
  │   └─ Başarısız → ADIM 4
  │
  ├─ ADIM 4: Telegraph upload ← core/image_uploader.py üzerinden
  │   └─ Başarılı → BİTİR ✅
  │   └─ Başarısız → ADIM 5
  │
  ├─ ADIM 5: ImgBB upload ← core/image_uploader.py üzerinden
  │   └─ Başarılı → BİTİR ✅
  │   └─ Başarısız → ADIM 6
  │
  └─ ADIM 6: Metin-only fallback ← SON ÇARE (threads_api.py post_text)
      └─ post_text(message) — görsel olmadan paylaşılır
```
---
## YZ SAĞLAYICI YEDEKLEME ZİNCİRİ (ai_client.py v5.3)
```
ask_ai(prompt)
  │
  ├─ GEMINI STACK (5 model, cascade)
  │   ├─ gemini-2.5-flash          ← Ana model (thinking destekli, thinking_budget=0)
  │   ├─ gemini-2.5-flash-lite     ← Hafif/hızlı
  │   ├─ gemini-2.0-flash          ← Stabil
  │   ├─ gemini-2.0-flash-lite     ← Stabil hafif
  │   └─ gemini-1.5-flash          ← Son yedek
  │
  ├─ GROQ STACK (3 model, cascade)
  │   ├─ llama-3.3-70b-versatile   ← Groq birincil
  │   ├─ llama-3.1-70b-versatile   ← Yedek 1
  │   └─ llama-3.1-8b-instant      ← Yedek 2 (hızlı)
  │
  ├─ OPENROUTER (openai/gpt-4o-mini)
  │
  └─ HUGGINGFACE (mistralai/Mistral-7B-Instruct-v0.2)
Hata sınıflandırması:
  timeout        → 1 kez retry (exponential backoff 3-10s)
  rate_limit     → retry YOK, sonraki modele geç
  quota_exceeded → retry YOK, sonraki modele geç
  token_limit    → retry YOK, sonraki modele geç
  unavailable    → retry YOK, sonraki modele geç (503 FIX)
  internal_error → retry YOK, sonraki modele geç (500 FIX)
```
---
## DOSYA DETAYLARI
### config/settings.json — Tüm Bölümler
```jsonc
{
  "posting": {
    "max_daily_posts": 10,              // Günlük maksimum paylaşım (1-50)
    "random_delay_max_minutes": 5,      // Çalışmadan önce maksimum rastgele bekleme (dakika)
    "min_post_interval_hours": 0,       // Paylaşımlar arası minimum süre (saat kısmı)
    "min_post_interval_minutes": 30,    // Paylaşımlar arası minimum süre (dakika kısmı)
    "skip_probability_percent": 0,      // Rastgele atlama olasılığı (0=asla, 100=hep)
    "max_posts_per_run": 1,             // Tek çalışmada maksimum paylaşım
    "dry_run": false,                   // true = gerçek paylaşım YAPMA (test)
    "feed_fetch_delay_seconds": 0.35,   // Feed'ler arası bekleme (saniye)
    "feed_fetch_delay_jitter_seconds": 0.4, // Beklemeye eklenen rastgele jitter
    "feed_fetch_attempts": 1,           // Normal feed için tekrar deneme sayısı
    "feed_http_attempts": 3,            // Normal feed HTTP istek deneme sayısı
    "feed_http_base_wait_seconds": 1.5, // HTTP retry baz bekleme süresi
    "feed_http_timeout_seconds": 20,    // HTTP istek timeout
    "nitter_feed_fetch_attempts": 3,    // Nitter feed için tekrar deneme sayısı
    "nitter_http_attempts": 3,          // Nitter HTTP istek deneme sayısı
    "nitter_http_base_wait_seconds": 2.5,
    "nitter_http_timeout_seconds": 25,
    "nitter_instances": [
      "nitter.kareem.one", "nitter.meowing.monster", "nitter.netbub.com",
      "shitter.thepixora.com", "nitter.jaydenha.uk", "nitter.zebes.info",
      "nitter.kabii.moe", "nitter.wisq.net", "nt.vern.cc", "nitter.anoxinon.de",
      "nitter.freedit.eu", "x.n0g.xyz", "tw.eir-nya.gay"
    ],
    // ↑ Nitter RSS instance havuzu (son doğrulama: 2026-10-01, status.d420.de +
    //   canlı /rss probu). Entry döndüren İLK instance kullanılır. ENV override:
    //   NITTER_INSTANCES="host1,host2". sources.json'daki host havuzdaysa veya
    //   emekli listesindeyse (nitter.cf, nitter.net, xcancel.com ...) aday olarak
    //   DENENMEZ; sadece havuz dışı self-host instance'lar ilk sırada korunur.
    "nitter_instance_rotation": "sequential",  // sequential (round-robin) | random | sticky
    // ↑ Yükün tek instance'a yığılmasını engeller (public instance'lar scrape
    //   istemiyor; sık istek ban/rate-limit/bot-challenge getiriyor).
    "nitter_max_instances_per_feed": 5,        // Feed başına denenecek maksimum instance
    "nitter_instance_failure_threshold": 2,    // Kaç ardışık hatada instance sona atılsın (degraded)
    "nitter_instance_block_minutes": 60,       // 429/403/bot-challenge sonrası devre dışı süresi
    "nitter_health_state": true,               // Durumu data/nitter_health.json'a yaz (run'lar arası hafıza)
    "nitter_canonicalize_links": true,         // Tweet linklerini x.com'a kanonikleştir
    "nitter_feed_delay_seconds": 2.0,          // Nitter feed'ine istek atmadan önce bekleme
    "nitter_feed_delay_jitter_seconds": 2.5,   // ↑ buna eklenen rastgele jitter
    "nitter_instance_delay_seconds": 1.5,      // Failover'da instance'lar arası bekleme
    "nitter_instance_delay_jitter_seconds": 2.0
  },
  "images": {
    "add_logo": true,                   // Görsele logo watermark eklensin mi?
    "logo_position": "bottom_right",    // Logo konumu: bottom_right / bottom_left / top_right / top_left
    "logo_opacity": 0.7,                // Logo saydamlığı (0.0-1.0)
    "logo_size_percent": 12,            // Logo boyutu: görsel genişliğinin yüzdesi (1-100)
    "feed_image_width": 1200,           // Fallback görsel genişliği (piksel)
    "feed_image_height": 630,           // Fallback görsel yüksekliği (piksel)
    "enable_article_image_scrape": true,  // Makale sayfasından görsel çekilsin mi?
    "enable_fetch_article_image_scrape": true, // Fetch aşamasında da scrape yapılsın mı?
    "max_candidates_per_article": 20,   // Makale başına maksimum görsel aday sayısı
    "max_article_scrapes_per_feed": 10, // Feed başına maksimum makale scrape sayısı
    "max_images_per_news": 4,           // Haber başına maksimum görsel sayısı (Facebook çoklu görsel)
    "perceptual_hash_threshold": 8      // Görsel duplikasyon eşiği (0-64, düşük=katı)
  },
  "news": {
    "max_article_age_hours": 24,        // Bu saatten eski haberler elenir
    "max_articles_per_source": 10,      // Kaynak başına maksimum haber sayısı
    "min_summary_length": 30,           // Özet minimum karakter uzunluğu
    "shared_variant_cooldown_hours": 3, // Aynı konunun varyantı için bekleme süresi
    "smart_cutoff_grace_minutes": 90    // Akıllı zaman filtresi kesme noktası = son PAYLAŞIM - grace.
                                        // Paylaşım olmayan saatlerde pencere otomatik genişler,
                                        // yarışta kaybeden taze haberler tekrar değerlendirilir.
  },
  "duplicate_detection": {
    "title_similarity_threshold": 0.8,  // Başlık benzerlik eşiği (0.0-1.0) — aynı çalışmadaki batch dedup
    "keyword_overlap_threshold": 0.7,   // Anahtar kelime örtüşme eşiği — batch dedup
    "posted_title_similarity_threshold": 0.62,      // 30 günlük GEÇMİŞE karşı başlık eşiği (kalıp başlıklar
    "posted_fingerprint_similarity_threshold": 0.6  // engellenmesin diye batch'ten yüksek; aynı haberin
                                                    // siteler arası kopyaları 0.65-0.83 bandında yakalanır)
  },
  "ai": {
    "temperature": 0.65,                // YZ yaratıcılık seviyesi (0.0-2.0)
    "max_output_tokens": 1400,          // Maksimum YZ çıktı token sayısı
    "enable_gemini": true,              // Gemini stack aktif mi?
    "enable_groq": true,                // Groq stack aktif mi?
    "enable_openrouter": true,          // OpenRouter aktif mi?
    "enable_huggingface": true,         // HuggingFace aktif mi?
    "retry_attempts": 2,                // Her model için maksimum deneme sayısı
    "retry_base_wait_seconds": 3.0,     // Retry baz bekleme süresi
    "retry_max_wait_seconds": 10.0,     // Retry maksimum bekleme süresi
    "gemini_model": "gemini-2.5-flash", // ← Varsayılan Gemini modeli (ai_client.py GEMINI_MODELS listesi önceliklidir)
    "groq_model": "llama-3.3-70b-versatile",
    "openrouter_model": "openai/gpt-4o-mini",
    "hf_model": "mistralai/Mistral-7B-Instruct-v0.2"
  },
  "threads": {
    "enabled": true,                    // Threads paylaşımı aktif mi?
    "mode": "text_and_image"            // text_only | text_and_image | text_image_carousel
  }
}
```
### config/scoring.json
```jsonc
{
  "thresholds": {
    "publish_score": 40,    // Normal eşik; eşitlik geçerlidir
    "slow_day_score": 35    // Doğrulanmış 0–2 paylaşımda kullanılır; >=3 normal
  }
}
```
### config/sources.json — Feed Yapısı
```jsonc
{
  "feeds": [
    {
      "name": "Motor1 TR",              // Ekranda görünen ad
      "url": "https://tr.motor1.com/rss/news/all/",  // RSS feed URL
      "category": "otomobil",          // Bilgi amaçlı (şu an filtrelemede kullanılmıyor)
      "priority": "medium",            // high / medium / low — yüksek öncelikli feed'ler önce işlenir
      "language": "tr",                // Dil kodu
      "can_scrape_image": true,        // Bu siteden makale sayfası görsel çekme izni var mı?
      "enabled": true                  // false = feed atlanır
    }
    // Nitter feed örneği:
    // { "name": "Emre Ozpeynirci", "url": "https://nitter.kareem.one/eozpeynirci/rss", ... }
    // Nitter feed'ler otomatik tanınır (host havuzdan), instance rotasyonuyla çekilir,
    // görseller RSS içeriğinden + Nitter tweet sayfasından + FxTwitter API'den alınır.
    // NOT: Buradaki host sadece /kullanici/rss yolunu taşır; hangi instance'ın
    // deneneceğine posting.nitter_instances + rotasyon karar verir.
  ]
}
```
### config/keywords.json
```jsonc
{
  "include_keywords": [
    // Bu kelimelerden EN AZ BİRİ başlık/özette geçmelidir
    // Hiçbiri geçmiyorsa haber elenir
    "otomobil", "araba", "elektrikli", "Tesla", "BMW", ...
  ],
  "exclude_keywords": [
    // Bu kelimelerden HERHANGİ BİRİ geçiyorsa haber anında elenir
    "kaza", "çarpıştı", "yangın", "ölüm", "Nvidia", ...
  ]
}
```
### config/prompts.json — Üç Prompt
```
viral_scorer  → agent_scorer.py tarafından kullanılır
               Haberlerin 0-100 puanlanması, JSON dizisi formatı
               ÇIKTI: [{sira, baslik, puan, gerekce, detay{...}}]
post_writer   → agent_writer.py tarafından kullanılır
               Türkçe post yazma kuralları (v5.8: dil = otoXtra'nın Threads/X
               dili; Facebook'ta da aynı metin aynı dille çıkar, ayrı bir
               Facebook üslubu YOK)
               Bölümler:
                 • SALT BİLGİ ÇEKİRDEĞİ — haberin somut verisi (kim/ne/kaç/ne
                   zaman) metnin omurgası; en az 2 somut veri korunur, rakam ve
                   birim kaynaktaki gibi yazılır
                 • KANCA BANKASI — 7 farklı açılış yolu, aynı iskeletin her
                   postta tekrarlanması yasak
                 • KLİŞE YASAĞI — 'asıl mesele' tarzı ezber açılışlar yasak
                   (kod tarafında _enforce_hook_freshness ile de denetlenir)
                 • MARKA DOKUNULMAZLIĞI + tartışma dili (v5.7'den korunuyor)
               ÇIKTI: Sadece post metni (JSON değil, düz metin)
story_card_writer → agent_writer.py tarafından kullanılır
               Story kartı için ÖZEL başlık + alt metin üretimi
               Başlık TEK CÜMLE olmak zorundadır (kod ile de garanti edilir)
               Alt metin haberi açıklayan 2-4 CÜMLE olabilir (v5.6, ~460 karakter sınırı)
               Üslup post metniyle AYNI (v5.7: marka dokunulmazlığı + tartışma dili)
               ÇIKTI: {"baslik": "...", "alt_metin": "..."}
```
---
## MODÜL DETAYLARI
### core/orchestrator.py (v4.2)
**Görev:** Tüm ajanları sırayla çalıştırır, hataları yakalar, istatistik tutar.
**Önemli fonksiyonlar:**
- `_check_daily_limit()` → Günlük maksimum paylaşım kontrolü
- `_check_min_interval()` → Paylaşımlar arası minimum süre kontrolü
- `_send_weekly_report_if_needed()` → Her Pazartesi haftalık istatistik raporu → Telegram
- `_run_agent()` → Agent çağrısını try/except içinde güvenli çalıştırır
- `_record_error_stat()` / `_record_skip_stat()` → Haftalık istatistiklere kayıt
**Çevre değişkenleri (env) ile kontrol:**
```
PERSIST_STATE=true/false           → posted_news.json + pipeline.json yazılsın mı?
IGNORE_MIN_POST_INTERVAL=true/false → Min süre kontrolunu atla
```
---
### core/ai_client.py (v5.3 FIXED)
**Görev:** Çok sağlayıcılı YZ istemcisi. Tüm agent'lar buradan YZ çağrısı yapar.
**Ana fonksiyonlar:**
- `ask_ai(prompt, stage=None, max_tokens=...)` → Gemini → Groq → OpenRouter → HF sırasıyla dener
- `parse_ai_json(text)` → YZ yanıtından JSON parse eder (thinking modu artıkları temizlenir)
**Kritik düzeltmeler (v5.3):**
- `gemini-3.5-flash` gibi var olmayan modeller kaldırıldı → gerçek model listesi kullanılıyor
- `gemini-2.5-*` modellerinde `thinking_budget=0` ayarı → thinking metni + JSON karışıklığı önlendi
- 503 UNAVAILABLE ve 500 INTERNAL_ERROR → retry YOK, direkt sonraki modele geç
**GEMINI_MODELS listesi (ai_client.py içinde hardcoded, sırayla denenir):**
```python
GEMINI_MODELS = [
    "gemini-2.5-flash",        # Birincil
    "gemini-2.5-flash-lite",   # İkincil
    "gemini-2.0-flash",        # Üçüncül
    "gemini-2.0-flash-lite",   # Dördüncül
    "gemini-1.5-flash",        # Son yedek
]
```
---
### core/state_manager.py
**Görev:** `queue/pipeline.json` dosyasını okur/yazar. Aşama durumlarını takip eder.
**Aşamalar:** `fetch` → `score` → `write` → `image` → `publish`
**Durum değerleri:** `waiting` → `running` → `done` veya `error`
**Fonksiyonlar:**
- `init_pipeline(run_id)` → Yeni bir çalışma başlatır
- `set_stage(name, status, output, error)` → Aşama günceller
- `get_stage(name)` → Aşama verisini okur
- `get_status()` → Pipeline genel durumu: idle/running/completed/error
**pipeline.json yapısı:**
```json
{
  "run_id": "2026-05-05-09:03",
  "status": "completed",
  "started_at": "2026-05-05T09:03:12+03:00",
  "updated_at": "2026-05-05T09:08:44+03:00",
  "stages": {
    "fetch":   { "status": "done", "output": {"articles": [...]}, "error": null },
    "score":   { "status": "done", "output": {"articles": [...]}, "error": null },
    "write":   { "status": "done", "output": {"post_text": "..."}, "error": null },
    "image":   { "status": "done", "output": {"image_path": "...", "image_source": "meta_og"}, "error": null },
    "publish": { "status": "done", "output": {"fb_post_id": "..."}, "error": null }
  }
}
```
---
### core/helpers.py
**Görev:** Genel yardımcı fonksiyonlar. Her modülden import edilir.
**Önemli fonksiyonlar:**
- `get_turkey_now()` → UTC+3 Türkiye saati
- `get_posted_news()` / `save_posted_news()` → data/posted_news.json okur/yazar
- `is_already_posted(article, data)` → URL/başlık/fingerprint ile tekrar kontrolü
- `is_duplicate_article(a1, a2)` → İki haber arasında benzerlik kontrolü
- `generate_topic_fingerprint(title)` → Başlıktan stop-word temizlenmiş anahtar kümesi
- `is_similar_title(t1, t2, threshold)` → difflib ile başlık benzerliği
- `increment_action_trigger(data)` → Günlük tetiklenme sayacı
- `increment_weekly_share(data)` → Haftalık paylaşım sayacı
- `record_weekly_error(data, code, name)` → Haftalık hata kaydı
- `record_weekly_skip(data, reason)` → Haftalık atlama kaydı
- `get_weekly_stats(data, week_key)` → Haftalık istatistik özeti
- `is_shared_variant_in_cooldown(article, data)` → Aynı konunun son X saatte paylaşılıp paylaşılmadığı
---
### core/news_cache.py — Haber Havuzu (gölge önbellek, yeniden üretilebilir)
**Görev:** Gölge toplayıcının çektiği ham haberleri `data/news_cache.json` içinde
tek haber nesnesi olarak saklar. 36 saat budanır; `posted_news.json`'a dokunmaz.
**Canonical key:** `url:<kanonik url>` → yoksa `id:<id>` → yoksa
`ts:<kaynak>:<başlık>` (mevcut davranış korunur).
**Kayıt alanları:** `canonical_key`, `title`, `url`, `source`, `published_at`
(gerçek yayın zamanı), `fetched_at` (yeni alım zamanı), `text`, `summary`,
`source_name`, `source_priority`, `source_instance`, `nitter_url`, `language`,
`topic_fingerprint`, `image_url`, `rss_image_url`, `image_source`, `status_id`,
`x_account`, `x_account_info{}`, `can_scrape_image`, `trend_count`, `trend_bonus`,
`image_candidates[]`, `source_variants[{url,title,source}]`
(tam şema: `news_cache.ITEM_FIELDS`).
**Aynı key tekrar geldiğinde:** kayıt atılmaz, güvenli birleştirme yapılır —
boş gelen değer dolu değeri ezmez; `text`/`summary` için daha zengin (uzun) değer
korunur; kimlik alanlarında (`title`/`url`/`source`) dolu değer korunur; listeler
birleştirilir ve tekrarsız tutulur (mevcut adaylar/varyantlar kaybolmaz);
`trend_count`/`trend_bonus` en büyük değeri korur; `x_account_info` anahtar
bazında birleşir; semada olmayan mevcut alanlar da saklanır.
**Görsel kaynağı kuralı (`image_url` + `image_source`):** ikisi BİRLİKTE
değerlendirilir; `image_source` ile `image_url` hiçbir zaman çelişmez. `none` ve
`unknown` gerçek bir görsel kaynağı değildir (boş sayılır): `none` havuzun
"görsel yok" değeridir, `unknown` kaynak bilgisinin eksik olduğunu gösterir;
`no_image`/`fallback` ise yayınlama katmanının "görsel yok" değerleridir ve
anlamları korunur (text-only kararı bunlara bağlıdır). Hepsi bilinen gerçek bir
kaynak geldiğinde onunla değiştirilir. Görsel varken kaynak `none` olamaz.
Tüketiciler (`agent_publisher._prefer_text_only_on_fallback`,
`agents/image_utils._SOURCE_SCORE_BONUS`, `agent_image`, `tools/olcum`) `unknown`
değerini "görsel yok" saymaz; yalnızca `no_image`/`fallback` görseli attırır ve
`unknown` kaynak bonusu almaz. Kalite sırası `article` > `rss` > `none`/boş/
`unknown`'dur (`smart_search` `rss` kademesinde, `ai_search`/`headline_card` ara
kademelerde; bilinen kaynaklar dışındaki diğer gerçek kaynaklar `rss`
kademesinde). Daha iyi kaynağın görseli geldiğinde URL ve kaynak birlikte
güncellenir; daha zayıf/görselsiz gelen değer mevcut çifti ezmez. Görsel varken
kaynak `none`/boş olamaz (`unknown` yazılır); görsel yoksa kaynak `none` olarak
saklanır.
**Eski kayıt uyumluluğu (görsel çifti):** birleştirme öncesinde mevcut kaydın
çifti normalize edilir (`_normalize_existing_image_pair`), böylece `image_url`
dolu iken `image_source` `"none"`/boş kalmış eski kayıtlar çelişkiyi
kalıcılaştırmaz:
- `image_source` boş/`none` + kayıtlı `rss_image_url` dolu → kaynak veriden
  türetilir: `image_url` ile aynıysa `rss`, farklıysa `article` (URL korunur);
  türetilemiyorsa `unknown` yazılır (görsel korunur).
- `rss`/`article` gibi gerçek kaynaklar aynen korunur.
- `no_image`/`fallback` **ezilmez** (yayıncının text-only kararı); `image_url`
  kayıtta kalır ama görsel yayınlanmaz.
- `unknown` türetime tabi tutulmaz; gelen gerçek kaynak onu normal şekilde
  yükseltebilir.
**Görsel adayı tekrarı:** `image_candidates` için haber URL kanonikleştirmesi
UYGULANMAZ — sorgu parametreleri korunur (`?width=640` ile `?width=1280` farklı
görsel sürümleridir). Aynı görselin gerçek tekrarı (şema/host büyük-küçük harf,
`www.` öneki, varsayılan port, `#fragment` ve sondaki `/` farkı dışında birebir
aynı URL) yine engellenir; ilk (öncelikli) biçim korunur.
**Geriye dönük uyumluluk:** eski (dar) kayıtlar olduğu gibi okunur; zorunlu veri
göçü veya dosya sıfırlama yoktur. Yeni alanlar yalnızca haber tekrar geldiğinde
eklenir. `upsert_articles` dönüşü `added`/`skipped_duplicate`/`pruned`/
`total_cached` alanlarını korur; `skipped_duplicate` artık "yeni kayıt
oluşturulmadı, birleştirildi" anlamındadır ve `merged` alanı ayrıca raporlanır.
**Yazma:** atomik + fsync; bozuk dosya `news_cache.json.corrupt.<ts>` olarak
karantinaya alınır ve temiz başlanır.
---
### core/shadow_nitter_health.py — Gölge Nitter Sağlığı (bağımsız)
**Amaç:** Gölge toplayıcı Nitter instance'larının performansını KENDİ toplama
sonuçlarından ölçer ve sonraki çalışmalarda daha başarılı instance'ları öne alır.
**Kapsam sınırı:** Yalnızca gölge toplayıcı kullanır. Normal yayın akışı bu
modülü import etmez; normal `data/nitter_health.json` gölge çekimi sırasında
NE OKUNUR ne yazılır (normal bellek önbelleği de dolmaz/kirlenmez). Bu, gölge
çekiminde `agents/fetcher_utils.py` tarafındaki backend kancaları etkinken
`_load_nitter_health()`'in boş durum döndürmesiyle garanti edilir; aday listesi
`_nitter_candidate_urls_base(..., use_normal_health=False)` ile üretilir.
**Kalıcı kayıt:** `data/shadow_nitter_health.json` (atomik yazma, bozuk dosya
`.corrupt.<ts>` olarak karantinaya alınır, eksik/bozuk alanlar varsayılanla
doldurulur, kayıt yazma hatası toplamayı durdurmaz).
**Instance kaydı:** `successes`, `failures`, `consecutive_failures`,
`last_success_at`, `last_failure_at`, `last_error_class`, `last_status_code`,
`last_article_count`, `error_classes{}`, `state`, `cooldown_until`,
`cooldown_reason` (başarı oranı = successes / (successes + failures)).
**Hata sınıfları (ayrı değerlendirilir):** `http_403`, `http_404`, `http_429`,
`http_other` (5xx), `connection_error`, `dns_error`, `ssl_error`, `timeout`,
`bot_challenge`, `rate_limited`, `rss_disabled`, `empty_feed`, `unknown_error`.
Genel `except` dalında gelen istisna ADI kaynaklı nedenler (`readtimeout`,
`connecttimeouterror`, `connectionerror`, `proxyerror`, `sslerror`, `gaierror`)
gerçek sınıfına eşlenir; geçici ağ hataları `unknown_error` (30 dk) yerine
`timeout`/`connection_error` (10 dk), `dns_error` (15 dk), `ssl_error` (30 dk)
bekletmesine düşer.
**Bekletme:** 429/rate limit ~20 dk, zaman aşımı/bağlantı ~10 dk, 403/bot
doğrulama ~60 dk, 404/RSS kapalı ~360 dk; tekrar ettikçe süre ikiye katlanır
(üst sınır 720 dk). Süre dolunca instance yeniden denenir; instance silinmez,
kalıcı devre dışı bırakılmaz. Havuzun tamamı bekletmedeyse liste yine denenir.
**Öncelik kademeleri:** 0 = yakın zamanda başarılı, 1 = geçmişi olmayan/yeni,
2 = eski/başarı oranı düşük ama çalışan, 3 = son denemeleri hatalı (sona atılır).
Öncelik yalnızca bu kayıttan üretilir; rotasyon/failover ve tek instance'a
yığmama davranışı korunur (normal aday listesi `_nitter_candidate_urls_base`
ile üretilir, yalnızca sırası değişir; emekli instance/self-host/limit kuralları
normal kodda kalır). URL'ler yeniden KURULMAZ: her host için normal üretimin
verdiği orijinal aday URL'si korunur (özel port ve `http://` şeması kaybolmaz).
Self-host (havuz dışı) instance, normal toplayıcıda olduğu gibi gölgede de
sağlık puanından bağımsız olarak ilk aday kalır.
**Entegrasyon (monkey-patch YOK):** Fetcher modülleri hiçbir zaman geçici olarak
değiştirilmez. `agents/fetcher_utils.py` içindeki iki contextvar kancası
(`_NITTER_RESULT_RECORDER`, `_NITTER_CANDIDATE_PROVIDER`) yalnızca gölge çekimi
bağlamında `_ShadowNitterBackend` tarafından ayarlanır. Bu nedenle kayıtlar
başka thread'lerde, `with` bloğundan sonra kullanılan referanslarda ve sonraki
çalışmalarda normal `data/nitter_health.json` yoluna devam eder; kanca hata
verirse normal davranışa düşülür (toplama durmaz).
**İzolasyon:** `shadow_nitter_health.use_health_file(yol)` ile sağlık dosyası
bağlama özel (contextvar) değiştirilebilir; testler gerçek `data/` dosyasına
yazmaz.
**Ölçüm:** `shadow_metrics.json` kayıtlarına `nitter` bloğu eklenir
(`attempted_instances`, `successful_instances`, `failed_instances`,
`articles_per_instance{}`, `error_counts{}`, `top_instance`, `selection_source`,
`health_snapshot`). Eski kayıtlarda bu blok yoktur; okuyan taraf `.get("nitter")`
ile kontrol eder. `--rapor` son çalışmanın nitter özetini de yazdırır.
**ENV:** `SHADOW_NITTER_PRIORITY=false` → gölge önceliklendirmesini kapat;
`SHADOW_NITTER_HEALTH_STATE=false` → sağlık dosyasına yazma.
### agents/ Modül Ailesi — FETCH (v8.0)
**Ana Dosya:** `agent_fetcher.py` (Köprü)
**Alt Modüller:** `fetcher_utils.py`, `fetcher_nitter.py`, `fetcher_scrape.py`
**Görev:** RSS ve Nitter feed'lerinden haber çeker, filtreler, görsel adayları toplar.
**Akış:**
1. `sources.json` → feed listesi
2. Her feed için: feedparser ile RSS çek → `feedparser.FeedDict`
3. Her makale için:
   - Zaman filtresi (`max_article_age_hours`)
   - Keyword filtresi (include/exclude)
   - Tekrar/benzerlik kontrolü
   - Görsel URL adayları toplanır (`image_candidates[]`)
4. Nitter feed'ler → instance havuzundan **rotasyonla** çekilir (`_fetch_nitter_feed_response`):
   - `nitter_instances` havuzu `sequential` (round-robin) / `random` / `sticky` modda döndürülür
   - emekli instance'lar (nitter.cf, nitter.net, xcancel.com, nitter.catsarch.com, nuku.trabun.org,
     nitter.privacyredirect.com, shi.meowing.de, nitter.tiekoetter.com ...) hiç denenmez
   - instance'lar arasına jitter'lı bekleme konur (`nitter_instance_delay_seconds`)
   - 403/429/bot-challenge (Anubis, Cloudflare) / "no auth tokens" gören instance
     `nitter_instance_block_minutes` boyunca devre dışı (durum: `data/nitter_health.json`)
   - entry döndüren İLK instance kazanır; boş feed dönerse sıradaki denenir
5. Tweet URL çevirisi: `<instance>/user/status/ID` → `x.com/user/status/ID`
   (kanonik link; nitter sayfası `nitter_url` alanında ayrıca taşınır)
6. Görsel: RSS içeriğindeki `pbs.twimg.com` URL'leri → gerekirse Nitter tweet sayfası
   (instance failover ile) → `fetcher_nitter.py` / `image_nitter.py` içindeki FxTwitter API
**Çevre değişkenleri:**
```
FEED_FETCH_DELAY_SECONDS        → Feed'ler arası bekleme
FEED_HTTP_ATTEMPTS              → HTTP istek deneme sayısı
NITTER_FEED_FETCH_ATTEMPTS      → Nitter için tekrar deneme
NITTER_FAILOVER_TIMEOUT_SECONDS → Instance başına zaman aşımı (varsayılan: min(timeout, 15))
NITTER_INSTANCES                → Instance havuzunu override et ("host1,host2")
NITTER_INSTANCE_ROTATION        → sequential | random | sticky
NITTER_MAX_INSTANCES_PER_FEED   → Feed başına maksimum instance denemesi
NITTER_INSTANCE_BLOCK_MINUTES   → Rate-limit/challenge sonrası devre dışı süresi
NITTER_HEALTH_STATE             → false = data/nitter_health.json'a yazma
SHADOW_NITTER_PRIORITY          → false = gölge toplayıcıda bağımsız instance önceliğini kapat
SHADOW_NITTER_HEALTH_STATE      → false = gölge nitter sağlık dosyasına (data/shadow_nitter_health.json) yazma
NITTER_CANONICALIZE_LINKS       → false = linkleri x.com'a çevirme
NITTER_FEED_DELAY_SECONDS       → Nitter feed öncesi bekleme
NITTER_INSTANCE_DELAY_SECONDS   → Instance'lar arası bekleme
TEST_MODE=true                  → Filtreleri gevşetir, beklemeleri kapatır
```
**Makale dict yapısı (çıktı):**
```python
{
    "title": str,
    "link": str,                    # Haber URL (nitter tweet'lerinde kanonik x.com linki)
    "nitter_url": str,              # Tweet'in geldiği nitter sayfası (görsel/metin scrape için)
    "source_instance": str,         # Feed'i servis eden nitter instance host'u (log/teşhis)
    "summary": str,                 # Temizlenmiş özet (HTML tag'leri kaldırıldı)
    "published_at": datetime,       # Yayın tarihi
    "source_name": str,             # Feed adı (sources.json'daki "name")
    "source_priority": str,         # high / medium / low
    "image_url": str,               # Birincil görsel URL (varsa)
    "rss_image_url": str,           # RSS'teki <enclosure> / <media:content> URL
    "image_candidates": [str],      # Tüm görsel adayları (öncelik sırasına göre)
    "topic_fingerprint": str,       # Anahtar kelime parmak izi
    "freshness_hours": float,       # Yayından bu yana geçen süre (saat)
    "trend_count": int,             # Bu konuyu kaç kaynak ele alıyor
    "is_nitter": bool,              # Nitter kaynağından mı geldi?
}
```
---
### agents/ Modül Ailesi — SCORER (v6.0)
**Ana Dosya:** `agent_scorer.py` (Köprü)
**Alt Modüller:** `scorer_contract.py`, `scorer_helpers.py`, `scorer_engine.py`
**Görev:** Haberleri YZ ile 0-100 arasında puanlar, tazelik ve trend bonusu ekler.
**Kritik sabitler:**
```python
BATCH_SIZE = 8              # Tek YZ çağrısında maksimum haber sayısı
BATCH_DELAY_SECONDS = 3     # Batch'ler arası bekleme
_SCORER_MAX_TOKENS = 4000   # Puanlama için token limiti
CROSS_VALIDATE_THRESHOLD = 0.35  # Sıra eşleşmesi onayı için başlık benzerlik eşiği
```
**C temel kriterleri (toplam 100):** `guncellik 15`, `etkilesim_potansiyeli 20`,
`benzersizlik 25`, `gundem_gucu 25`, `paylasilabilirlik 15`. YZ bu beş kriteri ayrı
puanlar; `puan`/`base_ai_score` yalnızca toplamdır. Tazelik ve trend YZ tarafından
eklenmez. Detay yoksa geçmişe dönük oransal dağılım C ağırlıklarını kullanır ve
0–100 aralığında toplamı korur; mevcut A kayıtları sessizce C'ye çevrilmez.

**Tazelik bonusu (F1):**
```
0 <= yaş < 1 saat  → +4 puan
1 <= yaş < 3 saat  → +4 puan
3 <= yaş < 6 saat  → +4 puan
6 <= yaş < 12 saat → +1 puan
yaş >= 12 saat     → -4 puan
geçersiz/gelecek   → 0
```
`freshness_bonus` nominaldir; `freshness_bonus_applied` gerçek `guncellik` değişimidir
(0–15 sınırı). RSS'te kaynak tarihi yok/bozuksa toplama zamanı yayın tarihi yapılmaz.

**Trend bonusu (aynı konudan birden fazla kaynak):**
```
6+ kaynak → 12; 5+ → 10; 4+ → 8; 3+ → 6; 2+ → 3; aksi 0
raw = min(18, max(fetcher trend_bonus, count mapping) + source priority)
priority: high 2, medium 1, low/unknown 0
nominal = round(raw * confidence); confidence: score <20 .6, <55 .85, aksi 1
summary.strip() uzunluğu <25 ise nominal = max(0, nominal - 2)
```
Confidence, tazelik sonrası final skorla hesaplanır. `trend_bonus` nominaldir;
`trend_bonus_applied` yalnızca `gundem_gucu` bileşenindeki gerçek pozitif artıştır
(0–25 sınırı); `trend_bonus_raw` ham değerdir. F2, nominal trendi kullanmaz.

**F2 ve eşik:** `score >= T` **ve** `base_ai_score + trend_bonus_applied >= T`.
Eşitlik geçerlidir; eksik/geçersiz base veya gerçek trend fail-closed'dur. Negatif
tazelik final skoru düşürmeye devam eder. Varsayılan normal 40, sakin gün 35;
0–2 doğrulanmış paylaşım sakin, >=3 normal, bozuk/okunamayan sayaç normaldır.
Scorer ve publisher eşiği bağımsız değerlendirir; aradaki yarış korunur. Top3,
F2 öncesi tüm geçerli skorları kullanır; cooldown da F2'den bağımsızdır.

**Eşleşme algoritması (AI yanıtı ↔ makale):**
1. `request_id` tam eşleşmesi zorunlu; başka makaleye aktarılmaz.
2. `sira` batch içinde tek ve tam sayı olmalı; başlık normalize edilmiş tam eşleşme.
3. Eşleşmeyen yanıt için mevcut JSON onarımı; 1–10 ölçeği yalnızca retry ile düzeltilir.
**Puan alanları (AI'dan beklenen JSON):**
```json
{
  "request_id": "pr2-000001",
  "sira": 1,
  "baslik": "Tam haber başlığı",
  "puan": 72,
  "gerekce": "Kısa Türkçe gerekçe",
  "detay": {
    "guncellik": 12,
    "etkilesim_potansiyeli": 14,
    "benzersizlik": 18,
    "gundem_gucu": 20,
    "paylasilabilirlik": 8
  }
}
```
---
### agents/agent_writer.py (v5.2 FIXED)
**Görev:** En yüksek puanlı haber için Türkçe Facebook postu yazar.
**Kalite kontrol kuralları:**
```
✅ Uzunluk: 80-1800 karakter
✅ Satır sayısı: 3-15 satır
✅ Yabancı alfabe: Çince/Japonca/Arapça/Kiril karakterler YASAK
✅ İngilizce oran: Tüm kelimelerin %20'sinden azı İngilizce olmalı
✅ Yasaklı CTA: "beğenmeyi unutmayın", "paylaşmayı unutmayın" YASAK
✅ Halüsinasyon tetikleyiciler: "işte o araçlar", "işte liste" YASAK
```
**Hata durumu akışı:**
```
YZ post üretir
  → Kalite kontrol geçerse → Kullan
  → Başarısız olursa → 1 kez "onarım" dene (farklı YZ promptu)
    → O da başarısız olursa → fallback_post() (başlık + özet, YZ kullanmaz)
```
**Fallback post formatı:**
```
BAŞLIK BÜYÜK HARF (max 90 karakter)
Özet (max 420 karakter)
Siz bu gelişme hakkında ne düşünüyorsunuz?
```
---
### agents/ Modül Ailesi — IMAGE (v9.0)
**Ana Dosya:** `agent_image.py` (Köprü)
**Alt Modüller:** `image_utils.py`, `image_nitter.py`, `image_processor.py`, `image_search.py`, `image_scraper.py`
**Görev:** Haberler için görsel bulur, indirir, boyut/oran kontrolü yapar, logo ekler.
**Görsel kaynak önceliği (düşük sayı = yüksek öncelik):**
```
0: meta_og, meta_twitter, nitter_still   ← En güvenilir
1: nitter_card, article_script, article_img
2: article_field, rss_field, article_candidates_field
3: unknown
```
**Minimum görsel boyutu:**
```
Genişlik: 738px
Yükseklik: 400px
Alan: 337.500px²
En-boy oranı: 0.7 — 2.3
```
**Nitter/Twitter görsel çekimi:**
```
Nitter tweet URL → RSS içeriğindeki pbs.twimg.com URL'leri (birincil kaynak)
  Boşsa → Nitter tweet sayfası (aynı havuzdan en fazla 3 instance denenir)
  Boşsa → FxTwitter API → JSON → media.photos[].url
  Profil fotosu URL'leri (/profile_images/, /profile_banners/) FİLTRELENİR
  Başarısız olursa → x.com HTML scrape (son çare)
```
**Görsel gürültü filtreleri:**
```
URL'de şunlar varsa GÖRSELİ ATLA:
  logo, icon, avatar, sprite, favicon, ads, pixel, author, profile,
  yazar, cookie, uygulama-indir, dh-oneriyor, dh-cookie,
  instagram-big, populer-
Path'te şunlar varsa GÖRSELİ ATLA:
  /banner/, /banners/, /ad-banner, /images/editor/,
  /profile_images/
```
**Logo watermark:**
```
Logo: assets/logo.png (şeffaf PNG)
Konum: settings.json → images.logo_position
Boyut: Görsel genişliğinin %logo_size_percent'i
Opaklık: logo_opacity (0.0-1.0)
```
**Makale sayfasından görsel çekme (öncelik 1) — v2.1:**
```
- Seçilen haberin sayfası scrape edilir: og:/twitter:/article: meta, itemprop,
  link[rel=image_src], <img> (src + 12 lazy attr + srcset), <source>,
  JSON-LD, script içi URL'ler, <a href> resim bağları, style background-image
- HTTP: 2 denemeli retry + browser header'ları (Accept/Accept-Language/Referer)
- Küçük <img> etiketleri erken elenir; HTTP durumu ve aday sayısı loglanır
- Teşhis aracı: python tools/diagnose_article_image.py "<haber_url>"
```
**Yedek görsel araması (haberde görsel yoksa) — v9.2 fail-closed:**
```
1) Sorgu: AI / deterministik 'marka model yıl' (yıl, başlık/özetten çıkarılır);
   araç dışı haberlerde (batarya, yazılım, vergi...) konu odaklı sorgular
2) Kaynak sırası: Wikipedia (pageimages) → Wikimedia Commons (dosya+kategori)
   → CarAPI (yalnızca marka+model) → Openverse (genel konu, ticari lisans)
   → DuckDuckGo (URL sinyal skoruna göre sıralı)
3) Her aday Gemini VISION ile doğrulanır:
   - require_vision=true  → yalnızca VISION onayıyla kabul (fail-closed)
   - Vision kullanılamıyorsa görsel REDDEDİLİR → text-only paylaşım
   - require_vision=false → eski fail-open davranış
4) Ayarlar: settings.json → images.fallback_require_vision (varsayılan true)
   veya env FALLBACK_REQUIRE_VISION=false
```
---
### agents/agent_publisher.py (v6.1)
**Görev:** Facebook, Threads ve Telegram'a paylaşım yapar.
**Mod tespiti:**
```python
image_source == "no_image" veya "fallback"
  → image_paths = []  →  text-only akışı
  → Logo eklenmez, görsel paylaşılmaz (v5.0: logo fallback KALDIRILDI)
image_source başka bir değer
  → Görsel listesi dolu  →  görsel ile paylaşım
```
**Facebook paylaşım akışı:**
```
image_paths boş   → facebook.post_text(message)
1 görsel          → facebook.post_photo(image_path, message)
2+ görsel         → facebook.post_photos(image_paths, message)
```
**Threads paylaşım akışı (settings.json threads.mode'a göre):**
```
text_only          → threads.post_text(message)
text_and_image     → threads.post_with_image(message, image_path, article)
                     (tam fallback zinciri — bkz. Threads Görsel Fallback)
text_image_carousel → threads.post_carousel(message, image_paths, article)
```
**Test modları (env değişkeni):**
```
TUM_PLATFORMLAR_TEST=true   → Facebook VE Threads'e paylaşım yok
SADECE_FACEBOOK_TEST=true   → Facebook'a paylaşım yok, Threads çalışır
SADECE_THREADS_TEST=true    → Threads'e paylaşım yok, Facebook çalışır
```
**Puan eşiği ve atlama:**
```
score < publish_score (veya slow_day_score)  → %100 atla
score >= threshold, margin < 10              → %2 şans atla
score >= threshold, margin 10-20             → %1 şans atla
score >= threshold, margin 20+               → hiç atla
```
---
### platforms/ Modül Ailesi — THREADS (v6.0)
**Ana Dosya:** `threads.py` (Köprü)
**Alt Modüller:** `threads_api.py`, `threads_uploader.py`
**API:** `https://graph.threads.net/v1.0`
**Fonksiyonlar:**
- `post_text(message)` → Metin paylaşımı (500 karakter otomatik kesme)
- `post_image(message, image_url)` → Public URL ile görsel (düşük seviye)
- `post_with_image(message, image_path, article)` → **ANA FONKSİYON** (tam fallback zinciri)
- `post_carousel(message, image_paths, article)` → Çoklu görsel (2-10 arası)
**Upload servisleri:**
```
_upload_catbox(image_path)    → Catbox.moe (API key yok, 200MB limit)
_upload_0x0(image_path)       → 0x0.st (API key yok, 512MB limit)
_upload_telegraph(image_path) → Telegraph (API key yok, 5MB limit)
_upload_imgbb(image_path)     → ImgBB (IMGBB_API_KEY opsiyonel, 32MB limit)
```
**Token temizleme:**
```python
# THREADS_ACCESS_TOKEN'daki gizli satır sonu/boşluk/tırnak otomatik temizlenir
token = token.replace('"', '').replace("'", '').replace('\n', '').strip()
```
**Metin kesme:**
```
500 karakterden uzun metinler son kelimeden (boşluktan) kesilir → "..." eklenir
```
---
### platforms/facebook.py (v3.3 ULTRA FIXED)
**API:** Graph API v25.0 (`https://graph.facebook.com/v25.0`)
**Fonksiyonlar:**
- `post_text(message)` → Sadece metin paylaşımı
- `post_photo(image_path, message)` → Tek görsel
- `post_photos(image_paths, message)` → Çoklu görsel (2-10 arası)
  - Her görsel önce `published=false` olarak yüklenir
  - Sonra `attached_media[]` ile tek post olarak yayınlanır
  - Payload boyut kontrolü: 1MB limit aşılırsa alternatif format denenir
**Retry mekanizması:**
- HTTP 5xx → retry (exponential backoff)
- API hata kodu 1/2/4/17/32/613 → retry
- "temporarily" / "try again" / "rate limit" → retry
- Diğer API hataları → anında çık
---
### platforms/telegram.py
**Görev:** Telegram'a metin mesajı gönderir. Haftalık rapor ve hata bildirimleri için.
**Ana fonksiyonlar:**
- `send_message(text)` → Düz metin mesaj gönderir
- `_build_grouped_candidates()` → Media group'ları birleştirir (Telegram görsel kuyruğu)
- `_load_state()` / `_save_state()` → `data/telegram_updates_state.json` yönetimi
---
## API KEYS (.env dosyası — sadece sunucuda durur, repoya girmez)
```
# Şablon: .env.ornek  →  sunucuda:  cp .env.ornek .env  ve değerleri doldur
# ZORUNLU — bunlar eksikse bot çalışmaz
FB_PAGE_ID                  Hedef Facebook sayfa ID'si
FB_ACCESS_TOKEN             Facebook sayfa erişim tokeni (60 günde bir yenilenmeli!)
GEMINI_API_KEY              Google AI Studio API key
GROQ_API_KEY                Groq API key
OPENROUTER_API_KEY          OpenRouter API key
HF_API_KEY                  HuggingFace API token
THREADS_USER_ID             Threads kullanıcı ID'si
THREADS_ACCESS_TOKEN        Threads erişim tokeni
TELEGRAM_BOT_TOKEN          Telegram bot token
TELEGRAM_CHAT_ID            Telegram sohbet/grup ID'si
# OPSİYONEL — yoksa da bot çalışır, sadece o adım atlanır
IMGBB_API_KEY               ImgBB upload API key (Threads görsel fallback zincirinde ADIM 5)
IG_USER_ID, IG_ACCESS_TOKEN Instagram Story
```
---
## SUNUCU ZAMANLAYICI (systemd otoxtra.timer + core/runner.py)
```
# Sunucu saat dilimi: Europe/Istanbul. systemd otoxtra.timer her saat başı runner'ı çağırır (eski cron satırının karşılığı):
0 * * * *  cd /opt/otoxtra && /var/lib/otoxtra/venv/bin/python -m core.runner

# Runner sadece config/settings.json -> posting.target_hours_tr saatlerinde çalışır:
# [6, 7, 8, 9, 11, 13, 15, 17, 19, 20]   (günde 10 çalışma, max_daily_posts=10)
# Saatleri değiştirmek için sadece o listeyi düzenle.
```
**Runner'ın yaptıkları:** `.env` + `config/runtime.env` yükler, hedef saat kontrolü yapar, aynı anda iki çalışmayı engeller (kilit), 35 dk süre sınırı koyar, loglara `logs/otoxtra.log` yazar (5 MB'da döner), hata/zaman aşımında Telegram'a bildirim gönderir.

**Elle çalıştırma seçenekleri (SSH'dan):**
```
python -m core.runner --simdi               → Hedef saat kontrolünü atla, hemen çalış
--tum-test                                  → Facebook ve Threads paylaşımı yapılmaz
--sadece-facebook-test / --sadece-threads-test
--gorsel-test                               → Sadece Telegram'a görsel atar
--skor-detay                                → Puan dökümü logunu aç
--gecikme-yok                               → Rastgele beklemeyi kapat
--aralik-atla                               → Min paylaşım aralığı kontrolünü atla
--kayit-yok                                 → data/ ve queue/ dosyalarına yazma
```
**Başarısız çalışmada Telegram bildirimi gönderilir:**
```
"Paylaşım yapılmadı.
Sebep: timeout (35 dk)
Çalışma başlangıcı: 2026-05-05 09:03:00 TR"
```
**Durum dosyaları** (`data/`, `queue/`) sunucuda yerel tutulur, git'e girmez. İlk kurulumda boşsa `sunucu/baslangic/` içindeki örneklerden kopyalanır.
---
## ÇEVRE DEĞİŞKENLERİ (ENV) — Tam Liste
```
# .env dosyasında (gizli, sunucuda):
GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY, HF_API_KEY
FB_PAGE_ID, FB_ACCESS_TOKEN
THREADS_USER_ID, THREADS_ACCESS_TOKEN
IMGBB_API_KEY, IG_USER_ID, IG_ACCESS_TOKEN (opsiyonel)
TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

# config/runtime.env içinde (gizli değil, repoda):
NEWS_MAX_AGE_HOURS=24
SHARED_VARIANT_COOLDOWN_HOURS=72
ENABLE_FETCH_ARTICLE_IMAGE_SCRAPE=false
MAX_IMAGES_PER_NEWS=1
FEED_FETCH_DELAY_SECONDS, FEED_FETCH_DELAY_JITTER_SECONDS, FEED_FETCH_ATTEMPTS
FEED_HTTP_ATTEMPTS, FEED_HTTP_BASE_WAIT_SECONDS, FEED_HTTP_TIMEOUT_SECONDS
NITTER_FEED_FETCH_ATTEMPTS, NITTER_HTTP_ATTEMPTS, NITTER_HTTP_BASE_WAIT_SECONDS, NITTER_HTTP_TIMEOUT_SECONDS

# Runner seçenekleriyle ayarlanır (python -m core.runner --help):
IMAGE_TEST_MODE, DEBUG_SCORE_BREAKDOWN, ENABLE_RANDOM_DELAY
TUM_PLATFORMLAR_TEST, SADECE_FACEBOOK_TEST, SADECE_THREADS_TEST
IGNORE_MIN_POST_INTERVAL, PERSIST_STATE

# Çalışma süresi sınırı (isteğe bağlı, .env'ye yazılır):
BOT_TIMEOUT_MINUTES=35

# Kod içinde okunur, doğrudan koda yazılmaz:
PERSIST_STATE         → orchestrator + publisher: JSON kaydı aktif mi?
IGNORE_MIN_POST_INTERVAL → orchestrator: Süre kontrolunu atla
DEBUG_SCORE_BREAKDOWN → agent_scorer: Detaylı puan logu
IMAGE_TEST_MODE       → agent_image: Sadece test kartı üretir, gerçek görsel yüklemez
```
---
## GELİŞTİRME REHBERİ
### Ayar Değişikliği (Kod Yazmadan)
| Ne Yapmak İstiyorsun            | Hangi Dosya    | Ne Değiştir                     |
|---------------------------------|----------------|---------------------------------|
| Günlük post sayısını artır      | settings.json  | posting.max_daily_posts         |
| Puan eşiğini düşür              | scoring.json   | thresholds.publish_score (40→35) |
| Yeni RSS kaynağı ekle           | sources.json   | feeds[] dizisine yeni obje ekle |
| Nitter kaynağı ekle             | sources.json   | url = "https://nitter.kareem.one/kullanici/rss" |
| Nitter instance havuzunu güncelle | settings.json | posting.nitter_instances (ölü instance'ları değiştir) |
| Nitter rotasyon modunu değiştir | settings.json  | posting.nitter_instance_rotation (sequential/random/sticky) |
| Nitter isteklerini yavaşlat     | settings.json  | posting.nitter_feed_delay_seconds + nitter_instance_delay_seconds |
| Kelime filtresi ekle            | keywords.json  | exclude_keywords listesine ekle |
| Yazım üslubunu değiştir         | prompts.json   | post_writer promptunu düzenle   |
| Görsel devre dışı bırak         | settings.json  | images.add_logo: false          |
| Threads'i kapat                 | settings.json  | threads.enabled: false          |
| Threads carousel modu           | settings.json  | threads.mode: "text_image_carousel" |
| Paylaşımlar arası süreyi artır  | settings.json  | posting.min_post_interval_minutes |
### Kod Değişikliği Gerekiyorsa
```
1. Bu SCHEMA.md'yi YZ'ye yapıştır
2. Hangi modülü, hangi fonksiyonu değiştirmek istediğini söyle
3. YZ'den TAM DOSYA al (kısmi değil)
4. Değişiklik PR olarak açılır, GitHub'da Merge edilir; sunucu son kodu kendisi çeker
```
---
## ÖNEMLI KURALLAR
```
config/*.json   → Kendin düzenleyebilirsin
data/           → ELLE DOKUNMA (bot yazar)
queue/          → ELLE DOKUNMA (bot yazar)
API anahtarları → ASLA koda yazma, sadece sunucudaki .env dosyasına
ImgBB           → Opsiyonel, olmadan da çalışır (Catbox/0x0/Telegraph key gerektirmez)
Logo yoksa      → assets/logo.png eksikse logo watermark atlanır (hata vermez)
Token süresi    → FB_ACCESS_TOKEN 60 günde bir yenilenmeli! Takvime hatırlatma koy.
```
---
## SIK SORUNLAR
| Sorun                          | Çözüm                                                             |
|--------------------------------|-------------------------------------------------------------------|
| Facebook'a paylaşmıyor         | FB_ACCESS_TOKEN süresi dolmuş → yenile (60 günde bir!)           |
| Hiç haber paylaşmıyor          | scoring.json → publish_score değerini düşür (40→35)              |
| Çok fazla paylaşıyor           | settings.json → max_daily_posts değerini düşür                   |
| Bot hiç çalışmıyor             | logs/otoxtra.log'a bak; `systemctl list-timers 'otoxtra*'` ile zamanlayıcı çalışıyor mu? Saat posting.target_hours_tr içinde mi? |
| Görsel gelmiyor                | image_nitter.py instance failover + FxTwitter API deniyor, Nitter boş dönüyorsa x.com scrape |
| Nitter kaynakları boş/error    | settings.json → posting.nitter_instances güncel mi? (status.d420.de) Log'da "Nitter instance havuzu" ve "sağlık durumu" satırlarına bak |
| Nitter rate-limit/ban yiyor    | nitter_feed_delay_seconds / nitter_instance_delay_seconds artır, nitter_instance_rotation "random" yap |
| Sürekli aynı instance deniyor  | data/nitter_health.json'a bak; NITTER_INSTANCE_ROTATION=sequential mi? |
| Gölge toplama az haber getiriyor | data/shadow_nitter_health.json'a bak (bekleyen/başarısız instance'lar); python -m core.shadow_collector --rapor |
| İngilizce metin geldi          | agent_writer.py v5.1 engelliyor, fallback devreye giriyor        |
| Groq "quota exceeded"          | ai_client.py otomatik OpenRouter/HF'e geçiyor                    |
| Gemini "thinking" metni geldi  | ai_client.py v5.3'te thinking_budget=0 ile düzeltildi            |
| pipeline.json bozuk            | queue/pipeline.json dosyasını sil; bot bir sonraki çalışmada yeniden oluşturur |
| Bot takıldı                    | 35 dk sonra otomatik durur ve Telegram'a bildirim gelir          |
---
## GÜNCEL ÖZELLİKLER
```
Modüler Mimari (v6.0)           : VAR (Devasa dosyalar bölündü, yönetim kolaylaştı)
RSS haber çekme                 : VAR (feedparser)
Nitter/Twitter desteği          : VAR (FxTwitter API v7.0)
Keyword filtresi                : VAR (include + exclude)
Zaman filtresi                  : VAR (max_article_age_hours)
Tekrar kontrolü                 : VAR (URL + başlık benzerliği + topic fingerprint)
Konu parmak izi                 : VAR (stop-word temizlenmiş anahtar kümesi)
Trend dedektörü                 : VAR (fetcher 5/10/15; scorer 3/6/8/10/12, ham maks +18)
YZ puanlama                     : VAR (0-100, batch=8, Gemini birincil)
YZ fallback zinciri             : VAR (Gemini 5 model → Groq 3 model → OpenRouter → HF)
YZ Türkçe kalite kontrolü       : VAR (İngilizce oran, yabancı alfabe, uzunluk, satır)
Tazelik bonusu                  : VAR (+4/+4/+4/+1/-4 puan, saate göre)
Facebook tek görsel paylaşımı   : VAR (Graph API v25.0)
Facebook çoklu görsel            : VAR (kodda duruyor, MAX_IMAGES_PER_NEWS=1 ile kapalı)
Facebook text-only paylaşımı    : VAR (görsel bulunamazsa)
Logo watermark                  : VAR (pozisyon/boyut/opaklık ayarlanabilir)
Günlük limit                    : VAR (max_daily_posts)
Sakin gün modu                  : VAR (slow_day_score 35: 0–2 paylaşım; >=3 veya okunamazsa 40)
Rastgele bekleme/atlama         : VAR (random_delay_max_minutes)
Geçmiş temizlik                 : VAR (30 gün — 30 günden eski kayıtlar silinir)
Haftalık rapor (Telegram)       : VAR (Pazartesi otomatik, actions/shares/errors/skips)
Threads metin paylaşımı         : VAR
Threads görsel paylaşımı        : VAR (fallback zinciri: Orijinal URL → Catbox → 0x0 → Telegraph → ImgBB → text-only)
Threads carousel paylaşımı      : VAR (2-10 görsel)
Threads 500 karakter limiti     : VAR (otomatik kesme, kelime ortasında kesmez)
Telegram hata bildirimi         : VAR (çalışma başarısız olursa / zaman aşımında)
Nitter görsel çekimi (FxTwitter): VAR (profil fotosu filtrelenir)
Gölge Nitter önceliği          : VAR (bağımsız sağlık kaydı: data/shadow_nitter_health.json)
Görsel duplikasyon kontrolü     : VAR (perceptual hash, threshold ayarlanabilir)
Instagram Story paylaşımı       : VAR (kart üretimi, IMAGE_TEST_MODE)
Twitter/X paylaşımı             : YOK
```
---
**Versiyon: 6.0 (Modüler Refactoring)** — Tüm kaynak kodlar satır satır okunarak ve optimize edilerek hazırlanmıştır.
```
