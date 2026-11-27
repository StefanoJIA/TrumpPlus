#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${TRUMPPLUS_REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
cd "$ROOT_DIR"

mkdir -p logs
LOG_FILE="logs/trumpplus_daily_$(TZ=America/New_York date +%F).log"

exec > >(tee -a "$LOG_FILE") 2>&1

echo "=== TrumpPlus daily run started: $(date -Is) ==="
echo "repo=$ROOT_DIR"

if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

PYTHON_BIN="${PYTHON_BIN:-$ROOT_DIR/.venv/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then
  echo "Python not found: $PYTHON_BIN" >&2
  exit 1
fi

export TRUMPPLUS_AUTOMATION_TIMEZONE="${TRUMPPLUS_AUTOMATION_TIMEZONE:-America/New_York}"
export TRUMPPLUS_SOURCE_TIMEZONE="${TRUMPPLUS_SOURCE_TIMEZONE:-America/New_York}"
export TRUMPPLUS_TARGET_DATE="${TRUMPPLUS_TARGET_DATE:-$(TZ=America/New_York date +%F)}"
export TRUMPPLUS_TOPIC_DATE_FILTER="${TRUMPPLUS_TOPIC_DATE_FILTER:-target_date}"
export TRUMPPLUS_DAILY_RUN_MODE="${TRUMPPLUS_DAILY_RUN_MODE:-local-auto}"
export TRUMPPLUS_EPISODES_PER_DAY="${TRUMPPLUS_EPISODES_PER_DAY:-1}"
export TRUMPSTRUTH_FALLBACK_ENABLED="${TRUMPSTRUTH_FALLBACK_ENABLED:-true}"
export RENDER_TTS_PROVIDER="${RENDER_TTS_PROVIDER:-edge}"
export TRUMPPLUS_TTS_PROVIDER="${TRUMPPLUS_TTS_PROVIDER:-edge_tts}"

LOCK_FILE="${TRUMPPLUS_LOCK_FILE:-/tmp/trumpplus_daily.lock}"
(
  flock -n 9 || {
    echo "Another TrumpPlus daily run is already active; exiting."
    exit 0
  }

  echo "target_date=$TRUMPPLUS_TARGET_DATE"
  "$PYTHON_BIN" -m app.jobs.trumpplus_automation --run-once daily

  PACKAGE_ROOT="$("$PYTHON_BIN" automation_kit/scripts/find_latest_publish_package.py --date "$TRUMPPLUS_TARGET_DATE")"
  echo "package_root=$PACKAGE_ROOT"
  "$PYTHON_BIN" automation_kit/scripts/validate_publish_package.py "$PACKAGE_ROOT"

  if [ "${TRUMPPLUS_BILIBILI_BROWSER_UPLOAD_ENABLED:-false}" = "true" ]; then
    echo "Bilibili browser upload preparation enabled."
    "$PYTHON_BIN" automation_kit/scripts/bilibili_browser_upload.py --package "$PACKAGE_ROOT"
  else
    echo "Bilibili browser upload disabled. Manual package ready: $PACKAGE_ROOT/publish_package"
  fi
) 9>"$LOCK_FILE"

echo "=== TrumpPlus daily run finished: $(date -Is) ==="
