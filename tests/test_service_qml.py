#!/usr/bin/env python3
"""Backend history-latest tests and isolated offscreen Quickshell Service.qml tests.

Never touches the user's real clipboard, ~/.config, XDG data/runtime, or live Omarchy shell.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import transcript  # noqa: E402


VIDEO_ID = "dQw4w9WgXcQ"
CANONICAL_URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"


def _write_exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _make_record(entry_id: str, title: str) -> dict:
    return {
        "id": entry_id,
        "video_id": VIDEO_ID,
        "url": CANONICAL_URL,
        "title": title,
        "channel": "Channel",
        "language": "en",
        "duration": "1:00",
        "captions": "Manual (original)",
        "date": "2026-01-01T00:00:00Z",
        "segments": [{"start_ms": 0, "duration_ms": 1000, "text": f"Body {title}"}],
        "markdown": f"# {title}\n\n## Transcript\n\nBody {title}\n",
    }


class TestHistoryLatestMetadata(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.storage = transcript.Storage(
            data_dir=self.root / "data",
            runtime_dir=self.root / "runtime",
            config_dir=self.root / "config",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_history_reports_latest_for_limit_zero_single_delete_and_clear(self) -> None:
        res0 = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertEqual(
            res0,
            {"ok": True, "items": [], "latestAvailable": False, "latestTitle": "", "latestId": ""},
        )

        self.storage.save_result(_make_record("1700000000001_dQw4w9WgXcQ_aaaaaa", "Only Latest"), limit=0)
        res1 = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertEqual(
            res1,
            {
                "ok": True,
                "items": [],
                "latestAvailable": True,
                "latestTitle": "Only Latest",
                "latestId": "1700000000001_dQw4w9WgXcQ_aaaaaa",
            },
        )

        # Deleting a non-latest entry preserves latest; deleting the latest entry clears latest.
        self.storage.save_result(_make_record("1700000000002_dQw4w9WgXcQ_bbbbbb", "Entry A"), limit=5)
        self.storage.save_result(_make_record("1700000000003_dQw4w9WgXcQ_cccccc", "Entry B"), limit=5)
        self.storage.delete_entry("1700000000002_dQw4w9WgXcQ_bbbbbb")
        res2 = transcript.handle_request({"action": "history", "limit": 5}, storage=self.storage)
        self.assertTrue(res2["latestAvailable"])
        self.assertEqual(res2["latestTitle"], "Entry B")
        self.assertEqual(res2["latestId"], "1700000000003_dQw4w9WgXcQ_cccccc")
        self.assertEqual([x["title"] for x in res2["items"]], ["Entry B"])

        self.storage.delete_entry("1700000000003_dQw4w9WgXcQ_cccccc")
        res3 = transcript.handle_request({"action": "history", "limit": 5}, storage=self.storage)
        self.assertFalse(res3["latestAvailable"])
        self.assertEqual(res3["latestTitle"], "")
        self.assertEqual(res3["latestId"], "")
        self.assertEqual(res3["items"], [])

    def test_history_fails_closed_for_symlink_and_corrupt_latest(self) -> None:
        self.storage.runtime_dir.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside.json"
        outside.write_text(json.dumps(_make_record("1700000000001_dQw4w9WgXcQ_aaaaaa", "Outside")), encoding="utf-8")
        self.storage.latest_path.symlink_to(outside)

        res_sym = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertFalse(res_sym["latestAvailable"])
        self.assertEqual(res_sym["latestTitle"], "")
        self.assertEqual(res_sym["latestId"], "")

        self.storage.latest_path.unlink()
        self.storage.latest_path.write_text("{not-json", encoding="utf-8")
        res_bad = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertFalse(res_bad["latestAvailable"])
        self.assertEqual(res_bad["latestTitle"], "")
        self.assertEqual(res_bad["latestId"], "")

        self.storage.latest_path.write_text(json.dumps({"title": "Missing Markdown"}), encoding="utf-8")
        res_missing_md = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertFalse(res_missing_md["latestAvailable"])
        self.assertEqual(res_missing_md["latestTitle"], "")
        self.assertEqual(res_missing_md["latestId"], "")

        self.storage.latest_path.write_text(json.dumps({"title": "No ID", "markdown": "# No ID\n"}), encoding="utf-8")
        res_no_id = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertTrue(res_no_id["latestAvailable"])
        self.assertEqual(res_no_id["latestTitle"], "No ID")
        self.assertEqual(res_no_id["latestId"], "")


@unittest.skipUnless(shutil.which("quickshell"), "quickshell binary not installed")
class TestServiceQmlOffscreen(unittest.TestCase):
    def _run_qml_scenario(
        self,
        shell_qml_body: str,
        *,
        fake_ytdlp: str,
        fake_wl_paste: str,
        fake_wl_copy: str = "import sys; sys.stdin.read()",
        before_run=None,
        timeout: float = 15.0,
    ) -> tuple[dict, Path]:
        self._tmp = tempfile.TemporaryDirectory(prefix="qs-service-test-")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)

        for d in ("home", "config", "data", "runtime", "bin", "Commons"):
            (root / d).mkdir(parents=True, exist_ok=True)

        (root / "Commons" / "qmldir").write_text(
            "module Commons\n"
            "Translations 1.0 Translations.qml\n"
            "singleton Util 1.0 Util.qml\n",
            encoding="utf-8",
        )
        (root / "Commons" / "Translations.qml").write_text(
            "import QtQuick\nQtObject {\n  property url directory\n  function t(k) { return String(k) }\n}\n",
            encoding="utf-8",
        )
        (root / "Commons" / "Util.qml").write_text(
            "pragma Singleton\nimport QtQuick\nQtObject {\n"
            "  property var calls: []\n"
            "  function execArgv(argv) { var c = calls.slice(); c.push(argv); calls = c }\n"
            "}\n",
            encoding="utf-8",
        )
        (root / "Plugin").symlink_to(REPO_ROOT)

        _write_exe(root / "bin" / "yt-dlp", fake_ytdlp)
        _write_exe(root / "bin" / "wl-paste", fake_wl_paste)
        _write_exe(root / "bin" / "wl-copy", fake_wl_copy)

        if before_run is not None:
            before_run(root)

        shell_qml = root / "shell.qml"
        shell_qml.write_text(shell_qml_body.replace("__ROOT__", str(root)), encoding="utf-8")

        env = {
            "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
            "HOME": str(root / "home"),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_DATA_HOME": str(root / "data"),
            "XDG_RUNTIME_DIR": str(root / "runtime"),
            "QT_QPA_PLATFORM": "offscreen",
            "WAYLAND_DISPLAY": "",
            "DISPLAY": "",
            "LC_ALL": "C.UTF-8",
        }
        proc = subprocess.run(
            ["quickshell", "-p", str(shell_qml)],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        result_payload = None
        for line in proc.stdout.splitlines():
            marker = "TEST_RESULT="
            idx = line.find(marker)
            if idx != -1:
                result_payload = json.loads(line[idx + len(marker) :])
                break
        self.assertIsNotNone(
            result_payload,
            msg=f"No TEST_RESULT emitted (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        assert result_payload is not None
        return result_payload, root

    def test_finding1_failed_delete_after_eviction_refreshes_history(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Hello " + vid}]}]
}))
sys.exit(0)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 1
  }
  property int phase: 0
  property string idA: ""

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (phase === 1 && !svc.busy && svc.historyItems.length === 1 && !svc.historyLoading) {
        idA = svc.historyItems[0].id
        phase = 2
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        svc.deleteEntry(idA)
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          lastError: svc.lastError
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip')",
        )
        index_data = json.loads((root / "data" / "omarchy-transcript" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([x["title"] for x in index_data], ["Video B"])
        self.assertEqual(res["historyTitles"], ["Video B"])
        self.assertTrue(res["latestAvailable"])
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertEqual(res["statusKind"], "error")
        self.assertIn("not found", res["lastError"].lower())

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory chmod 000")
    def test_finding1_failed_clear_recovers_stale_history(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Hello " + vid}]}]
}))
sys.exit(0)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 1
  }
  property int phase: 0

  Process {
    id: lockEntriesDir
    command: ["chmod", "000", "__ROOT__/data/omarchy-transcript/entries"]
    onExited: {
      svc.clearHistory()
      releaseTracks.running = true
    }
  }
  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (phase === 1 && !svc.busy && svc.historyItems.length === 1 && !svc.historyLoading) {
        phase = 2
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        lockEntriesDir.running = true
      } else if (
        phase === 3 &&
        !lockEntriesDir.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          statusKind: svc.statusKind,
          lastError: svc.lastError
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip')",
        )
        entries_dir = root / "data" / "omarchy-transcript" / "entries"
        if entries_dir.exists():
            os.chmod(entries_dir, 0o700)
        self.assertEqual(res["historyTitles"], ["Video B"])
        self.assertEqual(res["statusKind"], "error")
        self.assertNotEqual(res["lastError"], "")

    def test_finding1_timed_out_delete_and_clear_refresh_history(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Hello " + vid}]}]
}))
sys.exit(0)
"""
        for mutation in ("delete", "clear"):
            with self.subTest(mutation=mutation):
                mutate_call = "svc.deleteEntry(idA)" if mutation == "delete" else "svc.clearHistory()"
                shell_qml = f"""
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {{
  P.Service {{
    id: svc
    historyLimit: 1
  }}
  property int phase: 0
  property string idA: ""

  // Hold the history lock briefly so the queued mutation hits auxTimeoutTimer,
  // then release so the follow-up recovery history refresh succeeds.
  Process {{
    id: holdLockBriefly
    command: [
      "python3", "-c",
      "import fcntl, os, time; fd = os.open('__ROOT__/data/omarchy-transcript/.history.lock', os.O_RDWR | os.O_CREAT, 0o600); fcntl.flock(fd, fcntl.LOCK_EX); open('__ROOT__/lock.held', 'w').write('1'); time.sleep(0.45); fcntl.flock(fd, fcntl.LOCK_UN); os.close(fd)"
    ]
  }}
  Process {{
    id: waitLockHeld
    command: ["test", "-f", "__ROOT__/lock.held"]
    onExited: function(code) {{
      if (code === 0 && phase === 3) {{
        phase = 4
        releaseTracks.running = true
      }}
    }}
  }}
  Process {{ id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }}

  Timer {{
    interval: 40
    repeat: true
    running: true
    onTriggered: {{
      if (phase === 0) {{
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      }} else if (phase === 1 && !svc.busy && svc.historyItems.length === 1 && !svc.historyLoading) {{
        idA = svc.historyItems[0].id
        phase = 2
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      }} else if (phase === 2 && !svc.busy) {{
        phase = 3
        {mutate_call}
        // Shorten the queued mutation's timeout so auxTimeoutTimer fires while the lock is held.
        var q = svc._auxQueue.slice()
        q[q.length - 1].timeoutMs = 150
        svc._auxQueue = q
        holdLockBriefly.running = true
      }} else if (phase === 3 && !waitLockHeld.running) {{
        waitLockHeld.running = true
      }} else if (
        phase === 4 &&
        !holdLockBriefly.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {{
        phase = 5
        console.log("TEST_RESULT=" + JSON.stringify({{
          historyTitles: svc.historyItems.map(function(x) {{ return x.title }}),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          lastError: svc.lastError
        }}))
        Qt.quit()
      }}
    }}
  }}

  Timer {{
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }}
}}
"""
                res, _root = self._run_qml_scenario(
                    shell_qml,
                    fake_ytdlp=fake_ytdlp,
                    fake_wl_paste="import sys; sys.stdout.write('clip')",
                )
                self.assertEqual(res["historyTitles"], ["Video B"])
                self.assertTrue(res["latestAvailable"])
                self.assertEqual(res["latestTitle"], "Video B")
                self.assertEqual(res["statusKind"], "error")
                self.assertEqual(res["lastError"], "error.timeout")

    def test_finding2_clear_between_save_and_fetch_exit_for_limit_nonzero_and_zero(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    print(json.dumps({
        "id": vid, "title": "Video Cleared", "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Hello cleared"}]}]
}))
sys.exit(0)
"""
        fake_wl_paste = """
