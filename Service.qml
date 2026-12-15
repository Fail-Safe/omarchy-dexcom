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
  property bool outputTruncated: false
  property bool errorTruncated: false
  property bool canceling: false
  property bool timedOut: false
  property int fetchWatchdogMs: 240000
  property int fetchSerial: 0
  property int fetchOutputSerial: 0
  // Bumped when the source tag changes. A fetch result is applied only when
  // its generation is still current and its sourceTag matches.
  property int sourceGeneration: 1
  property int fetchGeneration: 0
  property string sourceTag: ""
  property string fetchSourceTag: ""
  property int sourceEpoch: 1
  property int probeEpoch: 0
  property bool probeDrop: false
  property bool probeRestartAfterDrop: false
  property bool awaitingCredentials: false
  property int probeAttempts: 0
  property int probeFailureStreak: 0
  property double probeNotBefore: 0
  property int probeRetryEpoch: 0
  property string probeError: ""
  property bool probeStarted: false
  property string authBlockedTag: ""
  property int failureStreak: 0
  property bool restartAfterExit: false
  property string trackedPath: ""
  property double retryNotBefore: 0
  property int probeSerial: 0
  property int activeProbe: 0
  property bool probeRestart: false
  property bool probeCancel: false
  property bool probeTimedOut: false
  property int probeWatchdogMs: 20000
  property string probeBuffer: ""
  property string fetchStdin: ""
  property string probeStdin: ""

  readonly property string pluginDir: Qt.resolvedUrl(".").toString().replace(/^file:\/\//, "").replace(/\/$/, "")
  readonly property string fetchScript: pluginDir + "/dexcom_fetch.py"
  readonly property string credentialsPath: effectiveCredentialsPath()
  readonly property string watchPath: credentialsPath.indexOf("~/") === 0
    ? Quickshell.env("HOME") + credentialsPath.slice(1) : credentialsPath
  readonly property string glucoseUnit: DexcomModel.normalizeUnit(setting("glucoseUnit", "mg/dL"))
  readonly property int intervalSec: boundedInt("refreshIntervalSec", 60, 30, 600)
  readonly property int lowMgdl: boundedInt("lowMgdl", 70, 40, 120)
  readonly property int highMgdl: Math.max(lowMgdl + 1, boundedInt("highMgdl", 180, 120, 300))
  readonly property int urgentLowMgdl: Math.min(lowMgdl, boundedInt("urgentLowMgdl", 54, 40, 80))
  readonly property int urgentHighMgdl: Math.max(highMgdl, boundedInt("urgentHighMgdl", 250, 180, 400))
  readonly property string healthLevel: DexcomModel.healthLevel(mgdl, urgentLowMgdl, lowMgdl, highMgdl, urgentHighMgdl)
  readonly property int ageSec: DexcomModel.ageSeconds(epochSec, clockSec)
  readonly property string readingState: DexcomModel.readingState(epochSec, clockSec)
  readonly property string displayLevel: DexcomModel.displayLevel(healthLevel, readingState, lastError, checking)
  readonly property color healthColor: DexcomModel.healthColor(displayLevel)
  readonly property color badgeTextColor: DexcomModel.badgeTextColor(displayLevel)
  readonly property string glucoseText: DexcomModel.formatGlucose(mgdl, glucoseUnit)
  readonly property string badgeText: DexcomModel.readingBadgeText(mgdl, glucoseUnit, arrow, readingState)
  readonly property string ageText: DexcomModel.formatAge(ageSec)
  readonly property var chartPoints: DexcomModel.historyForHours(history, chartHours, clockSec)
  readonly property var chartStats: DexcomModel.historyStats(chartPoints)

  onCredentialsPathChanged: root.handleCredentialsPathChange()

  onAttachedWidgetsChanged: {
    if (attachedWidgets === 0) {
      stopFetch()
      stopProbe()
    } else {
      if (fetchProcess.running || checking) restartAfterExit = true
      requestSourceTag()
    }
  }

  // Last state seen by the 15s clock. A fetch that arrives already stale updates
  // the epoch, not this, so it does not start another fetch.
  property string clockReadingState: ""
  property int staleRefreshEpoch: -1
  onEpochSecChanged: clockReadingState = readingState
  onClockSecChanged: root.noteStaleFromClock()

  function attachWidget() {
    attachedWidgets = Math.max(0, attachedWidgets + 1)
  }

  function detachWidget() {
    attachedWidgets = Math.max(0, attachedWidgets - 1)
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

  // The clock, not a fetch result, moves a live reading to stale. One refresh
  // per epoch, and auth lockout plus backoff still apply.
  function noteStaleFromClock() {
    var next = readingState
    var previous = clockReadingState
    clockReadingState = next
    if (previous !== "live" || next !== "stale") return
    if (epochSec < 0 || epochSec === staleRefreshEpoch) return
    staleRefreshEpoch = epochSec
    refreshFromTimer()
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
    var hadSource = trackedPath !== ""
    trackedPath = path
    if (hadSource) invalidateSource()
    else requestSourceTag()
  }

  // Path changes drop the previous account before any probe returns. An
  // in-flight fetch or probe is orphaned: its exit cannot apply.
  function bumpSourceGeneration() {
    var next = Math.max(sourceGeneration, sourceEpoch) + 1
    sourceGeneration = next
    sourceEpoch = next
  }

  function invalidateSource() {
    bumpSourceGeneration()
    sourceTag = ""
    fetchSourceTag = ""
    authBlockedTag = ""
    failureStreak = 0
    retryNotBefore = 0
    probeFailureStreak = 0
    probeNotBefore = 0
    probeRetry.stop()
    staleRefreshEpoch = -1
    awaitingCredentials = true
    clearDisplayedReading()
    outputBuffer = ""
    errorBuffer = ""
    restartAfterExit = false
    checking = false
    canceling = true
    fetchSerial++
    fetchWatchdog.stop()
    if (fetchProcess.running) fetchProcess.running = false
    probeRestart = false
    probeBuffer = ""
    probeWatchdog.stop()
    if (sourceTagProcess.running) {
      probeDrop = true
      probeRestartAfterDrop = true
      sourceTagProcess.running = false
    } else {
      probeDrop = false
      requestSourceTag()
    }
  }

  function acceptProbe(raw, epoch) {
    if (epoch !== sourceEpoch) return false
    return applyProbe(raw)
  }

  // Returns true when an existing account was replaced. The first tag only
  // records the source; it does not clear, because nothing from another
  // account is on screen yet.
  function adoptSourceTag(tag) {
    if (!tag || tag === sourceTag) return false
    var hadSource = sourceTag !== ""
    sourceTag = tag
    retryNotBefore = 0
    authBlockedTag = ""
    failureStreak = 0
    probeFailureStreak = 0
    probeNotBefore = 0
    probeRetry.stop()
    awaitingCredentials = false
    if (!hadSource) return true
    bumpSourceGeneration()
    clearDisplayedReading()
    return true
  }

  function restartGlucoseFetch() {
    if (attachedWidgets === 0 || paused) {
      restartAfterExit = false
      return
    }
    if (fetchProcess.running) {
      restartAfterExit = true
      if (!canceling) {
        canceling = true
        fetchWatchdog.stop()
        fetchProcess.running = false
      }
      return
    }
    if (checking) {
      restartAfterExit = true
      return
    }
    restartAfterExit = false
    refreshFromTimer()
  }

  function settleStaleFetch() {
    var shouldRestart = restartAfterExit && attachedWidgets > 0 && !paused
    restartAfterExit = false
    checking = false
    if (shouldRestart) Qt.callLater(root.refreshFromTimer)
  }

  function noteRetry(seconds) {
    var sec = parseInt(seconds, 10)
    if (!isFinite(sec) || sec <= 0) return
    var until = Date.now() + sec * 1000
    if (until > retryNotBefore) retryNotBefore = until
  }

  function noteFailureBackoff() {
    var delay = DexcomModel.retryDelaySec(failureStreak)
    failureStreak++
    var until = Date.now() + delay * 1000
    if (until > retryNotBefore) retryNotBefore = until
  }

  function refreshFromTimer() {
    if (authBlockedTag !== "" && sourceTag === authBlockedTag) return
    if (Date.now() < retryNotBefore) return
    if (sourceTag === "") {
      if (Date.now() < probeNotBefore || sourceTagProcess.running) return
      requestSourceTag()
      return
    }
    refresh()
  }

  property bool probeFailureNoted: false

  function noteProbeFailure(message) {
    if (probeFailureNoted || probeEpoch !== sourceEpoch) return
    probeFailureNoted = true
    awaitingCredentials = false
    lastError = message
    var delay = DexcomModel.retryDelaySec(probeFailureStreak)
    probeFailureStreak++
    probeRetryEpoch = sourceEpoch
    probeNotBefore = Date.now() + delay * 1000
    probeRetry.interval = delay * 1000
    probeRetry.restart()
  }

  function probeFailureMessage(exitCode, timedOut) {
    if (timedOut) return "Couldn't check the credentials file (timed out)"
    var err = String(probeError || "")
    if (exitCode === 127 || err.indexOf("python3") >= 0 || err.indexOf("No such file") >= 0 || err.indexOf("not found") >= 0)
      return "python3 not found"
    return "Couldn't check the credentials file"
  }

  function requestSourceTag() {
    if (attachedWidgets === 0) return
    if (sourceTagProcess.running) {
      probeRestart = true
      probeCancel = false
      sourceTagProcess.running = false
      return
    }
    probeCancel = false
    probeRestart = false
    probeDrop = false
    activeProbe = ++probeSerial
    probeEpoch = sourceEpoch
    probeBuffer = ""
    var line = credentialsPath + "\n"
    probeStdin = line
    probeTimedOut = false
    probeStarted = false
    probeFailureNoted = false
    probeRetry.stop()
    probeError = ""
    probeAttempts++
    sourceTagProcess.command = ["python3", fetchScript, "--source-tag", "--credentials-stdin"]
    probeWatchdog.restart()
    sourceTagProcess.running = true
    // onStarted writes again if this one lands before the process exists.
    // The helper reads a single line, so a duplicate is ignored.
    sourceTagProcess.write(line)
  }

  function stopProbe() {
    probeRestart = false
    probeWatchdog.stop()
    if (sourceTagProcess.running) {
      probeCancel = true
      sourceTagProcess.running = false
    }
  }

  function orphanFetchForFileChange() {
    // Same path, contents may have changed. Drop an in-flight fetch now.
    // The reading stays until the probe says the account is different.
    bumpSourceGeneration()
    fetchSerial++
    outputBuffer = ""
    errorBuffer = ""
    restartAfterExit = false
    checking = false
    canceling = true
    fetchWatchdog.stop()
    if (fetchProcess.running) fetchProcess.running = false
  }

  function applyProbe(raw) {
    var text = String(raw || "").trim()
    if (!text || text.length > 4096) return false
    var data
    try {
      data = JSON.parse(text)
    } catch (e) {
      return false
    }
    if (!data || data.ok !== true || !data.sourceTag) return false
    var tag = String(data.sourceTag)
    if (tag.length > 128) return false
    if (tag === sourceTag) {
      probeFailureStreak = 0
      probeNotBefore = 0
      probeRetry.stop()
      awaitingCredentials = false
      if (lastError.indexOf("Couldn't check the credentials") === 0 || lastError === "python3 not found")
        lastError = ""
      if (fetchProcess.running) restartAfterExit = true
      else refreshFromTimer()
      return true
    }
    if (adoptSourceTag(tag)) restartGlucoseFetch()
    return true
  }

  Component.onCompleted: touchClock()

  function setChartHours(hours) {
    var value = parseInt(String(hours), 10)
    if (!isFinite(value)) return
    if ([1, 4, 12, 24].indexOf(value) < 0) return
    chartHours = value
  }

  function refresh() {
    if (paused || attachedWidgets === 0) return
    if (checking || fetchProcess.running) return
    if (sourceTag === "") {
      probeFailureStreak = 0
      probeNotBefore = 0
      probeRetry.stop()
      requestSourceTag()
      return
    }
    if (Date.now() < retryNotBefore) return
    checking = true
    lastError = ""
    outputBuffer = ""
    errorBuffer = ""
    outputTruncated = false
    errorTruncated = false
    canceling = false
    restartAfterExit = false
    fetchSerial++
    fetchOutputSerial = fetchSerial
    fetchGeneration = sourceGeneration
    fetchSourceTag = sourceTag
    fetchProcess.command = [
      "python3", fetchScript,
      "--credentials-stdin",
      "--minutes", "1440",
      "--max-count", "288"
    ]
    timedOut = false
    fetchWatchdog.restart()
    // Path, then the tag this fetch is allowed to serve. A different file does not log in.
    fetchStdin = credentialsPath + "\n" + sourceTag + "\n"
    fetchProcess.running = true
    fetchProcess.write(fetchStdin)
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
      refreshFromTimer()
    }
  }

  function status() {
    if (awaitingCredentials && mgdl < 0 && !paused) return "awaiting credentials check"
    return DexcomModel.readingStatus(
      mgdl, glucoseText, arrow, ageSec, ageText, readingState,
      history && history.length ? history.length : 0,
      paused, checking, lastError
    )
  }

  function applyFetchedResult(result) {
    // Only a probe adopts an identity. A fetch for a tag we no longer hold is dropped.
    if (!sourceTag || !result.sourceTag || result.sourceTag !== sourceTag) {
      // A fetch never adopts an identity. A mismatch is a failed attempt:
      // back off, then ask the probe which account is current.
      checking = false
      if (result.sourceTag && sourceTag && result.sourceTag !== sourceTag) {
        noteFailureBackoff()
        requestSourceTag()
      }
      return
    }
    checking = false
    if (paused) return
    touchClock()
    if (result.retryAfterSec) noteRetry(result.retryAfterSec)
    if (result.authRejected) {
      authBlockedTag = result.sourceTag || sourceTag
      lastError = result.error || "Dexcom rejected the username or password. Fix the credentials file; retries are paused to avoid locking the account."
      checking = false
      return
    }
    awaitingCredentials = false
    if (result.ok) {
      retryNotBefore = 0
      failureStreak = 0
      authBlockedTag = ""
      mgdl = result.mgdl
      trend = result.trend
      arrow = result.arrow
      epochSec = result.epochSec
      stampedAt = result.stampedAt
      history = result.history || []
      lastError = ""
    } else {
      // Same account: keep the last reading and history, and show the error.
      lastError = result.error || "Fetch failed"
      if (String(result.error || "").indexOf("Login failed") === 0) noteFailureBackoff()
      else if (result.retryAfterSec) noteRetry(result.retryAfterSec)
    }
  }

  Process {
    id: fetchProcess
    // Path is written to stdin. Qt 6.8 does not apply Process.environment.
    stdinEnabled: true
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (root.fetchOutputSerial !== root.fetchSerial) return
        // Helper emit() also refuses payloads over 200000 bytes.
        var raw = String(text || "")
        root.outputTruncated = raw.length > 262144
        root.outputBuffer = raw.slice(0, 262144)
      }
    }
    stderr: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (root.fetchOutputSerial !== root.fetchSerial) return
        var raw = String(text || "")
        root.errorTruncated = raw.length > 500
        root.errorBuffer = raw.trim().slice(0, 500)
      }
    }
    onStarted: {
      if (root.fetchStdin === "") return
      write(root.fetchStdin)
      root.fetchStdin = ""
    }
    onExited: function(exitCode) {
      if (root.fetchOutputSerial !== root.fetchSerial) {
        // Orphaned by a path change. Do not apply. A newer probe may be
        // waiting for this process to exit before it can fetch.
        fetchWatchdog.stop()
        root.canceling = false
        if (root.restartAfterExit) root.settleStaleFetch()
        return
      }
      fetchWatchdog.stop()
      var generation = root.fetchGeneration
      var startedTag = root.fetchSourceTag
      var timedOut = root.timedOut
      root.timedOut = false
      var canceled = root.canceling
      root.canceling = false
      if (canceled || generation !== root.sourceGeneration) {
        root.settleStaleFetch()
        return
      }
      if (root.paused) {
        root.checking = false
        return
      }
      if (root.outputTruncated) {
        root.applyFetchedResult({ ok: false, error: "Fetch response too large", sourceTag: startedTag, retryAfterSec: 0 })
        return
      }
      var result = timedOut
        ? { ok: false, error: "fetch timed out", sourceTag: startedTag, retryAfterSec: 0 }
        : DexcomModel.parseFetchPayload(root.outputBuffer)
      if (!result.sourceTag && startedTag) result.sourceTag = startedTag
      if (!result.ok && !result.error)
        result.error = root.errorBuffer !== "" ? root.errorBuffer : ("exit " + exitCode)
      root.applyFetchedResult(result)
    }
    onRunningChanged: {
      if (running || !root.checking) return
      if (root.fetchOutputSerial !== root.fetchSerial) return
      fetchWatchdog.stop()
      var generation = root.fetchGeneration
      var canceled = root.canceling
      root.canceling = false
      root.checking = false
      if (canceled || generation !== root.sourceGeneration) {
        root.settleStaleFetch()
        return
      }
      root.lastError = root.errorBuffer !== "" ? root.errorBuffer : "fetch process failed to start"
    }
  }

  Process {
    id: sourceTagProcess
    stdinEnabled: true
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        if (root.probeDrop) return
        var raw = String(text || "")
        if (raw.length > 4096) raw = ""
        root.probeBuffer = raw
      }
    }
    stderr: StdioCollector {
      onStreamFinished: {
        root.probeError = String(text || "").trim().slice(0, 300)
      }
    }
    onStarted: {
      root.probeStarted = true
      if (root.probeStdin === "") return
      write(root.probeStdin)
      root.probeStdin = ""
    }
    onExited: function(exitCode) {
      probeWatchdog.stop()
      var epoch = root.probeEpoch
      var serial = root.activeProbe
      var restart = root.probeRestart
      var canceled = root.probeCancel
      var timedOut = root.probeTimedOut
      var drop = root.probeDrop
      root.probeRestart = false
      root.probeCancel = false
      root.probeTimedOut = false
      if (drop) {
        root.probeDrop = false
        root.probeBuffer = ""
        var again = root.probeRestartAfterDrop
        root.probeRestartAfterDrop = false
        if (again) root.requestSourceTag()
        return
      }
      if (restart) {
        root.requestSourceTag()
        return
      }
      if (canceled || epoch !== root.sourceEpoch || serial !== root.activeProbe) return
      if (timedOut) {
        root.noteProbeFailure("Couldn't check the credentials file (timed out)")
        return
      }
      if (!root.acceptProbe(root.probeBuffer, epoch))
        root.noteProbeFailure(root.probeFailureMessage(exitCode, false))
      root.probeBuffer = ""
    }
    onRunningChanged: {
      if (running || root.probeStarted || root.probeDrop || root.probeCancel) return
      if (root.probeEpoch !== root.sourceEpoch) return
      root.noteProbeFailure("python3 not found")
    }
  }

  Timer {
    id: probeRetry
    interval: 90000
    repeat: false
    onTriggered: {
      if (root.probeRetryEpoch !== root.sourceEpoch) return
      if (root.paused || root.attachedWidgets === 0 || sourceTagProcess.running) return
      root.requestSourceTag()
    }
  }

  Timer {
    id: probeWatchdog
    interval: root.probeWatchdogMs
    repeat: false
    onTriggered: {
      if (!sourceTagProcess.running) return
      root.probeTimedOut = true
      sourceTagProcess.running = false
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
    onTriggered: root.refreshFromTimer()
  }

  // The clock rechecks age so a 10-minute refresh cannot leave a 15-minute-old
  // reading looking live. Account changes are noticed by the file watcher, not here.
  Timer {
    interval: 15000
    repeat: true
    running: root.attachedWidgets > 0
    triggeredOnStart: true
    onTriggered: root.touchClock()
  }

  // Change notification only. preload is false and text() is never called, so
  // the shell never opens or reads the credentials file. A change asks the
  // bounded helper for a source tag.
  FileView {
    id: credentialsWatch
    path: root.attachedWidgets > 0 ? root.watchPath : ""
    preload: false
    watchChanges: true
    printErrors: false
    onFileChanged: {
      root.orphanFetchForFileChange()
      probeDebounce.restart()
    }
  }

  Timer {
    id: probeDebounce
    interval: 250
    repeat: false
    onTriggered: root.requestSourceTag()
  }

  IpcHandler {
    target: "failsafe.dexcom"
    function refresh(): void { root.refresh() }
    function pause(): void { root.setPaused(true) }
    function resume(): void { root.setPaused(false) }
    function status(): string { return root.status() }
  }
}
