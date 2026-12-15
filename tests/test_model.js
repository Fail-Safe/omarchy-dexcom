#!/usr/bin/env node
"use strict"

const fs = require("fs")
const path = require("path")
const vm = require("vm")

const root = path.resolve(__dirname, "..")
const source = fs
  .readFileSync(path.join(root, "DexcomModel.js"), "utf8")
  .replace(/^\.pragma library\s*/, "")

const context = { Date, Math, isFinite, parseInt, String, JSON }
vm.createContext(context)
vm.runInContext(source, context)

function assert(condition, message) {
  if (!condition) throw new Error(message)
}

function assertEq(actual, expected, message) {
  if (actual !== expected) {
    throw new Error(`${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`)
  }
}

// Trends / display labels
assertEq(context.trendName(null), "None", "null trend")
assertEq(context.trendName(0), "None", "numeric none")
assertEq(context.trendName("none"), "None", "none word")
assertEq(context.trendName("NONE"), "None", "NONE word")
assertEq(context.retryDelaySec(0), 90, "first login backoff")
assertEq(context.retryDelaySec(1), 180, "backoff doubles")
assertEq(context.retryDelaySec(2), 360, "backoff doubles again")
assertEq(context.retryDelaySec(10), 1800, "backoff cap")
assertEq(context.trendName(""), "None", "empty trend")
assertEq(context.trendName(4), "Steady", "numeric Flat/Steady")
assertEq(context.trendName("4"), "Steady", "string numeric Flat/Steady")
assertEq(context.trendName("Flat"), "Steady", "Flat alias")
assertEq(context.trendName("FLAT"), "Steady", "FLAT case-insensitive")
assertEq(context.trendName("FortyFiveUp"), "Forty-Five Up", "FortyFiveUp label")
assertEq(context.trendName("fortyFiveDown"), "Forty-Five Down", "fortyFiveDown label")
assertEq(context.trendName("DoubleUp"), "Double-Up", "DoubleUp label")
assertEq(context.trendName("SingleDown"), "Single-Down", "SingleDown label")
assertEq(context.trendName("NotComputable"), "Not Computable", "NotComputable label")
assertEq(context.trendName("RateOutOfRange"), "Rate Out-of-Range", "RateOutOfRange label")
assertEq(context.trendArrow("Flat"), "→", "Flat arrow")
assertEq(context.trendArrow(0), "", "zero trend has no arrow")
assertEq(context.trendArrow("none"), "", "none trend has no arrow")
assertEq(context.trendArrow(3), "↗", "FortyFiveUp arrow")
assertEq(context.trendArrow("Double-Up"), "⇈", "Double-Up arrow")
assertEq(context.trendArrow("unknown-trend"), "", "unknown arrow")

// Health bands
assertEq(context.healthLevel(-1, 54, 70, 180, 250), "unknown", "unknown health")
assertEq(context.healthLevel(50, 54, 70, 180, 250), "urgent", "urgent low")
assertEq(context.healthLevel(260, 54, 70, 180, 250), "urgent", "urgent high")
assertEq(context.healthLevel(65, 54, 70, 180, 250), "warn", "warn low")
assertEq(context.healthLevel(200, 54, 70, 180, 250), "warn", "warn high")
assertEq(context.healthLevel(100, 54, 70, 180, 250), "ok", "in range")

assertEq(context.glucoseColor(100, 54, 70, 180, 250), "#22c55e", "ok color")
assertEq(context.glucoseColor(200, 54, 70, 180, 250), "#f59e0b", "warn color")
assertEq(context.glucoseColor(50, 54, 70, 180, 250), "#ef4444", "urgent color")

const colored = context.coloredTrendSegments(
  [
    { epochSec: 0, mgdl: 100 },
    { epochSec: 100, mgdl: 200 },
  ],
  54,
  70,
  180,
  250
)
assert(colored.length >= 2, "crosses high into multiple segments")
assertEq(colored[0].color, "#22c55e", "first segment ok")
assertEq(colored[colored.length - 1].color, "#f59e0b", "last segment warn")

// Units
assertEq(context.normalizeUnit("mmol"), "mmol/L", "normalize mmol")
assertEq(context.normalizeUnit("MMOL/L"), "mmol/L", "normalize MMOL/L")
assertEq(context.normalizeUnit("mg/dL"), "mg/dL", "normalize mg/dL")
assertEq(context.normalizeUnit("nope"), "mg/dL", "unknown unit defaults")
assert(context.isMmol("mmol/L"), "isMmol true")
assert(!context.isMmol("mg/dL"), "isMmol false")
assertEq(context.formatGlucoseNumber(90, "mg/dL"), "90", "mg/dL number")
assertEq(context.formatGlucoseNumber(90, "mmol/L"), "5.0", "mmol number 90")
assertEq(context.formatGlucoseNumber(70, "mmol/L"), "3.9", "mmol number 70")
assertEq(context.formatGlucose(180, "mmol/L"), "10.0 mmol/L", "mmol full")
assertEq(context.formatGlucose(120, "mg/dL"), "120 mg/dL", "mg/dL full")
assertEq(context.formatGlucose(-1, "mmol/L"), "--", "offline format")

