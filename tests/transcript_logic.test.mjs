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
    "scriptPathFromUrl",
    "isHistoryMutationAction",
    "isResultContextAction",
    "shouldSkipQueuedHistory",
    "shouldSkipQueuedResultAction",
    "shouldSkipQueuedTracks",
    "didResultStateChange",
    "hasPendingStateSync",
    "planJobCompletion",
    "reconcileHistoryResponse"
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

test("isHistoryMutationAction identifies delete and clear only", () => {
  assert.equal(Logic.isHistoryMutationAction("delete"), true)
  assert.equal(Logic.isHistoryMutationAction("clear"), true)
  for (const action of ["history", "tracks", "paste", "copy", "export", "shortcutGet", "shortcutSet", ""]) {
    assert.equal(Logic.isHistoryMutationAction(action), false, `expected false for ${action}`)
  }
})

test("shouldSkipQueuedHistory skips only stale history revisions regardless of historyLimit", () => {
  const nonHistory = { req: { action: "delete" }, historyRevision: 0 }
  assert.equal(Logic.shouldSkipQueuedHistory(nonHistory, 5), false)

  const stale = { req: { action: "history" }, historyRevision: 2 }
  assert.equal(Logic.shouldSkipQueuedHistory(stale, 3), true)

  const current = { req: { action: "history" }, historyRevision: 3 }
  assert.equal(Logic.shouldSkipQueuedHistory(current, 3), false)
})

test("result context helpers detect and skip obsolete queued export, copy, and tracks requests", () => {
  assert.equal(Logic.isResultContextAction("export"), true)
  assert.equal(Logic.isResultContextAction("copy"), true)
  for (const action of ["history", "tracks", "paste", "delete", "clear", "shortcutGet", "shortcutSet", ""]) {
    assert.equal(Logic.isResultContextAction(action), false, `expected false for ${action}`)
  }

  assert.equal(Logic.shouldSkipQueuedResultAction({ req: { action: "export", overwrite: true }, resultGeneration: 2 }, 3), true)
  assert.equal(Logic.shouldSkipQueuedResultAction({ req: { action: "export", overwrite: false }, resultGeneration: 3 }, 3), false)
  assert.equal(Logic.shouldSkipQueuedResultAction({ req: { action: "copy" }, resultGeneration: 2 }, 3), true)
  assert.equal(Logic.shouldSkipQueuedResultAction({ req: { action: "copy" }, resultGeneration: 3 }, 3), false)
  assert.equal(Logic.shouldSkipQueuedResultAction({ req: { action: "delete" }, resultGeneration: 1 }, 3), false)

  assert.equal(Logic.shouldSkipQueuedTracks({ req: { action: "tracks" }, tracksRevision: 1 }, 2), true)
  assert.equal(Logic.shouldSkipQueuedTracks({ req: { action: "tracks" }, tracksRevision: 2 }, 2), false)
  assert.equal(Logic.shouldSkipQueuedTracks({ req: { action: "history" }, tracksRevision: 1 }, 2), false)
})

test("didResultStateChange detects latestId or history item ID changes only", () => {
  const base = {
    latestAvailable: true,
    latestId: "1734882859000_AAAAAAAAAAA_aaaaaa",
    latestTitle: "Video A",
    historyItems: [{ id: "id1", title: "Video A" }, { id: "id2", title: "Video B" }]
  }
  assert.equal(Logic.didResultStateChange(base, {
    latestAvailable: true,
    latestId: "1734882859000_AAAAAAAAAAA_aaaaaa",
    latestTitle: "Video A",
    historyItems: [{ id: "id1", title: "Video A" }, { id: "id2", title: "Video B" }]
  }), false)
  // Title-only change without latestId change does not trigger a state change.
  assert.equal(Logic.didResultStateChange(base, { ...base, latestTitle: "Video Z" }), false)
  // Different latestId with identical title DOES trigger a state change.
  assert.equal(Logic.didResultStateChange(base, {
    ...base,
    latestId: "1734882859001_BBBBBBBBBBB_bbbbbb"
  }), true)
  assert.equal(Logic.didResultStateChange(base, { ...base, latestAvailable: false }), true)
  assert.equal(Logic.didResultStateChange(base, { ...base, historyItems: [{ id: "id1" }] }), true)
  assert.equal(Logic.didResultStateChange(base, { ...base, historyItems: [{ id: "id2" }, { id: "id1" }] }), true)
})

