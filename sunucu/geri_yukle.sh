#!/usr/bin/env bash
# Şifreli yedekten .env + data/ + queue/ dosyalarını bu kuruluma geri yükler.
#   bash sunucu/geri_yukle.sh /yol/otoxtra-yedek-20261124-0330.tar.gz.enc
# Kodların da yedekteki sürüme dönmesini istersen sonuna --kod ekle.
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DOSYA="${1:-}"
KOD="${2:-}"

if [ -z "$DOSYA" ] || [ ! -f "$DOSYA" ]; then
  echo "Kullanım: bash sunucu/geri_yukle.sh YEDEK_DOSYASI.tar.gz.enc [--kod]"; exit 1
fi

read -rsp "Yedek şifresi: " YEDEK_SIFRESI; echo
export YEDEK_SIFRESI

GECICI="$(mktemp -d)"
trap 'rm -rf "$GECICI"' EXIT

if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:YEDEK_SIFRESI -in "$DOSYA" | tar xz -C "$GECICI" 2>/dev/null; then
  echo "HATA: Şifre yanlış ya da dosya bozuk."; exit 1
fi

DAMGA="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BASE/backups/geri_yukleme_oncesi_$DAMGA"
for ogeler in .env data queue; do
  [ -e "$BASE/$ogeler" ] && cp -a "$BASE/$ogeler" "$BASE/backups/geri_yukleme_oncesi_$DAMGA/" || true
done

[ -f "$GECICI/.env" ] && cp -a "$GECICI/.env" "$BASE/.env" && chmod 600 "$BASE/.env"
[ -d "$GECICI/data" ]  && mkdir -p "$BASE/data"  && cp -a "$GECICI/data/."  "$BASE/data/"
[ -d "$GECICI/queue" ] && mkdir -p "$BASE/queue" && cp -a "$GECICI/queue/." "$BASE/queue/"

if [ "$KOD" = "--kod" ]; then
  for d in agents core platforms config tests tools assets sunucu; do
    [ -d "$GECICI/$d" ] && rm -rf "$BASE/$d" && cp -a "$GECICI/$d" "$BASE/$d"
  done
  for f in requirements.txt README.md SCHEMA.md PRIVACY.md .env.ornek .gitignore; do
    [ -f "$GECICI/$f" ] && cp -a "$GECICI/$f" "$BASE/$f"
  done
  echo "Kodlar da yedekteki sürüme döndürüldü."
fi

echo "Geri yükleme tamam: .env, data/, queue/ (eski hâli backups/geri_yukleme_oncesi_$DAMGA içinde)."
