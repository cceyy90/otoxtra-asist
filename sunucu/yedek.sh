#!/usr/bin/env bash
# Şifreli tam yedek: .env (anahtarlar) + data/ + queue/ + kodlar. Telegram'a gönderir.
# Elle çalıştır:  bash sunucu/yedek.sh
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE"

env_oku() { grep -E "^$1=" "$BASE/.env" 2>/dev/null | head -n1 | cut -d= -f2- || true; }

YEDEK_SIFRESI="$(env_oku YEDEK_SIFRESI)"
if [ -z "$YEDEK_SIFRESI" ]; then
  echo "HATA: .env içinde YEDEK_SIFRESI boş. Önce doldur."; exit 1
fi
export YEDEK_SIFRESI

TOKEN="$(env_oku TELEGRAM_BOT_TOKEN)"
CHAT="$(env_oku TELEGRAM_CHAT_ID)"

mkdir -p backups
DAMGA="$(date +%Y%m%d-%H%M)"
TAR="backups/otoxtra-yedek-${DAMGA}.tar.gz"
ENC="${TAR}.enc"

tar czf "$TAR" -C "$BASE" \
  --exclude=./.git --exclude=./.venv --exclude=./logs --exclude=./backups \
  --exclude='__pycache__' --exclude='*.pyc' --exclude=./.pytest_cache .

openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:YEDEK_SIFRESI -in "$TAR" -out "$ENC"
rm -f "$TAR"

# Doğrulama: şifre çözülüp arşiv okunabiliyor mu?
if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:YEDEK_SIFRESI -in "$ENC" | tar tz >/dev/null 2>&1; then
  echo "HATA: Yedek doğrulanamadı, dosya silindi."; rm -f "$ENC"; exit 1
fi

# Son 7 yedeği tut
ls -1t backups/*.enc 2>/dev/null | tail -n +8 | xargs -r rm --

BOYUT=$(stat -c %s "$ENC")
echo "[$(date '+%F %T')] Yedek hazır: $ENC (${BOYUT} bayt)"

if [ -n "$TOKEN" ] && [ -n "$CHAT" ]; then
  if [ "$BOYUT" -lt 49000000 ]; then
    curl -sS --max-time 120 -F "chat_id=${CHAT}" -F "document=@${ENC}" \
      -F "caption=otoXtra yedek ${DAMGA} (şifreli)" \
      "https://api.telegram.org/bot${TOKEN}/sendDocument" >/dev/null \
      && echo "Telegram'a gönderildi." || echo "UYARI: Telegram'a gönderilemedi (yedek sunucuda duruyor)."
  else
    echo "UYARI: Yedek 49 MB'tan büyük, Telegram'a gönderilmedi."
  fi
fi
