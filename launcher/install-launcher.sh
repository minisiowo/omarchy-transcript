#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA_HOME/applications"
ICON_THEME_DIR="$DATA_HOME/icons/hicolor"
ICON_DIR="$ICON_THEME_DIR/scalable/apps"

DESKTOP_FILE="omarchy-transcript-quick-copy.desktop"
LEGACY_DESKTOP_FILES=(
  "omarchy-transcript.desktop"
)
ICON_FILE="omarchy-transcript.svg"

refresh_caches() {
  if command -v gtk-update-icon-cache >/dev/null 2>&1 && [[ -f "$ICON_THEME_DIR/index.theme" ]]; then
    gtk-update-icon-cache -q -f -t "$ICON_THEME_DIR" || true
  fi
  if command -v update-desktop-database >/dev/null 2>&1 && [[ -d "$APP_DIR" ]]; then
    update-desktop-database -q "$APP_DIR" || true
  fi
}

if [[ "${1:-}" == "--remove" ]]; then
  rm -f "$APP_DIR/$DESKTOP_FILE"
  for f in "${LEGACY_DESKTOP_FILES[@]}"; do
    rm -f "$APP_DIR/$f"
  done
  rm -f "$ICON_DIR/$ICON_FILE"
  refresh_caches
  echo "Removed Omarchy Transcript launcher entry from $APP_DIR and icon from $ICON_DIR"
  exit 0
fi

mkdir -p "$APP_DIR" "$ICON_DIR"
install -m 0644 "$SCRIPT_DIR/$DESKTOP_FILE" "$APP_DIR/$DESKTOP_FILE"
for f in "${LEGACY_DESKTOP_FILES[@]}"; do
  rm -f "$APP_DIR/$f"
done
install -m 0644 "$SCRIPT_DIR/$ICON_FILE" "$ICON_DIR/$ICON_FILE"
refresh_caches

echo "Installed Omarchy Transcript launcher entry into $APP_DIR and icon into $ICON_DIR"
