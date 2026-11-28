#!/usr/bin/env bash
# Saatlik çalıştırıcı (otoxtra.timer -> otoxtra.service): yalnızca runner'ı çalıştırır.
# Kod GÜNCELLEMEZ. Güncelleme yalnızca Telegram /guncelle komutuyla (sunucu/guncelle.sh) yapılır.
# Elle de çalıştırılabilir:  bash sunucu/calistir.sh --simdi --tum-test
#
# Kilit (data/.calisiyor.lock): runner ile aynı dosya. Güncelleme/geri alma bu kilidi alır;
# bot çalışırken güncelleme yapılmaz, güncelleme sürerken bot başlamaz.
# Kilit, exec ÖNCESİ bırakılır (kilidi tutarak exec edilirse runner kendi kilidini alamaz).
#
# Telegram tüketimi: bu süreçte TELEGRAM_TUKETICI=ops ayarlanır; runner getUpdates ÇAĞIRMAZ.
# Tek getUpdates tüketicisi operasyon servisidir (otoxtra-ops.service, core/ops_bot.py).
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || exit 1
PY="$BASE/.venv/bin/python"
mkdir -p logs data

KILIT_DOSYASI="$BASE/data/.calisiyor.lock"
exec 9>>"$KILIT_DOSYASI"
if ! flock -n 9; then
  echo "[$(date '+%F %T')] Önceki çalıştırma veya güncelleme sürüyor (kilit dolu); bu tur atlandı."
  exit 0
fi
# Kilit exec ÖNCESİ bırakılır: runner kendi kilidini alabilsin.
flock -u 9 2>/dev/null || true
exec 9>&-

export TELEGRAM_TUKETICI=ops
exec "$PY" -m core.runner "$@"
