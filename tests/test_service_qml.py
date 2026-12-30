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
            {"ok": True, "items": [], "latestAvailable": False, "latestTitle": ""},
        )

        self.storage.save_result(_make_record("1700000000001_dQw4w9WgXcQ_aaaaaa", "Only Latest"), limit=0)
        res1 = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertEqual(
            res1,
            {"ok": True, "items": [], "latestAvailable": True, "latestTitle": "Only Latest"},
        )

        # Deleting a non-latest entry preserves latest; deleting the latest entry clears latest.
        self.storage.save_result(_make_record("1700000000002_dQw4w9WgXcQ_bbbbbb", "Entry A"), limit=5)
        self.storage.save_result(_make_record("1700000000003_dQw4w9WgXcQ_cccccc", "Entry B"), limit=5)
        self.storage.delete_entry("1700000000002_dQw4w9WgXcQ_bbbbbb")
        res2 = transcript.handle_request({"action": "history", "limit": 5}, storage=self.storage)
        self.assertTrue(res2["latestAvailable"])
        self.assertEqual(res2["latestTitle"], "Entry B")
        self.assertEqual([x["title"] for x in res2["items"]], ["Entry B"])

        self.storage.delete_entry("1700000000003_dQw4w9WgXcQ_cccccc")
        res3 = transcript.handle_request({"action": "history", "limit": 5}, storage=self.storage)
        self.assertFalse(res3["latestAvailable"])
        self.assertEqual(res3["latestTitle"], "")
        self.assertEqual(res3["items"], [])

    def test_history_fails_closed_for_symlink_and_corrupt_latest(self) -> None:
        self.storage.runtime_dir.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside.json"
        outside.write_text(json.dumps(_make_record("1700000000001_dQw4w9WgXcQ_aaaaaa", "Outside")), encoding="utf-8")
        self.storage.latest_path.symlink_to(outside)

        res_sym = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertFalse(res_sym["latestAvailable"])
        self.assertEqual(res_sym["latestTitle"], "")

        self.storage.latest_path.unlink()
        self.storage.latest_path.write_text("{not-json", encoding="utf-8")
        res_bad = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertFalse(res_bad["latestAvailable"])
        self.assertEqual(res_bad["latestTitle"], "")

        self.storage.latest_path.write_text(json.dumps({"title": "Missing Markdown"}), encoding="utf-8")
        res_missing_md = transcript.handle_request({"action": "history", "limit": 0}, storage=self.storage)
        self.assertFalse(res_missing_md["latestAvailable"])
        self.assertEqual(res_missing_md["latestTitle"], "")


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

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory chmod 0500")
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
    command: ["chmod", "500", "__ROOT__/data/omarchy-transcript/entries"]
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


if __name__ == "__main__":
    unittest.main()
