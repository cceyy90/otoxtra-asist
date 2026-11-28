#!/usr/bin/env bash
# guncelle.sh — Telegram /guncelle ve /geri_al komutlarının çağırdığı güvenli güncelleme.
#
#   bash sunucu/guncelle.sh              origin/main'deki yeni sürümü uygular (yoksa hiçbir şey yapmaz)
#   bash sunucu/guncelle.sh --geri-al    son güncellemeden önceki sürüme döner
#
# Kurallar:
#   - Bot çalışıyorsa (runner kilidi dolu) güncelleme YAPILMAZ; kod çalışan süreçle yarışmaz.
#   - Yalnızca git'te izlenen dosyalar değişir. data/, queue/, .env, logs/, backups/ git dışıdır, dokunulmaz.
#   - İzlenen dosyalarda yerel değişiklik varsa güncelleme reddedilir (elle yapılan düzenleme ezilmez).
#   - Yeni sürüm: fast-forward -> (requirements değiştiyse pip) -> birim testleri.
#     Testler geçmezse eski sürüme dönülür; sürüm logs/.bozuk_surum'a yazılır ve bir daha uygulanmaz
#     (manuel /guncelle bu sürümü bir daha uygulamaz).
#   - Başarılı güncellemede önceki sürüm logs/.onceki_surum'a yazılır (geri alma noktası).
#   - Otomatik güncelleme YOKTUR: bu betik yalnızca Telegram /guncelle, /geri_al (ops servisi) ya da
#     insan eliyle çağrılır. calistir.sh kodu hiçbir zaman çekmez.
#
# Çıktının son satırı her zaman "SONUC: <etiket>" biçimindedir (core/ops_bot.py bunu okur).
# Çıkış kodları:
#   0   GUNCELLENDI | ZATEN_GUNCEL | GERI_ALINDI
#   2   TESTLER_BASARISIZ | PAKET_HATASI | YARIDA_KALDI (eski sürümde kalındı)
#   3   YEREL_DEGISIKLIK | AG_HATASI | BOZUK_SURUM | YEREL_FARK | GERI_ALINACAK_YOK | DEPO_YOK | GERI_ALMA_HATASI
#   75  BOT_CALISIYOR (kilit dolu, sonra tekrar dene)
#
# Ortam kancaları (yalnızca test için): GUNCELLE_KILIT_DENEME (3), GUNCELLE_KILIT_ARALIK (10 sn).
set -u

BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || exit 3
mkdir -p data logs

MOD="${1:-guncelle}"
ONCEKI_DOSYA="$BASE/logs/.onceki_surum"
BOZUK_DOSYA="$BASE/logs/.bozuk_surum"
DEVAM_DOSYA="$BASE/logs/.guncelleme_devam"   # "ESKI UZAK": merge ile test/karar arasında çökmeye karşı
TEST_LOG="$BASE/logs/guncelle_test.log"
PY="$BASE/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || echo python3)"
PIP="$BASE/.venv/bin/pip"
KILIT_DENEME="${GUNCELLE_KILIT_DENEME:-3}"
KILIT_ARALIK="${GUNCELLE_KILIT_ARALIK:-10}"

zaman() { date '+%F %T'; }
log()   { echo "[$(zaman)] $*"; }
bitir() { echo "SONUC: $1"; exit "$2"; }
env_oku() { grep -E "^$1=" "$BASE/.env" 2>/dev/null | head -n1 | cut -d= -f2- || true; }
dosya_oku() { tr -d '[:space:]' < "$1" 2>/dev/null || true; }

paket_kur() {
  if [ -x "$PIP" ]; then
    log "requirements.txt değişti; paketler kuruluyor..."
    "$PIP" install -q -r requirements.txt >> "$TEST_LOG" 2>&1
  else
    log "UYARI: .venv yok, paket kurulumu atlandı."
    return 0
  fi
}

[ -d "$BASE/.git" ] || { log "HATA: git deposu yok ($BASE)."; bitir DEPO_YOK 3; }

# --- Bot kilidi (runner ile aynı dosya). Alınamazsa güncelleme yapılmaz. ---
exec 9>>"$BASE/data/.calisiyor.lock"
deneme=1
until flock -n 9; do
  if [ "$deneme" -ge "$KILIT_DENEME" ]; then
    log "Bot çalışıyor (kilit dolu); güncelleme ertelendi."
    bitir BOT_CALISIYOR 75
  fi
  deneme=$((deneme + 1))
  sleep "$KILIT_ARALIK"
done

ESKI="$(git rev-parse HEAD)"

