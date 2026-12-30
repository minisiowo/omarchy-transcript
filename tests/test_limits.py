#!/usr/bin/env python3
"""Tests proving streaming memory, disk, and process-group limits trigger mid-stream.

Uses isolated fake executables (wl-paste, wl-copy, yt-dlp) and isolated temp dirs.
Never touches the live Wayland clipboard, network, or real user XDG directories.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import transcript  # noqa: E402


VIDEO_ID = "dQw4w9WgXcQ"
CANONICAL_URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"


def _write_exe(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _wait_pid_dead(pid: int, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
        time.sleep(0.02)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _read_pid_file(path: Path) -> int:
    return int(path.read_text(encoding="utf-8").strip())


def _sample_info() -> dict:
    return {
        "id": VIDEO_ID,
        "title": "Limit Test Video",
        "channel": "Limit Channel",
        "duration": 60,
        "language": "en",
        "subtitles": {
            "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en"}]
        },
        "automatic_captions": {},
    }


def _sample_json3_bytes() -> bytes:
    return json.dumps(
        {
            "events": [
                {
                    "tStartMs": 0,
                    "dDurationMs": 1000,
                    "segs": [{"utf8": "Bounded subtitle text."}],
                }
            ]
        }
    ).encode("utf-8")


class _IsolatedBinTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.storage = transcript.Storage(
            data_dir=self.root / "data",
            runtime_dir=self.root / "runtime",
            config_dir=self.root / "config",
        )
        self._orig_path = os.environ.get("PATH", "")
        self._path_patcher = mock.patch.dict(
            os.environ, {"PATH": f"{self.bin_dir}{os.pathsep}{self._orig_path}"}
        )
        self._path_patcher.start()

    def tearDown(self) -> None:
        self._path_patcher.stop()
        self._tmp.cleanup()


class TestClipboardLimits(_IsolatedBinTestCase):
    def test_clipboard_stdout_limit_triggers_during_stream_and_kills_process_group(self) -> None:
        child_pid_file = self.root / "wl_paste.pid"
        grandchild_pid_file = self.root / "wl_paste_grand.pid"
        _write_exe(
            self.bin_dir / "wl-paste",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
chunk = b"A" * 1024
while True:
    try:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )

        cb = transcript.Clipboard(timeout=5, max_bytes=4096)
        started = time.monotonic()
        with self.assertRaises(transcript.ClipboardTooLargeError) as ctx:
            cb.read_text()
        elapsed = time.monotonic() - started

        self.assertIn("too large", str(ctx.exception).lower())
        self.assertLess(elapsed, 2.5, "Should abort during stream, not wait for timeout")
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))

    def test_clipboard_stderr_limit_triggers_during_stream(self) -> None:
        child_pid_file = self.root / "wl_paste_err.pid"
        _write_exe(
            self.bin_dir / "wl-paste",
            f"""