// Age / history / stats
assertEq(context.formatAge(-1), "unknown", "age unknown")
assertEq(context.formatAge(45), "45s ago", "age seconds")
assertEq(context.formatAge(120), "2m ago", "age minutes")
assertEq(context.formatAge(7200), "2h ago", "age hours")

const history = context.normalizeHistory([
  { mgdl: 110, epochSec: 200, trend: "Flat", ageSec: 10 },
  { mgdl: 100, epochSec: 100, trend: "SingleUp", ageSec: 20 },
  { mgdl: "bad", epochSec: 300, trend: "Flat" },
])
assertEq(history.length, 2, "normalizeHistory length")
assertEq(history[0].mgdl, 100, "normalizeHistory sort")
assertEq(history[0].trend, "Single-Up", "normalizeHistory trend")
assertEq(history[1].trend, "Steady", "normalizeHistory Flat→Steady")

const windowed = context.historyForHours(
  [
    { mgdl: 100, epochSec: 100 },
    { mgdl: 110, epochSec: 3500 },
  ],
  1,
  4000
)
assertEq(windowed.length, 1, "historyForHours window")
assertEq(windowed[0].mgdl, 110, "historyForHours keeps recent")

const moving = [
  { mgdl: 100, epochSec: 1000 },
  { mgdl: 110, epochSec: 5000 },
]
assertEq(context.historyForHours(moving, 1, 4600).length, 2, "both points inside the hour")
const laterWindow = context.historyForHours(moving, 1, 4600 + 3600)
assertEq(laterWindow.length, 1, "chart window moves with the clock")
assertEq(laterWindow[0].mgdl, 110, "moved window keeps the newer point")

const stats = context.historyStats(history)
assertEq(stats.count, 2, "stats count")
assertEq(stats.min, 100, "stats min")
assertEq(stats.max, 110, "stats max")
assertEq(stats.avg, 105, "stats avg")

const bounds = context.chartBounds(history, 70, 180)
assert(bounds.min <= 70, "chartBounds includes low")
assert(bounds.max >= 180, "chartBounds includes high")

const idx = context.nearestPointIndex(
  [
    { epochSec: 0, mgdl: 100 },
    { epochSec: 1800, mgdl: 110 },
    { epochSec: 3600, mgdl: 120 },
  ],
  34 + 50,
  34,
  100,
  1,
  3600
)
assertEq(idx, 1, "nearestPointIndex mid")

// parseFetchPayload
const empty = context.parseFetchPayload("")
assert(!empty.ok && empty.error === "Empty response", "empty payload")

const badJson = context.parseFetchPayload("{nope")
assert(!badJson.ok && badJson.error === "Invalid JSON from fetch helper", "bad json")

const failed = context.parseFetchPayload(JSON.stringify({ ok: false, error: "boom" }))
assert(!failed.ok && failed.error === "boom", "fetch failed")

const missing = context.parseFetchPayload(JSON.stringify({ ok: true }))
assert(!missing.ok && missing.error === "Missing glucose value", "missing mgdl")

const ok = context.parseFetchPayload(
  JSON.stringify({
    ok: true,
    mgdl: 108,
    trend: "Flat",
    stampedAt: "2026-09-24T12:00:00Z",
    ageSec: 42,
    history: [{ mgdl: 108, epochSec: 1000, trend: "Flat", ageSec: 42 }],
  })
)
assert(ok.ok, "ok payload")
assertEq(ok.mgdl, 108, "ok mgdl")
assertEq(ok.trend, "Steady", "ok trend remapped")
assertEq(ok.arrow, "→", "ok arrow")
assertEq(ok.ageSec, 42, "ok age")
assertEq(ok.history.length, 1, "ok history")
assertEq(ok.history[0].epochSec, 1000, "history stamp kept")
assertEq(ok.epochSec, -1, "missing epoch does not borrow history time")
assert(ok.epochSec !== Math.floor(Date.now() / 1000), "missing epoch is not now")

