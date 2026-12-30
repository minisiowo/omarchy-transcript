import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import "TranscriptLogic.js" as Logic

Item {
  id: root

  property var shell: null

  visible: false
  width: 0
  height: 0

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  readonly property string home: Quickshell.env("HOME")
  readonly property string configDir: (Quickshell.env("XDG_CONFIG_HOME") || (home + "/.config")) + "/omarchy/transcript"
  readonly property string configPath: configDir + "/config.json"
  readonly property string scriptPath: Logic.scriptPathFromUrl(Qt.resolvedUrl("transcript.py"))

  // User settings (loaded from config.json when present, otherwise seeded from widget settings).
  property bool configFilePresent: false
  property string languages: Logic.DEFAULT_LANGUAGES
  property bool translations: false
  property int historyLimit: Logic.DEFAULT_LIMIT

  // Primary job state (quick / fetch).
  readonly property bool busy: jobProcess.running || root._jobInFlight
  property string statusKind: "idle" // idle | busy | success | manualCopy | error | canceled
  property string activeAction: ""
  property string activeUrl: ""
  property string activeTrack: ""
  property string lastError: ""
  property string statusNotice: ""
  property bool latestAvailable: false
  property string latestTitle: ""
  property string latestId: ""
  property bool stateStale: false
  property int resultGeneration: 0

  // Auxiliary UI state (history / tracks / export / shortcut).
  property bool historyLoading: false
  property var historyItems: []
  property bool tracksLoading: false
  property string tracksUrl: ""
  property var tracks: []
  property bool exportBusy: false
  property bool shortcutLoading: false
  property bool shortcutSaving: false
  property string shortcutChord: ""
  property string shortcutActiveChord: ""
  property bool shortcutConfigured: false
  property bool shortcutActive: false
  property bool shortcutCustom: false
  property string shortcutFeedback: ""
  property string shortcutFeedbackKind: "" // "" | "success" | "warning" | "error"

  property bool _jobInFlight: false
  property bool _jobCanceled: false
  property bool _jobTimedOut: false
  property bool _pendingManualCopy: false
  property string _pendingManualCopyId: ""
  property var _auxQueue: []
  property var _auxCurrent: null
  property bool _auxTimedOut: false
  property int _historyRevision: 0
  property int _tracksRevision: 0

  signal panelRequested(string action)
  signal pasteReceived(string url)
  signal exportOverwriteNeeded(string itemId, string path, int generation, string expectedId)
  signal exportCompleted(string itemId, string path, int generation)
  signal settingsSaved()
  signal latestCleared()

  function syncWidgetSettings(langs, allowTranslations, limit) {
    if (root.configFilePresent) return
    var prevLimit = root.historyLimit
    root.languages = Logic.normalizeLanguages(langs)
    root.translations = allowTranslations === true
    root.historyLimit = Logic.clampLimit(limit)
    if (root.historyLimit !== prevLimit) {
      root.refreshHistory()
    }
  }

  function saveSettings(langs, allowTranslations, limit) {
    root.languages = Logic.normalizeLanguages(langs)
    root.translations = allowTranslations === true
    root.historyLimit = Logic.clampLimit(limit)
    root.configFilePresent = true
    ensureConfigDir.running = true
    root.refreshHistory()
  }

  function _writeConfigFile() {
    var payload = JSON.stringify({
      version: 1,
      languages: root.languages,
      translations: root.translations,
      limit: root.historyLimit
    }, null, 2) + "\n"
    configFile.setText(payload)
    root.settingsSaved()
  }

  function _loadConfig(raw) {
    var text = String(raw || "").trim()
    if (text === "") {
      root.configFilePresent = false
      return
    }
    try {
      var prevLimit = root.historyLimit
      var cfg = Logic.normalizedConfig(JSON.parse(text))
      root.languages = cfg.languages
      root.translations = cfg.translations
      root.historyLimit = cfg.limit
      root.configFilePresent = true
      if (root.historyLimit !== prevLimit) {
        root.refreshHistory()
      }
    } catch (e) {
      console.warn("omarchy-transcript: invalid config.json:", String(e))
    }
  }

  function _notify(title, body, urgent) {
    var safeTitle = Logic.safeSinkText(title, 120)
    var safeBody = Logic.safeSinkText(body, 220)
    var argv = ["omarchy-notification-send"]
    if (urgent) {
      argv.push("-u")
      argv.push("critical")
    }
    argv.push(safeTitle)
    if (safeBody !== "") argv.push(safeBody)
    Util.execArgv(argv)
  }

  function _baseRequest(action) {
    return {
      action: action,
      languages: root.languages,
      translations: root.translations,
      limit: root.historyLimit
    }
  }

  function clearBanner() {
    if (root.statusKind === "error" || root.statusKind === "canceled" || root.statusKind === "success") {
      root.statusKind = "idle"
    }
    root.lastError = ""
    root.statusNotice = ""
  }

  function quickCopy() {
    if (root.busy) {
      root.panelRequested("open")
      return false
    }
    var req = root._baseRequest("quick")
    root._startJob(req, "quick", "", "")
    return true
  }

  function fetchUrl(url, trackId) {
    if (root.busy) {
      root.panelRequested("open")
      return false
    }
    var cleaned = Logic.sanitizeUrlInput(url)
    if (cleaned === "") {
      root.statusKind = "error"
      root.lastError = strings.t("error.emptyUrl")
      return false
    }
    var req = root._baseRequest("fetch")
    req.url = cleaned
    var track = Logic.safePlainText(trackId, 128)
    if (track !== "") req.track = track
    root._startJob(req, "fetch", cleaned, track)
    return true
  }

  function cancelJob() {
    if (!jobProcess.running) return false
    root._jobCanceled = true
    jobTimeoutTimer.stop()
    jobProcess.running = false
    return true
  }

  function _startJob(req, action, url, track) {
    successResetTimer.stop()
    root._jobInFlight = true
    root._bumpResultGeneration()
    root._jobCanceled = false
    root._jobTimedOut = false
    root._pendingManualCopy = false
    root._pendingManualCopyId = ""
    root.activeAction = action
    root.activeUrl = url
    root.activeTrack = track
    root.lastError = ""
    root.statusNotice = ""
    root.statusKind = "busy"
    jobProcess.payload = JSON.stringify(req) + "\n"
    jobProcess.stdoutText = ""
    jobProcess.stderrText = ""
    jobProcess.stdoutDone = false
    jobProcess.processExited = false
    jobProcess.finishedHandled = false
    jobProcess.lastExitCode = 0
    jobProcess.stdinEnabled = true
    jobProcess.command = ["python3", root.scriptPath]
    jobProcess.running = true
    jobTimeoutTimer.restart()
  }

  function _maybeFinishJob() {
    if (jobProcess.finishedHandled || !jobProcess.processExited) return
    if (!jobProcess.stdoutDone && !root._jobCanceled && !root._jobTimedOut) return
    jobProcess.finishedHandled = true
    root._finishJob(jobProcess.lastExitCode)
  }

  function _finishJob(exitCode) {
    jobTimeoutTimer.stop()
    root.activeAction = ""
    root.activeTrack = ""
    root.stateStale = true
    root._bumpResultGeneration()

    if (root._jobCanceled) {
      root._jobCanceled = false
      root._pendingManualCopy = false
      root._pendingManualCopyId = ""
      root.statusKind = "canceled"
      root.lastError = ""
      root._notify(strings.t("notify.canceled.title"), strings.t("notify.canceled.body"), false)
      successResetTimer.restart()
    } else if (root._jobTimedOut) {
      root._jobTimedOut = false
      root._pendingManualCopy = false
      root._pendingManualCopyId = ""
      root.statusKind = "error"
      root.lastError = strings.t("error.timeout")
      root._notify(strings.t("notify.error.title"), root.lastError, true)
    } else {
      var res = Logic.parseJsonResponse(jobProcess.stdoutText)
      if (res.ok === true) {
        var plan = Logic.planJobCompletion(res)
        root.statusKind = plan.statusKind
        root.lastError = ""
        root._pendingManualCopy = plan.pendingManualCopy
        root._pendingManualCopyId = plan.pendingManualCopyId

        if (plan.notifyKind === "copied") {
          root._notify(
            strings.t("notify.copied.title"),
            plan.notifyTitle !== "" ? plan.notifyTitle : strings.t("notify.copied.body"),
            false
          )
        }
        if (plan.startSuccessTimer) {
          successResetTimer.restart()
        }
      } else {
        var errMsg = Logic.safePlainText(res.error, 240)
        if (errMsg === "" || errMsg === "Empty response from backend") {
          var stderrFallback = Logic.safePlainText(jobProcess.stderrText, 240)
          errMsg = stderrFallback !== "" ? stderrFallback : strings.t("error.backendMissing")
        }
        root._pendingManualCopy = false
        root._pendingManualCopyId = ""
        root.statusKind = "error"
        root.lastError = errMsg
        root._notify(strings.t("notify.error.title"), errMsg, true)
      }
    }

    root.refreshHistory()
    root._jobInFlight = false
  }

  // ---- Auxiliary backend actions (tracks, history, paste, copy, delete, clear, export)

  function refreshHistory() {
    root._historyRevision += 1
    if (root.historyLimit === 0) {
      root.historyItems = []
    }
    root.historyLoading = true
    root._enqueueAux(
      root._baseRequest("history"),
      10000,
      { historyRevision: root._historyRevision }
    )
  }

  function loadTracks(url) {
    var cleaned = Logic.sanitizeUrlInput(url)
    if (cleaned === "") {
      if (!root.busy) {
        root.lastError = strings.t("error.emptyUrl")
        root.statusKind = "error"
      }
      return
    }
    root._tracksRevision += 1
    root.tracksLoading = true
    root.tracksUrl = cleaned
    root.tracks = []
    if (!root.busy) root.lastError = ""
    var req = root._baseRequest("tracks")
    req.url = cleaned
    root._enqueueAux(req, 30000, {
      tracksRevision: root._tracksRevision,
      resultGeneration: root.resultGeneration
    })
  }

  function requestPaste() {
    root._enqueueAux(root._baseRequest("paste"), 5000)
  }

  function _resolveExpectedLatestId(expectedId) {
    var candidate = Logic.safePlainText(
      expectedId !== undefined && expectedId !== null ? expectedId : root.latestId,
      128
    )
    if (candidate === "" || candidate === "latest") return ""
    return candidate
  }

  function copyEntry(itemId, expectedGeneration, expectedId) {
    var id = Logic.safePlainText(itemId, 128)
    if (id === "" || root.stateStale) return false
    if (
      expectedGeneration !== undefined &&
      expectedGeneration !== null &&
      Number(expectedGeneration) !== root.resultGeneration
    ) {
      return false
    }
    var req = root._baseRequest("copy")
    req.id = id
    if (id === "latest") {
      var targetLatestId = root._resolveExpectedLatestId(expectedId)
      if (targetLatestId === "") return false
      req.expectedId = targetLatestId
    }
    root._enqueueAux(req, 10000, { resultGeneration: root.resultGeneration })
    return true
  }

  function deleteEntry(itemId, expectedGeneration, expectedId) {
    var id = Logic.safePlainText(itemId, 128)
    if (id === "") return false
    if (
      expectedGeneration !== undefined &&
      expectedGeneration !== null &&
      (root.stateStale || Number(expectedGeneration) !== root.resultGeneration)
    ) {
      return false
    }
    var req = root._baseRequest("delete")
    req.id = id
    if (id === "latest") {
      var targetLatestId = root._resolveExpectedLatestId(expectedId)
      if (targetLatestId === "") return false
      req.expectedId = targetLatestId
    }
    root._historyRevision += 1
    root.stateStale = true
    root._bumpResultGeneration()
    root._enqueueAux(req, 10000)
    return true
  }

  function clearHistory(expectedGeneration, cutoffMs) {
    // Panel requests wait for a running fetch so its result cannot be cleared unseen.
    if (
      expectedGeneration !== undefined &&
      expectedGeneration !== null &&
      (root.busy || root.stateStale || Number(expectedGeneration) !== root.resultGeneration)
    ) {
      return false
    }
    var cutoff = (cutoffMs !== undefined && cutoffMs !== null)
      ? Math.floor(Number(cutoffMs))
      : Date.now()
    if (!isFinite(cutoff) || cutoff < 0) cutoff = Date.now()
    root._historyRevision += 1
    root.stateStale = true
    root._bumpResultGeneration()
    var req = root._baseRequest("clear")
    req.cutoff = cutoff
    root._enqueueAux(req, 10000)
    return true
  }

  function exportEntry(itemId, destinationPath, overwrite, expectedGeneration, expectedId) {
    var id = Logic.safePlainText(itemId, 128)
    var dest = Logic.safePlainText(destinationPath, 1024)
    if (id === "" || root.stateStale) return false
    if (
      expectedGeneration !== undefined &&
      expectedGeneration !== null &&
      Number(expectedGeneration) !== root.resultGeneration
    ) {
      return false
    }
    if (dest === "") {
      if (!root.busy) {
        root.lastError = strings.t("error.emptyPath")
        root.statusKind = "error"
      }
      return false
    }
    var req = root._baseRequest("export")
    req.id = id
    req.path = dest
    req.overwrite = overwrite === true
    if (id === "latest") {
      var targetLatestId = root._resolveExpectedLatestId(expectedId)
      if (targetLatestId === "") return false
      req.expectedId = targetLatestId
    }
    root.exportBusy = true
    root._enqueueAux(req, 15000, { resultGeneration: root.resultGeneration })
    return true
  }

  function clearShortcutFeedback() {
    root.shortcutFeedback = ""
    root.shortcutFeedbackKind = ""
  }

  function loadShortcut() {
    root.shortcutLoading = true
    root._enqueueAux(root._baseRequest("shortcutGet"), 10000)
  }

  function saveShortcut(rawChord) {
    var canonical = Logic.normalizeShortcutChord(rawChord)
    if (canonical === "") {
      root.shortcutFeedback = strings.t("settings.shortcut.invalid")
      root.shortcutFeedbackKind = "error"
      return false
    }
    root.shortcutSaving = true
    root.shortcutFeedback = ""
    root.shortcutFeedbackKind = ""
    var req = root._baseRequest("shortcutSet")
    req.chord = canonical
    // Allow five bounded hyprctl calls including rollback.
    root._enqueueAux(req, 35000)
    return true
  }

  function _hasCurrentHistoryQueued() {
    for (var i = 0; i < root._auxQueue.length; i++) {
      var item = root._auxQueue[i]
      if (
        item && item.req && item.req.action === "history" &&
        !Logic.shouldSkipQueuedHistory(item, root._historyRevision)
      ) {
        return true
      }
    }
    return false
  }

  function _hasCurrentExportQueued() {
    for (var i = 0; i < root._auxQueue.length; i++) {
      var item = root._auxQueue[i]
      if (
        item && item.req && item.req.action === "export" &&
        !Logic.shouldSkipQueuedResultAction(item, root.resultGeneration)
      ) {
        return true
      }
    }
    return false
  }

  function _hasCurrentTracksQueued() {
    for (var i = 0; i < root._auxQueue.length; i++) {
      var item = root._auxQueue[i]
      if (
        item && item.req && item.req.action === "tracks" &&
        !Logic.shouldSkipQueuedTracks(item, root._tracksRevision)
      ) {
        return true
      }
    }
    return false
  }

  function _pruneObsoleteResultActions() {
    if (root._auxQueue.length > 0) {
      var kept = []
      for (var i = 0; i < root._auxQueue.length; i++) {
        var item = root._auxQueue[i]
        if (Logic.shouldSkipQueuedResultAction(item, root.resultGeneration)) {
          continue
        }
        kept.push(item)
      }
      if (kept.length !== root._auxQueue.length) {
        root._auxQueue = kept
      }
    }
    var runningCurrentExport = !!(
      root._auxCurrent &&
      root._auxCurrent.req &&
      root._auxCurrent.req.action === "export" &&
      !Logic.shouldSkipQueuedResultAction(root._auxCurrent, root.resultGeneration)
    )
    if (!runningCurrentExport && !root._hasCurrentExportQueued()) {
      root.exportBusy = false
    }
  }

  function _bumpResultGeneration() {
    root.resultGeneration += 1
    root._pruneObsoleteResultActions()
  }

  function _clearStaleAfterFailedRefresh() {
    var hadLatest = root.latestAvailable || root.latestTitle !== "" || root.latestId !== "" || root.statusKind === "manualCopy"
    root.latestAvailable = false
    root.latestTitle = ""
    root.latestId = ""
    root.historyItems = []
    if (root.statusKind === "manualCopy") {
      root.statusKind = "idle"
    }
    root._bumpResultGeneration()
    root.stateStale = false
    if (hadLatest) {
      root.latestCleared()
    }
  }

  function _enqueueAux(req, timeoutMs, meta) {
    var info = meta || {}
    var queue = root._auxQueue.slice()
    queue.push({
      req: req,
      timeoutMs: timeoutMs || 10000,
      historyRevision: info.historyRevision || 0,
      resultGeneration: info.resultGeneration === undefined ? 0 : info.resultGeneration,
      tracksRevision: info.tracksRevision || 0
    })
    root._auxQueue = queue
    if (!auxProcess.running) root._pumpAux()
  }

  function _pumpAux() {
    if (auxProcess.running || root._auxQueue.length === 0) return
    var queue = root._auxQueue.slice()
    var next = null
    var skippedHistory = false
    var skippedExport = false
    var skippedTracks = false
    while (queue.length > 0) {
      var candidate = queue.shift()
      if (Logic.shouldSkipQueuedHistory(candidate, root._historyRevision)) {
        skippedHistory = true
        continue
      }
      if (Logic.shouldSkipQueuedResultAction(candidate, root.resultGeneration)) {
        if (candidate && candidate.req && candidate.req.action === "export") {
          skippedExport = true
        }
        continue
      }
      if (Logic.shouldSkipQueuedTracks(candidate, root._tracksRevision)) {
        skippedTracks = true
        continue
      }
      next = candidate
      break
    }
    root._auxQueue = queue
    if (
      skippedHistory &&
      (!next || !next.req || next.req.action !== "history") &&
      !root._hasCurrentHistoryQueued()
    ) {
      root.historyLoading = false
    }
    if (
      skippedExport &&
      (!next || !next.req || next.req.action !== "export") &&
      !root._hasCurrentExportQueued()
    ) {
      root.exportBusy = false
    }
    if (
      skippedTracks &&
      (!next || !next.req || next.req.action !== "tracks") &&
      !root._hasCurrentTracksQueued()
    ) {
      root.tracksLoading = false
    }
    if (
      root.stateStale &&
      !Logic.hasPendingStateSync(next, root._auxQueue, root._historyRevision)
    ) {
      root._clearStaleAfterFailedRefresh()
    }
    if (!next) return
    root._auxCurrent = next
    root._auxTimedOut = false
    auxProcess.payload = JSON.stringify(next.req) + "\n"
    auxProcess.stdoutText = ""
    auxProcess.stderrText = ""
    auxProcess.stdoutDone = false
    auxProcess.processExited = false
    auxProcess.finishedHandled = false
    auxProcess.lastExitCode = 0
    auxProcess.stdinEnabled = true
    auxProcess.command = ["python3", root.scriptPath]
    auxProcess.running = true
    auxTimeoutTimer.interval = next.timeoutMs
    auxTimeoutTimer.restart()
  }

  function _maybeFinishAux() {
    if (auxProcess.finishedHandled || !auxProcess.processExited) return
    if (!auxProcess.stdoutDone && !root._auxTimedOut) return
    auxProcess.finishedHandled = true
    root._finishAux(auxProcess.lastExitCode)
  }

  function _finishAux(exitCode) {
    auxTimeoutTimer.stop()
    var current = root._auxCurrent
    root._auxCurrent = null
    var req = current ? current.req : null
    var action = req ? String(req.action || "") : ""
    var isCurrentResult = !!(current && current.resultGeneration === root.resultGeneration)
    var isCurrentTracks = !!(current && current.tracksRevision === root._tracksRevision)

    if (action === "history" && !root._hasCurrentHistoryQueued()) root.historyLoading = false
    if (action === "tracks" && !root._hasCurrentTracksQueued()) root.tracksLoading = false
    if (action === "export" && !root._hasCurrentExportQueued()) root.exportBusy = false
    if (action === "shortcutGet") root.shortcutLoading = false
    if (action === "shortcutSet") root.shortcutSaving = false

    if (root._auxTimedOut) {
      root._auxTimedOut = false
      if (action === "history") {
        if (current && current.historyRevision === root._historyRevision) {
          root._pendingManualCopy = false
          root._pendingManualCopyId = ""
          if (
            root.stateStale &&
            !Logic.hasPendingStateSync(null, root._auxQueue, root._historyRevision)
          ) {
            root._clearStaleAfterFailedRefresh()
          }
          if (!root.busy) {
            root.lastError = strings.t("error.timeout")
            root.statusKind = "error"
          }
        }
      } else if (action === "shortcutGet" || action === "shortcutSet") {
        root.shortcutFeedback = strings.t("error.timeout")
        root.shortcutFeedbackKind = "error"
      } else if (Logic.isResultContextAction(action)) {
        if (isCurrentResult && !root.busy) {
          root.lastError = strings.t("error.timeout")
          root.statusKind = "error"
        }
      } else if (action === "tracks") {
        if (isCurrentTracks && !root.busy) {
          root.lastError = strings.t("error.timeout")
          root.statusKind = "error"
        }
      } else if (action !== "paste") {
        if (!root.busy) {
          root.lastError = strings.t("error.timeout")
          root.statusKind = "error"
        }
      }
      if (Logic.isHistoryMutationAction(action)) {
        root.refreshHistory()
      }
      Qt.callLater(root._pumpAux)
      return
    }

    var res = Logic.parseJsonResponse(auxProcess.stdoutText)

    if (action === "history") {
      var isCurrent = !!(current && current.historyRevision === root._historyRevision)
      var reconciled = Logic.reconcileHistoryResponse(
        {
          historyRevision: root._historyRevision,
          historyLimit: root.historyLimit,
          latestAvailable: root.latestAvailable,
          latestTitle: root.latestTitle,
          latestId: root.latestId,
          statusKind: root.statusKind,
          pendingManualCopy: root._pendingManualCopy,
          pendingManualCopyId: root._pendingManualCopyId
        },
        current,
        res
      )
      if (reconciled.clearPendingManualCopy) {
        root._pendingManualCopy = false
        root._pendingManualCopyId = ""
      }
      if (reconciled.apply) {
        var resultStateChanged = Logic.didResultStateChange(
          {
            latestAvailable: root.latestAvailable,
            latestId: root.latestId,
            historyItems: root.historyItems
          },
          {
            latestAvailable: reconciled.latestAvailable,
            latestId: reconciled.latestId,
            historyItems: reconciled.items
          }
        )
        root.historyItems = reconciled.items
        root.latestAvailable = reconciled.latestAvailable
        root.latestTitle = reconciled.latestTitle
        root.latestId = reconciled.latestId
        root.statusKind = reconciled.statusKind
        if (resultStateChanged) {
          root._bumpResultGeneration()
        }
        root.stateStale = false
        if (reconciled.latestCleared) {
          root.latestCleared()
        }
        if (reconciled.notifyManualCopy) {
          root.lastError = ""
          root._notify(strings.t("notify.manualCopy.title"), strings.t("notify.manualCopy.body"), false)
        }
      } else if (
        isCurrent &&
        root.stateStale &&
        !Logic.hasPendingStateSync(null, root._auxQueue, root._historyRevision)
      ) {
        root._clearStaleAfterFailedRefresh()
        if (!root.busy && root.lastError === "") {
          root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
          root.statusKind = "error"
        }
      }
    } else if (action === "tracks") {
      if (isCurrentTracks) {
        if (res.ok === true) {
          root.tracks = Logic.sanitizeTracks(res.tracks)
          if (isCurrentResult && !root.busy) {
            root.lastError = ""
            if (root.statusKind === "error") root.statusKind = "idle"
          }
        } else {
          root.tracks = []
          if (!root.busy) {
            root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
            root.statusKind = "error"
          }
        }
      }
    } else if (action === "paste") {
      if (res.ok === true && res.url) {
        root.pasteReceived(Logic.sanitizeUrlInput(res.url))
      }
    } else if (action === "copy") {
      if (isCurrentResult) {
        if (res.ok === true) {
          if (!root.busy) {
            root.statusKind = "success"
            successResetTimer.restart()
          }
          root.lastError = ""
          root._notify(strings.t("notify.copied.title"), strings.t("notify.copied.body"), false)
        } else {
          if (!root.busy) {
            root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
            root.statusKind = "error"
          }
          if (res.code === "latest_changed") {
            root.refreshHistory()
          }
        }
      }
    } else if (Logic.isHistoryMutationAction(action)) {
      if (res.ok !== true) {
        root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        if (!root.busy) root.statusKind = "error"
      }
      root.refreshHistory()
    } else if (action === "export") {
      if (isCurrentResult) {
        if (res.ok === true) {
          var savedPath = Logic.safePlainText(req ? req.path : "", 240)
          root.statusNotice = strings.t("export.saved").arg(savedPath)
          root.lastError = ""
          if (!root.busy && root.statusKind === "error") root.statusKind = "idle"
          root._notify(strings.t("notify.exported.title"), savedPath, false)
          root.exportCompleted(String(req ? (req.id || "") : ""), savedPath, current.resultGeneration)
        } else if (res.error === "exists" && req) {
          if (!root.stateStale) {
            root.exportOverwriteNeeded(
              String(req.id || ""),
              String(req.path || ""),
              current.resultGeneration,
              String(req.expectedId || "")
            )
          }
        } else {
          if (!root.busy) {
            root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
            root.statusKind = "error"
          }
          if (res.code === "latest_changed") {
            root.refreshHistory()
          }
        }
      }
    } else if (action === "shortcutGet") {
      if (res.ok === true) {
        root.shortcutConfigured = res.configured === true
        root.shortcutChord = Logic.safePlainText(res.chord, 64)
        root.shortcutActive = res.active === true
        root.shortcutActiveChord = Logic.safePlainText(res.activeChord, 64)
        root.shortcutCustom = res.custom === true
        var warning = Logic.safePlainText(res.error, 240)
        if (warning !== "") {
          root.shortcutFeedback = warning
          root.shortcutFeedbackKind = "warning"
        }
      } else {
        root.shortcutFeedback = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        root.shortcutFeedbackKind = "error"
      }
    } else if (action === "shortcutSet") {
      if (res.ok === true) {
        var applied = Logic.safePlainText(res.chord, 64)
        if (applied !== "") {
          root.shortcutChord = applied
          root.shortcutActiveChord = applied
          root.shortcutConfigured = true
          root.shortcutActive = true
          root.shortcutCustom = false
        }
        root.shortcutFeedback = res.changed === false
          ? strings.t("settings.shortcut.unchanged").arg(applied)
          : strings.t("settings.shortcut.saved").arg(applied)
        root.shortcutFeedbackKind = "success"
      } else {
        root.shortcutFeedback = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        root.shortcutFeedbackKind = "error"
      }
    }

    Qt.callLater(root._pumpAux)
  }

  // ---- Processes & Timers

  Process {
    id: jobProcess
    property string payload: ""
    property string stdoutText: ""
    property string stderrText: ""
    property bool stdoutDone: false
    property bool processExited: false
    property bool finishedHandled: false
    property int lastExitCode: 0

    onStarted: {
      if (stdinEnabled) {
        write(payload)
        payload = ""
        stdinEnabled = false
      }
    }

    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        jobProcess.stdoutText = text
        jobProcess.stdoutDone = true
        root._maybeFinishJob()
      }
    }

    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: jobProcess.stderrText = text
    }

    onExited: function(exitCode) {
      jobProcess.lastExitCode = exitCode
      jobProcess.processExited = true
      root._maybeFinishJob()
    }
  }

  Timer {
    id: jobTimeoutTimer
    interval: 90000
    repeat: false
    onTriggered: {
      if (!jobProcess.running && !root._jobInFlight) return
      root._jobTimedOut = true
      jobProcess.running = false
      if (!jobProcess.processExited) {
        jobProcess.processExited = true
        root._maybeFinishJob()
      }
    }
  }

  Process {
    id: auxProcess
    property string payload: ""
    property string stdoutText: ""
    property string stderrText: ""
    property bool stdoutDone: false
    property bool processExited: false
    property bool finishedHandled: false
    property int lastExitCode: 0

    onStarted: {
      if (stdinEnabled) {
        write(payload)
        payload = ""
        stdinEnabled = false
      }
    }

    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        auxProcess.stdoutText = text
        auxProcess.stdoutDone = true
        root._maybeFinishAux()
      }
    }

    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: auxProcess.stderrText = text
    }

    onExited: function(exitCode) {
      auxProcess.lastExitCode = exitCode
      auxProcess.processExited = true
      root._maybeFinishAux()
    }
  }

  Timer {
    id: auxTimeoutTimer
    interval: 10000
    repeat: false
    onTriggered: {
      if (!auxProcess.running) return
      root._auxTimedOut = true
      auxProcess.running = false
    }
  }

  Timer {
    id: successResetTimer
    interval: 5000
    repeat: false
    onTriggered: {
      if (root.statusKind === "success" || root.statusKind === "canceled") {
        root.statusKind = "idle"
      }
    }
  }

  Process {
    id: ensureConfigDir
    command: ["mkdir", "-p", root.configDir]
    onExited: root._writeConfigFile()
  }

  FileView {
    id: configFile
    path: root.configPath
    watchChanges: true
    atomicWrites: true
    printErrors: false
    onLoaded: root._loadConfig(text())
    onLoadFailed: root.configFilePresent = false
    onFileChanged: reload()
  }

  IpcHandler {
    target: "io.github.minisiowo.transcript.service"

    function quick(): string {
      if (root.busy) {
        root.panelRequested("open")
        return "busy"
      }
      root.quickCopy()
      return "ok"
    }

    function open(): string {
      root.panelRequested("open")
      return "ok"
    }

    function close(): string {
      root.panelRequested("close")
      return "ok"
    }

    function toggle(): string {
      root.panelRequested("toggle")
      return "ok"
    }

    function cancel(): string {
      return root.cancelJob() ? "ok" : "idle"
    }

    function status(): string {
      return JSON.stringify({
        statusKind: (root.statusKind === "manualCopy" && root.stateStale) ? "idle" : root.statusKind,
        busy: root.busy,
        activeAction: root.activeAction,
        activeUrl: root.activeUrl,
        latestAvailable: root.stateStale ? false : root.latestAvailable,
        latestId: root.stateStale ? "" : root.latestId,
        stateStale: root.stateStale,
        historyCount: root.historyItems.length,
        languages: root.languages,
        translations: root.translations,
        limit: root.historyLimit,
        lastError: root.lastError
      })
    }
  }

  Component.onCompleted: {
    Qt.callLater(function() { configFile.reload() })
  }
}
