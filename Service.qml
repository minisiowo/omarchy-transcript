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
  readonly property bool busy: jobProcess.running
  property string statusKind: "idle" // idle | busy | success | manualCopy | error | canceled
  property string activeAction: ""
  property string activeUrl: ""
  property string activeTrack: ""
  property string lastError: ""
  property string statusNotice: ""
  property bool latestAvailable: false
  property string latestTitle: ""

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

  property bool _jobCanceled: false
  property bool _jobTimedOut: false
  property bool _jobHadOverlappingMutation: false
  property bool _pendingManualCopy: false
  property var _auxQueue: []
  property var _auxCurrent: null
  property bool _auxTimedOut: false
  property int _historyRevision: 0

  signal panelRequested(string action)
  signal pasteReceived(string url)
  signal exportOverwriteNeeded(string itemId, string path)
  signal exportCompleted(string path)
  signal settingsSaved()
  signal latestCleared()

  function syncWidgetSettings(langs, allowTranslations, limit) {
    if (root.configFilePresent) return
    root.languages = Logic.normalizeLanguages(langs)
    root.translations = allowTranslations === true
    root.historyLimit = Logic.clampLimit(limit)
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
      var cfg = Logic.normalizedConfig(JSON.parse(text))
      root.languages = cfg.languages
      root.translations = cfg.translations
      root.historyLimit = cfg.limit
      root.configFilePresent = true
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

  function _resetLatestState() {
    root.latestAvailable = false
    root.latestTitle = ""
    if (root.statusKind === "manualCopy") {
      root.statusKind = "idle"
    }
    root.latestCleared()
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
    root._jobCanceled = false
    root._jobTimedOut = false
    root._jobHadOverlappingMutation = Logic.hasPendingHistoryMutation(root._auxCurrent, root._auxQueue)
    root._pendingManualCopy = false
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
    var action = root.activeAction
    var hadOverlap = root._jobHadOverlappingMutation
    root._jobHadOverlappingMutation = false
    root.activeAction = ""
    root.activeTrack = ""

    if (root._jobCanceled) {
      root._jobCanceled = false
      root.statusKind = "canceled"
      root.lastError = ""
      root._notify(strings.t("notify.canceled.title"), strings.t("notify.canceled.body"), false)
      successResetTimer.restart()
      return
    }

    if (root._jobTimedOut) {
      root._jobTimedOut = false
      root.statusKind = "error"
      root.lastError = strings.t("error.timeout")
      root._notify(strings.t("notify.error.title"), root.lastError, true)
      return
    }

    var res = Logic.parseJsonResponse(jobProcess.stdoutText)
    if (res.ok === true) {
      var plan = Logic.planJobCompletion(res, root.historyLimit, hadOverlap)
      if (!plan.latestAvailable && (root.latestAvailable || root.latestTitle !== "")) {
        root._resetLatestState()
      }
      root.latestAvailable = plan.latestAvailable
      root.latestTitle = plan.latestTitle
      root.statusKind = plan.statusKind
      root.lastError = ""

      if (plan.notifyKind === "manualCopy") {
        root._notify(strings.t("notify.manualCopy.title"), strings.t("notify.manualCopy.body"), false)
      } else if (plan.notifyKind === "copied") {
        root._notify(
          strings.t("notify.copied.title"),
          plan.notifyTitle !== "" ? plan.notifyTitle : strings.t("notify.copied.body"),
          false
        )
      }
      if (plan.startSuccessTimer) {
        successResetTimer.restart()
      }

      root._pendingManualCopy = plan.deferManualCopy
      if (plan.refreshHistory) {
        root._refreshHistoryState(plan.reconcileLatest)
      }
      return
    }

    var errMsg = Logic.safePlainText(res.error, 240)
    if (errMsg === "" || errMsg === "Empty response from backend") {
      var stderrFallback = Logic.safePlainText(jobProcess.stderrText, 240)
      errMsg = stderrFallback !== "" ? stderrFallback : strings.t("error.backendMissing")
    }
    root.statusKind = "error"
    root.lastError = errMsg
    root._notify(strings.t("notify.error.title"), errMsg, true)
  }

  // ---- Auxiliary backend actions (tracks, history, paste, copy, delete, clear, export)

  function refreshHistory() {
    root._refreshHistoryState(false)
  }

  function _refreshHistoryState(reconcileLatest) {
    root._historyRevision += 1
    var shouldReconcile = reconcileLatest === true
    if (root.historyLimit === 0) {
      root.historyItems = []
      root.historyLoading = false
      if (!shouldReconcile) return
    } else {
      root.historyLoading = true
    }
    root._enqueueAux(
      root._baseRequest("history"),
      10000,
      root._historyRevision,
      shouldReconcile
    )
  }

  function loadTracks(url) {
    var cleaned = Logic.sanitizeUrlInput(url)
    if (cleaned === "") {
      root.lastError = strings.t("error.emptyUrl")
      root.statusKind = "error"
      return
    }
    root.tracksLoading = true
    root.tracksUrl = cleaned
    root.tracks = []
    root.lastError = ""
    var req = root._baseRequest("tracks")
    req.url = cleaned
    root._enqueueAux(req, 30000)
  }

  function requestPaste() {
    root._enqueueAux(root._baseRequest("paste"), 5000)
  }

  function copyEntry(itemId) {
    var id = Logic.safePlainText(itemId, 128)
    if (id === "") return
    var req = root._baseRequest("copy")
    req.id = id
    root._enqueueAux(req, 10000)
  }

  function deleteEntry(itemId) {
    var id = Logic.safePlainText(itemId, 128)
    if (id === "") return
    root._historyRevision += 1
    if (root.activeAction !== "") root._jobHadOverlappingMutation = true
    var req = root._baseRequest("delete")
    req.id = id
    root._enqueueAux(req, 10000)
  }

  function clearHistory() {
    root._historyRevision += 1
    if (root.activeAction !== "") root._jobHadOverlappingMutation = true
    root._enqueueAux(root._baseRequest("clear"), 10000)
  }

  function exportEntry(itemId, destinationPath, overwrite) {
    var id = Logic.safePlainText(itemId, 128)
    var dest = Logic.safePlainText(destinationPath, 1024)
    if (id === "") return
    if (dest === "") {
      root.lastError = strings.t("error.emptyPath")
      root.statusKind = "error"
      return
    }
    root.exportBusy = true
    var req = root._baseRequest("export")
    req.id = id
    req.path = dest
    req.overwrite = overwrite === true
    root._enqueueAux(req, 15000)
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
        !Logic.shouldSkipQueuedHistory(item, root._historyRevision, root.historyLimit)
      ) {
        return true
      }
    }
    return false
  }

  function _enqueueAux(req, timeoutMs, historyRevision, reconcileLatest) {
    var queue = root._auxQueue.slice()
    queue.push({
      req: req,
      timeoutMs: timeoutMs || 10000,
      historyRevision: historyRevision || 0,
      reconcileLatest: reconcileLatest === true
    })
    root._auxQueue = queue
    if (!auxProcess.running) root._pumpAux()
  }

  function _pumpAux() {
    if (auxProcess.running || root._auxQueue.length === 0) return
    var queue = root._auxQueue.slice()
    var next = null
    var skippedHistory = false
    while (queue.length > 0) {
      var candidate = queue.shift()
      if (Logic.shouldSkipQueuedHistory(candidate, root._historyRevision, root.historyLimit)) {
        skippedHistory = true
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

    if (action === "history" && !root._hasCurrentHistoryQueued()) root.historyLoading = false
    if (action === "tracks") root.tracksLoading = false
    if (action === "export") root.exportBusy = false
    if (action === "shortcutGet") root.shortcutLoading = false
    if (action === "shortcutSet") root.shortcutSaving = false

    if (root._auxTimedOut) {
      root._auxTimedOut = false
      if (action === "history" && current && current.historyRevision === root._historyRevision) {
        root._pendingManualCopy = false
      }
      if (action === "shortcutGet" || action === "shortcutSet") {
        root.shortcutFeedback = strings.t("error.timeout")
        root.shortcutFeedbackKind = "error"
      } else if (action !== "paste") {
        root.lastError = strings.t("error.timeout")
        root.statusKind = "error"
      }
      var timeoutFollowUp = Logic.shouldRefreshAfterAuxOutcome(action, false, true, root._pendingManualCopy)
      if (timeoutFollowUp.refresh) {
        root._refreshHistoryState(timeoutFollowUp.reconcileLatest)
      }
      Qt.callLater(root._pumpAux)
      return
    }

    var res = Logic.parseJsonResponse(auxProcess.stdoutText)

    if (action === "history") {
      var reconciled = Logic.reconcileHistoryResponse(
        {
          historyRevision: root._historyRevision,
          historyLimit: root.historyLimit,
          latestAvailable: root.latestAvailable,
          latestTitle: root.latestTitle,
          statusKind: root.statusKind,
          pendingManualCopy: root._pendingManualCopy
        },
        current,
        res
      )
      if (reconciled.clearPendingManualCopy) {
        root._pendingManualCopy = false
      }
      if (reconciled.apply) {
        root.historyItems = reconciled.items
        root.latestAvailable = reconciled.latestAvailable
        root.latestTitle = reconciled.latestTitle
        root.statusKind = reconciled.statusKind
        if (reconciled.latestCleared) {
          root.latestCleared()
        }
        if (reconciled.notifyManualCopy) {
          root.lastError = ""
          root._notify(strings.t("notify.manualCopy.title"), strings.t("notify.manualCopy.body"), false)
        }
      }
    } else if (action === "tracks") {
      if (res.ok === true) {
        root.tracks = Logic.sanitizeTracks(res.tracks)
        root.lastError = ""
        if (root.statusKind === "error") root.statusKind = "idle"
      } else {
        root.tracks = []
        root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        root.statusKind = "error"
      }
    } else if (action === "paste") {
      if (res.ok === true && res.url) {
        root.pasteReceived(Logic.sanitizeUrlInput(res.url))
      }
    } else if (action === "copy") {
      if (res.ok === true) {
        root.statusKind = "success"
        root.lastError = ""
        root._notify(strings.t("notify.copied.title"), strings.t("notify.copied.body"), false)
        successResetTimer.restart()
      } else {
        root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        root.statusKind = "error"
      }
    } else if (action === "delete") {
      if (res.ok === true) {
        if (res.latestRemoved === true) {
          root._resetLatestState()
          if (!root._hasCurrentHistoryQueued()) {
            root._pendingManualCopy = false
          }
        }
      } else {
        root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        root.statusKind = "error"
      }
      var deleteFollowUp = Logic.shouldRefreshAfterAuxOutcome(action, res.ok === true, false, root._pendingManualCopy)
      if (deleteFollowUp.refresh) {
        root._refreshHistoryState(deleteFollowUp.reconcileLatest)
      }
    } else if (action === "clear") {
      if (res.ok === true) {
        root.historyItems = []
        root._resetLatestState()
        if (!root._hasCurrentHistoryQueued()) {
          root._pendingManualCopy = false
        }
      } else {
        root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        root.statusKind = "error"
      }
      var clearFollowUp = Logic.shouldRefreshAfterAuxOutcome(action, res.ok === true, false, root._pendingManualCopy)
      if (clearFollowUp.refresh) {
        root._refreshHistoryState(clearFollowUp.reconcileLatest)
      }
    } else if (action === "export") {
      if (res.ok === true) {
        var savedPath = Logic.safePlainText(req ? req.path : "", 240)
        root.statusNotice = strings.t("export.saved").arg(savedPath)
        root.lastError = ""
        if (root.statusKind === "error") root.statusKind = "idle"
        root._notify(strings.t("notify.exported.title"), savedPath, false)
        root.exportCompleted(savedPath)
      } else if (res.error === "exists" && req) {
        root.exportOverwriteNeeded(String(req.id || ""), String(req.path || ""))
      } else {
        root.lastError = Logic.safePlainText(res.error || auxProcess.stderrText || strings.t("error.backendMissing"), 240)
        root.statusKind = "error"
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
      if (!jobProcess.running) return
      root._jobTimedOut = true
      jobProcess.running = false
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
        statusKind: root.statusKind,
        busy: root.busy,
        activeAction: root.activeAction,
        activeUrl: root.activeUrl,
        latestAvailable: root.latestAvailable,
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