test("hasPendingStateSync detects in-flight or queued mutations and current-revision refreshes", () => {
  const tracks = { req: { action: "tracks" }, historyRevision: 0 }
  const del = { req: { action: "delete" }, historyRevision: 0 }
  const clear = { req: { action: "clear" }, historyRevision: 0 }
  const staleHist = { req: { action: "history" }, historyRevision: 2 }
  const currentHist = { req: { action: "history" }, historyRevision: 3 }

  assert.equal(Logic.hasPendingStateSync(null, [], 3), false)
  assert.equal(Logic.hasPendingStateSync(tracks, [staleHist], 3), false)
  assert.equal(Logic.hasPendingStateSync(tracks, [staleHist, currentHist], 3), true)
  assert.equal(Logic.hasPendingStateSync(tracks, [del], 3), true)
  assert.equal(Logic.hasPendingStateSync(clear, [], 3), true)
  assert.equal(Logic.hasPendingStateSync(currentHist, [], 3), true)
  assert.equal(Logic.hasPendingStateSync(staleHist, [], 3), false)
})

test("planJobCompletion separates auto-copy from deferred manual-copy using recordId", () => {
  assert.deepEqual(
    Logic.planJobCompletion({
      ok: true,
      copied: true,
      id: "latest",
      recordId: "1734882859000_AAAAAAAAAAA_aaaaaa",
      title: "Video A"
    }),
    {
      statusKind: "success",
      notifyKind: "copied",
      notifyTitle: "Video A",
      startSuccessTimer: true,
      pendingManualCopy: false,
      pendingManualCopyId: ""
    }
  )

  // Uses recordId when id is "latest" (limit === 0).
  assert.deepEqual(
    Logic.planJobCompletion({
      ok: true,
      copied: false,
      id: "latest",
      recordId: "1734882859001_BBBBBBBBBBB_bbbbbb",
      title: "Video B"
    }),
    {
      statusKind: "idle",
      notifyKind: "",
      notifyTitle: "",
      startSuccessTimer: false,
      pendingManualCopy: true,
      pendingManualCopyId: "1734882859001_BBBBBBBBBBB_bbbbbb"
    }
  )

  // Falls back to non-"latest" id if recordId is omitted, and ignores bare "latest".
  assert.equal(
    Logic.planJobCompletion({ ok: true, copied: false, id: "1734882859002_CCCCCCCCCCC_cccccc" }).pendingManualCopyId,
    "1734882859002_CCCCCCCCCCC_cccccc"
  )
  assert.equal(
    Logic.planJobCompletion({ ok: true, copied: false, id: "latest" }).pendingManualCopyId,
    ""
  )
})

