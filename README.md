# Omarchy Transcript

Native Omarchy shell plugin (`io.github.minisiowo.transcript`) for copying YouTube transcripts as clean Markdown from the status bar, keyboard shortcuts, or app launcher.

## Features

- **Quick Copy**: Reads a YouTube URL from your Wayland clipboard once, fetches subtitles according to your language preference order, copies clean Markdown to the clipboard, and confirms with a desktop notification—without opening the panel.
- **Interactive Panel**: Opens on the active monitor with full keyboard support (`Enter` submits, `Esc` closes without canceling a running fetch, explicit **Cancel** stops active work). Inspect available subtitle tracks, choose a specific track, and manage saved history.
- **Always-Visible Bar Icon**:
  - **Left click**: Toggles the Transcript panel.
  - **Right click**: Runs Quick Copy (or opens the panel with active job details while fetching / when manual copy is waiting).
- **Local History & Markdown Export**: Keeps the last 20 transcripts locally by default (configurable; set to `0` to disable saving). Open the original video on YouTube directly from each history row, re-copy offline, export to `.md` with explicit path selection and overwrite confirmation, delete single entries, or clear all history (which also clears the latest cached transcript). Even with history disabled, the latest result remains available for manual copy/export until replaced or cleared.
- **Live Localization**: Ships with English (`en`) and Polish (`pl`) translations that follow Omarchy's language setting live.

## Dependencies

Install the following system tools before using the plugin:

- **Python 3** (`python3`, standard library only—no virtualenv required)
- **yt-dlp** (`yt-dlp` CLI available on `PATH`)
- **wl-clipboard** (`wl-paste` and `wl-copy` for Wayland clipboard access)
- **Omarchy shell** (`omarchy-shell`, `omarchy-notification-send`)

On Arch Linux / Omarchy:

```bash
sudo pacman -S --needed python yt-dlp wl-clipboard
```

## Installation

Install from a local Git checkout (must contain committed plugin files):

```bash
omarchy plugin add /path/to/omarchy-transcript --enable
omarchy bar put io.github.minisiowo.transcript --section right
```

For live local development (including uncommitted edits), symlink the repository into Omarchy's plugin directory instead:

```bash
mkdir -p ~/.config/omarchy/plugins
ln -s /path/to/omarchy-transcript ~/.config/omarchy/plugins/io.github.minisiowo.transcript
omarchy-shell shell rescanPlugins
omarchy plugin enable io.github.minisiowo.transcript
omarchy bar put io.github.minisiowo.transcript --section right
```

Note: `omarchy plugin add` validates the git URL with `omarchy-git-url-check` (allowing local paths, `file://`, `https://`, and `ssh://`, while refusing git options and transport helpers) and clones committed files only.

To update or remove a git-installed plugin later:

```bash
omarchy plugin update io.github.minisiowo.transcript
omarchy plugin remove io.github.minisiowo.transcript
```

## Launcher Entry (Optional)

Installing a shell plugin does not automatically register a desktop launcher entry. To add **Transcript — Quick Copy** and its application icon to your launcher (and remove any legacy **Transcript** panel entry from earlier versions), run the included helper from the installed plugin directory:

```bash
~/.config/omarchy/plugins/io.github.minisiowo.transcript/launcher/install-launcher.sh
```

To remove the launcher entry and icon:

```bash
~/.config/omarchy/plugins/io.github.minisiowo.transcript/launcher/install-launcher.sh --remove
```

## Keyboard Shortcuts (Hyprland)

Add keybindings to `~/.config/hypr/bindings.lua` using `omarchy-shell` IPC:

```lua
o.bind("SUPER + SHIFT + Y", "Transcript Quick Copy", "omarchy-shell io.github.minisiowo.transcript.service quick")
o.bind("SUPER + ALT + Y", "Transcript Panel", "omarchy-shell io.github.minisiowo.transcript.service toggle")
```

