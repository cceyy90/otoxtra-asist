#!/usr/bin/env bash
# Cron her saat bunu çağırır: önce kodu güvenle günceller, sonra botu çalıştırır.
# Elle de çalıştırılabilir:  bash sunucu/calistir.sh --simdi --tum-test
#
# OTX-104 (K-1): Güncelleme, runner kilidi (data/.calisiyor.lock) ALINARAK yapılır.
#   - Kilit alınamazsa (bot çalışıyor ya da yedek alınıyor) güncelleme ATLANIR; çalışma
#     normal ilerler (runner kilidi kendisi alır, alamazsa atlar).
#   - Kilit, `exec` ÖNCESİ bırakılır: kilidi tutarak exec edilirse runner kendi kilidini
#     alamaz ve bot hiç çalışmaz.
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || exit 1
PY="$BASE/.venv/bin/python"
mkdir -p logs

env_oku() { grep -E "^$1=" "$BASE/.env" 2>/dev/null | head -n1 | cut -d= -f2- || true; }

# --- OTX-104: runner ile AYNI kilit dosyası; non-blocking ---
KILIT_DOSYASI="$BASE/data/.calisiyor.lock"
mkdir -p "$BASE/data"
# ">>" : runner kilidi "w" ile açıp PID yazıyor; burada dosya kısaltılmaz.
exec 9>>"$KILIT_DOSYASI"
KILIT_ALINDI=0
if flock -n 9; then
  KILIT_ALINDI=1
fi

if [ "$KILIT_ALINDI" -eq 1 ]; then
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
else
  echo "[$(date '+%F %T')] Bot çalışıyor (runner kilidi dolu); kod güncellemesi atlandı."
fi

# --- Kilidi exec ÖNCESİ bırak (yoksa runner kendi kilidini alamaz) ---
if [ "$KILIT_ALINDI" -eq 1 ]; then
  flock -u 9 2>/dev/null || true
fi
exec 9>&-

exec "$PY" -m core.runner "$@"
