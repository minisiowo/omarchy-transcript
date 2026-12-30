# Changelog

All notable changes to this project will be documented in this file.

## 1.0.1 — 2026-12-30

Security fixes from the Omarchy Marketplace review.

### Security

- Clipboard and `yt-dlp` output is limited while it is being read, and fallback subtitle downloads are limited on disk while they run. A process that exceeds a limit is killed together with its process group.
- Cookie files must be regular files (no symlinks) owned by you with no group or other access (`chmod 600`). `yt-dlp` receives a private temporary copy.
- History updates from concurrent fetch, delete and clear operations are serialized with a file lock.
- Cancelling or timing out a request now stops `yt-dlp` and removes temporary files.

### Changed

- An existing cookie file with unsafe permissions is now reported as an error instead of being used.
- Cookie updates made by `yt-dlp` are no longer written back to your `cookies.txt`.

## 1.0.0 — 2026-12-22

Initial release of Omarchy Transcript (`io.github.minisiowo.transcript`).

### Added

- **Quick Copy**: Read a YouTube URL from the Wayland clipboard, pick the best matching subtitle track, copy clean Markdown back to the clipboard, and send a desktop notification without opening the panel.
- **Interactive Panel**: Browse available subtitle tracks, fetch a specific track manually, cancel an active fetch explicitly, and close with `Esc` without canceling running work.
- **Bar Widget**: Left click toggles the panel on the focused monitor; right click triggers Quick Copy (or opens the panel when busy or awaiting manual copy).
- **Local History & Export**: Store up to 20 transcripts locally by default (configurable; `0` disables saving), re-copy offline, open the original YouTube video directly from a history row, export to `.md` with atomic writes and overwrite confirmation, delete entries, or clear history.
- **Quick Copy Shortcut Management**: View and update the `Transcript Quick Copy` binding in `~/.config/hypr/bindings.lua` from panel Settings, with `hyprctl` conflict detection, atomic writes, backup creation, reload verification, and automatic rollback on failure.
- **Optional Launcher Entry**: Helper script (`launcher/install-launcher.sh`) to install or remove the `Transcript — Quick Copy` desktop entry and SVG icon.
- **Localization**: Live English (`en`) and Polish (`pl`) translations following Omarchy's language setting.
- **Privacy & Security Controls**: Optional `cookies.txt` lookup (never reads browser credentials automatically), plain-text rendering and sanitized notification/tooltip output, bounded response sizes and timeouts, and clipboard-change protection so concurrent clipboard edits are not overwritten.
