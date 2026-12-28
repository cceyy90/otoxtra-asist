# PR-3: skor, F1/F2 ve çevrimdışı A/B/C karşılaştırması

Bu belge PR-3 kapsamındaki kod ve sağlanan dışa aktarma için referanstır. Canlı
veri, model/API çağrısı, yayın veya deploy yapılmaz. Üretim özet uzunluğu 150 ve
mevcut temizleme davranışı değiştirilmemiştir; B/C temizleme yalnızca aşağıdaki
çevrimdışı araçtadır.

## Sözleşme

- C temel kriterleri: `guncellik 15`, `etkilesim_potansiyeli 20`, `benzersizlik 25`,
  `gundem_gucu 25`, `paylasilabilirlik 15`. YZ beş bileşeni ayrı puanlar; `puan`
  bunların toplamıdır. Tazelik ve trend YZ tarafından eklenmez.
- Eksik/boş detay için mevcut oransal fallback C ağırlıklarını kullanır; 0–100
  için toplam tamdır. A kayıtları sessizce C'ye çevrilmez; C sınırını aşan detay
  yeni YZ cevabı olarak fail-closed reddedilir.
- F1 nominal: `<1 +4`, `<3 +4`, `<6 +4`, `<12 +1`, `>=12 -4`;
  geçersiz/gelecek tarih `0`. Pozitif nominal en fazla 4. `freshness_bonus_applied`
  gerçek `guncellik` değişimidir; bileşen 0–15 arasında kalır.
- Trend formülü değişmedi: fetcher/scorer maksimumu, kaynak önceliği, tazelik
  sonrası confidence, kısa özet cezası, ham tavan 18 ve scorer sayım eşlemesi
  korunur. `trend_bonus` nominal, `trend_bonus_applied` gerçek `gundem_gucu`
  artışıdır (0–25). `trend_bonus_raw` güven/özet öncesi ham değerdir; nominal ve
  gerçek alanlar seçilen haber, top3 ve cooldown çıktılarında aynı adlarla taşınır.
  Nominal trend F2'ye sokulmaz. Aynı adayda bonusların tekrar çağrılması puanı
  değiştirmez; yeni skor turu önceki efektif trendi fetcher girdisi sanmaz ve gerçek
  gelen değeri korur. İç trend girdisi yalnızca pipeline'a verilen kopyadan çıkarılır;
  motorun orijinal adayındaki durum ve diğer alanlar korunur.
- F2: `score >= T` **ve** `base_ai_score + trend_bonus_applied >= T`. Eşitlik
  geçerlidir; eksik/geçersiz base veya gerçek trend fail-closed'dur. F2, skor,
  breakdown veya `score_valid` alanını değiştirmez ve AI/model hatası değildir.
  Final eşik üstündeyken base+gerçek trend nedeniyle elenenler `f2_rejected_count`
  ve `f2_rejected` loguyla görünür; top3/cooldown satırlarında `f2_eligible` ve
  `f2_rejected` ayrıdır. Hiç aday kalmazsa mevcut `skip_reason` korunur ve ek
  `f2_skip_reason` yalnızca bu durumda `f2_rejected` olur. Seçilen haber yoksa
  mevcut nominal sıfırlar korunur; base ve gerçek/ham bonus alanları `null` olur.
- Varsayılan eşik normal 40, sakin gün 35. Doğrulanmış 0–2 sakin, >=3 normal,
  bozuk/okunamayan sayaç normal. Scorer ve publisher bağımsız değerlendirir;
  aradaki yarış bilinçli olarak korunur.
- Top3, F2 öncesi tüm geçerli skorları kullanır. Cooldown adayları da tüm geçerli
  skorlardan kurulur; yalnızca seçilen çıkarılır. F2 hiç aday bırakmazsa
  `No article above threshold` soft skip, top3/top_score ve cooldown korunur.

## Porsche ve temel/final ayrımı

Sağlanan dışa aktarmada Porsche `base_ai_score=68`, `score=83`, nominal
`freshness_bonus=7`, nominal `trend_bonus=1`; breakdown toplamı 83, ancak
`68+7+1=76`. Bu kayıt A dönemine ait final görünümüdür; ham YZ cevabı ve gerçek
bonus alanları yoktur. 83 doğrulanmış bir C sonucu değildir; eksik veri
uydurulmaz, kayıt sessizce düzeltilmez veya C'ye çevrilmez.

