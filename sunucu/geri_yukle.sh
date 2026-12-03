#!/usr/bin/env bash
# Şifreli yedekten .env + data/ + queue/ dosyalarını bu kuruluma geri yükler.
#   bash sunucu/geri_yukle.sh /yol/otoxtra-yedek-20261124-0330.tar.gz.enc --zamanlayici-durdurdum
# Kodların da yedekteki sürüme dönmesini istersen sonuna --kod ekle (bkz. çıktıdaki risk uyarısı).
#
# OTX-105 değişiklikleri:
#   - Zamanlayıcı etkinse işlem REDDEDİLİR; insan önce durdurur ve --zamanlayici-durdurdum ile onaylar.
#     Betik hiçbir servis/timer/cron'u kendiliğinden durdurmaz.
#   - Runner kilidi (data/.calisiyor.lock) tüm işlem boyunca tutulur.
#   - Şifre çözme/açma geçici dizinde yapılır; her üye uygulanmadan önce denetlenir
#     (mutlak yol, "..", sembolik/sert bağ, aygıt/FIFO/soket ve beklenmeyen türler reddedilir).
#   - JSON durum dosyaları json.load ile doğrulanır. Doğrulama başarısızsa HİÇBİR ŞEY uygulanmaz.
#   - Mevcut .env/data/queue gerçek içerikleri (sembolik bağ hedefleri dahil) geri yükleme öncesi kopyalanır.
set -euo pipefail
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

DOSYA=""
KOD=0
DURDURDUM=0
for arg in "$@"; do
  case "$arg" in
    --kod) KOD=1 ;;
    --zamanlayici-durdurdum) DURDURDUM=1 ;;
    --yardim|-h|--help)
      echo "Kullanım: bash sunucu/geri_yukle.sh YEDEK_DOSYASI.tar.gz.enc [--kod] [--zamanlayici-durdurdum]"
      exit 0 ;;
    -*)
      echo "HATA: Bilinmeyen seçenek: $arg" >&2; exit 1 ;;
    *)
      if [ -z "$DOSYA" ]; then DOSYA="$arg"; else echo "HATA: Tek yedek dosyası verilebilir: $arg" >&2; exit 1; fi ;;
  esac
done

if [ -z "$DOSYA" ] || [ ! -f "$DOSYA" ]; then
  echo "Kullanım: bash sunucu/geri_yukle.sh YEDEK_DOSYASI.tar.gz.enc [--kod] [--zamanlayici-durdurdum]"; exit 1
fi

zaman() { date '+%F %T'; }
log()   { echo "[$(zaman)] $*"; }
hata()  { echo "[$(zaman)] HATA: $*" >&2; }

# --- 1) Zamanlayıcı denetimi: etkinse varsayılan olarak REDDET ---
# Yol kancaları: varsayılanlar canlı düzendir; yalnızca test/ops için değiştirilebilir.
CRON_DOSYASI="${OTOXTRA_CRON_DOSYASI:-/etc/cron.d/otoxtra}"
SYSTEMD_BIRIMI="${OTOXTRA_SYSTEMD_BIRIMI:-otoxtra.timer}"
# Saatlik çalıştırma, günlük yedek, Telegram operasyon servisi ve gölge toplama
# zamanlayıcısı: dördü de geri yükleme sırasında durmalı.
SYSTEMD_EK_BIRIMLER="${OTOXTRA_SYSTEMD_EK_BIRIMLER:-otoxtra-yedek.timer otoxtra-ops.service otoxtra-golge.timer}"

zamanlayici_nedenleri() {
  if command -v systemctl >/dev/null 2>&1; then
    for birim in $SYSTEMD_BIRIMI $SYSTEMD_EK_BIRIMLER; do
      if systemctl is-active "$birim" >/dev/null 2>&1; then
        echo "systemd: $birim etkin"
      elif systemctl is-enabled "$birim" >/dev/null 2>&1; then
        echo "systemd: $birim kurulu (enabled)"
      fi
    done
  fi
  if [ -r "$CRON_DOSYASI" ]; then echo "cron: $CRON_DOSYASI kurulu"; fi
  if crontab -l 2>/dev/null | grep -q "otoxtra\|sunucu/yedek.sh\|sunucu/calistir.sh"; then
    echo "cron: kullanıcı crontab'ında otoxtra işi var"
  fi
}

