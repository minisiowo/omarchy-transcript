"""Cancelling the backend must not leave yt-dlp or temporary files behind."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "transcript.py"


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


class TestCancellation(unittest.TestCase):
    def test_sigterm_kills_ytdlp_and_removes_cookie_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            runtime = root / "runtime"
            config = root / "config" / "omarchy-transcript"
            for path in (bin_dir, runtime, config):
                path.mkdir(parents=True)
            pid_file = root / "ytdlp.pid"
            fake = bin_dir / "yt-dlp"
            fake.write_text(f'#!/bin/sh\necho $$ > "{pid_file}"\nexec sleep 30\n')
            fake.chmod(0o755)
            cookies = config / "cookies.txt"
            cookies.write_text("# Netscape HTTP Cookie File\n")
            cookies.chmod(0o600)

            env = {
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "HOME": str(root),
                "XDG_RUNTIME_DIR": str(runtime),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_DATA_HOME": str(root / "data"),
            }
            proc = subprocess.Popen(
                [sys.executable, str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env
            )
            child = 0
            try:
                request = {"action": "tracks", "url": "https://youtu.be/dQw4w9WgXcQ"}
                proc.stdin.write(json.dumps(request).encode())
                proc.stdin.close()
                deadline = time.monotonic() + 10
                while not (pid_file.is_file() and pid_file.read_text().strip()):
                    self.assertLess(time.monotonic(), deadline, "fake yt-dlp never started")
                    time.sleep(0.02)
                child = int(pid_file.read_text())
                self.assertEqual(len(list(runtime.rglob("cookies.txt"))), 1)

                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=10)

                self.assertFalse(_alive(child))
                self.assertEqual(list(runtime.rglob("cookies.txt")), [])
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()
                if child and _alive(child):
                    os.kill(child, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
