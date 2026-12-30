#!/usr/bin/env python3
"""Tests proving streaming memory, disk, and process-group limits trigger mid-stream.

Uses isolated fake executables (wl-paste, wl-copy, yt-dlp) and isolated temp dirs.
Never touches the live Wayland clipboard, network, or real user XDG directories.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
