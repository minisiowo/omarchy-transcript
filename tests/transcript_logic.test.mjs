import test from "node:test"
import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import { fileURLToPath } from "node:url"

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const logicPath = path.resolve(__dirname, "..", "TranscriptLogic.js")

function loadLogic() {
  const raw = fs.readFileSync(logicPath, "utf8")
  const source = raw.replace(/^\s*\.pragma\s+library\s*\r?\n/, "")
  const exportsList = [
    "MAX_RESPONSE_BYTES",
    "MAX_TEXT_LENGTH",
    "MAX_URL_LENGTH",
    "MAX_HISTORY_ITEMS",
    "MAX_TRACK_ITEMS",
    "DEFAULT_LANGUAGES",
    "DEFAULT_LIMIT",
    "clampLimit",
    "normalizeLanguages",
    "normalizedConfig",
    "safePlainText",
    "safeSinkText",
    "sanitizeUrlInput",
    "parseJsonResponse",
    "youtubeWatchUrl",
    "sanitizeHistoryItems",
    "sanitizeTracks",
    "suggestedExportFilename",
    "formatHistoryDate",
    "normalizeShortcutChord",
    "scriptPathFromUrl"
  ]
  const factory = new Function(`${source}\nreturn { ${exportsList.join(", ")} };`)
  return factory()
}

const Logic = loadLogic()

test("safeSinkText neutralizes markup, strips control chars, and bounds length", () => {
  const payload = '<img src="https://example.invalid/tracker">\n<b>Hello</b>\t\u0007'
  const out = Logic.safeSinkText(payload)
  assert.ok(!out.includes("<"), "should not contain raw <")
  assert.ok(!out.includes(">"), "should not contain raw >")
  assert.ok(!/[\r\n\t\u0000-\u001F\u007F]/.test(out), "should strip control characters")
  assert.equal(out, "\u2039img src=\"https://example.invalid/tracker\"\u203A \u2039b\u203AHello\u2039/b\u203A")

  const longInput = "a".repeat(300)
  const bounded = Logic.safeSinkText(longInput, 40)
  assert.equal(bounded.length, 40)
  assert.ok(bounded.endsWith("…"))
})

test("sanitizeTracks preserves tracks beyond 120 and caps at 512", () => {
  const rawTracks = Array.from({ length: 600 }, (_, i) => ({
    id: `tr-${i}`,
    label: `Track ${i}`
  }))
  const sanitized = Logic.sanitizeTracks(rawTracks)
  assert.equal(sanitized.length, 512)
  assert.equal(sanitized[120].id, "tr-120")
  assert.equal(sanitized[250].id, "tr-250")
  assert.equal(sanitized[511].id, "tr-511")
})

test("sanitizeTracks skips invalid entries and falls back to id when label missing", () => {
  const sanitized = Logic.sanitizeTracks([
    null,
    { id: "", label: "No ID" },
    { id: "en-orig", label: "" },
    { id: "pl-auto", label: "Polish (auto)" }
  ])
  assert.deepEqual(sanitized, [
    { id: "en-orig", label: "en-orig" },
    { id: "pl-auto", label: "Polish (auto)" }
  ])
})

test("suggestedExportFilename sanitizes unsafe characters, leading dots, and adds .md", () => {
  assert.equal(Logic.suggestedExportFilename("My Video: Part 1/2?"), "My Video Part 1 2.md")
  assert.equal(Logic.suggestedExportFilename("../../../etc/passwd"), "etc passwd.md")
  assert.equal(Logic.suggestedExportFilename("   ...   "), "transcript.md")
  assert.equal(Logic.suggestedExportFilename("notes.md"), "notes.md")
  assert.equal(Logic.suggestedExportFilename("NOTES.MD"), "NOTES.MD")
  assert.equal(Logic.suggestedExportFilename(""), "transcript.md")
  assert.equal(Logic.suggestedExportFilename("<b>Title</b>"), "b Title b.md")
})

test("parseJsonResponse enforces MAX_RESPONSE_BYTES and validates JSON objects", () => {
  assert.deepEqual(Logic.parseJsonResponse('{"ok":true,"copied":true}'), { ok: true, copied: true })
  assert.equal(Logic.parseJsonResponse("").ok, false)
  assert.equal(Logic.parseJsonResponse("not json").ok, false)
  assert.equal(Logic.parseJsonResponse("123").ok, false)
  assert.equal(Logic.parseJsonResponse("null").ok, false)

  const oversized = '{"ok":true,"pad":"' + "x".repeat(Logic.MAX_RESPONSE_BYTES + 10) + '"}'
  const res = Logic.parseJsonResponse(oversized)
  assert.equal(res.ok, false)
  assert.match(res.error, /maximum allowed size/i)
})

test("normalizeLanguages, clampLimit, and sanitizeUrlInput enforce bounds", () => {
  assert.equal(Logic.normalizeLanguages(" original , EN , en , pl , "), "original,EN,pl")
  assert.equal(Logic.normalizeLanguages(""), "original,en,pl")
  assert.equal(Logic.clampLimit(-5), 0)
  assert.equal(Logic.clampLimit(0), 0)
  assert.equal(Logic.clampLimit(999), 200)
  assert.equal(Logic.clampLimit("abc"), 20)
  assert.equal(
    Logic.sanitizeUrlInput("  https://youtu.be/abc123\nsecond line  "),
    "https://youtu.be/abc123"
  )
})

test("history only opens validated video IDs supplied by the backend", () => {
  const id = "1734882859000_dQw4w9WgXcQ_abcdef"
  const url = "https://example.org"
  const [valid] = Logic.sanitizeHistoryItems([{id, url, video_id: "ab_cd_ef_12"}])
  assert.equal(Logic.youtubeWatchUrl(valid.video_id), "https://www.youtube.com/watch?v=ab_cd_ef_12")
  assert.equal("url" in valid, false)
  // A missing ID can mean that the backend rejected a malformed explicit ID.
  for (const video_id of [undefined, null, "", url, "short", "dQw4w9WgXcQ\n", 12345678901]) {
    const [item] = Logic.sanitizeHistoryItems([{id, url, video_id}])
    assert.equal(Logic.youtubeWatchUrl(item.video_id), "")
  }
})

test("normalizeShortcutChord canonicalizes valid chords and rejects unsafe input", () => {
  assert.equal(Logic.normalizeShortcutChord("shift+super+y"), "SUPER + SHIFT + Y")
  assert.equal(Logic.normalizeShortcutChord("  ALT + ctrl + f9 "), "CTRL + ALT + F9")
  assert.equal(Logic.normalizeShortcutChord("SUPER + 0"), "SUPER + 0")
  assert.equal(Logic.normalizeShortcutChord("SUPER + F12"), "SUPER + F12")

  for (const bad of [
    "",
    "Y",
    "SUPER + ",
    "SUPER + SUPER + Y",
    "HYPER + Y",
    "SUPER + F13",
    'SUPER + Y", "x',
    "SUPER + A + B"
  ]) {
    assert.equal(Logic.normalizeShortcutChord(bad), "", `expected reject for ${bad}`)
  }
})
