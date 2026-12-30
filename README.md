# Omarchy Transcript

Copy YouTube captions as Markdown from the Omarchy bar. Each transcript includes the title, channel, source link, language and duration.

1. Copy a YouTube link.
2. **Right-click** the captions icon on the bar.
3. When the notification appears, paste the transcript into your notes or chat.

**Left-click** the icon to choose a subtitle track, export a Markdown file or revisit a video. The play button opens the original video in your browser.

![Omarchy Transcript showing the URL field and two sample history entries](preview.png)

## Install

You need the Omarchy shell with plugin support, Python 3, a recent `yt-dlp` and `wl-clipboard`. The plugin uses the system Python standard library. On Omarchy, install any missing dependencies and enable the plugin with

```bash
sudo pacman -S --needed python yt-dlp wl-clipboard
omarchy plugin add https://github.com/minisiowo/omarchy-transcript --enable
```

If the icon does not appear on the bar right away, place it explicitly:

```bash
omarchy bar put io.github.minisiowo.transcript --section right
```

## Optional Launcher Entry

To add **Transcript — Quick Copy** to the app launcher, run the bundled installer.

```bash
~/.config/omarchy/plugins/io.github.minisiowo.transcript/launcher/install-launcher.sh
```

Run the installer again after updating if the launcher entry or icon changes.

## Keyboard Shortcuts & IPC

Set Quick Copy from the gear menu in the panel. For manual setup, these example bindings go in `~/.config/hypr/bindings.lua`. Check for conflicts with `omarchy menu keybindings --print` first and skip any binding already configured.

```lua
o.bind("SUPER + SHIFT + Y", "Transcript Quick Copy", "omarchy-shell io.github.minisiowo.transcript.service quick")
o.bind("SUPER + ALT + Y", "Transcript Panel", "omarchy-shell io.github.minisiowo.transcript.service toggle")
```

The in-panel shortcut editor supports the following combinations.

- Modifiers: `SUPER`, `CTRL`, `ALT`, `SHIFT` (at least one required)
- Keys: `A–Z`, `0–9`, `F1–F12`
- Changes are written only when you click **Apply** (or press `Enter`). The backend edits only the exact managed `o.bind(..., "Transcript Quick Copy", "omarchy-shell io.github.minisiowo.transcript.service quick")` line (or appends it if missing), checks `hyprctl binds -j` for conflicts, saves a `bindings.lua.omarchy-transcript.bak` backup, writes atomically, verifies `hyprctl reload` and `hyprctl configerrors -j`, and rolls back automatically if verification fails.

IPC methods on `io.github.minisiowo.transcript.service`:

- `quick` — Start Quick Copy (opens the panel instead if a job is already running)
- `toggle` / `open` / `close` — Control the panel on the focused monitor
- `cancel` — Cancel an active fetch
- `status` — Return current state as JSON

## Output Format

Quick Copy and manual fetches produce clean Markdown without timestamps:

```markdown
# Learn Python - Full Course for Beginners [Tutorial]

- Channel: freeCodeCamp.org
- Source: https://www.youtube.com/watch?v=rfscVS0vtbw
- Language: en
- Duration: 4:26:52
- Captions: Manual (original)

## Transcript

[Caption text without timestamps]
```

The plugin uses existing captions. Videos without subtitles require a separate transcription tool.

## Localization

Ships with **English (`en`)** and **Polish (`pl`)** translations in `i18n/en.json` and `i18n/pl.json`, following Omarchy's language setting live.

## Settings

![Transcript settings](docs/settings.png)

Settings are stored in `~/.config/omarchy/transcript/config.json` (falling back to bar widget defaults before a config file is written):

- **Preferred languages** (default: `original,en,pl`): Comma-separated order for Quick Copy. Within each language, manual captions are preferred over auto-generated captions.
- **Allow YouTube translations** (default: `false`): Enables YouTube auto-translated tracks as a last-resort fallback in Quick Copy. Manual track selection in the panel always lists available tracks.
- **History limit** (default: `20`, UI/manifest range `0–200`): Number of transcripts kept locally. Set to `0` to stop adding entries. Clear previous entries first if you want to delete them. The latest result is still cached for manual copy or export.

## Privacy & Cookies

