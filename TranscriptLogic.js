.pragma library

var MAX_RESPONSE_BYTES = 524288
var MAX_TEXT_LENGTH = 240
var MAX_URL_LENGTH = 2048
var MAX_HISTORY_ITEMS = 200
var MAX_TRACK_ITEMS = 512
var DEFAULT_LANGUAGES = "original,en,pl"
var DEFAULT_LIMIT = 20
var YOUTUBE_VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/
var YOUTUBE_WATCH_BASE = "https://www.youtube.com/watch?v="

function clampLimit(value) {
  var parsed = parseInt(value, 10)
  if (isNaN(parsed)) return DEFAULT_LIMIT
  if (parsed < 0) return 0
  if (parsed > MAX_HISTORY_ITEMS) return MAX_HISTORY_ITEMS
  return parsed
}

function normalizeLanguages(raw) {
  var text = String(raw === undefined || raw === null ? "" : raw)
  var parts = text.split(",")
  var seen = {}
  var out = []
  for (var i = 0; i < parts.length; i++) {
    var token = parts[i].trim()
    if (token === "" || token.length > 32) continue
    var key = token.toLowerCase()
    if (seen[key]) continue
    seen[key] = true
    out.push(token)
    if (out.length >= 12) break
  }
  return out.length > 0 ? out.join(",") : DEFAULT_LANGUAGES
}

function normalizedConfig(raw) {
  var obj = (raw && typeof raw === "object") ? raw : {}
  return {
    version: 1,
    languages: normalizeLanguages(obj.languages),
    translations: obj.translations === true,
    limit: clampLimit(obj.limit === undefined ? DEFAULT_LIMIT : obj.limit)
  }
}

// Neutralize control characters and markup-like angle brackets for strings
// passed to Omarchy-owned components (tooltips, notifications) whose internal
// Text format the plugin cannot force to Text.PlainText.
function safePlainText(raw, maxLen) {
  var limit = maxLen || MAX_TEXT_LENGTH
  var text = String(raw === undefined || raw === null ? "" : raw)
  text = text.replace(/[\r\n\t]+/g, " ")
  text = text.replace(/[\u0000-\u001F\u007F]/g, "")
  text = text.trim()
  if (text.length > limit) text = text.substring(0, limit - 1) + "…"
  return text
}

function safeSinkText(raw, maxLen) {
  return safePlainText(raw, maxLen)
    .replace(/</g, "\u2039")
    .replace(/>/g, "\u203A")
}

function sanitizeUrlInput(raw) {
  var text = String(raw === undefined || raw === null ? "" : raw)
  var firstLine = text.split(/[\r\n]+/)[0] || ""
  firstLine = firstLine.replace(/[\u0000-\u001F\u007F]/g, "").trim()
  if (firstLine.length > MAX_URL_LENGTH) firstLine = firstLine.substring(0, MAX_URL_LENGTH)
  return firstLine
}

function parseJsonResponse(raw) {
  var text = String(raw === undefined || raw === null ? "" : raw)
  if (text.length > MAX_RESPONSE_BYTES) {
    return { ok: false, error: "Response exceeded maximum allowed size" }
  }
  var trimmed = text.trim()
  if (trimmed === "") {
    return { ok: false, error: "Empty response from backend" }
  }
  try {
    var parsed = JSON.parse(trimmed)
    if (!parsed || typeof parsed !== "object") {
      return { ok: false, error: "Invalid JSON response from backend" }
    }
    return parsed
  } catch (err) {
    return { ok: false, error: "Invalid JSON response from backend" }
  }
}

function youtubeWatchUrl(videoId) {
  if (typeof videoId !== "string" || !YOUTUBE_VIDEO_ID_RE.test(videoId)) return ""
  return YOUTUBE_WATCH_BASE + videoId
}

function sanitizeHistoryItems(rawItems) {
  if (!Array.isArray(rawItems)) return []
  var out = []
  var count = Math.min(rawItems.length, MAX_HISTORY_ITEMS)
  for (var i = 0; i < count; i++) {
    var item = rawItems[i]
    if (!item || typeof item !== "object") continue
    var id = safePlainText(item.id, 128)
    if (id === "") continue
    out.push({
      id: id,
      video_id: youtubeWatchUrl(item.video_id) ? item.video_id : "",
      title: safePlainText(item.title, 180),
      channel: safePlainText(item.channel, 100),
      language: safePlainText(item.language, 40),
      date: safePlainText(item.date, 64)
    })
  }
  return out
}