import os, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
chunk = b"E" * 1024
while True:
    try:
        sys.stderr.buffer.write(chunk)
        sys.stderr.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )

        cb = transcript.Clipboard(timeout=5, max_bytes=4096)
        with mock.patch.object(transcript, "MAX_CLIPBOARD_STDERR_BYTES", 2048):
            started = time.monotonic()
            with self.assertRaises(transcript.BackendError) as ctx:
                cb.read_text()
            elapsed = time.monotonic() - started

        self.assertNotIsInstance(ctx.exception, transcript.ClipboardTooLargeError)
        self.assertIn("too large", str(ctx.exception).lower())
        self.assertLess(elapsed, 2.5)
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))

    def test_clipboard_timeout_kills_and_reaps_process_group(self) -> None:
        child_pid_file = self.root / "wl_paste_to.pid"
        grandchild_pid_file = self.root / "wl_paste_to_grand.pid"
        _write_exe(
            self.bin_dir / "wl-paste",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen(["sleep", "30"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
time.sleep(30)
""",
        )

        cb = transcript.Clipboard(timeout=0.5, max_bytes=4096)
        with self.assertRaises(transcript.BackendError) as ctx:
            cb.read_text()

        self.assertEqual(str(ctx.exception), "Clipboard read timed out")
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))

    def test_clipboard_exact_boundary_and_empty_error(self) -> None:
        mode_file = self.root / "mode.txt"
        _write_exe(
            self.bin_dir / "wl-paste",
            f"""
import sys
from pathlib import Path
mode = Path({str(mode_file)!r}).read_text(encoding="utf-8").strip()
if mode == "exact":
    sys.stdout.buffer.write(b"x" * 1024)
    sys.exit(0)
if mode == "over":
    sys.stdout.buffer.write(b"x" * 1025)
    sys.exit(0)
if mode == "empty":
    sys.stderr.write("Nothing is copied\\n")
    sys.exit(1)
sys.exit(2)
""",
        )
        cb = transcript.Clipboard(timeout=5, max_bytes=1024)

        mode_file.write_text("exact", encoding="utf-8")
        self.assertEqual(cb.read_text(), "x" * 1024)

        mode_file.write_text("over", encoding="utf-8")
        with self.assertRaises(transcript.ClipboardTooLargeError):
            cb.read_text()

        mode_file.write_text("empty", encoding="utf-8")
        self.assertEqual(cb.read_text(allow_empty_error=True), "")
        with self.assertRaises(transcript.BackendError) as ctx:
            cb.read_text(allow_empty_error=False)
        self.assertIn("Failed to read clipboard", str(ctx.exception))

    def test_oversized_clipboard_never_truncates_to_url_or_overwrites_on_quick_paste_fetch(self) -> None:
        wl_copy_marker = self.root / "wl_copy_called.txt"
        _write_exe(
            self.bin_dir / "wl-paste",
            f"""
import sys, time
sys.stdout.buffer.write({(CANONICAL_URL + " ").encode("utf-8")!r})
sys.stdout.buffer.flush()
chunk = b"Z" * 1024
while True:
    try:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )
        _write_exe(
            self.bin_dir / "wl-copy",
            f"""
import sys
from pathlib import Path
Path({str(wl_copy_marker)!r}).write_bytes(sys.stdin.buffer.read())
""",
        )

        cb = transcript.Clipboard(timeout=5, max_bytes=2048)

        class StubClient:
            def __init__(self) -> None:
                self.fetched = False

            def fetch_info(self, video_id: str) -> dict:
                self.fetched = True
                return _sample_info()

            def download_subtitle(self, video_id: str, track: dict) -> tuple[bytes, str]:
                return _sample_json3_bytes(), "json3"

        # quick must reject oversized clipboard and never truncate to CANONICAL_URL
        client_quick = StubClient()
        with self.assertRaises(transcript.ClipboardTooLargeError):
            transcript.handle_request(
                {"action": "quick"}, clipboard=cb, storage=self.storage, client=client_quick
            )
        self.assertFalse(client_quick.fetched)
        self.assertFalse(wl_copy_marker.exists())

        # paste must reject oversized clipboard instead of silently returning truncated URL
        with self.assertRaises(transcript.ClipboardTooLargeError):
            transcript.handle_request({"action": "paste"}, clipboard=cb, storage=self.storage)
        self.assertFalse(wl_copy_marker.exists())

        # fetch with explicit URL succeeds, but never assumes false equality or overwrites clipboard
        client_fetch = StubClient()
        res = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL},
            clipboard=cb,
            storage=self.storage,
            client=client_fetch,
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["copied"])
        self.assertFalse(wl_copy_marker.exists())

    def test_clipboard_becoming_oversized_during_fetch_never_overwrites(self) -> None:
        clip_mode = self.root / "clip_mode.txt"
        clip_mode.write_text("url", encoding="utf-8")
        wl_copy_marker = self.root / "wl_copy_called.txt"

        _write_exe(
            self.bin_dir / "wl-paste",
            f"""
import sys, time
from pathlib import Path
mode = Path({str(clip_mode)!r}).read_text(encoding="utf-8").strip()
if mode == "url":
    sys.stdout.write({CANONICAL_URL!r})
    sys.exit(0)
chunk = b"B" * 1024
while True:
    try:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )
        _write_exe(
            self.bin_dir / "wl-copy",
            f"""
import sys
from pathlib import Path
Path({str(wl_copy_marker)!r}).write_bytes(sys.stdin.buffer.read())
""",
        )

        cb = transcript.Clipboard(timeout=5, max_bytes=2048)

        class MutatingClient:
            def fetch_info(self, video_id: str) -> dict:
                clip_mode.write_text("oversized", encoding="utf-8")
                return _sample_info()

            def download_subtitle(self, video_id: str, track: dict) -> tuple[bytes, str]:
                return _sample_json3_bytes(), "json3"

        res = transcript.handle_request(
            {"action": "quick"},
            clipboard=cb,
            storage=self.storage,
            client=MutatingClient(),
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["copied"])
        self.assertFalse(wl_copy_marker.exists())


class TestYtDlpFetchInfoLimits(_IsolatedBinTestCase):
    def test_fetch_info_stdout_overflow_kills_process_group_during_stream(self) -> None:
        child_pid_file = self.root / "ytdlp_out.pid"
        grandchild_pid_file = self.root / "ytdlp_out_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
sys.stdout.buffer.write(b'{{"data":"')
chunk = b"a" * 2048
while True:
    try:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_YTDLP_JSON_BYTES", 8192):
            started = time.monotonic()
            with self.assertRaises(transcript.BackendError) as ctx:
                client.fetch_info(VIDEO_ID)
            elapsed = time.monotonic() - started

        self.assertEqual(str(ctx.exception), "Video metadata response is too large")
        self.assertLess(elapsed, 2.5)
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))

    def test_fetch_info_stderr_overflow_kills_process_group_during_stream(self) -> None:
        child_pid_file = self.root / "ytdlp_err.pid"
        grandchild_pid_file = self.root / "ytdlp_err_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
chunk = b"E" * 2048
while True:
    try:
        sys.stderr.buffer.write(chunk)
        sys.stderr.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_YTDLP_STDERR_BYTES", 4096):
            started = time.monotonic()
            with self.assertRaises(transcript.BackendError) as ctx:
                client.fetch_info(VIDEO_ID)
            elapsed = time.monotonic() - started

        self.assertIn("too large", str(ctx.exception).lower())
        self.assertLess(elapsed, 2.5)
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))

    def test_fetch_info_timeout_kills_process_group(self) -> None:
        child_pid_file = self.root / "ytdlp_to.pid"
        grandchild_pid_file = self.root / "ytdlp_to_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen(["sleep", "30"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
time.sleep(30)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=0.5)
        with self.assertRaises(transcript.BackendError) as ctx:
            client.fetch_info(VIDEO_ID)

        self.assertEqual(str(ctx.exception), "yt-dlp timed out")
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))

    def test_fetch_info_concurrent_stdout_and_stderr_above_pipe_buffer_no_deadlock(self) -> None:
        # Write > 160 KiB to stderr AND > 160 KiB JSON to stdout concurrently
        # (both exceed the 64 KiB Linux pipe buffer, proving concurrent draining).
        _write_exe(
            self.bin_dir / "yt-dlp",
            """
import json, sys
payload = json.dumps({"id": "dQw4w9WgXcQ", "title": "T" * 170000}).encode("utf-8")
err_chunk = b"W" * 16384
out_pos = 0
for _ in range(10):
    sys.stderr.buffer.write(err_chunk)
    sys.stderr.buffer.flush()
    end = min(len(payload), out_pos + 16384)
    if out_pos < end:
        sys.stdout.buffer.write(payload[out_pos:end])
        sys.stdout.buffer.flush()
        out_pos = end
if out_pos < len(payload):
    sys.stdout.buffer.write(payload[out_pos:])
    sys.stdout.buffer.flush()
sys.exit(0)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        info = client.fetch_info(VIDEO_ID)
        self.assertEqual(info["id"], VIDEO_ID)
        self.assertEqual(len(info["title"]), 170000)


class TestSubtitleCliLimits(_IsolatedBinTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.sub_tmp = self.root / "sub_tmp"
        self.sub_tmp.mkdir()
        self._tempdir_patcher = mock.patch.object(tempfile, "tempdir", str(self.sub_tmp))
        self._tempdir_patcher.start()
        self.track = {
            "id": "manual:en",
            "raw_key": "en",
            "lang": "en",
            "kind": "manual",
            "ext": "json3",
            "url": "https://invalid.local/sub",
        }

    def tearDown(self) -> None:
        self._tempdir_patcher.stop()
        super().tearDown()

    def _assert_tmpdir_clean(self) -> None:
        self.assertEqual(list(self.sub_tmp.iterdir()), [], "Temporary subtitle directory leaked")

    def test_cli_subtitle_stdout_overflow_kills_process_group_and_cleans_tmpdir(self) -> None:
        child_pid_file = self.root / "sub_out.pid"
        grandchild_pid_file = self.root / "sub_out_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
chunk = b"O" * 2048
while True:
    try:
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_YTDLP_CLI_STDOUT_BYTES", 4096):
            started = time.monotonic()
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)
            elapsed = time.monotonic() - started

        self.assertIn("too large", str(ctx.exception).lower())
        self.assertLess(elapsed, 2.5)
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))
        self._assert_tmpdir_clean()

    def test_cli_subtitle_stderr_overflow_kills_process_group_and_cleans_tmpdir(self) -> None:
        child_pid_file = self.root / "sub_err.pid"
        grandchild_pid_file = self.root / "sub_err_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
