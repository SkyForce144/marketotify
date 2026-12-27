#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
if [ ! -x ".venv/bin/python" ]; then
  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
fi
export PYTHONPATH="$(pwd)/src"
exec .venv/bin/python -m marketotify --env .env
