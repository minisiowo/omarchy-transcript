#!/usr/bin/env python3
"""Omarchy Transcript Python backend.

Reads one JSON request object from stdin and writes one compact JSON response
object to stdout. Uses only the Python standard library plus system yt-dlp,
wl-paste, and wl-copy CLIs.
"""

from __future__ import annotations

import contextlib
import datetime
import errno
import fcntl
import html
import json
import os
import re
import resource
import secrets
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
}
YOUTU_BE_HOSTS = {"youtu.be", "www.youtu.be"}
YOUTUBE_NOCOOKIE_HOSTS = {"youtube-nocookie.com", "www.youtube-nocookie.com"}
SUBTITLE_ALLOWED_HOST_SUFFIXES = (".youtube.com", ".googlevideo.com")
SUBTITLE_ALLOWED_HOSTS = {"youtube.com", "www.youtube.com"}

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
LEGACY_ENTRY_ID_VIDEO_ID_RE = re.compile(r"^\d+_([A-Za-z0-9_-]{11})_[0-9a-f]{6}$")
ENTRY_ID_RE = re.compile(r"^(?:latest|[A-Za-z0-9_-]{1,64})$")
ENTRY_ID_TIMESTAMP_RE = re.compile(r"\A([0-9]+)(?:_|\Z)")
TRACK_ID_RE = re.compile(r"^(manual|auto|translation):([A-Za-z0-9._-]{1,32})$")
SUB_LANG_RAW_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
LANG_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")
VTT_TIMING_RE = re.compile(
    r"^(?:(?P<sh>\d{1,2}):)?(?P<sm>\d{2}):(?P<ss>\d{2})\.(?P<sms>\d{3})\s*-->\s*"
    r"(?:(?P<eh>\d{1,2}):)?(?P<em>\d{2}):(?P<es>\d{2})\.(?P<ems>\d{3})"
)
VTT_TAG_RE = re.compile(r"<[^>]+>")
_CONTROL_OR_WHITESPACE_RE = re.compile(r"[\x00-\x1f\x7f\s]+")

DEFAULT_LANGUAGES = "original,en,pl"
DEFAULT_LIMIT = 20
MAX_LIMIT = 500
MAX_REQUEST_BYTES = 64 * 1024
MAX_URL_LENGTH = 2048
MAX_PATH_LENGTH = 4096
MAX_TITLE_LENGTH = 300
MAX_CHANNEL_LENGTH = 200
MAX_LANGUAGE_LENGTH = 64
MAX_DURATION_LENGTH = 32
MAX_CAPTIONS_LENGTH = 64
MAX_DATE_LENGTH = 64
MAX_TRACK_NAME_LENGTH = 128
MAX_CLIPBOARD_BYTES = 1 * 1024 * 1024
MAX_CLIPBOARD_STDERR_BYTES = 64 * 1024
MAX_YTDLP_JSON_BYTES = 20 * 1024 * 1024
MAX_YTDLP_STDERR_BYTES = 256 * 1024
MAX_YTDLP_CLI_STDOUT_BYTES = 256 * 1024
MAX_HYPRCTL_STDOUT_BYTES = 2 * 1024 * 1024
MAX_HYPRCTL_STDERR_BYTES = 64 * 1024
MAX_SUBTITLE_BYTES = 10 * 1024 * 1024
MAX_COOKIES_BYTES = 1 * 1024 * 1024
MAX_STORED_INDEX_BYTES = 2 * 1024 * 1024
MAX_STORED_ENTRY_BYTES = 32 * 1024 * 1024
MAX_SUBTITLE_WORKDIR_FILES = 16
YTDLP_TIMEOUT_SECONDS = 30
SUBTITLE_HTTP_TIMEOUT_SECONDS = 15
CLIPBOARD_TIMEOUT_SECONDS = 5
_DEFERRED_SIGNALS = frozenset(
    sig
    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGHUP", None))
    if sig is not None
)

VALID_ACTIONS = {
    "quick",
    "tracks",
    "fetch",
    "history",
    "copy",
    "delete",
    "clear",
    "export",
    "paste",
    "shortcutGet",
    "shortcutSet",
}

QUICK_COPY_DESCRIPTION = "Transcript Quick Copy"
QUICK_COPY_COMMAND = "omarchy-shell io.github.minisiowo.transcript.service quick"
QUICK_COPY_BIND_RE = re.compile(
    r'^(?P<indent>[ \t]*)o\.bind\("(?P<chord>[^"\r\n]+)",\s*'
    r'"Transcript Quick Copy",\s*'
    r'"omarchy-shell io\.github\.minisiowo\.transcript\.service quick"\)'
    r'(?P<trailing>[ \t]*)(?P<eol>\r?\n|\Z)'
)
SHORTCUT_MOD_MASKS = {
    "SUPER": 64,
    "CTRL": 4,
    "ALT": 8,
    "SHIFT": 1,
}
SHORTCUT_MOD_ORDER = ("SUPER", "CTRL", "ALT", "SHIFT")
SHORTCUT_KEY_RE = re.compile(r"^(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))$")
SHORTCUT_MAX_LENGTH = 64
HYPRCTL_TIMEOUT_SECONDS = 5


class BackendError(Exception):
    """Structured error returned to the caller as {ok: false, error: ...}."""


class ClipboardTooLargeError(BackendError):
    """Raised when clipboard content exceeds MAX_CLIPBOARD_BYTES."""


class StoredFileTooLargeError(BackendError):
    """Raised when a stored JSON file exceeds its read size bound."""


LATEST_CHANGED_ERROR = (
    "The latest transcript changed before this action ran. Retry on the current transcript."
)


class LatestChangedError(BackendError):
    """Raised when latest.json no longer matches the caller's expected record id."""


# ---------------------------------------------------------------------------
# URL and input validation
# ---------------------------------------------------------------------------


def parse_youtube_video_id(raw_url: str) -> str | None:
    """Extract and validate an 11-character YouTube video ID from a URL."""
    if not isinstance(raw_url, str):
        return None
    url = raw_url.strip()
    if not url or len(url) > MAX_URL_LENGTH:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return None

    if "://" in url:
        candidate = url
    else:
        # Reject explicit non-http schemes like javascript: or file:
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", url):
            return None
        candidate = "https://" + url

    try:
        parsed = urllib.parse.urlparse(candidate)
    except ValueError:
        return None

    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None

    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return None

    path_parts = [part for part in parsed.path.split("/") if part]
    video_id: str | None = None

    if hostname in YOUTUBE_HOSTS:
        if len(path_parts) == 1 and path_parts[0] == "watch":
            video_id = urllib.parse.parse_qs(parsed.query).get("v", [None])[0]
        elif len(path_parts) >= 2 and path_parts[0] in ("shorts", "live", "embed", "v"):
            video_id = path_parts[1]
    elif hostname in YOUTUBE_NOCOOKIE_HOSTS:
        if len(path_parts) >= 2 and path_parts[0] == "embed":
            video_id = path_parts[1]
    elif hostname in YOUTU_BE_HOSTS:
        if path_parts:
            video_id = path_parts[0]
    else:
        return None

    if video_id and VIDEO_ID_RE.match(video_id):
        return video_id
    return None


def canonical_youtube_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def resolve_history_video_id(item: dict[str, Any]) -> str:
    """Return a validated 11-char YouTube video ID from a history index item.

    Prefers an explicit `video_id` field for new entries and falls back to the
    anchored legacy generated entry id pattern (`timestamp_videoid_hex6`).
    """
    if "video_id" in item and item["video_id"] is not None and item["video_id"] != "":
        explicit = item["video_id"]
        if isinstance(explicit, str) and VIDEO_ID_RE.fullmatch(explicit):
            return explicit
        return ""
    entry_id = item.get("id")
    if isinstance(entry_id, str):
        match = LEGACY_ENTRY_ID_VIDEO_ID_RE.fullmatch(entry_id)
        if match:
            return match.group(1)
    return ""


def validate_languages(raw: Any) -> list[str]:
    if raw is None:
        raw = DEFAULT_LANGUAGES
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        parts = [p.strip() for p in raw]
    else:
        raise BackendError("Invalid languages parameter")

    result: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if not part:
            continue
        lower = part.lower()
        if lower != "original" and not LANG_TOKEN_RE.match(part):
            raise BackendError(f"Invalid language code: {part}")
        if lower not in seen:
            seen.add(lower)
            result.append(part)
        if len(result) > 20:
            raise BackendError("Too many languages specified")

    if not result:
        return ["original", "en", "pl"]
    return result


def validate_bool(raw: Any, name: str, default: bool = False) -> bool:
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise BackendError(f"Invalid {name} parameter")
    return raw


def validate_limit(raw: Any) -> int:
    if raw is None:
        return DEFAULT_LIMIT
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise BackendError("Invalid limit parameter")
    if raw < 0 or raw > MAX_LIMIT:
        raise BackendError(f"Limit must be between 0 and {MAX_LIMIT}")
    return raw


def validate_entry_id(raw: Any) -> str:
    if not isinstance(raw, str) or not ENTRY_ID_RE.fullmatch(raw):
        raise BackendError("Invalid entry id")
    return raw


def validate_expected_id(raw: Any) -> str:
    if not isinstance(raw, str) or raw == "latest" or not ENTRY_ID_RE.fullmatch(raw):
        raise BackendError("Invalid expected id")
    return raw


def validate_cutoff_ms(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise BackendError("Invalid cutoff parameter")
    return raw


def _parse_entry_id_timestamp_ms(entry_id: Any) -> int | None:
    if not isinstance(entry_id, str):
        return None
    match = ENTRY_ID_TIMESTAMP_RE.match(entry_id)
    if not match:
        return None
    return int(match.group(1))


def _is_entry_older_or_equal(entry_id: Any, cutoff_ms: int) -> bool:
    ts = _parse_entry_id_timestamp_ms(entry_id)
    if ts is None:
        return True
    return ts <= cutoff_ms


def validate_track_id(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str) or not TRACK_ID_RE.match(raw):
        raise BackendError("Invalid track id")
    return raw


def validate_export_path(raw: Any) -> Path:
    if not isinstance(raw, str):
        raise BackendError("Invalid export path")
    if not raw or not raw.strip() or len(raw) > MAX_PATH_LENGTH:
        raise BackendError("Invalid export path")
    if "\x00" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise BackendError("Invalid characters in export path")
    if raw.endswith("/") or raw.endswith(os.sep):
        raise BackendError("Export path must be a file, not a directory")

    expanded = os.path.expanduser(raw)
    name = os.path.basename(expanded)
    if not name or name in (".", ".."):
        raise BackendError("Invalid export filename")

    path = Path(expanded)
    if path.exists() and path.is_dir():
        raise BackendError("Export path is a directory")
    parent = path.parent
    if not parent.exists() or not parent.is_dir():
        raise BackendError("Export directory does not exist")
    return path


def sanitize_single_line(
    text: Any,
    fallback: str = "",
    max_length: int | None = None,
) -> str:
    if not isinstance(text, str):
        return fallback
    cleaned = _CONTROL_OR_WHITESPACE_RE.sub(" ", text).strip()
    if max_length is not None and max_length >= 0 and len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned or fallback


# ---------------------------------------------------------------------------
# Bounded subprocess execution
# ---------------------------------------------------------------------------


class _ProcessTimeoutError(Exception):
    """Internal error raised when a bounded subprocess exceeds its timeout."""


class _ProcessOutputLimitError(Exception):
    """Internal error raised when a bounded subprocess exceeds stdout/stderr caps."""

    def __init__(self, stream: str, limit: int) -> None:
        super().__init__(f"{stream} exceeded {limit} bytes")
        self.stream = stream
        self.limit = limit


class _ProcessDiskLimitError(Exception):
    """Internal error raised when a bounded subprocess exceeds temp dir limits."""


class _ProcessResult:
    __slots__ = ("returncode", "stdout", "stderr")

    def __init__(self, returncode: int, stdout: bytes, stderr: bytes) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _apply_fsize_limit(limit_bytes: int) -> None:
    if limit_bytes < 0:
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    target_hard = limit_bytes if hard == resource.RLIM_INFINITY else min(limit_bytes, hard)
    target_soft = target_hard if soft == resource.RLIM_INFINITY else min(target_hard, soft)
    resource.setrlimit(resource.RLIMIT_FSIZE, (target_soft, target_hard))


def _is_fsize_error(returncode: int, stderr: str) -> bool:
    if hasattr(signal, "SIGXFSZ") and returncode == -signal.SIGXFSZ:
        return True
    lower = stderr.lower()
    efbig_msg = os.strerror(errno.EFBIG).lower()
    return (
        "file too large" in lower
        or (bool(efbig_msg) and efbig_msg in lower)
        or f"errno {errno.EFBIG}" in lower
    )


def _check_dir_limits(root: Path, max_bytes: int, max_files: int | None = None) -> None:
    """Best-effort incremental check of workdir entry count and regular-file size.

    Iterates os.scandir() lazily so an entry-count burst aborts without
    materializing the whole directory. Note that periodic polling provides a
    best-effort aggregate cap (transient files created and unlinked between
    polls cannot be prevented without OS-level quotas or cgroups), while
    RLIMIT_FSIZE enforces the hard per-file size limit.
    """
    total_bytes = 0
    total_entries = 0
    seen_inodes: set[tuple[int, int]] = set()
    stack = [root]

    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    total_entries += 1
                    if max_files is not None and total_entries > max_files:
                        raise _ProcessDiskLimitError()
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(Path(entry.path))
                    elif stat.S_ISREG(st.st_mode):
                        inode_key = (st.st_dev, st.st_ino)
                        if inode_key in seen_inodes:
                            continue
                        seen_inodes.add(inode_key)
                        total_bytes += st.st_size
                        if total_bytes > max_bytes:
                            raise _ProcessDiskLimitError()
        except OSError:
            continue


def _kill_and_reap_process_group(proc: subprocess.Popen[bytes]) -> None:
    """Kill the child's process group and reap the child process.

    Safety invariant: callers keep ``proc`` unreaped (``proc.returncode is None``)
    until failure checks (such as the final workdir scan) have completed. While
    ``proc`` is unreaped, the kernel cannot reuse ``proc.pid`` for an unrelated
    process, so ``os.killpg(proc.pid, SIGKILL)`` safely targets only our child's
    process group even after the leader has exited into a zombie state.
    Descendants that intentionally detach into a new process group or session
    cannot be reached via process-group signals.
    """
    saved_sigmask: set[int] | None = None
    if hasattr(signal, "pthread_sigmask") and _DEFERRED_SIGNALS:
        saved_sigmask = signal.pthread_sigmask(signal.SIG_BLOCK, _DEFERRED_SIGNALS)
    try:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    if proc.poll() is None:
                        proc.kill()
                except OSError:
                    pass

        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass

        if proc.returncode is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass
    finally:
        if saved_sigmask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, saved_sigmask)


