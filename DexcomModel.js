.pragma library

var TREND_ARROWS = {
  "None": "",
  "DoubleUp": "⇈",
  "Double-Up": "⇈",
  "SingleUp": "↑",
  "Single-Up": "↑",
  "FortyFiveUp": "↗",
  "Forty-Five Up": "↗",
  "Steady": "→",
  "Flat": "→", // Dexcom Share still emits "Flat"
  "FortyFiveDown": "↘",
  "Forty-Five Down": "↘",
  "SingleDown": "↓",
  "Single-Down": "↓",
  "DoubleDown": "⇊",
  "Double-Down": "⇊",
  "NotComputable": "?",
  "Not Computable": "?",
  "RateOutOfRange": "?",
  "Rate Out-of-Range": "?",
  "1": "⇈",
  "2": "↑",
  "3": "↗",
  "4": "→",
  "5": "↘",
  "6": "↓",
  "7": "⇊",
  "8": "?",
  "9": "?"
}

var TREND_NAMES = {
  "1": "Double-Up",
  "doubleup": "Double-Up",
  "2": "Single-Up",
  "singleup": "Single-Up",
  "3": "Forty-Five Up",
  "fortyfiveup": "Forty-Five Up",
  "4": "Steady",
  "flat": "Steady", // Dexcom Share still emits "Flat"
  "5": "Forty-Five Down",
  "fortyfivedown": "Forty-Five Down",
  "6": "Single-Down",
  "singledown": "Single-Down",
  "7": "Double-Down",
  "doubledown": "Double-Down",
  "8": "Not Computable",
  "notcomputable": "Not Computable",
  "9": "Rate Out-of-Range",
  "rateoutofrange": "Rate Out-of-Range",
  "0": "None",
  "none": "None"
}

var RANGE_HOURS = [1, 4, 12, 24]

function trendName(trend) {
  if (trend === undefined || trend === null || trend === "") return "None"
  var key = String(trend)
  if (TREND_NAMES[key]) return TREND_NAMES[key]
  var lower = key.toLowerCase()
  if (TREND_NAMES[lower]) return TREND_NAMES[lower]
  return key
}

function trendArrow(trend) {
  var name = trendName(trend)
  if (TREND_ARROWS[name] !== undefined) return TREND_ARROWS[name]
  if (TREND_ARROWS[String(trend)] !== undefined) return TREND_ARROWS[String(trend)]
  return ""
}

function healthLevel(mgdl, urgentLow, low, high, urgentHigh) {
  if (mgdl < 0) return "unknown"
  if (mgdl <= urgentLow || mgdl >= urgentHigh) return "urgent"
  if (mgdl < low || mgdl > high) return "warn"
  return "ok"
}

function glucoseColor(mgdl, urgentLow, low, high, urgentHigh) {
  return healthColor(healthLevel(mgdl, urgentLow, low, high, urgentHigh))
}

// Split a history polyline into colored segments, cutting at threshold crossings
// so a run through high/low ranges is not painted with the current reading color.
function coloredTrendSegments(points, urgentLow, low, high, urgentHigh) {
  var segments = []
  if (!points || points.length < 2) return segments
  var thresholds = [urgentLow, low, high, urgentHigh]
  for (var i = 1; i < points.length; i++) {
    var a = points[i - 1]
    var b = points[i]
    var mg0 = a.mgdl
    var mg1 = b.mgdl
    var ep0 = a.epochSec
    var ep1 = b.epochSec
    if (!isFinite(mg0) || !isFinite(mg1) || !isFinite(ep0) || !isFinite(ep1)) continue

    var cuts = [0]
    var span = mg1 - mg0
    if (span !== 0) {
      for (var t = 0; t < thresholds.length; t++) {
        var level = thresholds[t]
        if (!isFinite(level)) continue
        if ((mg0 < level && mg1 > level) || (mg0 > level && mg1 < level)) {
          var ratio = (level - mg0) / span
          if (ratio > 0 && ratio < 1) cuts.push(ratio)
        }
      }
    }
    cuts.push(1)
    cuts.sort(function(x, y) { return x - y })

    for (var c = 1; c < cuts.length; c++) {
      var r0 = cuts[c - 1]
      var r1 = cuts[c]
      if (r1 - r0 < 1e-9) continue
      var midRatio = (r0 + r1) / 2
      var midMg = mg0 + span * midRatio
      segments.push({
        epoch0: ep0 + (ep1 - ep0) * r0,
        mgdl0: mg0 + span * r0,
        epoch1: ep0 + (ep1 - ep0) * r1,
        mgdl1: mg0 + span * r1,
        color: glucoseColor(midMg, urgentLow, low, high, urgentHigh)
      })
    }
  }
  return segments
}

