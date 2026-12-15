#!/usr/bin/env python3
"""Exercise the production singleton in Quickshell without credentials or network."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("qs"), "Quickshell is not installed")
class ServiceLifecycleTests(unittest.TestCase):
    def test_shared_polling_and_last_widget_teardown(self):
        qml = '''import QtQuick
import Quickshell
import Quickshell.Io
import PLUGIN as Dexcom
ShellRoot {
    id: root
    readonly property var service: Dexcom.Service
    property var first: null
    property var second: null
    property int stage: 0
    property int ticks: 0
    property string lastStamp: ""
    FileView { id: counts; path: COUNTS; blockAllReads: true }
    Component {
        id: consumer
        QtObject {
            readonly property var service: Dexcom.Service
            Component.onCompleted: service.attachWidget()
            Component.onDestruction: if (service) service.detachWidget()
        }
    }
    function verify(condition, message) {
        if (!condition) throw new Error("stage " + stage + ": " + message)
    }
    function advance() { stage++; ticks = 0 }
    function started() {
        counts.reload()
        return JSON.parse(counts.text()).started
    }
    function payloadReady(number) {
        return !service.checking && service.stampedAt === "fixture-" + number
    }
    function finished() {
        counts.reload()
        return JSON.parse(counts.text()).finished
    }
    property string swapTarget: ""
    property string swapDone: ""
    Process {
        id: helperSwap
        onExited: root.swapDone = root.swapTarget
    }
    function swapHelper(target, source) {
        root.swapTarget = target
        helperSwap.command = ["cp", source, HELPERPATH]
        helperSwap.running = true
    }
    Component.onCompleted: {
        service.settings = {glucoseUnit: "mmol/L", refreshIntervalSec: 600}
        service.refresh()
        service.setPaused(true)
        service.setPaused(false)
    }
    Timer {
        interval: 50; repeat: true; running: true
        onTriggered: {
            root.ticks++
            try {
                verify(ticks < 400, "transition timed out")
                switch (stage) {
                case 0:
                    if (ticks < 6) return
                    verify(started() === 0, "fetch without consumers")
                    first = consumer.createObject(root)
                    second = consumer.createObject(root)
                    verify(first.service === second.service, "backend not shared")
                    verify(service.attachedWidgets === 2, "two consumers not attached")
                    advance(); break
                case 1:
                    if (!payloadReady(1)) return
                    verify(started() === 1, "duplicate initial fetch")
                    verify(first.service.badgeText === "5.0 →", "badge/unit/trend mismatch")
                    verify(second.service.history.length === 2, "second consumer lacks history")
                    verify(first.service.history[0].mgdl === 95
                        && first.service.history[1].mgdl === 90, "history payload mismatch")
                    first.service.setPaused(true)
                    verify(second.service.paused, "pause not shared")
                    second.service.setChartHours(12)
                    verify(first.service.chartHours === 12, "chart range not shared")
                    first.destroy(); first = null
                    advance(); break
                case 2:
                    if (service.attachedWidgets !== 1) return
                    second.service.setPaused(false)
                    second.service.refresh()
                    advance(); break
                case 3:
                    if (!payloadReady(2)) return
                    verify(started() === 2, "remaining consumer cannot refresh exactly once")
                    second.destroy(); second = null
                    advance(); break
                case 4:
                    if (service.attachedWidgets !== 0) return
                    service.refresh()
                    advance(); break
                case 5:
                    if (ticks < 6) return
                    verify(started() === 2, "fetch after last consumer detached")
                    service.setPaused(true)
                    first = consumer.createObject(root)
                    advance(); break
                case 6:
                    if (ticks < 6) return
                    verify(started() === 2 && service.paused, "paused attachment fetched")
                    service.setPaused(false)
                    advance(); break
                case 7:
                    if (!payloadReady(3)) return
                    verify(started() === 3, "resume did not fetch exactly once")
                    lastStamp = service.stampedAt
                    first.service.refresh()
                    advance(); break
                case 8:
                    if (started() !== 4) return
                    verify(service.checking, "delayed fetch not in flight")
                    first.destroy(); first = null
                    advance(); break
                case 9:
                    if (service.attachedWidgets !== 0 || service.checking || ticks < 25) return
                    verify(started() === 4, "cancellation scheduled an unowned fetch")
                    verify(service.stampedAt === lastStamp, "canceled result was applied")
                    verify(!service.paused, "detach changed user pause state")
                    first = consumer.createObject(root)
                    advance(); break
                case 10:
                    if (!payloadReady(5)) return
                    verify(started() === 5, "reattachment failed to restart polling")
                    verify(first.service.badgeText === "5.0 →", "reattachment lost payload")
                    first.destroy(); first = null
                    advance(); break
                case 11:
                    if (service.attachedWidgets !== 0 || ticks < 6) return
                    verify(started() === 5, "unexpected final fetch")
                    swapHelper("bad", BADHELPER)
                    advance(); break
                case 12:
                    if (root.swapDone !== "bad") return
                    first = consumer.createObject(root)
                    advance(); break
                case 13:
                    if (ticks < 8) return
                    verify(!service.checking, "failed process start left checking stuck")
                    verify(service.lastError === "fetch process failed to start",
                        "failed start error mismatch: " + service.lastError)
                    verify(service.mgdl === 90 && service.history.length === 2,
                        "failed start cleared history")
                    verify(service.displayLevel === "unknown", "failed start still looks live")
                    verify(service.stampedAt === "fixture-5", "failed start dropped the last stamp")
                    verify(first.service.status().indexOf("fetch process failed to start") >= 0,
                        "failed start status does not show the error")
                    verify(started() === 5, "failed start counted as fetch")
                    swapHelper("good", GOODHELPER)
                    advance(); break
                case 14:
                    if (root.swapDone !== "good") return
                    service.refresh()
                    advance(); break
                case 15:
                    if (!payloadReady(6)) return
                    verify(started() === 6, "recovery fetch mismatch")
                    verify(first.service.badgeText === "5.0 →", "recovery lost payload")
                    swapHelper("slow", SLOWHELPER)
                    advance(); break
                case 16:
                    if (root.swapDone !== "slow") return
                    service.fetchWatchdogMs = 300
                    service.refresh()
                    advance(); break
                case 17:
                    if (service.checking || started() !== 7) return
                    verify(service.lastError === "fetch timed out",
                        "watchdog error mismatch: " + service.lastError)
                    service.fetchWatchdogMs = 240000
                    swapHelper("good", GOODHELPER)
                    advance(); break
                case 18:
                    if (root.swapDone !== "good") return
                    service.refresh()
                    advance(); break
                case 19:
                    if (!payloadReady(8)) return
                    verify(started() === 8 && finished() === 6, "post-watchdog fetch mismatch")
                    verify(first.service.badgeText === "5.0 →", "post-watchdog lost payload")
                    first.destroy(); first = null
                    advance(); break
                case 20:
                    if (service.attachedWidgets !== 0 || ticks < 6) return
                    verify(started() === 8, "unexpected fetch after teardown")
                    console.warn("DEXCOM_LIFECYCLE_PASSED")
                    stop(); Qt.quit()
                }
            } catch (error) {
                console.error("DEXCOM_LIFECYCLE_FAILED: " + error)
                stop(); Qt.quit()
            }
        }
    }
}
'''
        with tempfile.TemporaryDirectory(prefix="dexcom-qml-") as tmp:
            directory = Path(tmp)
            counts = directory / "counts.json"
            counts.write_text(json.dumps({"started": 0, "finished": 0}))
            bin_dir = directory / "bin"
            bin_dir.mkdir()
            helper = bin_dir / "python3"
            helper.write_text("#!" + sys.executable + "\n" + '''import json, os, sys, time
from pathlib import Path
if "--source-tag" in sys.argv:
    print('{"ok":true,"sourceTag":"fixture"}')
    raise SystemExit(0)
path = Path(os.environ["DEXCOM_TEST_COUNTS"])
counts = json.loads(path.read_text())
counts["started"] += 1
invocation = counts["started"]
def save():
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(counts))
    pending.replace(path)
save()
time.sleep(1 if invocation == 4 else 0.2)
now = int(time.time())
counts["finished"] += 1
save()
print(json.dumps({"ok": True, "mgdl": 90, "trend": "Flat", "ageSec": 0,
    "epochSec": now, "sourceTag": "fixture", "stampedAt": "fixture-" + str(invocation), "history": [
        {"epochSec": now - 300, "mgdl": 95}, {"epochSec": now, "mgdl": 90}]}))
''')
            helper.chmod(0o700)
            good = directory / "python3.good"
            good.write_text(helper.read_text())
            good.chmod(0o700)
            bad = directory / "python3.bad"
            bad.write_text("#!/dexcom-missing-interpreter\nprint('unreachable')\n")
            bad.chmod(0o700)
            slow = directory / "python3.slow"
            slow.write_text(helper.read_text().replace(
                "time.sleep(1 if invocation == 4 else 0.2)", "time.sleep(5)"))
            slow.chmod(0o700)
            config = directory / "shell.qml"
            config.write_text(qml.replace("PLUGIN", json.dumps(ROOT.as_uri()))
                              .replace("COUNTS", json.dumps(str(counts)))
                              .replace("HELPERPATH", json.dumps(str(helper)))
                              .replace("GOODHELPER", json.dumps(str(good)))
                              .replace("BADHELPER", json.dumps(str(bad)))
                              .replace("SLOWHELPER", json.dumps(str(slow))))
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
                   "QT_QUICK_BACKEND": "software", "QT_QPA_PLATFORMTHEME": "",
                   "WLR_BACKENDS": "headless",
                   "XDG_RUNTIME_DIR": tmp, "XDG_CACHE_HOME": tmp,
                   "XDG_STATE_HOME": tmp, "DEXCOM_TEST_COUNTS": str(counts),
                   "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
            try:
                result = subprocess.run([shutil.which("qs"), "-p", str(config)],
                                        capture_output=True, text=True, timeout=90, env=env)
            except subprocess.TimeoutExpired as exc:
                self.fail(f"Quickshell timed out: {exc.stdout!r} {exc.stderr!r}")
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("DEXCOM_LIFECYCLE_PASSED", output)
            self.assertNotIn("DEXCOM_LIFECYCLE_FAILED", output)
            self.assertEqual(json.loads(counts.read_text()), {"started": 8, "finished": 6})

    def test_old_and_unknown_timestamps_are_not_live(self):
        qml = r'''import QtQuick
import Quickshell
import Quickshell.Io
import PLUGIN as Dexcom
ShellRoot {
    id: root
    readonly property var service: Dexcom.Service
    property var widget: null
    property int stage: 0
    property int ticks: 0
    FileView { id: counts; path: COUNTS; blockAllReads: true }
    Component {
        id: consumer
        QtObject {
            readonly property var service: Dexcom.Service
            Component.onCompleted: service.attachWidget()
            Component.onDestruction: if (service) service.detachWidget()
        }
    }
    function verify(condition, message) {
        if (!condition) throw new Error("stage " + stage + ": " + message)
    }
    function started() {
        counts.reload()
        return JSON.parse(counts.text()).started
    }
    Component.onCompleted: {
        service.settings = {glucoseUnit: "mg/dL", refreshIntervalSec: 600}
        widget = consumer.createObject(root)
    }
    Timer {
        interval: 50; repeat: true; running: true
        onTriggered: {
            root.ticks++
            try {
                verify(ticks < 400, "transition timed out")
                switch (stage) {
                case 0:
                    if (service.checking || service.readingState !== "stale") return
                    verify(service.history.length === 2, "old history dropped")
                    verify(service.history[0].mgdl === 130 && service.history[1].mgdl === 140,
                        "old history values")
                    verify(service.epochSec === service.history[1].epochSec, "epoch was rewritten")
                    verify(service.ageSec >= 900, "old reading age " + service.ageSec)
                    verify(service.mgdl === 140, "stale value discarded")
                    verify(service.badgeText === "stale", "old badge " + service.badgeText)
                    verify(service.displayLevel === "unknown", "old reading still health-colored")
                    verify(service.status().indexOf("stale") >= 0, "status " + service.status())
                    service.refresh()
                    stage++; ticks = 0; break
                case 1:
                    if (service.checking || started() !== 2 || service.readingState !== "unknown") return
                    verify(service.badgeText === "--", "unknown badge " + service.badgeText)
                    verify(service.epochSec === -1, "unknown epoch " + service.epochSec)
                    verify(service.ageSec === -1, "unknown age " + service.ageSec)
                    verify(service.stampedAt === "", "unknown stampedAt " + service.stampedAt)
                    verify(service.history.length === 0, "unknown timestamp was plotted")
                    verify(service.mgdl === 119, "unknown value cleared like a failed start")
                    verify(service.status().indexOf("unavailable") >= 0, "status " + service.status())
                    verify(service.status().indexOf("ago") < 0, "unknown status invented an age")
                    service.refresh()
                    stage++; ticks = 0; break
                case 2:
                    if (service.checking || started() !== 3 || service.readingState !== "live") return
                    verify(service.badgeText === "108 →", "fresh badge " + service.badgeText)
                    verify(service.displayLevel === "ok", "fresh level " + service.displayLevel)
                    verify(service.history.length === 1 && service.history[0].mgdl === 108, "fresh history")
                    verify(started() === 3, "fresh fetch count")
                    service.clockSec = service.epochSec + 900
                    verify(service.readingState === "stale", "clock did not make the reading stale")
                    verify(service.badgeText === "stale", "aged badge " + service.badgeText)
                    verify(service.history.length === 1, "aging cleared history")
                    verify(started() === 3, "aging fetched again")
                    service.clockSec = service.epochSec + 30
                    verify(service.readingState === "live", "reading did not become live again")
                    verify(service.badgeText === "108 →", "restored badge " + service.badgeText)
                    console.warn("DEXCOM_FRESHNESS_PASSED")
                    stop(); Qt.quit()
                }
            } catch (error) {
                console.error("DEXCOM_FRESHNESS_FAILED: " + error)
                stop(); Qt.quit()
            }
        }
    }
}
'''
        with tempfile.TemporaryDirectory(prefix="dexcom-fresh-") as tmp:
            directory = Path(tmp)
            counts = directory / "counts.json"
            counts.write_text(json.dumps({"started": 0}))
            bin_dir = directory / "bin"
            bin_dir.mkdir()
            helper = bin_dir / "python3"
            helper.write_text("#!" + sys.executable + "\n" + r'''import json, os, sys, time
from pathlib import Path
if "--source-tag" in sys.argv:
    print('{"ok":true,"sourceTag":"fixture"}')
    raise SystemExit(0)
path = Path(os.environ["DEXCOM_TEST_COUNTS"])
counts = json.loads(path.read_text())
counts["started"] += 1
invocation = counts["started"]
pending = path.with_suffix(".tmp")
pending.write_text(json.dumps(counts))
pending.replace(path)
time.sleep(0.2)
now = int(time.time())
if invocation == 1:
    latest = now - 3600
    earlier = now - 7200
    payload = {"ok": True, "mgdl": 140, "trend": "SingleUp", "ageSec": now - latest,
        "epochSec": latest, "sourceTag": "fixture", "stampedAt": "fixture-stale", "history": [
            {"epochSec": earlier, "mgdl": 130, "trend": "Flat", "ageSec": now - earlier},
            {"epochSec": latest, "mgdl": 140, "trend": "SingleUp", "ageSec": now - latest}]}
elif invocation == 2:
    payload = {"ok": True, "mgdl": 119, "trend": "Flat", "ageSec": -1,
        "epochSec": None, "sourceTag": "fixture", "stampedAt": "", "history": []}
else:
    latest = now - 30
    payload = {"ok": True, "mgdl": 108, "trend": "Flat", "ageSec": 30,
        "epochSec": latest, "sourceTag": "fixture", "stampedAt": "fixture-fresh", "history": [
            {"epochSec": latest, "mgdl": 108, "trend": "Flat", "ageSec": 30}]}
print(json.dumps(payload))
''')
            helper.chmod(0o700)
            config = directory / "shell.qml"
            config.write_text(qml.replace("PLUGIN", json.dumps(ROOT.as_uri()))
                              .replace("COUNTS", json.dumps(str(counts))))
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
                   "QT_QUICK_BACKEND": "software", "QT_QPA_PLATFORMTHEME": "",
                   "WLR_BACKENDS": "headless",
                   "XDG_RUNTIME_DIR": tmp, "XDG_CACHE_HOME": tmp,
                   "XDG_STATE_HOME": tmp, "DEXCOM_TEST_COUNTS": str(counts),
                   "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
            try:
                result = subprocess.run([shutil.which("qs"), "-p", str(config)],
                                        capture_output=True, text=True, timeout=30, env=env)
            except subprocess.TimeoutExpired as exc:
                self.fail(f"Quickshell timed out: {exc.stdout!r} {exc.stderr!r}")
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("DEXCOM_FRESHNESS_PASSED", output)
            self.assertNotIn("DEXCOM_FRESHNESS_FAILED", output)
            self.assertEqual(json.loads(counts.read_text())["started"], 3)

    def test_source_change_discards_late_results(self):
        qml = r'''import QtQuick
import Quickshell
import Quickshell.Io
import PLUGIN as Dexcom
ShellRoot {
    id: root
    readonly property var service: Dexcom.Service
    readonly property string pathA: PATHA
    readonly property string pathB: PATHB
    readonly property string pathC: PATHC
    readonly property string pathD: PATHD
    readonly property string pathE: PATHE
    readonly property string pathF: PATHF
    property var widget: null
    property int stage: 0
    property int ticks: 0
    property int mark: 0
    property bool leakedStamp: false
    property bool leakedError: false
    property string forbiddenStamp: ""
    FileView { id: counts; path: COUNTS; blockAllReads: true }
    Component {
        id: consumer
        QtObject {
            readonly property var service: Dexcom.Service
            Component.onCompleted: service.attachWidget()
            Component.onDestruction: if (service) service.detachWidget()
        }
    }
    function verify(condition, message) {
        if (!condition) throw new Error("stage " + stage + ": " + message)
    }
    function started() {
        counts.reload()
        return JSON.parse(counts.text()).started
    }
    function usePath(path) {
        service.settings = {glucoseUnit: "mg/dL", refreshIntervalSec: 600, credentialsPath: path}
    }
    Component.onCompleted: {
        usePath(pathA)
        widget = consumer.createObject(root)
    }
    Timer {
        interval: 50; repeat: true; running: true
        onTriggered: {
            root.ticks++
            try {
                verify(ticks < 500, "transition timed out")
                if (root.forbiddenStamp !== "" && service.stampedAt === root.forbiddenStamp)
                    root.leakedStamp = true
                if (service.lastError.indexOf("old-account-error") >= 0)
                    root.leakedError = true
                switch (stage) {
                case 0:
                    if (service.checking || service.stampedAt !== pathA) return
                    verify(service.mgdl === 120 && service.history.length === 1, "initial reading")
                    service.refresh()
                    stage++; ticks = 0; break
                case 1:
                    if (!(started() >= 2 && service.checking)) return
                    usePath(pathB)
                    stage++; ticks = 0; break
                case 2:
                    if (service.stampedAt === pathA) return
                    verify(service.mgdl === -1 && service.epochSec === -1, "old reading not cleared")
                    verify(service.history.length === 0 && service.stampedAt === "", "old chart not cleared")
                    verify(service.lastError === "", "old error not cleared")
                    forbiddenStamp = pathA
                    leakedStamp = false
                    stage++; ticks = 0; break
                case 3:
                    if (service.checking || service.stampedAt !== pathB) return
                    verify(!leakedStamp, "late result from the old source was applied")
                    verify(service.history.length === 1 && service.mgdl === 120, "new source reading")
                    verify(service.lastError === "", "stale error on new source")
                    usePath(pathE)
                    stage++; ticks = 0; break
                case 4:
                    if (!(service.checking && service.trackedPath === pathE)) return
                    leakedError = false
                    usePath(pathC)
                    stage++; ticks = 0; break
                case 5:
                    if (service.checking || service.stampedAt !== pathC) return
                    verify(!leakedError, "late error from the old source was applied")
                    verify(service.lastError === "" && service.history.length === 1, "new source after error")
                    mark = started()
                    usePath(pathC)
                    stage++; ticks = 0; break
                case 6:
                    if (ticks < 8) return
                    verify(started() === mark, "re-saving the same path fetched again")
                    verify(service.stampedAt === pathC && service.mgdl === 120, "re-save wiped the reading")
                    service.setPaused(true)
                    mark = started()
                    usePath(pathD)
                    stage++; ticks = 0; break
                case 7:
                    if (service.mgdl !== -1 || service.history.length !== 0) {
                        verify(ticks < 40, "paused source change kept the old account")
                        return
                    }
                    verify(started() === mark, "paused source change fetched")
                    verify(service.paused && service.stampedAt === "" && service.lastError === "",
                        "paused change applied a result")
                    service.setPaused(false)
                    stage++; ticks = 0; break
                case 8:
                    if (service.checking || service.stampedAt !== pathD) return
                    verify(service.history.length === 1, "resume did not load the new source")
                    service.refresh()
                    stage++; ticks = 0; break
                case 9:
                    if (!service.checking) return
                    usePath(pathE)
                    usePath(pathF)
                    stage++; ticks = 0; break
                case 10:
                    if (service.checking || service.stampedAt !== pathF) return
                    verify(service.lastError.indexOf("old-account-error") < 0, "rapid edit kept the old error")
                    verify(service.history.length === 1 && service.mgdl === 120, "rapid edit final source")
                    console.warn("DEXCOM_SOURCE_PASSED")
                    stop(); Qt.quit()
                }
            } catch (error) {
                console.error("DEXCOM_SOURCE_FAILED: " + error)
                stop(); Qt.quit()
            }
        }
    }
}
'''
        with tempfile.TemporaryDirectory(prefix="dexcom-source-") as tmp:
            directory = Path(tmp)
            counts = directory / "counts.json"
            counts.write_text(json.dumps({"started": 0}))
            paths = {}
            for name in ("a", "b", "c", "d", "e", "f"):
                account = "error-source" if name == "e" else f"account-{name}@example.com"
                path = directory / f"{account}.json"
                path.write_text(json.dumps({
                    "accountName": account,
                    "password": f"secret-{name}-password",
                    "region": "us",
                }))
                paths[name] = path
            bin_dir = directory / "bin"
            bin_dir.mkdir()
            helper = bin_dir / "python3"
            helper.write_text("#!" + sys.executable + "\n" + r'''import json, os, sys, time
from pathlib import Path

def creds_path():
    if "--credentials" in sys.argv:
        return sys.argv[sys.argv.index("--credentials") + 1]
    return os.environ.get("DEXCOM_SHARE_CREDENTIALS", "")

def source_tag(file_path):
    try:
        data = json.loads(Path(file_path).read_text())
        return str(data.get("accountName") or "invalid")
    except Exception:
        return "missing"

creds = creds_path()
tag = source_tag(creds)
if "--source-tag" in sys.argv:
    print(json.dumps({"ok": True, "sourceTag": tag}))
    raise SystemExit(0)
path = Path(os.environ["DEXCOM_TEST_COUNTS"])
counts = json.loads(path.read_text())
counts["started"] += 1
counts["lastCreds"] = creds
pending = path.with_suffix(".tmp")
pending.write_text(json.dumps(counts))
pending.replace(path)
time.sleep(0.35)
now = int(time.time())
if tag == "error-source" or "error-source" in creds:
    print(json.dumps({"ok": False, "error": "old-account-error", "sourceTag": tag}))
else:
    print(json.dumps({"ok": True, "mgdl": 120, "trend": "Flat", "ageSec": 0,
        "epochSec": now, "sourceTag": tag, "stampedAt": creds, "history": [
            {"epochSec": now, "mgdl": 120, "trend": "Flat", "ageSec": 0}]}))
''')
            helper.chmod(0o700)
            config = directory / "shell.qml"
            config.write_text(
                qml.replace("PLUGIN", json.dumps(ROOT.as_uri()))
                .replace("COUNTS", json.dumps(str(counts)))
                .replace("PATHA", json.dumps(str(paths["a"])))
                .replace("PATHB", json.dumps(str(paths["b"])))
                .replace("PATHC", json.dumps(str(paths["c"])))
                .replace("PATHD", json.dumps(str(paths["d"])))
                .replace("PATHE", json.dumps(str(paths["e"])))
                .replace("PATHF", json.dumps(str(paths["f"])))
            )
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
                   "QT_QUICK_BACKEND": "software", "QT_QPA_PLATFORMTHEME": "",
                   "WLR_BACKENDS": "headless",
                   "XDG_RUNTIME_DIR": tmp, "XDG_CACHE_HOME": tmp,
                   "XDG_STATE_HOME": tmp, "DEXCOM_TEST_COUNTS": str(counts),
                   "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
            try:
                result = subprocess.run([shutil.which("qs"), "-p", str(config)],
                                        capture_output=True, text=True, timeout=45, env=env)
            except subprocess.TimeoutExpired as exc:
                self.fail(f"Quickshell timed out: {exc.stdout!r} {exc.stderr!r}")
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 0, output)
            self.assertIn("DEXCOM_SOURCE_PASSED", output)
            self.assertNotIn("DEXCOM_SOURCE_FAILED", output)