chunk = b"E" * 2048
while True:
    try:
        sys.stderr.buffer.write(chunk)
        sys.stderr.buffer.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_YTDLP_STDERR_BYTES", 4096):
            started = time.monotonic()
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)
            elapsed = time.monotonic() - started

        self.assertIn("too large", str(ctx.exception).lower())
        self.assertLess(elapsed, 2.5)
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))
        self._assert_tmpdir_clean()

    def test_cli_subtitle_rlimit_fsize_caps_single_file_during_write(self) -> None:
        report_file = self.root / "fsize_report.json"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import errno, json, os, sys
from pathlib import Path
args = sys.argv[1:]
out = args[args.index("-o") + 1]
part_path = out + ".en.json3.part"
written = 0
hit_efbig = False
efbig_err = ""
fd = os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
try:
    for _ in range(40):
        try:
            n = os.write(fd, b"X" * 4096)
            written += n
        except OSError as exc:
            if exc.errno == errno.EFBIG:
                hit_efbig = True
                efbig_err = str(exc)
                break
            raise
finally:
    os.close(fd)
Path({str(report_file)!r}).write_text(
    json.dumps({{"written": written, "hit_efbig": hit_efbig}}),
    encoding="utf-8",
)
if hit_efbig:
    sys.stderr.write(f"ERROR: unable to write data: {{efbig_err}}\\n")
sys.exit(1 if hit_efbig else 0)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_SUBTITLE_BYTES", 8192):
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)

        self.assertEqual(str(ctx.exception), "Subtitle data is too large")
        report = json.loads(report_file.read_text(encoding="utf-8"))
        self.assertTrue(report["hit_efbig"], "Expected kernel RLIMIT_FSIZE (EFBIG) to stop write")
        self.assertLessEqual(report["written"], 8193)
        self._assert_tmpdir_clean()

    def test_cli_subtitle_rlimit_fsize_ignored_by_child_still_rejected(self) -> None:
        _write_exe(
            self.bin_dir / "yt-dlp",
            """
import errno, os, sys
args = sys.argv[1:]
out = args[args.index("-o") + 1]
part_path = out + ".en.json3.part"
final_path = out + ".en.json3"
fd = os.open(part_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
try:
    for _ in range(10):
        try:
            os.write(fd, b"X" * 4096)
        except OSError as exc:
            if exc.errno == errno.EFBIG:
                break
            raise
finally:
    os.close(fd)
os.replace(part_path, final_path)
sys.exit(0)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_SUBTITLE_BYTES", 8192):
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)

        self.assertEqual(str(ctx.exception), "Subtitle data is too large")
        self._assert_tmpdir_clean()

    def test_cli_subtitle_multifile_part_disk_limit_kills_during_download(self) -> None:
        child_pid_file = self.root / "sub_disk.pid"
        grandchild_pid_file = self.root / "sub_disk_grand.pid"
        count_file = self.root / "sub_disk_count.txt"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
args = sys.argv[1:]
out = args[args.index("-o") + 1]
tmpdir = Path(out).parent
idx = 0
while True:
    (tmpdir / f"frag_{{idx}}.part").write_bytes(b"P" * 4096)
    idx += 1
    Path({str(count_file)!r}).write_text(str(idx), encoding="utf-8")
    time.sleep(0.03)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_SUBTITLE_BYTES", 16384):
            started = time.monotonic()
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)
            elapsed = time.monotonic() - started

        self.assertEqual(str(ctx.exception), "Subtitle data is too large")
        self.assertLess(elapsed, 2.5, "Temp dir monitor should kill during download, not on timeout")
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))
        self._assert_tmpdir_clean()

    def test_cli_subtitle_multifile_fast_burst_caught_and_cleaned(self) -> None:
        _write_exe(
            self.bin_dir / "yt-dlp",
            """
import sys
from pathlib import Path
args = sys.argv[1:]
out = args[args.index("-o") + 1]
tmpdir = Path(out).parent
(tmpdir / "a.part").write_bytes(b"A" * 6000)
(tmpdir / "b.part").write_bytes(b"B" * 6000)
(tmpdir / "sub.en.json3").write_bytes(b"C" * 6000)
sys.exit(0)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_SUBTITLE_BYTES", 16384):
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)

        self.assertEqual(str(ctx.exception), "Subtitle data is too large")
        self._assert_tmpdir_clean()

    def test_cli_subtitle_timeout_kills_process_group_and_cleans_tmpdir(self) -> None:
        child_pid_file = self.root / "sub_to.pid"
        grandchild_pid_file = self.root / "sub_to_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen(["sleep", "30"])
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
args = sys.argv[1:]
out = args[args.index("-o") + 1]
Path(out + ".en.json3.part").write_bytes(b"partial")
time.sleep(30)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=0.5)
        with self.assertRaises(transcript.BackendError) as ctx:
            client._download_subtitle_via_cli(VIDEO_ID, self.track)

        self.assertEqual(str(ctx.exception), "Subtitle download timed out")
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self.assertTrue(_wait_pid_dead(_read_pid_file(grandchild_pid_file)))
        self._assert_tmpdir_clean()

    def test_cli_subtitle_within_limit_succeeds_and_cleans_tmpdir(self) -> None:
        payload = _sample_json3_bytes()
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, sys
from pathlib import Path
args = sys.argv[1:]
out = args[args.index("-o") + 1]
part = Path(out + ".en.json3.part")
final = Path(out + ".en.json3")
part.write_bytes({payload!r})
os.replace(part, final)
sys.exit(0)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_SUBTITLE_BYTES", 8192):
            data, ext = client._download_subtitle_via_cli(VIDEO_ID, self.track)

        self.assertEqual(ext, "json3")
        self.assertEqual(data, payload)
        self._assert_tmpdir_clean()

    def test_cli_subtitle_file_count_limit_kills_during_download_and_cleans_tmpdir(self) -> None:
        child_pid_file = self.root / "sub_files.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
