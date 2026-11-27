#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

sudo apt-get update
sudo apt-get install -y \
  git curl ca-certificates build-essential \
  python3.11 python3.11-venv python3-pip \
  ffmpeg redis-server postgresql postgresql-contrib \
  fonts-noto-cjk fonts-noto-color-emoji

if [ ! -d .venv ]; then
  python3.11 -m venv .venv
fi

source .venv/bin/activate
python -m pip install --upgrade pip wheel
if [ -f requirements.txt ]; then
  python -m pip install -r requirements.txt
fi

# Browser automation is optional but installed here so the server is ready.
python -m pip install playwright
python -m playwright install chromium

echo "Ubuntu dependencies installed. Edit .env, then run automation_kit/scripts/server_daily_run.sh"