// IFCC conversion: 1 mmol/L = 18.0156 mg/dL. Display rounds mmol/L to 0.1.
var MGDL_PER_MMOL = 18.0156

function normalizeUnit(unit) {
  var raw = String(unit || "").trim().toLowerCase()
  if (raw === "mmol/l" || raw === "mmol" || raw === "mmoll") return "mmol/L"
  return "mg/dL"
}

function isMmol(unit) {
  return normalizeUnit(unit) === "mmol/L"
}

function mgdlToDisplay(mgdl, unit) {
  if (!isFinite(mgdl) || mgdl < 0) return NaN
  if (isMmol(unit)) return mgdl / MGDL_PER_MMOL
  return mgdl
}

function formatGlucoseNumber(mgdl, unit) {
  var value = mgdlToDisplay(mgdl, unit)
  if (!isFinite(value)) return "--"
  if (isMmol(unit)) return (Math.round(value * 10) / 10).toFixed(1)
  return String(Math.round(value))
}

function formatGlucose(mgdl, unit) {
  if (!isFinite(mgdl) || mgdl < 0) return "--"
  return formatGlucoseNumber(mgdl, unit) + " " + normalizeUnit(unit)
}

function healthColor(level) {
  if (level === "urgent") return "#ef4444"
  if (level === "warn") return "#f59e0b"
  if (level === "ok") return "#22c55e"
  return "#6b7280"
}

function badgeTextColor(level) {
  if (level === "warn") return "#111827"
  return "#ffffff"
}

function formatAge(seconds) {
  if (seconds < 0) return "unknown"
  if (seconds < 60) return seconds + "s ago"
  var minutes = Math.floor(seconds / 60)
  if (minutes < 60) return minutes + "m ago"
  var hours = Math.floor(minutes / 60)
  return hours + "h ago"
}

// Share publishes about every 5 minutes (dexcom_fetch --max-count: 288 ~= 24h).
// One missed upload plus normal Share delay stays live. At 15 minutes the
// reading is no longer current. Callers re-check this against the clock
// between fetches. A missing timestamp is "unknown", never the current time.
var STALE_AFTER_SEC = 15 * 60

function retryDelaySec(streak) {
  var step = parseInt(streak, 10)
  if (!isFinite(step) || step < 0) step = 0
  var delay = 90 * Math.pow(2, step)
  if (delay > 1800) delay = 1800
  return delay
}
// A Share clock a few minutes ahead of this machine is skew. Further ahead
// is not a usable timestamp, so the reading is unknown rather than live.
var FUTURE_TOLERANCE_SEC = 300

function ageSeconds(epochSec, nowSec) {
  var epoch = parseInt(epochSec, 10)
  var now = parseInt(nowSec, 10)
  if (!isFinite(epoch) || epoch <= 0) return -1
  if (!isFinite(now) || now <= 0) return -1
  if (epoch - now > FUTURE_TOLERANCE_SEC) return -1
  return Math.max(0, now - epoch)
}

function readingState(epochSec, nowSec) {
  var age = ageSeconds(epochSec, nowSec)
  if (age < 0) return "unknown"
  if (age >= STALE_AFTER_SEC) return "stale"
  return "live"
}

function displayLevel(level, state, lastError, checking) {
  // A failed fetch keeps the last value, but the chip must not stay the
  // in-range color while that error is showing.
  if (lastError && !checking) return "unknown"
  if (state !== "live") return "unknown"
  if (!level) return "unknown"
  return level
}

function readingBadgeText(mgdl, unit, arrow, state) {
  if (state === "stale") return "stale"
  if (state !== "live") return "--"
  var number = formatGlucoseNumber(mgdl, unit)
  if (number === "--") return "--"
  if (!arrow) return number
  return number + " " + arrow
}

