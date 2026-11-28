#!/usr/bin/env bash
# OTX-105/OTX-115: v1 yedek fixture'ı üretir (tests/fixtures/yedek_v1.tar.gz.enc).
#
# Amaç: "eski yedekler yeni sürümle açılabiliyor mu" sorusunu, ELLE TAKLİT EDİLMİŞ
# bir arşivle değil, DEĞİŞTİRİLMEMİŞ baz sürümün yedek.sh betiğiyle üretilen gerçek
# bir yedekle yanıtlamak.
#
# Kurallar:
#   - Yalnızca SAHTE veri ve SAHTE parola (bkz. tests/test_yedek_geri_yukleme.py).
#   - Gerçek .env, token, üretim kaydı ASLA kullanılmaz.
#   - Geçici dizinde çalışır; depoya yalnızca .enc dosyası yazılır.
#
# Kullanım:
#   bash sunucu/fixture_uret.sh            # baz commit'ten (varsayılan: BAZ_COMMIT) üretir
#   bash sunucu/fixture_uret.sh --dogrula  # yalnızca mevcut fixture'ı doğrular
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE"

BAZ_COMMIT="${FIXTURE_BAZ_COMMIT:-293cb6f4a9ed798f3a87b18d06bf950e1f1065c7}"
SIFRE="test-parolasi-0001"
FIXTURE="$BASE/tests/fixtures/yedek_v1.tar.gz.enc"

log()  { echo "[$(date '+%F %T')] $*"; }
hata() { echo "HATA: $*" >&2; }

if [ "${1:-}" = "--dogrula" ]; then
  if [ ! -f "$FIXTURE" ]; then hata "fixture yok: $FIXTURE"; exit 1; fi
  YEDEK_SIFRESI="$SIFRE" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
      -pass env:YEDEK_SIFRESI -in "$FIXTURE" | tar tzf - | sort | sed 's/^/  /'
  log "Fixture açıldı: $FIXTURE ($(stat -c %s "$FIXTURE") bayt)"
  exit 0
fi

# 1) Baz sürümün yedek.sh betiğini al (çalışma ağacındaki dosya kullanılmaz!)
BAZ_BETIK="$(mktemp)"
trap 'rm -f -- "$BAZ_BETIK"' EXIT
if ! git show "${BAZ_COMMIT}:sunucu/yedek.sh" > "$BAZ_BETIK" 2>/dev/null; then
  hata "baz commit okunamadı: $BAZ_COMMIT (git show ${BAZ_COMMIT}:sunucu/yedek.sh)"
  exit 1
fi
log "Baz yedek.sh alındı: $BAZ_COMMIT ($(wc -l < "$BAZ_BETIK") satır)"

# 2) Sahte kurulum (yalnızca sahte veri)
GECICI="$(mktemp -d)"
trap 'rm -rf -- "$GECICI"' EXIT
KUR="$GECICI/kurulum"
mkdir -p "$KUR"/{data,queue,backups,sunucu,core}
cp "$BAZ_BETIK" "$KUR/sunucu/yedek.sh"
chmod 755 "$KUR/sunucu/yedek.sh"

cat > "$KUR/.env" <<'ENV'
# SAHTE: fixture içindir, gerçek sır değildir.
YEDEK_SIFRESI=test-parolasi-0001
TELEGRAM_BOT_TOKEN=sahte-token
TELEGRAM_CHAT_ID=sahte-chat
ENV
chmod 600 "$KUR/.env"

cat > "$KUR/data/posted_news.json" <<'JSON'
{
  "posts": [
    {"url": "https://ornek.test/haber/1", "baslik": "Sahte haber 1", "zaman": "2026-11-23T10:00:00+00:00"},
    {"url": "https://ornek.test/haber/2", "baslik": "Sahte haber 2", "zaman": "2026-11-23T12:30:00+00:00"}
  ]
}
JSON
cat > "$KUR/data/telegram_updates_state.json" <<'JSON'
{"last_update_id": 42}
JSON
cat > "$KUR/queue/pipeline.json" <<'JSON'
{"adim": "test", "kayitlar": []}
JSON
cat > "$KUR/core/sahte_modul.py" <<'PY'
"""Fixture için sahte kod dosyası."""
PY

# 3) Üret (baz betik; v1 biçimi)
cd "$KUR"
env -u YEDEK_SIFRESI bash sunucu/yedek.sh > "$GECICI/uretim.log" 2>&1 || {
  hata "baz yedek.sh başarısız:"; sed 's/^/  /' "$GECICI/uretim.log"; exit 1;
}
URETILEN="$(ls backups/otoxtra-yedek-*.tar.gz.enc | head -1)"
[ -n "$URETILEN" ] || { hata "yedek dosyası oluşmadı"; exit 1; }

# 4) Depoya yaz
mkdir -p "$BASE/tests/fixtures"
cp "$URETILEN" "$FIXTURE"
log "Fixture yazıldı: $FIXTURE ($(stat -c %s "$FIXTURE") bayt)"

# 5) Doğrula: açılıyor mu, beklenen üyeler var mı?
LISTE="$(YEDEK_SIFRESI="$SIFRE" openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
          -pass env:YEDEK_SIFRESI -in "$FIXTURE" | tar tzf - | sort)"
for beklenen in ./.env ./data/posted_news.json ./data/telegram_updates_state.json ./queue/pipeline.json; do
  if ! printf '%s\n' "$LISTE" | grep -qx -- "$beklenen"; then
    hata "fixture beklenen üyeyi içermiyor: $beklenen"; exit 1
  fi
done
log "Doğrulama geçti: $(printf '%s\n' "$LISTE" | wc -l) üye, sahte parolayla açılıyor."
log "SHA-256: $(sha256sum "$FIXTURE" | cut -d' ' -f1)"
