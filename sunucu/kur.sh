#!/usr/bin/env bash
# otoXtra sunucu kurulumu. Boş bir Ubuntu 24.04 sunucuda root olarak çalıştır:
#   bash kur.sh
# Güvenle tekrar çalıştırılabilir (zaten yapılmış adımları atlar).
# Zamanlayıcılar systemd ile kurulur (sunucu/systemd/): saatlik çalıştırma, günlük yedek,
# sürekli çalışan Telegram operasyon servisi. Eski cron kurulumu varsa kaldırılır (çift çalışma olmasın).
set -euo pipefail

KULLANICI="otoxtra"
HEDEF="/home/${KULLANICI}/otoxtra-bot"
KAYNAK="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ "$(id -u)" -ne 0 ]; then
  echo "HATA: Bu betik root olarak çalıştırılmalı. 'sudo bash $0' ile dene."; exit 1
fi

echo "==> 1/7 Sistem paketleri kuruluyor..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip git openssl curl tzdata fail2ban nano >/dev/null

PY_OK=$(python3 -c 'import sys; print(1 if sys.version_info >= (3, 10) else 0)')
if [ "$PY_OK" != "1" ]; then
  echo "HATA: Python 3.10 veya üstü gerekli. Sunucuyu Ubuntu 24.04 ile yeniden kur."; exit 1
fi

echo "==> 2/7 Saat dilimi Europe/Istanbul yapılıyor..."
timedatectl set-timezone Europe/Istanbul || ln -sf /usr/share/zoneinfo/Europe/Istanbul /etc/localtime

echo "==> 3/7 '${KULLANICI}' kullanıcısı hazırlanıyor..."
id "$KULLANICI" >/dev/null 2>&1 || useradd -m -s /bin/bash "$KULLANICI"

echo "==> 4/7 Bot dosyaları yerleştiriliyor..."
if [ ! -d "$HEDEF" ]; then
  cp -a "$KAYNAK" "$HEDEF"
  echo "    Kopyalandı: $HEDEF"
else
  echo "    Zaten var: $HEDEF (atlandı)"
fi
chown -R "$KULLANICI:$KULLANICI" "$HEDEF"
chmod +x "$HEDEF"/sunucu/*.sh

echo "==> 5/7 Python ortamı ve bağımlılıklar kuruluyor (birkaç dakika sürebilir)..."
sudo -u "$KULLANICI" bash -c "
  set -e
  cd '$HEDEF'
  [ -d .venv ] || python3 -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
  mkdir -p data queue logs backups
  for f in sunucu/baslangic/*.json; do
    name=\$(basename \"\$f\")
    case \"\$name\" in
      pipeline.json) dest=queue/\$name ;;
      *) dest=data/\$name ;;
    esac
    [ -f \"\$dest\" ] || cp \"\$f\" \"\$dest\"
  done
"

echo "==> 6/7 Anahtar dosyası (.env) kontrol ediliyor..."
if [ ! -f "$HEDEF/.env" ]; then
  sudo -u "$KULLANICI" cp "$HEDEF/.env.ornek" "$HEDEF/.env"
  chmod 600 "$HEDEF/.env"
  echo "    .env oluşturuldu (boş)."
fi
chmod 600 "$HEDEF/.env"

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
# Eski cron kurulumu (önceki sürümler) varsa kaldır: aynı işin iki kez çalışmasını önler.
rm -f /etc/cron.d/otoxtra
for birim in otoxtra.service otoxtra.timer otoxtra-yedek.service otoxtra-yedek.timer \
             otoxtra-ops.service otoxtra-hata.service; do
  install -m 644 "$HEDEF/sunucu/systemd/$birim" "/etc/systemd/system/$birim"
done
systemctl daemon-reload
# otoxtra.timer: saatlik çalıştırma. otoxtra-yedek.timer: 03:30 yedek. otoxtra-ops: Telegram komutları.
systemctl enable --now otoxtra.timer otoxtra-yedek.timer >/dev/null
systemctl enable --now otoxtra-ops.service >/dev/null

echo
echo "KURULUM TAMAM."
echo "Zamanlayıcılar: systemctl list-timers 'otoxtra*'   Operasyon servisi: systemctl status otoxtra-ops"
echo "Sıradaki adım (paylaşım yapmadan deneme):"
echo "   sudo -u ${KULLANICI} ${HEDEF}/sunucu/calistir.sh --simdi --tum-test"
