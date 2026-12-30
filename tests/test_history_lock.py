#!/usr/bin/env python3
"""Multi-process concurrency and lock-safety tests for Storage history locking."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import shutil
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


def _make_record(entry_id: str, title: str | None = None) -> dict:
    title_text = title or f"Video {entry_id}"
    return {
        "id": entry_id,
        "video_id": VIDEO_ID,
        "url": CANONICAL_URL,
        "title": title_text,
        "channel": "Test Channel",
        "language": "en",
        "duration": "1:00",
        "captions": "Manual (original)",
        "date": "2026-01-01T00:00:00Z",
        "segments": [{"start_ms": 0, "duration_ms": 1000, "text": f"Body for {entry_id}."}],
        "markdown": f"# {title_text}\n\n## Transcript\n\nBody for {entry_id}.\n",
    }


def _probe_lock_held(lock_path: Path) -> bool:
    """Return True if any exclusive or shared flock blocks LOCK_EX on lock_path."""
    if not lock_path.exists():
        return False
    fd = os.open(str(lock_path), os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _spawn_lock_holder(lock_path: Path, *, shared: bool = False, hold_seconds: float | None = None) -> subprocess.Popen:
    lock_flag = "LOCK_SH" if shared else "LOCK_EX"
    if hold_seconds is None:
        wait_code = "sys.stdin.read()"
    else:
        wait_code = f"time.sleep({hold_seconds!r})"
    code = (
        "import fcntl, os, sys, time\n"
        f"fd = os.open({str(lock_path)!r}, os.O_RDWR | os.O_CREAT, 0o600)\n"
        f"fcntl.flock(fd, fcntl.{lock_flag})\n"
        "sys.stdout.write('LOCKED\\n')\n"
        "sys.stdout.flush()\n"
        f"{wait_code}\n"
        "fcntl.flock(fd, fcntl.LOCK_UN)\n"
        "os.close(fd)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    ready = proc.stdout.readline().strip() if proc.stdout else ""
    if ready != "LOCKED":
        stderr = proc.stderr.read() if proc.stderr else ""
        proc.kill()
        proc.wait(timeout=5)
        raise RuntimeError(f"Lock holder failed to start: {stderr!r}")
    return proc


def _stop_lock_holder(proc: subprocess.Popen) -> None:
    if proc.stdin and not proc.stdin.closed:
        proc.stdin.close()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream and not stream.closed:
                stream.close()


class TestHistoryLockSafetyAndTimeout(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage = transcript.Storage(
            data_dir=self.root / "data",
            runtime_dir=self.root / "runtime",
            config_dir=self.root / "config",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_default_lock_timeout_below_qml_aux_timeout(self) -> None:
        self.assertGreater(transcript.STORAGE_LOCK_TIMEOUT_SECONDS, 0)
        self.assertLessEqual(transcript.STORAGE_LOCK_TIMEOUT_SECONDS, 5.0)

    def test_lock_file_is_private_0600_and_rejects_symlinks_and_special_files(self) -> None:
        old_umask = os.umask(0o000)
        try:
            self.storage.save_result(_make_record("entry_perm_1"), limit=5)
        finally:
            os.umask(old_umask)

        self.assertTrue(self.storage.lock_path.is_file())
        self.assertEqual(stat.S_IMODE(self.storage.lock_path.lstat().st_mode), 0o600)

        # Even if permissions are loosened externally, next lock acquisition tightens them back to 0600.
        os.chmod(self.storage.lock_path, 0o644)
        self.storage.save_result(_make_record("entry_perm_2"), limit=5)
        self.assertEqual(stat.S_IMODE(self.storage.lock_path.lstat().st_mode), 0o600)

        # Replace lock path with symlink to an existing external file -> rejected by O_NOFOLLOW.
        outside = self.root / "outside.txt"
        outside.write_text("untouched", encoding="utf-8")
        self.storage.lock_path.unlink()
        self.storage.lock_path.symlink_to(outside)

        for op in (
            lambda: self.storage.save_result(_make_record("entry_sym"), limit=5),
            lambda: self.storage.save_result(_make_record("entry_sym0"), limit=0),
            lambda: self.storage.delete_entry("entry_perm_1"),
            lambda: self.storage.clear_history(),
            lambda: self.storage.list_history(5),
            lambda: self.storage.load_entry("entry_perm_1"),
        ):
            with self.assertRaises(transcript.BackendError) as ctx:
                op()
            self.assertIn("symbolic link", str(ctx.exception).lower())
        self.assertEqual(outside.read_text(encoding="utf-8"), "untouched")

        # Dangling symlink must also be rejected without creating the target.
        dangling_target = self.root / "must_not_be_created"
        self.storage.lock_path.unlink()
        self.storage.lock_path.symlink_to(dangling_target)
        with self.assertRaises(transcript.BackendError):
            self.storage.save_result(_make_record("entry_dangling"), limit=5)
        self.assertFalse(dangling_target.exists())

        # FIFO (non-regular file) must fail cleanly without blocking.
        self.storage.lock_path.unlink()
        os.mkfifo(self.storage.lock_path, 0o600)
        with self.assertRaises(transcript.BackendError) as ctx:
            self.storage.save_result(_make_record("entry_fifo"), limit=5)
        self.assertIn("regular file", str(ctx.exception).lower())

        # Directory at lock path must fail cleanly.
        self.storage.lock_path.unlink()
        self.storage.lock_path.mkdir(mode=0o700)
        with self.assertRaises(transcript.BackendError):
            self.storage.save_result(_make_record("entry_dir"), limit=5)

    def test_lock_timeout_and_wait_recovery(self) -> None:
        self.storage.save_result(_make_record("seeded_1"), limit=5)

        short_storage = transcript.Storage(
            data_dir=self.storage.data_dir,
            runtime_dir=self.storage.runtime_dir,
            config_dir=self.storage.config_dir,
            lock_timeout=0.15,
        )

        holder = _spawn_lock_holder(self.storage.lock_path, shared=False)
        try:
            ops = [
                ("save_history", lambda: short_storage.save_result(_make_record("blocked_1"), limit=5)),
                ("save_limit_zero", lambda: short_storage.save_result(_make_record("blocked_0"), limit=0)),
                ("delete", lambda: short_storage.delete_entry("seeded_1")),
                ("clear", lambda: short_storage.clear_history()),
                ("list_history", lambda: short_storage.list_history(5)),
                ("load_entry", lambda: short_storage.load_entry("seeded_1")),
            ]
            for name, op in ops:
                with self.subTest(op=name):
                    start = time.monotonic()
                    with self.assertRaises(transcript.BackendError) as ctx:
                        op()
                    elapsed = time.monotonic() - start
                    self.assertIn("timed out", str(ctx.exception).lower())
                    self.assertGreaterEqual(elapsed, 0.12)
                    self.assertLess(elapsed, 1.5)
        finally:
            _stop_lock_holder(holder)

        # Once released, waiting caller with generous timeout succeeds after brief contention.
        brief_holder = _spawn_lock_holder(self.storage.lock_path, shared=False, hold_seconds=0.15)
        try:
            waiting_storage = transcript.Storage(
                data_dir=self.storage.data_dir,
                runtime_dir=self.storage.runtime_dir,
                config_dir=self.storage.config_dir,
                lock_timeout=2.0,
            )
            saved_id = waiting_storage.save_result(_make_record("after_wait"), limit=5)
            self.assertEqual(saved_id, "after_wait")
        finally:
            _stop_lock_holder(brief_holder)

        ids = [item["id"] for item in self.storage.list_history(10)]
        self.assertEqual(ids, ["after_wait", "seeded_1"])

    def test_readers_take_shared_lock_and_do_not_block_each_other(self) -> None:
        self.storage.save_result(_make_record("shared_1"), limit=5)
        holder = _spawn_lock_holder(self.storage.lock_path, shared=True)
        try:
            reader_storage = transcript.Storage(
                data_dir=self.storage.data_dir,
                runtime_dir=self.storage.runtime_dir,
                config_dir=self.storage.config_dir,
                lock_timeout=0.15,
            )
            items = reader_storage.list_history(5)
            self.assertEqual([item["id"] for item in items], ["shared_1"])
            loaded = reader_storage.load_entry("shared_1")
            self.assertEqual(loaded["id"], "shared_1")

            # Writers still block against a shared lock holder and time out cleanly.
            with self.assertRaises(transcript.BackendError) as ctx:
                reader_storage.save_result(_make_record("blocked_by_reader"), limit=5)
            self.assertIn("timed out", str(ctx.exception).lower())
        finally:
            _stop_lock_holder(holder)

    def test_lock_held_only_around_storage_never_during_network_or_clipboard(self) -> None:
        observed: dict[str, list[bool]] = {
            "fetch_info": [],
            "download_subtitle": [],
            "clipboard_read": [],
            "clipboard_write": [],
            "save_result_index": [],
            "save_limit_zero": [],
            "delete_entry_index": [],
            "clear_history_index": [],
        }

        # Ensure lock file exists before probing so _probe_lock_held actively tests flock.
        self.storage.save_result(_make_record("pre_probe"), limit=5)

        class ProbingClipboard:
            def __init__(self, initial: str) -> None:
                self.text = initial

            def read_text(self, allow_empty_error: bool = True) -> str:
                observed["clipboard_read"].append(_probe_lock_held(self_outer.storage.lock_path))
                return self.text

            def write_text(self, text: str) -> None:
                observed["clipboard_write"].append(_probe_lock_held(self_outer.storage.lock_path))
                self.text = text

        self_outer = self
        sub_url = "https://www.youtube.com/api/timedtext?lang=en"
        info = {
            "id": VIDEO_ID,
            "title": "Probe Video",
            "channel": "Probe Channel",
            "duration": 60,
            "language": "en",
            "subtitles": {"en": [{"ext": "json3", "url": sub_url, "name": "English"}]},
            "automatic_captions": {},
        }
        sub_bytes = json.dumps(
            {"events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Hello."}]}]}
        ).encode("utf-8")

        class ProbingClient:
            def fetch_info(self, video_id: str) -> dict:
                observed["fetch_info"].append(_probe_lock_held(self_outer.storage.lock_path))
                return info

            def download_subtitle(self, video_id: str, track: dict) -> tuple[bytes, str]:
                observed["download_subtitle"].append(_probe_lock_held(self_outer.storage.lock_path))
                return sub_bytes, "json3"

        orig_save_index = self.storage._save_index
        orig_save_latest = self.storage._save_latest_unlocked

        current_stage = {"name": "save_result_index"}

        def wrapped_save_index(items):
            observed[current_stage["name"]].append(_probe_lock_held(self.storage.lock_path))
            return orig_save_index(items)

        def wrapped_save_latest(record):
            if current_stage["name"] == "save_limit_zero":
                observed["save_limit_zero"].append(_probe_lock_held(self.storage.lock_path))
            return orig_save_latest(record)

        cb = ProbingClipboard(CANONICAL_URL)
        client = ProbingClient()
        with (
            mock.patch.object(self.storage, "_save_index", side_effect=wrapped_save_index),
            mock.patch.object(self.storage, "_save_latest_unlocked", side_effect=wrapped_save_latest),
        ):
            res = transcript.handle_request(
                {"action": "quick", "limit": 5},
                clipboard=cb,
                storage=self.storage,
                client=client,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["copied"])

            # Copy must not hold the lock during clipboard.write_text.
            copy_res = transcript.handle_request(
                {"action": "copy", "id": res["id"]},
                clipboard=cb,
                storage=self.storage,
            )
            self.assertTrue(copy_res["ok"])

            current_stage["name"] = "save_limit_zero"
            self.storage.save_result(_make_record("limit_zero_rec"), limit=0)

            current_stage["name"] = "delete_entry_index"
            self.storage.delete_entry(res["id"])

            current_stage["name"] = "clear_history_index"
            self.storage.clear_history()

        self.assertEqual(observed["fetch_info"], [False])
        self.assertEqual(observed["download_subtitle"], [False])
        self.assertTrue(observed["clipboard_read"] and all(v is False for v in observed["clipboard_read"]))
        self.assertTrue(observed["clipboard_write"] and all(v is False for v in observed["clipboard_write"]))
        self.assertEqual(observed["save_result_index"], [True])
        self.assertEqual(observed["save_limit_zero"], [True])
        self.assertEqual(observed["delete_entry_index"], [True])
        self.assertEqual(observed["clear_history_index"], [True])


class TestMultiProcessHistoryConcurrency(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "data"
        self.runtime_dir = self.root / "runtime"
        self.config_dir = self.root / "config"
        self.storage = transcript.Storage(
            data_dir=self.data_dir,
            runtime_dir=self.runtime_dir,
            config_dir=self.config_dir,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _spawn_worker(self, code: str, env_extra: dict[str, str] | None = None) -> subprocess.Popen:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(REPO_ROOT)
        if env_extra:
            env.update(env_extra)
        return subprocess.Popen(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

    def test_multiprocess_concurrent_saves_and_deletes_stay_consistent(self) -> None:
        """Real multi-process contention: saves and deletes never drop entries or restore deleted ones."""
        seed_count = 24
        seed_ids = [f"1700000000{i:03d}_{VIDEO_ID}_{i:06x}" for i in range(seed_count)]
        for sid in seed_ids:
            self.storage.save_result(_make_record(sid, title=f"Seed {sid}"), limit=200)

        gate = self.root / "start.gate"
        writer_count = 4
        writes_per_writer = 12
        expected_saved_ids: list[str] = []

        worker_procs: list[tuple[str, subprocess.Popen]] = []

        writer_code = """
