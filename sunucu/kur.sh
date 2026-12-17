#!/usr/bin/env bash
# otoXtra sunucu kurulumu. Boş bir Ubuntu 24.04 sunucuda root olarak çalıştır:
#   bash kur.sh
# Güvenle tekrar çalıştırılabilir (zaten yapılmış adımları atlar).
# Zamanlayıcılar systemd ile kurulur (sunucu/systemd/): saatlik yayın kontrolü, günlük yedek,
# sürekli çalışan Telegram operasyon servisi, gündüz/gece ana haber toplama (otoxtra-golge.timer).
# Eski cron kurulumu varsa kaldırılır (çift çalışma olmasın).
set -euo pipefail

KULLANICI="otoxtra"
HEDEF="/opt/otoxtra"
VERI="/var/lib/otoxtra"
KAYNAK="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ "$(id -u)" -ne 0 ]; then
  echo "HATA: Bu betik root olarak çalıştırılmalı. 'sudo bash $0' ile dene."; exit 1
fi

# Yanlış kopyada çalıştırıldığında sistem paketlerine/kullanıcıya dokunma.
if [ "$KAYNAK" != "$HEDEF" ] || [ ! -d "$HEDEF/.git" ]; then
  echo "HATA: Betiği mevcut $HEDEF Git deposundan çalıştırın; başka bir kopya oluşturulmaz." >&2
  exit 1
fi

# Bekleyen işlem varken kurtarıcı veya bağımlılıklar değiştirilmez.
if [ -e "$VERI/guncelleme/islem.json" ] || [ -L "$VERI/guncelleme/islem.json" ]; then
  echo "HATA: Yarım güncelleme var; önce servis açılış kurtarması yapılmalı." >&2
  exit 1
fi

# Var olan proje .env dosyasını veya beklenmeyen bağlantıyı asla ezme.
if [ -e "$HEDEF/.env" ] || [ -L "$HEDEF/.env" ]; then
  if [ ! -L "$HEDEF/.env" ] || [ "$(readlink "$HEDEF/.env")" != "$VERI/.env" ]; then
    echo "HATA: $HEDEF/.env mevcut ve $VERI/.env bağlantısı değil; elle kontrol edin." >&2
    exit 1
  fi
fi

echo "==> 1/7 Sistem paketleri kuruluyor..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git openssh-client sudo openssl curl tzdata fail2ban nano iproute2 util-linux >/dev/null

PY_OK=$(python3 -c 'import sys; print(1 if sys.version_info >= (3, 10) else 0)')
if [ "$PY_OK" != "1" ]; then
  echo "HATA: Python 3.10 veya üstü gerekli. Sunucuyu Ubuntu 24.04 ile yeniden kur."; exit 1
fi

echo "==> 2/7 Saat dilimi Europe/Istanbul yapılıyor..."
timedatectl set-timezone Europe/Istanbul || ln -sf /usr/share/zoneinfo/Europe/Istanbul /etc/localtime

echo "==> 3/7 '${KULLANICI}' kullanıcısı hazırlanıyor..."
if id "$KULLANICI" >/dev/null 2>&1; then
  mevcut_home="$(getent passwd "$KULLANICI" | cut -d: -f6)"
  if [ "$mevcut_home" != "$VERI" ]; then
    echo "HATA: $KULLANICI HOME=$mevcut_home; veri taşımadan otomatik değiştirilmez. HOME $VERI olmalı." >&2
    exit 1
  fi
else
  useradd -m -d "$VERI" -s /bin/bash "$KULLANICI"
fi
install -d -m 700 -o "$KULLANICI" -g "$KULLANICI" "$VERI" "$VERI/.ssh"

echo "==> 4/7 Mevcut Git deposu doğrulanıyor..."
if [ "$KAYNAK" != "$HEDEF" ] || [ ! -d "$HEDEF/.git" ]; then
  echo "HATA: Betiği mevcut $HEDEF Git deposundan çalıştırın; başka bir kopya oluşturulmaz." >&2
  exit 1