def _child_has_exited_unreaped(pid: int) -> Any:
    """Return waitid result if ``pid`` has exited (leaving it unreaped), else None."""
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)


def _run_bounded_process(
    cmd: list[str],
    *,
    timeout: float,
    max_stdout_bytes: int,
    max_stderr_bytes: int,
    preexec_fn: Any = None,
    watch_dir: Path | None = None,
    max_dir_bytes: int | None = None,
    max_dir_files: int | None = None,
    poll_interval: float = 0.05,
) -> _ProcessResult:
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    wait_selector: selectors.BaseSelector | None = None
    pidfd: int | None = None
    proc: subprocess.Popen[bytes] | None = None

    has_sigmask = hasattr(signal, "pthread_sigmask") and bool(_DEFERRED_SIGNALS)
    saved_sigmask: set[int] | None = (
        signal.pthread_sigmask(signal.SIG_BLOCK, _DEFERRED_SIGNALS)
        if has_sigmask
        else None
    )
    mask_restored = saved_sigmask is None

    def _restore_sigmask() -> None:
        nonlocal mask_restored
        if not mask_restored and saved_sigmask is not None:
            mask_restored = True
            signal.pthread_sigmask(signal.SIG_SETMASK, saved_sigmask)

    def _child_preexec() -> None:
        if saved_sigmask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, saved_sigmask)
        if preexec_fn is not None:
            preexec_fn()

    def _check_watch_dir() -> None:
        if watch_dir is not None and max_dir_bytes is not None:
            _check_dir_limits(
                watch_dir,
                max_bytes=max_dir_bytes,
                max_files=max_dir_files,
            )

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=_child_preexec,
        )
        if hasattr(os, "pidfd_open"):
            try:
                pidfd = os.pidfd_open(proc.pid)
            except OSError:
                pidfd = None
        # proc is now owned by this try block. Restoring the signal mask delivers
        # any SIGTERM/SIGHUP that arrived during Popen so except kills the group.
        _restore_sigmask()

        assert proc.stdout is not None and proc.stderr is not None
        os.set_blocking(proc.stdout.fileno(), False)
        os.set_blocking(proc.stderr.fileno(), False)
        selector.register(proc.stdout, selectors.EVENT_READ, "stdout")
        selector.register(proc.stderr, selectors.EVENT_READ, "stderr")

        while selector.get_map():
            _check_watch_dir()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _ProcessTimeoutError()

            wait_timeout = min(remaining, poll_interval) if watch_dir is not None else remaining
            events = selector.select(timeout=wait_timeout)

            for key, _ in events:
                stream_name: str = key.data
                fd = key.fd
                if stream_name == "stdout":
                    buf = stdout_buf
                    limit = max_stdout_bytes
                else:
                    buf = stderr_buf
                    limit = max_stderr_bytes

                read_size = min(65536, (limit - len(buf)) + 1)
                try:
                    chunk = os.read(fd, read_size)
                except (BlockingIOError, InterruptedError):
                    continue

                if not chunk:
                    selector.unregister(key.fileobj)
                    try:
                        key.fileobj.close()
                    except OSError:
                        pass
                    continue

                buf.extend(chunk)
                if len(buf) > limit:
                    raise _ProcessOutputLimitError(stream_name, limit)

            _check_watch_dir()

        # Wait for the leader to exit WITHOUT reaping it (WNOWAIT), pinning its
        # PID/PGID against PID reuse while we run the final watch_dir check and
        # kill any surviving process-group members on failure.
        if pidfd is not None:
            wait_selector = selectors.DefaultSelector()
            wait_selector.register(pidfd, selectors.EVENT_READ)

        wait_info = None
        while True:
            _check_watch_dir()
            wait_info = _child_has_exited_unreaped(proc.pid)
            if wait_info is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _ProcessTimeoutError()
            wait_step = min(remaining, poll_interval) if watch_dir is not None else remaining
            if wait_selector is not None:
                wait_selector.select(timeout=wait_step)
            else:
                time.sleep(min(wait_step, poll_interval))

        _check_watch_dir()

        # If the leader exited non-zero or was killed by a signal, kill any
        # remaining members of its process group before reaping the leader.
        if wait_info.si_code != os.CLD_EXITED or wait_info.si_status != 0:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass

        returncode = proc.wait()
        return _ProcessResult(returncode, bytes(stdout_buf), bytes(stderr_buf))
    except BaseException:
        if proc is not None:
            _kill_and_reap_process_group(proc)
        raise
    finally:
        _restore_sigmask()
        selector.close()
        if wait_selector is not None:
            wait_selector.close()
        if pidfd is not None:
            try:
                os.close(pidfd)
            except OSError:
                pass
        if proc is not None:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass


# ---------------------------------------------------------------------------
# Clipboard (wl-paste / wl-copy)
# ---------------------------------------------------------------------------