import os, time
from pathlib import Path
import transcript

gate = Path(os.environ["TEST_GATE"])
storage = transcript.Storage(
    data_dir=Path(os.environ["TEST_DATA_DIR"]),
    runtime_dir=Path(os.environ["TEST_RUNTIME_DIR"]),
    config_dir=Path(os.environ["TEST_CONFIG_DIR"]),
    lock_timeout=5.0,
)
writer_idx = int(os.environ["TEST_WRITER_IDX"])
count = int(os.environ["TEST_COUNT"])
video_id = os.environ["TEST_VIDEO_ID"]

while not gate.exists():
    time.sleep(0.002)

for i in range(count):
    eid = f"1710000{writer_idx:02d}{i:04d}_{video_id}_{writer_idx:02x}{i:04x}"
    record = {
        "id": eid,
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": f"Writer {writer_idx} Item {i}",
        "channel": "Worker Channel",
        "language": "en",
        "duration": "1:00",
        "captions": "Manual (original)",
        "date": "2026-01-01T00:00:00Z",
        "segments": [{"start_ms": 0, "duration_ms": 1000, "text": f"text {eid}"}],
        "markdown": f"# {eid}\\n\\n## Transcript\\n\\ntext {eid}\\n",
    }
    storage.save_result(record, limit=200)