fi
chown -R "$KULLANICI:$KULLANICI" "$HEDEF"
chmod +x "$HEDEF"/sunucu/*.sh

echo "==> 5/7 Python ortamı ve bağımlılıklar kuruluyor..."
sudo -u "$KULLANICI" env HOME="$VERI" bash -c '
  set -e
  cd /opt/otoxtra
  [ -d /var/lib/otoxtra/venv ] || python3 -m venv /var/lib/otoxtra/venv
  /var/lib/otoxtra/venv/bin/python -m pip install -q -r requirements.txt
  /var/lib/otoxtra/venv/bin/python -m pip check
  mkdir -p data queue logs backups
  for f in sunucu/baslangic/*.json; do
    name=$(basename "$f")
    case "$name" in pipeline.json) dest=queue/$name ;; *) dest=data/$name ;; esac
    [ -e "$dest" ] || [ -L "$dest" ] || cp -n "$f" "$dest"
  done
'

echo "==> 6/7 Anahtar dosyası (.env) kontrol ediliyor..."
if [ ! -e "$VERI/.env" ] && [ ! -L "$VERI/.env" ]; then
  install -m 600 -o "$KULLANICI" -g "$KULLANICI" "$HEDEF/.env.ornek" "$VERI/.env"
fi
[ -f "$VERI/.env" ] || { echo "HATA: $VERI/.env okunabilir bir dosya değil." >&2; exit 1; }
chown "$KULLANICI:$KULLANICI" "$VERI/.env"
chmod 600 "$VERI/.env"
[ -L "$HEDEF/.env" ] || ln -s "$VERI/.env" "$HEDEF/.env"

ZORUNLU="GEMINI_API_KEY GROQ_API_KEY OPENROUTER_API_KEY HF_API_KEY FB_PAGE_ID FB_ACCESS_TOKEN THREADS_USER_ID THREADS_ACCESS_TOKEN TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID YEDEK_SIFRESI"
EKSIK=""
for k in $ZORUNLU; do
  v=$(grep -E "^${k}=" "$HEDEF/.env" | head -n1 | cut -d= -f2- || true)
  [ -n "${v// /}" ] || EKSIK="$EKSIK $k"
done

if [ -n "$EKSIK" ]; then
  echo
  echo "DURUM: .env dosyasında boş olan zorunlu alanlar var:"
  for k in $EKSIK; do echo "   - $k"; done
  echo
  echo "Şimdi şunu yap:   nano $HEDEF/.env"
  echo "Doldurup kaydet (Ctrl+O, Enter, Ctrl+X), sonra bu betiği tekrar çalıştır: bash $0"
  echo "(Zamanlayıcı .env tamamlanınca kurulacak.)"
  exit 0
fi

echo "==> 7/7 Zamanlayıcılar (systemd) kuruluyor..."
# Kurtarıcı Git çalışma ağacından bağımsızdır: checkout yarıda kalsa da açılışta bulunur.
install -d -m 755 /usr/local/libexec/otoxtra
install -m 644 "$HEDEF/sunucu/surum_kurtarma.py" /usr/local/libexec/otoxtra/surum_kurtarma.py
# Eski cron kurulumu (önceki sürümler) varsa kaldır: aynı işin iki kez çalışmasını önler.
rm -f /etc/cron.d/otoxtra
for birim in otoxtra.service otoxtra.timer otoxtra-yedek.service otoxtra-yedek.timer \
             otoxtra-ops.service otoxtra-hata.service \
             otoxtra-golge.service otoxtra-golge.timer; do
  install -m 644 "$HEDEF/sunucu/systemd/$birim" "/etc/systemd/system/$birim"
done
systemctl daemon-reload
# Yayın ve yedek zamanlayıcıları kurulumda etkinleştirilmez veya başlatılmaz.
systemctl enable --now otoxtra-ops.service >/dev/null

echo
echo "KURULUM TAMAM."
echo "Sağlık denetimi (salt okunur): sudo -u ${KULLANICI} ${HEDEF}/sunucu/kontrol.sh"
echo "Zamanlayıcılar: systemctl list-timers 'otoxtra*'   Operasyon servisi: systemctl status otoxtra-ops"
echo "Kurulum zamanlayıcıları başlatmaz; önceden etkin olanların durumu değiştirilmez."
echo "İlk etkinleştirme, sağlık kontrolü ve onaydan sonra:"
echo "   sudo systemctl enable --now otoxtra-golge.timer otoxtra.timer otoxtra-yedek.timer"
echo "(Ana haber havuzu otoxtra-golge.timer tarafından doldurulur; yayın akışı haberleri bu havuzdan okur.)"
echo "Sıradaki adım (önce bir toplama turu, ardından paylaşım yapmadan deneme):"
echo "   sudo -u ${KULLANICI} bash ${HEDEF}/sunucu/golge_topla.sh"
echo "   sudo -u ${KULLANICI} ${HEDEF}/sunucu/calistir.sh --simdi --tum-test"