args = sys.argv[1:]
out = args[args.index("-o") + 1]
tmpdir = Path(out).parent
idx = 0
while True:
    (tmpdir / f"tiny_{{idx}}.part").write_bytes(b"x")
    idx += 1
    time.sleep(0.01)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_SUBTITLE_WORKDIR_FILES", 8):
            started = time.monotonic()
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)
            elapsed = time.monotonic() - started

        self.assertEqual(str(ctx.exception), "Subtitle data is too large")
        self.assertLess(elapsed, 2.5)
        self.assertTrue(_wait_pid_dead(_read_pid_file(child_pid_file)))
        self._assert_tmpdir_clean()

    def test_check_dir_limits_iterates_scandir_incrementally(self) -> None:
        yielded = 0

        class _FakeEntry:
            path = str(self.root / "fake")

            def stat(self, *, follow_symlinks: bool = False):
                return os.stat_result((stat.S_IFREG | 0o600, 1, 1, 1, 0, 0, 1, 0, 0, 0))

        class _LazyScandir:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def __iter__(self):
                nonlocal yielded
                for _ in range(10000):
                    yielded += 1
                    yield _FakeEntry()

        with mock.patch("os.scandir", return_value=_LazyScandir()):
            with self.assertRaises(transcript._ProcessDiskLimitError):
                transcript._check_dir_limits(self.root, max_bytes=10**9, max_files=5)

        self.assertEqual(
            yielded,
            6,
            "_check_dir_limits must stop iterating scandir as soon as max_files is exceeded",
        )

    def test_cli_subtitle_sub_langs_escapes_regex_and_rejects_all_and_wildcards(self) -> None:
        args_log = self.root / "ytdlp_args.json"
        payload = _sample_json3_bytes()
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
Path({str(args_log)!r}).write_text(json.dumps(args), encoding="utf-8")
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_bytes({payload!r})
sys.exit(0)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)

        # Reject "all", regex wildcards, comma lists, leading "-", and empty keys before running yt-dlp
        for bad_key in ("all", "ALL", "All", "en.*", "en,fr", "en,all", "-en", "en|fr", "", None):
            with self.subTest(raw_key=bad_key):
                bad_track = {**self.track, "raw_key": bad_key}
                with self.assertRaises(transcript.BackendError):
                    client._download_subtitle_via_cli(VIDEO_ID, bad_track)
                self.assertFalse(args_log.exists(), f"yt-dlp must not run for invalid key {bad_key!r}")

        # Valid keys containing regex metacharacters like "." or "-" must be escaped
        for raw_key, expected_arg in (("en.1", r"en\.1"), ("en-US", r"en\-US")):
            with self.subTest(raw_key=raw_key):
                if args_log.exists():
                    args_log.unlink()
                track = {**self.track, "raw_key": raw_key}
                data, ext = client._download_subtitle_via_cli(VIDEO_ID, track)
                self.assertEqual((data, ext), (payload, "json3"))
                seen_args = json.loads(args_log.read_text(encoding="utf-8"))
                self.assertEqual(seen_args[seen_args.index("--sub-langs") + 1], expected_arg)
                self._assert_tmpdir_clean()

    def test_cli_subtitle_final_dir_scan_kills_grandchild_after_leader_exits(self) -> None:
        grandchild_pid_file = self.root / "final_scan_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import os, subprocess, sys, time
from pathlib import Path
args = sys.argv[1:]
out = args[args.index("-o") + 1]
tmpdir = Path(out).parent
# Close stdout/stderr first so the parent exits the pipe-drain loop and waits on
# leader exit; then write oversized files and exit immediately so the final
# post-exit directory scan is what rejects the download.
os.close(1)
os.close(2)
time.sleep(0.08)
grand = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(30)"],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
(tmpdir / "a.part").write_bytes(b"A" * 6000)
(tmpdir / "b.part").write_bytes(b"B" * 6000)
(tmpdir / "sub.en.json3").write_bytes(b"C" * 6000)
os._exit(0)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with mock.patch.object(transcript, "MAX_SUBTITLE_BYTES", 16384):
            with self.assertRaises(transcript.BackendError) as ctx:
                client._download_subtitle_via_cli(VIDEO_ID, self.track)

        self.assertEqual(str(ctx.exception), "Subtitle data is too large")
        grand_pid = _read_pid_file(grandchild_pid_file)
        try:
            self.assertTrue(
                _wait_pid_dead(grand_pid),
                "Grandchild must be killed when final workdir scan rejects download after leader exit",
            )
        finally:
            try:
                os.kill(grand_pid, 9)
            except ProcessLookupError:
                pass
        self._assert_tmpdir_clean()

    def test_cli_subtitle_nonzero_exit_kills_surviving_grandchild(self) -> None:
        grandchild_pid_file = self.root / "nonzero_grand.pid"
        _write_exe(
            self.bin_dir / "yt-dlp",
            f"""
import subprocess, sys
from pathlib import Path
grand = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(30)"],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
Path({str(grandchild_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
sys.stderr.write("ERROR: failed\\n")
sys.exit(1)
""",
        )

        client = transcript.YtDlpClient(self.storage, timeout=5)
        with self.assertRaises(transcript.BackendError):
            client._download_subtitle_via_cli(VIDEO_ID, self.track)

        grand_pid = _read_pid_file(grandchild_pid_file)
        try:
            self.assertTrue(_wait_pid_dead(grand_pid))
        finally:
            try:
                os.kill(grand_pid, 9)
            except ProcessLookupError:
                pass
        self._assert_tmpdir_clean()

    def test_kill_and_reap_skips_killpg_after_process_is_already_reaped(self) -> None:
        proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        proc.wait(timeout=5)
        self.assertIsNotNone(proc.returncode)
        with mock.patch("os.killpg") as mock_killpg:
            transcript._kill_and_reap_process_group(proc)
        mock_killpg.assert_not_called()