test("reconcileHistoryResponse reconciles items, latestAvailable, latestTitle, latestId, and manualCopy", () => {
  const idA = "1734882859000_AAAAAAAAAAA_aaaaaa"
  const idB = "1734882859001_BBBBBBBBBBB_bbbbbb"
  const idZ = "1734882859002_ZZZZZZZZZZZ_zzzzzz"

  // Stale revision is ignored and does not clear pendingManualCopy.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 4,
        historyLimit: 5,
        latestAvailable: false,
        latestTitle: "",
        latestId: "",
        statusKind: "idle",
        pendingManualCopy: true,
        pendingManualCopyId: idB
      },
      { historyRevision: 3 },
      { ok: true, items: [], latestAvailable: false, latestTitle: "", latestId: "" }
    ),
    { apply: false, clearPendingManualCopy: false }
  )

  // Current failed response clears pendingManualCopy without applying items.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 4,
        historyLimit: 5,
        latestAvailable: false,
        latestTitle: "",
        latestId: "",
        statusKind: "idle",
        pendingManualCopy: true,
        pendingManualCopyId: idB
      },
      { historyRevision: 4 },
      { ok: false, error: "locked" }
    ),
    { apply: false, clearPendingManualCopy: true }
  )

  // Clear happened after save_result -> storage reports latestAvailable:false ->
  // manualCopy is NOT promoted.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 5,
        historyLimit: 0,
        latestAvailable: false,
        latestTitle: "",
        latestId: "",
        statusKind: "idle",
        pendingManualCopy: true,
        pendingManualCopyId: idB
      },
      { historyRevision: 5 },
      { ok: true, items: [], latestAvailable: false, latestTitle: "", latestId: "" }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: false,
      latestTitle: "",
      latestId: "",
      statusKind: "idle",
      latestCleared: false,
      notifyManualCopy: false,
      clearPendingManualCopy: true
    }
  )

  // Storage confirms latest record id still matches that job's result ->
  // promotes idle -> manualCopy even when historyLimit === 0.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 5,
        historyLimit: 0,
        latestAvailable: false,
        latestTitle: "",
        latestId: "",
        statusKind: "idle",
        pendingManualCopy: true,
        pendingManualCopyId: idB
      },
      { historyRevision: 5 },
      { ok: true, items: [{ id: "ignored_at_0", title: "X" }], latestAvailable: true, latestTitle: "Video B", latestId: idB }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: true,
      latestTitle: "Video B",
      latestId: idB,
      statusKind: "manualCopy",
      latestCleared: false,
      notifyManualCopy: true,
      clearPendingManualCopy: true
    }
  )

  // External replacement of latest.json with a DIFFERENT id (even with the SAME title!)
  // does NOT promote manualCopy for B.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 5,
        historyLimit: 0,
        latestAvailable: false,
        latestTitle: "",
        latestId: "",
        statusKind: "idle",
        pendingManualCopy: true,
        pendingManualCopyId: idB
      },
      { historyRevision: 5 },
      { ok: true, items: [], latestAvailable: true, latestTitle: "Video B", latestId: idZ }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: true,
      latestTitle: "Video B",
      latestId: idZ,
      statusKind: "idle",
      latestCleared: false,
      notifyManualCopy: false,
      clearPendingManualCopy: true
    }
  )

  // Existing manualCopy banner is kept when latestId still matches (e.g., non-latest deleted),
  // and cleared if latestId changed (even when title is identical!).
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 6,
        historyLimit: 5,
        latestAvailable: true,
        latestTitle: "Video B",
        latestId: idB,
        statusKind: "manualCopy",
        pendingManualCopy: false,
        pendingManualCopyId: ""
      },
      { historyRevision: 6 },
      { ok: true, items: [{ id: idB, video_id: "BBBBBBBBBBB", title: "Video B" }], latestAvailable: true, latestTitle: "Video B", latestId: idB }
    ),
    {
      apply: true,
      items: [{ id: idB, video_id: "BBBBBBBBBBB", title: "Video B", channel: "", language: "", date: "" }],
      latestAvailable: true,
      latestTitle: "Video B",
      latestId: idB,
      statusKind: "manualCopy",
      latestCleared: false,
      notifyManualCopy: false,
      clearPendingManualCopy: false
    }
  )

  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 7,
        historyLimit: 5,
        latestAvailable: true,
        latestTitle: "Video B",
        latestId: idB,
        statusKind: "manualCopy",
        pendingManualCopy: false,
        pendingManualCopyId: ""
      },
      { historyRevision: 7 },
      { ok: true, items: [], latestAvailable: true, latestTitle: "Video B", latestId: idZ }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: true,
      latestTitle: "Video B",
      latestId: idZ,
      statusKind: "idle",
      latestCleared: false,
      notifyManualCopy: false,
      clearPendingManualCopy: false
    }
  )

  // Failed delete("latest") when latest.json is already gone: clears latestAvailable/latestId and emits latestCleared,
  // while preserving statusKind === "error".
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 8,
        historyLimit: 0,
        latestAvailable: true,
        latestTitle: "Stale Title",
        latestId: idA,
        statusKind: "error",
        pendingManualCopy: false,
        pendingManualCopyId: ""
      },
      { historyRevision: 8 },
      { ok: true, items: [], latestAvailable: false, latestTitle: "", latestId: "" }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: false,
      latestTitle: "",
      latestId: "",
      statusKind: "error",
      latestCleared: true,
      notifyManualCopy: false,
      clearPendingManualCopy: false
    }
  )

  // Canceled and error statuses after post-save eviction update items/latest while preserving statusKind,
  // and clamp items to historyLimit.
  for (const statusKind of ["error", "canceled", "busy"]) {
    const res = Logic.reconcileHistoryResponse(
      {
        historyRevision: 9,
        historyLimit: 1,
        latestAvailable: true,
        latestTitle: "Video A",
        latestId: idA,
        statusKind,
        pendingManualCopy: false,
        pendingManualCopyId: ""
      },
      { historyRevision: 9 },
      {
        ok: true,
        items: [
          { id: idB, video_id: "BBBBBBBBBBB", title: "Video B" },
          { id: idA, video_id: "AAAAAAAAAAA", title: "Video A" }
        ],
        latestAvailable: true,
        latestTitle: "Video B",
        latestId: idB
      }
    )
    assert.equal(res.apply, true)
    assert.deepEqual(res.items.map((x) => x.title), ["Video B"])
    assert.equal(res.latestAvailable, true)
    assert.equal(res.latestTitle, "Video B")
    assert.equal(res.latestId, idB)
    assert.equal(res.statusKind, statusKind)
  }

  // Disappearance of latest.json while manualCopy banner is shown resets statusKind to idle.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 10,
        historyLimit: 5,
        latestAvailable: true,
        latestTitle: "Gone",
        latestId: idA,
        statusKind: "manualCopy",
        pendingManualCopy: false,
        pendingManualCopyId: ""
      },
      { historyRevision: 10 },
      { ok: true, items: [], latestAvailable: false, latestTitle: "", latestId: "" }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: false,
      latestTitle: "",
      latestId: "",
      statusKind: "idle",
      latestCleared: true,
      notifyManualCopy: false,
      clearPendingManualCopy: false
    }
  )

  // Unrelated aux failure (e.g. failed tracks setting statusKind:"error") before history refresh
  // must NOT suppress a pending manual-copy promotion/notification when the refresh succeeds.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 11,
        historyLimit: 0,
        latestAvailable: false,
        latestTitle: "",
        latestId: "",
        statusKind: "error",
        pendingManualCopy: true,
        pendingManualCopyId: idB
      },
      { historyRevision: 11 },
      { ok: true, items: [], latestAvailable: true, latestTitle: "Video B", latestId: idB }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: true,
      latestTitle: "Video B",
      latestId: idB,
      statusKind: "manualCopy",
      latestCleared: false,
      notifyManualCopy: true,
      clearPendingManualCopy: true
    }
  )

  // Busy, canceled, or success statuses do not get overwritten by pendingManualCopy.
  for (const statusKind of ["busy", "canceled", "success"]) {
    const res = Logic.reconcileHistoryResponse(
      {
        historyRevision: 12,
        historyLimit: 0,
        latestAvailable: false,
        latestTitle: "",
        latestId: "",
        statusKind,
        pendingManualCopy: true,
        pendingManualCopyId: idB
      },
      { historyRevision: 12 },
      { ok: true, items: [], latestAvailable: true, latestTitle: "Video B", latestId: idB }
    )
    assert.equal(res.statusKind, statusKind)
    assert.equal(res.notifyManualCopy, false)
    assert.equal(res.clearPendingManualCopy, true)
  }
})
