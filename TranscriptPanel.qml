import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "TranscriptLogic.js" as Logic

KeyboardPanel {
  id: root

  property var service: null
  property string iconGlyph: "󰨗"

  signal requestClose()

  readonly property color panelForeground: bar ? bar.foreground : Commons.Color.popups.text
  readonly property color panelDim: Qt.darker(panelForeground, 1.45)
  readonly property color panelAccent: Commons.Color.accent
  readonly property color panelUrgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property string panelFont: bar ? bar.fontFamily : Style.font.family
  readonly property var formatLocale: Qt.locale(Commons.I18n.formatLocale)

  // Shared theme-scaled dimensions derived from native controls and Style tokens
  readonly property int controlGap: Style.spacing.controlGap
  readonly property int sectionGap: Style.spacing.xxl
  readonly property int cardPadding: Style.spacing.xl
  readonly property int compactIconSize: Math.round(Math.max(Style.space(26), Style.font.icon + Style.spacing.md * 2)) | 1
  readonly property int controlHeight: Math.max(
    Style.spacing.controlHeight,
    Math.ceil(urlField.implicitHeight),
    Math.ceil(fetchButton.implicitHeight)
  )

  property string selectedTrackId: ""
  property bool settingsExpanded: false
  property bool exportOpen: false
  property string exportTargetId: ""
  property string exportTargetTitle: ""
  property string exportExpectedId: ""
  property string exportSubmittedPath: ""
  property int exportGeneration: -1

  // ConfirmDialog state ("overwrite" | "clear" | "")
  property string confirmMode: ""
  property string confirmItemId: ""
  property string confirmExpectedId: ""
  property string confirmPath: ""
  property int confirmGeneration: -1

  focusTarget: keyCatcher
  contentWidth: root.fittedContentWidth(Style.space(450))
  contentHeight: root.fittedContentHeight(contentColumn.implicitHeight, Style.space(620))

  readonly property var trackDropdownOptions: {
    var opts = [{ value: "", label: strings.t("tracks.auto") }]
    var list = root.service ? root.service.tracks : []
    for (var i = 0; i < list.length; i++) {
      opts.push({ value: list[i].id, label: list[i].label })
    }
    return opts
  }

  readonly property string heroMetaText: {
    if (!root.service) return strings.t("hero.meta.idle")
    var k = root.service.statusKind
    if (k === "busy") return strings.t("hero.meta.busy")
    if (k === "success") return strings.t("hero.meta.success")
    if (k === "manualCopy") return root.service.stateStale ? strings.t("hero.meta.idle") : strings.t("hero.meta.manualCopy")
    if (k === "canceled") return strings.t("hero.meta.canceled")
    if (k === "error") return strings.t("hero.meta.error")
    return strings.t("hero.meta.idle")
  }

  function _syncSettingsFields() {
    if (!root.service) return
    languagesField.text = root.service.languages
    translationsSwitch.checked = root.service.translations
    limitField.text = String(root.service.historyLimit)
    var currentChord = root.service.shortcutChord || root.service.shortcutActiveChord
    if (currentChord !== "") {
      shortcutField.text = currentChord
    }
  }

  function _revealSettings() {
    Qt.callLater(function() {
      if (!root.open || !root.settingsExpanded) return
      var maxY = Math.max(0, panelFlick.contentHeight - panelFlick.height)
      panelFlick.contentY = Math.min(maxY, Math.max(0, settingsSection.y))
    })
  }

  function _submitShortcut() {
    if (!root.service || root.service.shortcutLoading || root.service.shortcutSaving || root.service.shortcutCustom) return
    root.service.saveShortcut(shortcutField.text)
  }

  function _resetExportState() {
    root.exportOpen = false
    root.exportTargetId = ""
    root.exportTargetTitle = ""
    root.exportExpectedId = ""
    root.exportSubmittedPath = ""
    root.exportGeneration = -1
  }

  function _resetConfirmState() {
    root.confirmMode = ""
    root.confirmItemId = ""
    root.confirmExpectedId = ""
    root.confirmPath = ""
    root.confirmGeneration = -1
  }

  function _openExport(itemId, title) {
    if (!root.service || root.service.stateStale) return
    var expectedId = ""
    if (itemId === "latest") {
      expectedId = Logic.safePlainText(root.service.latestId, 128)
      if (expectedId === "" || expectedId === "latest") return
    }
    root._resetConfirmState()
    root.exportTargetId = itemId
    root.exportTargetTitle = Logic.safePlainText(title, 140)
    root.exportExpectedId = expectedId
    root.exportSubmittedPath = ""
    root.exportGeneration = root.service.resultGeneration
    var homeDir = Quickshell.env("HOME") || ""
    var fileName = Logic.suggestedExportFilename(title)
    exportPathField.text = (homeDir !== "" ? homeDir + "/Downloads/" : "") + fileName
    root.exportOpen = true
    Qt.callLater(function() {
      if (root.exportOpen) {
        exportPathField.forceActiveFocus()
        exportPathField.selectAll()
      }
    })
  }

  function _submitUrl() {
    if (!root.service || root.service.busy) return
    var url = Logic.sanitizeUrlInput(urlField.text)
    if (url === "") {
      root.service.quickCopy()
      return
    }
    var trackId = (root.service.tracksUrl === url) ? root.selectedTrackId : ""
    root.service.fetchUrl(url, trackId)
  }

  function _submitExport() {
    if (!root.service || root.service.exportBusy || root.service.stateStale) return
    if (!root.exportOpen || root.exportGeneration !== root.service.resultGeneration) {
      root._resetExportState()
      return
    }
    var targetPath = Logic.safePlainText(exportPathField.text, 1024)
    var expectedId = root.exportTargetId === "latest" ? root.exportExpectedId : undefined
    if (root.service.exportEntry(root.exportTargetId, targetPath, false, root.exportGeneration, expectedId)) {
      root.exportSubmittedPath = targetPath
    }
  }

  onOpenChanged: {
    if (open) {
      root._syncSettingsFields()
      if (root.service) {
        root.service.refreshHistory()
      }
      Qt.callLater(function() {
        if (root.open) urlField.forceActiveFocus()
      })
    } else {
      root._resetConfirmState()
      root._resetExportState()
      if (trackDropdown.popupOpen) trackDropdown.close()
    }
  }

  Item {
    id: keyCatcher
    anchors.fill: parent
    focus: true

    Commons.Translations {
      id: strings
      directory: Qt.resolvedUrl("i18n")
    }

    Timer {
      id: settingsSavedTimer
      interval: 2000
      repeat: false
    }

    Connections {
      target: root.service

      function onPasteReceived(url) {
        if (!root.open || url === "") return
        urlField.text = url
        urlField.cursorPosition = urlField.text.length
        root.selectedTrackId = ""
      }

      function onExportOverwriteNeeded(itemId, path, generation, expectedId) {
        if (!root.open || !root.service || root.service.stateStale) return
        if (generation !== root.service.resultGeneration) return
        if (
          !root.exportOpen ||
          root.exportTargetId !== itemId ||
          root.exportGeneration !== generation ||
          root.exportSubmittedPath !== path ||
          (itemId === "latest" && root.exportExpectedId !== expectedId)
        ) return
        root.confirmMode = "overwrite"
        root.confirmItemId = itemId
        root.confirmExpectedId = expectedId
        root.confirmPath = path
        root.confirmGeneration = generation
        confirmDialog.selectedIndex = 0
        keyCatcher.forceActiveFocus()
      }

      function onExportCompleted(itemId, path, generation) {
        if (root.exportOpen && root.exportTargetId === itemId && root.exportGeneration === generation) {
          root._resetExportState()
        }
        if (root.confirmMode === "overwrite" && root.confirmItemId === itemId && root.confirmGeneration === generation) {
          root._resetConfirmState()
        }
      }

      function onSettingsSaved() {
        settingsSavedTimer.restart()
      }

      function onLatestCleared() {
        if (root.exportOpen && root.exportTargetId === "latest") {
          root._resetExportState()
        }
        if (root.confirmMode === "overwrite" && root.confirmItemId === "latest") {
          root._resetConfirmState()
        }
      }

      function onStateStaleChanged() {
        if (!root.service || !root.service.stateStale) return
        if (root.exportOpen) {
          root._resetExportState()
        }
        if (root.confirmMode !== "") {
          root._resetConfirmState()
        }
      }

      function onResultGenerationChanged() {
        if (!root.service) return
        if (root.exportOpen && root.exportGeneration !== root.service.resultGeneration) {
          root._resetExportState()
        }
        if (root.confirmMode !== "" && root.confirmGeneration !== root.service.resultGeneration) {
          root._resetConfirmState()
        }
      }

      function onShortcutChordChanged() {
        if (!root.service || shortcutField.activeFocus) return
        var chord = root.service.shortcutChord || root.service.shortcutActiveChord
        if (chord !== "") shortcutField.text = chord
      }

      function onShortcutActiveChordChanged() {
        if (!root.service || shortcutField.activeFocus) return
        if (root.service.shortcutChord === "" && root.service.shortcutActiveChord !== "") {
          shortcutField.text = root.service.shortcutActiveChord
        }
      }
    }

    Keys.onPressed: function(event) {
      if (confirmDialog.opened && confirmDialog.handleKey(event)) {
        event.accepted = true
        return
      }
      if (event.key === Qt.Key_Escape) {
        if (trackDropdown.popupOpen) {
          trackDropdown.close()
        } else if (root.exportOpen) {
          root._resetExportState()
          urlField.forceActiveFocus()
        } else {
          // Esc closes the panel WITHOUT canceling active work.
          root.requestClose()
        }
        event.accepted = true
      }
    }

    Flickable {
      id: panelFlick
      anchors.fill: parent
      contentWidth: width
      contentHeight: contentColumn.implicitHeight
      clip: true
      boundsBehavior: Flickable.StopAtBounds
      flickableDirection: Flickable.VerticalFlick
      interactive: contentHeight > height
      ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

      Column {
        id: contentColumn
        width: panelFlick.width
        spacing: root.sectionGap

        // ---- Header
        PanelHero {
          width: parent.width
          title: strings.t("plugin.title")
          meta: root.heroMetaText
          detail: settingsSavedTimer.running ? strings.t("settings.saved").toUpperCase() : ""
          foreground: root.panelForeground
          fontFamily: root.panelFont

          iconComponent: Component {
            Text {
              textFormat: Text.PlainText
              text: root.iconGlyph
              color: root.panelForeground
              font.family: root.panelFont
              font.pixelSize: Style.font.display
            }
          }

          trailingControl: Component {
            Row {
              spacing: root.controlGap
              leftPadding: LayoutMirroring.enabled ? root.cardPadding : 0
              rightPadding: LayoutMirroring.enabled ? 0 : root.cardPadding

              PanelActionButton {
                id: settingsButton
                property bool hoveredState: false
                size: root.compactIconSize
                iconText: ""
                tooltipText: strings.t("hero.settings")
                foreground: root.panelForeground
                fontFamily: root.panelFont
                outlined: root.settingsExpanded
                bordered: true
                focusable: true
                onHovered: function(isHovered) { hoveredState = isHovered }
                onClicked: {
                  root.settingsExpanded = !root.settingsExpanded
                  if (root.settingsExpanded) {
                    root._syncSettingsFields()
                    if (root.service) root.service.loadShortcut()
                    root._revealSettings()
                  }
                }

                FontMetrics {
                  id: settingsGlyphMetrics
                  font.family: settingsButton.fontFamily
                  font.pixelSize: settingsButton.fontSize
                }

                Text {
                  id: settingsGlyph
                  readonly property rect tightRect: settingsGlyphMetrics.font
                    ? settingsGlyphMetrics.tightBoundingRect(text)
                    : Qt.rect(0, 0, 0, 0)
                  textFormat: Text.PlainText
                  text: "󰒓"
                  color: settingsButton.enabled
                    ? ((settingsButton.hoveredState || settingsButton.hasCursor)
                      ? (settingsButton.outlined ? root.panelAccent : settingsButton.hoverColor)
                      : settingsButton.foreground)
                    : Qt.darker(settingsButton.foreground, 2.0)
                  font.family: settingsButton.fontFamily
                  font.pixelSize: settingsButton.fontSize
                  x: tightRect.width > 0
                    ? (settingsButton.width - tightRect.width) / 2 - tightRect.x
                    : (settingsButton.width - width) / 2
                  y: tightRect.height > 0
                    ? (settingsButton.height - tightRect.height) / 2 - baselineOffset - tightRect.y
                    : (settingsButton.height - height) / 2
                }
              }
            }
          }
        }

        PanelSeparator { foreground: root.panelForeground }

        // ---- Active Job Banner
        BorderSurface {
          width: parent.width
          visible: root.service !== null && root.service.busy
          implicitHeight: activeJobRow.implicitHeight + root.cardPadding * 2
          color: Style.controlFill(false, true, root.panelForeground, root.panelAccent)
          borderSpec: Border.controlSpec("selected", root.panelForeground, root.panelAccent)
          radius: Style.cornerRadius

          RowLayout {
            id: activeJobRow
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: root.cardPadding
            anchors.rightMargin: root.cardPadding
            anchors.verticalCenter: parent.verticalCenter
            spacing: root.controlGap

            Text {
              id: busySpinner
              Layout.alignment: Qt.AlignVCenter
              textFormat: Text.PlainText
              text: "󰑐"
              color: root.panelAccent
              font.family: root.panelFont
              font.pixelSize: Style.font.icon

              RotationAnimation on rotation {
                from: 0
                to: 360
                duration: Style.duration(1200)
                loops: Animation.Infinite
                running: root.open && root.service !== null && root.service.busy && Style.duration(1200) > 0
              }
            }

            Column {
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              spacing: Style.spacing.xxs

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: root.service && root.service.activeAction === "quick"
                  ? strings.t("job.active.quick")
                  : strings.t("job.active.fetch")
                color: root.panelForeground
                font.family: root.panelFont
                font.pixelSize: Style.font.body
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                width: parent.width
                visible: text !== ""
                textFormat: Text.PlainText
                text: root.service ? root.service.activeUrl : ""
                color: root.panelDim
                font.family: root.panelFont
                font.pixelSize: Style.font.caption
                elide: Text.ElideMiddle
              }
            }

            Button {
              Layout.preferredHeight: root.controlHeight
              Layout.minimumHeight: root.controlHeight
              Layout.alignment: Qt.AlignVCenter
              text: strings.t("job.cancel")
              bordered: true
              focusable: true
              foreground: root.panelUrgent
              accent: root.panelUrgent
              fontFamily: root.panelFont
              onClicked: if (root.service) root.service.cancelJob()
            }
          }
        }

        // ---- Manual Copy / Latest Result Banner
        BorderSurface {
          width: parent.width
          visible: root.service !== null
            && !root.service.busy
            && !root.service.stateStale
            && root.service.latestAvailable
            && (root.service.statusKind === "manualCopy" || root.service.historyLimit === 0)
          implicitHeight: latestColumn.implicitHeight + root.cardPadding * 2
          color: Style.normalFillFor(root.panelForeground, root.panelAccent)
          borderSpec: Border.controlSpec(
            root.service && root.service.statusKind === "manualCopy" ? "focus" : "normal",
            root.panelForeground,
            root.panelAccent
          )
          radius: Style.cornerRadius

          Column {
            id: latestColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: root.cardPadding
            anchors.rightMargin: root.cardPadding
            anchors.verticalCenter: parent.verticalCenter
            spacing: root.controlGap

            Column {
              width: parent.width
              spacing: Style.spacing.labelGap

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: root.service && root.service.statusKind === "manualCopy"
                  ? strings.t("banner.manualCopy.title")
                  : strings.t("banner.latest.title")
                color: root.panelForeground
                font.family: root.panelFont
                font.pixelSize: Style.font.body
                font.bold: true
                wrapMode: Text.WordWrap
              }

              Text {
                width: parent.width
                visible: root.service && root.service.latestTitle !== ""
                textFormat: Text.PlainText
                text: root.service ? root.service.latestTitle : ""
                color: root.panelForeground
                font.family: root.panelFont
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
              }

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: root.service && root.service.statusKind === "manualCopy"
                  ? strings.t("banner.manualCopy.body")
                  : strings.t("banner.latest.body")
                color: root.panelDim
                font.family: root.panelFont
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }

            RowLayout {
              width: parent.width
              spacing: root.controlGap

              Button {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.preferredHeight: root.controlHeight
                Layout.minimumHeight: root.controlHeight
                text: strings.t("banner.copyLatest")
                iconText: "󰆏"
                bordered: true
                selected: root.service && root.service.statusKind === "manualCopy"
                focusable: root.service !== null && !root.service.stateStale && root.service.latestId !== ""
                enabled: root.service !== null && !root.service.stateStale && root.service.latestId !== ""
                foreground: root.panelForeground
                accent: root.panelAccent
                fontFamily: root.panelFont
                onClicked: if (root.service && !root.service.stateStale) root.service.copyEntry("latest", root.service.resultGeneration, root.service.latestId)
              }

              Button {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.preferredHeight: root.controlHeight
                Layout.minimumHeight: root.controlHeight
                text: strings.t("banner.exportLatest")
                iconText: "󰠘"
                bordered: true
                focusable: root.service !== null && !root.service.stateStale && root.service.latestId !== ""
                enabled: root.service !== null && !root.service.stateStale && root.service.latestId !== ""
                foreground: root.panelForeground
                accent: root.panelAccent
                fontFamily: root.panelFont
                onClicked: if (root.service && !root.service.stateStale) root._openExport("latest", root.service.latestTitle)
              }

              Button {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.preferredHeight: root.controlHeight
                Layout.minimumHeight: root.controlHeight
                text: strings.t("banner.clearLatest")
                iconText: "󰆴"
                bordered: true
                focusable: root.service !== null && !root.service.stateStale && root.service.latestId !== ""
                enabled: root.service !== null && !root.service.stateStale && root.service.latestId !== ""
                foreground: root.panelUrgent
                accent: root.panelUrgent
                fontFamily: root.panelFont
                onClicked: if (root.service && !root.service.stateStale) root.service.deleteEntry("latest", root.service.resultGeneration, root.service.latestId)
              }
            }
          }
        }

        // ---- Error / Notice Banner
        BorderSurface {
          width: parent.width
          visible: root.service !== null && (root.service.lastError !== "" || root.service.statusNotice !== "")
          implicitHeight: feedbackRow.implicitHeight + root.cardPadding * 2
          color: "transparent"
          borderSpec: Border.flat(
            root.service && root.service.lastError !== "" ? root.panelUrgent : root.panelAccent,
            Style.normalBorderWidth
          )
          radius: Style.cornerRadius

          RowLayout {
            id: feedbackRow
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: root.cardPadding
            anchors.rightMargin: root.cardPadding
            anchors.verticalCenter: parent.verticalCenter
            spacing: root.controlGap

            Text {
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              textFormat: Text.PlainText
              text: root.service
                ? (root.service.lastError !== "" ? root.service.lastError : root.service.statusNotice)
                : ""
              color: root.service && root.service.lastError !== "" ? root.panelUrgent : root.panelForeground
              font.family: root.panelFont
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            PanelActionButton {
              size: root.compactIconSize
              Layout.preferredWidth: root.compactIconSize
              Layout.preferredHeight: root.compactIconSize
              Layout.alignment: Qt.AlignVCenter
              iconText: "✕"
              tooltipText: strings.t("banner.dismiss")
              foreground: root.panelForeground
              fontFamily: root.panelFont
              focusable: true
              onClicked: if (root.service) root.service.clearBanner()
            }
          }
        }

        // ---- URL & Tracks Section
        Column {
          width: parent.width
          spacing: root.controlGap

          PanelSectionHeader {
            text: strings.t("section.url")
            foreground: root.panelForeground
            fontFamily: root.panelFont
          }

          RowLayout {
            width: parent.width
            spacing: root.controlGap

            TextField {
              id: urlField
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              Layout.preferredHeight: root.controlHeight
              Layout.minimumHeight: root.controlHeight
              placeholderText: strings.t("url.placeholder")
              foreground: root.panelForeground
              accent: root.panelAccent
              font.family: root.panelFont
              onTextChanged: {
                if (root.service && root.service.tracksUrl !== text.trim()) {
                  root.selectedTrackId = ""
                }
              }
              onAccepted: root._submitUrl()
              Keys.onPressed: function(event) {
                if ((event.modifiers & Qt.ControlModifier) && event.key === Qt.Key_V) {
                  if (root.service) root.service.requestPaste()
                  event.accepted = true
                }
              }
            }

            PanelActionButton {
              size: root.controlHeight
              Layout.preferredWidth: root.controlHeight
              Layout.preferredHeight: root.controlHeight
              Layout.alignment: Qt.AlignVCenter
              iconText: "󰆒"
              tooltipText: strings.t("url.paste")
              foreground: root.panelForeground
              fontFamily: root.panelFont
              bordered: true
              focusable: true
              onClicked: if (root.service) root.service.requestPaste()
            }

            Button {
              Layout.preferredHeight: root.controlHeight
              Layout.minimumHeight: root.controlHeight
              Layout.alignment: Qt.AlignVCenter
              text: root.service && root.service.tracksLoading
                ? strings.t("url.tracks.loading")
                : strings.t("url.tracks")
              bordered: true
              focusable: true
              enabled: root.service !== null && !root.service.tracksLoading && urlField.text.trim() !== ""
              foreground: root.panelForeground
              accent: root.panelAccent
              fontFamily: root.panelFont
              onClicked: {
                if (root.service) {
                  root.selectedTrackId = ""
                  root.service.loadTracks(urlField.text)
                }
              }
            }
          }

          Dropdown {
            id: trackDropdown
            width: parent.width
            rowHeight: root.controlHeight
            visible: root.service !== null && root.service.tracks.length > 0 && root.service.tracksUrl === urlField.text.trim()
            label: strings.t("tracks.label") + " (" + strings.tn("tracks.found", root.service ? root.service.tracks.length : 0).arg(Commons.I18n.formatNumber(root.service ? root.service.tracks.length : 0)) + ")"
            value: root.selectedTrackId
            options: root.trackDropdownOptions
            foreground: root.panelForeground
            accent: root.panelAccent
            fontFamily: root.panelFont
            onChanged: function(val) { root.selectedTrackId = val }
          }

          RowLayout {
            width: parent.width
            spacing: root.controlGap

            Button {
              id: fetchButton
              Layout.fillWidth: true
              Layout.preferredWidth: 1
              Layout.preferredHeight: root.controlHeight
              Layout.minimumHeight: root.controlHeight
              text: strings.t("url.fetch")
              iconText: "󰆏"
              bordered: true
              selected: true
              focusable: true
              enabled: root.service !== null && !root.service.busy && urlField.text.trim() !== ""
              foreground: root.panelForeground
              accent: root.panelAccent
              fontFamily: root.panelFont
              onClicked: root._submitUrl()
            }

            Button {
              Layout.fillWidth: true
              Layout.preferredWidth: 1
              Layout.preferredHeight: root.controlHeight
              Layout.minimumHeight: root.controlHeight
              text: strings.t("hero.quickCopy")
              iconText: "󰨗"
              bordered: true
              focusable: true
              enabled: root.service !== null && !root.service.busy
              foreground: root.panelForeground
              accent: root.panelAccent
              fontFamily: root.panelFont
              onClicked: if (root.service) root.service.quickCopy()
            }
          }
        }

        // ---- Inline Export Path Prompt
        BorderSurface {
          width: parent.width
          visible: root.exportOpen
          implicitHeight: exportColumn.implicitHeight + root.cardPadding * 2
          color: Style.normalFillFor(root.panelForeground, root.panelAccent)
          borderSpec: Border.controlSpec("focus", root.panelForeground, root.panelAccent)
          radius: Style.cornerRadius

          Column {
            id: exportColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: root.cardPadding
            anchors.rightMargin: root.cardPadding
            anchors.verticalCenter: parent.verticalCenter
            spacing: root.controlGap

            Column {
              width: parent.width
              spacing: Style.spacing.labelGap

              PanelSectionHeader {
                text: strings.t("export.title")
                foreground: root.panelForeground
                fontFamily: root.panelFont
              }

              Text {
                width: parent.width
                visible: root.exportTargetTitle !== ""
                textFormat: Text.PlainText
                text: root.exportTargetTitle
                color: root.panelDim
                font.family: root.panelFont
                font.pixelSize: Style.font.caption
                elide: Text.ElideRight
              }
            }

            TextField {
              id: exportPathField
              width: parent.width
              height: root.controlHeight
              placeholderText: strings.t("export.placeholder")
              foreground: root.panelForeground
              accent: root.panelAccent
              font.family: root.panelFont
              onAccepted: root._submitExport()
            }

            RowLayout {
              width: parent.width
              spacing: root.controlGap

              Button {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.preferredHeight: root.controlHeight
                Layout.minimumHeight: root.controlHeight
                text: strings.t("export.save")
                iconText: "󰠘"
                bordered: true
                selected: true
                focusable: true
                enabled: root.service !== null && !root.service.exportBusy && !root.service.stateStale && exportPathField.text.trim() !== ""
                foreground: root.panelForeground
                accent: root.panelAccent
                fontFamily: root.panelFont
                onClicked: root._submitExport()
              }

              Button {
                Layout.fillWidth: true
                Layout.preferredWidth: 1
                Layout.preferredHeight: root.controlHeight
                Layout.minimumHeight: root.controlHeight
                text: strings.t("export.cancel")
                bordered: true
                focusable: true
                foreground: root.panelForeground
                accent: root.panelAccent
                fontFamily: root.panelFont
                onClicked: root._resetExportState()
              }
            }
          }
        }

        PanelSeparator { foreground: root.panelForeground }

        // ---- History Section
        Column {
          width: parent.width
          spacing: root.controlGap

          RowLayout {
            width: parent.width
            spacing: root.controlGap

            PanelSectionHeader {
              Layout.alignment: Qt.AlignVCenter
              text: strings.t("section.history")
              foreground: root.panelForeground
              fontFamily: root.panelFont
            }

            Text {
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              Layout.alignment: Qt.AlignVCenter
              textFormat: Text.PlainText
              text: root.service !== null && root.service.historyLimit > 0
                ? strings.tn("history.count", root.service.historyItems.length)
                    .arg(Commons.I18n.formatNumber(root.service.historyItems.length))
                : ""
              color: root.panelDim
              font.family: root.panelFont
              font.pixelSize: Style.font.caption
              elide: Text.ElideRight
            }

            Row {
              spacing: root.controlGap
              Layout.rightMargin: root.cardPadding
              Layout.alignment: Qt.AlignVCenter

              PanelActionButton {
                size: root.compactIconSize
                visible: root.service !== null && root.service.historyLimit > 0
                iconText: "󰑐"
                tooltipText: strings.t("history.refresh")
                foreground: root.panelForeground
                fontFamily: root.panelFont
                focusable: true
                enabled: root.service !== null && !root.service.historyLoading
                onClicked: if (root.service) root.service.refreshHistory()
              }

              PanelActionButton {
                size: root.compactIconSize
                visible: root.service !== null
                  && root.service.historyLimit > 0
                  && root.service.historyItems.length > 0
                iconText: "󰆴"
                tooltipText: strings.t("history.clear")
                foreground: root.panelForeground
                hoverColor: root.panelUrgent
                fontFamily: root.panelFont
                focusable: enabled
                enabled: root.service !== null && !root.service.stateStale && !root.service.busy
                onClicked: {
                  if (!root.service || root.service.stateStale || root.service.busy) return
                  root.confirmMode = "clear"
                  root.confirmItemId = ""
                  root.confirmPath = ""
                  root.confirmGeneration = root.service.resultGeneration
                  confirmDialog.selectedIndex = 0
                  keyCatcher.forceActiveFocus()
                }
              }
            }
          }

          Text {
            width: parent.width
            visible: root.service !== null && root.service.historyLimit === 0
            textFormat: Text.PlainText
            text: strings.t("history.disabled")
            color: root.panelDim
            font.family: root.panelFont
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }

          Text {
            width: parent.width
            visible: root.service !== null && root.service.historyLimit > 0 && root.service.historyItems.length === 0
            textFormat: Text.PlainText
            text: strings.t("history.empty")
            color: root.panelDim
            font.family: root.panelFont
            font.pixelSize: Style.font.caption
            wrapMode: Text.WordWrap
          }

          Repeater {
            model: root.service && root.service.historyLimit > 0 ? root.service.historyItems : []

            BorderSurface {
              required property var modelData
              width: contentColumn.width
              implicitHeight: rowLayout.implicitHeight + root.cardPadding * 2
              color: rowHover.containsMouse
                ? Style.hoverFillFor(root.panelForeground, root.panelAccent)
                : "transparent"
              borderSpec: Border.controlSpec(rowHover.containsMouse ? "hover-cursor" : "normal", root.panelForeground, root.panelAccent)
              radius: Style.cornerRadius

              MouseArea {
                id: rowHover
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.NoButton
              }

              RowLayout {
                id: rowLayout
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.leftMargin: root.cardPadding
                anchors.rightMargin: root.cardPadding
                anchors.verticalCenter: parent.verticalCenter
                spacing: root.controlGap

                Column {
                  Layout.fillWidth: true
                  Layout.minimumWidth: 0
                  spacing: Style.spacing.xxs

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    text: modelData.title !== "" ? modelData.title : strings.t("history.untitled")
                    color: root.panelForeground
                    font.family: root.panelFont
                    font.pixelSize: Style.font.body
                    font.bold: true
                    elide: Text.ElideRight
                  }

                  Text {
                    width: parent.width
                    textFormat: Text.PlainText
                    text: {
                      var parts = []
                      if (modelData.channel) parts.push(modelData.channel)
                      if (modelData.language) parts.push(modelData.language)
                      var formattedDate = Logic.formatHistoryDate(modelData.date, root.formatLocale)
                      if (formattedDate !== "") parts.push(formattedDate)
                      return parts.join(" · ")
                    }
                    color: root.panelDim
                    font.family: root.panelFont
                    font.pixelSize: Style.font.caption
                    elide: Text.ElideRight
                  }
                }

                PanelActionButton {
                  readonly property string videoUrl: Logic.youtubeWatchUrl(modelData.video_id)
                  size: root.compactIconSize
                  Layout.preferredWidth: root.compactIconSize
                  Layout.preferredHeight: root.compactIconSize
                  Layout.alignment: Qt.AlignVCenter
                  iconText: "󰐊"
                  tooltipText: strings.t("history.openVideo")
                  foreground: root.panelForeground
                  fontFamily: root.panelFont
                  focusable: videoUrl !== ""
                  enabled: videoUrl !== ""
                  onClicked: if (videoUrl !== "" && Qt.openUrlExternally(videoUrl)) root.requestClose()
                }

                PanelActionButton {
                  size: root.compactIconSize
                  Layout.preferredWidth: root.compactIconSize
                  Layout.preferredHeight: root.compactIconSize
                  Layout.alignment: Qt.AlignVCenter
                  iconText: "󰆏"
                  tooltipText: strings.t("history.copy")
                  foreground: root.panelForeground
                  fontFamily: root.panelFont
                  focusable: root.service !== null && !root.service.stateStale
                  enabled: root.service !== null && !root.service.stateStale
                  onClicked: if (root.service && !root.service.stateStale) root.service.copyEntry(modelData.id, root.service.resultGeneration)
                }

                PanelActionButton {
                  size: root.compactIconSize
                  Layout.preferredWidth: root.compactIconSize
                  Layout.preferredHeight: root.compactIconSize
                  Layout.alignment: Qt.AlignVCenter
                  iconText: "󰠘"
                  tooltipText: strings.t("history.export")
                  foreground: root.panelForeground
                  fontFamily: root.panelFont
                  focusable: root.service !== null && !root.service.stateStale
                  enabled: root.service !== null && !root.service.stateStale
                  onClicked: if (root.service && !root.service.stateStale) root._openExport(modelData.id, modelData.title)
                }

                PanelActionButton {
                  size: root.compactIconSize
                  Layout.preferredWidth: root.compactIconSize
                  Layout.preferredHeight: root.compactIconSize
                  Layout.alignment: Qt.AlignVCenter
                  iconText: "󰆴"
                  tooltipText: strings.t("history.delete")
                  foreground: root.panelForeground
                  hoverColor: root.panelUrgent
                  fontFamily: root.panelFont
                  focusable: root.service !== null && !root.service.stateStale
                  enabled: root.service !== null && !root.service.stateStale
                  onClicked: if (root.service && !root.service.stateStale) root.service.deleteEntry(modelData.id, root.service.resultGeneration)
                }
              }
            }
          }
        }

        // ---- Collapsible Settings Section
        PanelSeparator {
          visible: root.settingsExpanded
          foreground: root.panelForeground
        }

        Column {
          id: settingsSection
          width: parent.width
          visible: root.settingsExpanded
          spacing: root.controlGap

          PanelSectionHeader {
            text: strings.t("section.settings")
            foreground: root.panelForeground
            fontFamily: root.panelFont
          }

          Column {
            width: parent.width
            spacing: Style.spacing.labelGap

            RowLayout {
              width: parent.width
              spacing: root.controlGap

              Text {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                textFormat: Text.PlainText
                text: strings.t("settings.shortcut")
                color: root.panelForeground
                font.family: root.panelFont
                font.pixelSize: Style.font.caption
                font.bold: true
                elide: Text.ElideRight
              }

              Text {
                Layout.alignment: Qt.AlignVCenter
                textFormat: Text.PlainText
                text: {
                  if (!root.service) return ""
                  if (root.service.shortcutLoading) return strings.t("settings.shortcut.loading")
                  var activeChord = root.service.shortcutActiveChord || root.service.shortcutChord
                  return activeChord !== ""
                    ? strings.t("settings.shortcut.current").arg(activeChord)
                    : strings.t("settings.shortcut.notSet")
                }
                color: root.panelDim
                font.family: root.panelFont
                font.pixelSize: Style.font.caption
              }
            }

            RowLayout {
              width: parent.width
              spacing: root.controlGap

              TextField {
                id: shortcutField
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredHeight: root.controlHeight
                Layout.minimumHeight: root.controlHeight
                placeholderText: "SUPER + SHIFT + Y"
                enabled: root.service !== null && !root.service.shortcutSaving && !root.service.shortcutCustom
                foreground: root.panelForeground
                accent: root.panelAccent
                font.family: root.panelFont
                onAccepted: root._submitShortcut()
                onTextChanged: {
                  if (root.service && root.service.shortcutFeedback !== "" && shortcutField.activeFocus) {
                    root.service.clearShortcutFeedback()
                  }
                }
              }

              Button {
                Layout.preferredHeight: root.controlHeight
                Layout.minimumHeight: root.controlHeight
                Layout.alignment: Qt.AlignVCenter
                text: root.service && root.service.shortcutSaving
                  ? strings.t("settings.shortcut.applying")
                  : strings.t("settings.shortcut.apply")
                bordered: true
                focusable: true
                enabled: root.service !== null
                  && !root.service.shortcutSaving
                  && !root.service.shortcutLoading
                  && !root.service.shortcutCustom
                  && shortcutField.text.trim() !== ""
                foreground: root.panelForeground
                accent: root.panelAccent
                fontFamily: root.panelFont
                onClicked: root._submitShortcut()
              }
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: strings.t("settings.shortcut.hint")
              color: root.panelDim
              font.family: root.panelFont
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }

            Text {
              width: parent.width
              visible: root.service !== null && root.service.shortcutFeedback !== ""
              textFormat: Text.PlainText
              text: root.service ? root.service.shortcutFeedback : ""
              color: {
                if (!root.service) return root.panelDim
                if (root.service.shortcutFeedbackKind === "error") return root.panelUrgent
                if (root.service.shortcutFeedbackKind === "success") return root.panelAccent
                return root.panelForeground
              }
              font.family: root.panelFont
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          Column {
            width: parent.width
            spacing: Style.spacing.labelGap

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: strings.t("settings.languages")
              color: root.panelForeground
              font.family: root.panelFont
              font.pixelSize: Style.font.caption
              font.bold: true
              elide: Text.ElideRight
            }

            TextField {
              id: languagesField
              width: parent.width
              height: root.controlHeight
              foreground: root.panelForeground
              accent: root.panelAccent
              font.family: root.panelFont
            }

            Text {
              width: parent.width
              textFormat: Text.PlainText
              text: strings.t("settings.languages.hint")
              color: root.panelDim
              font.family: root.panelFont
              font.pixelSize: Style.font.caption
              wrapMode: Text.WordWrap
            }
          }

          RowLayout {
            width: parent.width
            spacing: root.controlGap

            Column {
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              spacing: Style.spacing.xxs

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: strings.t("settings.translations")
                color: root.panelForeground
                font.family: root.panelFont
                font.pixelSize: Style.font.body
                elide: Text.ElideRight
              }

              Text {
                width: parent.width
                textFormat: Text.PlainText
                text: strings.t("settings.translations.hint")
                color: root.panelDim
                font.family: root.panelFont
                font.pixelSize: Style.font.caption
                wrapMode: Text.WordWrap
              }
            }

            ToggleSwitch {
              id: translationsSwitch
              Layout.alignment: Qt.AlignVCenter
              foreground: root.panelForeground
              accent: root.panelAccent
              onToggled: checked = !checked
            }
          }

          RowLayout {
            width: parent.width
            spacing: root.controlGap

            Text {
              Layout.fillWidth: true
              Layout.minimumWidth: 0
              Layout.alignment: Qt.AlignVCenter
              textFormat: Text.PlainText
              text: strings.t("settings.limit")
              color: root.panelForeground
              font.family: root.panelFont
              font.pixelSize: Style.font.body
              elide: Text.ElideRight
            }

            TextField {
              id: limitField
              Layout.preferredWidth: Style.space(76)
              Layout.preferredHeight: root.controlHeight
              Layout.minimumHeight: root.controlHeight
              foreground: root.panelForeground
              accent: root.panelAccent
              font.family: root.panelFont
              validator: IntValidator { bottom: 0; top: 200 }
            }
          }

          Button {
            width: parent.width
            height: root.controlHeight
            text: strings.t("settings.save")
            iconText: "󰄬"
            bordered: true
            selected: true
            focusable: true
            foreground: root.panelForeground
            accent: root.panelAccent
            fontFamily: root.panelFont
            onClicked: {
              if (!root.service) return
              root.service.saveSettings(
                languagesField.text,
                translationsSwitch.checked,
                Logic.clampLimit(limitField.text)
              )
            }
          }
        }
      }
    }

    ConfirmDialog {
      id: confirmDialog
      anchors.fill: parent
      opened: root.confirmMode !== ""
      message: root.confirmMode === "overwrite"
        ? strings.t("confirm.overwrite").arg(Logic.safePlainText(root.confirmPath, 220))
        : strings.t("confirm.clearHistory")
      cancelText: strings.t("confirm.cancelButton")
      confirmText: root.confirmMode === "overwrite"
        ? strings.t("confirm.overwriteButton")
        : strings.t("confirm.clearButton")
      background: Commons.Color.popups.background
      foreground: root.panelForeground
      selectedText: root.panelUrgent
      fontFamily: root.panelFont
      onCanceled: root._resetConfirmState()
      onConfirmed: {
        var mode = root.confirmMode
        var itemId = root.confirmItemId
        var expectedId = root.confirmExpectedId
        var path = root.confirmPath
        var gen = root.confirmGeneration
        root._resetConfirmState()
        if (!root.service || root.service.stateStale || gen !== root.service.resultGeneration) return
        if (mode === "overwrite") {
          root.service.exportEntry(itemId, path, true, gen, itemId === "latest" ? expectedId : undefined)
        } else if (mode === "clear") {
          root.service.clearHistory(gen)
        }
      }
    }
  }
}