function readingTitle(mgdl, glucoseText, arrow, state) {
  if (!isFinite(mgdl) || mgdl < 0) return "Offline"
  if (state !== "live" && state !== "stale") return "Unavailable"
  if (!arrow) return glucoseText
  return glucoseText + " " + arrow
}

function readingMeta(trend, ageText, state, mgdl) {
  if (!isFinite(mgdl) || mgdl < 0) return "Dexcom Share"
  if (state === "stale") return "Stale · " + ageText
  if (state !== "live") return "Timestamp unknown"
  return trend + " · " + ageText
}

function readingTooltip(mgdl, glucoseText, arrow, ageText, state, paused, lastError) {
  var pause = paused ? " (paused)" : ""
  var withArrow = glucoseText + (arrow ? " " + arrow : "")
  var error = lastError ? " — " + lastError : ""
  if (state === "stale") return "Dexcom: stale — " + withArrow + " · " + ageText + error + pause
  if (!isFinite(mgdl) || mgdl < 0)
    return "Dexcom: offline" + error
  if (state !== "live") return "Dexcom: unavailable — timestamp unknown" + error
  return "Dexcom: " + withArrow + " · " + ageText + error + pause
}

function readingStatusMessage(mgdl, glucoseText, ageText, state, paused, checking, lastError) {
  if (paused) return "Monitoring paused"
  if (checking) return "Fetching…"
  if (lastError) return String(lastError)
  if (state === "stale") return "Last reading is stale · " + ageText
  if (isFinite(mgdl) && mgdl >= 0 && state !== "live") return glucoseText + " · timestamp unknown"
  return ""
}

function readingStatusIsError(mgdl, state, paused, checking, lastError) {
  if (paused || checking || !lastError) return false
  return true
}

function readingStatus(mgdl, glucoseText, arrow, ageSec, ageText, state, historyCount, paused, checking, lastError) {
  var head = "offline"
  var value = glucoseText + (arrow ? " " + arrow : "")
  if (isFinite(mgdl) && mgdl >= 0 && state === "live") head = value
  else if (isFinite(mgdl) && mgdl >= 0 && state === "stale") head = "stale " + value
  else if (isFinite(mgdl) && mgdl >= 0) head = "unavailable"
  var text = head
  if (isFinite(ageSec) && ageSec >= 0) text += " (" + ageText + ")"
  else if (isFinite(mgdl) && mgdl >= 0 && state !== "live" && state !== "stale")
    text += " (timestamp unknown)"
  if (historyCount > 0) text += ", " + historyCount + " pts"
  if (paused) text += ", paused"
  else if (checking) text += ", checking"
  if (lastError) text += ", error=" + lastError
  return text
}

function finiteEpoch(value) {
  var epoch = parseInt(value, 10)
  if (!isFinite(epoch) || epoch <= 0) return -1
  return epoch
}

// Identity of a Dexcom Share source. The password is hashed, not stored.
// Same contents produce the same fingerprint; username, password, region,
// application id, or account id changes produce a different one.


function normalizeHistory(rawHistory) {
  var points = []
  if (!rawHistory || !rawHistory.length) return points
  for (var i = 0; i < rawHistory.length; i++) {
    var item = rawHistory[i]
    if (!item) continue
    var mgdl = parseInt(item.mgdl, 10)
    var epoch = parseInt(item.epochSec, 10)
    if (!isFinite(mgdl) || !isFinite(epoch)) continue
    points.push({
      mgdl: mgdl,
      epochSec: epoch,
      trend: trendName(item.trend),
      ageSec: isFinite(parseInt(item.ageSec, 10)) ? parseInt(item.ageSec, 10) : -1
    })
  }
  points.sort(function(a, b) { return a.epochSec - b.epochSec })
  return points
}

function historyForHours(history, hours, nowSec) {
  var points = history || []
  var windowSec = Math.max(1, hours) * 3600
  var now = parseInt(nowSec, 10)
  if (!isFinite(now) || now <= 0) now = Math.floor(Date.now() / 1000)
  var cutoff = now - windowSec
  var filtered = []
  for (var i = 0; i < points.length; i++) {
    if (points[i].epochSec >= cutoff) filtered.push(points[i])
  }
  return filtered
}

