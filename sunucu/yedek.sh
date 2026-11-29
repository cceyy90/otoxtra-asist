#!/usr/bin/env bash
# Şifreli tam yedek (v1 biçimi): .env (anahtarlar) + data/ + queue/ + kodlar. Telegram'a gönderir.
# Elle çalıştır:  bash sunucu/yedek.sh
#
# OTX-105 değişiklikleri (biçim ve şifreleme parametreleri DEĞİŞMEDİ):
#   - Yedek, runner ile AYNI kilit dosyası (data/.calisiyor.lock) üzerinde non-blocking flock alınarak çıkar.
#   - Kilit alınamazsa 15 dakika arayla en fazla 3 kez denenir; yine alınamazsa bildirim + çıkış (75).
#   - .env, data/ ve queue/ sembolik bağlantıysa ARKASINDAKİ GERÇEK içerik arşive girer (yalnızca bağ kaydolmaz).
#   - Arşiv/şifreleme/doğrulama hatasında yarım dosyalar silinir; nihai dosya adına yalnızca doğrulama geçince geçilir.
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE"

# --- Kilit yeniden deneme ayarları (varsayılan: 3 deneme, 15 dk arayla) ---
KILIT_DENEME="${YEDEK_KILIT_DENEME:-3}"
KILIT_ARALIK="${YEDEK_KILIT_ARALIK_SANIYE:-900}"
KILIT_DOSYASI="$BASE/data/.calisiyor.lock"

zaman() { date '+%F %T'; }
log()   { echo "[$(zaman)] $*"; }
hata()  { echo "[$(zaman)] HATA: $*" >&2; }
uyari() { echo "[$(zaman)] UYARI: $*" >&2; }

env_oku() { grep -E "^$1=" "$BASE/.env" 2>/dev/null | head -n1 | cut -d= -f2- || true; }

YEDEK_SIFRESI="$(env_oku YEDEK_SIFRESI)"
if [ -z "$YEDEK_SIFRESI" ]; then
  hata ".env içinde YEDEK_SIFRESI boş. Önce doldur."; exit 1
fi
export YEDEK_SIFRESI

TOKEN="$(env_oku TELEGRAM_BOT_TOKEN)"
CHAT="$(env_oku TELEGRAM_CHAT_ID)"

# Operasyonel bildirim. Sıra: test/ops kancası -> projenin standart bildirim yolu (runner --bildir)
# -> doğrudan Telegram -> stderr. Hiçbiri çalışmazsa yedek yine durmaz, yalnızca bildirim kaybolur.
bildir() {
  local metin="$1"
  echo "[$(zaman)] BILDIRIM: $metin" >&2
  if [ -n "${OTOXTRA_BILDIRIM_KOMUTU:-}" ]; then
    BILDIRIM_METNI="$metin" bash -c "$OTOXTRA_BILDIRIM_KOMUTU" >/dev/null 2>&1 || true
    return 0
  fi
  if [ -x "${OTOXTRA_VENV:-/var/lib/otoxtra/venv}/bin/python" ]; then
    ( cd "$BASE" && "${OTOXTRA_VENV:-/var/lib/otoxtra/venv}/bin/python" -m core.runner --bildir "$metin" ) >/dev/null 2>&1 || true
    return 0
  fi
  if [ -n "$TOKEN" ] && [ -n "$CHAT" ]; then
    curl -sS --max-time 30 -X POST \
      --data-urlencode "chat_id=${CHAT}" \
      --data-urlencode "text=${metin}" \
      "https://api.telegram.org/bot${TOKEN}/sendMessage" >/dev/null 2>&1 || true
  fi
}

# --- Runner kilidi (runner ile aynı dosya; non-blocking; 15 dk arayla en fazla 3 deneme) ---
mkdir -p "$BASE/data"
# ">>" kullanılıyor: runner kilidi "w" ile açıp PID yazıyor; burada dosya kısaltılmaz.
exec 9>>"$KILIT_DOSYASI"
deneme=1
while ! flock -n 9; do
  if [ "$deneme" -ge "$KILIT_DENEME" ]; then
    hata "Runner kilidi alınamadı ($KILIT_DOSYASI, $KILIT_DENEME deneme). Yedek ALINMADI."
    bildir "otoXtra: yedek alınamadı — bot çalışıyor (runner kilidi $KILIT_DENEME denemede alınamadı). Yedek yok, elle kontrol et."
    exit 75
  fi
  if [ "$KILIT_ARALIK" -ge 60 ]; then BEKLEMETXT="$((KILIT_ARALIK / 60)) dk"
  else BEKLEMETXT="${KILIT_ARALIK} sn"; fi
  uyari "Runner kilidi dolu ($KILIT_DOSYASI). $BEKLEMETXT sonra tekrar denenecek (deneme $deneme/$KILIT_DENEME)."
  sleep "$KILIT_ARALIK"
  deneme=$((deneme + 1))
done

# ExecStartPre sonrasında bir işlem yarıda kesilmiş olabilir. Yarım sürümün
# yedeği üretime gönderilmez; kurtarma yapılana kadar işlem kapalı kalır.
GUNCELLEME_DURUMU="${OTOXTRA_GUNCELLEME_DURUMU:-/var/lib/otoxtra/guncelleme}"
if [ -e "$GUNCELLEME_DURUMU/islem.json" ] || [ -L "$GUNCELLEME_DURUMU/islem.json" ]; then
  hata "Yarım güncelleme var; yedek alınmadı. Kurtarma gerekli."
  exit 2
fi

mkdir -p backups
DAMGA="$(date +%Y%m%d-%H%M)"
TAR="backups/otoxtra-yedek-${DAMGA}.tar.gz"
ENC="${TAR}.enc"

