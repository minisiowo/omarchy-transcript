# Changelog

All notable changes to this project will be documented in this file.

## 1.0.1 — 2026-12-30

Security fixes from the Omarchy Marketplace review.

### Security

- Clipboard (`wl-paste`), `yt-dlp`, and `hyprctl` output is size-bounded while being read, and stored history/entry JSON reads and writes are size-bounded (with bounded metadata field lengths and oldest-entry eviction when an index hits the byte cap).
- Intermediate HTTP redirect responses (`301`/`302`/`303`/`307`/`308`) during subtitle downloads are closed without draining their bodies so redirects cannot bypass the 10 MiB subtitle limit.
- Fallback `yt-dlp` subtitle downloads enforce a hard per-file size limit (`RLIMIT_FSIZE`, 10 MiB + 1 byte), restrict `--sub-langs` to a single escaped language key (rejecting `all`), and apply a best-effort aggregate byte and file-count limit on the temporary workdir via incremental polling and a final check on exit (transient files deleted between polls cannot be prevented without OS-level quotas or cgroups).
- Cookie files must be regular files (no symlinks) owned by you with no group or other access (`chmod 600`). `yt-dlp` receives a private temporary copy.
- History updates from concurrent fetch, delete and clear operations are serialized with a file lock. Index read errors fail safely without overwriting history, corrupt or previously oversized indexes are backed up before recovery, duplicate index IDs are deduplicated before eviction, symlinked `entries` directories are rejected consistently, and delete/clear/eviction update `index.json` before removing entry files (including running eviction cleanup even if updating `latest.json` fails).
- Bounded subprocesses run in their own process group with `SIGTERM`/`SIGHUP` deferred across process creation (without leaving signals blocked in the child). On timeout, limit violation, non-zero exit, or cancellation, the backend sends `SIGKILL` to the child's process group before reaping the leader (avoiding PID-reuse races) and removes temporary files; descendants that intentionally detach into a new process group or session cannot be reached by process-group signals.

### Fixed

- Backend `copy`, `export`, and `delete` on `latest` now enforce an immutable `expectedId` under the history lock (failing without writing or deleting if `latest.json` changed), `clear` carries a confirmation `cutoff` timestamp so newer transcripts stay intact in index, entry files, and `latest.json`, and panel latest/manual-copy reconciliation tracks immutable record IDs instead of titles.
- The panel hides stale latest-result actions, disables affected history-row actions while a post-job, delete, or clear refresh is pending, drops obsolete queued export/copy requests, and discards delayed responses or pending confirmations whose transcript context has changed.
- Clear history is unavailable while a transcript is being fetched, so the new transcript cannot be cleared before it appears.
- Unrelated subtitle-track lookup failures before a post-job history refresh no longer suppress the deferred manual-copy notification.
- The panel refreshes history and the latest result after a failed, timed-out or overlapping delete or clear.
- History clear and delete surface directory/entry inspection errors instead of returning success while leaving entry files on disk.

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
