#!/bin/bash
set -euo pipefail
# Yalnızca ayrı user/mount namespace içinde çalıştırın:
# unshare -Ur -m bash tests/vps_kurulum_simulasyonu.sh "$PWD"
# apt, sudo, systemctl, venv ve kullanıcı yönetimi sahtedir; gerçek VPS testi değildir.
ROOT="$1"
[ "$(readlink /proc/self/ns/mnt)" != "$(readlink /proc/1/ns/mnt)" ] || { echo "Ayrı mount namespace gerekli" >&2; exit 1; }
mount --make-rprivate /
mount -t tmpfs tmpfs /tmp
mount -t tmpfs tmpfs /usr/local
mkdir -p /usr/local/libexec
mount -t tmpfs tmpfs /opt
mount -t tmpfs tmpfs /var/lib
mount -t tmpfs tmpfs /etc/systemd/system
mount -t tmpfs tmpfs /etc/cron.d
mkdir -p /opt/otoxtra /tmp/otx-stubs /var/lib/otoxtra
(cd "$ROOT" && tar -cf - --exclude=.git --exclude=.venv --exclude='__pycache__' --exclude=logs --exclude=data --exclude=queue --exclude=backups .) | (cd /opt/otoxtra && tar -xf -)
mkdir /opt/otoxtra/.git
STUB=/tmp/otx-stubs
cat > "$STUB/id" <<'EOF'
#!/bin/sh
if [ "$1" = "-u" ]; then echo 0; exit; fi
if [ "$1" = "otoxtra" ]; then [ -f /var/lib/.otoxtra-user ]; exit; fi
exec /usr/bin/id "$@"
EOF
cat > "$STUB/getent" <<'EOF'
#!/bin/sh
if [ "$1" = passwd ] && [ "$2" = otoxtra ]; then echo 'otoxtra:x:1000:1000::/var/lib/otoxtra:/bin/bash'; else exec /usr/bin/getent "$@"; fi
EOF
cat > "$STUB/useradd" <<'EOF'
#!/bin/sh
touch /var/lib/.otoxtra-user
EOF
cat > "$STUB/install" <<'EOF'
#!/bin/bash
args=()
while [ "$#" -gt 0 ]; do
 case "$1" in -o|-g) shift 2 ;; *) args+=("$1"); shift ;; esac
done
exec /usr/bin/install "${args[@]}"
EOF
cat > "$STUB/sudo" <<'EOF'
#!/bin/sh
if [ "$1" = -u ]; then shift 2; fi
exec "$@"
EOF
cat > "$STUB/python3" <<'EOF'
#!/bin/sh
if [ "$1" = -m ] && [ "$2" = venv ]; then
 mkdir -p "$3/bin"
 printf '#!/bin/sh\nexit 0\n' > "$3/bin/python"
 chmod +x "$3/bin/python"
 exit
fi
exec /usr/bin/python3 "$@"
EOF
cat > "$STUB/systemctl" <<'EOF'
#!/bin/sh
printf "%s\n" "$*" >> /tmp/otx-systemctl.log
exit 0
EOF
for command in apt-get timedatectl chown; do printf '#!/bin/sh\nexit 0\n' > "$STUB/$command"; done
chmod +x "$STUB"/*
export PATH="$STUB:/usr/bin:/bin"
bash /opt/otoxtra/sunucu/kur.sh >/tmp/otx-install-first.log
[ "$(readlink /opt/otoxtra/.env)" = /var/lib/otoxtra/.env ]
[ -x /var/lib/otoxtra/venv/bin/python ]
# Write existing secrets and state, then ensure the second invocation preserves bytes.
for key in GEMINI_API_KEY GROQ_API_KEY OPENROUTER_API_KEY HF_API_KEY FB_PAGE_ID FB_ACCESS_TOKEN THREADS_USER_ID THREADS_ACCESS_TOKEN TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID YEDEK_SIFRESI; do echo "$key=fake"; done > /var/lib/otoxtra/.env
printf 'existing-news' > /opt/otoxtra/data/posted_news.json
printf 'existing-queue' > /opt/otoxtra/queue/pipeline.json
before=$(sha256sum /var/lib/otoxtra/.env /opt/otoxtra/data/posted_news.json /opt/otoxtra/queue/pipeline.json)
bash /opt/otoxtra/sunucu/kur.sh >/tmp/otx-install-second.log
[ "$before" = "$(sha256sum /var/lib/otoxtra/.env /opt/otoxtra/data/posted_news.json /opt/otoxtra/queue/pipeline.json)" ]
[ -f /etc/systemd/system/otoxtra-ops.service ]
# Neither install invocation may start or enable the publish/backup timers.
grep -Fxq 'enable --now otoxtra-ops.service' /tmp/otx-systemctl.log
if grep -E '(^| )(enable|start|restart|try-restart|reenable)( |$).*otoxtra(-yedek)?\.timer' /tmp/otx-systemctl.log; then
  echo 'Kurulum zamanlayıcıları başlatmamalı veya etkinleştirmemeli' >&2; exit 1
fi
grep -Fxq 'Persistent=false' /etc/systemd/system/otoxtra.timer
[ -f /usr/local/libexec/otoxtra/surum_kurtarma.py ]
grep -q '^ExecStartPre=/usr/bin/python3 /usr/local/libexec/otoxtra/surum_kurtarma.py$' /etc/systemd/system/otoxtra-ops.service
# Beklenmeyen .env hiçbir biçimde değiştirilmemeli; sistem komutları başlamadan ret.
rm /opt/otoxtra/.env
printf 'project-secrets' > /opt/otoxtra/.env
printf 'external-secrets' > /var/lib/otoxtra/.env
if bash /opt/otoxtra/sunucu/kur.sh >/tmp/otx-install-conflict.log 2>&1; then
  echo 'Beklenmeyen .env kabul edildi' >&2; exit 1
fi
[ "$(cat /opt/otoxtra/.env)" = project-secrets ]
[ "$(cat /var/lib/otoxtra/.env)" = external-secrets ]
[ "$(cat /opt/otoxtra/data/posted_news.json)" = existing-news ]
[ "$(cat /opt/otoxtra/queue/pipeline.json)" = existing-queue ]
echo 'SIMULATED_INSTALL_AND_REPEAT_OK'
