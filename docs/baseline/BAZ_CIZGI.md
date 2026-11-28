# BAZ ÇİZGİ (OTX-001)

**Baz commit:** `293cb6f4a9ed798f3a87b18d06bf950e1f1065c7` (main ucu, 2026-11-28)
**Üretim:** izole klon (`/tmp/baz-olcum`), `git checkout 293cb6f4`
**Durum:** OTX-001 kapsamında üretildi. Bundan sonraki **her** görev bu dosyayla karşılaştırır.

## 1. Ölçüm yöntemi ve sonuç

| Yöntem | Komut | Sonuç |
|---|---|---|
| unittest (tek yöntem) | `python -m unittest discover -s tests -p "test_*.py"` | **Ran 144 tests — OK** |
| pytest | `python -m pytest -q tests` | **ÇALIŞTIRILAMADI** — `pytest` ne `requirements.txt`'te ne de venv'de var |

**Karar gereken nokta (DUR):** OTX-001 kartı *iki* yöntem ister ve fark varsa nedenini raporlamayı
şart koşar. Proje standardı `requirements.txt` olduğu ve kural 16 yeni paket eklemeyi yasakladığı
için **pytest eklenmedi**; tek yöntem kullanıldı. Bu, kartın "iki yöntem" şartının **karşılanmadığı**
anlamına gelir ve başmimara bildirilmiştir. Onay gelirse `test_adlari.txt` aynen korunarak pytest
çıktısı ek dosya olarak üretilir.

## 2. Test adları
- Baz çizgi listesi: `docs/baseline/test_adlari.txt` (**144 ad**, sıralı).
- Biçim: `modül.Sınıf.metot`.
- Sonraki görevlerin eklediği testler **bu dosyaya yazılmaz**; ayrı ek dosyaya yazılır
  (örnek: `test_adlari_ek_otx105.txt`). Böylece baz çizgi sabit kalır ve fark ölçülebilir.

## 3. Koruma kuralları (plan 14.1/11)
1. `test_adlari.txt`'teki **hiçbir** test silinemez.
2. Hiçbir test `skip` ile atlanamaz (istisna: yalnızca donanım/ortam gerektiren testler,
   gerekçesi rapora yazılmak ve normal modda da çalışmak kaydıyla).
3. Test yeniden adlandırılamaz; beklenen değeri değiştirilemez.
4. Yeni testler yalnızca **eklenir**.
5. Fark raporu zorunludur: `comm -13 test_adlari.txt <(mevcut adlar)` = eklenenler,
   `comm -23` = **silinenler (boş olmalı)**.

## 4. `tests/` dosyalarının sha256 (baz commit)

```
a4c22458d2b2d73adebcacd82f8d36dccc2b5f4020e3575ba1e0bb9b93723379  tests/test_fetch_resilience.py
95df46bf1073e4e630922561cc481c9214a8be9d1117caa46870388094d72020  tests/test_final_verification.py
fa996caa87d979346767d888f15cb43d182ecf6b5d2342d023bbb92770c6b08a  tests/test_image_search.py
287682bbc80d87339aa4d9f9435e138a909d25c4e041b409977c5ea615e1adde  tests/test_kayit_yok.py
8b8592b7dc3651d992782217490c61600ff0497ccefead68fdabe305a0f69dd0  tests/test_runner.py
3a85ec3789273a749752e88a6f35f74896d3a879438670837a4b0ea56bb7b535  tests/test_safety_net.py
e4888b005ca5d989e02e12e8699b942218616533aa0e011010dc88aa859df408  tests/test_telegram_operational_only.py
a21e40458addf8e4b338c12fe68044d3d40b335ba2bd6ca10326a6a90d534edc  tests/test_telegram_token_redaction.py
032db90aabbc1e5284b5fe850e1c0c50e1b5f9df28949a4a44f5914c89e386fd  tests/test_writer_tone.py
```

**OTX-105 sonrası doğrulama (2026-11-28):** yukarıdaki 9 dosyanın **tamamı** hâlâ
**birebir aynı** sha256'ya sahiptir (`sha256sum` ile karşılaştırıldı). Yani baz çizgi test
dosyaları değiştirilmedi; yalnızca **yeni** dosya eklendi:
`tests/test_yedek_geri_yukleme.py`, `tests/test_calistir_guncelleme.py`.

## 5. Test sayısı değişimi

| Aşama | Test | Fark |
|---|---|---|
| Baz `293cb6f4` | 144 | — |
| OTX-105 (`3c1ba8b`/`6926a4e`) | 181 | +37 |
| OTX-104 (`5f4055b`) | 187 | +6 |

Silinen/atlanan/yeniden adlandırılan baz testi: **0**.

## 6. Ortam
Ayrıntı: `docs/baseline/ortam.txt` (Python 3.11.2, Ubuntu/glibc 2.36 türevi, `pip freeze`,
tests/ sha256'ları, test süresi).

## 7. Sınırlar
- Bu baz çizgi **sandbox** ortamında üretildi; Ubuntu 24.04 VPS'te aynı 144 testin geçtiği
  ayrıca doğrulanmalıdır (OPS-101, T1–T13).
- pytest kararı (yukarı §1) açıktır.