Kodda temel puan yalnızca doğrulanmış YZ yanıtında yazılır. Bonuslar ayrı
bileşenlere uygulanır; final, breakdown toplamından yeniden hesaplanır. Yeni
geçerli kayıt için değişmez: `score = base_ai_score + freshness_bonus_applied +
trend_bonus_applied`. Bu değişmez sentetik/offline testle kanıtlanır; tarihsel
Porsche kaydının nedeni ham kayıt olmadan kesinleştirilemez.

## RSS tarih kanıtı

Dışa aktarmadaki aynı kaynakta iki farklı haber (Sahibinden ve AB/“Made in EU”)
aynı `2026-12-24T20:25:01.285308+03:00` değerini taşır; ikisinin `fetched_at`
değeri `17:30:45 UTC` civarındadır. Cache bağlamında aynı kaynakta üç farklı
haber de `2026-12-24T06:30:01.220322+03:00` değerini paylaşır. Bu, çalışma
başına tek `now_iso` üreten RSS fallback'iyle uyumludur; dışa aktarmada açık
kaynak-tarih bayrağı olmadığı için kesin kanıt değil, güçlü şüphedir.

Bu nedenle yalnızca RSS tarih çıkarımı düzeltildi: kaynakta geçerli yayın/güncelleme
tarihi yoksa boş döner; `now_iso` artık RSS yayın tarihi olarak kullanılmaz. Parsed
UTC tuple ve ham RSS/Atom tarihleri gerçek takvim/saat sınırlarıyla doğrulanır;
feedparser'ın geçersiz ISO tarihini sonraki güne/aya taşıması kabul edilmez. Yalnızca
ISO tarih (`2026-12-25`, `20261225` gibi) da geçerli yayın zamanı değildir: saat
olmadığından gece yarısı uydurulmaz; feedparser'ın ürettiği tuple bile kullanılmaz.
Aynı kural cache'in `published_at` ve legacy `published` girişlerinde de uygulanır;
yalnız tarih yeni kayıt oluşturmaz ve mevcut saatli tarihi ezmez. Geçerli `updated`
tarihi etkili tarih olarak kullanılabilir, ancak açık yayın kanıtı değildir.
Parantez içindeki bilinen offsetler (`GMT+3`, `UTC-5`) doğru işlenir. Bilinmeyen
tek timezone yorumu (`XYZ`) ham tarihten UTC üretmez; geçerli bir parsed tuple ayrı
kanıt olarak varsa korunur, yoksa tarih reddedilir. Açık sayısal/isimli timezone,
yorumdan önce gelir; sıradan açıklama yorumları mevcut davranışla yok sayılır.

Tarihsiz RSS haberleri akıştan düşmez: publisher'ın mevcut zaman filtresi onları
geçirir (tarihli adaylar olsa da); F1 nominal ve gerçek katkısı `0` olur. Cache'de
`published_at` boş kalır, `fetched_at` ayrı alım zamanı olarak yazılır. Aynı URL için
sonraki geçerli açık yayın tarihi mevcut tarihi düzeltebilir; tarihsiz/geçersiz veya
`updated`-only kayıt mevcut tarihi silmez/ezmez. `merge_item` varsayılan olarak
kanıt varsaymaz; yalnızca çağıranın açık doğrulama bayrağı mevcut tarihi değiştirebilir.
Cache yaşı için tarih yoksa mevcut `fetched_at` referansı korunur; yeni tutma veya
ilk görülme alanı eklenmez. X HTML
parser'ı zaten tarih gerektirir; X altyapısı değiştirilmedi. Eski cache kayıtlarındaki
geçerli görünen fallback değerleri, kaynak bayrağı olmadan geriye dönük olarak
silinmez/yeniden yazılmaz.

## Çevrimdışı A/B/C