# Geçici dosyalar: nihai ada yalnızca doğrulama geçince geçilir. İsimleri "backups/*.enc" kalıbına uymaz.
TAR_GECICI="$(mktemp "$BASE/backups/.tmp-yedek-XXXXXX.part")"
ENC_GECICI="$(mktemp "$BASE/backups/.tmp-yedek-XXXXXX.part")"
LISTE_GECICI="$(mktemp "$BASE/backups/.tmp-liste-XXXXXX.part")"

temizle() {
  rm -f -- "$TAR_GECICI" "$ENC_GECICI" "$LISTE_GECICI"
}
trap temizle EXIT

# Beklenmeyen hata (açıkça yakalanmayan komut başarısızlığı) da Telegram'a bildirilir.
# Açık "exit 1" yolları kendi mesajlarını zaten gönderir; burada yalnızca yakalanmayanlar.
hata_yakala() {
  bildir "otoXtra: yedek betiği beklenmedik bir hatayla durdu (satır $1). backups/ klasörünü kontrol et; yedek eksik veya şüpheliyse elle yeniden al."
}
trap 'hata_yakala $LINENO' ERR

# --- 0) Uyarı: .env/data/queue dışındaki sembolik bağlar arşive BAĞ olarak girer ---
# Geri yükleme, güvenlik gereği arşivdeki HER sembolik bağı reddeder. Böyle bir bağ varsa
# yedek alınır (veri güvende) ama geri yüklenemez; sorun DR anında değil, ŞİMDİ görülsün.
KACAK_BAGLAR="$(find "$BASE" \
    \( -path "$BASE/.git" -o -path "$BASE/.venv" -o -path "$BASE/logs" \
       -o -path "$BASE/backups" -o -name '__pycache__' -o -name '.pytest_cache' \) -prune -o \
    -type l -print 2>/dev/null | grep -v -E "^$BASE/(\.env|data|queue)$" || true)"
if [ -n "$KACAK_BAGLAR" ]; then
  uyari "Arşivde bağ olarak kalacak sembolik bağlar var (geri yükleme bunları reddeder):"
  printf '%s\n' "$KACAK_BAGLAR" | sed 's/^/        /' >&2
  uyari "Bunlar .env/data/queue dışında; gerekiyorsa bağları kaldırıp yedeği tekrar alın."
fi

# --- 1) Genel ağaç + 2) .env/data/queue (sembolik bağlar ÇÖZÜLEREK) ---
# .env, data/ ve queue/ ilk geçişten çıkarılır; ikinci geçişte -h (--dereference) ile eklenir.
# Böylece bunlar sembolik bağsa arşive bağın kendisi değil, arkasındaki GERÇEK içerik girer.
if ! tar cf "$TAR_GECICI" -C "$BASE" \
      --exclude=./.git --exclude=./.venv --exclude=./logs --exclude=./backups \
      --exclude=./.env --exclude=./data --exclude=./queue \
      --exclude='__pycache__' --exclude='*.pyc' --exclude=./.pytest_cache . ; then
  hata "Arşiv oluşturulamadı. Yarım dosyalar temizlendi."
  exit 1
fi

for yol in .env data queue; do
  if [ -L "$BASE/$yol" ]; then
    log "Sembolik bağ çözülüyor: $yol -> $(readlink -f "$BASE/$yol" || echo '?') (gerçek içerik arşivleniyor)"
  fi
  if [ -e "$BASE/$yol" ] || [ -L "$BASE/$yol" ]; then
    if ! tar rf "$TAR_GECICI" -h -C "$BASE" \
          --exclude='__pycache__' --exclude='*.pyc' "./$yol" ; then
      hata "Gerçek içerik arşive eklenemedi: $yol (sembolik bağ hedefi okunamıyor olabilir). Yarım dosyalar temizlendi."
      exit 1
    fi
  fi
done

# --- 3) Sıkıştır + şifrele (v1 parametreleri birebir korunur) ---
if ! gzip -n -c "$TAR_GECICI" | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt \
      -pass env:YEDEK_SIFRESI -out "$ENC_GECICI" ; then
  hata "Şifreleme başarısız. Yarım dosyalar temizlendi."
  exit 1
fi
rm -f -- "$TAR_GECICI"

# --- 4) Doğrulama: şifre çözülüp arşiv okunabiliyor mu + kritik yollar gerçekten içinde mi? ---
if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:YEDEK_SIFRESI \
      -in "$ENC_GECICI" | tar tz > "$LISTE_GECICI" ; then
  hata "Yedek doğrulanamadı (şifre çözme/arşiv okuma). Yarım dosyalar temizlendi."
  exit 1
fi

eksik=""
if [ -e "$BASE/.env" ] && ! grep -qx './.env' "$LISTE_GECICI"; then eksik="$eksik .env"; fi
if [ -e "$BASE/data" ] && ! grep -qx './data/' "$LISTE_GECICI"; then eksik="$eksik data/"; fi
if [ -e "$BASE/queue" ] && ! grep -qx './queue/' "$LISTE_GECICI"; then eksik="$eksik queue/"; fi
if [ -n "$eksik" ]; then
  hata "Yedek beklenen içeriği taşımıyor:$eksik. Yarım dosyalar temizlendi, yedek geçersiz."
  exit 1
fi

# Doğrulama geçti: nihai ada atomik taşı (aynı dizin).
mv -f -- "$ENC_GECICI" "$ENC"

# Son 7 yedeği tut (mevcut davranış)
ls -1t backups/*.enc 2>/dev/null | tail -n +8 | xargs -r rm --

BOYUT=$(stat -c %s "$ENC")
log "Yedek hazır: $ENC (${BOYUT} bayt)"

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