// Freshness: 15 minutes is three Share intervals. Old history stays; the badge
// does not. A missing timestamp is unknown, even if ageSec claims 0.
assertEq(context.STALE_AFTER_SEC, 15 * 60, "stale after 15 minutes")
assertEq(context.readingBadgeText(90, "mmol/L", "→", "live"), "5.0 →", "fresh mmol badge")

const wall = Math.floor(Date.now() / 1000)
const now = 1800000000

assertEq(context.readingState(now - 899, now), "live", "14m59s is live")
assertEq(context.readingState(now - 900, now), "stale", "15m is stale")
const almost = now - context.STALE_AFTER_SEC + 5
assertEq(context.readingState(almost, now), "live", "just under the threshold")
assertEq(context.readingState(almost, now + 5), "stale", "becomes stale as the clock advances")
assertEq(context.ageSeconds(-1, now), -1, "unknown age")
assertEq(context.FUTURE_TOLERANCE_SEC, 300, "future skew tolerance is 5 minutes")
assertEq(context.ageSeconds(now + 60, now), 0, "one minute ahead is skew")
assertEq(context.readingState(now + 60, now), "live", "within-tolerance future is live")
assertEq(context.readingState(now + 300, now), "live", "300s ahead is still inside tolerance")
assertEq(context.ageSeconds(now + 3600, now), -1, "one hour ahead is unknown")
assertEq(context.readingState(now + 3600, now), "unknown", "one hour ahead is unavailable")
assertEq(context.displayLevel("ok", "live", "fetch failed", false), "unknown", "error grays a fresh reading")
assertEq(context.displayLevel("ok", "live", "fetch failed", true), "ok", "in-flight fetch keeps the previous color")
assertEq(context.displayLevel("ok", "live", "", false), "ok", "no error stays live")
assertEq(
  context.readingStatusMessage(140, "140 mg/dL", "1h ago", "stale", false, false, "Glucose fetch failed"),
  "Glucose fetch failed",
  "error stays visible when history is kept"
)
assert(
  context.readingStatusIsError(140, "stale", false, false, "Glucose fetch failed"),
  "kept stale reading with an error is an error"
)
assertEq(context.readingBadgeText(108, "mg/dL", "→", context.readingState(now + 3600, now)), "--", "future badge")
assertEq(context.readingState(now - 10, 0), "unknown", "a stopped clock is not fresh")
assertEq(context.readingState(null, now), "unknown", "null epoch")
assertEq(context.healthColor(context.displayLevel("ok", "stale")), "#6b7280", "stale is not in-range green")
assertEq(context.healthColor(context.displayLevel("urgent", "stale")), "#6b7280", "stale urgent is not red")
assertEq(context.healthColor(context.displayLevel("ok", "live")), "#22c55e", "live keeps its color")

const oldReading = context.parseFetchPayload(JSON.stringify({
  ok: true,
  mgdl: 140,
  trend: "SingleUp",
  stampedAt: "2027-01-01T00:00:00Z",
  ageSec: 3600,
  epochSec: now - 3600,
  history: [
    { mgdl: 130, epochSec: now - 7200, trend: "Flat", ageSec: 7200 },
    { mgdl: 140, epochSec: now - 3600, trend: "SingleUp", ageSec: 3600 },
  ],
}))
assert(oldReading.ok, "old payload ok")
assertEq(oldReading.history.length, 2, "old history retained")
assertEq(oldReading.history[0].mgdl, 130, "older point kept")
assertEq(oldReading.history[1].mgdl, 140, "latest old point kept")
assertEq(oldReading.epochSec, now - 3600, "old epoch kept")
assert(oldReading.epochSec !== wall, "old epoch is not now")
assertEq(context.readingState(oldReading.epochSec, now), "stale", "old reading is stale")
assertEq(context.readingBadgeText(oldReading.mgdl, "mg/dL", oldReading.arrow, "stale"), "stale", "stale badge")
assertEq(context.displayLevel(context.healthLevel(140, 54, 70, 180, 250), "stale"), "unknown", "stale display level")
assertEq(context.readingTitle(140, "140 mg/dL", "↑", "stale"), "140 mg/dL ↑", "stale panel title keeps the value")
assertEq(context.readingMeta("Single-Up", "1h ago", "stale", 140), "Stale · 1h ago", "stale panel meta")
assertEq(
  context.readingTooltip(140, "140 mg/dL", "↑", "1h ago", "stale", false, ""),
  "Dexcom: stale — 140 mg/dL ↑ · 1h ago",
  "stale tooltip"
)
assertEq(
  context.readingStatusMessage(140, "140 mg/dL", "1h ago", "stale", false, false, ""),
  "Last reading is stale · 1h ago",
  "stale status line"
)
assertEq(
  context.readingStatus(140, "140 mg/dL", "↑", 3600, "1h ago", "stale", 2, false, false, ""),
  "stale 140 mg/dL ↑ (1h ago), 2 pts",
  "stale ipc status"
)
assert(!context.readingStatusIsError(140, "stale", false, false, ""), "stale is not a fetch error")

