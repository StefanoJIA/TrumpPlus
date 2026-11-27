#!/bin/bash
# Run one complete TrumpPlus daily automation pass.
# This daily job never calls the uploader. Bilibili submission is a separate,
# QA-gated API action requiring an explicit admin confirmation.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

PYTHON_BIN="${PYTHON_BIN:-$ROOT_DIR/.venv/bin/python}"

export TRUMPPLUS_AUTOMATION_TIMEZONE="${TRUMPPLUS_AUTOMATION_TIMEZONE:-Asia/Shanghai}"
export TRUMPPLUS_SOURCE_TIMEZONE="${TRUMPPLUS_SOURCE_TIMEZONE:-America/New_York}"
export TRUMPPLUS_TOPIC_DATE_FILTER="${TRUMPPLUS_TOPIC_DATE_FILTER:-target_date}"
export TRUMPSTRUTH_FALLBACK_ENABLED="${TRUMPSTRUTH_FALLBACK_ENABLED:-true}"
export RENDER_TTS_PROVIDER="${RENDER_TTS_PROVIDER:-edge}"
export TRUMPPLUS_TTS_PROVIDER="${TRUMPPLUS_TTS_PROVIDER:-edge_tts}"
export TRUMPPLUS_DAILY_RUN_MODE="${TRUMPPLUS_DAILY_RUN_MODE:-local-auto}"
export TRUMPPLUS_EPISODES_PER_DAY="${TRUMPPLUS_EPISODES_PER_DAY:-1}"

"$PYTHON_BIN" -m app.jobs.trumpplus_automation --run-once daily