function historyStats(points) {
  if (!points || points.length === 0) {
    return { count: 0, min: -1, max: -1, avg: -1 }
  }
  var min = points[0].mgdl
  var max = points[0].mgdl
  var total = 0
  for (var i = 0; i < points.length; i++) {
    var value = points[i].mgdl
    if (value < min) min = value
    if (value > max) max = value
    total += value
  }
  return {
    count: points.length,
    min: min,
    max: max,
    avg: Math.round(total / points.length)
  }
}

function chartBounds(points, lowMgdl, highMgdl) {
  var stats = historyStats(points)
  var min = stats.min < 0 ? lowMgdl : Math.min(stats.min, lowMgdl)
  var max = stats.max < 0 ? highMgdl : Math.max(stats.max, highMgdl)
  min = Math.max(40, Math.floor((min - 20) / 10) * 10)
  max = Math.min(400, Math.ceil((max + 20) / 10) * 10)
  if (max <= min) max = min + 40
  return { min: min, max: max }
}


function nearestPointIndex(points, mouseX, padL, plotW, hours, nowSec) {
  if (!points || points.length === 0 || plotW <= 0) return -1
  var windowSec = Math.max(1, hours) * 3600
  var xMin = (isFinite(nowSec) ? nowSec : Math.floor(Date.now() / 1000)) - windowSec
  var xMax = isFinite(nowSec) ? nowSec : Math.floor(Date.now() / 1000)
  var ratio = (mouseX - padL) / plotW
  if (ratio < -0.05 || ratio > 1.05) return -1
  var targetEpoch = xMin + Math.max(0, Math.min(1, ratio)) * (xMax - xMin)
  var best = 0
  var bestDist = Math.abs(points[0].epochSec - targetEpoch)
  for (var i = 1; i < points.length; i++) {
    var dist = Math.abs(points[i].epochSec - targetEpoch)
    if (dist < bestDist) {
      best = i
      bestDist = dist
    }
  }
  return best
}

function formatClock(epochSec) {
  if (!isFinite(epochSec) || epochSec <= 0) return ""
  var d = new Date(epochSec * 1000)
  var h = d.getHours()
  var m = d.getMinutes()
  var ampm = h >= 12 ? "PM" : "AM"
  var hr = h % 12
  if (hr === 0) hr = 12
  var mm = m < 10 ? "0" + m : String(m)
  return hr + ":" + mm + " " + ampm
}

// Space between a centered hour label and the left edge, or the right-edge
// "now" label. Widths come from the caller (canvas measureText), not from
// how many minutes past the hour it is.
var CHART_AXIS_GAP = 6

function chartLabelFits(centerX, labelWidth, plotW, nowWidth, gap) {
  if (!isFinite(centerX) || !isFinite(labelWidth) || !isFinite(plotW) || plotW <= 0) return false
  if (labelWidth < 0) return false
  var g = isFinite(gap) && gap >= 0 ? gap : CHART_AXIS_GAP
  var nowW = isFinite(nowWidth) && nowWidth > 0 ? nowWidth : 0
  var left = centerX - labelWidth / 2
  var right = centerX + labelWidth / 2
  return left >= g && right + g <= plotW - nowW
}

function formatWallClock(hour, minute) {
  var h = hour
  var ampm = h >= 12 ? "PM" : "AM"
  var hr = h % 12
  if (hr === 0) hr = 12
  var mm = minute < 10 ? "0" + minute : String(minute)
  return hr + ":" + mm + " " + ampm
}

function addWallMinutes(wall, stepMin) {
  var total = wall.h * 60 + wall.min + stepMin
  var dayDelta = Math.floor(total / 1440)
  total = ((total % 1440) + 1440) % 1440
  var shifted = new Date(Date.UTC(wall.y, wall.m, wall.d + dayDelta))
  return {
    y: shifted.getUTCFullYear(),
    m: shifted.getUTCMonth(),
    d: shifted.getUTCDate(),
    h: Math.floor(total / 60),
    min: total % 60
  }
}