function sanitizeTracks(rawTracks) {
  if (!Array.isArray(rawTracks)) return []
  var out = []
  var count = Math.min(rawTracks.length, MAX_TRACK_ITEMS)
  for (var i = 0; i < count; i++) {
    var track = rawTracks[i]
    if (!track || typeof track !== "object") continue
    var id = safePlainText(track.id, 128)
    var label = safePlainText(track.label, 140)
    if (id === "") continue
    out.push({
      id: id,
      label: label !== "" ? label : id
    })
  }
  return out
}

function suggestedExportFilename(title) {
  var base = safePlainText(title, 80)
  base = base.replace(/[\/\\:*?"<>|]/g, " ")
  base = base.replace(/\s+/g, " ").trim()
  base = base.replace(/^[\s.]+/, "").trim()
  if (base === "") base = "transcript"
  if (!/\.md$/i.test(base)) base += ".md"
  return base
}

function formatHistoryDate(rawDate, locale) {
  var text = safePlainText(rawDate, 64)
  if (text === "") return ""
  var parsed = new Date(text)
  if (!isNaN(parsed.getTime())) {
    try {
      return parsed.toLocaleString(locale, "d MMM yyyy, HH:mm")
    } catch (e) {
      return text
    }
  }
  return text
}

var SHORTCUT_MOD_ORDER = ["SUPER", "CTRL", "ALT", "SHIFT"]
var SHORTCUT_KEY_RE = /^(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))$/

function normalizeShortcutChord(raw) {
  var rawStr = String(raw === undefined || raw === null ? "" : raw)
  if (/[\u0000-\u001F\u007F"'\\;(){},\r\n]/.test(rawStr)) return ""
  var text = rawStr.trim()
  if (text === "" || text.length > 64) return ""
  var parts = text.split("+")
  if (parts.length < 2) return ""
  var seen = {}
  for (var i = 0; i < parts.length - 1; i++) {
    var mod = parts[i].trim().toUpperCase()
    if (SHORTCUT_MOD_ORDER.indexOf(mod) === -1) return ""
    if (seen[mod]) return ""
    seen[mod] = true
  }
  var key = parts[parts.length - 1].trim().toUpperCase()
  if (!SHORTCUT_KEY_RE.test(key)) return ""
  var out = []
  for (var j = 0; j < SHORTCUT_MOD_ORDER.length; j++) {
    if (seen[SHORTCUT_MOD_ORDER[j]]) out.push(SHORTCUT_MOD_ORDER[j])
  }
  out.push(key)
  return out.join(" + ")
}

function scriptPathFromUrl(resolvedUrl) {
  var url = String(resolvedUrl || "")
  if (url.indexOf("file://") === 0) {
    return decodeURIComponent(url.substring(7))
  }
  return url
}

function isHistoryMutationAction(action) {
  return action === "delete" || action === "clear"
}

function isResultContextAction(action) {
  return action === "export" || action === "copy"
}

function shouldSkipQueuedHistory(entry, currentRevision) {
  if (!entry || !entry.req || entry.req.action !== "history") return false
  return entry.historyRevision !== currentRevision
}

function shouldSkipQueuedResultAction(entry, currentResultGeneration) {
  if (!entry || !entry.req || !isResultContextAction(entry.req.action)) return false
  return entry.resultGeneration !== currentResultGeneration
}

function shouldSkipQueuedTracks(entry, currentTracksRevision) {
  if (!entry || !entry.req || entry.req.action !== "tracks") return false
  return entry.tracksRevision !== currentTracksRevision
}

function didResultStateChange(prevState, nextState) {
  if (!prevState || !nextState) return true
  if ((prevState.latestAvailable === true) !== (nextState.latestAvailable === true)) return true
  if (String(prevState.latestId || "") !== String(nextState.latestId || "")) return true
  var prevItems = Array.isArray(prevState.historyItems) ? prevState.historyItems : []
  var nextItems = Array.isArray(nextState.historyItems) ? nextState.historyItems : []
  if (prevItems.length !== nextItems.length) return true
  for (var i = 0; i < prevItems.length; i++) {
    var prevId = prevItems[i] ? String(prevItems[i].id || "") : ""
    var nextId = nextItems[i] ? String(nextItems[i].id || "") : ""
    if (prevId !== nextId) return true
  }
  return false
}

function hasPendingStateSync(auxCurrent, auxQueue, currentRevision) {
  function isPendingEntry(entry) {
    if (!entry || !entry.req) return false
    var action = String(entry.req.action || "")
    if (isHistoryMutationAction(action)) return true
    if (action === "history" && !shouldSkipQueuedHistory(entry, currentRevision)) return true
    return false
  }
  if (isPendingEntry(auxCurrent)) return true
  if (!Array.isArray(auxQueue)) return false
  for (var i = 0; i < auxQueue.length; i++) {
    if (isPendingEntry(auxQueue[i])) return true
  }
  return false
}

function planJobCompletion(res) {
  var safeTitle = res && res.title ? safePlainText(res.title, 180) : ""
  var copied = !(res && res.copied === false)

  if (copied) {
    return {
      statusKind: "success",
      notifyKind: "copied",
      notifyTitle: safeTitle,
      startSuccessTimer: true,
      pendingManualCopy: false,
      pendingManualCopyId: ""
    }
  }

  var recordId = ""
  if (res) {
    var candidate = safePlainText(res.recordId, 128)
    if (candidate === "" || candidate === "latest") {
      candidate = safePlainText(res.id, 128)
    }
    if (candidate !== "" && candidate !== "latest") {
      recordId = candidate
    }
  }

  return {
    statusKind: "idle",
    notifyKind: "",
    notifyTitle: "",
    startSuccessTimer: false,
    pendingManualCopy: true,
    pendingManualCopyId: recordId
  }
}

function reconcileHistoryResponse(state, current, res) {
  var isCurrent = !!(current && state && current.historyRevision === state.historyRevision)
  if (!res || res.ok !== true || !isCurrent) {
    return {
      apply: false,
      clearPendingManualCopy: !!(state && state.pendingManualCopy === true && isCurrent)
    }
  }

  var limit = clampLimit(state.historyLimit)
  var items = limit > 0 ? sanitizeHistoryItems(res.items).slice(0, limit) : []
  var hasLatestField = typeof res.latestAvailable === "boolean"
  var pendingManualCopy = state.pendingManualCopy === true
  var pendingId = safePlainText(state.pendingManualCopyId, 128)
  if (pendingId === "latest") pendingId = ""
  var currentStatus = String(state.statusKind || "idle")
  var prevLatestId = safePlainText(state.latestId, 128)
  if (prevLatestId === "latest") prevLatestId = ""

  if (!hasLatestField) {
    return {
      apply: true,
      items: items,
      latestAvailable: state.latestAvailable === true,
      latestTitle: String(state.latestTitle || ""),
      latestId: prevLatestId,
      statusKind: currentStatus,
      latestCleared: false,
      notifyManualCopy: false,
      clearPendingManualCopy: pendingManualCopy
    }
  }

  if (res.latestAvailable === false) {
    var wasAvailableOrManual = state.latestAvailable === true
      || String(state.latestTitle || "") !== ""
      || prevLatestId !== ""
      || currentStatus === "manualCopy"
    return {
      apply: true,
      items: items,
      latestAvailable: false,
      latestTitle: "",
      latestId: "",
      statusKind: currentStatus === "manualCopy" ? "idle" : currentStatus,
      latestCleared: wasAvailableOrManual,
      notifyManualCopy: false,
      clearPendingManualCopy: pendingManualCopy
    }
  }

  var nextTitle = safePlainText(res.latestTitle, 180)
  var nextId = safePlainText(res.latestId, 128)
  if (nextId === "latest") nextId = ""
  var idMatchesPending = pendingId !== "" && nextId !== "" && nextId === pendingId
  var promoteManualCopy = pendingManualCopy && (currentStatus === "idle" || currentStatus === "error") && idMatchesPending
  var nextStatus = currentStatus
  if (promoteManualCopy) {
    nextStatus = "manualCopy"
  } else if (
    currentStatus === "manualCopy" &&
    prevLatestId !== "" &&
    nextId !== prevLatestId
  ) {
    nextStatus = "idle"
  }
  return {
    apply: true,
    items: items,
    latestAvailable: true,
    latestTitle: nextTitle,
    latestId: nextId,
    statusKind: nextStatus,
    latestCleared: false,
    notifyManualCopy: promoteManualCopy,
    clearPendingManualCopy: pendingManualCopy
  }
}
