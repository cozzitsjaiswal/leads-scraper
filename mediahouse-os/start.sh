#!/usr/bin/env bash
# Media House OS - one-command launch.
#
#   ./start.sh              # http://127.0.0.1:8000
#   PORT=9000 ./start.sh    # custom port
#   HOST=0.0.0.0 ./start.sh # expose on the LAN (put Caddy in front)
#
# Creates the virtualenv, installs requirements, then serves the Command Center.
set -euo pipefail

cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-python3}"
HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
VENV=".venv"

if [ ! -d "$VENV" ]; then
  echo "==> Creating virtualenv in $VENV"
  "$PYTHON_BIN" -m venv "$VENV"
fi

# shellcheck disable=SC1091
source "$VENV/bin/activate"

if [ ! -f "$VENV/.deps-installed" ] || [ requirements.txt -nt "$VENV/.deps-installed" ]; then
  echo "==> Installing dependencies"
  python -m pip install --quiet --upgrade pip
  python -m pip install --quiet -r requirements.txt
  touch "$VENV/.deps-installed"
fi

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  echo "==> No .env found; copying .env.example (everything stays in DRY_RUN)"
  cp .env.example .env
fi

mkdir -p data/previews

echo "==> Media House OS on http://$HOST:$PORT  (DRY_RUN email + calls)"
exec python -m uvicorn app.main:app --host "$HOST" --port "$PORT"