import sys, time
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
count_file = root / "paste.count"
n = int(count_file.read_text()) if count_file.exists() else 0
n += 1
count_file.write_text(str(n))
if n == 1:
    sys.stdout.write("clip-before")
    sys.exit(0)
(root / "in_second_paste").write_text("1")
deadline = time.monotonic() + 8
while not (root / "clear.done").exists() and time.monotonic() < deadline:
    time.sleep(0.02)
sys.stdout.write("clip-changed")
sys.exit(0)
"""
        for limit in (5, 0):
            with self.subTest(historyLimit=limit):
                shell_qml = f"""
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {{
  P.Service {{
    id: svc
    historyLimit: {limit}
  }}
  property int phase: 0

  Process {{
    id: checkSecondPaste
    command: ["test", "-f", "__ROOT__/in_second_paste"]
    onExited: function(code) {{
      if (code === 0 && phase === 1) {{
        phase = 2
        svc.clearHistory()
      }}
    }}
  }}
  Process {{ id: markClearDone; command: ["touch", "__ROOT__/clear.done"] }}

  Timer {{
    interval: 40
    repeat: true
    running: true
    onTriggered: {{
      if (phase === 0) {{
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=CCCCCCCCCCC", "")
      }} else if (phase === 1 && !checkSecondPaste.running) {{
        checkSecondPaste.running = true
      }} else if (phase === 2 && svc._auxCurrent === null && svc._auxQueue.length === 0) {{
        phase = 3
        markClearDone.running = true
      }} else if (
        phase === 3 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {{
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({{
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          historyTitles: svc.historyItems.map(function(x) {{ return x.title }}),
          notifyCalls: Util.calls
        }}))
        Qt.quit()
      }}
    }}
  }}

  Timer {{
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }}
}}
"""
                res, root = self._run_qml_scenario(
                    shell_qml,
                    fake_ytdlp=fake_ytdlp,
                    fake_wl_paste=fake_wl_paste,
                )
                self.assertFalse((root / "runtime" / "omarchy-transcript" / "latest.json").exists())
                self.assertFalse(res["latestAvailable"])
                self.assertEqual(res["latestTitle"], "")
                self.assertEqual(res["statusKind"], "idle")
                self.assertEqual(res["historyTitles"], [])
                # Must not fire a stale manualCopy notification for deleted latest.json.
                flat_notifs = [arg for call in res["notifyCalls"] for arg in call]
                self.assertNotIn("notify.manualCopy.title", flat_notifs)

    def test_finding2_single_entry_delete_latest_vs_non_latest_and_limit_zero_order1(self) -> None:
        # Subcase A: historyLimit === 0, clear happens BEFORE fetch saves -> latest.json survives ->
        # manualCopy banner & notification ARE restored after storage reconciliation.
        fake_ytdlp_order1 = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    (root / "in_fetch").write_text("1")
    deadline = time.monotonic() + 8
    while not (root / "clear.done").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    print(json.dumps({
        "id": vid, "title": "Video Kept", "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Kept text"}]}]
}))
sys.exit(0)
"""
        fake_wl_paste_change = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdout.write("clip-1" if n == 1 else "clip-2")
"""
        shell_qml_order1 = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0

  Process {
    id: checkInFetch
    command: ["test", "-f", "__ROOT__/in_fetch"]
    onExited: function(code) {
      if (code === 0 && phase === 1) {
        phase = 2
        svc.clearHistory()
      }
    }
  }
  Process { id: markClearDone; command: ["touch", "__ROOT__/clear.done"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=DDDDDDDDDDD", "")
      } else if (phase === 1 && !checkInFetch.running) {
        checkInFetch.running = true
      } else if (phase === 2 && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 3
        markClearDone.running = true
      } else if (
        phase === 3 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_order1, root_order1 = self._run_qml_scenario(
            shell_qml_order1,
            fake_ytdlp=fake_ytdlp_order1,
            fake_wl_paste=fake_wl_paste_change,
        )
        self.assertTrue((root_order1 / "runtime" / "omarchy-transcript" / "latest.json").exists())
        self.assertTrue(res_order1["latestAvailable"])
        self.assertEqual(res_order1["latestTitle"], "Video Kept")
        self.assertEqual(res_order1["statusKind"], "manualCopy")
        self.assertEqual(res_order1["historyTitles"], [])
        flat_notifs = [arg for call in res_order1["notifyCalls"] for arg in call]
        self.assertIn("notify.manualCopy.title", flat_notifs)

        # Subcase B: deleting the single entry that IS the latest while fetch is about to exit
        # (after save_result) must not restore latestAvailable / manualCopy.
        fake_ytdlp_del = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        fake_wl_paste_del = """
import sys, time
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
if n <= 3:
    sys.stdout.write("clip-same")
    sys.exit(0)
# 4th paste is the second clipboard check during fetch B (after save_result(B)).
(root / "in_b_second_paste").write_text("1")
deadline = time.monotonic() + 8
while not (root / "delete_b.done").exists() and time.monotonic() < deadline:
    time.sleep(0.02)
sys.stdout.write("clip-changed-for-b")
"""
        shell_qml_del = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 5
  }
  property int phase: 0

  Process {
    id: checkBSecondPaste
    command: ["test", "-f", "__ROOT__/in_b_second_paste"]
    onExited: function(code) {
      if (code === 0 && phase === 2) {
        phase = 3
        svc.refreshHistory()
      }
    }
  }
  Process { id: markDeleteDone; command: ["touch", "__ROOT__/delete_b.done"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (phase === 1 && !svc.busy && svc.historyItems.length === 1 && !svc.historyLoading) {
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !checkBSecondPaste.running) {
        checkBSecondPaste.running = true
      } else if (phase === 3 && !svc.historyLoading && svc.historyItems.length === 2) {
        // Delete Video B (the newly stored latest entry) while fetch B is still exiting.
        phase = 4
        svc.deleteEntry(svc.historyItems[0].id)
      } else if (phase === 4 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 5
        markDeleteDone.running = true
      } else if (
        phase === 5 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 6
        console.log("TEST_RESULT=" + JSON.stringify({
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          historyTitles: svc.historyItems.map(function(x) { return x.title })
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_del, root_del = self._run_qml_scenario(
            shell_qml_del,
            fake_ytdlp=fake_ytdlp_del,
            fake_wl_paste=fake_wl_paste_del,
        )
        self.assertFalse((root_del / "runtime" / "omarchy-transcript" / "latest.json").exists())
        self.assertFalse(res_del["latestAvailable"])
        self.assertEqual(res_del["latestTitle"], "")
        self.assertEqual(res_del["statusKind"], "idle")
        self.assertEqual(res_del["historyTitles"], ["Video A"])

    def _install_python_shim(self, root: Path, delay_hook: str = "", *, before_hook: str = "") -> None:
        real_python = sys.executable
        shim = (
            f"#!{real_python}\n"
            "import json, os, subprocess, sys, time\n"
            "from pathlib import Path\n"
            f"REAL_PYTHON = {real_python!r}\n"
            "if len(sys.argv) < 2 or Path(sys.argv[1]).name != 'transcript.py':\n"
            "    os.execv(REAL_PYTHON, [REAL_PYTHON, *sys.argv[1:]])\n"
            "raw_in = sys.stdin.buffer.read()\n"
            "try:\n"
            "    req = json.loads(raw_in.decode('utf-8'))\n"
            "except Exception:\n"
            "    req = {}\n"
            "root = Path(__file__).resolve().parent.parent\n"
            f"{before_hook}\n"
            "proc = subprocess.run([REAL_PYTHON, *sys.argv[1:]], input=raw_in, capture_output=True)\n"
            f"{delay_hook}\n"
            "sys.stdout.buffer.write(proc.stdout)\n"
            "sys.stdout.buffer.flush()\n"
            "sys.stderr.buffer.write(proc.stderr)\n"
            "sys.stderr.buffer.flush()\n"
            "sys.exit(proc.returncode)\n"
        )
        shim_path = root / "bin" / "python3"
        shim_path.write_text(shim, encoding="utf-8")
        shim_path.chmod(0o755)

    def test_blocker_a_delayed_delete_response_after_fetch_at_limit_zero(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        delay_hook = """
if req.get("action") == "delete":
    (root / "delete.on_disk").write_text("1")
    deadline = time.monotonic() + 8
    while not (root / "release_delete.gate").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
