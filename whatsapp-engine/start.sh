#!/usr/bin/env bash
# 1-command launch for the WhatsApp Engine
# Usage: ./start.sh
set -e

cd "$(dirname "$0")"

# Activate venv (create if missing)
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
. .venv/bin/activate

# Install deps if needed
pip install --upgrade pip 2>/dev/null | tail -1
pip install -r requirements.txt 2>/dev/null | tail -1

# Start the server (bound to 127.0.0.1 only; PORT env var ignored to avoid conflicts)
env -u PORT -u HOST python -m uvicorn app.main:app --host 127.0.0.1 --port 8010