NEDENLER="$(zamanlayici_nedenleri || true)"
if [ -n "$NEDENLER" ] && [ "$DURDURDUM" -ne 1 ]; then
  hata "Zamanlayıcı etkin görünüyor; geri yükleme yapılmadı (hiçbir şey değişmedi)."
  echo "$NEDENLER" | sed 's/^/   - /' >&2
  cat >&2 <<'NASIL'
Nasıl devam edilir:
  1) Zamanlayıcıyı KENDİNİZ durdurun ve çalışan bot olmadığını doğrulayın. Örnek:
       sudo systemctl disable --now otoxtra.timer otoxtra-yedek.timer otoxtra-ops.service otoxtra-golge.timer
       sudo rm -f /etc/cron.d/otoxtra                  # eski cron kurulumu varsa
       pgrep -af "core.runner" || echo "çalışan bot yok"
  2) Aynı komutu --zamanlayici-durdurdum ile tekrar çalıştırın.
NASIL
  exit 3
fi
if [ "$DURDURDUM" -eq 1 ]; then
  if [ -n "$NEDENLER" ]; then
    log "UYARI: --zamanlayici-durdurdum verildi ama şu izler duruyor:"; echo "$NEDENLER" | sed 's/^/   - /'
  else
    log "Zamanlayıcı izi bulunamadı; --zamanlayici-durdurdum onayı alındı."
  fi
fi

# --- 2) Runner kilidi: tüm işlem boyunca tutulur ---
mkdir -p "$BASE/data"
exec 9>>"$BASE/data/.calisiyor.lock"
if ! flock -n 9; then
  hata "Runner kilidi alınamadı: bot şu an çalışıyor. Geri yükleme yapılmadı (hiçbir şey değişmedi)."
  exit 75
fi

read -rsp "Yedek şifresi: " YEDEK_SIFRESI; echo
export YEDEK_SIFRESI

# --- 3) Şifre çözme + geçici dizine açma (v1 parametreleri) ---
GECICI="$(mktemp -d)"
trap 'rm -rf -- "$GECICI"' EXIT
ARKIV="$GECICI/.arsiv.tar.gz"

if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:YEDEK_SIFRESI \
      -in "$DOSYA" -out "$ARKIV" 2>/dev/null; then
  hata "Şifre yanlış ya da dosya bozuk. Hiçbir şey değiştirilmedi."; exit 1
fi
if ! tar tzf "$ARKIV" >/dev/null 2>&1; then
  hata "Arşiv bozuk (açılamıyor). Hiçbir şey değiştirilmedi."; exit 1
fi

ACILAN="$GECICI/acilan"
mkdir -p "$ACILAN"

# --- 4) Üye denetimi (açmadan ÖNCE tam liste üzerinde) + güvenli açma ---
if ! PYTHONPATH="$BASE${PYTHONPATH:+:$PYTHONPATH}" python3 - "$ARKIV" "$ACILAN" <<'PY'
import os, sys, tarfile

arsiv, hedef = sys.argv[1], sys.argv[2]

def hata(mesaj):
    print(f"HATA: {mesaj}", file=sys.stderr)
    sys.exit(2)

def guvenli_yol(ad):
    if not ad:
        hata("arşivde boş üye adı var")
    if ad.startswith("/") or ad.startswith("\\"):
        hata(f"mutlak yol reddedildi: {ad!r}")
    if os.path.isabs(ad) or (len(ad) > 1 and ad[1] == ":"):
        hata(f"mutlak yol reddedildi: {ad!r}")
    parcalar = ad.replace("\\", "/").split("/")
    if any(p == ".." for p in parcalar):
        hata(f"'..' yol geçişi reddedildi: {ad!r}")
    temiz = os.path.normpath(ad)
    if temiz.startswith("../") or temiz == "..":
        hata(f"'..' yol geçişi reddedildi: {ad!r}")
    return temiz

try:
    tf = tarfile.open(arsiv, "r:gz")
except Exception as exc:
    hata(f"arşiv açılamadı: {exc}")