class Clipboard:
    def __init__(
        self,
        timeout: int = CLIPBOARD_TIMEOUT_SECONDS,
        max_bytes: int | None = None,
    ) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes

    def read_text(self, allow_empty_error: bool = True) -> str:
        max_stdout = MAX_CLIPBOARD_BYTES if self.max_bytes is None else self.max_bytes
        try:
            proc = _run_bounded_process(
                ["wl-paste", "--no-newline"],
                timeout=self.timeout,
                max_stdout_bytes=max_stdout,
                max_stderr_bytes=MAX_CLIPBOARD_STDERR_BYTES,
            )
        except FileNotFoundError as exc:
            raise BackendError("wl-paste is not installed") from exc
        except _ProcessTimeoutError as exc:
            raise BackendError("Clipboard read timed out") from exc
        except _ProcessOutputLimitError as exc:
            if exc.stream == "stdout":
                raise ClipboardTooLargeError("Clipboard content is too large") from exc
            raise BackendError("Clipboard error output is too large") from exc

        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip().lower()
            if allow_empty_error and (
                not stderr
                or "nothing is copied" in stderr
                or "no selection" in stderr
                or "selection" in stderr
            ):
                return ""
            raise BackendError(f"Failed to read clipboard: {stderr or 'unknown error'}")

        return proc.stdout.decode("utf-8", errors="replace")

    def write_text(self, text: str) -> None:
        # Must NOT capture stdout/stderr: wl-copy forks a background daemon that
        # keeps inherited pipes open, which would hang subprocess.run.
        try:
            proc = subprocess.run(
                ["wl-copy"],
                input=text.encode("utf-8"),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self.timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise BackendError("wl-copy is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise BackendError("Clipboard write timed out") from exc

        if proc.returncode != 0:
            raise BackendError("Failed to write to clipboard")


# ---------------------------------------------------------------------------
# Private XDG Storage
# ---------------------------------------------------------------------------


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    parent = path.parent
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_export_bytes(path: Path, data: bytes, overwrite: bool) -> None:
    if not overwrite and os.path.lexists(path):
        raise BackendError("exists")

    parent = path.parent
    fd, tmp_name = tempfile.mkstemp(prefix=".omarchy-export-", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

        if overwrite:
            os.replace(tmp_path, path)
            return

        # Atomic no-overwrite placement via hardlink; fallback to O_EXCL if FS lacks hardlinks
        try:
            os.link(tmp_path, path)
            tmp_path.unlink(missing_ok=True)
        except FileExistsError as exc:
            raise BackendError("exists") from exc
        except OSError:
            if os.path.lexists(path):
                raise BackendError("exists")
            try:
                out_fd = os.open(
                    str(path),
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
            except FileExistsError as exc:
                raise BackendError("exists") from exc
            try:
                with os.fdopen(out_fd, "wb") as out_handle:
                    out_handle.write(data)
                    out_handle.flush()
                    os.fsync(out_handle.fileno())
            except BaseException:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            finally:
                tmp_path.unlink(missing_ok=True)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_bounded_file_bytes(
    path: Path,
    max_bytes: int,
    label: str,
    *,
    allow_missing: bool = False,
) -> bytes | None:
    """Read a regular, non-symlink file up to ``max_bytes`` without blocking."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError as exc:
        if allow_missing:
            return None
        raise BackendError(f"{label} not found") from exc
    except OSError as exc:
        if exc.errno == errno.ENOENT and allow_missing:
            return None
        if exc.errno == errno.ELOOP:
            raise BackendError(f"{label} must not be a symbolic link") from exc
        if exc.errno in (errno.EISDIR, errno.ENXIO):
            raise BackendError(f"{label} is not a regular file") from exc
        raise BackendError(f"Failed to read {label.lower()}") from exc

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise BackendError(f"{label} is not a regular file")
        if st.st_size > max_bytes:
            raise StoredFileTooLargeError(f"{label} is too large")
        chunks: list[bytes] = []
        total = 0
        limit = max_bytes + 1
        while total < limit:
            chunk = os.read(fd, min(65536, limit - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            raise StoredFileTooLargeError(f"{label} is too large")
        return b"".join(chunks)
    except BackendError:
        raise
    except OSError as exc:
        raise BackendError(f"Failed to read {label.lower()}") from exc
    finally:
        os.close(fd)


STORAGE_LOCK_FILENAME = ".history.lock"
STORAGE_LOCK_TIMEOUT_SECONDS = 5.0
STORAGE_LOCK_POLL_INTERVAL_SECONDS = 0.01


class Storage:
    def __init__(
        self,
        data_dir: Path | None = None,
        runtime_dir: Path | None = None,
        config_dir: Path | None = None,
        lock_timeout: float = STORAGE_LOCK_TIMEOUT_SECONDS,
    ) -> None:
        if data_dir is None:
            xdg_data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
            data_dir = Path(xdg_data) / "omarchy-transcript"
        if config_dir is None:
            xdg_config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
            config_dir = Path(xdg_config) / "omarchy-transcript"
        if runtime_dir is None:
            xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
            if xdg_runtime and Path(xdg_runtime).is_dir():
                runtime_dir = Path(xdg_runtime) / "omarchy-transcript"
            else:
                runtime_dir = data_dir / "runtime"

        self.data_dir = data_dir
        self.entries_dir = data_dir / "entries"
        self.index_path = data_dir / "index.json"
        self.lock_path = data_dir / STORAGE_LOCK_FILENAME
        self.lock_timeout = lock_timeout
        self.runtime_dir = runtime_dir
        self.latest_path = runtime_dir / "latest.json"
        self.config_dir = config_dir

    def _cookie_candidates(self) -> list[Path]:
        env_path = os.environ.get("OMARCHY_TRANSCRIPT_COOKIES")
        candidates: list[Path] = []
        if env_path:
            candidates.append(Path(env_path))
        candidates.append(self.config_dir / "cookies.txt")
        xdg_config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        candidates.append(Path(xdg_config) / "omarchy" / "transcript" / "cookies.txt")
        candidates.append(self.data_dir / "cookies.txt")
        return candidates

    @staticmethod
    def _read_cookie_candidate(candidate: Path) -> bytes | None:
        raw_path = str(candidate)
        if "\x00" in raw_path:
            raise BackendError("Unsafe cookie file path: invalid path")

        flags = (
            os.O_RDONLY
            | os.O_NOFOLLOW
            | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        symlink_errnos = {
            err
            for err in (
                errno.ELOOP,
                getattr(errno, "EMLINK", None),
                getattr(errno, "EFTYPE", None),
            )
            if err is not None
        }

        try:
            fd = os.open(raw_path, flags)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR):
                return None
            if exc.errno in symlink_errnos:
                raise BackendError(
                    f"Unsafe cookie file {candidate}: symbolic links are not allowed. "
                    "Replace the symlink with a regular file and run chmod 600."
                ) from exc
            if exc.errno == errno.EISDIR:
                raise BackendError(
                    f"Unsafe cookie file {candidate}: path is a directory, not a regular file. "
                    "Replace it with a regular file and run chmod 600."
                ) from exc
            if exc.errno == errno.ENXIO:
                raise BackendError(
                    f"Unsafe cookie file {candidate}: not a regular file. "
                    "Replace it with a regular file and run chmod 600."
                ) from exc
            if exc.errno in (errno.EACCES, errno.EPERM):
                raise BackendError(
                    f"Cannot read cookie file {candidate}: permission denied. "
                    "Ensure it is owned by your user and run chmod 600."
                ) from exc
            raise BackendError(
                f"Failed to open cookie file {candidate}: {exc.strerror or type(exc).__name__}"
            ) from exc

        try:
            st = os.fstat(fd)
            if stat.S_ISDIR(st.st_mode):
                raise BackendError(
                    f"Unsafe cookie file {candidate}: path is a directory, not a regular file. "
                    "Replace it with a regular file and run chmod 600."
                )
            if not stat.S_ISREG(st.st_mode):
                raise BackendError(
                    f"Unsafe cookie file {candidate}: not a regular file. "
                    "Replace it with a regular file and run chmod 600."
                )
            if st.st_uid != os.geteuid():
                raise BackendError(
                    f"Unsafe cookie file {candidate}: owned by another user. "
                    "Change ownership to your account and run chmod 600."
                )
            mode = stat.S_IMODE(st.st_mode)
            if mode & 0o077:
                raise BackendError(
                    f"Unsafe cookie file {candidate}: permissions {mode:04o} allow group/other access. "
                    f"Fix with: chmod 600 {candidate}"
                )
            if st.st_size > MAX_COOKIES_BYTES:
                raise BackendError(
                    f"Cookie file {candidate} is too large (maximum {MAX_COOKIES_BYTES} bytes)."
                )

            chunks: list[bytes] = []
            total = 0
            limit = MAX_COOKIES_BYTES + 1
            try:
                while total < limit:
                    chunk = os.read(fd, min(65536, limit - total))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    total += len(chunk)
            except OSError as exc:
                raise BackendError(
                    f"Failed to read cookie file {candidate}: {exc.strerror or type(exc).__name__}"
                ) from exc

            if total > MAX_COOKIES_BYTES:
                raise BackendError(
                    f"Cookie file {candidate} is too large (maximum {MAX_COOKIES_BYTES} bytes)."
                )
            return b"".join(chunks)
        finally:
            os.close(fd)

    def _load_validated_cookies(self) -> bytes | None:
        for candidate in self._cookie_candidates():
            data = self._read_cookie_candidate(candidate)
            if data is not None:
                return data
        return None

    @contextlib.contextmanager
    def prepared_cookies_file(self) -> Iterator[Path | None]:
        """Validate and copy cookies.txt into a private 0600 temp file if present.

        Yields None when no cookie candidate exists. Raises BackendError when an
        existing candidate is unsafe. Always deletes the temporary copy on exit.
        """
        data = self._load_validated_cookies()
        if data is None:
            yield None
            return

        tmp_dir: Path | None = None
        try:
            try:
                _ensure_private_dir(self.runtime_dir)
                tmp_dir = Path(tempfile.mkdtemp(prefix=".cookies-", dir=str(self.runtime_dir)))
                os.chmod(tmp_dir, 0o700)
                tmp_cookie = tmp_dir / "cookies.txt"
                out_fd = os.open(
                    str(tmp_cookie),
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | getattr(os, "O_CLOEXEC", 0),
                    0o600,
                )
                try:
                    os.fchmod(out_fd, 0o600)
                    with os.fdopen(out_fd, "wb") as handle:
                        out_fd = -1
                        handle.write(data)
                        handle.flush()
                finally:
                    if out_fd >= 0:
                        os.close(out_fd)
            except OSError as exc:
                raise BackendError("Failed to prepare temporary cookie file") from exc

            yield tmp_cookie
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def _load_index_state(self) -> tuple[list[dict[str, Any]], bytes | None]:
        """Load index entries, distinguishing missing, unreadable, and corrupt files.

        - Missing file -> returns ([], None).
        - Unreadable / oversized / non-regular file -> raises BackendError so
          callers never silently replace existing history.
        - Unparseable UTF-8 / JSON or non-list JSON -> returns ([], raw_bytes)
          so read paths stay non-destructive while write paths can preserve a
          backup before recovering.
        """
        raw_bytes = _read_bounded_file_bytes(
            self.index_path,
            MAX_STORED_INDEX_BYTES,
            "History index",
            allow_missing=True,
        )
        if raw_bytes is None:
            return [], None
        try:
            raw = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return [], raw_bytes
        if not isinstance(raw, list):
            return [], raw_bytes
        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and ENTRY_ID_RE.match(item["id"]):
                item_id = item["id"]
                if item_id != "latest" and item_id not in seen_ids:
                    seen_ids.add(item_id)
                    items.append(item)
        return items, None

    def _backup_corrupt_index(self, raw_bytes: bytes) -> Path:
        try:
            _ensure_private_dir(self.data_dir)
            ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_path = self.data_dir / f"index.json.corrupt.{ts}_{secrets.token_hex(3)}.bak"
            _atomic_write_bytes(backup_path, raw_bytes, mode=0o600)
            return backup_path
        except OSError as exc:
            raise BackendError("Failed to back up corrupted history index") from exc

    def _backup_oversized_index(self) -> tuple[Path, bool]:
        """Back up an already-oversized index.json without reading it into memory.

        Returns (backup_path, moved), where moved=False means os.link left
        index.json intact until replaced, and moved=True means index.json was
        renamed to backup_path as a fallback when hardlinks are unavailable.
        """
        try:
            _ensure_private_dir(self.data_dir)
            ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_path = self.data_dir / f"index.json.oversized.{ts}_{secrets.token_hex(3)}.bak"
            try:
                os.link(self.index_path, backup_path)
                moved = False
            except OSError as exc:
                if exc.errno not in (
                    errno.EXDEV,
                    errno.EPERM,
                    errno.EOPNOTSUPP,
                    errno.ENOSYS,
                    errno.EMLINK,
                ):
                    raise
                os.replace(self.index_path, backup_path)
                moved = True
            try:
                os.chmod(backup_path, 0o600)
            except OSError:
                pass
            return backup_path, moved
        except OSError as exc:
            raise BackendError("Failed to back up oversized history index") from exc

    def _rollback_oversized_backup(self, backup_path: Path | None, moved: bool) -> None:
        if backup_path is None:
            return
        try:
            if moved:
                os.replace(backup_path, self.index_path)
            else:
                backup_path.unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _serialize_entry(record: dict[str, Any], label: str = "Transcript entry") -> bytes:
        payload = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > MAX_STORED_ENTRY_BYTES:
            raise StoredFileTooLargeError(f"{label} is too large")
        return payload

    @staticmethod
    def _serialize_index(items: list[dict[str, Any]]) -> bytes:
        payload = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > MAX_STORED_INDEX_BYTES:
            raise StoredFileTooLargeError("History index is too large")
        return payload

    @staticmethod
    def _build_summary(record: dict[str, Any], entry_id: str) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "id": entry_id,
            "title": sanitize_single_line(record.get("title"), "", max_length=MAX_TITLE_LENGTH),
            "channel": sanitize_single_line(record.get("channel"), "", max_length=MAX_CHANNEL_LENGTH),
            "language": sanitize_single_line(record.get("language"), "", max_length=MAX_LANGUAGE_LENGTH),
            "date": sanitize_single_line(record.get("date"), "", max_length=MAX_DATE_LENGTH),
        }
        video_id = record.get("video_id")
        if isinstance(video_id, str) and VIDEO_ID_RE.fullmatch(video_id):
            summary["video_id"] = video_id
        return summary

    def _load_index(self) -> list[dict[str, Any]]:
        items, _ = self._load_index_state()
        return items

    def _save_index(self, items: list[dict[str, Any]]) -> None:
        payload = self._serialize_index(items)
        _ensure_private_dir(self.data_dir)
        _atomic_write_bytes(self.index_path, payload, mode=0o600)

    def _entry_path(self, entry_id: str) -> Path:
        if entry_id == "latest":
            return self.latest_path
        return self.entries_dir / f"{entry_id}.json"

    def _open_lock_file(self) -> int:
        try:
            _ensure_private_dir(self.data_dir)
        except OSError as exc:
            raise BackendError("Failed to prepare history storage directory") from exc

        open_flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            open_flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            open_flags |= os.O_CLOEXEC
        if hasattr(os, "O_NONBLOCK"):
            open_flags |= os.O_NONBLOCK

        try:
            fd = os.open(str(self.lock_path), open_flags, 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise BackendError("History lock file must not be a symbolic link") from exc
            raise BackendError("Failed to open history lock file") from exc

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise BackendError("History lock path is not a regular file")
            if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
                raise BackendError("History lock file is not owned by current user")
            os.fchmod(fd, 0o600)
        except BackendError:
            os.close(fd)
            raise
        except OSError as exc:
            os.close(fd)
            raise BackendError("Failed to secure history lock file") from exc
        except BaseException:
            os.close(fd)
            raise
        return fd

    @contextlib.contextmanager
    def _history_lock(self, *, shared: bool = False):
        fd = self._open_lock_file()
        locked = False
        try:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            deadline = time.monotonic() + max(0.0, float(self.lock_timeout))
            while True:
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError as exc:
                    if exc.errno == errno.EINTR:
                        if time.monotonic() >= deadline:
                            raise BackendError("Timed out waiting for history storage lock") from exc
                        continue
                    if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                        raise BackendError("Failed to acquire history storage lock") from exc
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise BackendError("Timed out waiting for history storage lock") from exc
                    time.sleep(min(STORAGE_LOCK_POLL_INTERVAL_SECONDS, remaining))
            yield
        finally:
            if locked:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                os.close(fd)
            except OSError:
                pass

    def _validate_entries_dir(self, *, allow_missing: bool) -> os.stat_result | None:
        try:
            st = self.entries_dir.lstat()
        except FileNotFoundError as exc:
            if allow_missing:
                return None
            raise BackendError("History entries directory not found") from exc
        except OSError as exc:
            raise BackendError("Failed to inspect history directory") from exc
        if stat.S_ISLNK(st.st_mode):
            raise BackendError("History entries directory must not be a symbolic link")
        if not stat.S_ISDIR(st.st_mode):
            raise BackendError("History entries path is not a directory")
        return st

    def _save_latest_unlocked(self, record: dict[str, Any]) -> None:
        payload = self._serialize_entry(record, label="Transcript entry")
        _ensure_private_dir(self.runtime_dir)
        _atomic_write_bytes(self.latest_path, payload, mode=0o600)

    def save_latest(self, record: dict[str, Any]) -> None:
        self._serialize_entry(record, label="Transcript entry")
        with self._history_lock():
            self._save_latest_unlocked(record)

    def save_result(
        self,
        record: dict[str, Any],
        limit: int,
        id_factory: Callable[[], str] | None = None,
    ) -> str:
        """Save latest result to private runtime file, and to history if limit > 0."""
        # Validate candidate record size before touching any files or locks.
        entry_payload = self._serialize_entry(record, label="Transcript entry")
        if limit > 0:
            entry_id = validate_entry_id(record.get("id"))
            if entry_id == "latest":
                raise BackendError("Invalid entry id")
            summary = self._build_summary(record, entry_id)
        else:
            entry_id = "latest"
            summary = {}

        with self._history_lock():
            if id_factory is not None:
                # Stamp the id while holding the lock. A save that waited for the
                # lock must not look older than a clear confirmed during the wait.
                record["id"] = id_factory()
                entry_payload = self._serialize_entry(record, label="Transcript entry")
                if limit > 0:
                    entry_id = validate_entry_id(record["id"])
                    summary = self._build_summary(record, entry_id)
            if limit <= 0:
                try:
                    self._save_latest_unlocked(record)
                except OSError as exc:
                    raise BackendError("Failed to save latest transcript") from exc
                return "latest"

            try:
                _ensure_private_dir(self.data_dir)
            except OSError as exc:
                raise BackendError("Failed to prepare history storage directory") from exc
            self._validate_entries_dir(allow_missing=True)
            try:
                _ensure_private_dir(self.entries_dir)
            except OSError as exc:
                raise BackendError("Failed to prepare history storage directory") from exc
            self._validate_entries_dir(allow_missing=False)

            # Read existing index first so an unreadable index fails before
            # mutating any files. An already-oversized index from before is
            # recovered by backing it up without reading it into memory.
            corrupt_raw: bytes | None = None
            oversized_index = False
            try:
                existing_index, corrupt_raw = self._load_index_state()
            except StoredFileTooLargeError:
                existing_index = []
                oversized_index = True

            # Deduplicate before eviction so duplicate IDs can never cause a
            # still-referenced entry file to be unlinked.
            deduped: list[dict[str, Any]] = []
            seen_ids: set[str] = {entry_id}
            for item in existing_index:
                item_id = item.get("id")
                if (
                    not isinstance(item_id, str)
                    or item_id == "latest"
                    or not ENTRY_ID_RE.match(item_id)
                    or item_id in seen_ids
                ):
                    continue
                seen_ids.add(item_id)
                deduped.append(item)

            candidate = [summary, *deduped]
            evicted = candidate[limit:]
            index = candidate[:limit]

            # Validate that at least the new entry fits the index byte limit,
            # and evict oldest entries if a near-limit index plus one entry
            # exceeds MAX_STORED_INDEX_BYTES.
            self._serialize_index([index[0]])
            total_bytes = 2
            keep_count = 0
            for idx, item in enumerate(index):
                item_size = len(
                    json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                )
                added = item_size if idx == 0 else item_size + 1
                if total_bytes + added > MAX_STORED_INDEX_BYTES:
                    break
                total_bytes += added
                keep_count = idx + 1
            if keep_count < len(index):
                evicted.extend(index[keep_count:])
                index = index[:keep_count]
            self._serialize_index(index)

            entry_path = self._entry_path(entry_id)
            try:
                entry_path.lstat()
                existed_on_disk = True
            except FileNotFoundError:
                existed_on_disk = False
            except OSError as exc:
                raise BackendError("Failed to inspect transcript entry") from exc

            if corrupt_raw is not None:
                self._backup_corrupt_index(corrupt_raw)

            oversized_backup_path: Path | None = None
            oversized_backup_moved = False
            if oversized_index:
                oversized_backup_path, oversized_backup_moved = self._backup_oversized_index()

            try:
                _atomic_write_bytes(entry_path, entry_payload, mode=0o600)
            except OSError as exc:
                self._rollback_oversized_backup(oversized_backup_path, oversized_backup_moved)
                raise BackendError("Failed to write transcript entry") from exc

            try:
                self._save_index(index)
            except (OSError, BackendError) as exc:
                if not existed_on_disk:
                    try:
                        entry_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                self._rollback_oversized_backup(oversized_backup_path, oversized_backup_moved)
                if isinstance(exc, BackendError):
                    raise
                raise BackendError("Failed to update history index") from exc

            # Once index.json is committed, always remove evicted entry files
            # before updating latest.json so a latest-write error (e.g. ENOSPC
            # on runtime_dir) cannot leak evicted files beyond the limit.
            kept_ids = {item["id"] for item in index}
            unlinked_ids: set[str] = set()
            for old in evicted:
                old_id = old.get("id")
                if (
                    isinstance(old_id, str)
                    and old_id != "latest"
                    and ENTRY_ID_RE.match(old_id)
                    and old_id not in kept_ids
                    and old_id not in unlinked_ids
                ):
                    unlinked_ids.add(old_id)
                    try:
                        self._entry_path(old_id).unlink(missing_ok=True)
                    except OSError:
                        pass

            try:
                self._save_latest_unlocked(record)
            except OSError as exc:
                raise BackendError("Failed to save latest transcript") from exc

            return entry_id

    def list_history(self, limit: int) -> list[dict[str, str]]:
        if limit <= 0:
            return []
        with self._history_lock(shared=True):
            items = self._load_index()[:limit]
        out: list[dict[str, str]] = []
        for item in items:
            entry = {
                "id": str(item.get("id", "")),
                "title": sanitize_single_line(item.get("title"), "", max_length=MAX_TITLE_LENGTH),
                "channel": sanitize_single_line(item.get("channel"), "", max_length=MAX_CHANNEL_LENGTH),
                "language": sanitize_single_line(item.get("language"), "", max_length=MAX_LANGUAGE_LENGTH),
                "date": sanitize_single_line(item.get("date"), "", max_length=MAX_DATE_LENGTH),
            }
            video_id = resolve_history_video_id(item)
            if video_id:
                entry["video_id"] = video_id
            out.append(entry)
        return out

    def load_entry(self, entry_id: str, expected_id: str | None = None) -> dict[str, Any]:
        with self._history_lock(shared=True):
            if entry_id != "latest":
                if expected_id is not None and expected_id != entry_id:
                    raise LatestChangedError(LATEST_CHANGED_ERROR)
                self._validate_entries_dir(allow_missing=True)
            path = self._entry_path(entry_id)
            raw_bytes = _read_bounded_file_bytes(
                path,
                MAX_STORED_ENTRY_BYTES,
                "Transcript entry",
                allow_missing=False,
            )
            assert raw_bytes is not None
            try:
                data = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise BackendError("Failed to read stored transcript") from exc
            if not isinstance(data, dict) or not isinstance(data.get("markdown"), str):
                raise BackendError("Stored transcript is corrupted")
            if expected_id is not None and data.get("id") != expected_id:
                raise LatestChangedError(LATEST_CHANGED_ERROR)
        return data

    @staticmethod
    def _is_owned_entry_file(path: Path) -> bool:
        try:
            st = path.lstat()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise BackendError("Failed to inspect history entry") from exc
        if not stat.S_ISREG(st.st_mode):
            return False
        return (
            path.suffix == ".json"
            and path.stem != "latest"
            and bool(ENTRY_ID_RE.match(path.stem))
        )

    @staticmethod
    def _unlink_file(path: Path, label: str) -> bool:
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise BackendError(f"Failed to remove {label}") from exc

    def _latest_matches_id(self, entry_id: str) -> bool:
        try:
            raw_bytes = _read_bounded_file_bytes(
                self.latest_path,
                MAX_STORED_ENTRY_BYTES,
                "Latest transcript",
                allow_missing=True,
            )
        except BackendError:
            return False
        if raw_bytes is None:
            return False
        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False
        return isinstance(data, dict) and data.get("id") == entry_id

    def delete_entry(self, entry_id: str, expected_id: str | None = None) -> bool:
        with self._history_lock():
            if entry_id == "latest":
                try:
                    st = self.latest_path.lstat()
                except FileNotFoundError as exc:
                    raise BackendError("Transcript entry not found") from exc
                except OSError as exc:
                    raise BackendError("Failed to access latest transcript") from exc
                if not stat.S_ISREG(st.st_mode):
                    raise BackendError("Transcript entry not found")
                if expected_id is not None:
                    raw_bytes = _read_bounded_file_bytes(
                        self.latest_path,
                        MAX_STORED_ENTRY_BYTES,
                        "Transcript entry",
                        allow_missing=False,
                    )
                    assert raw_bytes is not None
                    try:
                        data = json.loads(raw_bytes.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise BackendError("Stored transcript is corrupted") from exc
                    if not isinstance(data, dict):
                        raise BackendError("Stored transcript is corrupted")
                    if data.get("id") != expected_id:
                        raise LatestChangedError(LATEST_CHANGED_ERROR)
                self._unlink_file(self.latest_path, "latest transcript")
                return True

            if expected_id is not None and expected_id != entry_id:
                raise LatestChangedError(LATEST_CHANGED_ERROR)

            self._validate_entries_dir(allow_missing=True)
            index, corrupt_raw = self._load_index_state()
            new_index = [item for item in index if item.get("id") != entry_id]
            entry_path = self._entry_path(entry_id)
            try:
                entry_path.lstat()
                entry_exists_on_disk = True
            except FileNotFoundError:
                entry_exists_on_disk = False
            except OSError as exc:
                raise BackendError("Failed to inspect transcript entry") from exc

            existed = len(new_index) != len(index) or entry_exists_on_disk
            if not existed:
                raise BackendError("Transcript entry not found")

            if corrupt_raw is not None:
                self._backup_corrupt_index(corrupt_raw)

            # Update index.json BEFORE unlinking entry_path so a failed index
            # write never leaves index.json pointing at a deleted entry file.
            if os.path.lexists(self.index_path) or new_index:
                try:
                    self._save_index(new_index)
                except OSError as exc:
                    raise BackendError("Failed to update history index") from exc

            if entry_exists_on_disk:
                self._unlink_file(entry_path, "transcript entry")

            latest_removed = False
            if self._latest_matches_id(entry_id):
                self._unlink_file(self.latest_path, "latest transcript")
                latest_removed = True
            return latest_removed

    def _rebuild_index_from_files_unlocked(self, entry_files: list[Path]) -> list[dict[str, Any]]:
        sorted_files = sorted(
            entry_files,
            key=lambda p: (_parse_entry_id_timestamp_ms(p.stem) or 0, p.stem),
            reverse=True,
        )
        rebuilt: list[dict[str, Any]] = []
        total_bytes = 2
        for entry_file in sorted_files:
            try:
                raw_bytes = _read_bounded_file_bytes(
                    entry_file,
                    MAX_STORED_ENTRY_BYTES,
                    "Transcript entry",
                    allow_missing=True,
                )
            except BackendError:
                continue
            if raw_bytes is None:
                continue
            try:
                data = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict) or not isinstance(data.get("markdown"), str):
                continue
            summary = self._build_summary(data, entry_file.stem)
            item_size = len(
                json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            added = item_size if not rebuilt else item_size + 1
            if total_bytes + added > MAX_STORED_INDEX_BYTES:
                break
            total_bytes += added
            rebuilt.append(summary)
        return rebuilt

    def clear_history(self, cutoff_ms: int | None = None) -> None:
        with self._history_lock():
            owned_children: list[Path] = []
            dir_st = self._validate_entries_dir(allow_missing=True)
            if dir_st is not None:
                try:
                    children = list(self.entries_dir.iterdir())
                except OSError as exc:
                    raise BackendError("Failed to list history directory") from exc
                owned_children = [child for child in children if self._is_owned_entry_file(child)]

            if cutoff_ms is None:
                # Clear index.json BEFORE unlinking entry files so a failed index
                # write cannot leave index.json referencing deleted files.
                if os.path.lexists(self.index_path):
                    try:
                        self._save_index([])
                    except OSError as exc:
                        raise BackendError("Failed to clear history index") from exc

                for child in owned_children:
                    self._unlink_file(child, "transcript entry")

                try:
                    st = self.latest_path.lstat()
                except FileNotFoundError:
                    st = None
                except OSError as exc:
                    raise BackendError("Failed to access latest transcript") from exc
                if st is not None and stat.S_ISREG(st.st_mode):
                    self._unlink_file(self.latest_path, "latest transcript")
                return

            children_to_remove = [
                child for child in owned_children if _is_entry_older_or_equal(child.stem, cutoff_ms)
            ]
            children_to_keep = [
                child for child in owned_children if not _is_entry_older_or_equal(child.stem, cutoff_ms)
            ]

            index_exists = os.path.lexists(self.index_path)
            corrupt_raw: bytes | None = None
            oversized_index = False
            kept_index: list[dict[str, Any]] = []
            if index_exists:
                try:
                    existing_index, corrupt_raw = self._load_index_state()
                except StoredFileTooLargeError:
                    existing_index = []
                    oversized_index = True

                if corrupt_raw is not None or oversized_index:
                    kept_index = self._rebuild_index_from_files_unlocked(children_to_keep)
                else:
                    kept_index = [
                        item
                        for item in existing_index
                        if not _is_entry_older_or_equal(item.get("id"), cutoff_ms)
                    ]

                if corrupt_raw is not None:
                    self._backup_corrupt_index(corrupt_raw)

                oversized_backup_path: Path | None = None
                oversized_backup_moved = False
                if oversized_index:
                    oversized_backup_path, oversized_backup_moved = self._backup_oversized_index()

                # Update index.json BEFORE unlinking entry files so a failed index
                # write cannot leave index.json referencing deleted files.
                try:
                    self._save_index(kept_index)
                except (OSError, BackendError) as exc:
                    self._rollback_oversized_backup(oversized_backup_path, oversized_backup_moved)
                    if isinstance(exc, BackendError):
                        raise
                    raise BackendError("Failed to clear history index") from exc

            for child in children_to_remove:
                self._unlink_file(child, "transcript entry")

            try:
                st = self.latest_path.lstat()
            except FileNotFoundError:
                st = None
            except OSError as exc:
                raise BackendError("Failed to access latest transcript") from exc
            if st is not None and stat.S_ISREG(st.st_mode):
                try:
                    raw_latest = _read_bounded_file_bytes(
                        self.latest_path,
                        MAX_STORED_ENTRY_BYTES,
                        "Latest transcript",
                        allow_missing=True,
                    )
                except StoredFileTooLargeError:
                    # Current writes are size-checked, so this is a pre-1.0.1 file.
                    self._unlink_file(self.latest_path, "latest transcript")
                    raw_latest = None
                if raw_latest is not None:
                    try:
                        latest_data = json.loads(raw_latest.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        latest_id = None
                    else:
                        latest_id = latest_data.get("id") if isinstance(latest_data, dict) else None
                    if _is_entry_older_or_equal(latest_id, cutoff_ms):
                        self._unlink_file(self.latest_path, "latest transcript")


# ---------------------------------------------------------------------------
# Subtitle track analysis & selection
# ---------------------------------------------------------------------------


def get_original_language(info: dict[str, Any]) -> str | None:
    """Return video's original language code if known, else None."""
    lang = info.get("language")
    if isinstance(lang, str) and lang.strip():
        return lang.strip()

    auto_caps = info.get("automatic_captions")
    if isinstance(auto_caps, dict):
        for key in auto_caps:
            if isinstance(key, str) and key.endswith("-orig"):
                base = key[: -len("-orig")].strip()
                if base:
                    return base
    return None


def _base_lang(lang: str) -> str:
    return lang.split("-")[0].lower()


def _format_is_translation(formats: list[dict[str, Any]]) -> bool:
    for fmt in formats:
        url = fmt.get("url")
        if isinstance(url, str):
            try:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                if "tlang" in qs:
                    return True
            except ValueError:
                pass
    return False


def _pick_format(formats: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not isinstance(formats, list):
        return None
    for preferred_ext in ("json3", "vtt"):
        for fmt in formats:
            if isinstance(fmt, dict) and fmt.get("ext") == preferred_ext and isinstance(fmt.get("url"), str):
                return fmt
    return None


def _lang_matches_original(lang_code: str, original_language: str | None) -> bool:
    if not original_language:
        return False
    lang_lower = lang_code.lower()
    orig_lower = original_language.lower()
    if lang_lower == orig_lower:
        return True
    if "-" not in orig_lower:
        return _base_lang(lang_lower) == orig_lower
    return lang_lower == _base_lang(orig_lower)


def extract_tracks(info: dict[str, Any]) -> list[dict[str, Any]]:
    """Build normalized list of available subtitle tracks from yt-dlp info JSON."""
    original_language = get_original_language(info)
    tracks: list[dict[str, Any]] = []

    subtitles = info.get("subtitles")
    if isinstance(subtitles, dict):
        for raw_key, formats in subtitles.items():
            if not isinstance(raw_key, str) or not isinstance(formats, list):
                continue
            fmt = _pick_format(formats)
            if not fmt:
                continue
            lang = sanitize_single_line(raw_key, "", max_length=MAX_LANGUAGE_LENGTH)
            name = sanitize_single_line(fmt.get("name"), "", max_length=MAX_TRACK_NAME_LENGTH)
            is_orig = bool(original_language and _lang_matches_original(lang, original_language))
            tracks.append(
                {
                    "id": f"manual:{raw_key}",
                    "raw_key": raw_key,
                    "lang": lang,
                    "kind": "manual",
                    "is_original": is_orig,
                    "name": name,
                    "ext": fmt["ext"],
                    "url": fmt["url"],
                    "label": _format_track_label(lang, name, "manual", is_orig),
                }
            )

    auto_caps = info.get("automatic_captions")
    if isinstance(auto_caps, dict):
        orig_bases = {
            key[: -len("-orig")].lower()
            for key in auto_caps
            if isinstance(key, str) and key.endswith("-orig")
        }
        for raw_key, formats in auto_caps.items():
            if not isinstance(raw_key, str) or not isinstance(formats, list):
                continue
            fmt = _pick_format(formats)
            if not fmt:
                continue

            is_orig_key = raw_key.endswith("-orig")
            raw_lang = raw_key[: -len("-orig")] if is_orig_key else raw_key
            lang = sanitize_single_line(raw_lang, "", max_length=MAX_LANGUAGE_LENGTH)
            has_tlang = _format_is_translation(formats)

            if has_tlang:
                kind = "translation"
                is_orig = False
            elif is_orig_key:
                kind = "auto"
                is_orig = True
            elif original_language:
                if _lang_matches_original(lang, original_language):
                    # Skip duplicate non-orig auto key when -orig exists for exact same lang
                    if lang.lower() in orig_bases:
                        continue
                    kind = "auto"
                    is_orig = True
                else:
                    kind = "translation"
                    is_orig = False
            else:
                # Unknown original language: never mark as certain original
                kind = "auto"
                is_orig = False

            name = sanitize_single_line(fmt.get("name"), "", max_length=MAX_TRACK_NAME_LENGTH)
            tracks.append(
                {
                    "id": f"{kind}:{raw_key}",
                    "raw_key": raw_key,
                    "lang": lang,
                    "kind": kind,
                    "is_original": is_orig,
                    "name": name,
                    "ext": fmt["ext"],
                    "url": fmt["url"],
                    "label": _format_track_label(lang, name, kind, is_orig),
                }
            )

    return sort_tracks(tracks)


def _format_track_label(lang: str, name: str, kind: str, is_original: bool) -> str:
    if kind == "manual":
        kind_text = "Manual (original)" if is_original else "Manual"
    elif kind == "auto":
        kind_text = "Auto (original)" if is_original else "Auto"
    else:
        kind_text = "YouTube translation"

    if name and name.lower() != lang.lower():
        return f"{lang} · {name} — {kind_text}"
    return f"{lang} — {kind_text}"


def sort_tracks(tracks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def sort_key(track: dict[str, Any]) -> tuple[int, int, str]:
        kind = track["kind"]
        is_orig = track["is_original"]
        if kind == "manual" and is_orig:
            group = 0
        elif kind == "auto" and is_orig:
            group = 1
        elif kind == "manual":
            group = 2
        elif kind == "auto":
            group = 3
        else:
            group = 4
        orig_suffix_rank = 0 if track["raw_key"].endswith("-orig") else 1
        return (group, orig_suffix_rank, track["lang"].lower())

    return sorted(tracks, key=sort_key)


def _match_track_for_language(
    tracks: list[dict[str, Any]],
    target_lang: str,
    kind: str,
    original_language: str | None = None,
) -> dict[str, Any] | None:
    """Match a track of a specific kind for target_lang, distinguishing regional variants."""
    candidates = [t for t in tracks if t["kind"] == kind]
    if not candidates:
        return None

    target_lower = target_lang.lower()
    target_base = _base_lang(target_lang)
    has_region = "-" in target_lang

    # 1. Exact case-insensitive match (prefer -orig key if multiple)
    exact = [t for t in candidates if t["lang"].lower() == target_lower]
    if exact:
        exact.sort(key=lambda t: (0 if t["raw_key"].endswith("-orig") else 1, t["raw_key"]))
        return exact[0]

    # 2. If target has region (e.g. en-US), check base language (en) next
    if has_region:
        base_exact = [t for t in candidates if t["lang"].lower() == target_base]
        if base_exact:
            base_exact.sort(key=lambda t: (0 if t["raw_key"].endswith("-orig") else 1, t["raw_key"]))
            return base_exact[0]

    # 3. Other regional variants of the same base language
    variants = [t for t in candidates if _base_lang(t["lang"]) == target_base]
    if variants:
        orig_lower = original_language.lower() if original_language else ""
        variants.sort(
            key=lambda t: (
                0 if (orig_lower and t["lang"].lower() == orig_lower) else 1,
                0 if t["raw_key"].endswith("-orig") else 1,
                t["lang"].lower(),
            )
        )
        return variants[0]

    return None


def select_track(
    info: dict[str, Any],
    tracks: list[dict[str, Any]],
    languages: list[str],
    allow_translations: bool,
    explicit_track_id: str | None = None,
) -> dict[str, Any]:
    if not tracks:
        raise BackendError("No subtitles available for this video")

    if explicit_track_id:
        for track in tracks:
            if track["id"] == explicit_track_id:
                return track
        raise BackendError(f"Requested subtitle track not found: {explicit_track_id}")

    original_language = get_original_language(info)
    resolved_languages: list[str] = []
    seen: set[str] = set()
    for token in languages:
        if token.lower() == "original":
            if not original_language:
                continue
            lang = original_language
        else:
            lang = token
        if lang.lower() not in seen:
            seen.add(lang.lower())
            resolved_languages.append(lang)

    # Pass 1: manual then auto for each requested language
    for lang in resolved_languages:
        for kind in ("manual", "auto"):
            match = _match_track_for_language(tracks, lang, kind, original_language)
            if match:
                return match

    # Pass 2: YouTube translations as last resort if enabled
    if allow_translations:
        for lang in resolved_languages:
            match = _match_track_for_language(tracks, lang, "translation", original_language)
            if match:
                return match

    raise BackendError("No matching subtitles available")


# ---------------------------------------------------------------------------
# Subtitle parsing and Markdown formatting
# ---------------------------------------------------------------------------


def parse_json3_segments(raw_bytes: bytes) -> list[dict[str, Any]]:
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackendError("Failed to parse subtitle JSON") from exc

    if not isinstance(data, dict):
        raise BackendError("Unexpected subtitle JSON structure")

    segments: list[dict[str, Any]] = []
    for event in data.get("events") or []:
        if not isinstance(event, dict):
            continue
        segs = event.get("segs")
        if not isinstance(segs, list):
            continue
        pieces = [
            seg["utf8"]
            for seg in segs
            if isinstance(seg, dict) and isinstance(seg.get("utf8"), str)
        ]
        text = re.sub(r"\s+", " ", "".join(pieces)).strip()
        if not text:
            continue
        start_ms = event.get("tStartMs", 0)
        duration_ms = event.get("dDurationMs", 0)
        segments.append(
            {
                "start_ms": int(start_ms) if isinstance(start_ms, (int, float)) else 0,
                "duration_ms": int(duration_ms) if isinstance(duration_ms, (int, float)) else 0,
                "text": text,
            }
        )
    return segments


def _vtt_ts_to_ms(hours: str | None, minutes: str, seconds: str, millis: str) -> int:
    h = int(hours) if hours else 0
    return ((h * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + int(millis)


def parse_vtt_segments(raw_bytes: bytes) -> list[dict[str, Any]]:
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    segments: list[dict[str, Any]] = []
    last_text = ""
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        match = VTT_TIMING_RE.match(line)
        if not match:
            i += 1
            continue
        start_ms = _vtt_ts_to_ms(
            match.group("sh"), match.group("sm"), match.group("ss"), match.group("sms")
        )
        end_ms = _vtt_ts_to_ms(
            match.group("eh"), match.group("em"), match.group("es"), match.group("ems")
        )
        i += 1
        cue_lines: list[str] = []
        while i < len(lines) and lines[i].strip() != "":
            cleaned = VTT_TAG_RE.sub("", lines[i])
            cleaned = html.unescape(cleaned)
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if cleaned:
                cue_lines.append(cleaned)
            i += 1
        cue_text = re.sub(r"\s+", " ", " ".join(cue_lines)).strip()
        if cue_text and cue_text != last_text:
            segments.append(
                {
                    "start_ms": start_ms,
                    "duration_ms": max(0, end_ms - start_ms),
                    "text": cue_text,
                }
            )
            last_text = cue_text
    return segments


def parse_subtitle_segments(raw_bytes: bytes, ext: str) -> list[dict[str, Any]]:
    if ext == "json3":
        return parse_json3_segments(raw_bytes)
    if ext == "vtt":
        return parse_vtt_segments(raw_bytes)
    raise BackendError(f"Unsupported subtitle format: {ext}")


def format_duration(duration_seconds: Any) -> str:
    if not isinstance(duration_seconds, (int, float)) or isinstance(duration_seconds, bool):
        return "Unknown"
    total = int(duration_seconds)
    if total < 0:
        return "Unknown"
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def format_captions_type(track: dict[str, Any]) -> str:
    kind = track["kind"]
    is_orig = bool(track.get("is_original"))
    if kind == "manual":
        return "Manual (original)" if is_orig else "Manual"
    if kind == "auto":
        return "Automatic (original)" if is_orig else "Automatic"
    return "YouTube translation"


def build_markdown(
    title: str,
    channel: str,
    source_url: str,
    language: str,
    duration: str,
    captions: str,
    segments: list[dict[str, Any]],
) -> str:
    safe_title = sanitize_single_line(title, "Untitled", max_length=MAX_TITLE_LENGTH)
    safe_channel = sanitize_single_line(channel, "Unknown", max_length=MAX_CHANNEL_LENGTH)
    safe_source = sanitize_single_line(source_url, "", max_length=MAX_URL_LENGTH)
    safe_language = sanitize_single_line(language, "Unknown", max_length=MAX_LANGUAGE_LENGTH)
    safe_duration = sanitize_single_line(duration, "Unknown", max_length=MAX_DURATION_LENGTH)
    safe_captions = sanitize_single_line(captions, "Unknown", max_length=MAX_CAPTIONS_LENGTH)
    body = re.sub(r"\s+", " ", " ".join(seg["text"] for seg in segments)).strip()
    if not body:
        raise BackendError("Transcript is empty")

    return (
        f"# {safe_title}\n\n"
        f"- Channel: {safe_channel}\n"
        f"- Source: {safe_source}\n"
        f"- Language: {safe_language}\n"
        f"- Duration: {safe_duration}\n"
        f"- Captions: {safe_captions}\n\n"
        f"## Transcript\n\n"
        f"{body}\n"
    )


# ---------------------------------------------------------------------------
# yt-dlp CLI client & subtitle downloader
# ---------------------------------------------------------------------------


def format_ytdlp_error(stderr_text: str) -> str:
    text = stderr_text.strip()
    if "Sign in to confirm" in text or "confirm you’re not a bot" in text or "confirm you're not a bot" in text:
        return "YouTube requires sign-in (place optional cookies.txt in config or data directory)"
    if "Private video" in text:
        return "Video is private"
    if "Video unavailable" in text:
        return "Video is unavailable"
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if line.startswith("ERROR:"):
            return line.removeprefix("ERROR:").strip() or "yt-dlp failed"
    return lines[0] if lines else "yt-dlp failed"


def _is_allowed_subtitle_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host in SUBTITLE_ALLOWED_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in SUBTITLE_ALLOWED_HOST_SUFFIXES)


class _NoDrainRedirectFP:
    """Wrapper preventing HTTPRedirectHandler from draining unbounded redirect bodies."""

    def __init__(self, fp: Any) -> None:
        self._fp = fp

    def read(self, *args: Any, **kwargs: Any) -> bytes:
        return b""

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fp, name)


class _SubtitleRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_allowed_subtitle_url(newurl):
            raise BackendError("Unexpected subtitle redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)

    def http_error_302(self, req, fp, code, msg, headers):
        # Inherited HTTPRedirectHandler calls fp.read() with no size limit before
        # following a redirect. Close intermediate responses without draining.
        wrapped = _NoDrainRedirectFP(fp) if fp is not None else None
        try:
            return super().http_error_302(req, wrapped, code, msg, headers)
        except BackendError:
            if fp is not None:
                try:
                    fp.close()
                except OSError:
                    pass
            raise

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _encode_ytdlp_sub_lang(raw_key: Any) -> str:
    """Validate and regex-escape a subtitle key so yt-dlp fetches only one language."""
    if not isinstance(raw_key, str) or not SUB_LANG_RAW_KEY_RE.fullmatch(raw_key):
        raise BackendError("Invalid subtitle language key")
    if raw_key.lower() == "all":
        raise BackendError("Invalid subtitle language key")
    return re.escape(raw_key)


class YtDlpClient:
    def __init__(
        self,
        storage: Storage,
        timeout: int = YTDLP_TIMEOUT_SECONDS,
        http_timeout: int = SUBTITLE_HTTP_TIMEOUT_SECONDS,
    ) -> None:
        self.storage = storage
        self.timeout = timeout
        self.http_timeout = http_timeout

    def _base_cmd(self, cookies_path: Path | None = None) -> list[str]:
        cmd = [
            "yt-dlp",
            "--ignore-config",
            "--no-cache-dir",
            "--skip-download",
            "--no-playlist",
            "--no-warnings",
            "--quiet",
            "--no-cookies-from-browser",
        ]
        if cookies_path is not None:
            cmd.extend(["--cookies", str(cookies_path)])
        return cmd

    @contextlib.contextmanager
    def _prepared_base_cmd(self) -> Iterator[list[str]]:
        with self.storage.prepared_cookies_file() as cookies_path:
            yield self._base_cmd(cookies_path)

    def fetch_info(self, video_id: str) -> dict[str, Any]:
        url = canonical_youtube_url(video_id)
        with self._prepared_base_cmd() as base_cmd:
            cmd = [*base_cmd, "--dump-single-json", "--", url]
            try:
                proc = _run_bounded_process(
                    cmd,
                    timeout=self.timeout,
                    max_stdout_bytes=MAX_YTDLP_JSON_BYTES,
                    max_stderr_bytes=MAX_YTDLP_STDERR_BYTES,
                )
            except FileNotFoundError as exc:
                raise BackendError("yt-dlp is not installed") from exc
            except _ProcessTimeoutError as exc:
                raise BackendError("yt-dlp timed out") from exc
            except _ProcessOutputLimitError as exc:
                if exc.stream == "stdout":
                    raise BackendError("Video metadata response is too large") from exc
                raise BackendError("yt-dlp error output is too large") from exc

        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace")
            raise BackendError(format_ytdlp_error(stderr))

        try:
            info = json.loads(proc.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BackendError("Failed to parse yt-dlp metadata") from exc

        if not isinstance(info, dict):
            raise BackendError("Unexpected yt-dlp metadata format")
        return info

    def download_subtitle(self, video_id: str, track: dict[str, Any]) -> tuple[bytes, str]:
        """Download subtitle content via HTTPS URL, with yt-dlp CLI fallback."""
        sub_url = track.get("url", "")
        ext = track.get("ext", "json3")

        if isinstance(sub_url, str) and _is_allowed_subtitle_url(sub_url):
            try:
                req = urllib.request.Request(
                    sub_url,
                    headers={"User-Agent": "Mozilla/5.0"},
                )
                opener = urllib.request.build_opener(_SubtitleRedirectHandler())
                with opener.open(req, timeout=self.http_timeout) as resp:
                    data = resp.read(MAX_SUBTITLE_BYTES + 1)
                if len(data) > MAX_SUBTITLE_BYTES:
                    raise BackendError("Subtitle data is too large")
                if data:
                    return data, ext
            except BackendError:
                raise
            except urllib.error.HTTPError as exc:
                try:
                    exc.close()
                except OSError:
                    pass
            except (urllib.error.URLError, TimeoutError, OSError):
                # Fall back to yt-dlp CLI download below
                pass

        return self._download_subtitle_via_cli(video_id, track)

    def _download_subtitle_via_cli(self, video_id: str, track: dict[str, Any]) -> tuple[bytes, str]:
        url = canonical_youtube_url(video_id)
        sub_lang_pattern = _encode_ytdlp_sub_lang(track.get("raw_key"))
        kind = track["kind"]
        max_sub_bytes = MAX_SUBTITLE_BYTES
        with (
            tempfile.TemporaryDirectory(prefix="omarchy-sub-") as tmpdir,
            self._prepared_base_cmd() as base_cmd,
        ):
            os.chmod(tmpdir, 0o700)
            tmp_path = Path(tmpdir)
            out_template = os.path.join(tmpdir, "sub")
            cmd = [*base_cmd]
            if kind == "manual":
                cmd.append("--write-subs")
            else:
                cmd.append("--write-auto-subs")
            cmd.extend(
                [
                    "--sub-langs",
                    sub_lang_pattern,
                    "--sub-format",
                    "json3/vtt",
                    "-o",
                    out_template,
                    "--",
                    url,
                ]
            )
            # Disk enforcement:
            # - Hard per-file cap: RLIMIT_FSIZE at max_sub_bytes + 1 (lets exact
            #   max_sub_bytes files succeed while stopping oversized writes via
            #   EFBIG/SIGXFSZ and letting the > max_sub_bytes check catch an
            #   ignored EFBIG).
            # - Single-language cap: --sub-langs is validated, rejects "all",
            #   and regex-escapes raw_key so yt-dlp downloads at most one track.
            # - Best-effort aggregate cap: periodic incremental scandir polling
            #   and a final check cap temp workdir bytes and entry count, but
            #   cannot prevent transient files deleted between polls from
            #   briefly exceeding the aggregate cap without OS quotas/cgroups.
            fsize_limit = max_sub_bytes + 1
            try:
                proc = _run_bounded_process(
                    cmd,
                    timeout=self.timeout,
                    max_stdout_bytes=MAX_YTDLP_CLI_STDOUT_BYTES,
                    max_stderr_bytes=MAX_YTDLP_STDERR_BYTES,
                    preexec_fn=lambda: _apply_fsize_limit(fsize_limit),
                    watch_dir=tmp_path,
                    max_dir_bytes=max_sub_bytes,
                    max_dir_files=MAX_SUBTITLE_WORKDIR_FILES,
                )
            except FileNotFoundError as exc:
                raise BackendError("yt-dlp is not installed") from exc
            except _ProcessTimeoutError as exc:
                raise BackendError("Subtitle download timed out") from exc
            except _ProcessDiskLimitError as exc:
                raise BackendError("Subtitle data is too large") from exc
            except _ProcessOutputLimitError as exc:
                if exc.stream == "stderr":
                    raise BackendError("yt-dlp error output is too large") from exc
                raise BackendError("Subtitle download output is too large") from exc

            if proc.returncode != 0:
                stderr = proc.stderr.decode("utf-8", errors="replace")
                if _is_fsize_error(proc.returncode, stderr):
                    raise BackendError("Subtitle data is too large")
                raise BackendError(format_ytdlp_error(stderr))

            for preferred_ext in ("json3", "vtt"):
                matches = [
                    p
                    for p in sorted(tmp_path.glob(f"*.{preferred_ext}"))
                    if not p.is_symlink() and p.is_file()
                ]
                if matches:
                    with matches[0].open("rb") as handle:
                        data = handle.read(max_sub_bytes + 1)
                    if len(data) > max_sub_bytes:
                        raise BackendError("Subtitle data is too large")
                    return data, preferred_ext

        raise BackendError("Failed to download subtitle file")


# ---------------------------------------------------------------------------
# Hyprland Quick Copy shortcut management
# ---------------------------------------------------------------------------


class ShortcutConflictError(BackendError):
    """Raised when a requested shortcut conflicts with an existing Hyprland bind."""


def bindings_lua_path() -> Path:
    xdg_config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg_config) / "hypr" / "bindings.lua"


def parse_shortcut_chord(raw: Any) -> tuple[str, int, str]:
    """Validate and canonicalize a shortcut chord.

    Returns (canonical_chord, modmask, key). Strictly allowlists modifiers
    (SUPER, CTRL, ALT, SHIFT) and keys (A-Z, 0-9, F1-F12). Requires at least
    one modifier.
    """
    if not isinstance(raw, str):
        raise BackendError("Shortcut must be a string (e.g. SUPER + SHIFT + Y)")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise BackendError("Shortcut contains invalid characters")
    text = raw.strip()
    if not text or len(text) > SHORTCUT_MAX_LENGTH:
        raise BackendError("Shortcut must be like SUPER + SHIFT + Y")
    if any(ch in text for ch in ('"', "'", "\\", ";", "(", ")", "{", "}", ",", "\n", "\r")):
        raise BackendError("Shortcut contains unsupported characters")

    parts = [part.strip() for part in text.split("+")]
    if len(parts) < 2 or any(not part for part in parts):
        raise BackendError("Use at least one modifier and one key (e.g. SUPER + SHIFT + Y)")

    raw_mods = parts[:-1]
    raw_key = parts[-1].upper()

    mods: list[str] = []
    seen: set[str] = set()
    for mod in raw_mods:
        upper = mod.upper()
        if upper not in SHORTCUT_MOD_MASKS:
            raise BackendError(
                f"Unsupported modifier '{mod}'. Allowed: SUPER, CTRL, ALT, SHIFT"
            )
        if upper in seen:
            raise BackendError(f"Duplicate modifier '{upper}' in shortcut")
        seen.add(upper)
        mods.append(upper)

    if not SHORTCUT_KEY_RE.fullmatch(raw_key):
        raise BackendError(
            f"Unsupported key '{parts[-1]}'. Allowed: A-Z, 0-9, F1-F12"
        )

    ordered_mods = [m for m in SHORTCUT_MOD_ORDER if m in seen]
    modmask = 0
    for m in ordered_mods:
        modmask |= SHORTCUT_MOD_MASKS[m]

    canonical = " + ".join([*ordered_mods, raw_key])
    return canonical, modmask, raw_key


def _modmask_to_chord(modmask: int, key: str) -> str:
    parts = [m for m in SHORTCUT_MOD_ORDER if modmask & SHORTCUT_MOD_MASKS[m]]
    parts.append(key.upper())
    return " + ".join(parts)


def _run_hyprctl(args: list[str]) -> str:
    try:
        proc = _run_bounded_process(
            ["hyprctl", *args],
            timeout=HYPRCTL_TIMEOUT_SECONDS,
            max_stdout_bytes=MAX_HYPRCTL_STDOUT_BYTES,
            max_stderr_bytes=MAX_HYPRCTL_STDERR_BYTES,
        )
    except FileNotFoundError as exc:
        raise BackendError("hyprctl is not available") from exc
    except _ProcessTimeoutError as exc:
        raise BackendError("hyprctl command timed out") from exc
    except _ProcessOutputLimitError as exc:
        if exc.stream == "stderr":
            raise BackendError("hyprctl error output is too large") from exc
        raise BackendError("hyprctl output is too large") from exc

    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        detail = stderr or stdout.strip() or f"exit code {proc.returncode}"
        raise BackendError(f"hyprctl {' '.join(args)} failed: {detail}")
    return stdout


def _hyprctl_binds() -> list[dict[str, Any]]:
    raw = _run_hyprctl(["binds", "-j"])
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BackendError("Failed to parse hyprctl binds -j output") from exc
    if not isinstance(data, list):
        raise BackendError("Unexpected hyprctl binds -j output")
    return [item for item in data if isinstance(item, dict)]


def _hyprctl_configerrors() -> list[str]:
    raw = _run_hyprctl(["configerrors", "-j"])
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BackendError("Failed to parse hyprctl configerrors -j output") from exc
    if not isinstance(data, list):
        raise BackendError("Unexpected hyprctl configerrors -j output")
    # Clean Hyprland configurations return [""]; ignore empty/whitespace entries.
    return [
        entry.strip()
        for entry in data
        if isinstance(entry, str) and entry.strip() != ""
    ]


def _is_self_quick_copy_bind(bind: dict[str, Any]) -> bool:
    desc = str(bind.get("description") or "").strip()
    arg = str(bind.get("arg") or "").strip()
    if desc == QUICK_COPY_DESCRIPTION:
        return True
    if arg == QUICK_COPY_COMMAND:
        return True
    return False


def _describe_bind(bind: dict[str, Any]) -> str:
    desc = sanitize_single_line(bind.get("description"), "")
    if desc:
        return desc
    dispatcher = sanitize_single_line(bind.get("dispatcher"), "")
    arg = sanitize_single_line(bind.get("arg"), "")
    if dispatcher and arg:
        return f"{dispatcher} {arg}"
    return dispatcher or arg or "another binding"


def _find_bind_conflict(
    binds: list[dict[str, Any]],
    modmask: int,
    key: str,
) -> dict[str, Any] | None:
    target_key = key.upper()
    for bind in binds:
        if _is_self_quick_copy_bind(bind):
            continue
        keycode = bind.get("keycode", 0)
        if not isinstance(keycode, int) or keycode != 0:
            continue
        bind_mod = bind.get("modmask", 0)
        bind_key = str(bind.get("key") or "").upper()
        if bind_mod == modmask and bind_key == target_key:
            return bind
    return None


def _find_active_quick_copy_bind(binds: list[dict[str, Any]]) -> dict[str, Any] | None:
    for bind in binds:
        desc = str(bind.get("description") or "").strip()
        keycode = bind.get("keycode", 0)
        if desc == QUICK_COPY_DESCRIPTION and isinstance(keycode, int) and keycode == 0:
            return bind
    return None


def _scan_bindings_lua(text: str) -> tuple[list[tuple[int, int, str]], list[int]]:
    """Scan bindings.lua for managed and custom/unsupported Quick Copy lines.

    Returns (exact_matches, custom_line_numbers), where exact_matches holds
    (chord_start, chord_end, raw_chord) character offsets in `text`.
    """
    exact_matches: list[tuple[int, int, str]] = []
    custom_lines: list[int] = []

    offset = 0
    for lineno, line in enumerate(text.splitlines(keepends=True), start=1):
        stripped = line.lstrip(" \t")
        if not stripped.startswith("--"):
            mentions_target = (
                QUICK_COPY_COMMAND in line or QUICK_COPY_DESCRIPTION in line
            )
            match = QUICK_COPY_BIND_RE.match(line)
            if match:
                exact_matches.append(
                    (
                        offset + match.start("chord"),
                        offset + match.end("chord"),
                        match.group("chord"),
                    )
                )
            elif mentions_target:
                custom_lines.append(lineno)
        offset += len(line)

    return exact_matches, custom_lines


def _stat_signature(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _format_bind_line(canonical_chord: str) -> str:
    return f'o.bind("{canonical_chord}", "{QUICK_COPY_DESCRIPTION}", "{QUICK_COPY_COMMAND}")\n'


def get_quick_copy_shortcut(path: Path | None = None) -> dict[str, Any]:
    target = path or bindings_lua_path()
    configured = False
    chord = ""
    custom = False
    warning = ""

    if target.is_file():
        try:
            raw_bytes = target.read_bytes()
            text = raw_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            custom = True
            warning = "Failed to read bindings.lua as UTF-8."
        else:
            exact_matches, custom_lines = _scan_bindings_lua(text)
            if custom_lines:
                custom = True
                warning = (
                    f"Unsupported custom Quick Copy binding on line {custom_lines[0]} "
                    "in bindings.lua. Edit it manually."
                )
            elif len(exact_matches) > 1:
                custom = True
                warning = "Multiple Quick Copy bindings found in bindings.lua. Keep only one."
            elif len(exact_matches) == 1:
                _, _, raw_chord = exact_matches[0]
                try:
                    canonical, _, _ = parse_shortcut_chord(raw_chord)
                    configured = True
                    chord = canonical
                except BackendError:
                    custom = True
                    warning = f"Unsupported Quick Copy chord in bindings.lua: {raw_chord}"

    active = False
    active_chord = ""
    try:
        binds = _hyprctl_binds()
        active_bind = _find_active_quick_copy_bind(binds)
        if active_bind is not None:
            b_mod = active_bind.get("modmask", 0)
            b_key = str(active_bind.get("key") or "")
            if isinstance(b_mod, int) and b_key:
                active = True
                active_chord = _modmask_to_chord(b_mod, b_key)
    except BackendError as exc:
        if not warning:
            warning = str(exc)

    return {
        "ok": True,
        "configured": configured,
        "chord": chord,
        "active": active,
        "activeChord": active_chord,
        "custom": custom,
        "error": warning,
    }


def _restore_file_or_unlink(
    target: Path,
    file_existed: bool,
    original_bytes: bytes,
    original_mode: int,
    expected_new_bytes: bytes,
) -> bool:
    """Restore original file only if it still matches expected_new_bytes."""
    try:
        current = target.read_bytes()
    except OSError:
        return False
    if current != expected_new_bytes:
        return False
    if file_existed:
        _atomic_write_bytes(target, original_bytes, mode=original_mode)
    else:
        target.unlink(missing_ok=True)
    return True


def set_quick_copy_shortcut(raw_chord: Any, path: Path | None = None) -> dict[str, Any]:
    canonical, modmask, key = parse_shortcut_chord(raw_chord)

    binds = _hyprctl_binds()
    conflict = _find_bind_conflict(binds, modmask, key)
    if conflict is not None:
        raise ShortcutConflictError(
            f"Shortcut {canonical} is already bound to: {_describe_bind(conflict)}"
        )

    target = path or bindings_lua_path()
    if not target.parent.is_dir():
        raise BackendError(f"Hyprland config directory not found: {target.parent}")

    if target.is_symlink():
        raise BackendError("bindings.lua is a symbolic link. Edit the linked file manually.")
    file_existed = target.exists()
    original_sig: tuple[int, int, int] | None = None
    original_bytes = b""
    original_mode = 0o644

    if file_existed:
        try:
            st = target.stat()
            if not stat.S_ISREG(st.st_mode):
                raise BackendError("bindings.lua is not a regular file")
            original_sig = (st.st_ino, st.st_size, st.st_mtime_ns)
            original_mode = stat.S_IMODE(st.st_mode)
            original_bytes = target.read_bytes()
        except OSError as exc:
            raise BackendError(f"Failed to read bindings.lua: {exc}") from exc

        try:
            text = original_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BackendError("bindings.lua is not valid UTF-8") from exc
        if text.encode("utf-8") != original_bytes:
            raise BackendError("bindings.lua encoding mismatch")
    else:
        text = ""

    exact_matches, custom_lines = _scan_bindings_lua(text)
    if custom_lines:
        raise BackendError(
            f"Unsupported custom Quick Copy binding on line {custom_lines[0]} "
            "in bindings.lua. Edit it manually."
        )
    if len(exact_matches) > 1:
        raise BackendError(
            "Multiple Quick Copy bindings found in bindings.lua. Remove duplicates before editing."
        )

    if len(exact_matches) == 1:
        start, end, _ = exact_matches[0]
        new_text = text[:start] + canonical + text[end:]
    else:
        separator = ""
        if text and not text.endswith("\n"):
            separator = "\n"
        new_text = text + separator + _format_bind_line(canonical)

    new_bytes = new_text.encode("utf-8")

    # No-op if the file already has this exact bind and it is already active.
    if file_existed and new_bytes == original_bytes:
        active_bind = _find_active_quick_copy_bind(binds)
        if (
            active_bind is not None
            and active_bind.get("modmask") == modmask
            and str(active_bind.get("key") or "").upper() == key
        ):
            return {
                "ok": True,
                "chord": canonical,
                "changed": False,
            }

    # Check for concurrent edit before creating backup or replacing file.
    if file_existed:
        if _stat_signature(target) != original_sig or target.read_bytes() != original_bytes:
            raise BackendError("bindings.lua changed externally; retry saving the shortcut")
        backup_path = target.with_name(target.name + ".omarchy-transcript.bak")
        _atomic_write_bytes(backup_path, original_bytes, mode=original_mode)
    else:
        if target.exists():
            raise BackendError("bindings.lua was created externally; retry saving the shortcut")

    # Write candidate to temp file in same directory, re-check, then atomic replace.
    fd, tmp_name = tempfile.mkstemp(prefix=".bindings-", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, original_mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(new_bytes)
            handle.flush()
            os.fsync(handle.fileno())

        if file_existed:
            if _stat_signature(target) != original_sig or target.read_bytes() != original_bytes:
                raise BackendError("bindings.lua changed externally; retry saving the shortcut")
        elif target.exists():
            raise BackendError("bindings.lua was created externally; retry saving the shortcut")

        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    # Verify reload, configerrors, and active binding; roll back on any failure.
    try:
        _run_hyprctl(["reload"])
        errors = _hyprctl_configerrors()
        if errors:
            raise BackendError(f"Hyprland config errors: {'; '.join(errors)}")
        updated_binds = _hyprctl_binds()
        active_bind = _find_active_quick_copy_bind(updated_binds)
        if active_bind is None:
            raise BackendError("Quick Copy binding did not become active after reload")
        if (
            active_bind.get("modmask") != modmask
            or str(active_bind.get("key") or "").upper() != key
        ):
            raise BackendError("Active Quick Copy binding did not match requested shortcut")
    except Exception as exc:
        rolled_back = _restore_file_or_unlink(
            target, file_existed, original_bytes, original_mode, new_bytes
        )
        if rolled_back:
            try:
                _run_hyprctl(["reload"])
            except Exception:
                pass
            raise BackendError(f"{exc} (changes rolled back)") from exc
        raise BackendError(
            f"{exc} (could not roll back because bindings.lua changed externally)"
        ) from exc

    return {
        "ok": True,
        "chord": canonical,
        "changed": True,
    }


# ---------------------------------------------------------------------------
# Request dispatcher
# ---------------------------------------------------------------------------


def _generate_entry_id(video_id: str) -> str:
    ts = time.time_ns() // 1_000_000
    return f"{ts}_{video_id}_{secrets.token_hex(3)}"


def _current_date_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _perform_fetch_and_store(
    video_id: str,
    languages: list[str],
    allow_translations: bool,
    limit: int,
    explicit_track_id: str | None,
    initial_clipboard: str | None,
    clipboard: Clipboard,
    client: YtDlpClient,
    storage: Storage,
) -> dict[str, Any]:
    info = client.fetch_info(video_id)
    tracks = extract_tracks(info)
    selected = select_track(
        info=info,
        tracks=tracks,
        languages=languages,
        allow_translations=allow_translations,
        explicit_track_id=explicit_track_id,
    )

    raw_bytes, actual_ext = client.download_subtitle(video_id, selected)
    segments = parse_subtitle_segments(raw_bytes, actual_ext)
    if not segments:
        raise BackendError("Transcript is empty")

    title = sanitize_single_line(info.get("title"), "Untitled", max_length=MAX_TITLE_LENGTH)
    channel = sanitize_single_line(
        info.get("channel") or info.get("uploader"), "Unknown", max_length=MAX_CHANNEL_LENGTH
    )
    source_url = canonical_youtube_url(video_id)
    duration = sanitize_single_line(
        format_duration(info.get("duration")), "Unknown", max_length=MAX_DURATION_LENGTH
    )
    captions = sanitize_single_line(
        format_captions_type(selected), "Unknown", max_length=MAX_CAPTIONS_LENGTH
    )
    language = sanitize_single_line(selected["lang"], "Unknown", max_length=MAX_LANGUAGE_LENGTH)
    date_str = _current_date_iso()

    markdown = build_markdown(
        title=title,
        channel=channel,
        source_url=source_url,
        language=language,
        duration=duration,
        captions=captions,
        segments=segments,
    )

    record = {
        "id": _generate_entry_id(video_id),
        "video_id": video_id,
        "url": source_url,
        "title": title,
        "channel": channel,
        "language": language,
        "duration": duration,
        "captions": captions,
        "date": date_str,
        "segments": segments,
        "markdown": markdown,
    }
    saved_id = storage.save_result(
        record, limit=limit, id_factory=lambda: _generate_entry_id(video_id)
    )

    copied = False
    if initial_clipboard is not None:
        try:
            current_clipboard: str | None = clipboard.read_text(allow_empty_error=True)
        except ClipboardTooLargeError:
            current_clipboard = None
        if current_clipboard is not None and current_clipboard == initial_clipboard:
            clipboard.write_text(markdown)
            copied = True

    return {
        "ok": True,
        "copied": copied,
        "id": saved_id,
        "recordId": record["id"],
        "title": title,
        "channel": channel,
        "language": language,
        "date": date_str,
    }


def _read_latest_status(storage: Storage) -> tuple[bool, str, str]:
    try:
        raw = _read_bounded_file_bytes(
            storage.latest_path, MAX_STORED_ENTRY_BYTES, "latest transcript", allow_missing=True
        )
        data = json.loads(raw.decode("utf-8")) if raw is not None else None
    except (BackendError, UnicodeDecodeError, ValueError, RecursionError):
        return False, "", ""
    if not isinstance(data, dict) or not isinstance(data.get("markdown"), str):
        return False, "", ""
    raw_id = data.get("id")
    latest_id = (
        raw_id
        if isinstance(raw_id, str) and raw_id != "latest" and ENTRY_ID_RE.fullmatch(raw_id)
        else ""
    )
    return True, sanitize_single_line(data.get("title"), "", max_length=MAX_TITLE_LENGTH), latest_id


def handle_request(
    request: Any,
    clipboard: Clipboard | None = None,
    storage: Storage | None = None,
    client: YtDlpClient | None = None,
) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise BackendError("Request must be a JSON object")

    action = request.get("action")
    if not isinstance(action, str) or action not in VALID_ACTIONS:
        raise BackendError(f"Unknown action: {action!r}")

    clipboard = clipboard or Clipboard()
    storage = storage or Storage()
    client = client or YtDlpClient(storage=storage)

    if action == "paste":
        text = clipboard.read_text(allow_empty_error=True).strip()
        if len(text) > MAX_URL_LENGTH:
            text = text[:MAX_URL_LENGTH]
        return {"ok": True, "url": text}

    if action == "history":
        limit = validate_limit(request.get("limit"))
        with storage._history_lock(shared=True):
            items = storage.list_history(limit)
            latest_available, latest_title, latest_id = _read_latest_status(storage)
        return {
            "ok": True,
            "items": items,
            "latestAvailable": latest_available,
            "latestTitle": latest_title,
            "latestId": latest_id,
        }

    if action == "copy":
        entry_id = validate_entry_id(request.get("id"))
        expected_id = (
            validate_expected_id(request["expectedId"])
            if "expectedId" in request
            else None
        )
        entry = storage.load_entry(entry_id, expected_id=expected_id)
        clipboard.write_text(entry["markdown"])
        return {"ok": True, "copied": True}

    if action == "delete":
        entry_id = validate_entry_id(request.get("id"))
        expected_id = (
            validate_expected_id(request["expectedId"])
            if "expectedId" in request
            else None
        )
        latest_removed = storage.delete_entry(entry_id, expected_id=expected_id)
        return {"ok": True, "latestRemoved": latest_removed}

    if action == "clear":
        cutoff_ms = (
            validate_cutoff_ms(request["cutoff"])
            if "cutoff" in request
            else None
        )
        storage.clear_history(cutoff_ms=cutoff_ms)
        return {"ok": True}

    if action == "export":
        entry_id = validate_entry_id(request.get("id"))
        expected_id = (
            validate_expected_id(request["expectedId"])
            if "expectedId" in request
            else None
        )
        target_path = validate_export_path(request.get("path"))
        overwrite = validate_bool(request.get("overwrite"), "overwrite", default=False)
        entry = storage.load_entry(entry_id, expected_id=expected_id)
        _atomic_export_bytes(target_path, entry["markdown"].encode("utf-8"), overwrite=overwrite)
        return {"ok": True, "path": str(target_path)}

    if action == "tracks":
        raw_url = request.get("url")
        video_id = parse_youtube_video_id(raw_url) if isinstance(raw_url, str) else None
        if not video_id:
            raise BackendError("Invalid YouTube URL")
        info = client.fetch_info(video_id)
        tracks = extract_tracks(info)
        return {
            "ok": True,
            "tracks": [{"id": t["id"], "label": t["label"]} for t in tracks],
        }

    if action == "quick":
        languages = validate_languages(request.get("languages"))
        allow_translations = validate_bool(request.get("translations"), "translations", default=False)
        limit = validate_limit(request.get("limit"))

        initial_clipboard = clipboard.read_text(allow_empty_error=True)
        video_id = parse_youtube_video_id(initial_clipboard)
        if not video_id:
            raise BackendError("No valid YouTube URL in clipboard")

        return _perform_fetch_and_store(
            video_id=video_id,
            languages=languages,
            allow_translations=allow_translations,
            limit=limit,
            explicit_track_id=None,
            initial_clipboard=initial_clipboard,
            clipboard=clipboard,
            client=client,
            storage=storage,
        )

    if action == "fetch":
        raw_url = request.get("url")
        video_id = parse_youtube_video_id(raw_url) if isinstance(raw_url, str) else None
        if not video_id:
            raise BackendError("Invalid YouTube URL")

        languages = validate_languages(request.get("languages"))
        allow_translations = validate_bool(request.get("translations"), "translations", default=False)
        limit = validate_limit(request.get("limit"))
        explicit_track_id = validate_track_id(request.get("track"))

        try:
            initial_clipboard: str | None = clipboard.read_text(allow_empty_error=True)
        except ClipboardTooLargeError:
            initial_clipboard = None
        return _perform_fetch_and_store(
            video_id=video_id,
            languages=languages,
            allow_translations=allow_translations,
            limit=limit,
            explicit_track_id=explicit_track_id,
            initial_clipboard=initial_clipboard,
            clipboard=clipboard,
            client=client,
            storage=storage,
        )

    if action == "shortcutGet":
        return get_quick_copy_shortcut()

    if action == "shortcutSet":
        return set_quick_copy_shortcut(request.get("chord"))

    raise BackendError(f"Unknown action: {action!r}")


def _exit_on_termination(signum: int, _frame: Any) -> None:
    # Cancel/timeout in the panel sends SIGTERM. Unwind normally so child process
    # groups are killed and temporary files (including cookie copies) are removed.
    signal.signal(signum, signal.SIG_IGN)
    raise SystemExit(128 + signum)


def main() -> int:
    signal.signal(signal.SIGTERM, _exit_on_termination)
    signal.signal(signal.SIGHUP, _exit_on_termination)
    try:
        raw_stdin = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if len(raw_stdin) > MAX_REQUEST_BYTES:
            raise BackendError("Request is too large")
        if not raw_stdin.strip():
            raise BackendError("Empty request")
        try:
            request = json.loads(raw_stdin.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BackendError("Invalid JSON request") from exc

        response = handle_request(request)
    except LatestChangedError as exc:
        response = {"ok": False, "error": str(exc), "code": "latest_changed"}
    except BackendError as exc:
        response = {"ok": False, "error": str(exc)}
    except Exception as exc:
        response = {"ok": False, "error": f"Unexpected error: {type(exc).__name__}"}

    sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