"""
        for manual_copy in (False, True):
            with self.subTest(manual_copy=manual_copy):
                if manual_copy:
                    fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
# Fetch A: pastes 1 & 2 match (copied:true). Fetch B: pastes 3 & 4 differ (copied:false).
sys.stdout.write("clip-changed" if n == 4 else "clip-same")
"""
                else:
                    fake_wl_paste = "import sys; sys.stdout.write('clip-same')"

                shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0

  Process {
    id: waitDeleteOnDisk
    command: ["test", "-f", "__ROOT__/delete.on_disk"]
    onExited: function(code) {
      if (code === 0 && phase === 2) {
        phase = 3
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      }
    }
  }
  Process { id: releaseDelete; command: ["touch", "__ROOT__/release_delete.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 2
        svc.deleteEntry("latest")
      } else if (phase === 2 && !waitDeleteOnDisk.running) {
        waitDeleteOnDisk.running = true
      } else if (phase === 3 && !svc.busy) {
        phase = 4
        releaseDelete.running = true
      } else if (
        phase === 4 &&
        !releaseDelete.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 5
        console.log("TEST_RESULT=" + JSON.stringify({
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
                res, root = self._run_qml_scenario(
                    shell_qml,
                    fake_ytdlp=fake_ytdlp,
                    fake_wl_paste=fake_wl_paste,
                    before_run=lambda r: self._install_python_shim(r, delay_hook),
                )
                latest_data = json.loads((root / "runtime" / "omarchy-transcript" / "latest.json").read_text(encoding="utf-8"))
                self.assertEqual(latest_data["title"], "Video B")
                self.assertTrue(res["latestAvailable"])
                self.assertEqual(res["latestTitle"], "Video B")
                self.assertEqual(res["historyTitles"], [])
                if manual_copy:
                    self.assertEqual(res["statusKind"], "manualCopy")
                    flat_notifs = [arg for call in res["notifyCalls"] for arg in call]
                    self.assertIn("notify.manualCopy.title", flat_notifs)
                else:
                    self.assertEqual(res["statusKind"], "success")

    def test_blocker_b_delayed_history_after_failed_delete_and_manual_copy_at_limit_zero(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    print(json.dumps({
        "id": vid, "title": "Video B", "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Hello B"}]}]
}))
sys.exit(0)
"""
        fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdout.write("clip-1" if n == 1 else "clip-2")
"""
        delay_hook = """
if req.get("action") == "history":
    cfile = root / "history.count"
    n = int(cfile.read_text()) if cfile.exists() else 0
    n += 1
    cfile.write_text(str(n))
    if n == 1:
        (root / "history1.on_disk").write_text("1")
        deadline = time.monotonic() + 8
        while not (root / "release_history1.gate").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
    latestAvailable: true
    latestId: "1700000000001_AAAAAAAAAAA_aaaaaa"
  }
  property int phase: 0

  Process {
    id: waitHistory1
    command: ["test", "-f", "__ROOT__/history1.on_disk"]
    onExited: function(code) {
      if (code === 0 && phase === 1) {
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      }
    }
  }
  Process { id: releaseHistory1; command: ["touch", "__ROOT__/release_history1.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        // Fails because latest.json does not exist yet; triggers history refresh #1.
        svc.deleteEntry("latest")
      } else if (phase === 1 && !waitHistory1.running) {
        waitHistory1.running = true
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        releaseHistory1.running = true
      } else if (
        phase === 3 &&
        !releaseHistory1.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
            before_run=lambda r: self._install_python_shim(r, delay_hook),
        )
        latest_data = json.loads((root / "runtime" / "omarchy-transcript" / "latest.json").read_text(encoding="utf-8"))
        self.assertEqual(latest_data["title"], "Video B")
        self.assertTrue(res["latestAvailable"])
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertEqual(res["statusKind"], "manualCopy")
        self.assertEqual(res["historyTitles"], [])
        flat_notifs = [arg for call in res["notifyCalls"] for arg in call]
        self.assertIn("notify.manualCopy.title", flat_notifs)

    def test_post_save_failure_and_cancel_refresh_evicted_history_at_limit_one(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        # Subcase 1: wl-copy fails after B already saved and evicted A at limit 1.
        fake_wl_copy_fail_second = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "copy.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdin.read()
if n >= 2:
    sys.stderr.write("clipboard unavailable\\n")
    sys.exit(1)
"""
        shell_qml_fail = """
import QtQuick
import Quickshell
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 1
  }
  property int phase: 0

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (phase === 1 && !svc.busy && svc.historyItems.length === 1 && !svc.historyLoading) {
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (
        phase === 2 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 3
        console.log("TEST_RESULT=" + JSON.stringify({
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          lastError: svc.lastError
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_fail, root_fail = self._run_qml_scenario(
            shell_qml_fail,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            fake_wl_copy=fake_wl_copy_fail_second,
        )
        index_data = json.loads((root_fail / "data" / "omarchy-transcript" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([x["title"] for x in index_data], ["Video B"])
        self.assertEqual(res_fail["historyTitles"], ["Video B"])
        self.assertTrue(res_fail["latestAvailable"])
        self.assertEqual(res_fail["latestTitle"], "Video B")
        self.assertEqual(res_fail["statusKind"], "error")
        self.assertNotEqual(res_fail["lastError"], "")

        # Subcase 2: job canceled during wl-copy after B already saved and evicted A at limit 1.
        fake_wl_copy_hang_second = """
import sys, time
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "copy.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdin.read()
if n >= 2:
    (root / "in_second_copy").write_text("1")
    time.sleep(8)
"""
        shell_qml_cancel = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 1
  }
  property int phase: 0

  Process {
    id: waitSecondCopy
    command: ["test", "-f", "__ROOT__/in_second_copy"]
    onExited: function(code) {
      if (code === 0 && phase === 2) {
        phase = 3
        svc.cancelJob()
      }
    }
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (phase === 1 && !svc.busy && svc.historyItems.length === 1 && !svc.historyLoading) {
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !waitSecondCopy.running) {
        waitSecondCopy.running = true
      } else if (
        phase === 3 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_cancel, root_cancel = self._run_qml_scenario(
            shell_qml_cancel,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            fake_wl_copy=fake_wl_copy_hang_second,
        )
        index_cancel = json.loads((root_cancel / "data" / "omarchy-transcript" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([x["title"] for x in index_cancel], ["Video B"])
        self.assertEqual(res_cancel["historyTitles"], ["Video B"])
        self.assertTrue(res_cancel["latestAvailable"])
        self.assertEqual(res_cancel["latestTitle"], "Video B")
        self.assertEqual(res_cancel["statusKind"], "canceled")

    def test_two_queued_mutations_reconcile_final_state_and_manual_copy_banner(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
titles = {"AAAAAAAAAAA": "Video A", "BBBBBBBBBBB": "Video B", "CCCCCCCCCCC": "Video C"}
if "--dump-single-json" in args:
    print(json.dumps({
        "id": vid, "title": titles[vid], "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        # Fetch A & B copy automatically; Fetch C changes clipboard so it ends in manualCopy.
        fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdout.write("clip-changed" if n == 6 else "clip-same")
"""
        shell_qml = """
import QtQuick
import Quickshell
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 5
    onLatestCleared: clearedCount += 1
  }
  property int phase: 0
  property int clearedCount: 0
  property string idA: ""
  property string idB: ""
  property string idC: ""
  property var afterTwoDeletes: null

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (phase === 1 && !svc.busy && !svc.historyLoading && svc.historyItems.length === 1) {
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy && !svc.historyLoading && svc.historyItems.length === 2) {
        phase = 3
        svc.fetchUrl("https://www.youtube.com/watch?v=CCCCCCCCCCC", "")
      } else if (
        phase === 3 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc.historyItems.length === 3 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        for (var i = 0; i < svc.historyItems.length; i++) {
          var item = svc.historyItems[i]
          if (item.title === "Video A") idA = item.id
          if (item.title === "Video B") idB = item.id
          if (item.title === "Video C") idC = item.id
        }
        phase = 4
        // Queue two mutations back-to-back removing non-latest entries A and B.
        svc.deleteEntry(idA)
        svc.deleteEntry(idB)
      } else if (
        phase === 4 &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        afterTwoDeletes = {
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          clearedCount: clearedCount
        }
        phase = 5
        // Now delete the latest entry C; manualCopy banner must disappear and latestCleared fire.
        svc.deleteEntry(idC)
      } else if (
        phase === 5 &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 6
        console.log("TEST_RESULT=" + JSON.stringify({
          afterTwoDeletes: afterTwoDeletes,
          afterDeleteLatest: {
            historyTitles: svc.historyItems.map(function(x) { return x.title }),
            latestAvailable: svc.latestAvailable,
            latestTitle: svc.latestTitle,
            statusKind: svc.statusKind,
            clearedCount: clearedCount
          }
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, _root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
        )
        self.assertEqual(
            res["afterTwoDeletes"],
            {
                "historyTitles": ["Video C"],
                "latestAvailable": True,
                "latestTitle": "Video C",
                "statusKind": "manualCopy",
                "clearedCount": 0,
            },
        )
        self.assertEqual(
            res["afterDeleteLatest"],
            {
                "historyTitles": [],
                "latestAvailable": False,
                "latestTitle": "",
                "statusKind": "idle",
                "clearedCount": 1,
            },
        )

    def test_job_starting_while_refresh_in_flight(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        # Hold the 2nd history call (triggered right before Fetch B starts) until Fetch B completes.
        delay_hook = """
if req.get("action") == "history":
    cfile = root / "history.count"
    n = int(cfile.read_text()) if cfile.exists() else 0
    n += 1
    cfile.write_text(str(n))
    if n == 2:
        (root / "history2.on_disk").write_text("1")
        deadline = time.monotonic() + 8
        while not (root / "release_history2.gate").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 5
  }
  property int phase: 0

  Process {
    id: waitHistory2
    command: ["test", "-f", "__ROOT__/history2.on_disk"]
    onExited: function(code) {
      if (code === 0 && phase === 2) {
        phase = 3
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      }
    }
  }
  Process { id: releaseHistory2; command: ["touch", "__ROOT__/release_history2.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc.historyItems.length === 1 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 2
        svc.refreshHistory()
      } else if (phase === 2 && !waitHistory2.running) {
        waitHistory2.running = true
      } else if (phase === 3 && !svc.busy) {
        phase = 4
        releaseHistory2.running = true
      } else if (
        phase === 4 &&
        !releaseHistory2.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 5
        console.log("TEST_RESULT=" + JSON.stringify({
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, _root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=lambda r: self._install_python_shim(r, delay_hook),
        )
        self.assertEqual(res["historyTitles"], ["Video B", "Video A"])
        self.assertTrue(res["latestAvailable"])
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertEqual(res["statusKind"], "success")

    def test_settings_changing_history_limit_interleaved_with_refresh(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        # Fetch A copies automatically; Fetch B finishes with manualCopy.
        fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdout.write("clip-changed" if n == 4 else "clip-same")
"""
        # Hold the 3rd history call (limit=5) until saveSettings changes historyLimit to 0.
        delay_hook = """
if req.get("action") == "history":
    cfile = root / "history.count"
    n = int(cfile.read_text()) if cfile.exists() else 0
    n += 1
    cfile.write_text(str(n))
    if n == 3:
        (root / "history3.on_disk").write_text("1")
        deadline = time.monotonic() + 8
        while not (root / "release_history3.gate").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 5
  }
  property int phase: 0
  property var atLimit0: null
  property var atLimit1: null

  Process {
    id: waitHistory3
    command: ["test", "-f", "__ROOT__/history3.on_disk"]
    onExited: function(code) {
      if (code === 0 && phase === 3) {
        phase = 4
        // Change historyLimit from 5 -> 0 while limit-5 refresh is in flight.
        svc.saveSettings("en", false, 0)
        releaseHistory3.running = true
      }
    }
  }
  Process { id: releaseHistory3; command: ["touch", "__ROOT__/release_history3.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (phase === 1 && !svc.busy && !svc.historyLoading && svc.historyItems.length === 1) {
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (
        phase === 2 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc.historyItems.length === 2 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 3
        svc.refreshHistory()
      } else if (phase === 3 && !waitHistory3.running) {
        waitHistory3.running = true
      } else if (
        phase === 4 &&
        !releaseHistory3.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        atLimit0 = {
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind
        }
        phase = 5
        svc.saveSettings("en", false, 1)
      } else if (
        phase === 5 &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        atLimit1 = {
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind
        }
        phase = 6
        svc.saveSettings("en", false, 5)
      } else if (
        phase === 6 &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 7
        console.log("TEST_RESULT=" + JSON.stringify({
          atLimit0: atLimit0,
          atLimit1: atLimit1,
          atLimit5: {
            historyTitles: svc.historyItems.map(function(x) { return x.title }),
            latestAvailable: svc.latestAvailable,
            latestTitle: svc.latestTitle,
            statusKind: svc.statusKind
          }
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, _root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
            before_run=lambda r: self._install_python_shim(r, delay_hook),
        )
        self.assertEqual(
            res["atLimit0"],
            {
                "historyTitles": [],
                "latestAvailable": True,
                "latestTitle": "Video B",
                "statusKind": "manualCopy",
            },
        )
        self.assertEqual(
            res["atLimit1"],
            {
                "historyTitles": ["Video B"],
                "latestAvailable": True,
                "latestTitle": "Video B",
                "statusKind": "manualCopy",
            },
        )
        self.assertEqual(
            res["atLimit5"],
            {
                "historyTitles": ["Video B", "Video A"],
                "latestAvailable": True,
                "latestTitle": "Video B",
                "statusKind": "manualCopy",
            },
        )

    def _install_panel_ui_stubs(self, root: Path) -> None:
        (root / "Commons" / "qmldir").write_text(
            "module Commons\n"
            "Translations 1.0 Translations.qml\n"
            "singleton Util 1.0 Util.qml\n"
            "singleton Color 1.0 Color.qml\n"
            "singleton I18n 1.0 I18n.qml\n",
            encoding="utf-8",
        )
        (root / "Commons" / "Translations.qml").write_text(
            "import QtQuick\nQtObject {\n"
            "  property url directory\n"
            "  function t(k) { return String(k) }\n"
            "  function tn(k, n) { return String(k) }\n"
            "}\n",
            encoding="utf-8",
        )
        (root / "Commons" / "Color.qml").write_text(
            "pragma Singleton\nimport QtQuick\nQtObject {\n"
            "  property color accent: '#88c0d0'\n"
            "  property color urgent: '#bf616a'\n"
            "  property var popups: ({ background: '#2e3440', text: '#eceff4' })\n"
            "}\n",
            encoding="utf-8",
        )
        (root / "Commons" / "I18n.qml").write_text(
            "pragma Singleton\nimport QtQuick\nQtObject {\n"
            "  property string formatLocale: 'en_US'\n"
            "  function formatNumber(n) { return String(n) }\n"
            "}\n",
            encoding="utf-8",
        )

        ui_dir = root / "Ui"
        ui_dir.mkdir(parents=True, exist_ok=True)
        (ui_dir / "qmldir").write_text(
            "module Ui\n"
            "singleton Style 1.0 Style.qml\n"
            "singleton Border 1.0 Border.qml\n"
            "KeyboardPanel 1.0 KeyboardPanel.qml\n"
            "PanelHero 1.0 PanelHero.qml\n"
            "PanelActionButton 1.0 PanelActionButton.qml\n"
            "PanelSeparator 1.0 PanelSeparator.qml\n"
            "BorderSurface 1.0 BorderSurface.qml\n"
            "Button 1.0 Button.qml\n"
            "TextField 1.0 TextField.qml\n"
            "Dropdown 1.0 Dropdown.qml\n"
            "ToggleSwitch 1.0 ToggleSwitch.qml\n"
            "ConfirmDialog 1.0 ConfirmDialog.qml\n"
            "PanelSectionHeader 1.0 PanelSectionHeader.qml\n",
            encoding="utf-8",
        )
        (ui_dir / "Style.qml").write_text(
            "pragma Singleton\nimport QtQuick\nQtObject {\n"
            "  property int cornerRadius: 4\n"
            "  property int normalBorderWidth: 1\n"
            "  property var font: ({ body: 14, caption: 12, display: 20, family: 'sans', icon: 16 })\n"
            "  property var spacing: ({ controlGap: 6, controlHeight: 30, labelGap: 4, md: 6, xl: 12, xxl: 16, xxs: 2 })\n"
            "  function space(n) { return n }\n"
            "  function duration(ms) { return 0 }\n"
            "  function controlFill() { return '#2e3440' }\n"
            "  function hoverFillFor() { return '#3b4252' }\n"
            "  function normalFillFor() { return '#2e3440' }\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "Border.qml").write_text(
            "pragma Singleton\nimport QtQuick\nQtObject {\n"
            "  function controlSpec() { return ({}) }\n"
            "  function flat() { return ({}) }\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "KeyboardPanel.qml").write_text(
            "import QtQuick\nItem {\n"
            "  property var anchorItem: null\n"
            "  property var bar: null\n"
            "  property var owner: null\n"
            "  property bool open: false\n"
            "  property var focusTarget: null\n"
            "  property real contentWidth: 450\n"
            "  property real contentHeight: 600\n"
            "  function fittedContentWidth(w) { return w }\n"
            "  function fittedContentHeight(h, maxH) { return Math.min(h, maxH) }\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "PanelHero.qml").write_text(
            "import QtQuick\nItem {\n"
            "  property string title: ''\n"
            "  property string meta: ''\n"
            "  property string detail: ''\n"
            "  property color foreground: 'white'\n"
            "  property string fontFamily: ''\n"
            "  property Component iconComponent: null\n"
            "  property Component trailingControl: null\n"
            "  implicitHeight: 40\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "PanelActionButton.qml").write_text(
            "import QtQuick\nItem {\n"
            "  property int size: 26\n"
            "  property string iconText: ''\n"
            "  property string tooltipText: ''\n"
            "  property color foreground: 'white'\n"
            "  property color hoverColor: 'white'\n"
            "  property string fontFamily: ''\n"
            "  property bool outlined: false\n"
            "  property bool bordered: false\n"
            "  property bool focusable: true\n"
            "  property bool hasCursor: false\n"
            "  property int fontSize: 14\n"
            "  signal hovered(bool isHovered)\n"
            "  signal clicked()\n"
            "  implicitWidth: size\n"
            "  implicitHeight: size\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "PanelSeparator.qml").write_text(
            "import QtQuick\nItem { property color foreground: 'white'; implicitHeight: 1 }\n",
            encoding="utf-8",
        )
        (ui_dir / "BorderSurface.qml").write_text(
            "import QtQuick\nRectangle {\n"
            "  property var borderSpec: null\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "Button.qml").write_text(
            "import QtQuick\nItem {\n"
            "  property string text: ''\n"
            "  property string iconText: ''\n"
            "  property bool bordered: false\n"
            "  property bool selected: false\n"
            "  property bool focusable: true\n"
            "  property color foreground: 'white'\n"
            "  property color accent: 'white'\n"
            "  property string fontFamily: ''\n"
            "  signal clicked()\n"
            "  implicitHeight: 30\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "TextField.qml").write_text(
            "import QtQuick\nTextInput {\n"
            "  property string placeholderText: ''\n"
            "  property color foreground: 'white'\n"
            "  property color accent: 'white'\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "Dropdown.qml").write_text(
            "import QtQuick\nItem {\n"
            "  property int rowHeight: 30\n"
            "  property string label: ''\n"
            "  property string value: ''\n"
            "  property var options: []\n"
            "  property color foreground: 'white'\n"
            "  property color accent: 'white'\n"
            "  property string fontFamily: ''\n"
            "  property bool popupOpen: false\n"
            "  signal changed(string val)\n"
            "  function close() { popupOpen = false }\n"
            "  implicitHeight: 30\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "ToggleSwitch.qml").write_text(
            "import QtQuick\nItem {\n"
            "  property bool checked: false\n"
            "  property color foreground: 'white'\n"
            "  property color accent: 'white'\n"
            "  signal toggled()\n"
            "  implicitWidth: 36\n"
            "  implicitHeight: 20\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "ConfirmDialog.qml").write_text(
            "import QtQuick\nItem {\n"
            "  property bool opened: false\n"
            "  property string message: ''\n"
            "  property string cancelText: ''\n"
            "  property string confirmText: ''\n"
            "  property color background: 'black'\n"
            "  property color foreground: 'white'\n"
            "  property color selectedText: 'red'\n"
            "  property string fontFamily: ''\n"
            "  property int selectedIndex: 0\n"
            "  signal canceled()\n"
            "  signal confirmed()\n"
            "  function handleKey(ev) { return false }\n"
            "}\n",
            encoding="utf-8",
        )
        (ui_dir / "PanelSectionHeader.qml").write_text(
            "import QtQuick\nText {\n"
            "  property color foreground: 'white'\n"
            "  property string fontFamily: ''\n"
            "}\n",
            encoding="utf-8",
        )

    def test_state_stale_hides_stale_latest_and_disables_actions_in_panel_during_blocked_refresh(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property var beforeStale: null
  property var duringStale: null
  property var afterRefresh: null
  property var duringDeleteStale: null
  property var afterDelete: null

  Process { id: releaseTracks1; command: ["touch", "__ROOT__/tracks.gate"] }
  Process { id: removeTracksGate; command: ["rm", "-f", "__ROOT__/tracks.gate"] }

  function findLatestControls(item, out) {
    if (!item) return
    if (item.text === "banner.copyLatest") out.copyBtn = item
    if (item.text === "banner.exportLatest") out.exportBtn = item
    if (item.text === "banner.clearLatest") out.clearBtn = item
    if (item.text === "banner.latest.title" || item.text === "banner.manualCopy.title") {
      // Nearest BorderSurface parent is the Latest Result Banner.
      var p = item.parent
      while (p && p.borderSpec === undefined) p = p.parent
      if (p) out.banner = p
    }
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) findLatestControls(ch[i], out)
  }

  function snapshot() {
    var out = { banner: null, copyBtn: null, exportBtn: null, clearBtn: null }
    findLatestControls(panel, out)
    return {
      stateStale: svc.stateStale,
      busy: svc.busy,
      latestAvailable: svc.latestAvailable,
      latestTitle: svc.latestTitle,
      bannerVisible: out.banner ? out.banner.visible : null,
      copyEnabled: out.copyBtn ? out.copyBtn.enabled : null,
      exportEnabled: out.exportBtn ? out.exportBtn.enabled : null,
      clearEnabled: out.clearBtn ? out.clearBtn.enabled : null,
      exportOpen: panel.exportOpen
    }
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        // Open export for A so we also verify stateStale closes it automatically.
        panel._openExport("latest", svc.latestTitle)
        beforeStale = snapshot()
        phase = 2
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        // Intermediate state: Fetch B completed while slow tracks blocks history refresh!
        // Attempting to open export for latest must be ignored while stale.
        panel._openExport("latest", "Video A")
        duringStale = snapshot()
        phase = 3
        releaseTracks1.running = true
      } else if (
        phase === 3 &&
        !releaseTracks1.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        afterRefresh = snapshot()
        phase = 4
        removeTracksGate.running = true
      } else if (phase === 4 && !removeTracksGate.running) {
        phase = 5
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.deleteEntry("latest")
        duringDeleteStale = snapshot()
        releaseTracks1.running = true
      } else if (
        phase === 5 &&
        !releaseTracks1.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        afterDelete = snapshot()
        phase = 6
        console.log("TEST_RESULT=" + JSON.stringify({
          beforeStale: beforeStale,
          duringStale: duringStale,
          afterRefresh: afterRefresh,
          duringDeleteStale: duringDeleteStale,
          afterDelete: afterDelete
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, _root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=self._install_panel_ui_stubs,
        )
        self.assertFalse(res["beforeStale"]["stateStale"])
        self.assertTrue(res["beforeStale"]["bannerVisible"])
        self.assertEqual(res["beforeStale"]["latestTitle"], "Video A")
        self.assertTrue(res["beforeStale"]["exportOpen"])

        # During intermediate window after Fetch B while slow tracks blocks refresh:
        # stateStale MUST be true, Latest Result Banner MUST be hidden, actions disabled, export closed.
        self.assertTrue(res["duringStale"]["stateStale"])
        self.assertFalse(res["duringStale"]["busy"])
        self.assertFalse(res["duringStale"]["bannerVisible"])
        self.assertFalse(res["duringStale"]["copyEnabled"])
        self.assertFalse(res["duringStale"]["exportEnabled"])
        self.assertFalse(res["duringStale"]["clearEnabled"])
        self.assertFalse(res["duringStale"]["exportOpen"])

        # After authoritative refresh completes: stateStale clears and Video B is shown.
        self.assertFalse(res["afterRefresh"]["stateStale"])
        self.assertTrue(res["afterRefresh"]["bannerVisible"])
        self.assertEqual(res["afterRefresh"]["latestTitle"], "Video B")
        self.assertTrue(res["afterRefresh"]["copyEnabled"])
        self.assertTrue(res["afterRefresh"]["exportEnabled"])
        self.assertTrue(res["afterRefresh"]["clearEnabled"])

        # During deleteEntry("latest") in flight: stateStale is true, banner hidden, buttons disabled.
        self.assertTrue(res["duringDeleteStale"]["stateStale"])
        self.assertFalse(res["duringDeleteStale"]["bannerVisible"])
        self.assertFalse(res["duringDeleteStale"]["copyEnabled"])
        self.assertFalse(res["duringDeleteStale"]["exportEnabled"])
        self.assertFalse(res["duringDeleteStale"]["clearEnabled"])

        # After delete + refresh completes: stateStale clears and latest is gone.
        self.assertFalse(res["afterDelete"]["stateStale"])
        self.assertFalse(res["afterDelete"]["latestAvailable"])
        self.assertFalse(res["afterDelete"]["bannerVisible"])

        # Also verify error outcome (post-save wl-copy failure) hides stale A while refresh is blocked.
        fake_wl_copy_fail_b = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "copy.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdin.read()
if n >= 2:
    sys.stderr.write("clipboard unavailable\\n")
    sys.exit(1)
"""
        res_err, _root_err = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            fake_wl_copy=fake_wl_copy_fail_b,
            before_run=self._install_panel_ui_stubs,
        )
        self.assertTrue(res_err["duringStale"]["stateStale"])
        self.assertFalse(res_err["duringStale"]["bannerVisible"])
        self.assertFalse(res_err["duringStale"]["exportOpen"])
        self.assertFalse(res_err["afterRefresh"]["stateStale"])
        self.assertTrue(res_err["afterRefresh"]["bannerVisible"])
        self.assertEqual(res_err["afterRefresh"]["latestTitle"], "Video B")

    def test_state_stale_disables_history_row_actions_and_never_gets_stuck_on_failure_timeout_or_skip(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Text " + vid}]}]
}))
sys.exit(0)
"""
        # Subcase 1: history refresh fails (ok:false) after Fetch B at limit 0.
        fail_hook = """
if req.get("action") == "history":
    cfile = root / "history.count"
    n = int(cfile.read_text()) if cfile.exists() else 0
    n += 1
    cfile.write_text(str(n))
    if n == 2:
        sys.stdout.write(json.dumps({"ok": False, "error": "simulated history error"}) + "\\n")
        sys.stdout.flush()
        sys.exit(0)
"""
        shell_qml_fail = """
import QtQuick
import Quickshell
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0
  property var duringStale: null

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (
        phase === 2 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 3
        console.log("TEST_RESULT=" + JSON.stringify({
          stateStale: svc.stateStale,
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          lastError: svc.lastError
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_fail, _root = self._run_qml_scenario(
            shell_qml_fail,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=lambda r: self._install_python_shim(r, fail_hook),
        )
        self.assertFalse(res_fail["stateStale"])
        self.assertFalse(res_fail["latestAvailable"])
        self.assertEqual(res_fail["latestTitle"], "")
        self.assertEqual(res_fail["statusKind"], "error")
        self.assertIn("simulated history error", res_fail["lastError"])

        # Subcase 2: history refresh times out after Fetch B at limit 0.
        timeout_hook = """
if req.get("action") == "history":
    cfile = root / "history.count"
    n = int(cfile.read_text()) if cfile.exists() else 0
    n += 1
    cfile.write_text(str(n))
    if n == 2:
        time.sleep(5)
"""
        shell_qml_timeout = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0
  property var duringStale: null

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 2
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        duringStale = { stateStale: svc.stateStale }
        // Shorten the queued history refresh timeout so auxTimeoutTimer triggers quickly.
        var q = svc._auxQueue.slice()
        for (var i = 0; i < q.length; i++) {
          if (q[i].req && q[i].req.action === "history") q[i].timeoutMs = 150
        }
        svc._auxQueue = q
        phase = 3
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          duringStale: duringStale,
          stateStale: svc.stateStale,
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          statusKind: svc.statusKind,
          lastError: svc.lastError
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_to, _root = self._run_qml_scenario(
            shell_qml_timeout,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=lambda r: self._install_python_shim(r, timeout_hook),
        )
        self.assertTrue(res_to["duringStale"]["stateStale"])
        self.assertFalse(res_to["stateStale"])
        self.assertFalse(res_to["latestAvailable"])
        self.assertEqual(res_to["latestTitle"], "")
        self.assertEqual(res_to["statusKind"], "error")
        self.assertEqual(res_to["lastError"], "error.timeout")

        # Subcase 3: historyLimit > 0 row actions disabled while stale + skipped older refresh
        # keeps stateStale true until newer refresh finishes, then clears cleanly.
        shell_qml_rows_and_skip = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 1
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property var duringStaleRows: null
  property var duringClearStaleRows: null
  property var afterRefreshRows: null
  property var afterClearRows: null

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }
  Process { id: resetTracks; command: ["rm", "-f", "__ROOT__/tracks.gate"] }

  function findRowActionStates(item, out) {
    if (!item) return
    if (item.tooltipText === "history.copy") out.copy.push(item.enabled)
    if (item.tooltipText === "history.export") out.exp.push(item.enabled)
    if (item.tooltipText === "history.delete") out.del.push(item.enabled)
    if (item.tooltipText === "history.clear") out.clear.push(item.enabled)
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) findRowActionStates(ch[i], out)
  }

  function snapshotRows() {
    var out = { copy: [], exp: [], del: [], clear: [] }
    findRowActionStates(panel, out)
    out.stateStale = svc.stateStale
    out.historyTitles = svc.historyItems.map(function(x) { return x.title })
    return out
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc.historyItems.length === 1 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 2
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        // Enqueue a newer refresh so the first post-job history refresh gets skipped.
        svc.refreshHistory()
        duringStaleRows = snapshotRows()
        phase = 3
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        afterRefreshRows = snapshotRows()
        phase = 4
        resetTracks.running = true
      } else if (phase === 4 && !resetTracks.running) {
        phase = 5
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.clearHistory()
        duringClearStaleRows = snapshotRows()
        releaseTracks.running = true
      } else if (
        phase === 5 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        afterClearRows = snapshotRows()
        phase = 6
        console.log("TEST_RESULT=" + JSON.stringify({
          duringStaleRows: duringStaleRows,
          afterRefreshRows: afterRefreshRows,
          duringClearStaleRows: duringClearStaleRows,
          afterClearRows: afterClearRows
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_rows, _root = self._run_qml_scenario(
            shell_qml_rows_and_skip,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=self._install_panel_ui_stubs,
        )
        self.assertTrue(res_rows["duringStaleRows"]["stateStale"])
        self.assertEqual(res_rows["duringStaleRows"]["copy"], [False])
        self.assertEqual(res_rows["duringStaleRows"]["exp"], [False])
        self.assertEqual(res_rows["duringStaleRows"]["del"], [False])
        self.assertEqual(res_rows["duringStaleRows"]["clear"], [False])

        self.assertFalse(res_rows["afterRefreshRows"]["stateStale"])
        self.assertEqual(res_rows["afterRefreshRows"]["historyTitles"], ["Video B"])
        self.assertEqual(res_rows["afterRefreshRows"]["copy"], [True])
        self.assertEqual(res_rows["afterRefreshRows"]["exp"], [True])
        self.assertEqual(res_rows["afterRefreshRows"]["del"], [True])
        self.assertEqual(res_rows["afterRefreshRows"]["clear"], [True])

        self.assertTrue(res_rows["duringClearStaleRows"]["stateStale"])
        self.assertEqual(res_rows["duringClearStaleRows"]["copy"], [False])
        self.assertEqual(res_rows["duringClearStaleRows"]["exp"], [False])
        self.assertEqual(res_rows["duringClearStaleRows"]["del"], [False])
        self.assertEqual(res_rows["duringClearStaleRows"]["clear"], [False])

        self.assertFalse(res_rows["afterClearRows"]["stateStale"])
        self.assertEqual(res_rows["afterClearRows"]["historyTitles"], [])

    def test_blocker_delayed_export_cannot_reopen_overwrite_or_write_wrong_latest(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Body " + vid}]}]
}))
sys.exit(0)
"""
        # Subcase 1: exact blocker reproduction (queued export overwrite=false behind slow tracks
        # to existing "Video A.md", Fetch B completes while blocked, tracks releases).
        # Queued obsolete export must be dropped (never returns "exists", never reopens confirmDialog).
        def setup_existing_file(root: Path) -> None:
            self._install_panel_ui_stubs(root)
            dl = root / "home" / "Downloads"
            dl.mkdir(parents=True, exist_ok=True)
            (dl / "Video A.md").write_text("ORIGINAL A FILE\n", encoding="utf-8")

        shell_qml_repro = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
    onExportOverwriteNeeded: overwriteSignals += 1
    onExportCompleted: completedSignals += 1
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property int overwriteSignals: 0
  property int completedSignals: 0
  property string confirmAfterFetchB: ""
  property bool exportOpenAfterFetchB: true

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  function findConfirmDialog(item) {
    if (!item) return null
    if (item.cancelText !== undefined && item.confirmText !== undefined && item.opened !== undefined) {
      return item
    }
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findConfirmDialog(ch[i])
      if (found) return found
    }
    return null
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        // Open Export Latest for A, block aux queue with slow tracks, then submit Export Latest.
        panel._openExport("latest", svc.latestTitle)
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        panel._submitExport()
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        exportOpenAfterFetchB = panel.exportOpen
        confirmAfterFetchB = panel.confirmMode
        phase = 3
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        var dlg = findConfirmDialog(panel)
        var reopened = panel.confirmMode !== "" || (dlg && dlg.opened)
        if (reopened && dlg) {
          // Simulate user clicking confirm if the dialog was erroneously reopened.
          dlg.confirmed()
        }
        phase = 4
      } else if (
        phase === 4 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 5
        console.log("TEST_RESULT=" + JSON.stringify({
          exportOpenAfterFetchB: exportOpenAfterFetchB,
          confirmAfterFetchB: confirmAfterFetchB,
          finalConfirmMode: panel.confirmMode,
          finalExportOpen: panel.exportOpen,
          exportBusy: svc.exportBusy,
          overwriteSignals: overwriteSignals,
          completedSignals: completedSignals,
          latestTitle: svc.latestTitle,
          statusNotice: svc.statusNotice,
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml_repro,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=setup_existing_file,
        )
        self.assertFalse(res["exportOpenAfterFetchB"])
        self.assertEqual(res["confirmAfterFetchB"], "")
        self.assertEqual(res["finalConfirmMode"], "")
        self.assertFalse(res["finalExportOpen"])
        self.assertFalse(res["exportBusy"])
        self.assertEqual(res["overwriteSignals"], 0)
        self.assertEqual(res["completedSignals"], 0)
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertEqual(res["statusNotice"], "")
        self.assertEqual(
            (root / "home" / "Downloads" / "Video A.md").read_text(encoding="utf-8"),
            "ORIGINAL A FILE\n",
        )

        # Subcase 2: queued overwrite=true export behind slow tracks must be dropped when Fetch B runs
        # (never writes Video B over "Video A.md").
        shell_qml_queued_overwrite = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
    onExportCompleted: completedSignals += 1
  }
  property int phase: 0
  property int completedSignals: 0

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.exportEntry("latest", "__ROOT__/home/Downloads/Video A.md", true)
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          exportBusy: svc.exportBusy,
          completedSignals: completedSignals,
          statusNotice: svc.statusNotice,
          latestTitle: svc.latestTitle,
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_ow, root_ow = self._run_qml_scenario(
            shell_qml_queued_overwrite,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=setup_existing_file,
        )
        self.assertFalse(res_ow["exportBusy"])
        self.assertEqual(res_ow["completedSignals"], 0)
        self.assertEqual(res_ow["statusNotice"], "")
        self.assertEqual(res_ow["latestTitle"], "Video B")
        flat_notifs = [arg for call in res_ow["notifyCalls"] for arg in call]
        self.assertNotIn("notify.exported.title", flat_notifs)
        self.assertEqual(
            (root_ow / "home" / "Downloads" / "Video A.md").read_text(encoding="utf-8"),
            "ORIGINAL A FILE\n",
        )

        # Subcase 3: already-in-flight export response ("exists" or ok:true) delayed until after
        # Fetch B completes must be discarded (no overwrite reopen, no stale export notice/signal).
        delay_export_hook = """
if req.get("action") == "export":
    (root / "export.in_flight").write_text("1")
    deadline = time.monotonic() + 8
    while not (root / "release_export.gate").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
"""
        for mode in ("exists", "success"):
            with self.subTest(in_flight_export=mode):
                def setup_inflight(root: Path, _mode: str = mode) -> None:
                    self._install_panel_ui_stubs(root)
                    self._install_python_shim(root, delay_export_hook)
                    dl = root / "home" / "Downloads"
                    dl.mkdir(parents=True, exist_ok=True)
                    if _mode == "exists":
                        (dl / "Video A.md").write_text("ORIGINAL A FILE\n", encoding="utf-8")

                shell_qml_inflight = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
    onExportOverwriteNeeded: overwriteSignals += 1
    onExportCompleted: completedSignals += 1
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property int overwriteSignals: 0
  property int completedSignals: 0

  Process {
    id: waitExportInFlight
    command: ["test", "-f", "__ROOT__/export.in_flight"]
    onExited: function(code) {
      if (code === 0 && phase === 2) {
        phase = 3
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      }
    }
  }
  Process { id: releaseExport; command: ["touch", "__ROOT__/release_export.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        panel._openExport("latest", svc.latestTitle)
        panel._submitExport()
        phase = 2
      } else if (phase === 2 && !waitExportInFlight.running) {
        waitExportInFlight.running = true
      } else if (phase === 3 && !svc.busy) {
        phase = 4
        releaseExport.running = true
      } else if (
        phase === 4 &&
        !releaseExport.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 5
        console.log("TEST_RESULT=" + JSON.stringify({
          confirmMode: panel.confirmMode,
          exportOpen: panel.exportOpen,
          exportBusy: svc.exportBusy,
          overwriteSignals: overwriteSignals,
          completedSignals: completedSignals,
          statusNotice: svc.statusNotice,
          latestTitle: svc.latestTitle,
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
                res_inf, _root_inf = self._run_qml_scenario(
                    shell_qml_inflight,
                    fake_ytdlp=fake_ytdlp,
                    fake_wl_paste="import sys; sys.stdout.write('clip-same')",
                    before_run=setup_inflight,
                )
                self.assertEqual(res_inf["confirmMode"], "")
                self.assertFalse(res_inf["exportOpen"])
                self.assertFalse(res_inf["exportBusy"])
                self.assertEqual(res_inf["overwriteSignals"], 0)
                self.assertEqual(res_inf["completedSignals"], 0)
                self.assertEqual(res_inf["statusNotice"], "")
                self.assertEqual(res_inf["latestTitle"], "Video B")
                flat_notifs = [arg for call in res_inf["notifyCalls"] for arg in call]
                self.assertNotIn("notify.exported.title", flat_notifs)

    def test_pending_overwrite_and_clear_confirmations_invalidated_when_context_changes(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "BBBBBBBBBBB":
        (root / "fetch_b.started").write_text("1")
        deadline = time.monotonic() + 8
        while not (root / "release_b.gate").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Body " + vid}]}]
}))
sys.exit(0)
"""
        def setup_env(root: Path) -> None:
            self._install_panel_ui_stubs(root)
            dl = root / "home" / "Downloads"
            dl.mkdir(parents=True, exist_ok=True)
            (dl / "Video A.md").write_text("ORIGINAL A FILE\n", encoding="utf-8")

        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 5
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property string overwriteConfirmBeforeStartB: ""
  property string overwriteConfirmWhileBRunning: ""
  property string clearConfirmBeforeExternalChange: ""
  property string clearConfirmAfterExternalChange: ""

  Process { id: releaseB; command: ["touch", "__ROOT__/release_b.gate"] }
  Process {
    id: waitBStarted
    command: ["test", "-f", "__ROOT__/fetch_b.started"]
    onExited: function(code) {
      if (code === 0 && phase === 3) {
        overwriteConfirmWhileBRunning = panel.confirmMode
        phase = 4
        releaseB.running = true
      }
    }
  }
  Process {
    id: clearExternally
    command: [
      "python3", "-c",
      "import json, pathlib; p = pathlib.Path('__ROOT__/runtime/omarchy-transcript/latest.json'); d = json.loads(p.read_text()); d['id'] = '1799999999999_EEEEEEEEEEE_eeeeee'; d['title'] = 'Video External'; p.write_text(json.dumps(d))"
    ]
    onExited: {
      svc.refreshHistory()
      phase = 6
    }
  }

  function findClearButton(item) {
    if (!item) return null
    if (item.tooltipText === "history.clear") return item
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findClearButton(ch[i])
      if (found) return found
    }
    return null
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        panel._openExport("latest", svc.latestTitle)
        panel._submitExport()
        phase = 2
      } else if (phase === 2 && panel.confirmMode === "overwrite") {
        overwriteConfirmBeforeStartB = panel.confirmMode
        phase = 3
        // Starting Fetch B must immediately invalidate the pending overwrite confirmation!
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 3 && !waitBStarted.running) {
        waitBStarted.running = true
      } else if (
        phase === 4 &&
        !releaseB.running &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        var clearBtn = findClearButton(panel)
        if (clearBtn) clearBtn.clicked()
        clearConfirmBeforeExternalChange = panel.confirmMode
        phase = 5
        clearExternally.running = true
      } else if (
        phase === 6 &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        clearConfirmAfterExternalChange = panel.confirmMode
        phase = 7
        console.log("TEST_RESULT=" + JSON.stringify({
          overwriteConfirmBeforeStartB: overwriteConfirmBeforeStartB,
          overwriteConfirmWhileBRunning: overwriteConfirmWhileBRunning,
          clearConfirmBeforeExternalChange: clearConfirmBeforeExternalChange,
          clearConfirmAfterExternalChange: clearConfirmAfterExternalChange,
          latestTitle: svc.latestTitle
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, _root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=setup_env,
        )
        self.assertEqual(res["overwriteConfirmBeforeStartB"], "overwrite")
        self.assertEqual(res["overwriteConfirmWhileBRunning"], "")
        self.assertEqual(res["clearConfirmBeforeExternalChange"], "clear")
        self.assertEqual(res["clearConfirmAfterExternalChange"], "")
        self.assertEqual(res["latestTitle"], "Video External")

    def test_delayed_copy_dropped_on_context_change_and_tracks_superseded_or_busy(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks1.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        print(json.dumps({
            "id": vid, "title": "Tracks 1", "channel": "Ch", "duration": 60, "language": "en",
            "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
            "automatic_captions": {}
        }))
        sys.exit(0)
    if vid == "TRACKS22222":
        print(json.dumps({
            "id": vid, "title": "Tracks 2", "channel": "Ch", "duration": 60, "language": "pl",
            "subtitles": {"pl": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
            "automatic_captions": {}
        }))
        sys.exit(0)
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Body " + vid}]}]
}))
sys.exit(0)
"""
        # Fetch A copies automatically (pastes 1 & 2 same); Fetch B has clipboard change (paste 4 differs)
        # so Fetch B ends in manualCopy. A queued copy("latest") from A must be dropped and NOT copy B!
        fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdout.write("clip-changed" if n == 4 else "clip-same")
"""
        fake_wl_copy = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
data = sys.stdin.read()
log = root / "copied.log"
with log.open("a", encoding="utf-8") as fh:
    fh.write(data.splitlines()[0] + "\\n")
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0
  property var tracksAfterRelease1: null

  Process { id: releaseTracks1; command: ["touch", "__ROOT__/tracks1.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        // Start slow tracks1, queue copyEntry("latest") for A, then supersede tracks with tracks2,
        // and run Fetch B (which ends in manualCopy).
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.copyEntry("latest")
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS22222")
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        releaseTracks1.running = true
      } else if (
        phase === 3 &&
        !releaseTracks1.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          statusKind: svc.statusKind,
          latestTitle: svc.latestTitle,
          tracksUrl: svc.tracksUrl,
          trackIds: svc.tracks.map(function(t) { return t.id }),
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
            fake_wl_copy=fake_wl_copy,
        )
        copied_headers = (root / "copied.log").read_text(encoding="utf-8").splitlines()
        # Only Video A (from Fetch A auto-copy) should have been copied; queued copy("latest")
        # must NOT have copied Video B!
        self.assertEqual(copied_headers, ["# Video A"])
        self.assertEqual(res["statusKind"], "manualCopy")
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertEqual(res["tracksUrl"], "https://www.youtube.com/watch?v=TRACKS22222")
        # Tracks must be from TRACKS22222 (pl), not superseded TRACKS11111 (en).
        self.assertTrue(all("pl" in tid for tid in res["trackIds"]), res["trackIds"])
        flat_notifs = [arg for call in res["notifyCalls"] for arg in call]
        self.assertIn("notify.manualCopy.title", flat_notifs)

    def test_minor_tracks_failure_before_history_refresh_does_not_suppress_manual_copy(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "BADTRACKS11":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        sys.stderr.write("ERROR: Video unavailable\\n")
        sys.exit(1)
    print(json.dumps({
        "id": vid, "title": "Video B", "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Body B"}]}]
}))
sys.exit(0)
"""
        fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdout.write("clip-1" if n == 1 else "clip-2")
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.loadTracks("https://www.youtube.com/watch?v=BADTRACKS11")
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 1 && !svc.busy) {
        // Fetch B finished with copied:false (_pendingManualCopy = true), history refresh is queued
        // behind failing tracks. Release tracks so tracks fails BEFORE history refresh runs.
        phase = 2
        releaseTracks.running = true
      } else if (
        phase === 2 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 3
        console.log("TEST_RESULT=" + JSON.stringify({
          statusKind: svc.statusKind,
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, _root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
        )
        self.assertEqual(res["statusKind"], "manualCopy")
        self.assertTrue(res["latestAvailable"])
        self.assertEqual(res["latestTitle"], "Video B")
        flat_notifs = [arg for call in res["notifyCalls"] for arg in call]
        self.assertIn("notify.manualCopy.title", flat_notifs)

        # Subcase 2: an actual history refresh failure DOES suppress pending manual-copy notification,
        # even if a subsequent manual refreshHistory() succeeds.
        fail_first_history_hook = """
if req.get("action") == "history":
    cfile = root / "history.count"
    n = int(cfile.read_text()) if cfile.exists() else 0
    n += 1
    cfile.write_text(str(n))
    if n == 1:
        sys.stdout.write(json.dumps({"ok": False, "error": "refresh failed"}) + "\\n")
        sys.stdout.flush()
        sys.exit(0)
"""
        shell_qml_refresh_fail = """
import QtQuick
import Quickshell
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        // First post-job refresh failed -> trigger a second refresh; manualCopy must NOT fire.
        phase = 2
        svc.refreshHistory()
      } else if (
        phase === 2 &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 3
        console.log("TEST_RESULT=" + JSON.stringify({
          statusKind: svc.statusKind,
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res_rf, _root_rf = self._run_qml_scenario(
            shell_qml_refresh_fail,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
            before_run=lambda r: self._install_python_shim(r, fail_first_history_hook),
        )
        self.assertTrue(res_rf["latestAvailable"])
        self.assertEqual(res_rf["latestTitle"], "Video B")
        self.assertNotEqual(res_rf["statusKind"], "manualCopy")
        flat_rf_notifs = [arg for call in res_rf["notifyCalls"] for arg in call]
        self.assertNotIn("notify.manualCopy.title", flat_rf_notifs)

    def test_valid_overwrite_confirmation_succeeds_and_delayed_copy_and_tracks_preserve_status(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKSOK111":
        gate = root / "tracks_ok.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        print(json.dumps({
            "id": vid, "title": "Tracks OK", "channel": "Ch", "duration": 60, "language": "en",
            "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
            "automatic_captions": {}
        }))
        sys.exit(0)
    if vid == "FAILFETCH11":
        sys.stderr.write("ERROR: Private video\\n")
        sys.exit(1)
    print(json.dumps({
        "id": vid, "title": "Video A", "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Transcript A"}]}]
}))
sys.exit(0)
"""
        def setup_env(root: Path) -> None:
            self._install_panel_ui_stubs(root)
            dl = root / "home" / "Downloads"
            dl.mkdir(parents=True, exist_ok=True)
            (dl / "Video A.md").write_text("OLD CONTENT\n", encoding="utf-8")

        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property string noticeAfterOverwrite: ""
  property bool exportOpenAfterOverwrite: true
  property string confirmModeAfterOverwrite: "unset"
  property string statusBeforeTracksOk: ""
  property string errorBeforeTracksOk: ""

  Process { id: releaseTracksOk; command: ["touch", "__ROOT__/tracks_ok.gate"] }

  function findConfirmDialog(item) {
    if (!item) return null
    if (item.cancelText !== undefined && item.confirmText !== undefined && item.opened !== undefined) {
      return item
    }
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findConfirmDialog(ch[i])
      if (found) return found
    }
    return null
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        // Legitimate overwrite flow with unchanged context must still succeed.
        panel._openExport("latest", svc.latestTitle)
        panel._submitExport()
        phase = 2
      } else if (phase === 2 && panel.confirmMode === "overwrite") {
        var dlg = findConfirmDialog(panel)
        phase = 3
        dlg.confirmed()
      } else if (
        phase === 3 &&
        !svc.exportBusy &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        noticeAfterOverwrite = svc.statusNotice
        exportOpenAfterOverwrite = panel.exportOpen
        confirmModeAfterOverwrite = panel.confirmMode
        // Now verify delayed tracks success after a newer fetch error does NOT wipe the fetch error.
        phase = 4
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKSOK111")
        svc.fetchUrl("https://www.youtube.com/watch?v=FAILFETCH11", "")
      } else if (phase === 4 && !svc.busy) {
        statusBeforeTracksOk = svc.statusKind
        errorBeforeTracksOk = svc.lastError
        phase = 5
        releaseTracksOk.running = true
      } else if (
        phase === 5 &&
        !releaseTracksOk.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 6
        console.log("TEST_RESULT=" + JSON.stringify({
          exportOpen: exportOpenAfterOverwrite,
          confirmMode: confirmModeAfterOverwrite,
          statusNotice: noticeAfterOverwrite,
          statusBeforeTracksOk: statusBeforeTracksOk,
          errorBeforeTracksOk: errorBeforeTracksOk,
          statusAfterTracksOk: svc.statusKind,
          errorAfterTracksOk: svc.lastError,
          trackCount: svc.tracks.length
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=setup_env,
        )
        self.assertFalse(res["exportOpen"])
        self.assertEqual(res["confirmMode"], "")
        self.assertNotEqual(res["statusNotice"], "")
        exported_text = (root / "home" / "Downloads" / "Video A.md").read_text(encoding="utf-8")
        self.assertIn("Transcript A", exported_text)
        # Delayed tracks success must populate tracks WITHOUT clearing the newer fetch error.
        self.assertGreater(res["trackCount"], 0)
        self.assertEqual(res["statusBeforeTracksOk"], "error")
        self.assertEqual(res["statusAfterTracksOk"], "error")
        self.assertEqual(res["errorAfterTracksOk"], res["errorBeforeTracksOk"])
        self.assertNotEqual(res["errorAfterTracksOk"], "")

    def test_repro1_dispatched_export_overwrite_delayed_before_load_cannot_write_video_b(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Transcript " + vid}]}]
}))
sys.exit(0)
"""
        # Delay the already-dispatched overwrite export BEFORE transcript.py loads latest.json.
        before_hook = """
if req.get("action") == "export" and req.get("overwrite") is True:
    (root / "export_ow.dispatched").write_text("1")
    deadline = time.monotonic() + 8
    while not (root / "release_export_ow.gate").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
"""

        def setup_env(root: Path) -> None:
            self._install_panel_ui_stubs(root)
            self._install_python_shim(root, before_hook=before_hook)
            dl = root / "home" / "Downloads"
            dl.mkdir(parents=True, exist_ok=True)
            (dl / "Video A.md").write_text("ORIGINAL A FILE\n", encoding="utf-8")

        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
    onExportCompleted: completedSignals += 1
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property int completedSignals: 0
  property string idA: ""

  Process {
    id: waitExportDispatched
    command: ["test", "-f", "__ROOT__/export_ow.dispatched"]
    onExited: function(code) {
      if (code === 0 && phase === 3) {
        phase = 4
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      }
    }
  }
  Process { id: releaseExportOw; command: ["touch", "__ROOT__/release_export_ow.gate"] }

  function findConfirmDialog(item) {
    if (!item) return null
    if (item.cancelText !== undefined && item.confirmText !== undefined && item.opened !== undefined) {
      return item
    }
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findConfirmDialog(ch[i])
      if (found) return found
    }
    return null
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        idA = svc.latestId
        panel._openExport("latest", svc.latestTitle)
        panel._submitExport()
        phase = 2
      } else if (phase === 2 && panel.confirmMode === "overwrite") {
        var dlg = findConfirmDialog(panel)
        phase = 3
        dlg.confirmed()
      } else if (phase === 3 && !waitExportDispatched.running) {
        waitExportDispatched.running = true
      } else if (phase === 4 && !svc.busy) {
        phase = 5
        releaseExportOw.running = true
      } else if (
        phase === 5 &&
        !releaseExportOw.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 6
        console.log("TEST_RESULT=" + JSON.stringify({
          idA: idA,
          latestId: svc.latestId,
          latestTitle: svc.latestTitle,
          exportBusy: svc.exportBusy,
          completedSignals: completedSignals,
          statusNotice: svc.statusNotice,
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=setup_env,
        )
        self.assertEqual(
            (root / "home" / "Downloads" / "Video A.md").read_text(encoding="utf-8"),
            "ORIGINAL A FILE\n",
        )
        self.assertTrue(res["idA"])
        self.assertTrue(res["latestId"])
        self.assertNotEqual(res["idA"], res["latestId"])
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertFalse(res["exportBusy"])
        self.assertEqual(res["completedSignals"], 0)
        self.assertEqual(res["statusNotice"], "")
        flat_notifs = [arg for call in res["notifyCalls"] for arg in call]
        self.assertNotIn("notify.exported.title", flat_notifs)

    def test_delayed_copy_latest_before_load_cannot_copy_video_b(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    title = "Video A" if vid == "AAAAAAAAAAA" else "Video B"
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Transcript " + vid}]}]
}))
sys.exit(0)
"""
        # Fetch A copies automatically (pastes 1 & 2 match); Fetch B has clipboard change (paste 4 differs)
        # so B ends in manualCopy. Dispatched copy("latest") for A delayed before loading latest.json
        # must NOT copy Video B to clipboard!
        fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
sys.stdout.write("clip-changed" if n == 4 else "clip-same")
"""
        fake_wl_copy = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
data = sys.stdin.read()
with (root / "copied.log").open("a", encoding="utf-8") as fh:
    fh.write(data.splitlines()[0] + "\\n")
"""
        before_hook = """
if req.get("action") == "copy":
    (root / "copy.dispatched").write_text("1")
    deadline = time.monotonic() + 8
    while not (root / "release_copy.gate").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0

  Process {
    id: waitCopyDispatched
    command: ["test", "-f", "__ROOT__/copy.dispatched"]
    onExited: function(code) {
      if (code === 0 && phase === 2) {
        phase = 3
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      }
    }
  }
  Process { id: releaseCopy; command: ["touch", "__ROOT__/release_copy.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 2
        svc.copyEntry("latest", svc.resultGeneration, svc.latestId)
      } else if (phase === 2 && !waitCopyDispatched.running) {
        waitCopyDispatched.running = true
      } else if (phase === 3 && !svc.busy) {
        phase = 4
        releaseCopy.running = true
      } else if (
        phase === 4 &&
        !releaseCopy.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 5
        console.log("TEST_RESULT=" + JSON.stringify({
          statusKind: svc.statusKind,
          latestTitle: svc.latestTitle,
          latestId: svc.latestId
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
            fake_wl_copy=fake_wl_copy,
            before_run=lambda r: self._install_python_shim(r, before_hook=before_hook),
        )
        copied_headers = (root / "copied.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(copied_headers, ["# Video A"])
        self.assertEqual(res["statusKind"], "manualCopy")
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertTrue(res["latestId"])

    def test_repro2_delete_latest_behind_slow_tracks_cannot_delete_video_b(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Transcript " + vid}]}]
}))
sys.exit(0)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0
  property string idA: ""

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        idA = svc.latestId
        phase = 2
        // Aux queue blocked by slow tracks; click Delete Latest for A, then Fetch B.
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        svc.deleteEntry("latest", svc.resultGeneration, svc.latestId)
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          idA: idA,
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          latestId: svc.latestId,
          statusKind: svc.statusKind,
          lastError: svc.lastError
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
        )
        latest_path = root / "runtime" / "omarchy-transcript" / "latest.json"
        self.assertTrue(latest_path.is_file(), "Video B latest.json must not be deleted by pending delete of A")
        latest_data = json.loads(latest_path.read_text(encoding="utf-8"))
        self.assertEqual(latest_data["title"], "Video B")
        self.assertNotEqual(latest_data["id"], res["idA"])
        self.assertTrue(res["latestAvailable"])
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertEqual(res["latestId"], latest_data["id"])
        self.assertIn("changed", res["lastError"].lower())

    def test_repro2_clear_history_behind_slow_tracks_keeps_video_b(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Transcript " + vid}]}]
}))
sys.exit(0)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 5
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property string idA: ""

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  function findClearButton(item) {
    if (!item) return null
    if (item.tooltipText === "history.clear") return item
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findClearButton(ch[i])
      if (found) return found
    }
    return null
  }

  function findConfirmDialog(item) {
    if (!item) return null
    if (item.cancelText !== undefined && item.confirmText !== undefined && item.opened !== undefined) {
      return item
    }
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findConfirmDialog(ch[i])
      if (found) return found
    }
    return null
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc.historyItems.length === 1 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        idA = svc.historyItems[0].id
        // Block aux queue with slow tracks, open Clear History confirm and confirm it.
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        var clearBtn = findClearButton(panel)
        clearBtn.clicked()
        var dlg = findConfirmDialog(panel)
        dlg.confirmed()
        phase = 2
        // Fetch B AFTER confirming clear, while clear is still queued behind slow tracks.
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          idA: idA,
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          historyIds: svc.historyItems.map(function(x) { return x.id }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          latestId: svc.latestId
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=self._install_panel_ui_stubs,
        )
        entries_dir = root / "data" / "omarchy-transcript" / "entries"
        index_data = json.loads((root / "data" / "omarchy-transcript" / "index.json").read_text(encoding="utf-8"))
        latest_data = json.loads((root / "runtime" / "omarchy-transcript" / "latest.json").read_text(encoding="utf-8"))

        # Video A must be removed; Video B must survive in index.json, entries/, and latest.json.
        self.assertEqual([x["title"] for x in index_data], ["Video B"])
        id_b = index_data[0]["id"]
        self.assertNotEqual(id_b, res["idA"])
        self.assertFalse((entries_dir / f"{res['idA']}.json").exists())
        self.assertTrue((entries_dir / f"{id_b}.json").is_file())
        self.assertEqual(latest_data["id"], id_b)
        self.assertEqual(res["historyTitles"], ["Video B"])
        self.assertEqual(res["historyIds"], [id_b])
        self.assertTrue(res["latestAvailable"])
        self.assertEqual(res["latestTitle"], "Video B")
        self.assertEqual(res["latestId"], id_b)

    def test_clear_history_is_unavailable_while_fetch_is_running(self) -> None:
        fake_ytdlp = """
import json, sys, time
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
root = Path(sys.argv[0]).resolve().parent.parent
if "--dump-single-json" in args:
    if vid == "TRACKS11111":
        gate = root / "tracks.gate"
        deadline = time.monotonic() + 8
        while not gate.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
    title = "Video A" if vid == "AAAAAAAAAAA" else ("Video B" if vid == "BBBBBBBBBBB" else "Tracks")
    print(json.dumps({
        "id": vid, "title": title, "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Transcript " + vid}]}]
}))
sys.exit(0)
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 5
  }
  P.TranscriptPanel {
    id: panel
    service: svc
    open: true
  }
  property int phase: 0
  property string idA: ""
  property bool enabledIdle: false
  property bool enabledBusy: true
  property string modeBusy: ""
  property bool sentBusy: true

  Process { id: releaseTracks; command: ["touch", "__ROOT__/tracks.gate"] }

  function findClearButton(item) {
    if (!item) return null
    if (item.tooltipText === "history.clear") return item
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findClearButton(ch[i])
      if (found) return found
    }
    return null
  }

  function findConfirmDialog(item) {
    if (!item) return null
    if (item.cancelText !== undefined && item.confirmText !== undefined && item.opened !== undefined) {
      return item
    }
    var ch = item.children || []
    for (var i = 0; i < ch.length; i++) {
      var found = findConfirmDialog(ch[i])
      if (found) return found
    }
    return null
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0 && !svc.historyLoading && svc._auxCurrent === null && svc._auxQueue.length === 0) {
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc.historyItems.length === 1 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        idA = svc.historyItems[0].id
        svc.loadTracks("https://www.youtube.com/watch?v=TRACKS11111")
        var clearBtn = findClearButton(panel)
        enabledIdle = clearBtn.enabled
        // An already open confirmation must close when the fetch starts.
        clearBtn.clicked()
        phase = 2
        svc.fetchUrl("https://www.youtube.com/watch?v=BBBBBBBBBBB", "")
        enabledBusy = clearBtn.enabled
        clearBtn.clicked()
        modeBusy = panel.confirmMode
        findConfirmDialog(panel).confirmed()
        sentBusy = svc.clearHistory(svc.resultGeneration)
      } else if (phase === 2 && !svc.busy) {
        phase = 3
        releaseTracks.running = true
      } else if (
        phase === 3 &&
        !releaseTracks.running &&
        !svc.tracksLoading &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 4
        console.log("TEST_RESULT=" + JSON.stringify({
          idA: idA,
          enabledIdle: enabledIdle, enabledBusy: enabledBusy, modeBusy: modeBusy, sentBusy: sentBusy,
          enabledAfter: findClearButton(panel).enabled,
          historyTitles: svc.historyItems.map(function(x) { return x.title }),
          historyIds: svc.historyItems.map(function(x) { return x.id }),
          latestAvailable: svc.latestAvailable,
          latestTitle: svc.latestTitle,
          latestId: svc.latestId
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste="import sys; sys.stdout.write('clip-same')",
            before_run=self._install_panel_ui_stubs,
        )
        self.assertTrue(res["enabledIdle"])
        self.assertFalse(res["enabledBusy"])
        self.assertEqual(res["modeBusy"], "")
        self.assertFalse(res["sentBusy"])
        self.assertTrue(res["enabledAfter"])
        self.assertEqual(res["historyTitles"], ["Video B", "Video A"])
        self.assertEqual(res["latestTitle"], "Video B")

    def test_latest_refusal_without_id_external_replacement_recovery_and_same_title_manual_copy(self) -> None:
        fake_ytdlp = """
import json, sys
from pathlib import Path
args = sys.argv[1:]
vid = args[-1].split("v=")[-1]
if "--dump-single-json" in args:
    print(json.dumps({
        "id": vid, "title": "Shared Title", "channel": "Ch", "duration": 60, "language": "en",
        "subtitles": {"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
        "automatic_captions": {}
    }))
    sys.exit(0)
out = args[args.index("-o") + 1]
Path(out + ".en.json3").write_text(json.dumps({
    "events": [{"tStartMs": 0, "dDurationMs": 1000, "segs": [{"utf8": "Transcript " + vid}]}]
}))
sys.exit(0)
"""
        # Fetch 1 (A): clipboard matches -> auto-copied.
        # Fetch 2 (C): clipboard changes during fetch -> copied:false, but before post-job refresh
        # an external replacement swaps latest.json to a DIFFERENT record with the SAME title!
        fake_wl_paste = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
p = root / "paste.count"
n = int(p.read_text()) if p.exists() else 0
n += 1
p.write_text(str(n))
if n == 4:
    # Second clipboard check of Fetch C (after save_result): swap latest.json externally with same title.
    latest_path = root / "runtime" / "omarchy-transcript" / "latest.json"
    import json
    d = json.loads(latest_path.read_text(encoding="utf-8"))
    d["id"] = "1799999999999_DDDDDDDDDDD_dddddd"
    d["markdown"] = "# Shared Title\\n\\n## Transcript\\n\\nExternal same title\\n"
    latest_path.write_text(json.dumps(d), encoding="utf-8")
    sys.stdout.write("clip-changed")
    sys.exit(0)
sys.stdout.write("clip-same")
"""
        fake_wl_copy = """
import sys
from pathlib import Path
root = Path(sys.argv[0]).resolve().parent.parent
data = sys.stdin.read()
with (root / "copied.log").open("a", encoding="utf-8") as fh:
    fh.write(data.splitlines()[-1] + "\\n")
"""
        shell_qml = """
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import "./Plugin" as P

ShellRoot {
  P.Service {
    id: svc
    historyLimit: 0
  }
  property int phase: 0
  property var refusedWithoutId: null
  property string errorAfterExternalMismatch: ""
  property string latestIdAfterExternalMismatch: ""

  Process {
    id: replaceLatestExternally
    command: [
      "python3", "-c",
      "import json, pathlib; p = pathlib.Path('__ROOT__/runtime/omarchy-transcript/latest.json'); d = json.loads(p.read_text()); d['id'] = '1788888888888_BBBBBBBBBBB_bbbbbb'; d['markdown'] = chr(10).join(['# Shared Title', '', '## Transcript', '', 'External B', '']); p.write_text(json.dumps(d))"
    ]
    onExited: {
      phase = 3
      // Still holding A's latestId -> must fail with understandable mismatch error and refresh to B.
      svc.copyEntry("latest")
    }
  }

  Timer {
    interval: 40
    repeat: true
    running: true
    onTriggered: {
      if (phase === 0) {
        // Without latestId, Service.qml must refuse all "latest" actions without enqueueing.
        var c = svc.copyEntry("latest")
        var e = svc.exportEntry("latest", "__ROOT__/out.md", false)
        var d = svc.deleteEntry("latest")
        refusedWithoutId = {
          copy: c,
          exp: e,
          del: d,
          queueLen: svc._auxQueue.length,
          stateStale: svc.stateStale,
          exportBusy: svc.exportBusy
        }
        phase = 1
        svc.fetchUrl("https://www.youtube.com/watch?v=AAAAAAAAAAA", "")
      } else if (
        phase === 1 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 2
        replaceLatestExternally.running = true
      } else if (
        phase === 3 &&
        !replaceLatestExternally.running &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        errorAfterExternalMismatch = svc.lastError
        latestIdAfterExternalMismatch = svc.latestId
        phase = 4
        // Retrying copyEntry("latest") now uses refreshed B latestId and succeeds!
        svc.copyEntry("latest")
      } else if (
        phase === 4 &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 5
        // Fetch C with copied:false, externally replaced with same title before refresh ->
        // must NOT promote manualCopy banner or fire manualCopy notification!
        svc.fetchUrl("https://www.youtube.com/watch?v=CCCCCCCCCCC", "")
      } else if (
        phase === 5 &&
        !svc.busy &&
        !svc.historyLoading &&
        svc._auxCurrent === null &&
        svc._auxQueue.length === 0
      ) {
        phase = 6
        console.log("TEST_RESULT=" + JSON.stringify({
          refusedWithoutId: refusedWithoutId,
          errorAfterExternalMismatch: errorAfterExternalMismatch,
          latestIdAfterExternalMismatch: latestIdAfterExternalMismatch,
          finalStatusKind: svc.statusKind,
          finalLatestId: svc.latestId,
          finalLatestTitle: svc.latestTitle,
          notifyCalls: Util.calls
        }))
        Qt.quit()
      }
    }
  }

  Timer {
    interval: 10000
    running: true
    onTriggered: Qt.quit()
  }
}
"""
        res, root = self._run_qml_scenario(
            shell_qml,
            fake_ytdlp=fake_ytdlp,
            fake_wl_paste=fake_wl_paste,
            fake_wl_copy=fake_wl_copy,
        )
        self.assertEqual(
            res["refusedWithoutId"],
            {
                "copy": False,
                "exp": False,
                "del": False,
                "queueLen": 0,
                "stateStale": False,
                "exportBusy": False,
            },
        )
        self.assertIn("changed", res["errorAfterExternalMismatch"].lower())
        self.assertEqual(res["latestIdAfterExternalMismatch"], "1788888888888_BBBBBBBBBBB_bbbbbb")
        copied_lines = (root / "copied.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(copied_lines, ["Transcript AAAAAAAAAAA", "External B"])
        self.assertEqual(res["finalStatusKind"], "idle")
        self.assertEqual(res["finalLatestId"], "1799999999999_DDDDDDDDDDD_dddddd")
        self.assertEqual(res["finalLatestTitle"], "Shared Title")
        flat_notifs = [arg for call in res["notifyCalls"] for arg in call]
        self.assertNotIn("notify.manualCopy.title", flat_notifs)


if __name__ == "__main__":
    unittest.main()