uyeler = tf.getmembers()
if not uyeler:
    hata("arşiv boş")

for uye in uyeler:
    guvenli_yol(uye.name)
    if uye.issym():
        hata(f"sembolik bağ reddedildi: {uye.name!r} -> {uye.linkname!r}")
    if uye.islnk():
        hata(f"sert bağ reddedildi: {uye.name!r} -> {uye.linkname!r}")
    if uye.ischr() or uye.isblk():
        hata(f"aygıt dosyası reddedildi: {uye.name!r}")
    if uye.isfifo():
        hata(f"FIFO (özel dosya) reddedildi: {uye.name!r}")
    if not (uye.isdir() or uye.isreg()):
        hata(f"beklenmeyen dosya türü reddedildi: {uye.name!r} (tür={uye.type!r})")

# Denetim geçti: yalnızca dizin ve normal dosyaları aç.
for uye in uyeler:
    if uye.isdir():
        continue
    yol = os.path.join(hedef, os.path.normpath(uye.name))
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    kaynak = tf.extractfile(uye)
    if kaynak is None:
        hata(f"dosya içeriği okunamadı: {uye.name!r}")
    with kaynak, open(yol, "wb") as cikti:
        while True:
            parca = kaynak.read(1024 * 1024)
            if not parca:
                break
            cikti.write(parca)
    # Arşivdeki izinleri uygula (yalnız 0777 maskesi: setuid/setgid/sticky asla taşınmaz).
    try:
        os.chmod(yol, (uye.mode & 0o777) | 0o600)
    except OSError as exc:
        hata(f"izin uygulanamadı: {uye.name!r} ({exc})")
tf.close()
print(f"Üye denetimi geçti: {len(uyeler)} üye.")
PY
then
  hata "Arşiv denetimi başarısız. Hiçbir şey uygulanmadı (mevcut veri değişmedi)."; exit 2
fi

# --- 5) JSON durum dosyalarını uygulamadan önce doğrula ---
if ! PYTHONPATH="$BASE${PYTHONPATH:+:$PYTHONPATH}" python3 - "$ACILAN" <<'PY'
import json, os, sys

kok = sys.argv[1]
hatalar = []
sayi = 0
for dizin, _alt, dosyalar in os.walk(kok):
    for ad in dosyalar:
        if not ad.endswith(".json"):
            continue
        yol = os.path.join(dizin, ad)
        goreli = os.path.relpath(yol, kok)
        if os.path.islink(yol) or not os.path.isfile(yol):
            hatalar.append(f"{goreli}: normal dosya değil")
            continue
        try:
            with open(yol, "r", encoding="utf-8") as fh:
                json.load(fh)
            sayi += 1
        except Exception as exc:
            hatalar.append(f"{goreli}: geçersiz JSON ({exc})")
if hatalar:
    for h in hatalar:
        print(f"HATA: {h}", file=sys.stderr)
    sys.exit(2)
print(f"JSON doğrulaması geçti: {sayi} dosya.")
PY
then
  hata "JSON doğrulaması başarısız. Hiçbir şey uygulanmadı (mevcut veri değişmedi)."; exit 2
fi

# --- Yardımcılar: sembolik bağ hedefini çöz, güvenli kopyala ---
# Yol sembolik bağsa arkasındaki GERÇEK konumu döndürür (yoksa kendisini).
gercek_yol() {
  local p="$1"
  if [ -L "$p" ]; then readlink -f -- "$p"; else printf '%s\n' "$p"; fi
}

# cp -a ama sembolik bağları ÇÖZEREK (hedefte bağ değil, gerçek içerik oluşur).
# Kullanım: ön kopya (sahiplik/izin korunur -> geri dönüş birebir olur).
kopyala_coz() { cp -aL -- "$1" "$2"; }

# Uygulama kopyası: sahiplik/izin KORUNMAZ; önceki sahibi/izni ayrıca geri konur.
# (Yedekteki sahiplik bilgisi güvenilmez; root olarak kopyalarken hedef root'a kalırdı -> B1.)
kopyala_icerik() { cp -aL --no-preserve=ownership -- "$1" "$2"; }
kopyala_dosya() { cp -f --no-preserve=ownership -- "$1" "$2"; }

