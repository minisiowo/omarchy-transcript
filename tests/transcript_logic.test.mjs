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
    "hasPendingHistoryMutation",
    "shouldSkipQueuedHistory",
    "shouldRefreshAfterAuxOutcome",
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

test("hasPendingHistoryMutation detects active or queued delete/clear mutations", () => {
  assert.equal(Logic.isHistoryMutationAction("delete"), true)
  assert.equal(Logic.isHistoryMutationAction("clear"), true)
  assert.equal(Logic.isHistoryMutationAction("history"), false)
  assert.equal(Logic.isHistoryMutationAction("tracks"), false)

  assert.equal(Logic.hasPendingHistoryMutation(null, []), false)
  assert.equal(
    Logic.hasPendingHistoryMutation({ req: { action: "tracks" } }, [{ req: { action: "history" } }]),
    false
  )
  assert.equal(
    Logic.hasPendingHistoryMutation({ req: { action: "delete" } }, []),
    true
  )
  assert.equal(
    Logic.hasPendingHistoryMutation({ req: { action: "tracks" } }, [{ req: { action: "clear" } }]),
    true
  )
})

test("shouldSkipQueuedHistory skips stale revisions and limit-0 non-reconcile refreshes", () => {
  const nonHistory = { req: { action: "delete" }, historyRevision: 0, reconcileLatest: false }
  assert.equal(Logic.shouldSkipQueuedHistory(nonHistory, 5, 0), false)

  const stale = { req: { action: "history" }, historyRevision: 2, reconcileLatest: true }
  assert.equal(Logic.shouldSkipQueuedHistory(stale, 3, 20), true)

  const currentLimitZeroNoReconcile = { req: { action: "history" }, historyRevision: 3, reconcileLatest: false }
  assert.equal(Logic.shouldSkipQueuedHistory(currentLimitZeroNoReconcile, 3, 0), true)

  const currentLimitZeroReconcile = { req: { action: "history" }, historyRevision: 3, reconcileLatest: true }
  assert.equal(Logic.shouldSkipQueuedHistory(currentLimitZeroReconcile, 3, 0), false)

  const currentNormal = { req: { action: "history" }, historyRevision: 3, reconcileLatest: false }
  assert.equal(Logic.shouldSkipQueuedHistory(currentNormal, 3, 1), false)
})

test("shouldRefreshAfterAuxOutcome refreshes after failed and timed-out delete/clear without looping", () => {
  // Finding 1: failed and timed-out mutations must request a fresh history & latest refresh.
  assert.deepEqual(Logic.shouldRefreshAfterAuxOutcome("delete", true, false, false), {
    refresh: true,
    reconcileLatest: false
  })
  assert.deepEqual(Logic.shouldRefreshAfterAuxOutcome("delete", true, false, true), {
    refresh: true,
    reconcileLatest: true
  })
  assert.deepEqual(Logic.shouldRefreshAfterAuxOutcome("delete", false, false, false), {
    refresh: true,
    reconcileLatest: true
  })
  assert.deepEqual(Logic.shouldRefreshAfterAuxOutcome("delete", false, true, false), {
    refresh: true,
    reconcileLatest: true
  })

  assert.deepEqual(Logic.shouldRefreshAfterAuxOutcome("clear", true, false, false), {
    refresh: false,
    reconcileLatest: false
  })
  assert.deepEqual(Logic.shouldRefreshAfterAuxOutcome("clear", false, false, false), {
    refresh: true,
    reconcileLatest: true
  })
  assert.deepEqual(Logic.shouldRefreshAfterAuxOutcome("clear", false, true, false), {
    refresh: true,
    reconcileLatest: true
  })

  // Non-mutation actions (especially history itself) must never trigger follow-up refreshes.
  for (const action of ["history", "tracks", "paste", "copy", "export", "shortcutGet", "shortcutSet"]) {
    for (const [ok, timedOut] of [[true, false], [false, false], [false, true]]) {
      assert.deepEqual(
        Logic.shouldRefreshAfterAuxOutcome(action, ok, timedOut, true),
        { refresh: false, reconcileLatest: false },
        `unexpected refresh for ${action} ok=${ok} timedOut=${timedOut}`
      )
    }
  }
})

test("planJobCompletion defers latest/manualCopy to storage reconciliation after overlapping mutations", () => {
  // Normal completion (no overlap) sets latest immediately and skips history when limit === 0.
  assert.deepEqual(
    Logic.planJobCompletion({ ok: true, copied: false, title: "Video A" }, 0, false),
    {
      latestAvailable: true,
      latestTitle: "Video A",
      notifyTitle: "Video A",
      statusKind: "manualCopy",
      notifyKind: "manualCopy",
      startSuccessTimer: false,
      refreshHistory: false,
      reconcileLatest: false,
      deferManualCopy: false
    }
  )

  assert.deepEqual(
    Logic.planJobCompletion({ ok: true, copied: true, title: "Video A" }, 5, false),
    {
      latestAvailable: true,
      latestTitle: "Video A",
      notifyTitle: "Video A",
      statusKind: "success",
      notifyKind: "copied",
      startSuccessTimer: true,
      refreshHistory: true,
      reconcileLatest: false,
      deferManualCopy: false
    }
  )

  // Finding 2: overlapping mutation + copied:false must NOT restore latestAvailable/manualCopy prematurely,
  // even when historyLimit === 0.
  assert.deepEqual(
    Logic.planJobCompletion({ ok: true, copied: false, title: "Cleared Video" }, 0, true),
    {
      latestAvailable: false,
      latestTitle: "",
      notifyTitle: "Cleared Video",
      statusKind: "idle",
      notifyKind: "",
      startSuccessTimer: false,
      refreshHistory: true,
      reconcileLatest: true,
      deferManualCopy: true
    }
  )

  // Overlapping mutation + copied:true still reports clipboard success, but defers latestAvailable to storage.
  assert.deepEqual(
    Logic.planJobCompletion({ ok: true, copied: true, title: "Copied Then Cleared" }, 0, true),
    {
      latestAvailable: false,
      latestTitle: "",
      notifyTitle: "Copied Then Cleared",
      statusKind: "success",
      notifyKind: "copied",
      startSuccessTimer: true,
      refreshHistory: true,
      reconcileLatest: true,
      deferManualCopy: false
    }
  )
})