`tools/pr3_scoring_replay.py` yalnızca yerel JSON okur; model/API çağırmaz.
A = mevcut ham özet, 150; B = çevrimdışı temizlenmiş özet, 150; C = çevrimdışı
temizlenmiş özet, 300. Üçünde aynı güncel scorer promptu kullanılır; bu, C skor
ağırlıkları ile aynı adı taşıyan ayrı bir özet deneyi etiketidir. Üretimle aynı
başlık normalizasyonu, 8'lik batch ve batch-local `sira` kullanılır; `model_input`
her batch için ayrı prompt listesi, `model_input_text` yalnızca okunabilir birleşik
önizlemedir. Temizleme yalnızca HTML/whitespace ve başlıkla eşleşen yayıncı
footer'ını kaldırır; içerik uydurmaz.

```bash
python -m tools.pr3_scoring_replay --input /tmp/arena-coding-uploads/pr3-agent-evidence.json --output /tmp/pr3-agent-replay-output.json
python -m tools.pr3_scoring_replay --input /tmp/arena-coding-uploads/pr3-agent-evidence.json --source cache
python -m tools.pr3_scoring_replay --input /tmp/arena-coding-uploads/pr3-agent-evidence.json --source all
```

`--output` mevcut dosyanın üzerine yazmaz. İsteğe bağlı `--results FILE`, daha
sonra kullanıcı onayıyla elde edilmiş `{ "A": [...], "B": [...], "C": [...] }`
sonuçlarını yalnızca offline karşılaştırır. Araç kendisi hiçbir sağlayıcıya gitmez.
Gerçek RSS/Atom XML fixture'ları `tests/fixtures/pr3_*_dates.xml` altındadır;
`tests/test_pr3_rss_integration.py` HTTP'yi fixture yanıtına bağlayıp cache,
publisher zaman filtresi ve scorer freshness akışını ağ/model çağrısı olmadan doğrular.

### Sağlanan kanıttaki kalite örnekleri

| Örnek | Tarihsel base/final | A/B/C özet uzunluğu | Gözlem |
|---|---:|---:|---|
| Togg gerçekleri | 35/42; fresh 7, trend 0 | 21/21/21 | Özet `Togg gerçekleri Video`; 300 daha fazla veri yaratmaz. |
| Sahibinden ikinci el fiyatlar | base yok/48 | 150/150/300 | 1000 karakter mevcut; export bildirimi 1164. 150 giriş cümlesinde keser; 300 Kasım verisine kadar gelir, fiyat rakamlarına değil. |
| Nissan Z Ariya yüzlü | 42/47; fresh 4, trend 1 | 66/66/66 | Kısa özet öğrencilerin tasarımını söylüyor; 300 değişmez. |
| Nissan/Toyota ortaklık X | base yok/46 | 150/150/300 | Başlık/özet uzun; 300 ortaklık bağlamının daha fazlasını taşır. |
| Leapmotor B03 | 68/73; fresh 7, trend 1 | 150/139/139 | A footer başlığına girer; B/C footer'ı kaldırır. Nominal toplam 76, final 73; ham kayıt yok. |
| Porsche Boxster | 68/83; fresh 7, trend 1 | 72/72/72 | Nominal toplam 76, final 83; ham kayıt yok. |
| Ferrari 80. yıl logosu | base yok/67 | 34/34/34 | Özet `2027 yılı için büyük planları var.`; 300 değişmez. |
| AB/“Made in EU” uzlaşı yok | base yok/59 | 150/150/300 | B footer'ı kaldırır (621→494); C 300 daha fazla bağlam taşır. |
| “Made in EU” yol haritası | base yok/50 | 150/150/184 | C özetin tamamını taşır; yeni yatırım destekleri görünür. |

Dışa aktarma: 8 snapshot, 7 kullanılabilir pipeline, 15 seçili/top/cooldown görünümü,
13 tam breakdown, 2 eksik; 38 journal kriter satırının `run_id` değeri yok, güvenli
birleştirilemez. 109 cache öğesi vardır; 200+ örnekli model değerlendirmesi yoktur.
Hiçbir model/API çağrısı yapılmadı; B/C'nin skor kalitesini iyileştirdiği iddiası
onaylı, eşleştirilmiş model sonuçları olmadan yapılamaz.