# Uygulama sonrası sahiplik + izin onarımı.
# Kural: dosyalar BOT kullanıcısına ait olmalı — yani proje kökünün (kurulumun) sahibine.
# SUDO_UID yalnızca yedek: `sudo bash geri_yukle.sh` diye çağıran yönetici, botun yerine
# sahip olmamalı. Kök okunamıyorsa sudo'nun gerçek kullanıcısına düşer.
beklenen_sahip() {
  [ "$(id -u)" -eq 0 ] || return 0
  local kok_uid kok_gid
  kok_uid="$(stat -c %u "$BASE" 2>/dev/null || true)"
  kok_gid="$(stat -c %g "$BASE" 2>/dev/null || true)"
  if [ -n "$kok_uid" ] && [ "$kok_uid" != "0" ]; then
    printf '%s:%s\n' "$kok_uid" "$kok_gid"
  elif [ -n "${SUDO_UID:-}" ]; then
    printf '%s:%s\n' "$SUDO_UID" "${SUDO_GID:-$SUDO_UID}"
  elif [ -n "$kok_uid" ]; then
    printf '%s:%s\n' "$kok_uid" "$kok_gid"
  fi
}

sahipligi_geri_koy() {
  local sahip; sahip="$(beklenen_sahip)"
  [ -n "$sahip" ] || return 0
  if ! chown -R -- "$sahip" "$1" 2>/dev/null; then
    echo "    UYARI: sahiplik ayarlanamadı ($sahip): $1" >&2
  fi
}

ayarla_izinler() {
  # .env: 600. data/queue dizinleri 700, dosyalar 600, çalıştırılabilirler 700 (x korunur).
  local hedef="$1" tip="$2"
  if [ "$tip" = "env" ]; then
    chmod 600 -- "$hedef" 2>/dev/null || true
  elif [ "$tip" = "dizin" ]; then
    find "$hedef" -type d -exec chmod 700 {} + 2>/dev/null || true
    find "$hedef" -type f ! -perm -u+x -exec chmod 600 {} + 2>/dev/null || true
    find "$hedef" -type f -perm -u+x -exec chmod 700 {} + 2>/dev/null || true
  fi
}


# --- 6) Mevcut veriyi geri yükleme öncesi kopyala (sembolik bağ hedefleri dahil) ---
DAMGA="$(date +%Y%m%d-%H%M%S)"
ONCE="$BASE/backups/geri_yukleme_oncesi_$DAMGA"
mkdir -p "$ONCE"
for oge in .env data queue; do
  kaynak="$BASE/$oge"
  if [ -L "$kaynak" ]; then
    hedef="$(readlink -f -- "$kaynak" || true)"
    if [ -z "$hedef" ] || [ ! -e "$hedef" ]; then
      echo "    UYARI: sembolik bağ hedefi okunamadı, atlandı: $oge -> $hedef" >&2
      continue
    fi
    kopyala_coz "$hedef" "$ONCE/$oge"
    echo "    korundu: $oge (sembolik bağ) -> $ONCE/$oge"
  elif [ -e "$kaynak" ]; then
    kopyala_coz "$kaynak" "$ONCE/$oge"
    echo "    korundu: $oge -> $ONCE/$oge"
  fi
done

# --- 7) Uygula ---
if [ -f "$ACILAN/.env" ]; then
  hedef_env="$(gercek_yol "$BASE/.env")"
  mkdir -p "$(dirname "$hedef_env")"
  kopyala_dosya "$ACILAN/.env" "$hedef_env"
  sahipligi_geri_koy "$hedef_env"
  chmod 600 -- "$hedef_env"
  echo "    .env uygulandı (600, sahip: $(stat -c '%U:%G' "$hedef_env" 2>/dev/null || echo '?'))"
fi

for dizin in data queue; do
  if [ -d "$ACILAN/$dizin" ]; then
    hedef_dizin="$(gercek_yol "$BASE/$dizin")"
    mkdir -p "$hedef_dizin"
    kopyala_icerik "$ACILAN/$dizin/." "$hedef_dizin/"
    sahipligi_geri_koy "$hedef_dizin"
    ayarla_izinler "$hedef_dizin" dizin
    echo "    $dizin/ uygulandı (sahip: $(stat -c '%U:%G' "$hedef_dizin" 2>/dev/null || echo '?'))"
  fi
