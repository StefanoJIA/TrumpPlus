#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WITH_VOLUMES=false

if [ "${1:-}" = "--with-volumes" ]; then
  WITH_VOLUMES=true
elif [ -n "${1:-}" ]; then
  echo "Usage: $0 [--with-volumes]" >&2
  exit 2
fi

clear_directory() {
  local path="$1"
  mkdir -p "$path"
  find "$path" -mindepth 1 -depth -delete
}

clear_directory "$ROOT_DIR/data/media"
clear_directory "$ROOT_DIR/data/generated_visuals"
clear_directory "$ROOT_DIR/exports"
clear_directory "$ROOT_DIR/logs"

find "$ROOT_DIR/data" -maxdepth 1 -type f \
  \( -name '*.db' -o -name '*.sqlite3' \) -delete

if [ "$WITH_VOLUMES" = "true" ]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "Docker is not installed; runtime files were cleared but volumes were not." >&2
    exit 1
  fi
  docker compose -f "$ROOT_DIR/docker-compose.yml" down --volumes --remove-orphans
fi

echo "TrumpPlus runtime news and generated packages cleared."
