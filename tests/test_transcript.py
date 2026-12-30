#!/usr/bin/env python3
"""Offline test suite for Omarchy Transcript backend.

Never touches the live Wayland clipboard, network, or real user XDG config/data.
"""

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
CANONICAL_URL = f"https://www.youtube.com/watch?v={VIDEO_ID}"


class FakeClipboard:
    """In-memory clipboard stub with optional mutation hook during fetch."""

    def __init__(self, initial: str = "") -> None:
        self.text = initial
        self.writes: list[str] = []
        self.read_count = 0

    def read_text(self, allow_empty_error: bool = True) -> str:
        self.read_count += 1
        return self.text

    def write_text(self, text: str) -> None:
        self.text = text
        self.writes.append(text)


class FakeYtDlpClient:
    """Offline yt-dlp stub returning deterministic metadata and subtitles."""

    def __init__(
        self,
        info: dict,
        subtitles_by_url: dict[str, tuple[bytes, str]] | None = None,
        on_fetch_info=None,
        on_download=None,
    ) -> None:
        self.info = info
        self.subtitles_by_url = subtitles_by_url or {}
        self.on_fetch_info = on_fetch_info
        self.on_download = on_download
        self.fetch_calls: list[str] = []
        self.download_calls: list[tuple[str, str]] = []

    def fetch_info(self, video_id: str) -> dict:
        self.fetch_calls.append(video_id)
        if self.on_fetch_info:
            self.on_fetch_info(video_id)
        return self.info

    def download_subtitle(self, video_id: str, track: dict) -> tuple[bytes, str]:
        self.download_calls.append((video_id, track["id"]))
        if self.on_download:
            self.on_download(video_id, track)
        url = track["url"]
        if url in self.subtitles_by_url:
            return self.subtitles_by_url[url]
        raise transcript.BackendError("Subtitle fixture missing")


def make_json3(events: list[tuple[int, int, list[str]]]) -> bytes:
    payload = {
        "events": [
            {
                "tStartMs": start_ms,
                "dDurationMs": dur_ms,
                "segs": [{"utf8": piece} for piece in pieces],
            }
            for start_ms, dur_ms, pieces in events
        ]
    }
    return json.dumps(payload).encode("utf-8")


def sample_info(
    *,
    title: str = "Sample Video",
    channel: str = "Sample Channel",
    duration: int = 125,
    language: str | None = "en",
    subtitles: dict | None = None,
    automatic_captions: dict | None = None,
) -> dict:
    return {
        "id": VIDEO_ID,
        "title": title,
        "channel": channel,
        "duration": duration,
        "language": language,
        "subtitles": subtitles or {},
        "automatic_captions": automatic_captions or {},
    }


class TestUrlParsing(unittest.TestCase):
    def test_valid_youtube_urls(self) -> None:
        valid_urls = [
            f"https://www.youtube.com/watch?v={VIDEO_ID}",
            f"https://youtube.com/watch?v={VIDEO_ID}&t=42s",
            f"http://m.youtube.com/watch?v={VIDEO_ID}&list=PL123",
            f"https://music.youtube.com/watch?v={VIDEO_ID}",
            f"https://youtu.be/{VIDEO_ID}",
            f"https://youtu.be/{VIDEO_ID}?si=abc123",
            f"youtu.be/{VIDEO_ID}",
            f"www.youtube.com/watch?v={VIDEO_ID}",
            f"https://www.youtube.com/shorts/{VIDEO_ID}",
            f"https://www.youtube.com/live/{VIDEO_ID}?feature=share",
            f"https://www.youtube.com/embed/{VIDEO_ID}",
            f"https://www.youtube-nocookie.com/embed/{VIDEO_ID}",
            f"https://www.youtube.com/v/{VIDEO_ID}",
        ]
        for url in valid_urls:
            with self.subTest(url=url):
                self.assertEqual(transcript.parse_youtube_video_id(url), VIDEO_ID)

    def test_invalid_domains_and_urls(self) -> None:
        invalid_urls = [
            "",
            "   ",
            "not a url",
            f"https://evil.com/watch?v={VIDEO_ID}",
            f"https://youtube.com.evil.com/watch?v={VIDEO_ID}",
            f"https://notyoutube.com/watch?v={VIDEO_ID}",
            f"https://evil-youtu.be/{VIDEO_ID}",
            f"https://youtube.com@evil.com/watch?v={VIDEO_ID}",
            f"javascript:alert('{VIDEO_ID}')",
            f"file:///watch?v={VIDEO_ID}",
            f"ftp://www.youtube.com/watch?v={VIDEO_ID}",
            "https://www.youtube.com/watch?v=short",
            "https://www.youtube.com/watch?v=toolong123456",
            "https://www.youtube.com/watch?v=bad$char!12",
            "https://www.youtube.com/channel/UC1234567890",
            f"https://www.youtube.com/watch?v={VIDEO_ID}\nmalicious",
        ]
        for url in invalid_urls:
            with self.subTest(url=url):
                self.assertIsNone(transcript.parse_youtube_video_id(url))