done

# .env gerçek hedefi data/queue gibi bir dizin içinde olabilir; sahiplik en son bir kez daha.
if [ -f "${hedef_env:-/yok}" ]; then sahipligi_geri_koy "$hedef_env"; fi

if [ "$KOD" -eq 1 ]; then
  hedef_kok="$(gercek_yol "$BASE")"
  for d in agents core platforms config tests tools assets sunucu; do
    [ -d "$ACILAN/$d" ] || continue
    if [ -e "$hedef_kok/$d" ] && [ ! -d "$hedef_kok/$d" ]; then
      echo "UYARI: $d hedefte dizin değil, atlandı." >&2; continue
    fi
    oldurulen=""
    [ -d "$hedef_kok/$d" ] && oldurulen=" (eski $d içeriği silindi; önceki hâli $ONCE/kod/$d altında)"
    if [ -d "$hedef_kok/$d" ]; then
      mkdir -p "$ONCE/kod"
      kopyala_coz "$hedef_kok/$d" "$ONCE/kod/$d"
    fi
    # ${...:?} : boş/eşleşmeyen değişken "rm -rf /" felaketine dönüşmesin (SC2115)
    rm -rf -- "${hedef_kok:?}/$d"
    cp -RL -- "$ACILAN/$d" "$hedef_kok/$d"
    sahipligi_geri_koy "$hedef_kok/$d"
    for betik in "$hedef_kok/$d"/*.sh; do
      [ -f "$betik" ] || continue
      chmod 755 -- "$betik" 2>/dev/null || true
    done
    echo "    kod: $d geri yüklendi$oldurulen"
  done
  for f in requirements.txt README.md SCHEMA.md PRIVACY.md .env.ornek .gitignore; do
    if [ -f "$ACILAN/$f" ]; then
      mkdir -p "$ONCE/kod"
      if [ -f "$hedef_kok/$f" ]; then cp -a -- "$hedef_kok/$f" "$ONCE/kod/$f"; fi
      cp -f --no-preserve=ownership -- "$ACILAN/$f" "$hedef_kok/$f"
      sahipligi_geri_koy "$hedef_kok/$f"
    fi
  done
  cat <<'KODRISK'

UYARI (--kod):
  - Kod dosyaları yedek alındığı andaki sürüme döndürüldü. GIT GEÇMİŞİ ve .git DEĞİŞMEDİ:
    bir sonraki calistir.sh çalışması kodu origin/main ile hızlı ileri sarabilir ve bu geri
    yüklemeyi sessizce geri alabilir (git açısından "değişiklik" görünmez).
  - Yedek şifresi bilinen biri, kod yolunu da değiştirebilir (yedek güvenilir kaynaktan gelmiyorsa risk).
  - Bu yüzden zamanlayıcıyı yalnızca kontrol + --tum-test temiz geçtikten sonra açın.
  - Önerilen güvenli yol: .env/data/queue geri yüklemesi için --kod KULLANMAYIN; kod sürümünü
    git ile yönetin (git log / git checkout <sha>). --kod yalnızca GitHub erişimi olmayan
    felaket durumunda, kaynağı doğrulanmış yedekle kullanılmalıdır.
KODRISK
fi

log "Geri yükleme tamam: .env, data/, queue/ (eski hâli $ONCE içinde)."
cat <<'SON'
SIRADAKİ ADIMLAR (zorunlu):
  1) Ayarları ve durumu doğrula (kontrol). Durum özeti için botu test modunda çalıştır:
       sudo -u otoxtra ./sunucu/calistir.sh --simdi --tum-test
  2) Yukarıdaki çıktıyı ve kayıt sayılarını (posted_news.json) kontrol et.
  3) Bu iki adım temiz geçmeden ZAMANLAYICIYI AÇMAYIN. Başarısızlıkta:
       backups/geri_yukleme_oncesi_<damga>/ içindeki eski veriyi geri koyun.
SON