const unknownReading = context.parseFetchPayload(JSON.stringify({
  ok: true,
  mgdl: 119,
  trend: "Flat",
  stampedAt: "2026-12-12T13:55:00Z",
  ageSec: 0,
  epochSec: null,
  history: [],
}))
assert(unknownReading.ok, "unknown payload ok")
assertEq(unknownReading.epochSec, -1, "missing epoch stays unknown")
assertEq(unknownReading.stampedAt, "2026-12-12T13:55:00Z", "stamp text is not rewritten")
assertEq(unknownReading.history.length, 0, "unknown time is not plotted")
assertEq(unknownReading.ageSec, 0, "raw age field is not required to be -1")
assert(unknownReading.epochSec !== wall, "missing timestamp was stamped now")
assertEq(context.readingState(unknownReading.epochSec, wall), "unknown", "age 0 without a stamp is not live")
assertEq(context.readingBadgeText(119, "mg/dL", "→", "unknown"), "--", "unknown badge")
assertEq(context.readingTitle(119, "119 mg/dL", "→", "unknown"), "Unavailable", "unknown panel title")
assertEq(context.readingMeta("Steady", "unknown", "unknown", 119), "Timestamp unknown", "unknown panel meta")
assertEq(
  context.readingTooltip(119, "119 mg/dL", "→", "unknown", "unknown", false, ""),
  "Dexcom: unavailable — timestamp unknown",
  "unknown tooltip"
)
assertEq(
  context.readingStatusMessage(119, "119 mg/dL", "unknown", "unknown", false, false, ""),
  "119 mg/dL · timestamp unknown",
  "unknown status line"
)
assert(!context.readingStatusIsError(119, "unknown", false, false, ""), "unknown time is not a fetch error")

const untimedNewest = context.parseFetchPayload(JSON.stringify({
  ok: true,
  mgdl: 180,
  trend: "Flat",
  epochSec: null,
  ageSec: -1,
  stampedAt: "",
  history: [
    { mgdl: 130, epochSec: now - 900, trend: "Flat", ageSec: 900 },
    { mgdl: 140, epochSec: now - 120, trend: "Flat", ageSec: 120 },
  ],
}))
assertEq(untimedNewest.mgdl, 180, "untimed newest value kept")
assertEq(untimedNewest.epochSec, -1, "untimed newest does not borrow a fresh history time")
assertEq(untimedNewest.history.length, 2, "stamped history kept beside an untimed newest row")
assertEq(context.readingState(untimedNewest.epochSec, now), "unknown", "untimed newest is unavailable")
assertEq(
  context.readingBadgeText(untimedNewest.mgdl, "mg/dL", untimedNewest.arrow, context.readingState(untimedNewest.epochSec, now)),
  "--",
  "untimed newest badge"
)
assertEq(context.readingState(untimedNewest.history[1].epochSec, now), "live", "kept history row would have looked live")

const freshReading = context.parseFetchPayload(JSON.stringify({
  ok: true,
  mgdl: 108,
  trend: "Flat",
  epochSec: now - 30,
  ageSec: 30,
  stampedAt: "2027-01-01T01:00:00Z",
  history: [{ mgdl: 108, epochSec: now - 30, trend: "Flat", ageSec: 30 }],
}))
assert(freshReading.ok, "fresh payload ok")
assertEq(freshReading.epochSec, now - 30, "fresh epoch")
assertEq(freshReading.history.length, 1, "fresh history")
assertEq(context.readingState(freshReading.epochSec, now), "live", "fresh state")
assertEq(context.readingBadgeText(freshReading.mgdl, "mg/dL", freshReading.arrow, "live"), "108 →", "fresh badge")
assertEq(context.readingTitle(108, "108 mg/dL", "→", "live"), "108 mg/dL →", "fresh title")
assertEq(context.readingMeta("Steady", "30s ago", "live", 108), "Steady · 30s ago", "fresh meta")
assertEq(context.readingStatusMessage(108, "108 mg/dL", "30s ago", "live", false, true, ""), "Fetching…", "checking line")
assertEq(context.readingStatusMessage(108, "108 mg/dL", "30s ago", "live", true, false, "err"), "Monitoring paused", "pause line")

