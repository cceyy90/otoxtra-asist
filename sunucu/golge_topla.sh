#!/usr/bin/env bash
# Ana haber toplayıcı çalıştırıcı (otoxtra-golge.timer -> otoxtra-golge.service).
# Gölge toplama mimarisiyle çalışır: yalnızca ham feed'leri news_cache.json'a yazar
# ve ölçüm kaydını data/shadow_metrics.json'a işler. Telegram göndermez, yayına dokunmaz;
# yayıncı haberleri ağdan tekrar çekmez, bu havuzdan okur.
# Elle de çalıştırılabilir:  bash sunucu/golge_topla.sh
#
# Kilit (data/.calisiyor.lock): runner/güncelleme/yedek ile AYNI dosya; kilidi
# core/shadow_collector.py non-blocking flock ile alır. Kilit doluysa (normal yayın,
# güncelleme veya yedek sürüyor) gölge toplama güvenle atlanır; kilit davranışı
# gevşetilmez.
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || exit 1
PY="${OTOXTRA_VENV:-/var/lib/otoxtra/venv}/bin/python"
mkdir -p logs data

# Yarım güncelleme varsa gölge toplama başlatılmaz (calistir.sh ile aynı önlem).
DURUM="${OTOXTRA_GUNCELLEME_DURUMU:-/var/lib/otoxtra/guncelleme}"
if [ -e "$DURUM/islem.json" ] || [ -L "$DURUM/islem.json" ]; then
  echo "[$(date '+%F %T')] Yarım güncelleme var; golge toplama atlandı."
  exit 0
fi

# Eski sürüme geri alımda modül yoksa birim hata sayılmasın: sessizce atla.
if [ ! -f "$BASE/core/shadow_collector.py" ]; then
  echo "[$(date '+%F %T')] core/shadow_collector.py yok (eski sürüm); golge toplama atlandı."
  exit 0
fi

exec "$PY" -m core.shadow_collector "$@"
