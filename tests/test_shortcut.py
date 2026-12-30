#!/usr/bin/env python3
"""Offline temp-file tests for Quick Copy shortcut management.

Uses a fake hyprctl executable on PATH and isolated XDG_CONFIG_HOME temp dirs.
Never touches the real ~/.config/hypr/bindings.lua or live Hyprland state.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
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


QUICK_LINE = (
    'o.bind("SUPER + SHIFT + Y", "Transcript Quick Copy", '
    '"omarchy-shell io.github.minisiowo.transcript.service quick")'
)
PANEL_LINE = (
    'o.bind("SUPER + ALT + Y", "Transcript Panel", '
    '"omarchy-shell io.github.minisiowo.transcript.service toggle")'
)


def _write_fake_hyprctl(bin_dir: Path, state_file: Path) -> Path:
    script = bin_dir / "hyprctl"
    script.write_text(
        f"""#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path

state = json.loads(Path({str(state_file)!r}).read_text(encoding="utf-8"))
args = sys.argv[1:]

def parse_lua_quick_bind(path_str):
    p = Path(path_str)
    if not p.is_file():
        return None
    text = p.read_text(encoding="utf-8")
    m = re.search(
        r'^\\s*o\\.bind\\("([^"]+)",\\s*"Transcript Quick Copy",\\s*'
        r'"omarchy-shell io\\.github\\.minisiowo\\.transcript\\.service quick"\\)\\s*$',
        text,
        re.MULTILINE,
    )
    if not m:
        return None
    mods = {{"SUPER": 64, "CTRL": 4, "ALT": 8, "SHIFT": 1}}
    parts = [x.strip().upper() for x in m.group(1).split("+")]
    mask = 0
    for mod in parts[:-1]:
        mask |= mods.get(mod, 0)
    return {{"modmask": mask, "key": parts[-1], "keycode": 0, "description": "Transcript Quick Copy", "dispatcher": "exec", "arg": "omarchy-shell io.github.minisiowo.transcript.service quick"}}

if args == ["reload"]:
    log = state.setdefault("reloads", 0)
    state["reloads"] = log + 1
    if state.get("concurrent_edit_on_reload"):
        Path(state["bindings_path"]).write_text("-- external edit\\n", encoding="utf-8")
    elif state.get("reload_updates_active", True) and not state.get("fail_reload"):
        parsed = parse_lua_quick_bind(state["bindings_path"])
        binds = [b for b in state.get("binds", []) if b.get("description") != "Transcript Quick Copy"]
        if parsed and not state.get("drop_active_after_reload"):
            binds.append(parsed)
        state["binds"] = binds
    Path({str(state_file)!r}).write_text(json.dumps(state), encoding="utf-8")
    if state.get("fail_reload"):
        sys.stderr.write("reload failed\\n")
        raise SystemExit(1)
    print("ok")
    raise SystemExit(0)

if args == ["configerrors", "-j"]:
    errors = state.get("configerrors", [""])
    print(json.dumps(errors))
    raise SystemExit(0)

if args == ["binds", "-j"]:
    print(json.dumps(state.get("binds", [])))
    raise SystemExit(0)