- **No background clipboard polling**: The clipboard is read only when you invoke an action — Quick Copy, clicking Paste, **and** starting a manual fetch from the panel. Manual fetches read the clipboard once before starting and once after finishing so your clipboard is left untouched if you copy something else while a fetch is running; if the initial clipboard content exceeds the 1 MiB clipboard limit, the final clipboard check and automatic copy are skipped.
- **Clipboard safety**: Empty transcripts are rejected. If the clipboard changed during a fetch (or exceeded the 1 MiB clipboard limit), the finished transcript stays available in the panel for manual copy or `.md` export.
- **Local storage**: Markdown exports are created with owner-only permissions. History is stored under `${XDG_DATA_HOME:-$HOME/.local/share}/omarchy-transcript` with `0700` directories and `0600` files. The latest cached result (`latest.json`) lives in `${XDG_RUNTIME_DIR}/omarchy-transcript` (falling back to `${XDG_DATA_HOME:-$HOME/.local/share}/omarchy-transcript/runtime`).
- **Cookies**: The plugin does not extract cookies from a browser. Treat cookie files like passwords. For age-restricted or member-only videos, you may place a Netscape-format `cookies.txt` outside the repository in the first matching location:
  1. `OMARCHY_TRANSCRIPT_COOKIES` environment variable
  2. `${XDG_CONFIG_HOME:-$HOME/.config}/omarchy-transcript/cookies.txt`
  3. `${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/transcript/cookies.txt`
  4. `${XDG_DATA_HOME:-$HOME/.local/share}/omarchy-transcript/cookies.txt`

  Cookie files must be regular files (not symlinks), owned by your user, and restricted to owner-only permissions (`chmod 600 cookies.txt`); unsafe files are rejected. The backend copies the validated file to a private `0600` temporary file under the runtime directory for `yt-dlp`, deletes the copy immediately afterward, and never writes back to your original file.
- **Safe rendering**: Video titles, channel names, track labels, and errors are sanitized before being sent to notifications or tooltips.

## Fallback & Limits

Subtitle download first requests the subtitle URL over HTTPS (restricted to `youtube.com`, `www.youtube.com`, `*.youtube.com`, and `*.googlevideo.com`). If that fails or returns empty data, it falls back to running `yt-dlp` directly (`--write-subs` / `--write-auto-subs`, `--sub-format json3/vtt`).

Large videos can hit the 90-second job timeout, the 20 MiB metadata limit or the 10 MiB subtitle limit.

## Update

```bash
omarchy plugin update io.github.minisiowo.transcript
```

If the old UI persists, wait for any active downloads to finish and run `omarchy restart shell`.

## Uninstall

1. If you added the launcher entry, run `~/.config/omarchy/plugins/io.github.minisiowo.transcript/launcher/install-launcher.sh --remove` first.
2. Remove the Transcript Quick Copy and Transcript Panel bindings, if present, from `~/.config/hypr/bindings.lua`.
3. Run `omarchy plugin remove io.github.minisiowo.transcript`.

Removing the plugin leaves settings, history and exports on disk. For a full cleanup, review the storage paths above, `~/.config/omarchy/transcript`, and the shortcut backup in `~/.config/hypr`.

## Troubleshooting

Check live service state:

```bash
omarchy-shell io.github.minisiowo.transcript.service status
```

Verify required tools:

```bash
command -v python3 yt-dlp wl-paste wl-copy
yt-dlp --version
```

Validate the plugin manifest:

```bash
omarchy plugin validate ~/.config/omarchy/plugins/io.github.minisiowo.transcript
```

Common issues:

- **Sign-in or bot-check errors**: Supply an optional `cookies.txt` in one of the lookup paths above.
- **No subtitles available**: Some videos have captions disabled or only auto-translations (enable **Allow YouTube translations** in Settings or pick a track manually in the panel).
- **Clipboard changed during fetch**: The result is kept in the panel for manual copy or `.md` export.

## Development & Tests

All tests run offline without network access:

```bash
python3 -m unittest discover -s tests
node --test tests/*.mjs
```

For planned features, see [ROADMAP.md](ROADMAP.md). Release notes are in [CHANGELOG.md](CHANGELOG.md). Licensed under the [MIT License](LICENSE).
