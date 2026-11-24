#!/usr/bin/env bash
# Cron her saat bunu çağırır: önce kodu güvenle günceller, sonra botu çalıştırır.
# Elle de çalıştırılabilir:  bash sunucu/calistir.sh --simdi --tum-test
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || exit 1
PY="$BASE/.venv/bin/python"
mkdir -p logs

env_oku() { grep -E "^$1=" "$BASE/.env" 2>/dev/null | head -n1 | cut -d= -f2- || true; }

if [ -d "$BASE/.git" ]; then
  ESKI="$(git rev-parse HEAD)"
  ADRESLER=("origin")
  YEDEK_ADRES="$(env_oku YEDEK_KOD_ADRESI)"
  [ -n "$YEDEK_ADRES" ] && ADRESLER+=("$YEDEK_ADRES")

  for adres in "${ADRESLER[@]}"; do
    if timeout 60 git fetch -q "$adres" main 2>/dev/null; then
      UZAK="$(git rev-parse FETCH_HEAD)"
      BOZUK="$(cat logs/.bozuk_surum 2>/dev/null || true)"
      if [ "$UZAK" != "$ESKI" ] && [ "$UZAK" != "$BOZUK" ]; then
        if git merge --ff-only -q FETCH_HEAD 2>/dev/null; then
          git diff --quiet "$ESKI" HEAD -- requirements.txt || "$BASE/.venv/bin/pip" install -q -r requirements.txt
          if "$PY" -m unittest discover -s tests -p "test_*.py" >/dev/null 2>&1; then
            echo "[$(date '+%F %T')] Kod güncellendi: ${ESKI:0:7} -> ${UZAK:0:7}"
          else
            git reset -q --hard "$ESKI"
            echo "$UZAK" > logs/.bozuk_surum
            echo "[$(date '+%F %T')] Yeni sürüm testleri geçemedi, ESKİ sürüme dönüldü (${UZAK:0:7})"
            "$PY" -m core.runner --bildir "Güncelleme geri alındı: yeni sürüm (${UZAK:0:7}) testleri geçemedi, bot eski sürümle çalışıyor." || true
          fi
        fi
      fi
      break
    fi
  done
fi

exec "$PY" -m core.runner "$@"
