# 🚗 otoXtra Bot

Detaylar için → [SCHEMA.md](SCHEMA.md) · PR-3 skor ve çevrimdışı A/B/C → [docs/PR3_SCORING.md](docs/PR3_SCORING.md)

## Çalışma şekli
- Bot **kendi sunucumuzda** çalışır. Ana haber toplayıcı (`otoxtra-golge.timer` → `sunucu/golge_topla.sh` → `python -m core.shadow_collector`) gündüz ~90 dakika, gece 150 dakika ritmiyle 19 kaynağı tarayarak haber havuzunu (`data/news_cache.json`) günceller. Saatlik zamanlayıcı (`otoxtra.timer`) her saat başı `sunucu/calistir.sh` ile `python -m core.runner` komutunu çağırır; runner sadece `config/settings.json` → `posting.target_hours_tr` saatlerinde çalışır ve kaynakları ağdan tekrar çekmeden doğrudan haber havuzundan okur. Kod otomatik güncellenmez; güncelleme yalnızca Telegram `/guncelle` ile manuel yapılır.
- Sunucu yönetimi (güncelleme, geri alma, kontrol (5 alan), sürüm durumu) Telegram komutlarıyla yapılır: `/guncelle`, `/geri_al`, `/kontrol`, `/surum`, `/yardim` (bkz. `sunucu/REHBER.md`). Servis: `otoxtra-ops.service`.
- Yedekler `otoxtra-yedek.timer` ile her gün 03:30'da alınır (şifreli, Telegram'a gönderilir).
- Gizli anahtarlar sunucudaki `.env` dosyasında durur (şablon: `.env.ornek`). Gizli olmayan ayarlar `config/runtime.env` içindedir.
- Elle test: `python -m core.runner --simdi --tum-test` (paylaşım yapmadan tam çalışma).

## Storage
- Çalışma durumu ve paylaşılan içerik geçmişi sunucudaki JSON dosyalarında tutulur (`data/posted_news.json`, `queue/pipeline.json`); git'e girmez
- 30 günden eski kayıtlar otomatik temizlenir
- Kişisel kullanıcı verisi toplanmaz/satılmaz
- Tüm API anahtarları sunucudaki `.env` dosyasında saklanır, repoya yazılmaz
