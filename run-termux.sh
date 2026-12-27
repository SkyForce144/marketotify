#!/data/data/com.termux/files/usr/bin/bash
# Запуск в Termux с wake-lock (если доступен termux-api / Termux:Boot).
set -eu
cd "$(dirname "$0")"

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock || true
  trap 'termux-wake-unlock || true' EXIT
fi

# Не даём Android убить процесс при сворачивании (best effort).
export PYTHONPATH="$(pwd)/src"
exec python -m marketotify --env .env
