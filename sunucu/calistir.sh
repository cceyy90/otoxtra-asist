#!/usr/bin/env bash
# Saatlik çalıştırıcı (otoxtra.timer -> otoxtra.service): yalnızca runner'ı çalıştırır.
# Kod GÜNCELLEMEZ. Güncelleme yalnızca Telegram /guncelle komutuyla (sunucu/guncelle.sh) yapılır.
# Elle de çalıştırılabilir:  bash sunucu/calistir.sh --simdi --tum-test
#
# Kilit (data/.calisiyor.lock): runner ile aynı dosya. Güncelleme/geri alma bu kilidi alır;
# bot çalışırken güncelleme yapılmaz, güncelleme sürerken bot başlamaz.
# Kilit fd 9 ile runner'a devredilir; kod yüklemesi ile kilit arasında boşluk yoktur.
#
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || exit 1
PY="${OTOXTRA_VENV:-/var/lib/otoxtra/venv}/bin/python"
mkdir -p logs data

KILIT_DOSYASI="$BASE/data/.calisiyor.lock"
exec 9>>"$KILIT_DOSYASI"
if ! flock -n 9; then
  echo "[$(date '+%F %T')] Önceki çalıştırma veya güncelleme sürüyor (kilit dolu); bu tur atlandı."
  exit 0
fi
# ExecStartPre ile bu kilidin alınması arasındaki kesinti ihtimaline karşı,
# yarım işlem varsa runner başlatılmaz. Sonraki systemd açılışı kurtarır.
DURUM="${OTOXTRA_GUNCELLEME_DURUMU:-/var/lib/otoxtra/guncelleme}"
if [ -e "$DURUM/islem.json" ] || [ -L "$DURUM/islem.json" ]; then
  echo "[$(date '+%F %T')] Yarım güncelleme var; runner başlatılmadı."
  exit 1
fi
export OTOXTRA_RUNNER_LOCK_FD=9
exec "$PY" -m core.runner "$@"
