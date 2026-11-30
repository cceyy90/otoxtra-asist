#!/usr/bin/env bash
# Telegram /guncelle ve /geri_al için güvenli işlem giriş noktası.
# Çıktının son satırı SONUC: <etiket> biçimindedir.
set -u

BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || { echo "SONUC: DEPO_YOK"; exit 3; }
exec /usr/bin/python3 -m sunucu.guncelleme_islemi "$@"
