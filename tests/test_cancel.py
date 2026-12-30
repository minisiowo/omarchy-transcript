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

    def test_sigterm_during_popen_startup_still_kills_and_reaps_child(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            child_pid_file = root / "startup_child.pid"
            harness = (
                "import os, signal, subprocess, sys\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
                "import transcript\n"
                "signal.signal(signal.SIGTERM, transcript._exit_on_termination)\n"
                "real_popen = subprocess.Popen\n"
                "def racing_popen(*args, **kwargs):\n"
                "    p = real_popen(*args, **kwargs)\n"
                f"    Path({str(child_pid_file)!r}).write_text(str(p.pid), encoding='utf-8')\n"
                "    os.kill(os.getpid(), signal.SIGTERM)\n"
                "    return p\n"
                "subprocess.Popen = racing_popen\n"
                "transcript._run_bounded_process(\n"
                "    [sys.executable, '-c', 'import time; time.sleep(30)'],\n"
                "    timeout=10,\n"
                "    max_stdout_bytes=1024,\n"
                "    max_stderr_bytes=1024,\n"
                ")\n"
            )
            proc = subprocess.run(
                [sys.executable, "-W", "error", "-c", harness],
                capture_output=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(
                proc.returncode,
                128 + signal.SIGTERM,
                msg=proc.stderr.decode("utf-8", errors="replace"),
            )
            self.assertTrue(child_pid_file.is_file(), "Child was never spawned")
            child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            try:
                deadline = time.monotonic() + 2.0
                while _alive(child_pid) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(
                    _alive(child_pid),
                    "Child spawned during Popen must be killed if SIGTERM arrives before Popen returns",
                )
            finally:
                if _alive(child_pid):
                    os.kill(child_pid, signal.SIGKILL)

    def test_bounded_child_does_not_inherit_blocked_signal_mask(self) -> None:
        sys.path.insert(0, str(SCRIPT.parent))
        import transcript  # noqa: E402

        res = transcript._run_bounded_process(
            [
                sys.executable,
                "-c",
                "import json, signal; print(json.dumps(sorted(int(s) for s in signal.pthread_sigmask(signal.SIG_BLOCK, set()))))",
            ],
            timeout=5,
            max_stdout_bytes=4096,
            max_stderr_bytes=4096,
        )
        self.assertEqual(res.returncode, 0)
        blocked = set(json.loads(res.stdout.decode("utf-8")))
        self.assertNotIn(int(signal.SIGTERM), blocked)
        self.assertNotIn(int(signal.SIGHUP), blocked)

        # Confirm child actually terminates on SIGTERM (not blocked or ignored)
        res_term = transcript._run_bounded_process(
            [
                sys.executable,
                "-c",
                "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
            ],
            timeout=5,
            max_stdout_bytes=4096,
            max_stderr_bytes=4096,
        )
        self.assertEqual(res_term.returncode, -signal.SIGTERM)


if __name__ == "__main__":
    unittest.main()