# ============================================================
# Geri alma: son güncellemeden önceki sürüme dön
# ============================================================
if [ "$MOD" = "--geri-al" ]; then
  ONCEKI="$(dosya_oku "$ONCEKI_DOSYA")"
  if [ -z "$ONCEKI" ] || ! git cat-file -e "${ONCEKI}^{commit}" 2>/dev/null; then
    log "Geri alınacak önceki sürüm kayıtlı değil."
    bitir GERI_ALINACAK_YOK 3
  fi
  log "Geri alınıyor: ${ESKI:0:7} -> ${ONCEKI:0:7}"
  if ! git reset -q --hard "$ONCEKI"; then
    log "HATA: git reset başarısız."
    bitir GERI_ALMA_HATASI 3
  fi
  if ! git diff --quiet "$ESKI" "$ONCEKI" -- requirements.txt; then
    paket_kur || log "UYARI: paket kurulumu başarısız (eski sürüm için gerekli paketler kontrol edilmeli)."
  fi
  # Geri alınan sürüm, bir daha /guncelle ile uygulanmasın diye işaretlenir.
  echo "$ESKI" > "$BOZUK_DOSYA"
  rm -f "$ONCEKI_DOSYA"
  echo "SURUM: ${ESKI:0:7} -> ${ONCEKI:0:7}"
  log "Geri alma tamam."
  bitir GERI_ALINDI 0
fi

# ============================================================
# Güncelleme
# ============================================================
# Önceki güncelleme merge'den sonra, test kararından önce kesildiyse kod TEST EDİLMEMİŞ olabilir.
# Bu durumda eski sürüme dönülür (bozuk işaretlenmez; sonraki /guncelle yeniden dener).
if [ -f "$DEVAM_DOSYA" ]; then
  m_eski=""; m_uzak=""
  read -r m_eski m_uzak < "$DEVAM_DOSYA" || true
  log "Önceki güncelleme yarıda kalmış (${m_eski:0:7} -> ${m_uzak:0:7}); eski sürüme dönülüyor."
  if [ -n "${m_eski:-}" ] && git cat-file -e "${m_eski}^{commit}" 2>/dev/null; then
    if ! git reset -q --hard "$m_eski"; then
      log "HATA: yarım kalan güncelleme geri alınamadı."
      bitir GERI_ALMA_HATASI 3
    fi
  fi
  rm -f "$DEVAM_DOSYA"
  bitir YARIDA_KALDI 2
fi

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  log "İzlenen dosyalarda yerel değişiklik var, güncelleme reddedildi:"
  git status --short --untracked-files=no | head -n 20
  bitir YEREL_DEGISIKLIK 3
fi

ADRESLER=(origin)
YEDEK_ADRES="$(env_oku YEDEK_KOD_ADRESI)"
[ -n "$YEDEK_ADRES" ] && ADRESLER+=("$YEDEK_ADRES")
UZAK=""
for adres in "${ADRESLER[@]}"; do
  if timeout 60 git fetch -q "$adres" main 2>/dev/null; then
    UZAK="$(git rev-parse FETCH_HEAD)"
    break
  fi
done
if [ -z "$UZAK" ]; then
  log "GitHub'a ulaşılamadı; güncelleme yapılmadı."
  bitir AG_HATASI 3
fi

if [ "$UZAK" = "$ESKI" ]; then
  log "Yeni sürüm yok (${ESKI:0:7}). Hiçbir şey değişmedi."
  bitir ZATEN_GUNCEL 0
fi

if [ "$UZAK" = "$(dosya_oku "$BOZUK_DOSYA")" ]; then
  log "Bu sürüm daha önce testleri geçemedi (${UZAK:0:7}); uygulanmadı. Düzeltilmiş yeni sürüm gerekli."
  bitir BOZUK_SURUM 3
fi

echo "$ESKI $UZAK" > "$DEVAM_DOSYA"
if ! git merge --ff-only -q "$UZAK" 2>/dev/null; then
  rm -f "$DEVAM_DOSYA"
  log "Fast-forward yapılamadı (yerel commit farkı veya çakışan dosya)."
  bitir YEREL_FARK 3
fi

geri_don() {
  local etiket="$1"
  if ! git reset -q --hard "$ESKI"; then
    log "HATA: eski sürüme dönülemedi."
    bitir GERI_ALMA_HATASI 3
  fi
  echo "$UZAK" > "$BOZUK_DOSYA"
  rm -f "$DEVAM_DOSYA"
  log "Eski sürüme dönüldü: ${ESKI:0:7} (yeni sürüm ${UZAK:0:7} işaretlendi)."
  bitir "$etiket" 2
}

if ! git diff --quiet "$ESKI" "$UZAK" -- requirements.txt; then
  paket_kur || geri_don PAKET_HATASI
fi

log "Birim testleri çalışıyor..."
if ! "$PY" -m unittest discover -s tests -p "test_*.py" > "$TEST_LOG" 2>&1; then
  log "Testler başarısız (ayrıntı: logs/guncelle_test.log)."
  geri_don TESTLER_BASARISIZ
fi

rm -f "$DEVAM_DOSYA"   # önce işareti kaldır: bu noktadan sonra çökme "yarım güncelleme" sayılmaz
echo "$ESKI" > "$ONCEKI_DOSYA"
echo "SURUM: ${ESKI:0:7} -> ${UZAK:0:7}"
log "Güncellendi: ${ESKI:0:7} -> ${UZAK:0:7}"
bitir GUNCELLENDI 0