// Local fields for an epoch. offsetMinutes(epochSec), when passed, is minutes
// east of UTC at that instant (DST included). Otherwise the runtime zone is used.
function wallFields(epochSec, offsetMinutes) {
  if (typeof offsetMinutes === "function") {
    var off = offsetMinutes(epochSec)
    if (!isFinite(off)) off = 0
    var shifted = new Date((epochSec + off * 60) * 1000)
    return {
      y: shifted.getUTCFullYear(),
      m: shifted.getUTCMonth(),
      d: shifted.getUTCDate(),
      h: shifted.getUTCHours(),
      min: shifted.getUTCMinutes(),
      off: off
    }
  }
  var d = new Date(epochSec * 1000)
  return {
    y: d.getFullYear(),
    m: d.getMonth(),
    d: d.getDate(),
    h: d.getHours(),
    min: d.getMinutes(),
    off: -d.getTimezoneOffset()
  }
}

// Epochs for a wall-clock time. A skipped DST hour yields none. A repeated
// hour yields both instants, earlier first. No NaN entries.
function epochsForWall(wall, offsetMinutes) {
  var first
  if (typeof offsetMinutes === "function") {
    var utc = Math.floor(Date.UTC(wall.y, wall.m, wall.d, wall.h, wall.min, 0) / 1000)
    var epoch = utc
    for (var i = 0; i < 4; i++) {
      var off = offsetMinutes(epoch)
      if (!isFinite(off)) return []
      epoch = utc - off * 60
    }
    var got = wallFields(epoch, offsetMinutes)
    if (got.y !== wall.y || got.m !== wall.m || got.d !== wall.d || got.h !== wall.h || got.min !== wall.min)
      return []
    first = epoch
  } else {
    var built = new Date(wall.y, wall.m, wall.d, wall.h, wall.min, 0, 0)
    if (!isFinite(built.getTime())) return []
    if (built.getFullYear() !== wall.y || built.getMonth() !== wall.m || built.getDate() !== wall.d ||
        built.getHours() !== wall.h || built.getMinutes() !== wall.min)
      return []
    first = Math.floor(built.getTime() / 1000)
  }
  if (!isFinite(first)) return []
  var out = [first]
  var twin = first + 3600
  var again = wallFields(twin, offsetMinutes)
  var here = wallFields(first, offsetMinutes)
  if (again.y === wall.y && again.m === wall.m && again.d === wall.d &&
      again.h === wall.h && again.min === wall.min && again.off !== here.off)
    out.push(twin)
  return out
}

function localTickEpochs(xMin, xMax, stepMin, offsetMinutes) {
  var origin = wallFields(xMin, offsetMinutes)
  var total = Math.floor((origin.h * 60 + origin.min) / stepMin) * stepMin
  var wall = {
    y: origin.y,
    m: origin.m,
    d: origin.d,
    h: Math.floor(total / 60),
    min: total % 60
  }
  var ticks = []
  var seen = {}
  for (var guard = 0; guard < 400; guard++) {
    var epochs = epochsForWall(wall, offsetMinutes)
    var earliest = epochs.length ? epochs[0] : NaN
    if (isFinite(earliest) && earliest >= xMax) break
    for (var i = 0; i < epochs.length; i++) {
      var sec = epochs[i]
      if (!isFinite(sec) || sec < xMin || sec >= xMax || seen[sec]) continue
      seen[sec] = true
      ticks.push(sec)
    }
    var next = addWallMinutes(wall, stepMin)
    if (next.y === wall.y && next.m === wall.m && next.d === wall.d && next.h === wall.h && next.min === wall.min)
      break
    wall = next
  }
  ticks.sort(function(a, b) { return a - b })
  return ticks
}

