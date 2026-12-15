#!/usr/bin/env node
"use strict"

// Local-hour axis checks. Run under TZ=UTC, Asia/Kolkata, Asia/Kathmandu,
// America/St_Johns, and America/New_York.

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
  if (!condition) throw new Error((process.env.TZ || "local") + ": " + message)
}
function assertEq(actual, expected, message) {
  if (actual !== expected) {
    throw new Error(`${process.env.TZ || "local"}: ${message}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`)
  }
}

function localSec(y, m, d, h, min) {
  return Math.floor(new Date(y, m, d, h, min, 0, 0).getTime() / 1000)
}
function fields(sec) {
  const d = new Date(sec * 1000)
  return { h: d.getHours(), min: d.getMinutes(), s: d.getSeconds() }
}
function px(text) {
  return String(text).length * 6
}

const tz = process.env.TZ || ""
assert(tz !== "", "TZ is set")

const afternoon = localSec(2026, 0, 15, 16, 20)
const plan4 = context.chartTimeAxis(afternoon, 4, 360, px, 6)
const epochs = plan4.ticks.map(function(tick) { return tick.epochSec })
assert(epochs.length > 0, "4h window has ticks")
assert(epochs.every(function(sec) { return isFinite(sec) && sec > 0 }), "4h epochs are finite")
assert(epochs.every(function(sec, i) { return i === 0 || sec > epochs[i - 1] }), "4h epochs increase")
assertEq(new Set(epochs).size, epochs.length, "4h epochs are unique")
plan4.ticks.forEach(function(tick) {
  const f = fields(tick.epochSec)
  assert(f.min === 0 || f.min === 30, "4h tick is on a local half hour, got " + f.h + ":" + f.min)
  assertEq(f.s, 0, "4h tick is at zero seconds")
  assertEq(tick.major, f.min === 0, "hour ticks are the major marks")
  if (tick.labeled) assert(f.min === 0, "only local hours are labeled in the 4h window")
})
const hourTicks = plan4.ticks.filter(function(tick) { return fields(tick.epochSec).min === 0 })
assert(hourTicks.length >= 2, "4h window includes local hours")
if (new Date(afternoon * 1000).getTimezoneOffset() % 60 !== 0) {
  assert(hourTicks.some(function(tick) { return tick.epochSec % 3600 !== 0 }), "half-hour offset is not aligned to UTC hours")
}
if (tz === "Asia/Kolkata") {
  assert(hourTicks.every(function(tick) { return tick.epochSec % 3600 === 1800 }), "Kolkata local hours fall at UTC :30")
}
if (tz === "Asia/Kathmandu") {
  assert(hourTicks.every(function(tick) { return tick.epochSec % 3600 === 900 }), "Kathmandu local hours fall at UTC :15")
}
if (tz === "America/St_Johns") {
  assert(hourTicks.every(function(tick) { return tick.epochSec % 3600 === 1800 }), "Newfoundland local hours fall at UTC :30")
}
if (tz === "UTC") {
  assert(hourTicks.every(function(tick) { return tick.epochSec % 3600 === 0 }), "UTC hours stay on the UTC hour")
}

function assertCadence(spanHours, every) {
  const plan = context.chartTimeAxis(afternoon, spanHours, 480, px, 6)
  const seen = {}
  plan.ticks.forEach(function(tick) {
    assert(isFinite(tick.epochSec), spanHours + "h epoch is finite")
    assert(!seen[tick.epochSec], spanHours + "h duplicate epoch")
    seen[tick.epochSec] = true
    const f = fields(tick.epochSec)
    assertEq(f.min, 0, spanHours + "h ticks land on local hours")
    if (tick.labeled) assertEq(f.h % every, 0, spanHours + "h label is on the local step")
    if (f.h % every !== 0) assert(!tick.labeled, spanHours + "h off-step hour is unlabeled")
    if (tick.labelWidth > 0) {
      assertEq(
        tick.labeled,
        context.chartLabelFits(tick.x, tick.labelWidth, 480, plan.nowWidth, 6),
        spanHours + "h label still uses measured widths"
      )
    }
  })
  const labels = plan.ticks.filter(function(tick) { return tick.labeled }).map(function(tick) { return tick.text })
  assert(labels.length >= 1, spanHours + "h draws a label")
  assertEq(new Set(labels).size, labels.length, spanHours + "h labels are not repeated")
}
assertCadence(12, 3)
assertCadence(24, 4)

// Fixed offset, independent of TZ: 09:00 in UTC+5:30 is not a UTC hour.
const kolkata = function() { return 330 }
const utcAfternoon = Math.floor(Date.UTC(2026, 0, 15, 10, 50, 0) / 1000)
const shifted = context.chartTimeAxis(utcAfternoon, 4, 360, px, 6, kolkata)
const shiftedHours = shifted.ticks.filter(function(tick) { return tick.major })
assert(shiftedHours.length >= 2, "offset function produces local hours")
assert(shiftedHours.every(function(tick) { return tick.epochSec % 3600 === 1800 }), "offset function uses +5:30, not the process zone")
assert(shiftedHours.every(function(tick) {
  return context.wallFields(tick.epochSec, kolkata).min === 0
}), "offset function hours are local :00")

if (tz === "America/New_York") {
  const springNow = localSec(2026, 2, 8, 4, 20)
  const spring = context.chartTimeAxis(springNow, 4, 480, px, 6)
  function countAt(plan, h, min) {
    return plan.ticks.filter(function(tick) {
      const f = fields(tick.epochSec)
      return f.h === h && f.min === min
    }).length
  }
  assertEq(countAt(spring, 1, 0), 1, "spring 1:00 exists once")
  assertEq(countAt(spring, 1, 30), 1, "spring 1:30 exists once")
  assertEq(countAt(spring, 2, 0), 0, "spring skips the missing 2:00")
  assertEq(countAt(spring, 2, 30), 0, "spring skips the missing 2:30")
  assertEq(countAt(spring, 3, 0), 1, "spring keeps 3:00")
  assertEq(countAt(spring, 3, 30), 1, "spring keeps 3:30")
  assert(spring.ticks.every(function(tick) { return isFinite(tick.epochSec) }), "spring has no NaN tick")

  const fallNow = localSec(2026, 10, 1, 3, 20)
  const fall = context.chartTimeAxis(fallNow, 4, 480, px, 6)
  assertEq(countAt(fall, 1, 0), 2, "fall keeps both 1:00 instants")
  assertEq(countAt(fall, 1, 30), 2, "fall keeps both 1:30 instants")
  const ones = fall.ticks.filter(function(tick) {
    const f = fields(tick.epochSec)
    return f.h === 1 && f.min === 0
  })
  assertEq(ones[1].epochSec - ones[0].epochSec, 3600, "repeated 1:00 instants are one real hour apart")
  assertEq(ones.filter(function(tick) { return tick.text === "1:00 AM" }).length, 1, "the repeated hour is labeled once")
  assert(fall.ticks.every(function(tick) { return isFinite(tick.epochSec) }), "fall has no NaN tick")
  const fallEpochs = fall.ticks.map(function(tick) { return tick.epochSec })
  assertEq(new Set(fallEpochs).size, fallEpochs.length, "fall epochs are unique")
}

console.log("chart axis " + tz + " passed")