class TestSubtitleRedirectLimits(_IsolatedBinTestCase):
    def test_redirect_responses_closed_without_draining_for_all_codes(self) -> None:
        final_payload = _sample_json3_bytes()
        huge_length = 20 * 1024 * 1024
        redirect_bytes_sent: dict[int, int] = {}

        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server_sock.bind(("127.0.0.1", 0))
        server_sock.listen(16)
        port = server_sock.getsockname()[1]
        stop_event = threading.Event()

        def handle_conn(conn: socket.socket) -> None:
            with conn:
                conn.settimeout(2.0)
                req_data = b""
                while b"\r\n\r\n" not in req_data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        return
                    req_data += chunk
                first_line = req_data.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
                path = first_line.split(" ")[1] if len(first_line.split(" ")) >= 2 else "/"

                if path.startswith("/redirect/"):
                    code = int(path.rsplit("/", 1)[1])
                    header = (
                        f"HTTP/1.1 {code} Redirect\r\n"
                        f"Location: http://127.0.0.1:{port}/final\r\n"
                        f"Content-Length: {huge_length}\r\n"
                        "Connection: close\r\n"
                        "\r\n"
                    ).encode("ascii")
                    conn.sendall(header)
                    sent = 0
                    block = b"R" * 65536
                    try:
                        while sent < huge_length:
                            conn.sendall(block)
                            sent += len(block)
                    except OSError:
                        pass
                    redirect_bytes_sent[code] = sent
                elif path == "/disallowed":
                    header = (
                        "HTTP/1.1 302 Found\r\n"
                        "Location: https://evil.example/sub.json3\r\n"
                        "Content-Length: 4096\r\n"
                        "Connection: close\r\n"
                        "\r\n"
                    ).encode("ascii")
                    try:
                        conn.sendall(header + b"E" * 4096)
                    except OSError:
                        pass
                elif path == "/final":
                    header = (
                        "HTTP/1.1 200 OK\r\n"
                        "Content-Type: application/json\r\n"
                        f"Content-Length: {len(final_payload)}\r\n"
                        "Connection: close\r\n"
                        "\r\n"
                    ).encode("ascii")
                    conn.sendall(header + final_payload)

        def accept_loop() -> None:
            server_sock.settimeout(0.1)
            workers: list[threading.Thread] = []
            while not stop_event.is_set():
                try:
                    conn, _ = server_sock.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                t = threading.Thread(target=handle_conn, args=(conn,), daemon=True)
                t.start()
                workers.append(t)
            for t in workers:
                t.join(timeout=2.0)

        server_thread = threading.Thread(target=accept_loop, daemon=True)
        server_thread.start()
        try:
            client = transcript.YtDlpClient(self.storage, timeout=5, http_timeout=3)
            allowed_prefix = f"http://127.0.0.1:{port}/"
            with mock.patch.object(
                transcript,
                "_is_allowed_subtitle_url",
                side_effect=lambda u: u.startswith(allowed_prefix),
            ):
                for code in (301, 302, 303, 307, 308):
                    with self.subTest(code=code):
                        track = {
                            "id": "manual:en",
                            "raw_key": "en",
                            "lang": "en",
                            "kind": "manual",
                            "ext": "json3",
                            "url": f"{allowed_prefix}redirect/{code}",
                        }
                        started = time.monotonic()
                        data, ext = client.download_subtitle(VIDEO_ID, track)
                        elapsed = time.monotonic() - started
                        self.assertEqual((data, ext), (final_payload, "json3"))
                        self.assertLess(elapsed, 2.0)

                # Disallowed redirect host must fail cleanly and close response without CLI fallback
                bad_track = {
                    "id": "manual:en",
                    "raw_key": "en",
                    "lang": "en",
                    "kind": "manual",
                    "ext": "json3",
                    "url": f"{allowed_prefix}disallowed",
                }
                with self.assertRaises(transcript.BackendError) as ctx:
                    client.download_subtitle(VIDEO_ID, bad_track)
                self.assertIn("redirect", str(ctx.exception).lower())
        finally:
            stop_event.set()
            server_sock.close()
            server_thread.join(timeout=3.0)

        for code in (301, 302, 303, 307, 308):
            with self.subTest(drained_check_code=code):
                self.assertIn(code, redirect_bytes_sent)
                self.assertLess(
                    redirect_bytes_sent[code],
                    huge_length,
                    f"HTTP {code} redirect body must not be drained to completion",
                )


