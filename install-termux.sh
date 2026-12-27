#!/data/data/com.termux/files/usr/bin/bash
# Установка и запуск в Termux (Android).
set -eu
cd "$(dirname "$0")"

pkg update -y
pkg install -y python
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Создан .env из примера. Заполните его (нано .env), затем запустите:"
  echo "  ./run-termux.sh"
  exit 0
fi

exec "$(dirname "$0")/run-termux.sh"