test("reconcileHistoryResponse reconciles items, latestAvailable, latestTitle, and manualCopy", () => {
  // Stale revision is ignored and does not clear pendingManualCopy.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 4,
        historyLimit: 5,
        latestAvailable: false,
        latestTitle: "",
        statusKind: "idle",
        pendingManualCopy: true
      },
      { historyRevision: 3, reconcileLatest: true },
      { ok: true, items: [], latestAvailable: false, latestTitle: "" }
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
        statusKind: "idle",
        pendingManualCopy: true
      },
      { historyRevision: 4, reconcileLatest: true },
      { ok: false, error: "locked" }
    ),
    { apply: false, clearPendingManualCopy: true }
  )

  // Finding 2 (Order 2): clear happened after save_result -> storage reports latestAvailable:false ->
  // manualCopy is NOT restored.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 5,
        historyLimit: 0,
        latestAvailable: false,
        latestTitle: "",
        statusKind: "idle",
        pendingManualCopy: true
      },
      { historyRevision: 5, reconcileLatest: true },
      { ok: true, items: [], latestAvailable: false, latestTitle: "" }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: false,
      latestTitle: "",
      statusKind: "idle",
      latestCleared: false,
      notifyManualCopy: false,
      clearPendingManualCopy: true
    }
  )

  // Finding 2 (Order 1): clear/delete happened before save_result -> storage confirms latestAvailable:true ->
  // promotes idle -> manualCopy even when historyLimit === 0.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 5,
        historyLimit: 0,
        latestAvailable: false,
        latestTitle: "",
        statusKind: "idle",
        pendingManualCopy: true
      },
      { historyRevision: 5, reconcileLatest: true },
      { ok: true, items: [{ id: "ignored_at_0", title: "X" }], latestAvailable: true, latestTitle: "Video B" }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: true,
      latestTitle: "Video B",
      statusKind: "manualCopy",
      latestCleared: false,
      notifyManualCopy: true,
      clearPendingManualCopy: true
    }
  )

  // Failed delete("latest") when latest.json is already gone: clears latestAvailable and emits latestCleared,
  // while preserving statusKind === "error".
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 6,
        historyLimit: 0,
        latestAvailable: true,
        latestTitle: "Stale Title",
        statusKind: "error",
        pendingManualCopy: false
      },
      { historyRevision: 6, reconcileLatest: true },
      { ok: true, items: [], latestAvailable: false, latestTitle: "" }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: false,
      latestTitle: "",
      statusKind: "error",
      latestCleared: true,
      notifyManualCopy: false,
      clearPendingManualCopy: false
    }
  )

  // External disappearance of latest.json while manualCopy banner is shown resets statusKind to idle.
  assert.deepEqual(
    Logic.reconcileHistoryResponse(
      {
        historyRevision: 7,
        historyLimit: 5,
        latestAvailable: true,
        latestTitle: "Gone",
        statusKind: "manualCopy",
        pendingManualCopy: false
      },
      { historyRevision: 7, reconcileLatest: false },
      { ok: true, items: [], latestAvailable: false, latestTitle: "" }
    ),
    {
      apply: true,
      items: [],
      latestAvailable: false,
      latestTitle: "",
      statusKind: "idle",
      latestCleared: true,
      notifyManualCopy: false,
      clearPendingManualCopy: false
    }
  )
})

test("Finding 1 scenario: failed delete after limit-1 eviction schedules recovery refresh", () => {
  // Initial state: limit 1, A visible, tracks running; fetch B finishes and queues history rev 2.
  let rev = 2
  const queuedHistory = { req: { action: "history" }, historyRevision: 2, reconcileLatest: false }

  // User deletes still-visible A -> bumps revision to 3.
  rev += 1
  assert.equal(Logic.shouldSkipQueuedHistory(queuedHistory, rev, 1), true)

  // delete(A) fails because B already evicted A.
  const followUp = Logic.shouldRefreshAfterAuxOutcome("delete", false, false, false)
  assert.equal(followUp.refresh, true)
  assert.equal(followUp.reconcileLatest, true)

  // Recovery refresh runs at rev 4 and replaces A with B while keeping error status.
  rev += 1
  const recoveryEntry = { req: { action: "history" }, historyRevision: rev, reconcileLatest: followUp.reconcileLatest }
  assert.equal(Logic.shouldSkipQueuedHistory(recoveryEntry, rev, 1), false)

  const reconciled = Logic.reconcileHistoryResponse(
    {
      historyRevision: rev,
      historyLimit: 1,
      latestAvailable: true,
      latestTitle: "Video B",
      statusKind: "error",
      pendingManualCopy: false
    },
    recoveryEntry,
    {
      ok: true,
      items: [{ id: "1734882859000_BBBBBBBBBBB_abcdef", video_id: "BBBBBBBBBBB", title: "Video B" }],
      latestAvailable: true,
      latestTitle: "Video B"
    }
  )
  assert.equal(reconciled.apply, true)
  assert.deepEqual(reconciled.items.map((x) => x.title), ["Video B"])
  assert.equal(reconciled.statusKind, "error")
})
