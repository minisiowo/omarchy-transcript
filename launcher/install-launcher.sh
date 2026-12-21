#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
FILES=(
  "omarchy-transcript.desktop"
  "omarchy-transcript-quick-copy.desktop"
)

if [[ "${1:-}" == "--remove" ]]; then
  for f in "${FILES[@]}"; do
    rm -f "$APP_DIR/$f"
  done
  echo "Removed Omarchy Transcript launcher entries from $APP_DIR"
  exit 0
fi

mkdir -p "$APP_DIR"
for f in "${FILES[@]}"; do
  install -m 0644 "$SCRIPT_DIR/$f" "$APP_DIR/$f"
done

echo "Installed Omarchy Transcript launcher entries into $APP_DIR"
