pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import "DexcomModel.js" as DexcomModel

Singleton {
  id: root

  property var settings: ({})
  property int attachedWidgets: 0
  property int mgdl: -1
  property string trend: "None"
  property string arrow: ""
  // -1 means Dexcom did not send a usable timestamp. Never store "now" here.
  property int epochSec: -1
  property int clockSec: 0
  property string stampedAt: ""
  property var history: []
  property int chartHours: 4
  property bool checking: false
  property bool paused: false
  property string lastError: ""
  property string outputBuffer: ""
  property string errorBuffer: ""
  property bool canceling: false
  property bool timedOut: false
  property int fetchWatchdogMs: 240000
  // Bumped when the Dexcom account/source changes. A fetch records the
  // generation it started in and its result is applied only if that is still
  // current, including a late success, error, or partial buffer.
  property int sourceGeneration: 1
  property int fetchGeneration: 0
  property bool restartAfterExit: false
  property bool sourceReady: false
  property string trackedPath: ""
  property string sourceFingerprint: ""

  readonly property string pluginDir: Qt.resolvedUrl(".").toString().replace(/^file:\/\//, "").replace(/\/$/, "")
  readonly property string fetchScript: pluginDir + "/dexcom_fetch.py"
  readonly property string credentialsPath: effectiveCredentialsPath()
  readonly property string glucoseUnit: DexcomModel.normalizeUnit(setting("glucoseUnit", "mg/dL"))
  readonly property int intervalSec: boundedInt("refreshIntervalSec", 60, 30, 600)
  readonly property int lowMgdl: boundedInt("lowMgdl", 70, 40, 120)
  readonly property int highMgdl: Math.max(lowMgdl + 1, boundedInt("highMgdl", 180, 120, 300))
  readonly property int urgentLowMgdl: Math.min(lowMgdl, boundedInt("urgentLowMgdl", 54, 40, 80))
  readonly property int urgentHighMgdl: Math.max(highMgdl, boundedInt("urgentHighMgdl", 250, 180, 400))
  readonly property string healthLevel: DexcomModel.healthLevel(mgdl, urgentLowMgdl, lowMgdl, highMgdl, urgentHighMgdl)
  // Age follows the real stamp and the clock, so a reading can become stale
  // between polls. Live uses the glucose band; stale and unknown use gray so
  // an old value is not shown as a current in-range, high, or low result.
  // Chart points keep their own range colors.
  readonly property int ageSec: DexcomModel.ageSeconds(epochSec, clockSec)
  readonly property string readingState: DexcomModel.readingState(epochSec, clockSec)
  readonly property string displayLevel: DexcomModel.displayLevel(healthLevel, readingState)
  readonly property color healthColor: DexcomModel.healthColor(displayLevel)
  readonly property color badgeTextColor: DexcomModel.badgeTextColor(displayLevel)
  readonly property string glucoseText: DexcomModel.formatGlucose(mgdl, glucoseUnit)
  readonly property string badgeText: DexcomModel.readingBadgeText(mgdl, glucoseUnit, arrow, readingState)
  readonly property string ageText: DexcomModel.formatAge(ageSec)
  readonly property var chartPoints: DexcomModel.historyForHours(history, chartHours, clockSec)
  readonly property var chartStats: DexcomModel.historyStats(chartPoints)

  onCredentialsPathChanged: root.handleCredentialsPathChange()

  onAttachedWidgetsChanged: {
    if (attachedWidgets === 0) stopFetch()
  }

  function attachWidget() {
    attachedWidgets++
  }

  function detachWidget() {
    attachedWidgets--
  }

  function setting(name, fallback) {
    var value = settings ? settings[name] : undefined
    return value === undefined || value === null ? fallback : value
  }

  function boundedInt(name, fallback, minimumValue, maximumValue) {
    var number = parseInt(String(setting(name, fallback)), 10)
    if (!isFinite(number)) number = fallback
    return Math.max(minimumValue, Math.min(maximumValue, number))
  }

  function effectiveCredentialsPath() {
    var configured = String(setting("credentialsPath", "")).trim()
    if (configured !== "") return configured
    return Quickshell.env("HOME") + "/.config/omarchy/dexcom-share.json"
  }

  function touchClock() {
    clockSec = Math.floor(Date.now() / 1000)
  }

  function clearDisplayedReading() {
    mgdl = -1
    trend = "None"
    arrow = ""
    epochSec = -1
    stampedAt = ""
    history = []
    lastError = ""
  }

  function handleCredentialsPathChange() {
    var path = credentialsPath
    if (path === trackedPath) return
    var firstPath = trackedPath === ""
    trackedPath = path
    if (firstPath) return
    // Drop the previous account immediately. The file load that follows
    // adopts the new fingerprint without clearing a second time.
    sourceReady = false
    sourceFingerprint = ""
    sourceGeneration++
    clearDisplayedReading()
    abandonForRestart()
  }

  function noteCredentialsBody(path, fingerprint) {
    if (path !== credentialsPath) return
    if (sourceReady && trackedPath === path && sourceFingerprint === fingerprint) return
    var firstBody = !sourceReady
    if (trackedPath === "") trackedPath = path
    sourceFingerprint = fingerprint
    sourceReady = true
    if (firstBody) return
    sourceGeneration++
    clearDisplayedReading()
    abandonForRestart()
  }

  function abandonForRestart() {
    restartAfterExit = attachedWidgets > 0 && !paused
    if (fetchProcess.running) {
      if (!canceling) {
        canceling = true
        fetchWatchdog.stop()
        fetchProcess.running = false
      }
      return
    }
    if (checking) return
    restartAfterExit = false
    if (attachedWidgets > 0 && !paused) refresh()
  }

  function settleStaleFetch() {
    var shouldRestart = restartAfterExit && attachedWidgets > 0 && !paused
    restartAfterExit = false
    checking = false
    if (shouldRestart) Qt.callLater(root.refresh)
  }

  Component.onCompleted: touchClock()

  function setChartHours(hours) {
    var value = parseInt(String(hours), 10)
    if (!isFinite(value)) return
    if ([1, 4, 12, 24].indexOf(value) < 0) return
    chartHours = value
  }

  function refresh() {
    if (checking || paused || attachedWidgets === 0 || fetchProcess.running) return
    checking = true
    lastError = ""
    outputBuffer = ""
    errorBuffer = ""
    canceling = false
    restartAfterExit = false
    fetchGeneration = sourceGeneration
    fetchProcess.command = [
      "python3", fetchScript,
      "--credentials", credentialsPath,
      "--minutes", "1440",
      "--max-count", "288"
    ]
    timedOut = false
    fetchWatchdog.restart()
    fetchProcess.running = true
  }

  function togglePause() {
    setPaused(!paused)
  }

  function stopFetch() {
    if (fetchProcess.running) {
      canceling = true
      fetchProcess.running = false
    } else {
      fetchWatchdog.stop()
      checking = false
    }
  }

  function setPaused(value) {
    var next = value === true
    if (paused === next) return
    paused = next
    if (paused) {
      stopFetch()
    } else {
      refresh()
    }
  }

  function status() {
    return DexcomModel.readingStatus(
      mgdl, glucoseText, arrow, ageSec, ageText, readingState,
      history && history.length ? history.length : 0,
      paused, checking, lastError
    )
  }

  Process {
    id: fetchProcess
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.outputBuffer = String(text || "")
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.errorBuffer = String(text || "").trim().slice(0, 500)
    }
    onExited: function(exitCode) {
      fetchWatchdog.stop()
      var generation = root.fetchGeneration
      var timedOut = root.timedOut
      root.timedOut = false
      var canceled = root.canceling
      root.canceling = false
      // A result from an older account, or a fetch we canceled, must not
      // replace the cleared state or a newer account's reading. That includes
      // errors and anything still sitting in the output buffers.
      if (canceled || generation !== root.sourceGeneration) {
        root.settleStaleFetch()
        return
      }
      root.checking = false
      if (root.paused) return
      var result = timedOut
        ? {ok: false, error: "fetch timed out"}
        : DexcomModel.parseFetchPayload(root.outputBuffer)
      root.touchClock()
      if (result.ok) {
        // History stays, including when the newest stamp is old. readingState
        // turns that into a stale badge. A missing stamp stays epochSec -1
        // and the badge shows unavailable; it is not given the current time.
        root.mgdl = result.mgdl
        root.trend = result.trend
        root.arrow = result.arrow
        root.epochSec = result.epochSec
        root.stampedAt = result.stampedAt
        root.history = result.history || []
        root.lastError = ""
      } else {
        // A failed fetch for the current source still clears history.
        root.clearDisplayedReading()
        root.lastError = result.error || (root.errorBuffer !== "" ? root.errorBuffer : ("exit " + exitCode))
      }
    }
    // Quickshell drops a process that fails to start without emitting exited,
    // so runningChanged is the only settle signal for that path.
    onRunningChanged: {
      if (running || !root.checking) return
      fetchWatchdog.stop()
      var generation = root.fetchGeneration
      var canceled = root.canceling
      root.canceling = false
      root.checking = false
      if (canceled || generation !== root.sourceGeneration) {
        root.settleStaleFetch()
        return
      }
      // A failed launch produced no new reading; do not keep presenting the
      // previous value and its now-frozen age as current in the bar/panel.
      root.clearDisplayedReading()
      if (root.lastError === "")
        root.lastError = root.errorBuffer !== "" ? root.errorBuffer : "fetch process failed to start"
    }
  }

  Timer {
    id: fetchWatchdog
    interval: root.fetchWatchdogMs
    repeat: false
    onTriggered: {
      if (!root.checking || root.canceling || !fetchProcess.running) return
      root.timedOut = true
      fetchProcess.running = false
    }
  }

  Timer {
    interval: root.intervalSec * 1000
    repeat: true
    running: root.attachedWidgets > 0 && !root.paused
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  // Refresh can be as slow as 10 minutes, so a reading can cross the
  // 15-minute stale threshold without another Share poll. Pause stops
  // fetches only; the clock keeps moving.
  Timer {
    interval: 15000
    repeat: true
    running: root.attachedWidgets > 0
    triggeredOnStart: true
    onTriggered: root.touchClock()
  }

  FileView {
    id: credentialsFile
    path: root.credentialsPath
    watchChanges: true
    printErrors: false
    onLoaded: root.noteCredentialsBody(credentialsFile.path, DexcomModel.sourceFingerprint(credentialsFile.text()))
    onLoadFailed: function(error) {
      root.noteCredentialsBody(credentialsFile.path, "missing")
    }
    onFileChanged: reload()
  }

  IpcHandler {
    target: "failsafe.dexcom"
    function refresh(): void { root.refresh() }
    function pause(): void { root.setPaused(true) }
    function resume(): void { root.setPaused(false) }
    function status(): string { return root.status() }
  }
}