class TestStoredJsonLimits(_IsolatedBinTestCase):
    def test_stored_index_entry_and_latest_reads_are_size_bounded(self) -> None:
        record = {
            "id": "1700000000001_dQw4w9WgXcQ_abcdef",
            "video_id": VIDEO_ID,
            "url": CANONICAL_URL,
            "title": "Sample",
            "channel": "Channel",
            "language": "en",
            "duration": "1:00",
            "captions": "Manual (original)",
            "date": "2026-01-01T00:00:00Z",
            "segments": [{"start_ms": 0, "duration_ms": 1000, "text": "Hello."}],
            "markdown": "# Sample\n\n## Transcript\n\nHello.\n",
        }
        self.storage.save_result(record, limit=5)

        # Oversized index.json is rejected on read/delete without overwriting it
        oversized_index = json.dumps([{"id": record["id"], "title": "X" * 4096}])
        self.storage.index_path.write_text(oversized_index, encoding="utf-8")
        with mock.patch.object(transcript, "MAX_STORED_INDEX_BYTES", 1024):
            with self.assertRaises(transcript.BackendError) as ctx_list:
                self.storage.list_history(5)
            self.assertIn("too large", str(ctx_list.exception).lower())

            with self.assertRaises(transcript.BackendError) as ctx_del:
                self.storage.delete_entry(record["id"])
            self.assertIn("too large", str(ctx_del.exception).lower())

            self.assertEqual(self.storage.index_path.read_text(encoding="utf-8"), oversized_index)

            # Saving recovers by backing up the oversized index (0600) and preserving existing entry files
            saved_id = self.storage.save_result(
                {**record, "id": "1700000000002_dQw4w9WgXcQ_123456"}, limit=5
            )
            self.assertEqual(saved_id, "1700000000002_dQw4w9WgXcQ_123456")
            self.assertEqual([item["id"] for item in self.storage.list_history(5)], [saved_id])

        backups = list(self.storage.data_dir.glob("index.json.oversized.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), oversized_index)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        self.assertTrue(self.storage._entry_path(record["id"]).is_file())

        # Oversized entry JSON and latest JSON are rejected
        entry_path = self.storage._entry_path(record["id"])
        oversized_entry = json.dumps({**record, "markdown": "M" * 4096})
        entry_path.write_text(oversized_entry, encoding="utf-8")
        self.storage.latest_path.write_text(oversized_entry, encoding="utf-8")
        with mock.patch.object(transcript, "MAX_STORED_ENTRY_BYTES", 1024):
            with self.assertRaises(transcript.BackendError) as ctx_entry:
                self.storage.load_entry(record["id"])
            self.assertIn("too large", str(ctx_entry.exception).lower())

            with self.assertRaises(transcript.BackendError) as ctx_latest:
                self.storage.load_entry("latest")
            self.assertIn("too large", str(ctx_latest.exception).lower())

            self.assertFalse(self.storage._latest_matches_id(record["id"]))

    def test_write_validation_rejects_oversized_vtt_record_without_mutating_files(self) -> None:
        """A 9 MiB VTT of quotes serializes past MAX_STORED_ENTRY_BYTES and must fail before writing."""
        seed = {
            "id": "1700000000001_dQw4w9WgXcQ_aaaaaa",
            "video_id": VIDEO_ID,
            "url": CANONICAL_URL,
            "title": "Existing Valid Entry",
            "channel": "Channel",
            "language": "en",
            "duration": "1:00",
            "captions": "Manual (original)",
            "date": "2026-01-01T00:00:00Z",
            "segments": [{"start_ms": 0, "duration_ms": 1000, "text": "Keep me."}],
            "markdown": "# Existing Valid Entry\n\n## Transcript\n\nKeep me.\n",
        }
        self.storage.save_result(seed, limit=5)
        orig_latest = self.storage.latest_path.read_bytes()
        orig_index = self.storage.index_path.read_bytes()
        orig_entries = sorted(p.name for p in self.storage.entries_dir.iterdir())

        quote_vtt = b"WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n" + (b'"' * (9 * 1024 * 1024)) + b"\n"
        self.assertLess(len(quote_vtt), transcript.MAX_SUBTITLE_BYTES)

        class QuoteVttClient:
            def fetch_info(self, video_id: str) -> dict:
                return {
                    **_sample_info(),
                    "subtitles": {
                        "en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=en"}]
                    },
                }

            def download_subtitle(self, video_id: str, track: dict) -> tuple[bytes, str]:
                return quote_vtt, "vtt"

        class StubClipboard:
            def __init__(self) -> None:
                self.text = CANONICAL_URL
                self.writes: list[str] = []

            def read_text(self, allow_empty_error: bool = True) -> str:
                return self.text

            def write_text(self, text: str) -> None:
                self.writes.append(text)

        cb = StubClipboard()
        for limit in (5, 0):
            with self.subTest(limit=limit):
                with self.assertRaises(transcript.BackendError) as ctx:
                    transcript.handle_request(
                        {"action": "fetch", "url": CANONICAL_URL, "limit": limit},
                        clipboard=cb,
                        storage=self.storage,
                        client=QuoteVttClient(),
                    )
                self.assertIn("too large", str(ctx.exception).lower())
                self.assertEqual(cb.writes, [])
                self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)
                self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
                self.assertEqual(sorted(p.name for p in self.storage.entries_dir.iterdir()), orig_entries)

        # Direct save_latest must also reject oversized records before touching latest.json
        with self.assertRaises(transcript.BackendError) as ctx_latest:
            self.storage.save_latest({**seed, "markdown": '"' * (17 * 1024 * 1024)})
        self.assertIn("too large", str(ctx_latest.exception).lower())
        self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)

    def test_metadata_bounds_prevent_oversized_index_from_huge_title_and_channel(self) -> None:
        """A 2 MiB metadata title/channel must be bounded so fetch/history/copy/delete all work."""
        huge_title = "T" * (2 * 1024 * 1024)
        huge_channel = "C" * (256 * 1024)
        huge_track_name = "N" * (64 * 1024)

        class HugeMetadataClient:
            def fetch_info(self, video_id: str) -> dict:
                return {
                    "id": VIDEO_ID,
                    "title": huge_title,
                    "channel": huge_channel,
                    "duration": 90,
                    "language": "en",
                    "subtitles": {
                        "en": [
                            {
                                "ext": "json3",
                                "url": "https://www.youtube.com/api/timedtext?lang=en",
                                "name": huge_track_name,
                            }
                        ]
                    },
                    "automatic_captions": {},
                }

            def download_subtitle(self, video_id: str, track: dict) -> tuple[bytes, str]:
                return _sample_json3_bytes(), "json3"

        class StubClipboard:
            def __init__(self) -> None:
                self.text = CANONICAL_URL
                self.writes: list[str] = []

            def read_text(self, allow_empty_error: bool = True) -> str:
                return self.text

            def write_text(self, text: str) -> None:
                self.text = text
                self.writes.append(text)

        cb = StubClipboard()
        client = HugeMetadataClient()

        tracks_res = transcript.handle_request(
            {"action": "tracks", "url": CANONICAL_URL},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        self.assertTrue(tracks_res["ok"])
        self.assertLessEqual(len(tracks_res["tracks"][0]["label"]), 256)

        fetch_res = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 10},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        self.assertTrue(fetch_res["ok"])
        self.assertLess(self.storage.index_path.stat().st_size, 4096)
        self.assertEqual(len(fetch_res["title"]), transcript.MAX_TITLE_LENGTH)
        self.assertEqual(len(fetch_res["channel"]), transcript.MAX_CHANNEL_LENGTH)

        hist_res = transcript.handle_request({"action": "history", "limit": 10}, clipboard=cb, storage=self.storage)
        self.assertTrue(hist_res["ok"])
        self.assertEqual(len(hist_res["items"]), 1)
        self.assertEqual(len(hist_res["items"][0]["title"]), transcript.MAX_TITLE_LENGTH)
        self.assertEqual(len(hist_res["items"][0]["channel"]), transcript.MAX_CHANNEL_LENGTH)

        copy_res = transcript.handle_request(
            {"action": "copy", "id": fetch_res["id"]}, clipboard=cb, storage=self.storage
        )
        self.assertEqual(copy_res, {"ok": True, "copied": True})

        del_res = transcript.handle_request(
            {"action": "delete", "id": fetch_res["id"]}, clipboard=cb, storage=self.storage
        )
        self.assertEqual(del_res, {"ok": True, "latestRemoved": True})

    def test_round_trip_entry_size_exact_boundary(self) -> None:
        base = {
            "id": "1700000000010_dQw4w9WgXcQ_abcdef",
            "video_id": VIDEO_ID,
            "url": CANONICAL_URL,
            "title": "Boundary Entry",
            "channel": "Channel",
            "language": "en",
            "duration": "1:00",
            "captions": "Manual (original)",
            "date": "2026-01-01T00:00:00Z",
            "segments": [{"start_ms": 0, "duration_ms": 1000, "text": "ok"}],
            "markdown": "",
        }
        empty_len = len(json.dumps(base, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        cap = empty_len + 512
        exact_record = {**base, "markdown": "M" * 512}
        over_record = {**base, "id": "1700000000011_dQw4w9WgXcQ_fedcba", "markdown": "M" * 513}
        self.assertEqual(
            len(json.dumps(exact_record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
            cap,
        )
        self.assertEqual(
            len(json.dumps(over_record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
            cap + 1,
        )

        with mock.patch.object(transcript, "MAX_STORED_ENTRY_BYTES", cap):
            saved_id = self.storage.save_result(exact_record, limit=5)
            self.assertEqual(saved_id, exact_record["id"])
            self.assertEqual(self.storage.load_entry(saved_id)["markdown"], exact_record["markdown"])
            self.assertEqual(self.storage.load_entry("latest")["markdown"], exact_record["markdown"])

            orig_latest = self.storage.latest_path.read_bytes()
            orig_index = self.storage.index_path.read_bytes()

            for limit in (5, 0):
                with self.assertRaises(transcript.BackendError) as ctx:
                    self.storage.save_result(over_record, limit=limit)
                self.assertIn("too large", str(ctx.exception).lower())
            self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)
            self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
            self.assertFalse(self.storage._entry_path(over_record["id"]).exists())

            # Deleting the exact-boundary entry also removes latest.json
            self.assertTrue(self.storage.delete_entry(saved_id))
            self.assertFalse(self.storage.latest_path.exists())

    def test_round_trip_index_size_exact_boundary_and_oldest_eviction(self) -> None:
        def make_rec(idx: int, title: str) -> dict:
            eid = f"1700000000{idx:03d}_{VIDEO_ID}_{idx:06x}"
            return {
                "id": eid,
                "video_id": VIDEO_ID,
                "url": CANONICAL_URL,
                "title": title,
                "channel": "Channel",
                "language": "en",
                "duration": "1:00",
                "captions": "Manual (original)",
                "date": "2026-01-01T00:00:00Z",
                "segments": [{"start_ms": 0, "duration_ms": 1000, "text": f"seg {idx}"}],
                "markdown": f"# {title}\n\n## Transcript\n\nseg {idx}\n",
            }

        rec1 = make_rec(1, "A" * 100)
        rec2 = make_rec(2, "B" * 100)
        rec3 = make_rec(3, "C" * 100)
        s1 = {
            "id": rec1["id"],
            "title": rec1["title"],
            "channel": rec1["channel"],
            "language": rec1["language"],
            "date": rec1["date"],
            "video_id": rec1["video_id"],
        }
        s2 = {
            "id": rec2["id"],
            "title": rec2["title"],
            "channel": rec2["channel"],
            "language": rec2["language"],
            "date": rec2["date"],
            "video_id": rec2["video_id"],
        }
        exact_two_len = len(json.dumps([s2, s1], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        with mock.patch.object(transcript, "MAX_STORED_INDEX_BYTES", exact_two_len):
            self.storage.save_result(rec1, limit=10)
            self.storage.save_result(rec2, limit=10)
            self.assertEqual(self.storage.index_path.stat().st_size, exact_two_len)
            self.assertEqual(
                [item["id"] for item in self.storage.list_history(10)],
                [rec2["id"], rec1["id"]],
            )

            # Adding rec3 pushes the index past the exact byte cap -> evicts oldest (rec1)
            self.storage.save_result(rec3, limit=10)
            self.assertLessEqual(self.storage.index_path.stat().st_size, exact_two_len)
            self.assertEqual(
                [item["id"] for item in self.storage.list_history(10)],
                [rec3["id"], rec2["id"]],
            )
            self.assertFalse(self.storage._entry_path(rec1["id"]).exists())
            self.assertEqual(self.storage.load_entry(rec2["id"])["id"], rec2["id"])
            self.assertEqual(self.storage.load_entry(rec3["id"])["id"], rec3["id"])

        # When even a single summary exceeds MAX_STORED_INDEX_BYTES, save fails BEFORE mutating anything
        orig_index = self.storage.index_path.read_bytes()
        orig_latest = self.storage.latest_path.read_bytes()
        rec4 = make_rec(4, "D" * 100)
        with mock.patch.object(transcript, "MAX_STORED_INDEX_BYTES", 64):
            with self.assertRaises(transcript.BackendError) as ctx:
                self.storage.save_result(rec4, limit=10)
            self.assertIn("too large", str(ctx.exception).lower())
        self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
        self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)
        self.assertFalse(self.storage._entry_path(rec4["id"]).exists())

    def test_limits_consistent_with_max_subtitle_bytes_and_max_limit_500(self) -> None:
        """Normal 10 MiB VTT/json3 and 500 worst-case bounded index entries fit read/write limits."""
        # 1. 500 entries with max-length 4-byte UTF-8 emoji metadata fit inside MAX_STORED_INDEX_BYTES
        emoji_title = "\U0001f600" * transcript.MAX_TITLE_LENGTH
        emoji_channel = "\U0001f3ac" * transcript.MAX_CHANNEL_LENGTH
        emoji_lang = "\U0001f310" * transcript.MAX_LANGUAGE_LENGTH
        emoji_date = "2026-12-30T10:00:00Z"
        summaries = [
            self.storage._build_summary(
                {
                    "video_id": VIDEO_ID,
                    "title": emoji_title,
                    "channel": emoji_channel,
                    "language": emoji_lang,
                    "date": emoji_date,
                },
                f"1700000000{i:03d}_{VIDEO_ID}_{i:06x}",
            )
            for i in range(transcript.MAX_LIMIT)
        ]
        full_index_bytes = self.storage._serialize_index(summaries)
        self.assertLess(len(full_index_bytes), transcript.MAX_STORED_INDEX_BYTES)
        self.storage._save_index(summaries)
        loaded = self.storage.list_history(transcript.MAX_LIMIT)
        self.assertEqual(len(loaded), transcript.MAX_LIMIT)

        # 2. Realistic ~10 MiB VTT and json3 subtitles fit inside MAX_STORED_ENTRY_BYTES and round-trip
        vtt_header = b"WEBVTT\n\n"
        cue_template = "00:00:00.000 --> 00:00:01.000\nThis is normal spoken caption text number {i:06d}.\n\n"
        vtt_chunks = [vtt_header]
        total_vtt = len(vtt_header)
        cue_idx = 0
        while True:
            chunk = cue_template.format(i=cue_idx).encode("utf-8")
            if total_vtt + len(chunk) > transcript.MAX_SUBTITLE_BYTES:
                break
            vtt_chunks.append(chunk)
            total_vtt += len(chunk)
            cue_idx += 1
        large_vtt = b"".join(vtt_chunks)
        self.assertGreater(len(large_vtt), 9 * 1024 * 1024)
        self.assertLessEqual(len(large_vtt), transcript.MAX_SUBTITLE_BYTES)

        vtt_segments = transcript.parse_subtitle_segments(large_vtt, "vtt")
        vtt_markdown = transcript.build_markdown(
            "Large VTT", "Channel", CANONICAL_URL, "en", "10:00:00", "Manual", vtt_segments
        )
        vtt_record = {
            "id": "1700000099001_dQw4w9WgXcQ_111111",
            "video_id": VIDEO_ID,
            "url": CANONICAL_URL,
            "title": "Large VTT",
            "channel": "Channel",
            "language": "en",
            "duration": "10:00:00",
            "captions": "Manual",
            "date": "2026-12-30T10:00:00Z",
            "segments": vtt_segments,
            "markdown": vtt_markdown,
        }
        vtt_id = self.storage.save_result(vtt_record, limit=transcript.MAX_LIMIT)
        self.assertEqual(self.storage.load_entry(vtt_id)["id"], vtt_id)
        self.assertEqual(self.storage.load_entry("latest")["id"], vtt_id)
        self.assertTrue(self.storage.delete_entry(vtt_id))

        # 3. Realistic ~10 MiB json3 subtitle also fits inside MAX_STORED_ENTRY_BYTES and round-trips
        event_template = (
            '{{"tStartMs":{ms},"dDurationMs":1000,"segs":[{{"utf8":"Normal json3 caption {i:06d}."}}]}}'
        )
        json3_parts = ['{"events":[']
        total_j3 = len(json3_parts[0]) + 2
        ev_idx = 0
        while True:
            piece = ("," if ev_idx > 0 else "") + event_template.format(ms=ev_idx * 1000, i=ev_idx)
            if total_j3 + len(piece) > transcript.MAX_SUBTITLE_BYTES:
                break
            json3_parts.append(piece)
            total_j3 += len(piece)
            ev_idx += 1
        json3_parts.append("]}")
        large_json3 = "".join(json3_parts).encode("utf-8")
        self.assertGreater(len(large_json3), 9 * 1024 * 1024)
        self.assertLessEqual(len(large_json3), transcript.MAX_SUBTITLE_BYTES)

        j3_segments = transcript.parse_subtitle_segments(large_json3, "json3")
        j3_markdown = transcript.build_markdown(
            "Large JSON3", "Channel", CANONICAL_URL, "en", "10:00:00", "Manual", j3_segments
        )
        j3_record = {
            "id": "1700000099002_dQw4w9WgXcQ_222222",
            "video_id": VIDEO_ID,
            "url": CANONICAL_URL,
            "title": "Large JSON3",
            "channel": "Channel",
            "language": "en",
            "duration": "10:00:00",
            "captions": "Manual",
            "date": "2026-12-30T10:00:00Z",
            "segments": j3_segments,
            "markdown": j3_markdown,
        }
        j3_id = self.storage.save_result(j3_record, limit=transcript.MAX_LIMIT)
        self.assertEqual(self.storage.load_entry(j3_id)["id"], j3_id)
        self.assertEqual(self.storage.load_entry("latest")["id"], j3_id)
        self.assertTrue(self.storage.delete_entry(j3_id))

    def test_already_oversized_index_and_latest_do_not_brick_clear_or_fetch(self) -> None:
        seed = {
            "id": "1700000000020_dQw4w9WgXcQ_abcdef",
            "video_id": VIDEO_ID,
            "url": CANONICAL_URL,
            "title": "Seed",
            "channel": "Channel",
            "language": "en",
            "duration": "1:00",
            "captions": "Manual (original)",
            "date": "2026-01-01T00:00:00Z",
            "segments": [{"start_ms": 0, "duration_ms": 1000, "text": "Hello."}],
            "markdown": "# Seed\n\n## Transcript\n\nHello.\n",
        }
        self.storage.save_result(seed, limit=5)

        oversized_index = json.dumps([{"id": seed["id"], "title": "X" * 4096}])
        oversized_latest = json.dumps({**seed, "markdown": "M" * 4096})

        with (
            mock.patch.object(transcript, "MAX_STORED_INDEX_BYTES", 1024),
            mock.patch.object(transcript, "MAX_STORED_ENTRY_BYTES", 1024),
        ):
            # Path A: clear succeeds on already-oversized index.json and latest.json
            self.storage.index_path.write_text(oversized_index, encoding="utf-8")
            self.storage.latest_path.write_text(oversized_latest, encoding="utf-8")
            self.storage.clear_history()
            self.assertEqual(self.storage.list_history(5), [])
            self.assertFalse(self.storage.latest_path.exists())
            self.assertFalse(self.storage._entry_path(seed["id"]).exists())

            # Path B: fetch/save_result recovers from already-oversized index.json and latest.json
            self.storage.save_result(seed, limit=5)
            self.storage.index_path.write_text(oversized_index, encoding="utf-8")
            self.storage.latest_path.write_text(oversized_latest, encoding="utf-8")

            # Normal recovery succeeds, backs up oversized index (0600), and replaces oversized latest.json
            new_rec = {**seed, "id": "1700000000023_dQw4w9WgXcQ_333333", "title": "Recovered"}
            saved_id = self.storage.save_result(new_rec, limit=5)
            self.assertEqual(saved_id, new_rec["id"])
            self.assertEqual([item["id"] for item in self.storage.list_history(5)], [new_rec["id"]])
            self.assertEqual(self.storage.load_entry("latest")["id"], new_rec["id"])
            self.assertEqual(self.storage.load_entry(new_rec["id"])["id"], new_rec["id"])
            self.assertTrue(self.storage._entry_path(seed["id"]).is_file())
            backups = list(self.storage.data_dir.glob("index.json.oversized.*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), oversized_index)
            self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)

            # Re-seed oversized files to verify failure paths leave existing files untouched
            self.storage.index_path.write_text(oversized_index, encoding="utf-8")
            self.storage.latest_path.write_text(oversized_latest, encoding="utf-8")

            # If oversized backup fails, existing index.json and latest.json stay untouched
            with mock.patch.object(
                self.storage, "_backup_oversized_index", side_effect=transcript.BackendError("backup failed")
            ):
                with self.assertRaises(transcript.BackendError):
                    self.storage.save_result({**seed, "id": "1700000000021_dQw4w9WgXcQ_111111"}, limit=5)
            self.assertEqual(self.storage.index_path.read_text(encoding="utf-8"), oversized_index)
            self.assertEqual(self.storage.latest_path.read_text(encoding="utf-8"), oversized_latest)

            # Fallback rename path (when os.link raises EXDEV) rolls back cleanly if _save_index fails
            with (
                mock.patch("os.link", side_effect=OSError(errno.EXDEV, "cross-device")),
                mock.patch.object(self.storage, "_save_index", side_effect=OSError(errno.ENOSPC, "full")),
            ):
                with self.assertRaises(transcript.BackendError):
                    self.storage.save_result({**seed, "id": "1700000000022_dQw4w9WgXcQ_222222"}, limit=5)
            self.assertEqual(self.storage.index_path.read_text(encoding="utf-8"), oversized_index)
            self.assertEqual(self.storage.latest_path.read_text(encoding="utf-8"), oversized_latest)
            self.assertFalse(self.storage._entry_path("1700000000022_dQw4w9WgXcQ_222222").exists())


if __name__ == "__main__":
    unittest.main()
