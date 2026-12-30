#!/usr/bin/env python3
"""Offline security tests for cookie discovery, validation, and private staging."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import transcript  # noqa: E402


VIDEO_ID = "dQw4w9WgXcQ"
SECRET_COOKIE_TOKEN = "SECRET_YT_SESSION_VALUE_DO_NOT_LEAK_9f8e7d"
SAMPLE_COOKIES = (
    "# Netscape HTTP Cookie File\n"
    f".youtube.com\tTRUE\t/\tTRUE\t0\tSID\t{SECRET_COOKIE_TOKEN}\n"
)


class TestCookieSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.xdg_config = self.root / "xdg_config"
        self.storage = transcript.Storage(
            data_dir=self.root / "data",
            runtime_dir=self.root / "runtime",
            config_dir=self.root / "config",
        )
        self.env_patch = mock.patch.dict(
            os.environ,
            {"XDG_CONFIG_HOME": str(self.xdg_config)},
            clear=False,
        )
        self.env_patch.start()
        self._orig_env_cookies = os.environ.pop("OMARCHY_TRANSCRIPT_COOKIES", None)

    def tearDown(self) -> None:
        if self._orig_env_cookies is not None:
            os.environ["OMARCHY_TRANSCRIPT_COOKIES"] = self._orig_env_cookies
        else:
            os.environ.pop("OMARCHY_TRANSCRIPT_COOKIES", None)
        self.env_patch.stop()
        self.tmp.cleanup()

    def _write_cookies(self, path: Path, content: str = SAMPLE_COOKIES, mode: int = 0o600) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        path.chmod(mode)
        return path

    def test_missing_candidates_return_none(self) -> None:
        with self.storage.prepared_cookies_file() as staged:
            self.assertIsNone(staged)
        self.assertFalse(self.storage.runtime_dir.exists())

    def test_missing_env_candidate_skipped_for_valid_fallback(self) -> None:
        os.environ["OMARCHY_TRANSCRIPT_COOKIES"] = str(self.root / "does-not-exist.txt")
        fallback = self._write_cookies(self.storage.config_dir / "cookies.txt", mode=0o600)

        with self.storage.prepared_cookies_file() as staged:
            self.assertIsNotNone(staged)
            assert staged is not None
            self.assertNotEqual(staged, fallback)
            self.assertEqual(staged.read_text(encoding="utf-8"), SAMPLE_COOKIES)

    def test_valid_file_staged_in_private_runtime_copy_and_cleaned_up(self) -> None:
        cookies_path = self._write_cookies(self.storage.config_dir / "cookies.txt", mode=0o600)

        with self.storage.prepared_cookies_file() as staged:
            self.assertIsNotNone(staged)
            assert staged is not None
            self.assertNotEqual(staged, cookies_path)
            self.assertTrue(staged.is_relative_to(self.storage.runtime_dir))
            self.assertEqual(stat.S_IMODE(self.storage.runtime_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(staged.parent.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
            self.assertEqual(staged.read_text(encoding="utf-8"), SAMPLE_COOKIES)

            # Mutating the staged copy must not touch the user's cookie file.
            staged.write_text("# modified by yt-dlp\n", encoding="utf-8")

        self.assertFalse(staged.exists())
        self.assertFalse(staged.parent.exists())
        self.assertEqual(list(self.storage.runtime_dir.iterdir()), [])
        self.assertEqual(cookies_path.read_text(encoding="utf-8"), SAMPLE_COOKIES)

    def test_owner_readonly_0400_and_empty_file_accepted(self) -> None:
        cookies_path = self._write_cookies(self.storage.config_dir / "cookies.txt", content="", mode=0o400)
        try:
            with self.storage.prepared_cookies_file() as staged:
                self.assertIsNotNone(staged)
                assert staged is not None
                self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
                self.assertEqual(staged.read_bytes(), b"")
            self.assertFalse(staged.exists())
        finally:
            cookies_path.chmod(0o600)

    def test_symlink_rejected_and_does_not_fall_back(self) -> None:
        target = self._write_cookies(self.root / "real_cookies.txt", mode=0o600)
        self._write_cookies(self.storage.data_dir / "cookies.txt", mode=0o600)

        self.storage.config_dir.mkdir(parents=True, exist_ok=True)
        link_path = self.storage.config_dir / "cookies.txt"
        link_path.symlink_to(target)

        with self.assertRaises(transcript.BackendError) as ctx:
            with self.storage.prepared_cookies_file():
                pass

        msg = str(ctx.exception)
        self.assertIn(str(link_path), msg)
        self.assertIn("symlink", msg.lower())
        self.assertNotIn(SECRET_COOKIE_TOKEN, msg)

    def test_dangling_symlink_rejected_not_skipped(self) -> None:
        self._write_cookies(self.storage.data_dir / "cookies.txt", mode=0o600)

        self.storage.config_dir.mkdir(parents=True, exist_ok=True)
        dangling = self.storage.config_dir / "cookies.txt"
        dangling.symlink_to(self.root / "nonexistent-target.txt")

        with self.assertRaises(transcript.BackendError) as ctx:
            with self.storage.prepared_cookies_file():
                pass

        msg = str(ctx.exception)
        self.assertIn(str(dangling), msg)
        self.assertIn("symlink", msg.lower())

    def test_permissive_modes_rejected(self) -> None:
        for mode in (0o644, 0o640, 0o604, 0o660, 0o666):
            with self.subTest(mode=oct(mode)):
                cookies_path = self._write_cookies(
                    self.storage.config_dir / "cookies.txt",
                    mode=mode,
                )
                with self.assertRaises(transcript.BackendError) as ctx:
                    with self.storage.prepared_cookies_file():
                        pass

                msg = str(ctx.exception)
                self.assertIn(str(cookies_path), msg)
                self.assertIn("chmod 600", msg)
                self.assertNotIn(SECRET_COOKIE_TOKEN, msg)

    def test_foreign_owner_rejected_via_fstat(self) -> None:
        cookies_path = self._write_cookies(self.storage.config_dir / "cookies.txt", mode=0o600)
        real_fstat = os.fstat
        foreign_uid = os.geteuid() + 1

        def fake_fstat(fd: int) -> os.stat_result:
            st = real_fstat(fd)
            return os.stat_result(
                (
                    st.st_mode,
                    st.st_ino,
                    st.st_dev,
                    st.st_nlink,
                    foreign_uid,
                    st.st_gid,
                    st.st_size,
                    st.st_atime,
                    st.st_mtime,
                    st.st_ctime,
                )
            )

        with (
            mock.patch("os.fstat", side_effect=fake_fstat) as mock_fstat,
            mock.patch.object(Path, "stat", side_effect=AssertionError("must validate via fstat, not path stat")),
        ):
            with self.assertRaises(transcript.BackendError) as ctx:
                with self.storage.prepared_cookies_file():
                    pass

        self.assertGreaterEqual(mock_fstat.call_count, 1)
        msg = str(ctx.exception)
        self.assertIn(str(cookies_path), msg)
        self.assertIn("owner", msg.lower().replace("owned", "owner"))
        self.assertNotIn(SECRET_COOKIE_TOKEN, msg)

    def test_directory_candidate_rejected(self) -> None:
        dir_candidate = self.storage.config_dir / "cookies.txt"
        dir_candidate.mkdir(parents=True, exist_ok=True)
        dir_candidate.chmod(0o700)

        with self.assertRaises(transcript.BackendError) as ctx:
            with self.storage.prepared_cookies_file():
                pass

        msg = str(ctx.exception)
        self.assertIn(str(dir_candidate), msg)
        self.assertIn("regular file", msg.lower())

    def test_fifo_candidate_rejected_without_blocking(self) -> None:
        self.storage.config_dir.mkdir(parents=True, exist_ok=True)
        fifo_path = self.storage.config_dir / "cookies.txt"
        os.mkfifo(fifo_path, 0o600)

        with self.assertRaises(transcript.BackendError) as ctx:
            with self.storage.prepared_cookies_file():
                pass

        msg = str(ctx.exception)
        self.assertIn(str(fifo_path), msg)
        self.assertIn("regular file", msg.lower())

    def test_oversized_cookie_file_rejected_by_fstat_and_bounded_read(self) -> None:
        cookies_path = self._write_cookies(
            self.storage.config_dir / "cookies.txt",
            content="A" * 128 + SECRET_COOKIE_TOKEN,
            mode=0o600,
        )

        # Case 1: fast rejection via st_size
        with mock.patch.object(transcript, "MAX_COOKIES_BYTES", 64):
            with self.assertRaises(transcript.BackendError) as ctx:
                with self.storage.prepared_cookies_file():
                    pass
        msg = str(ctx.exception)
        self.assertIn(str(cookies_path), msg)
        self.assertIn("too large", msg.lower())
        self.assertNotIn(SECRET_COOKIE_TOKEN, msg)

        # Case 2: file reports small st_size in fstat but yields more bytes on read
        real_fstat = os.fstat

        def small_size_fstat(fd: int) -> os.stat_result:
            st = real_fstat(fd)
            return os.stat_result(
                (
                    st.st_mode,
                    st.st_ino,
                    st.st_dev,
                    st.st_nlink,
                    st.st_uid,
                    st.st_gid,
                    10,
                    st.st_atime,
                    st.st_mtime,
                    st.st_ctime,
                )
            )

        with (
            mock.patch.object(transcript, "MAX_COOKIES_BYTES", 64),
            mock.patch("os.fstat", side_effect=small_size_fstat),
        ):
            with self.assertRaises(transcript.BackendError) as ctx:
                with self.storage.prepared_cookies_file():
                    pass
        msg2 = str(ctx.exception)
        self.assertIn(str(cookies_path), msg2)
        self.assertIn("too large", msg2.lower())
        self.assertNotIn(SECRET_COOKIE_TOKEN, msg2)

    @unittest.skipIf(os.geteuid() == 0, "root ignores chmod 000 read checks")
    def test_unreadable_cookie_file_rejected_not_skipped(self) -> None:
        self._write_cookies(self.storage.data_dir / "cookies.txt", mode=0o600)
        unreadable = self._write_cookies(self.storage.config_dir / "cookies.txt", mode=0o000)
        try:
            with self.assertRaises(transcript.BackendError) as ctx:
                with self.storage.prepared_cookies_file():
                    pass
            msg = str(ctx.exception)
            self.assertIn(str(unreadable), msg)
            self.assertIn("chmod 600", msg)
            self.assertNotIn(SECRET_COOKIE_TOKEN, msg)
        finally:
            unreadable.chmod(0o600)

    def test_ytdlp_fetch_info_uses_temp_copy_and_cleans_up_on_success_and_errors(self) -> None:
        cookies_path = self._write_cookies(self.storage.config_dir / "cookies.txt", mode=0o600)
        client = transcript.YtDlpClient(self.storage, timeout=2)
        seen_paths: list[Path] = []

        def fake_run_ok(cmd, **_kwargs):
            idx = cmd.index("--cookies")
            passed = Path(cmd[idx + 1])
            seen_paths.append(passed)
            self.assertNotEqual(passed, cookies_path)
            self.assertTrue(passed.is_relative_to(self.storage.runtime_dir))
            self.assertEqual(stat.S_IMODE(passed.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(passed.parent.stat().st_mode), 0o700)
            self.assertEqual(passed.read_text(encoding="utf-8"), SAMPLE_COOKIES)
            # Simulate yt-dlp updating the cookie file it received.
            passed.write_text("# updated by yt-dlp\n", encoding="utf-8")
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=0,
                stdout=json.dumps({"id": VIDEO_ID, "title": "Ok"}).encode("utf-8"),
                stderr=b"",
            )

        with mock.patch("transcript._run_bounded_process", side_effect=fake_run_ok):
            info = client.fetch_info(VIDEO_ID)
        self.assertEqual(info["id"], VIDEO_ID)
        self.assertEqual(len(seen_paths), 1)
        self.assertFalse(seen_paths[0].exists())
        self.assertFalse(seen_paths[0].parent.exists())
        self.assertEqual(cookies_path.read_text(encoding="utf-8"), SAMPLE_COOKIES)

        # Error exit from yt-dlp still removes the temp copy
        def fake_run_fail(cmd, **_kwargs):
            passed = Path(cmd[cmd.index("--cookies") + 1])
            seen_paths.append(passed)
            self.assertTrue(passed.is_file())
            return subprocess.CompletedProcess(args=cmd, returncode=1, stdout=b"", stderr=b"ERROR: boom\n")

        with mock.patch("transcript._run_bounded_process", side_effect=fake_run_fail):
            with self.assertRaises(transcript.BackendError):
                client.fetch_info(VIDEO_ID)
        self.assertFalse(seen_paths[-1].exists())
        self.assertFalse(seen_paths[-1].parent.exists())

        # Timeout from yt-dlp still removes the temp copy
        def fake_run_timeout(cmd, **_kwargs):
            passed = Path(cmd[cmd.index("--cookies") + 1])
            seen_paths.append(passed)
            self.assertTrue(passed.is_file())
            raise transcript._ProcessTimeoutError()

        with mock.patch("transcript._run_bounded_process", side_effect=fake_run_timeout):
            with self.assertRaises(transcript.BackendError) as ctx:
                client.fetch_info(VIDEO_ID)
        self.assertIn("timed out", str(ctx.exception))
        self.assertFalse(seen_paths[-1].exists())
        self.assertFalse(seen_paths[-1].parent.exists())
        self.assertEqual(list(self.storage.runtime_dir.iterdir()), [])

    def test_ytdlp_subtitle_cli_fallback_uses_temp_copy_and_cleans_up(self) -> None:
        cookies_path = self._write_cookies(self.storage.config_dir / "cookies.txt", mode=0o600)
        client = transcript.YtDlpClient(self.storage, timeout=2)
        track = {"raw_key": "en", "kind": "manual", "ext": "json3", "url": "https://invalid.local/sub"}
        seen_paths: list[Path] = []

        def fake_run_sub(cmd, **_kwargs):
            passed = Path(cmd[cmd.index("--cookies") + 1])
            seen_paths.append(passed)
            self.assertNotEqual(passed, cookies_path)
            self.assertEqual(stat.S_IMODE(passed.stat().st_mode), 0o600)
            out_prefix = cmd[cmd.index("-o") + 1]
            Path(f"{out_prefix}.en.json3").write_text('{"events":[]}', encoding="utf-8")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=b"", stderr=b"")

        with mock.patch("transcript._run_bounded_process", side_effect=fake_run_sub):
            data, ext = client._download_subtitle_via_cli(VIDEO_ID, track)
        self.assertEqual(ext, "json3")
        self.assertEqual(data, b'{"events":[]}')
        self.assertFalse(seen_paths[0].exists())
        self.assertFalse(seen_paths[0].parent.exists())

        def fake_run_sub_timeout(cmd, **_kwargs):
            passed = Path(cmd[cmd.index("--cookies") + 1])
            seen_paths.append(passed)
            raise transcript._ProcessTimeoutError()

        with mock.patch("transcript._run_bounded_process", side_effect=fake_run_sub_timeout):
            with self.assertRaises(transcript.BackendError):
                client._download_subtitle_via_cli(VIDEO_ID, track)
        self.assertFalse(seen_paths[-1].exists())
        self.assertFalse(seen_paths[-1].parent.exists())
        self.assertEqual(list(self.storage.runtime_dir.iterdir()), [])

    def test_unsafe_cookies_abort_before_invoking_ytdlp(self) -> None:
        self._write_cookies(self.storage.config_dir / "cookies.txt", mode=0o644)
        client = transcript.YtDlpClient(self.storage)

        with mock.patch("transcript._run_bounded_process", side_effect=AssertionError("yt-dlp must not be invoked")):
            with self.assertRaises(transcript.BackendError) as ctx:
                client.fetch_info(VIDEO_ID)
        self.assertIn("chmod 600", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
