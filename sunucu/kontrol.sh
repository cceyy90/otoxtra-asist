#!/usr/bin/env bash
# İnce sarmalayıcı (OTX-101): salt okunur sağlık denetimi.
#   bash sunucu/kontrol.sh              # S1 + S4
#   bash sunucu/kontrol.sh --ag         # + S2 ağ erişilebilirliği
#   bash sunucu/kontrol.sh --kimlik     # + S3 kimlik/yetki
# Çıkış kodu: 0 temiz / 1 uyarı veya bilinmiyor / 2 hata.
set -u
BASE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$BASE" || exit 1
PY="${OTOXTRA_VENV:-/var/lib/otoxtra/venv}/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then
  echo "python bulunamadi" >&2
  exit 2
fi
exec "$PY" -m core.kontrol "$@"
