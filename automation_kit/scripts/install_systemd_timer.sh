#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${TRUMPPLUS_REPO_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
SERVICE_SRC="$ROOT_DIR/automation_kit/systemd/trumpplus-daily.service"
TIMER_SRC="$ROOT_DIR/automation_kit/systemd/trumpplus-daily.timer"

if [ ! -f "$SERVICE_SRC" ] || [ ! -f "$TIMER_SRC" ]; then
  echo "Missing systemd templates under $ROOT_DIR/automation_kit/systemd" >&2
  exit 1
fi

tmp_service="$(mktemp)"
tmp_timer="$(mktemp)"
sed "s#{{REPO_DIR}}#$ROOT_DIR#g" "$SERVICE_SRC" > "$tmp_service"
cp "$TIMER_SRC" "$tmp_timer"

sudo install -m 0644 "$tmp_service" /etc/systemd/system/trumpplus-daily.service
sudo install -m 0644 "$tmp_timer" /etc/systemd/system/trumpplus-daily.timer
rm -f "$tmp_service" "$tmp_timer"

sudo systemctl daemon-reload
sudo systemctl enable --now trumpplus-daily.timer
systemctl list-timers trumpplus-daily.timer