assertEq(context.readingTitle(-1, "--", "", "unknown"), "Offline", "failed reading title")
assertEq(context.readingBadgeText(-1, "mg/dL", "", "unknown"), "--", "failed reading badge")
assertEq(
  context.readingTooltip(-1, "--", "", "unknown", "unknown", false, "fetch process failed to start"),
  "Dexcom: offline — fetch process failed to start",
  "failed start tooltip"
)
assert(
  context.readingStatusIsError(-1, "unknown", false, false, "fetch process failed to start"),
  "failed start stays an error"
)
assertEq(
  context.readingStatus(-1, "--", "", -1, "unknown", "unknown", 0, false, false, "fetch process failed to start"),
  "offline, error=fetch process failed to start",
  "failed start status"
)

function pxPerChar(text) {
  return String(text).length * 6
}
function fixedWidth(width) {
  return function() { return width }
}
function axisCandidates(plan) {
  return plan.ticks.filter(function(tick) { return tick.labelWidth > 0 })
}
var axisGap = 6
var axisPlot = 360
// 4:20 in the runtime zone, so the previous local hour is 20 minutes back
// whether or not that zone is a whole number of hours from UTC.
var axisNow = Math.floor(new Date(2026, 0, 15, 4, 20, 0, 0).getTime() / 1000)

var plan4 = context.chartTimeAxis(axisNow, 4, axisPlot, pxPerChar, axisGap)
var hours4 = axisCandidates(plan4)
assert(hours4.length >= 2, "4h window has hour labels")
assertEq(hours4[hours4.length - 1].labeled, false, "hour just before Now is hidden at :20")
assertEq(hours4[hours4.length - 2].labeled, true, "the previous hour still fits")
assert(
  plan4.ticks.some(function(tick) {
    return new Date(tick.epochSec * 1000).getMinutes() !== 0 && !tick.labeled
  }),
  "4h half-hour ticks are marks only"
)

var plan4NarrowType = context.chartTimeAxis(axisNow, 4, axisPlot, function(text) {
  return String(text).length
}, axisGap)
var hours4Tiny = axisCandidates(plan4NarrowType)
assertEq(hours4Tiny[hours4Tiny.length - 1].labeled, true, "the same :20 tick fits when the glyphs are narrow")

var plan4Left = context.chartTimeAxis(axisNow, 4, 200, fixedWidth(90), axisGap)
var hours4Left = axisCandidates(plan4Left)
assertEq(hours4Left[0].labeled, false, "4h label that crosses the left edge is hidden")
assert(
  hours4Left.every(function(tick) {
    return tick.labeled === context.chartLabelFits(tick.x, tick.labelWidth, 200, 90, axisGap)
  }),
  "4h labels follow the measured boxes"
)

function assertWindowUsesWidths(spanHours, plotW) {
  var plan = context.chartTimeAxis(axisNow, spanHours, plotW, fixedWidth(70), axisGap)
  var cadence = axisCandidates(plan)
  assert(cadence.length >= 2, spanHours + "h has more than one clock label")
  assert(cadence.some(function(tick) { return !tick.labeled }), spanHours + "h hides a label that would overlap")
  assert(cadence.some(function(tick) { return tick.labeled }), spanHours + "h keeps a label that fits")
  assert(
    cadence.every(function(tick) {
      return tick.labeled === context.chartLabelFits(tick.x, tick.labelWidth, plotW, 70, axisGap)
    }),
    spanHours + "h placement matches measured widths"
  )
  assert(
    plan.ticks.some(function(tick) { return tick.labelWidth === 0 && !tick.labeled }),
    spanHours + "h does not label every tick"
  )
}
assertWindowUsesWidths(12, 400)
assertWindowUsesWidths(24, 480)

var plan1 = context.chartTimeAxis(axisNow, 1, 400, pxPerChar, axisGap)
assertEq(plan1.leftText, "1h ago", "1h window keeps the left label")
assertEq(plan1.nowText, "now", "1h window keeps Now")
assertEq(plan1.ticks.length, 0, "1h window has no hour ticks")
var plan1Narrow = context.chartTimeAxis(axisNow, 1, 40, pxPerChar, axisGap)
assertEq(plan1Narrow.leftText, "", "1h left label yields when it would cover Now")
assertEq(plan1Narrow.nowText, "now", "Now stays on a narrow 1h chart")

assert(!context.chartLabelFits(340, 48, 360, 24, 6), "label box overlaps Now")
assert(context.chartLabelFits(180, 48, 360, 24, 6), "label box in the middle fits")
assert(!context.chartLabelFits(10, 48, 360, 24, 6), "label box crosses the left edge")

console.log("DexcomModel tests passed")