"""

        deleter_code = """
import json, os, time
from pathlib import Path
import transcript

gate = Path(os.environ["TEST_GATE"])
storage = transcript.Storage(
    data_dir=Path(os.environ["TEST_DATA_DIR"]),
    runtime_dir=Path(os.environ["TEST_RUNTIME_DIR"]),
    config_dir=Path(os.environ["TEST_CONFIG_DIR"]),
    lock_timeout=5.0,
)
targets = json.loads(os.environ["TEST_TARGETS"])

while not gate.exists():
    time.sleep(0.002)

for eid in targets:
    storage.delete_entry(eid)
"""

        reader_code = """
import os, time
from pathlib import Path
import transcript

gate = Path(os.environ["TEST_GATE"])
storage = transcript.Storage(
    data_dir=Path(os.environ["TEST_DATA_DIR"]),
    runtime_dir=Path(os.environ["TEST_RUNTIME_DIR"]),
    config_dir=Path(os.environ["TEST_CONFIG_DIR"]),
    lock_timeout=5.0,
)

while not gate.exists():
    time.sleep(0.002)

for _ in range(40):
    items = storage.list_history(200)
    ids = [item["id"] for item in items]
    assert len(ids) == len(set(ids)), f"duplicate ids observed: {ids}"
    time.sleep(0.005)
