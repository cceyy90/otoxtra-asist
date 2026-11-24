#!/usr/bin/env bash
# Kodun çekildiği GitHub adresini değiştirir (yeni hesaba/depoya geçince).
#   bash sunucu/adres_degistir.sh https://github.com/YENI_KULLANICI/otoXtra-bot.git
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE"
ADRES="${1:-}"
if [ -z "$ADRES" ]; then echo "Kullanım: bash sunucu/adres_degistir.sh YENI_ADRES.git"; exit 1; fi
git remote set-url origin "$ADRES"
git fetch -q origin main
echo "Adres güncellendi. Son sürüm: $(git rev-parse --short FETCH_HEAD)"
git merge --ff-only -q FETCH_HEAD 2>/dev/null && echo "Kod güncel." || echo "UYARI: Kod otomatik birleştirilemedi (yerel fark var)."
