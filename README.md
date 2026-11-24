# 🚗 otoXtra Bot

Detaylar için → [SCHEMA.md](SCHEMA.md)

## Çalışma şekli
- Bot **kendi sunucumuzda** çalışır. Zamanlayıcı (cron) her saat başı `python -m core.runner` komutunu çağırır; runner sadece `config/settings.json` → `posting.target_hours_tr` saatlerinde çalışır.
- Gizli anahtarlar sunucudaki `.env` dosyasında durur (şablon: `.env.ornek`). Gizli olmayan ayarlar `config/runtime.env` içindedir.
- Elle test: `python -m core.runner --simdi --tum-test` (paylaşım yapmadan tam çalışma).

## Storage
- Çalışma durumu ve paylaşılan içerik geçmişi sunucudaki JSON dosyalarında tutulur (`data/posted_news.json`, `queue/pipeline.json`); git'e girmez
- 30 günden eski kayıtlar otomatik temizlenir
- Kişisel kullanıcı verisi toplanmaz/satılmaz
- Tüm API anahtarları sunucudaki `.env` dosyasında saklanır, repoya yazılmaz