sys.stderr.write(f"unexpected hyprctl args: {{args}}\\n")
raise SystemExit(2)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class TestQuickCopyShortcut(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config_home = self.root / "config"
        self.hypr_dir = self.config_home / "hypr"
        self.hypr_dir.mkdir(parents=True)
        self.bindings_path = self.hypr_dir / "bindings.lua"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.state_file = self.root / "hyprctl_state.json"

        self.base_binds = [
            {
                "modmask": 65,
                "key": "Y",
                "keycode": 0,
                "description": "Transcript Quick Copy",
                "dispatcher": "exec",
                "arg": transcript.QUICK_COPY_COMMAND,
            },
            {
                "modmask": 72,
                "key": "Y",
                "keycode": 0,
                "description": "Transcript Panel",
                "dispatcher": "exec",
                "arg": "omarchy-shell io.github.minisiowo.transcript.service toggle",
            },
            {
                "modmask": 65,
                "key": "B",
                "keycode": 0,
                "description": "Browser",
                "dispatcher": "exec",
                "arg": "omarchy-launch-browser",
            },
        ]
        self._set_state(binds=self.base_binds, configerrors=[""])
        _write_fake_hyprctl(self.bin_dir, self.state_file)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _set_state(self, **kwargs) -> None:
        state = {
            "bindings_path": str(self.bindings_path),
            "binds": self.base_binds,
            "configerrors": [""],
            "reloads": 0,
        }
        state.update(kwargs)
        self.state_file.write_text(json.dumps(state), encoding="utf-8")

    def _read_state(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def _run_backend(self, payload: dict) -> dict:
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.config_home)
        env["PATH"] = f"{self.bin_dir}{os.pathsep}{env.get('PATH', '')}"
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "transcript.py")],
            input=(json.dumps(payload) + "\n").encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr.decode("utf-8", errors="replace"))
        return json.loads(proc.stdout.decode("utf-8"))

    def test_symlink_and_user_backup_are_preserved(self) -> None:
        original = self.bindings_path.with_name("bindings.lua.bak")
        original.write_text(QUICK_LINE)
        self.bindings_path.unlink(missing_ok=True)
        self.bindings_path.symlink_to(original)
        req = {"action": "shortcutSet", "chord": "CTRL + SHIFT + F9"}
        self.assertFalse(self._run_backend(req)["ok"])
        self.assertTrue(self.bindings_path.is_symlink())
        self.bindings_path.unlink()
        self.bindings_path.write_text(QUICK_LINE)
        self.assertTrue(self._run_backend(req)["ok"])
        self.assertEqual(original.read_text(), QUICK_LINE)

    def test_get_and_set_preserves_rest_byte_for_byte(self) -> None:
        original = (
            "-- Header comment with unicode: zażółć\r\n"
            'o.bind("SUPER + SHIFT + B", "Browser", { omarchy = "browser" })\r\n'
            f"  {PANEL_LINE}\r\n"
            f"  {QUICK_LINE}  \r\n"
            "-- Trailing comment no newline"
        )
        self.bindings_path.write_bytes(original.encode("utf-8"))

        got = self._run_backend({"action": "shortcutGet"})
        self.assertTrue(got["ok"])
        self.assertTrue(got["configured"])
        self.assertEqual(got["chord"], "SUPER + SHIFT + Y")
        self.assertTrue(got["active"])
        self.assertEqual(got["activeChord"], "SUPER + SHIFT + Y")
        self.assertFalse(got["custom"])

        res = self._run_backend({"action": "shortcutSet", "chord": "shift+ctrl+f9"})
        self.assertTrue(res["ok"], msg=res)
        self.assertEqual(res["chord"], "CTRL + SHIFT + F9")
        self.assertTrue(res["changed"])

        expected = original.replace("SUPER + SHIFT + Y", "CTRL + SHIFT + F9", 1)
        self.assertEqual(self.bindings_path.read_bytes(), expected.encode("utf-8"))

        backup = self.bindings_path.with_name("bindings.lua.omarchy-transcript.bak")
        self.assertTrue(backup.is_file())
        self.assertEqual(backup.read_bytes(), original.encode("utf-8"))

        state = self._read_state()
        self.assertEqual(state["reloads"], 1)
        active = [b for b in state["binds"] if b["description"] == "Transcript Quick Copy"]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["modmask"], 5)
        self.assertEqual(active[0]["key"], "F9")

    def test_set_adds_bind_when_absent(self) -> None:
        original = f"{PANEL_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))
        self._set_state(
            binds=[b for b in self.base_binds if b["description"] != "Transcript Quick Copy"]
        )

        res = self._run_backend({"action": "shortcutSet", "chord": "SUPER + ALT + T"})
        self.assertTrue(res["ok"], msg=res)
        self.assertEqual(res["chord"], "SUPER + ALT + T")
        content = self.bindings_path.read_text(encoding="utf-8")
        self.assertTrue(content.startswith(original))
        self.assertIn(
            'o.bind("SUPER + ALT + T", "Transcript Quick Copy", '
            '"omarchy-shell io.github.minisiowo.transcript.service quick")\n',
            content,
        )

    def test_set_same_chord_is_noop(self) -> None:
        original = f"{PANEL_LINE}\n{QUICK_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))
        res = self._run_backend({"action": "shortcutSet", "chord": "SHIFT + SUPER + y"})
        self.assertTrue(res["ok"], msg=res)
        self.assertFalse(res["changed"])
        self.assertEqual(res["chord"], "SUPER + SHIFT + Y")
        self.assertEqual(self._read_state()["reloads"], 0)
        self.assertEqual(self.bindings_path.read_bytes(), original.encode("utf-8"))

    def test_invalid_chords_rejected_without_touching_file(self) -> None:
        original = f"{QUICK_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))
        bad_chords = [
            "",
            "   ",
            "Y",
            "F1",
            "SUPER + ",
            "SUPER + SUPER + Y",
            "HYPER + Y",
            "SUPER + SPACE",
            "SUPER + F13",
            'SUPER + Y", "x", "os.execute(\'id\')',
            "SUPER + Y\n",
            "SUPER + A + B",
            None,
            123,
        ]
        for chord in bad_chords:
            with self.subTest(chord=chord):
                res = self._run_backend({"action": "shortcutSet", "chord": chord})
                self.assertFalse(res["ok"])
                self.assertEqual(self.bindings_path.read_bytes(), original.encode("utf-8"))

    def test_conflict_with_panel_and_other_binds_rejected(self) -> None:
        original = f"{PANEL_LINE}\n{QUICK_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))

        # Conflict with Transcript Panel (modmask 72, key Y)
        res_panel = self._run_backend({"action": "shortcutSet", "chord": "SUPER + ALT + Y"})
        self.assertFalse(res_panel["ok"])
        self.assertIn("Transcript Panel", res_panel["error"])

        # Conflict with Browser (modmask 65, key B)
        res_browser = self._run_backend({"action": "shortcutSet", "chord": "SUPER + SHIFT + B"})
        self.assertFalse(res_browser["ok"])
        self.assertIn("Browser", res_browser["error"])

        self.assertEqual(self.bindings_path.read_bytes(), original.encode("utf-8"))
        self.assertEqual(self._read_state()["reloads"], 0)

    def test_rejects_custom_and_ambiguous_bindings(self) -> None:
        # Custom rebind syntax
        custom = (
            'o.rebind("SUPER + SHIFT + Y", "Transcript Quick Copy", '
            '"omarchy-shell io.github.minisiowo.transcript.service quick")\n'
        )
        self.bindings_path.write_text(custom, encoding="utf-8")
        got = self._run_backend({"action": "shortcutGet"})
        self.assertTrue(got["ok"])
        self.assertTrue(got["custom"])
        res = self._run_backend({"action": "shortcutSet", "chord": "SUPER + SHIFT + T"})
        self.assertFalse(res["ok"])
        self.assertIn("custom", res["error"].lower())
        self.assertEqual(self.bindings_path.read_text(encoding="utf-8"), custom)

        # Ambiguous duplicate managed bindings
        dup = f"{QUICK_LINE}\n{QUICK_LINE}\n"
        self.bindings_path.write_text(dup, encoding="utf-8")
        res_dup = self._run_backend({"action": "shortcutSet", "chord": "SUPER + SHIFT + T"})
        self.assertFalse(res_dup["ok"])
        self.assertIn("multiple", res_dup["error"].lower())
        self.assertEqual(self.bindings_path.read_text(encoding="utf-8"), dup)

    def test_rollback_on_configerrors(self) -> None:
        original = f"{PANEL_LINE}\n{QUICK_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))
        self._set_state(configerrors=["   ", "Syntax error on line 4"])

        res = self._run_backend({"action": "shortcutSet", "chord": "SUPER + SHIFT + T"})
        self.assertFalse(res["ok"])
        self.assertIn("Syntax error on line 4", res["error"])
        self.assertIn("rolled back", res["error"].lower())
        self.assertEqual(self.bindings_path.read_bytes(), original.encode("utf-8"))

    def test_rollback_on_reload_failure(self) -> None:
        original = f"{PANEL_LINE}\n{QUICK_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))
        self._set_state(fail_reload=True)

        res = self._run_backend({"action": "shortcutSet", "chord": "SUPER + SHIFT + T"})
        self.assertFalse(res["ok"])
        self.assertIn("rolled back", res["error"].lower())
        self.assertEqual(self.bindings_path.read_bytes(), original.encode("utf-8"))

    def test_rollback_on_active_bind_mismatch(self) -> None:
        original = f"{PANEL_LINE}\n{QUICK_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))
        self._set_state(drop_active_after_reload=True)

        res = self._run_backend({"action": "shortcutSet", "chord": "SUPER + SHIFT + T"})
        self.assertFalse(res["ok"])
        self.assertIn("active", res["error"].lower())
        self.assertIn("rolled back", res["error"].lower())
        self.assertEqual(self.bindings_path.read_bytes(), original.encode("utf-8"))

    def test_concurrent_edit_during_reload_not_clobbered(self) -> None:
        original = f"{PANEL_LINE}\n{QUICK_LINE}\n"
        self.bindings_path.write_bytes(original.encode("utf-8"))
        self._set_state(
            configerrors=["boom"],
            concurrent_edit_on_reload=True,
        )

        res = self._run_backend({"action": "shortcutSet", "chord": "SUPER + SHIFT + T"})
        self.assertFalse(res["ok"])
        self.assertIn("changed externally", res["error"].lower())
        # Must NOT overwrite the external edit during rollback
        self.assertEqual(self.bindings_path.read_text(encoding="utf-8"), "-- external edit\n")

    def test_hyprctl_output_overflow_aborts_mid_stream_and_kills_process_group(self) -> None:
        for stream_name, limit_attr in (
            ("stdout", "MAX_HYPRCTL_STDOUT_BYTES"),
            ("stderr", "MAX_HYPRCTL_STDERR_BYTES"),
        ):
            with self.subTest(stream=stream_name):
                child_pid_file = self.root / f"hyprctl_{stream_name}.pid"
                grand_pid_file = self.root / f"hyprctl_{stream_name}_grand.pid"
                fake_hyprctl = self.bin_dir / "hyprctl"
                fake_hyprctl.write_text(
                    f"""#!/usr/bin/env python3
import os, subprocess, sys, time
from pathlib import Path
Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding="utf-8")
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path({str(grand_pid_file)!r}).write_text(str(grand.pid), encoding="utf-8")
target = sys.{stream_name}.buffer
chunk = b"H" * 1024
while True:
    try:
        target.write(chunk)
        target.flush()
    except BrokenPipeError:
        time.sleep(30)
""",
                    encoding="utf-8",
                )
                fake_hyprctl.chmod(0o755)

                env_path = f"{self.bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
                with (
                    mock.patch.dict(os.environ, {"PATH": env_path}),
                    mock.patch.object(transcript, limit_attr, 4096),
                ):
                    started = time.monotonic()
                    with self.assertRaises(transcript.BackendError) as ctx:
                        transcript._run_hyprctl(["binds", "-j"])
                    elapsed = time.monotonic() - started

                self.assertIn("too large", str(ctx.exception).lower())
                self.assertLess(elapsed, 2.5)
                for pid_file in (child_pid_file, grand_pid_file):
                    pid = int(pid_file.read_text(encoding="utf-8").strip())
                    deadline = time.monotonic() + 2.0
                    alive = True
                    while time.monotonic() < deadline:
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            alive = False
                            break
                        time.sleep(0.02)
                    self.assertFalse(alive, f"PID {pid} from {pid_file.name} should have been killed")


if __name__ == "__main__":
    unittest.main()