You can also view and change the **Quick Copy** shortcut directly in the panel's **Settings** section (click the gear icon):

- Enter a chord using allowlisted modifiers (`SUPER`, `CTRL`, `ALT`, `SHIFT`) and a safe key (`A–Z`, `0–9`, `F1–F12`), e.g. `SUPER + SHIFT + Y`.
- Nothing is modified until you explicitly click **Apply** (or press `Enter` in the shortcut field).
- The backend updates only the exact `o.bind(..., "Transcript Quick Copy", "omarchy-shell io.github.minisiowo.transcript.service quick")` line in `~/.config/hypr/bindings.lua` (or appends it if absent), rejects custom/ambiguous entries, checks `hyprctl binds -j` for conflicts (including the panel shortcut), writes atomically with a `bindings.lua.omarchy-transcript.bak` backup, verifies `hyprctl reload`, `hyprctl configerrors -j`, and the active bind, and rolls back automatically on failure without clobbering concurrent edits.

Supported IPC methods on target `io.github.minisiowo.transcript.service`:

- `quick` — Start Quick Copy (or open the panel if a fetch is already running)
- `toggle` / `open` / `close` — Control the panel on the focused monitor
- `cancel` — Cancel an active fetch
- `status` — Print current plugin state as JSON

## Configuration

Settings can be adjusted in the panel's **Settings** section (gear icon) or in Omarchy's bar widget settings:

- **Preferred languages** (default: `original,en,pl`): Comma-separated order for Quick Copy. Within each language, creator-authored subtitles are preferred over auto-generated captions.
- **Allow YouTube translations** (default: `false`): When enabled, YouTube auto-translated tracks are used only as a last-resort fallback in Quick Copy. Manual track selection in the panel always lets you pick any available track.
- **History limit** (default: `20`, range `0–200`): Number of transcripts retained locally. Set to `0` to disable history saving.

Panel settings are stored in `~/.config/omarchy/transcript/config.json`.

## History, Privacy & Cookies

- **No background clipboard monitoring**: The clipboard is read only when you explicitly invoke Quick Copy or click Paste in the panel.
- **Clipboard safety**: Errors, empty results, and canceled fetches never modify your clipboard. If you copy something else while a transcript is being fetched, the plugin leaves your clipboard untouched and offers the finished transcript for manual copy/export in the panel.
- **Private local storage**: Saved history is stored under `${XDG_DATA_HOME:-$HOME/.local/share}/omarchy-transcript` outside the plugin directory, and the latest result cache (`latest.json`) is stored under `${XDG_RUNTIME_DIR}/omarchy-transcript` (falling back to `${XDG_DATA_HOME:-$HOME/.local/share}/omarchy-transcript/runtime`).
- **Optional cookies**: The plugin never extracts browser credentials automatically (`--no-cookies-from-browser`). If you need cookies for age-restricted or member videos, place a Netscape-format `cookies.txt` outside the repository in one of the checked locations (in lookup order):
  1. Path set in the `OMARCHY_TRANSCRIPT_COOKIES` environment variable
  2. `${XDG_CONFIG_HOME:-$HOME/.config}/omarchy-transcript/cookies.txt`
  3. `${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/transcript/cookies.txt`
  4. `${XDG_DATA_HOME:-$HOME/.local/share}/omarchy-transcript/cookies.txt`
- **Plain-text rendering**: All titles, channel names, track labels, and error messages are rendered as plain text (`Text.PlainText`) and sanitized before being passed to notifications or tooltips.

## Diagnostics & Troubleshooting

Check live service state:

```bash
omarchy-shell io.github.minisiowo.transcript.service status
```

Verify required CLI tools:

```bash
command -v python3 yt-dlp wl-paste wl-copy
yt-dlp --version
```

Validate the plugin manifest and render the bar widget:

```bash
omarchy plugin validate /path/to/omarchy-transcript
omarchy agent look plugin /path/to/omarchy-transcript
```