"""

        common_env = {
            "TEST_GATE": str(gate),
            "TEST_DATA_DIR": str(self.data_dir),
            "TEST_RUNTIME_DIR": str(self.runtime_dir),
            "TEST_CONFIG_DIR": str(self.config_dir),
            "TEST_VIDEO_ID": VIDEO_ID,
        }

        for w in range(writer_count):
            for i in range(writes_per_writer):
                expected_saved_ids.append(f"1710000{w:02d}{i:04d}_{VIDEO_ID}_{w:02x}{i:04x}")
            env = {**common_env, "TEST_WRITER_IDX": str(w), "TEST_COUNT": str(writes_per_writer)}
            worker_procs.append((f"writer-{w}", self._spawn_worker(writer_code, env)))

        mid = seed_count // 2
        for d_idx, chunk in enumerate((seed_ids[:mid], seed_ids[mid:])):
            env = {**common_env, "TEST_TARGETS": json.dumps(chunk)}
            worker_procs.append((f"deleter-{d_idx}", self._spawn_worker(deleter_code, env)))

        worker_procs.append(("reader", self._spawn_worker(reader_code, common_env)))

        # Release all processes simultaneously.
        time.sleep(0.1)
        gate.write_text("go", encoding="utf-8")

        failures: list[str] = []
        for name, proc in worker_procs:
            stdout, stderr = proc.communicate(timeout=20)
            if proc.returncode != 0:
                failures.append(f"{name} exited {proc.returncode}:\nstdout={stdout}\nstderr={stderr}")

        self.assertEqual(failures, [], "\n".join(failures))

        index_items = json.loads(self.storage.index_path.read_text(encoding="utf-8"))
        index_ids = [item["id"] for item in index_items]
        self.assertEqual(len(index_ids), len(set(index_ids)), "Duplicate entry IDs in index.json")

        disk_ids = {p.stem for p in self.storage.entries_dir.glob("*.json")}
        index_id_set = set(index_ids)

        # Index and on-disk entry files must match exactly.
        self.assertEqual(index_id_set, disk_ids)

        # Every newly saved entry must be present; every deleted seed entry must be gone.
        expected_set = set(expected_saved_ids)
        seed_set = set(seed_ids)
        self.assertEqual(index_id_set, expected_set)
        self.assertTrue(index_id_set.isdisjoint(seed_set))

        # Every indexed entry must load cleanly with matching ID.
        for eid in index_ids:
            loaded = self.storage.load_entry(eid)
            self.assertEqual(loaded["id"], eid)

    def test_multiprocess_eviction_clear_and_limit_zero_stay_consistent(self) -> None:
        """Concurrent eviction (limit=5), limit=0 saves, deletes, and clears leave consistent state."""
        gate = self.root / "evict.gate"
        common_env = {
            "TEST_GATE": str(gate),
            "TEST_DATA_DIR": str(self.data_dir),
            "TEST_RUNTIME_DIR": str(self.runtime_dir),
            "TEST_CONFIG_DIR": str(self.config_dir),
            "TEST_VIDEO_ID": VIDEO_ID,
        }

        evict_writer_code = """
import os, time
from pathlib import Path
import transcript

gate = Path(os.environ["TEST_GATE"])
storage = transcript.Storage(
    data_dir=Path(os.environ["TEST_DATA_DIR"]),
    runtime_dir=Path(os.environ["TEST_RUNTIME_DIR"]),
    config_dir=Path(os.environ["TEST_CONFIG_DIR"]),
    lock_timeout=5.0,
)
writer_idx = int(os.environ["TEST_WRITER_IDX"])
limit = int(os.environ["TEST_LIMIT"])
video_id = os.environ["TEST_VIDEO_ID"]

while not gate.exists():
    time.sleep(0.002)

