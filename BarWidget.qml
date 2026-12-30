import QtQuick
import Quickshell
import Quickshell.Hyprland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "TranscriptLogic.js" as Logic

BarWidget {
  id: root
  moduleName: "io.github.minisiowo.transcript"

  property bool popupOpen: false
  // Optional overrides for `omarchy agent look plugin --set previewStatus=...`
  property string previewStatus: ""
  property string previewError: ""

  readonly property var service: bar && bar.shell
    ? bar.shell.serviceFor(root.moduleName)
    : null
  readonly property string configuredIcon: String(setting("icon", "󰨗"))
  readonly property string configuredLanguages: String(setting("languages", Logic.DEFAULT_LANGUAGES))
  readonly property bool configuredTranslations: setting("translations", false) === true
  readonly property int configuredHistoryLimit: Logic.clampLimit(setting("historyLimit", Logic.DEFAULT_LIMIT))

  readonly property string effectiveStatus: root.previewStatus !== ""
    ? root.previewStatus
    : (root.service
      ? ((root.service.statusKind === "manualCopy" && root.service.stateStale) ? "idle" : root.service.statusKind)
      : "idle")
  readonly property string effectiveError: root.previewError !== ""
    ? root.previewError
    : (root.service ? root.service.lastError : "")

  readonly property bool isBusy: effectiveStatus === "busy"
  readonly property bool needsAttention: effectiveStatus === "error" || effectiveStatus === "manualCopy"
  readonly property bool opened: popupOpen

  readonly property string screenName: {
    var window = button.QsWindow.window
    return window && window.screen ? String(window.screen.name) : ""
  }
  readonly property bool onFocusedMonitor: Hyprland.focusedMonitor === null
    || root.screenName === ""
    || root.screenName === String(Hyprland.focusedMonitor.name)

  function open() { popupOpen = true }
  function close() { popupOpen = false }
  function togglePanel() { popupOpen = !popupOpen }
  function closeForPopoutSwitch() { close() }

  function syncSettings() {
    if (!root.service) return
    root.service.syncWidgetSettings(
      root.configuredLanguages,
      root.configuredTranslations,
      root.configuredHistoryLimit
    )
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  onServiceChanged: syncSettings()
  onSettingsChanged: syncSettings()

  Commons.Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  Connections {
    target: root.service

    function onPanelRequested(action) {
      if (!root.onFocusedMonitor) return
      if (action === "open") root.open()
      else if (action === "close") root.close()
      else root.togglePanel()
    }
  }

  BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    active: root.needsAttention
    text: {
      if (root.effectiveStatus === "busy") return "󰑐"
      if (root.effectiveStatus === "success") return "󰄬"
      if (root.effectiveStatus === "error") return "󰅚"
      return root.configuredIcon
    }
    tooltipText: {
      if (root.effectiveStatus === "busy") return strings.t("bar.tooltip.busy")
      if (root.effectiveStatus === "success") return strings.t("bar.tooltip.success")
      if (root.effectiveStatus === "manualCopy") return strings.t("bar.tooltip.manualCopy")
      if (root.effectiveStatus === "error") {
        return strings.t("bar.tooltip.error").arg(Logic.safeSinkText(root.effectiveError || strings.t("hero.meta.error"), 120))
      }
      return strings.t("bar.tooltip.idle")
    }

    RotationAnimation on textRotation {
      from: 0
      to: 360
      duration: Style.duration(1200)
      loops: Animation.Infinite
      running: root.isBusy && Style.duration(1200) > 0
      onRunningChanged: if (!running) button.textRotation = 0
    }

    onPressed: function(mouseButton) {
      if (mouseButton === Qt.LeftButton) {
        root.togglePanel()
        return
      }
      if (mouseButton === Qt.RightButton) {
        if (root.isBusy || root.effectiveStatus === "manualCopy") {
          root.open()
        } else if (root.service) {
          root.service.quickCopy()
        } else {
          root.togglePanel()
        }
      }
    }
  }

  TranscriptPanel {
    id: panel
    anchorItem: button
    bar: root.bar
    owner: root
    open: root.popupOpen
    service: root.service
    iconGlyph: root.configuredIcon
    onRequestClose: root.close()
  }
}