class TestTrackDiscoveryAndSelection(unittest.TestCase):
    def test_manual_preferred_over_auto_within_language(self) -> None:
        info = sample_info(
            language="en",
            subtitles={
                "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en&kind=manual"}]
            },
            automatic_captions={
                "en-orig": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en&kind=asr"}]
            },
        )
        tracks = transcript.extract_tracks(info)
        selected = transcript.select_track(info, tracks, ["original", "en", "pl"], allow_translations=False)
        self.assertEqual(selected["id"], "manual:en")
        self.assertTrue(selected["is_original"])

    def test_regional_variants_distinguished(self) -> None:
        info = sample_info(
            language="en-US",
            subtitles={
                "en-US": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en-US"}],
                "en-GB": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en-GB"}],
            },
        )
        tracks = transcript.extract_tracks(info)
        by_id = {t["id"]: t for t in tracks}
        self.assertTrue(by_id["manual:en-US"]["is_original"])
        self.assertFalse(by_id["manual:en-GB"]["is_original"])

        selected_gb = transcript.select_track(info, tracks, ["en-GB", "en-US"], allow_translations=False)
        self.assertEqual(selected_gb["id"], "manual:en-GB")

        selected_orig = transcript.select_track(info, tracks, ["original", "en-GB"], allow_translations=False)
        self.assertEqual(selected_orig["id"], "manual:en-US")

    def test_translations_labeled_excluded_by_default_and_last_resort_when_enabled(self) -> None:
        info = sample_info(
            language="ja",
            automatic_captions={
                "ja-orig": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ja"}],
                "pl": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ja&tlang=pl"}],
                "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ja&tlang=en"}],
            },
        )
        tracks = transcript.extract_tracks(info)
        by_id = {t["id"]: t for t in tracks}
        self.assertIn("auto:ja-orig", by_id)
        self.assertIn("translation:pl", by_id)
        self.assertIn("YouTube translation", by_id["translation:pl"]["label"])

        # Translations disabled: requesting en,pl fails because neither is manual/auto
        with self.assertRaises(transcript.BackendError):
            transcript.select_track(info, tracks, ["en", "pl"], allow_translations=False)

        # Translations enabled: falls back to translation in language order
        selected = transcript.select_track(info, tracks, ["pl", "en"], allow_translations=True)
        self.assertEqual(selected["id"], "translation:pl")

        # Manual/auto of a later language still beats translation of an earlier language
        info_with_manual_pl = sample_info(
            language="ja",
            subtitles={"pl": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=pl"}]},
            automatic_captions={
                "ja-orig": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ja"}],
                "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ja&tlang=en"}],
            },
        )
        tracks2 = transcript.extract_tracks(info_with_manual_pl)
        selected2 = transcript.select_track(info_with_manual_pl, tracks2, ["en", "pl"], allow_translations=True)
        self.assertEqual(selected2["id"], "manual:pl")

    def test_unknown_original_language_never_marked_original(self) -> None:
        info = sample_info(
            language=None,
            subtitles={
                "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en"}],
            },
            automatic_captions={
                "pl": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=pl"}],
            },
        )
        tracks = transcript.extract_tracks(info)
        for track in tracks:
            self.assertFalse(track["is_original"])
            self.assertNotIn("original", track["label"].lower())

        selected = transcript.select_track(info, tracks, ["original", "pl", "en"], allow_translations=False)
        self.assertEqual(selected["id"], "auto:pl")

    def test_no_subtitles_raises(self) -> None:
        info = sample_info(language="en")
        tracks = transcript.extract_tracks(info)
        self.assertEqual(tracks, [])
        with self.assertRaises(transcript.BackendError):
            transcript.select_track(info, tracks, ["original", "en", "pl"], allow_translations=True)


class TestSubtitleParsingAndMarkdown(unittest.TestCase):
    def test_json3_parsing_and_markdown_format(self) -> None:
        raw = make_json3(
            [
                (1000, 2000, ["Hello ", "world."]),
                (3000, 1500, ["   "]),
                (4500, 2000, ["Second ", "sentence!"]),
            ]
        )
        segments = transcript.parse_subtitle_segments(raw, "json3")
        self.assertEqual(len(segments), 2)
        self.assertEqual(segments[0], {"start_ms": 1000, "duration_ms": 2000, "text": "Hello world."})
        self.assertEqual(segments[1], {"start_ms": 4500, "duration_ms": 2000, "text": "Second sentence!"})

        md = transcript.build_markdown(
            title="Test Title",
            channel="Test Channel",
            source_url=CANONICAL_URL,
            language="en",
            duration="2:05",
            captions="Manual (original)",
            segments=segments,
        )
        expected = (
            "# Test Title\n\n"
            "- Channel: Test Channel\n"
            f"- Source: {CANONICAL_URL}\n"
            "- Language: en\n"
            "- Duration: 2:05\n"
            "- Captions: Manual (original)\n\n"
            "## Transcript\n\n"
            "Hello world. Second sentence!\n"
        )
        self.assertEqual(md, expected)
        self.assertNotIn("1000", md)

    def test_vtt_parsing_strips_tags_and_deduplicates(self) -> None:
        vtt = (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:03.000\n"
            "<c>Hello &amp; welcome</c>\n\n"
            "00:00:03.000 --> 00:00:04.000\n"
            "Hello &amp; welcome\n\n"
            "00:00:04.500 --> 00:00:06.000\n"
            "Next <00:00:05.000>line\n"
        ).encode("utf-8")
        segments = transcript.parse_subtitle_segments(vtt, "vtt")
        self.assertEqual([s["text"] for s in segments], ["Hello & welcome", "Next line"])
        self.assertEqual(segments[0]["start_ms"], 1000)
        self.assertEqual(segments[0]["duration_ms"], 2000)

    def test_empty_subtitle_rejected(self) -> None:
        raw = make_json3([(0, 1000, ["  \n\t "])])
        segments = transcript.parse_subtitle_segments(raw, "json3")
        self.assertEqual(segments, [])
        with self.assertRaises(transcript.BackendError):
            transcript.build_markdown("T", "C", CANONICAL_URL, "en", "0:10", "Manual", segments)

    def test_malicious_title_and_channel_sanitized(self) -> None:
        md = transcript.build_markdown(
            title="Evil\n## Injected\r\n- Source: https://evil.com\x00<script>alert(1)</script>",
            channel="Chan\n- Fake: 1",
            source_url=CANONICAL_URL,
            language="en",
            duration="1:00",
            captions="Manual",
            segments=[{"start_ms": 0, "duration_ms": 1000, "text": "Safe body."}],
        )
        lines = md.splitlines()
        self.assertTrue(lines[0].startswith("# Evil "))
        self.assertEqual(lines[2], "- Channel: Chan - Fake: 1")
        self.assertEqual(lines[3], f"- Source: {CANONICAL_URL}")
        self.assertEqual(md.count("\n## "), 1)