for i in range(15):
    eid = f"1720000{writer_idx:02d}{i:04d}_{video_id}_{writer_idx:02x}{i:04x}"
    record = {
        "id": eid,
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": f"Evict {writer_idx}-{i}",
        "channel": "Worker Channel",
        "language": "en",
        "duration": "1:00",
        "captions": "Manual (original)",
        "date": "2026-01-01T00:00:00Z",
        "segments": [{"start_ms": 0, "duration_ms": 1000, "text": f"text {eid}"}],
        "markdown": f"# {eid}\\n\\n## Transcript\\n\\ntext {eid}\\n",
    }
    storage.save_result(record, limit=limit)
"""

        clear_delete_code = """
import os, time
from pathlib import Path
import transcript

gate = Path(os.environ["TEST_GATE"])
storage = transcript.Storage(
    data_dir=Path(os.environ["TEST_DATA_DIR"]),
    runtime_dir=Path(os.environ["TEST_RUNTIME_DIR"]),
    config_dir=Path(os.environ["TEST_CONFIG_DIR"]),
    lock_timeout=5.0,
)
mode = os.environ["TEST_MODE"]

while not gate.exists():
    time.sleep(0.002)

if mode == "clear":
    for _ in range(5):
        storage.clear_history()
        time.sleep(0.01)
else:
    for _ in range(15):
        items = storage.list_history(10)
        if items:
            try:
                storage.delete_entry(items[-1]["id"])
            except transcript.BackendError as exc:
                if "not found" not in str(exc).lower():
                    raise
        try:
            storage.delete_entry("latest")
        except transcript.BackendError as exc:
            if "not found" not in str(exc).lower():
                raise