// Hour labels for the panel chart. x is plot-relative (0 at the left edge,
// plotW at the right, where "now" is right-aligned). Ticks sit on local
// wall-clock hours (and half hours in the 4h window), not UTC hours.
// offsetMinutes(epochSec) is optional and is minutes east of UTC; omit it to
// use the runtime zone. A tick is returned even when its text is omitted.
function chartTimeAxis(nowSec, hours, plotW, measure, gap, offsetMinutes) {
  var g = isFinite(gap) && gap >= 0 ? gap : CHART_AXIS_GAP
  var widthOf = function(text) {
    var n = measure(String(text))
    return isFinite(n) && n > 0 ? n : 0
  }
  var nowText = "now"
  var nowWidth = widthOf(nowText)
  var spanHours = isFinite(hours) && hours > 0 ? hours : 1
  var span = spanHours * 3600
  var xMax = isFinite(nowSec) ? nowSec : Math.floor(Date.now() / 1000)
  var xMin = xMax - span
  if (spanHours < 4) {
    var leftText = spanHours + "h ago"
    var leftWidth = widthOf(leftText)
    var leftX = g + leftWidth / 2
    var showLeft = chartLabelFits(leftX, leftWidth, plotW, nowWidth, g)
    return {
      nowText: nowText,
      nowWidth: nowWidth,
      leftText: showLeft ? leftText : "",
      leftX: leftX,
      ticks: []
    }
  }
  var stepMin = spanHours >= 12 ? 60 : 30
  var labelEveryHours = spanHours >= 24 ? 4 : (spanHours >= 12 ? 3 : 1)
  var epochs = localTickEpochs(xMin, xMax, stepMin, offsetMinutes)
  var ticks = []
  var lastLabel = ""
  var lastLabelEpoch = -1
  for (var i = 0; i < epochs.length; i++) {
    var tx = epochs[i]
    var fields = wallFields(tx, offsetMinutes)
    var x = ((tx - xMin) / span) * plotW
    var wantLabel = fields.min === 0 && fields.h % labelEveryHours === 0
    var clock = wantLabel ? formatWallClock(fields.h, fields.min) : ""
    // The repeated hour of a fall-back is a second tick, not a second copy of the label.
    var duplicate = wantLabel && clock === lastLabel && tx - lastLabelEpoch < 3 * 3600
    var labelWidth = clock && !duplicate ? widthOf(clock) : 0
    var labeled = wantLabel && !duplicate && clock !== "" && chartLabelFits(x, labelWidth, plotW, nowWidth, g)
    if (labeled) {
      lastLabel = clock
      lastLabelEpoch = tx
    }
    ticks.push({
      epochSec: tx,
      x: x,
      text: labeled ? clock : "",
      labelWidth: labelWidth,
      major: fields.min === 0,
      labeled: labeled
    })
  }
  return {
    nowText: nowText,
    nowWidth: nowWidth,
    leftText: "",
    leftX: 0,
    ticks: ticks
  }
}

function parseFetchPayload(raw) {
  var text = String(raw || "").trim()
  if (!text) return { ok: false, error: "Empty response" }
  var data
  try {
    data = JSON.parse(text)
  } catch (e) {
    return { ok: false, error: "Invalid JSON from fetch helper" }
  }
  if (!data || data.ok !== true) {
    var retry = parseInt(data && data.retryAfterSec, 10)
    return {
      ok: false,
      error: (data && data.error) ? String(data.error) : "Fetch failed",
      sourceTag: data && data.sourceTag ? String(data.sourceTag) : "",
      retryAfterSec: isFinite(retry) && retry > 0 ? retry : 0,
      authRejected: !!(data && data.authRejected === true)
    }
  }
  var mgdl = parseInt(data.mgdl, 10)
  if (!isFinite(mgdl)) return { ok: false, error: "Missing glucose value" }
  var history = normalizeHistory(data.history)
  // Use only the explicit epoch. A missing stamp must not borrow an older
  // history time or the current clock, and stampedAt text is not a clock
  // time (fixture ids are opaque).
  var epochSec = finiteEpoch(data.epochSec)
  return {
    ok: true,
    mgdl: mgdl,
    trend: trendName(data.trend),
    arrow: trendArrow(data.trend),
    stampedAt: data.stampedAt ? String(data.stampedAt) : "",
    ageSec: isFinite(parseInt(data.ageSec, 10)) ? parseInt(data.ageSec, 10) : -1,
    epochSec: epochSec,
    history: history,
    sourceTag: data.sourceTag ? String(data.sourceTag) : "",
    retryAfterSec: 0,
    error: ""
  }
}