class TestBackendActionsAndStorage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage = transcript.Storage(
            data_dir=self.root / "data",
            runtime_dir=self.root / "runtime",
            config_dir=self.root / "config",
        )
        self.sub_url = "https://www.youtube.com/api/timedtext?lang=en"
        self.pl_trans_url = "https://www.youtube.com/api/timedtext?lang=en&tlang=pl"
        self.info = sample_info(
            title="Demo Talk",
            channel="Tech Channel",
            duration=3665,
            language="en",
            subtitles={"en": [{"ext": "json3", "url": self.sub_url, "name": "English"}]},
            automatic_captions={"pl": [{"ext": "json3", "url": self.pl_trans_url, "name": "Polish"}]},
        )
        self.subs = {
            self.sub_url: (make_json3([(500, 1500, ["Hello from demo."])]), "json3"),
            self.pl_trans_url: (make_json3([(500, 1500, ["Cześć z demo."])]), "json3"),
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_paste_action(self) -> None:
        cb = FakeClipboard(f"  {CANONICAL_URL}  \n")
        res = transcript.handle_request({"action": "paste"}, clipboard=cb, storage=self.storage)
        self.assertEqual(res, {"ok": True, "url": CANONICAL_URL})

    def test_tracks_action(self) -> None:
        client = FakeYtDlpClient(self.info, self.subs)
        res = transcript.handle_request(
            {"action": "tracks", "url": f"https://youtu.be/{VIDEO_ID}"},
            clipboard=FakeClipboard(),
            storage=self.storage,
            client=client,
        )
        self.assertTrue(res["ok"])
        ids = [t["id"] for t in res["tracks"]]
        self.assertEqual(ids, ["manual:en", "translation:pl"])
        self.assertIn("YouTube translation", res["tracks"][1]["label"])

    def test_quick_copies_and_stores_private_files(self) -> None:
        cb = FakeClipboard(CANONICAL_URL)
        client = FakeYtDlpClient(self.info, self.subs)
        res = transcript.handle_request({"action": "quick"}, clipboard=cb, storage=self.storage, client=client)
        self.assertTrue(res["ok"])
        self.assertTrue(res["copied"])
        self.assertIn("# Demo Talk", cb.text)
        self.assertIn("- Duration: 1:01:05", cb.text)
        self.assertIn("Hello from demo.", cb.text)

        # Verify private permissions (0700 dirs, 0600 files)
        self.assertEqual(stat.S_IMODE(self.storage.data_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.storage.runtime_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.storage.latest_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.storage.index_path.stat().st_mode), 0o600)

        # Verify timed segments preserved internally
        stored = self.storage.load_entry("latest")
        self.assertEqual(stored["segments"][0]["start_ms"], 500)

    def test_quick_does_not_overwrite_changed_clipboard(self) -> None:
        cb = FakeClipboard(CANONICAL_URL)

        def mutate_clipboard(_vid: str) -> None:
            cb.text = "user copied something else"

        client = FakeYtDlpClient(self.info, self.subs, on_fetch_info=mutate_clipboard)
        res = transcript.handle_request({"action": "quick"}, clipboard=cb, storage=self.storage, client=client)
        self.assertTrue(res["ok"])
        self.assertFalse(res["copied"])
        self.assertEqual(cb.text, "user copied something else")
        self.assertEqual(cb.writes, [])

        # Still available for manual copy via 'latest'
        copy_res = transcript.handle_request({"action": "copy", "id": "latest"}, clipboard=cb, storage=self.storage)
        self.assertEqual(copy_res, {"ok": True, "copied": True})
        self.assertIn("Hello from demo.", cb.text)

    def test_fetch_with_explicit_translation_track_and_clipboard_change(self) -> None:
        cb = FakeClipboard("initial clip")

        def mutate_cb(_vid: str, _track: dict) -> None:
            cb.text = "changed clip"

        client = FakeYtDlpClient(self.info, self.subs, on_download=mutate_cb)
        res = transcript.handle_request(
            {
                "action": "fetch",
                "url": CANONICAL_URL,
                "track": "translation:pl",
                "limit": 0,
            },
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        self.assertTrue(res["ok"])
        self.assertFalse(res["copied"])
        self.assertEqual(res["id"], "latest")
        self.assertTrue(res["recordId"])
        self.assertNotEqual(res["recordId"], "latest")
        self.assertEqual(cb.text, "changed clip")

        # History disabled -> empty history, but 'latest' works for copy & export
        hist = transcript.handle_request({"action": "history"}, clipboard=cb, storage=self.storage)
        self.assertEqual(
            hist,
            {
                "ok": True,
                "items": [],
                "latestAvailable": True,
                "latestTitle": "Demo Talk",
                "latestId": res["recordId"],
            },
        )

        copy_res = transcript.handle_request({"action": "copy", "id": "latest"}, clipboard=cb, storage=self.storage)
        self.assertTrue(copy_res["ok"])
        self.assertIn("Cześć z demo.", cb.text)
        self.assertIn("- Captions: YouTube translation", cb.text)

    def test_quick_error_leaves_clipboard_unchanged(self) -> None:
        cb = FakeClipboard("https://evil.com/watch?v=dQw4w9WgXcQ")
        with self.assertRaises(transcript.BackendError):
            transcript.handle_request({"action": "quick"}, clipboard=cb, storage=self.storage)
        self.assertEqual(cb.text, "https://evil.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(cb.writes, [])

    def test_history_limit_copy_delete_clear(self) -> None:
        cb = FakeClipboard("same")
        client = FakeYtDlpClient(self.info, self.subs)

        ids = []
        for idx in range(3):
            self.info["title"] = f"Video {idx}"
            res = transcript.handle_request(
                {"action": "fetch", "url": CANONICAL_URL, "limit": 2},
                clipboard=cb,
                storage=self.storage,
                client=client,
            )
            ids.append(res["id"])
            cb.text = "same"

        hist = transcript.handle_request({"action": "history", "limit": 20}, clipboard=cb, storage=self.storage)
        self.assertTrue(hist["ok"])
        self.assertEqual(len(hist["items"]), 2)
        self.assertEqual([item["title"] for item in hist["items"]], ["Video 2", "Video 1"])
        # Oldest entry file should have been evicted
        self.assertFalse((self.storage.entries_dir / f"{ids[0]}.json").exists())

        # Copy from history offline (no client needed)
        cb.text = ""
        copy_res = transcript.handle_request({"action": "copy", "id": ids[1]}, clipboard=cb, storage=self.storage)
        self.assertTrue(copy_res["ok"])
        self.assertIn("# Video 1", cb.text)

        # Delete older entry -> preserves latest, latestRemoved is False
        del_res = transcript.handle_request({"action": "delete", "id": ids[1]}, clipboard=cb, storage=self.storage)
        self.assertEqual(del_res, {"ok": True, "latestRemoved": False})
        hist2 = transcript.handle_request({"action": "history"}, clipboard=cb, storage=self.storage)
        self.assertEqual(len(hist2["items"]), 1)
        # Latest (Video 2) is still intact and copyable
        cb.text = ""
        copy_latest = transcript.handle_request({"action": "copy", "id": "latest"}, clipboard=cb, storage=self.storage)
        self.assertEqual(copy_latest, {"ok": True, "copied": True})
        self.assertIn("# Video 2", cb.text)

        # Reject path traversal id
        with self.assertRaises(transcript.BackendError):
            transcript.handle_request({"action": "delete", "id": "../index"}, clipboard=cb, storage=self.storage)

        # Clear history also removes latest
        clear_res = transcript.handle_request({"action": "clear"}, clipboard=cb, storage=self.storage)
        self.assertEqual(clear_res, {"ok": True})
        hist3 = transcript.handle_request({"action": "history"}, clipboard=cb, storage=self.storage)
        self.assertEqual(
            hist3,
            {"ok": True, "items": [], "latestAvailable": False, "latestTitle": "", "latestId": ""},
        )
        with self.assertRaises(transcript.BackendError):
            transcript.handle_request({"action": "copy", "id": "latest"}, clipboard=cb, storage=self.storage)

    def test_delete_matching_id_removes_latest_and_delete_latest_directly(self) -> None:
        cb = FakeClipboard("same")
        client = FakeYtDlpClient(self.info, self.subs)

        self.info["title"] = "First"
        res1 = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 5},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        cb.text = "same"
        self.info["title"] = "Second"
        res2 = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 5},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )

        # Deleting the entry that matches latest removes latest and reports latestRemoved=True
        del_match = transcript.handle_request({"action": "delete", "id": res2["id"]}, clipboard=cb, storage=self.storage)
        self.assertEqual(del_match, {"ok": True, "latestRemoved": True})
        with self.assertRaises(transcript.BackendError):
            transcript.handle_request({"action": "copy", "id": "latest"}, clipboard=cb, storage=self.storage)

        # Remaining entry (res1) is still in history; deleting it reports latestRemoved=False
        del_other = transcript.handle_request({"action": "delete", "id": res1["id"]}, clipboard=cb, storage=self.storage)
        self.assertEqual(del_other, {"ok": True, "latestRemoved": False})

        # Direct delete of id='latest' when history is disabled
        cb.text = "same"
        transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 0},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        del_latest = transcript.handle_request({"action": "delete", "id": "latest"}, clipboard=cb, storage=self.storage)
        self.assertEqual(del_latest, {"ok": True, "latestRemoved": True})
        with self.assertRaises(transcript.BackendError):
            transcript.handle_request({"action": "copy", "id": "latest"}, clipboard=cb, storage=self.storage)

    def test_clear_restricts_to_owned_files_and_surfaces_deletion_errors(self) -> None:
        cb = FakeClipboard("same")
        client = FakeYtDlpClient(self.info, self.subs)
        res = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 5},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )

        # Create an unrelated file and a symlink in entries_dir
        unrelated = self.storage.entries_dir / "notes.txt"
        unrelated.write_text("keep me", encoding="utf-8")
        outside = self.root / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        symlink_entry = self.storage.entries_dir / "fake_symlink_entry.json"
        symlink_entry.symlink_to(outside)

        # Clear removes owned entry and latest, but leaves unrelated file and symlink untouched
        transcript.handle_request({"action": "clear"}, clipboard=cb, storage=self.storage)
        self.assertFalse((self.storage.entries_dir / f"{res['id']}.json").exists())
        self.assertFalse(self.storage.latest_path.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(symlink_entry.is_symlink())
        self.assertTrue(outside.exists())

        # Failed deletion during delete raises BackendError instead of silent success
        cb.text = "same"
        res2 = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 5},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("denied")):
            with self.assertRaises(transcript.BackendError):
                transcript.handle_request({"action": "delete", "id": res2["id"]}, clipboard=cb, storage=self.storage)
            with self.assertRaises(transcript.BackendError):
                transcript.handle_request({"action": "clear"}, clipboard=cb, storage=self.storage)

    def test_export_exists_overwrite_invalid_paths_and_interrupted_write(self) -> None:
        cb = FakeClipboard("clip")
        client = FakeYtDlpClient(self.info, self.subs)
        res = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 0},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        self.assertEqual(res["id"], "latest")

        export_dir = self.root / "exports"
        export_dir.mkdir()
        target = export_dir / "note.md"

        # Initial export succeeds
        exp1 = transcript.handle_request(
            {"action": "export", "id": "latest", "path": str(target)},
            clipboard=cb,
            storage=self.storage,
        )
        self.assertTrue(exp1["ok"])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertIn("# Demo Talk", target.read_text(encoding="utf-8"))

        # Existing file without overwrite -> error 'exists'
        target.write_text("original content", encoding="utf-8")
        with self.assertRaises(transcript.BackendError) as ctx:
            transcript.handle_request(
                {"action": "export", "id": "latest", "path": str(target), "overwrite": False},
                clipboard=cb,
                storage=self.storage,
            )
        self.assertEqual(str(ctx.exception), "exists")
        self.assertEqual(target.read_text(encoding="utf-8"), "original content")

        # Existing file with overwrite=True replaces atomically
        exp2 = transcript.handle_request(
            {"action": "export", "id": "latest", "path": str(target), "overwrite": True},
            clipboard=cb,
            storage=self.storage,
        )
        self.assertTrue(exp2["ok"])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertIn("# Demo Talk", target.read_text(encoding="utf-8"))

        # Invalid filenames / paths rejected
        bad_paths = [
            "",
            "   ",
            str(export_dir),
            str(export_dir) + "/",
            str(export_dir / "bad\x00name.md"),
            str(export_dir / "bad\nname.md"),
            str(export_dir / ".."),
            str(self.root / "missing-dir" / "out.md"),
        ]
        for bad in bad_paths:
            with self.subTest(bad=bad):
                with self.assertRaises(transcript.BackendError):
                    transcript.handle_request(
                        {"action": "export", "id": "latest", "path": bad},
                        clipboard=cb,
                        storage=self.storage,
                    )

        # Interrupted write leaves existing target untouched and cleans temp file
        target.write_text("keep me safe", encoding="utf-8")
        with mock.patch("os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                transcript.handle_request(
                    {"action": "export", "id": "latest", "path": str(target), "overwrite": True},
                    clipboard=cb,
                    storage=self.storage,
                )
        self.assertEqual(target.read_text(encoding="utf-8"), "keep me safe")
        leftovers = [p for p in export_dir.iterdir() if p.name.startswith(".omarchy-export-")]
        self.assertEqual(leftovers, [])

    def test_history_video_id_new_legacy_underscores_and_malformed(self) -> None:
        cb = FakeClipboard("clip")
        client = FakeYtDlpClient(self.info, self.subs)

        # New entry stores explicit video_id in index.json and returns it from history
        res = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 5},
            clipboard=cb,
            storage=self.storage,
            client=client,
        )
        self.assertTrue(res["ok"])
        index_raw = json.loads(self.storage.index_path.read_text(encoding="utf-8"))
        self.assertEqual(index_raw[0]["video_id"], VIDEO_ID)
        hist_new = transcript.handle_request({"action": "history", "limit": 5}, clipboard=cb, storage=self.storage)
        self.assertEqual(hist_new["items"][0]["video_id"], VIDEO_ID)

        # Mixed index with explicit video_id, legacy ids (including underscores), and malformed entries.
        # Note: none of these have entry JSON files on disk, proving list_history never reads full records.
        index_fixture = [
            {
                "id": "1734882859000_dQw4w9WgXcQ_abcdef",
                "video_id": "Ab_cd-12_9Z",
                "title": "Explicit wins",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
            {
                "id": "1734882859000_ab_cd_ef_12_0123ab",
                "title": "Legacy with underscores",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
            {
                "id": "1734882859000_dQw4w9WgXcQ_0123ab",
                "video_id": "https://evil.example/watch?v=dQw4w9WgXcQ",
                "title": "Malformed explicit fails closed",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
            {
                "id": "1734882859000_dQw4w9WgXcQ_0123ac",
                "video_id": "short",
                "title": "Short explicit fails closed",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
            {
                "id": "1734882859000_dQw4w9WgXcQ_0123AB",
                "url": "https://evil.example/",
                "title": "Uppercase hex legacy rejected",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
            {
                "id": "bad_dQw4w9WgXcQ_0123ab",
                "title": "Non-numeric timestamp rejected",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
            {
                "id": "1734882859000_toolong123456_0123ab",
                "title": "Wrong length legacy rejected",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
            {
                "id": "1734882859000_dQw4w9WgXcQ_xyz123",
                "title": "Non-hex suffix rejected",
                "channel": "C",
                "language": "en",
                "date": "2026-01-01T00:00:00Z",
            },
        ]
        self.storage.index_path.write_text(json.dumps(index_fixture), encoding="utf-8")

        with mock.patch.object(transcript.Storage, "load_entry", side_effect=AssertionError("must not read full record")):
            hist = transcript.handle_request({"action": "history", "limit": 20}, clipboard=cb, storage=self.storage)

        self.assertTrue(hist["ok"])
        by_title = {item["title"]: item for item in hist["items"]}
        self.assertEqual(by_title["Explicit wins"]["video_id"], "Ab_cd-12_9Z")
        self.assertEqual(by_title["Legacy with underscores"]["video_id"], "ab_cd_ef_12")
        for title in (
            "Malformed explicit fails closed",
            "Short explicit fails closed",
            "Uppercase hex legacy rejected",
            "Non-numeric timestamp rejected",
            "Wrong length legacy rejected",
            "Non-hex suffix rejected",
        ):
            self.assertNotIn("video_id", by_title[title], f"{title} should not expose video_id")


class TestSubprocessAndCliContract(unittest.TestCase):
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

    def test_subtitle_redirect_stays_on_allowed_https_hosts(self) -> None:
        handler = transcript._SubtitleRedirectHandler()
        req = transcript.urllib.request.Request("https://www.youtube.com/api/timedtext")
        for url in ("http://www.youtube.com/", "https://youtube.com.example.org/"):
            with self.assertRaises(transcript.BackendError):
                handler.redirect_request(req, None, 302, "", {}, url)
        url = "https://sub.googlevideo.com/captions"
        self.assertEqual(handler.redirect_request(req, None, 302, "", {}, url).full_url, url)

    def test_ytdlp_timeout_missing_and_signin_errors(self) -> None:
        client = transcript.YtDlpClient(self.storage, timeout=1)

        with mock.patch.object(transcript, "_run_bounded_process", side_effect=FileNotFoundError):
            with self.assertRaises(transcript.BackendError) as ctx:
                client.fetch_info(VIDEO_ID)
            self.assertIn("yt-dlp", str(ctx.exception))

        with mock.patch.object(
            transcript, "_run_bounded_process", side_effect=transcript._ProcessTimeoutError()
        ):
            with self.assertRaises(transcript.BackendError) as ctx:
                client.fetch_info(VIDEO_ID)
            self.assertIn("timed out", str(ctx.exception))

        signin_proc = transcript._ProcessResult(
            returncode=1,
            stdout=b"",
            stderr=b"ERROR: [youtube] dQw4w9WgXcQ: Sign in to confirm you're not a bot.\n",
        )
        with mock.patch.object(transcript, "_run_bounded_process", return_value=signin_proc):
            with self.assertRaises(transcript.BackendError) as ctx:
                client.fetch_info(VIDEO_ID)
            self.assertIn("cookies.txt", str(ctx.exception))

    def test_cookies_file_passed_only_when_present(self) -> None:
        client = transcript.YtDlpClient(self.storage)
        env = os.environ.copy()
        env["XDG_CONFIG_HOME"] = str(self.root / "xdg_config")
        env.pop("OMARCHY_TRANSCRIPT_COOKIES", None)
        with mock.patch.dict(os.environ, env, clear=True):
            with client._prepared_base_cmd() as cmd_no_cookies:
                self.assertIn("--ignore-config", cmd_no_cookies)
                self.assertIn("--no-cookies-from-browser", cmd_no_cookies)
                self.assertNotIn("--cookies", cmd_no_cookies)

            self.storage.config_dir.mkdir(parents=True, exist_ok=True)
            cookies_path = self.storage.config_dir / "cookies.txt"
            cookies_path.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            cookies_path.chmod(0o600)
            with client._prepared_base_cmd() as cmd_with_cookies:
                self.assertIn("--cookies", cmd_with_cookies)
                self.assertIn("--no-cookies-from-browser", cmd_with_cookies)
                staged_path = Path(cmd_with_cookies[cmd_with_cookies.index("--cookies") + 1])
                self.assertNotEqual(staged_path, cookies_path)
                self.assertTrue(staged_path.is_file())
            self.assertFalse(staged_path.exists())

    def test_cli_stdin_stdout_compact_json_with_fake_binaries(self) -> None:
        """End-to-end subprocess test using isolated fake wl-paste/wl-copy/yt-dlp."""
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        clip_file = self.root / "clipboard.txt"
        clip_file.write_text(CANONICAL_URL, encoding="utf-8")

        wl_paste = fake_bin / "wl-paste"
        wl_paste.write_text(
            f"#!/bin/sh\ncat '{clip_file}'\n",
            encoding="utf-8",
        )
        wl_paste.chmod(0o755)

        wl_copy = fake_bin / "wl-copy"
        wl_copy.write_text(
            f"#!/bin/sh\ncat > '{clip_file}'\n",
            encoding="utf-8",
        )
        wl_copy.chmod(0o755)

        info_json = json.dumps(
            sample_info(
                title="CLI Test Video",
                channel="CLI Channel",
                duration=42,
                language="en",
                subtitles={"en": [{"ext": "json3", "url": "https://invalid.local/sub"}]},
            )
        )
        sub_json = make_json3([(0, 1000, ["Hello from CLI!"])]).decode("utf-8")
        # Fake yt-dlp handles both --dump-single-json and --write-subs
        yt_dlp = fake_bin / "yt-dlp"
        yt_dlp.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "if '--dump-single-json' in args:\n"
            f"    sys.stdout.write({info_json!r})\n"
            "    sys.exit(0)\n"
            "if '-o' in args:\n"
            "    out = args[args.index('-o') + 1]\n"
            f"    pathlib.Path(out + '.en.json3').write_text({sub_json!r}, encoding='utf-8')\n"
            "    sys.exit(0)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        yt_dlp.chmod(0o755)

        env = os.environ.copy()
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
        env["XDG_DATA_HOME"] = str(self.root / "xdg_data")
        env["XDG_CONFIG_HOME"] = str(self.root / "xdg_config")
        env["XDG_RUNTIME_DIR"] = str(self.root / "xdg_runtime")
        Path(env["XDG_RUNTIME_DIR"]).mkdir(parents=True, exist_ok=True)

        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "transcript.py")],
            input=json.dumps({"action": "quick"}).encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=10,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        lines = proc.stdout.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        # Compact JSON has no ": " spacing after keys
        self.assertNotIn('": ', lines[0])
        payload = json.loads(lines[0])
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["copied"])
        self.assertIn("Hello from CLI!", clip_file.read_text(encoding="utf-8"))

        # Invalid JSON on stdin -> clean error object
        bad_proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "transcript.py")],
            input=b"{not json",
            capture_output=True,
            env=env,
            timeout=10,
            check=False,
        )
        self.assertEqual(bad_proc.returncode, 0)
        bad_payload = json.loads(bad_proc.stdout.decode("utf-8"))
        self.assertFalse(bad_payload["ok"])
        self.assertIn("Invalid JSON", bad_payload["error"])


class TestExpectedIdAndClearCutoff(unittest.TestCase):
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

    @staticmethod
    def _record(entry_id: str, title: str, body: str | None = None) -> dict:
        text = body if body is not None else f"Body for {title}"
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
            "segments": [{"start_ms": 0, "duration_ms": 1000, "text": text}],
            "markdown": f"# {title}\n\n## Transcript\n\n{text}\n",
        }

    def test_expected_id_validation(self) -> None:
        id_a = "1700000000001_dQw4w9WgXcQ_aaaaaa"
        self.storage.save_result(self._record(id_a, "Video A"), limit=0)
        export_path = self.root / "out.md"
        cb = FakeClipboard("initial")

        invalid_values: list = [
            None,
            "",
            "latest",
            "../index",
            f"{id_a}\n",
            "a" * 65,
            12345,
            True,
            [],
            {},
        ]
        for bad in invalid_values:
            with self.subTest(expectedId=bad):
                with self.assertRaises(transcript.BackendError):
                    transcript.handle_request(
                        {"action": "copy", "id": "latest", "expectedId": bad},
                        clipboard=cb,
                        storage=self.storage,
                    )
                with self.assertRaises(transcript.BackendError):
                    transcript.handle_request(
                        {"action": "export", "id": "latest", "path": str(export_path), "expectedId": bad},
                        clipboard=cb,
                        storage=self.storage,
                    )
                with self.assertRaises(transcript.BackendError):
                    transcript.handle_request(
                        {"action": "delete", "id": "latest", "expectedId": bad},
                        clipboard=cb,
                        storage=self.storage,
                    )
        self.assertEqual(cb.writes, [])
        self.assertFalse(export_path.exists())
        self.assertTrue(self.storage.latest_path.is_file())

    def test_copy_latest_expected_id_match_mismatch_missing(self) -> None:
        id_a = "1700000000001_dQw4w9WgXcQ_aaaaaa"
        id_b = "1700000000002_dQw4w9WgXcQ_bbbbbb"
        cb = FakeClipboard("untouched")

        # Missing latest.json
        with self.assertRaises(transcript.BackendError) as ctx_missing:
            transcript.handle_request(
                {"action": "copy", "id": "latest", "expectedId": id_a},
                clipboard=cb,
                storage=self.storage,
            )
        self.assertIn("not found", str(ctx_missing.exception).lower())
        self.assertEqual(cb.writes, [])
        self.assertEqual(cb.text, "untouched")

        # Match copies exact content
        self.storage.save_result(self._record(id_a, "Video A", "Alpha text"), limit=0)
        res = transcript.handle_request(
            {"action": "copy", "id": "latest", "expectedId": id_a},
            clipboard=cb,
            storage=self.storage,
        )
        self.assertEqual(res, {"ok": True, "copied": True})
        self.assertIn("Alpha text", cb.text)

        # Mismatch after replacement raises LatestChangedError and leaves clipboard untouched
        self.storage.save_result(self._record(id_b, "Video B", "Beta text"), limit=0)
        cb.text = "user clipboard"
        cb.writes.clear()
        with self.assertRaises(transcript.LatestChangedError) as ctx_mismatch:
            transcript.handle_request(
                {"action": "copy", "id": "latest", "expectedId": id_a},
                clipboard=cb,
                storage=self.storage,
            )
        self.assertIn("changed", str(ctx_mismatch.exception).lower())
        self.assertEqual(cb.writes, [])
        self.assertEqual(cb.text, "user clipboard")

    def test_export_latest_expected_id_match_mismatch_missing_and_verified_content(self) -> None:
        id_a = "1700000000001_dQw4w9WgXcQ_aaaaaa"
        id_b = "1700000000002_dQw4w9WgXcQ_bbbbbb"
        target = self.root / "Video A.md"
        target.write_text("ORIGINAL FILE\n", encoding="utf-8")

        # Missing latest.json
        with self.assertRaises(transcript.BackendError) as ctx_missing:
            transcript.handle_request(
                {"action": "export", "id": "latest", "expectedId": id_a, "path": str(target), "overwrite": True},
                storage=self.storage,
            )
        self.assertIn("not found", str(ctx_missing.exception).lower())
        self.assertEqual(target.read_text(encoding="utf-8"), "ORIGINAL FILE\n")

        # Mismatch does NOT overwrite existing file
        self.storage.save_result(self._record(id_b, "Video B", "Beta text"), limit=0)
        with self.assertRaises(transcript.LatestChangedError):
            transcript.handle_request(
                {"action": "export", "id": "latest", "expectedId": id_a, "path": str(target), "overwrite": True},
                storage=self.storage,
            )
        self.assertEqual(target.read_text(encoding="utf-8"), "ORIGINAL FILE\n")

        # Match writes verified content; even if latest.json changes right after load_entry
        # returns, the exact verified bytes from A are written.
        self.storage.save_result(self._record(id_a, "Video A", "Alpha text"), limit=0)
        real_export = transcript._atomic_export_bytes

        def replace_latest_then_export(path: Path, data: bytes, overwrite: bool) -> None:
            self.storage.save_result(self._record(id_b, "Video B", "Beta text"), limit=0)
            real_export(path, data, overwrite=overwrite)

        with mock.patch.object(transcript, "_atomic_export_bytes", side_effect=replace_latest_then_export):
            res = transcript.handle_request(
                {"action": "export", "id": "latest", "expectedId": id_a, "path": str(target), "overwrite": True},
                storage=self.storage,
            )
        self.assertTrue(res["ok"])
        exported = target.read_text(encoding="utf-8")
        self.assertIn("Alpha text", exported)
        self.assertNotIn("Beta text", exported)

    def test_delete_latest_expected_id_match_mismatch_missing_and_corrupt(self) -> None:
        id_a = "1700000000001_dQw4w9WgXcQ_aaaaaa"
        id_b = "1700000000002_dQw4w9WgXcQ_bbbbbb"

        # Missing latest.json
        with self.assertRaises(transcript.BackendError) as ctx_missing:
            transcript.handle_request(
                {"action": "delete", "id": "latest", "expectedId": id_a},
                storage=self.storage,
            )
        self.assertIn("not found", str(ctx_missing.exception).lower())

        # Mismatch leaves latest.json intact
        self.storage.save_result(self._record(id_b, "Video B"), limit=0)
        with self.assertRaises(transcript.LatestChangedError):
            transcript.handle_request(
                {"action": "delete", "id": "latest", "expectedId": id_a},
                storage=self.storage,
            )
        self.assertTrue(self.storage.latest_path.is_file())
        self.assertEqual(self.storage.load_entry("latest")["id"], id_b)

        # Match deletes latest.json
        res = transcript.handle_request(
            {"action": "delete", "id": "latest", "expectedId": id_b},
            storage=self.storage,
        )
        self.assertEqual(res, {"ok": True, "latestRemoved": True})
        self.assertFalse(self.storage.latest_path.exists())

        # Corrupt latest.json with expectedId fails and does NOT delete the file
        self.storage.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.storage.latest_path.write_text("{corrupt", encoding="utf-8")
        with self.assertRaises(transcript.BackendError):
            transcript.handle_request(
                {"action": "delete", "id": "latest", "expectedId": id_a},
                storage=self.storage,
            )
        self.assertTrue(self.storage.latest_path.is_file())

    def test_clear_cutoff_validation(self) -> None:
        id_a = "1700000000001_dQw4w9WgXcQ_aaaaaa"
        self.storage.save_result(self._record(id_a, "Video A"), limit=5)

        for bad in (None, -1, True, False, 1.5, "1700000000001", [], {}):
            with self.subTest(cutoff=bad):
                with self.assertRaises(transcript.BackendError):
                    transcript.handle_request({"action": "clear", "cutoff": bad}, storage=self.storage)

        self.assertEqual([x["id"] for x in self.storage.list_history(5)], [id_a])
        self.assertTrue(self.storage.latest_path.is_file())

    def test_clear_cutoff_handles_older_equal_newer_and_unparseable_ids(self) -> None:
        cutoff = 1700000000050
        id_unparseable = "legacy_no_timestamp"
        id_bad_prefix = "17000abc_dQw4w9WgXcQ_000000"
        id_older = "1700000000049_dQw4w9WgXcQ_111111"
        id_equal = "1700000000050_dQw4w9WgXcQ_222222"
        id_newer = "1700000000051_dQw4w9WgXcQ_333333"

        for eid, title in (
            (id_unparseable, "Unparseable"),
            (id_bad_prefix, "Bad Prefix"),
            (id_older, "Older"),
            (id_equal, "Equal"),
            (id_newer, "Newer"),
        ):
            self.storage.save_result(self._record(eid, title), limit=10)

        # latest.json currently holds id_newer (> cutoff) -> must survive.
        res = transcript.handle_request({"action": "clear", "cutoff": cutoff}, storage=self.storage)
        self.assertEqual(res, {"ok": True})

        remaining_index_ids = [item["id"] for item in self.storage.list_history(10)]
        remaining_disk_ids = {p.stem for p in self.storage.entries_dir.glob("*.json")}
        self.assertEqual(remaining_index_ids, [id_newer])
        self.assertEqual(remaining_disk_ids, {id_newer})
        self.assertTrue(self.storage.latest_path.is_file())
        self.assertEqual(self.storage.load_entry("latest")["id"], id_newer)

        # When latest.json has timestamp == cutoff, < cutoff, or unparseable -> clear removes it.
        for old_latest_id in (id_equal, id_older, id_unparseable):
            with self.subTest(old_latest_id=old_latest_id):
                self.storage.save_result(self._record(old_latest_id, "Old Latest"), limit=0)
                self.assertTrue(self.storage.latest_path.is_file())
                transcript.handle_request({"action": "clear", "cutoff": cutoff}, storage=self.storage)
                self.assertFalse(self.storage.latest_path.exists())
                # id_newer in history still untouched
                self.assertEqual([item["id"] for item in self.storage.list_history(10)], [id_newer])
                self.assertTrue(self.storage._entry_path(id_newer).is_file())

        # Without cutoff -> unbounded clear removes everything including id_newer.
        self.storage.save_result(self._record(id_newer, "Newer"), limit=0)
        transcript.handle_request({"action": "clear"}, storage=self.storage)
        self.assertEqual(self.storage.list_history(10), [])
        self.assertEqual(list(self.storage.entries_dir.glob("*.json")), [])
        self.assertFalse(self.storage.latest_path.exists())

    def test_clear_cutoff_corrupt_and_oversized_index_preserves_newer_files(self) -> None:
        cutoff = 1700000000050
        id_old = "1700000000040_dQw4w9WgXcQ_111111"
        id_eq = "1700000000050_dQw4w9WgXcQ_222222"
        id_unparseable = "legacy_id"
        id_new = "1700000000060_dQw4w9WgXcQ_333333"

        # Case 1: corrupt index.json
        for eid, title in (
            (id_unparseable, "Legacy"),
            (id_old, "Old"),
            (id_eq, "Equal"),
            (id_new, "New"),
        ):
            self.storage.save_result(self._record(eid, title), limit=10)

        corrupt_bytes = b"{not-valid-json"
        self.storage.index_path.write_bytes(corrupt_bytes)

        transcript.handle_request({"action": "clear", "cutoff": cutoff}, storage=self.storage)

        backups = list(self.storage.data_dir.glob("index.json.corrupt.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), corrupt_bytes)
        self.assertEqual(stat.S_IMODE(backups[0].stat().st_mode), 0o600)
        self.assertEqual([item["id"] for item in self.storage.list_history(10)], [id_new])
        self.assertEqual({p.stem for p in self.storage.entries_dir.glob("*.json")}, {id_new})
        self.assertTrue(self.storage.latest_path.is_file())
        self.assertEqual(self.storage.load_entry("latest")["id"], id_new)

        # Case 2: oversized index.json
        for eid, title in ((id_old, "Old"), (id_unparseable, "Legacy")):
            self.storage.save_result(self._record(eid, title), limit=10)
        self.storage.save_result(self._record(id_new, "New"), limit=10)
        self.storage.index_path.write_bytes(b"[" + b" " * (transcript.MAX_STORED_INDEX_BYTES + 128) + b"]")

        transcript.handle_request({"action": "clear", "cutoff": cutoff}, storage=self.storage)

        oversized_backups = list(self.storage.data_dir.glob("index.json.oversized.*.bak"))
        self.assertEqual(len(oversized_backups), 1)
        self.assertEqual([item["id"] for item in self.storage.list_history(10)], [id_new])
        self.assertEqual({p.stem for p in self.storage.entries_dir.glob("*.json")}, {id_new})
        self.assertTrue(self.storage.latest_path.is_file())
        self.assertEqual(self.storage.load_entry("latest")["id"], id_new)

    def test_fetch_generates_record_id_at_save_time_after_download(self) -> None:
        sub_url = "https://www.youtube.com/api/timedtext?lang=en"
        info = sample_info(
            title="Timed Save",
            subtitles={"en": [{"ext": "json3", "url": sub_url, "name": "English"}]},
        )
        subs = {sub_url: (make_json3([(0, 1000, ["Hello timed."])]), "json3")}
        captured_cutoff: dict[str, int] = {}

        def on_download(_vid: str, _track: dict) -> None:
            captured_cutoff["ms"] = transcript.time.time_ns() // 1_000_000
            transcript.time.sleep(0.01)

        client = FakeYtDlpClient(info, subs, on_download=on_download)
        res = transcript.handle_request(
            {"action": "fetch", "url": CANONICAL_URL, "limit": 0},
            clipboard=FakeClipboard("clip"),
            storage=self.storage,
            client=client,
        )
        self.assertEqual(res["id"], "latest")
        record_ts = transcript._parse_entry_id_timestamp_ms(res["recordId"])
        assert record_ts is not None
        self.assertGreater(record_ts, captured_cutoff["ms"])


if __name__ == "__main__":
    unittest.main()