"""

        worker_procs: list[tuple[str, subprocess.Popen]] = []
        for w in range(3):
            env = {**common_env, "TEST_WRITER_IDX": str(w), "TEST_LIMIT": "5"}
            worker_procs.append((f"evict-writer-{w}", self._spawn_worker(evict_writer_code, env)))

        worker_procs.append(
            (
                "limit0-writer",
                self._spawn_worker(evict_writer_code, {**common_env, "TEST_WRITER_IDX": "9", "TEST_LIMIT": "0"}),
            )
        )
        worker_procs.append(
            ("clearer", self._spawn_worker(clear_delete_code, {**common_env, "TEST_MODE": "clear"}))
        )
        worker_procs.append(
            ("deleter", self._spawn_worker(clear_delete_code, {**common_env, "TEST_MODE": "delete"}))
        )

        time.sleep(0.1)
        gate.write_text("go", encoding="utf-8")

        failures: list[str] = []
        for name, proc in worker_procs:
            stdout, stderr = proc.communicate(timeout=20)
            if proc.returncode != 0:
                failures.append(f"{name} exited {proc.returncode}:\nstdout={stdout}\nstderr={stderr}")

        self.assertEqual(failures, [], "\n".join(failures))

        if self.storage.index_path.exists():
            index_items = json.loads(self.storage.index_path.read_text(encoding="utf-8"))
        else:
            index_items = []
        index_ids = [item["id"] for item in index_items]
        self.assertLessEqual(len(index_ids), 5)
        self.assertEqual(len(index_ids), len(set(index_ids)))

        disk_ids = (
            {p.stem for p in self.storage.entries_dir.glob("*.json")}
            if self.storage.entries_dir.is_dir()
            else set()
        )
        self.assertEqual(set(index_ids), disk_ids)

        for eid in index_ids:
            loaded = self.storage.load_entry(eid)
            self.assertEqual(loaded["id"], eid)

        if self.storage.latest_path.exists():
            latest = self.storage.load_entry("latest")
            self.assertIsInstance(latest.get("markdown"), str)


class TestStorageConsistencyAndRecovery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage = transcript.Storage(
            data_dir=self.root / "data",
            runtime_dir=self.root / "runtime",
            config_dir=self.root / "config",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_index_read_oserror_fails_safely_without_overwriting_history(self) -> None:
        self.storage.save_result(_make_record("keep_1"), limit=10)
        self.storage.save_result(_make_record("keep_2"), limit=10)
        original_index = self.storage.index_path.read_bytes()

        real_open = os.open

        def failing_open(path, *args, **kwargs):
            if os.fspath(path) == str(self.storage.index_path):
                raise OSError(errno.EIO, "simulated index read error")
            return real_open(path, *args, **kwargs)

        with mock.patch("os.open", side_effect=failing_open):
            with self.assertRaises(transcript.BackendError):
                self.storage.list_history(10)
            with self.assertRaises(transcript.BackendError):
                self.storage.save_result(_make_record("new_3"), limit=10)
            with self.assertRaises(transcript.BackendError):
                self.storage.delete_entry("keep_1")

        # Existing index and entries must remain completely intact
        self.assertEqual(self.storage.index_path.read_bytes(), original_index)
        self.assertEqual([item["id"] for item in self.storage.list_history(10)], ["keep_2", "keep_1"])
        self.assertFalse(self.storage._entry_path("new_3").exists())

    def test_index_write_failure_during_delete_leaves_no_dangling_reference(self) -> None:
        self.storage.save_result(_make_record("del_1"), limit=10)
        self.storage.save_result(_make_record("del_2"), limit=10)

        with mock.patch.object(
            self.storage, "_save_index", side_effect=OSError(errno.ENOSPC, "No space left")
        ):
            with self.assertRaises(transcript.BackendError):
                self.storage.delete_entry("del_1")

        # Index still references del_1 AND its entry file must still exist and load cleanly
        self.assertEqual([item["id"] for item in self.storage.list_history(10)], ["del_2", "del_1"])
        self.assertTrue(self.storage._entry_path("del_1").is_file())
        self.assertEqual(self.storage.load_entry("del_1")["id"], "del_1")

    def test_index_write_failure_during_clear_leaves_no_dangling_references(self) -> None:
        self.storage.save_result(_make_record("clr_1"), limit=10)
        self.storage.save_result(_make_record("clr_2"), limit=10)

        with mock.patch.object(
            self.storage, "_save_index", side_effect=OSError(errno.ENOSPC, "No space left")
        ):
            with self.assertRaises(transcript.BackendError):
                self.storage.clear_history()

        self.assertEqual([item["id"] for item in self.storage.list_history(10)], ["clr_2", "clr_1"])
        self.assertTrue(self.storage._entry_path("clr_1").is_file())
        self.assertTrue(self.storage._entry_path("clr_2").is_file())

    def test_index_write_failure_during_eviction_leaves_no_dangling_references(self) -> None:
        self.storage.save_result(_make_record("ev_1"), limit=2)
        self.storage.save_result(_make_record("ev_2"), limit=2)

        with mock.patch.object(
            self.storage, "_save_index", side_effect=OSError(errno.ENOSPC, "No space left")
        ):
            with self.assertRaises(transcript.BackendError):
                self.storage.save_result(_make_record("ev_3"), limit=2)

        self.assertEqual([item["id"] for item in self.storage.list_history(10)], ["ev_2", "ev_1"])
        self.assertTrue(self.storage._entry_path("ev_1").is_file())
        self.assertTrue(self.storage._entry_path("ev_2").is_file())
        self.assertFalse(self.storage._entry_path("ev_3").exists())

    def test_corrupt_index_does_not_brick_and_preserves_backup_on_recovery(self) -> None:
        self.storage.save_result(_make_record("orig_1"), limit=10)
        corrupt_payload = b"{not valid json"
        self.storage.index_path.write_bytes(corrupt_payload)

        # Read path does not brick or modify disk
        self.assertEqual(self.storage.list_history(10), [])
        self.assertEqual(list(self.storage.data_dir.glob("index.json.corrupt.*.bak")), [])
        self.assertEqual(self.storage.index_path.read_bytes(), corrupt_payload)

        # If backup creation fails, index.json must NOT be overwritten
        real_atomic_write = transcript._atomic_write_bytes

        def fail_on_backup(path: Path, data: bytes, mode: int = 0o600) -> None:
            if ".corrupt." in path.name:
                raise OSError(errno.ENOSPC, "disk full")
            real_atomic_write(path, data, mode=mode)

        with mock.patch.object(transcript, "_atomic_write_bytes", side_effect=fail_on_backup):
            with self.assertRaises(transcript.BackendError):
                self.storage.save_result(_make_record("blocked_recover"), limit=10)
        self.assertEqual(self.storage.index_path.read_bytes(), corrupt_payload)

        # Normal save backs up the corrupt index (0600), preserves existing entry files, and recovers
        self.storage.save_result(_make_record("recovered_2"), limit=10)
        backups = list(self.storage.data_dir.glob("index.json.corrupt.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), corrupt_payload)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        self.assertTrue(self.storage._entry_path("orig_1").is_file())
        self.assertEqual([item["id"] for item in self.storage.list_history(10)], ["recovered_2"])

        # Non-list JSON and invalid UTF-8 are also treated as corrupt and backed up on recovery
        for bad_bytes in (b'{"not": "a list"}', b"\xff\xfe\x00"):
            self.storage.index_path.write_bytes(bad_bytes)
            self.assertEqual(self.storage.list_history(10), [])
            before = set(self.storage.data_dir.glob("index.json.corrupt.*.bak"))
            self.storage.save_result(_make_record("recovered_next"), limit=10)
            after = set(self.storage.data_dir.glob("index.json.corrupt.*.bak"))
            created = list(after - before)
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0].read_bytes(), bad_bytes)

    def test_duplicate_ids_in_index_deduplicated_before_eviction_and_never_unlinked(self) -> None:
        rec_a = _make_record("dup_entry_A", title="Entry A")
        rec_b = _make_record("dup_entry_B", title="Entry B")
        rec_c = _make_record("dup_entry_C", title="Entry C")
        self.storage.save_result(rec_a, limit=5)
        self.assertTrue(self.storage._entry_path("dup_entry_A").is_file())

        # Corrupt index with duplicate IDs [A, A], then save B with limit 2:
        # must keep [B, A] and MUST NOT unlink A.json.
        summary_a = {
            "id": "dup_entry_A",
            "title": "Entry A",
            "channel": "Test Channel",
            "language": "en",
            "date": "2026-01-01T00:00:00Z",
            "video_id": VIDEO_ID,
        }
        self.storage.index_path.write_text(json.dumps([summary_a, summary_a]), encoding="utf-8")

        self.storage.save_result(rec_b, limit=2)
        self.assertEqual(
            [item["id"] for item in self.storage.list_history(10)],
            ["dup_entry_B", "dup_entry_A"],
        )
        self.assertTrue(self.storage._entry_path("dup_entry_A").is_file())
        self.assertEqual(self.storage.load_entry("dup_entry_A")["id"], "dup_entry_A")
        self.assertTrue(self.storage._entry_path("dup_entry_B").is_file())

        # Duplicate interleaved [A, B, A] followed by saving C with limit 2:
        # keeps [C, A], keeps A.json intact, and unlinks evicted B.json.
        summary_b = {
            "id": "dup_entry_B",
            "title": "Entry B",
            "channel": "Test Channel",
            "language": "en",
            "date": "2026-01-01T00:00:00Z",
            "video_id": VIDEO_ID,
        }
        self.storage.index_path.write_text(
            json.dumps([summary_a, summary_b, summary_a]), encoding="utf-8"
        )
        self.storage.save_result(rec_c, limit=2)
        self.assertEqual(
            [item["id"] for item in self.storage.list_history(10)],
            ["dup_entry_C", "dup_entry_A"],
        )
        self.assertTrue(self.storage._entry_path("dup_entry_A").is_file())
        self.assertEqual(self.storage.load_entry("dup_entry_A")["id"], "dup_entry_A")
        self.assertFalse(self.storage._entry_path("dup_entry_B").exists())

        # Defense-in-depth: even if _load_index_state yields duplicates directly, save_result
        # deduplicates before eviction and never unlinks a still-referenced entry.
        with mock.patch.object(
            self.storage, "_load_index_state", return_value=([summary_a, summary_a], None)
        ):
            self.storage.save_result(rec_b, limit=2)
        self.assertEqual(
            [item["id"] for item in self.storage.list_history(10)],
            ["dup_entry_B", "dup_entry_A"],
        )
        self.assertTrue(self.storage._entry_path("dup_entry_A").is_file())

    def test_clear_and_delete_propagate_entries_dir_inspection_errors(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("DAC permission test requires non-root user")

        self.storage.save_result(_make_record("perm_1"), limit=5)
        self.storage.save_result(_make_record("perm_2"), limit=5)
        orig_index = self.storage.index_path.read_bytes()
        orig_latest = self.storage.latest_path.read_bytes()

        os.chmod(self.storage.entries_dir, 0o400)
        try:
            with self.assertRaises(transcript.BackendError) as ctx_clear:
                self.storage.clear_history()
            self.assertIn("inspect", str(ctx_clear.exception).lower())
            # Index and latest must not have been cleared when entry inspection failed
            self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
            self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)

            with self.assertRaises(transcript.BackendError) as ctx_delete:
                self.storage.delete_entry("perm_1")
            self.assertIn("inspect", str(ctx_delete.exception).lower())
            self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
            self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)
        finally:
            os.chmod(self.storage.entries_dir, 0o700)

        # Files must still be present on disk until permissions are restored, after which clear works
        self.assertTrue(self.storage._entry_path("perm_1").is_file())
        self.assertTrue(self.storage._entry_path("perm_2").is_file())
        self.storage.clear_history()
        self.assertEqual(self.storage.list_history(5), [])
        self.assertFalse(self.storage._entry_path("perm_1").exists())
        self.assertFalse(self.storage._entry_path("perm_2").exists())
        self.assertFalse(self.storage.latest_path.exists())

    def test_save_result_evicts_old_entries_when_latest_write_fails_repeatedly(self) -> None:
        self.storage.save_result(_make_record("evict_1"), limit=1)
        self.assertEqual(
            sorted(p.name for p in self.storage.entries_dir.glob("*.json")),
            ["evict_1.json"],
        )

        with mock.patch.object(
            self.storage,
            "_save_latest_unlocked",
            side_effect=OSError(errno.ENOSPC, "No space left on device"),
        ):
            for idx in range(2, 6):
                rec_id = f"evict_{idx}"
                with self.assertRaises(transcript.BackendError) as ctx:
                    self.storage.save_result(_make_record(rec_id), limit=1)
                self.assertIn("latest transcript", str(ctx.exception).lower())
                self.assertEqual(
                    [item["id"] for item in self.storage.list_history(10)],
                    [rec_id],
                )
                self.assertEqual(
                    sorted(p.name for p in self.storage.entries_dir.glob("*.json")),
                    [f"{rec_id}.json"],
                )

    def test_symlinked_entries_dir_rejected_consistently(self) -> None:
        self.storage.save_result(_make_record("seed_1"), limit=5)
        orig_index = self.storage.index_path.read_bytes()
        orig_latest = self.storage.latest_path.read_bytes()
        shutil.rmtree(self.storage.entries_dir)

        outside_dir = self.root / "outside_entries"
        outside_dir.mkdir(mode=0o755)
        os.chmod(outside_dir, 0o755)
        outside_file = outside_dir / "seed_1.json"
        outside_file.write_text(json.dumps(_make_record("seed_1")), encoding="utf-8")
        self.storage.entries_dir.symlink_to(outside_dir)

        with self.assertRaises(transcript.BackendError) as ctx_save:
            self.storage.save_result(_make_record("new_1"), limit=5)
        self.assertIn("symbolic link", str(ctx_save.exception).lower())
        self.assertFalse((outside_dir / "new_1.json").exists())
        self.assertEqual(stat.S_IMODE(outside_dir.stat().st_mode), 0o755)
        self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
        self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)

        with self.assertRaises(transcript.BackendError) as ctx_clear:
            self.storage.clear_history()
        self.assertIn("symbolic link", str(ctx_clear.exception).lower())
        self.assertTrue(outside_file.exists())
        self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
        self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)

        with self.assertRaises(transcript.BackendError) as ctx_del:
            self.storage.delete_entry("seed_1")
        self.assertIn("symbolic link", str(ctx_del.exception).lower())
        self.assertTrue(outside_file.exists())
        self.assertEqual(self.storage.index_path.read_bytes(), orig_index)
        self.assertEqual(self.storage.latest_path.read_bytes(), orig_latest)

        with self.assertRaises(transcript.BackendError) as ctx_load:
            self.storage.load_entry("seed_1")
        self.assertIn("symbolic link", str(ctx_load.exception).lower())

        # Dangling symlink and regular file are also rejected consistently.
        self.storage.entries_dir.unlink()
        self.storage.entries_dir.symlink_to(self.root / "missing_target")
        for op in (
            lambda: self.storage.save_result(_make_record("new_2"), limit=5),
            lambda: self.storage.clear_history(),
        ):
            with self.assertRaises(transcript.BackendError) as ctx:
                op()
            self.assertIn("symbolic link", str(ctx.exception).lower())

        self.storage.entries_dir.unlink()
        self.storage.entries_dir.write_text("not a dir", encoding="utf-8")
        for op in (
            lambda: self.storage.save_result(_make_record("new_3"), limit=5),
            lambda: self.storage.clear_history(),
        ):
            with self.assertRaises(transcript.BackendError) as ctx:
                op()
            self.assertIn("not a directory", str(ctx.exception).lower())


class TestClearDuringSave(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="omarchy-clear-save-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.storage = transcript.Storage(
            data_dir=self.root / "data", runtime_dir=self.root / "runtime", config_dir=self.root / "config"
        )

    def test_clear_confirmed_while_save_waits_for_lock_keeps_new_record(self) -> None:
        class Client:
            def fetch_info(self, video_id):
                return {
                    "id": video_id, "title": "Video B", "language": "en",
                    "subtitles": {"en": [{"ext": "json3", "url": "https://www.youtube.com/x"}]},
                }

            def download_subtitle(self, video_id, track):
                return b'{"events":[{"tStartMs":0,"segs":[{"utf8":"Hello"}]}]}', "json3"

        waiting = threading.Event()
        original_lock = self.storage._history_lock

        def signalling_lock(*args, **kwargs):
            waiting.set()
            return original_lock(*args, **kwargs)

        for limit in (0, 5):
            with self.subTest(limit=limit):
                self.storage.save_result(_make_record("1700000000000_dQw4w9WgXcQ_aaaaaa"), limit=limit)
                waiting.clear()
                result: dict = {}

                def fetch() -> None:
                    result.update(transcript.handle_request(
                        {"action": "fetch", "url": CANONICAL_URL, "languages": ["en"], "limit": limit},
                        clipboard=mock.Mock(read_text=mock.Mock(side_effect=["a", "b"])),
                        storage=self.storage,
                        client=Client(),
                    ))

                with original_lock(shared=True):
                    with mock.patch.object(self.storage, "_history_lock", signalling_lock):
                        worker = threading.Thread(target=fetch)
                        worker.start()
                        self.assertTrue(waiting.wait(5))
                        time.sleep(0.05)
                        cutoff = time.time_ns() // 1_000_000
                        time.sleep(0.05)
                worker.join(10)
                self.assertFalse(worker.is_alive())
                self.assertFalse(result["copied"])

                self.storage.clear_history(cutoff_ms=cutoff)
                latest = json.loads(self.storage.latest_path.read_text(encoding="utf-8"))
                self.assertEqual(latest["id"], result["recordId"])
                if limit:
                    ids = [item["id"] for item in self.storage.list_history(limit)]
                    self.assertEqual(ids, [result["recordId"]])
                    entry = self.storage.load_entry(result["recordId"])
                    self.assertEqual(entry["id"], result["recordId"])

    def test_cutoff_clear_removes_oversized_latest_from_older_version(self) -> None:
        self.storage.save_result(_make_record("1700000000000_dQw4w9WgXcQ_aaaaaa"), limit=5)
        with mock.patch.object(transcript, "MAX_STORED_ENTRY_BYTES", 64):
            self.storage.clear_history(cutoff_ms=1700000000001)
        self.assertFalse(self.storage.latest_path.exists())
        self.assertEqual(self.storage.list_history(5), [])
        self.assertEqual(list(self.storage.entries_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
