# Development

Technical notes for working on **failsafe.dexcom**. End-user install and everyday use live in [README.md](README.md).

## Local development install

Clone or symlink this repo into the Omarchy plugins directory:

```sh
# example: symlink from a checkout
ln -sfn /path/to/omarchy-dexcom ~/.config/omarchy/plugins/failsafe.dexcom

omarchy plugin validate ~/.config/omarchy/plugins/failsafe.dexcom
omarchy-shell shell rescanPlugins
omarchy plugin enable failsafe.dexcom --section right
```

`DexcomModel.js` is a QML `.pragma library`. After changing it or singleton registration, run `omarchy restart shell` to reload the shared backend.

## Credentials (dev)

Same file as end users: `~/.config/omarchy/dexcom-share.json` (mode `600`, regular file, not a symlink). Example:

```sh
cp dexcom-share.example.json ~/.config/omarchy/dexcom-share.json
chmod 600 ~/.config/omarchy/dexcom-share.json
```

Optional override:

```sh
omarchy bar set failsafe.dexcom credentialsPath /path/to/creds.json
```

## IPC

```sh
omarchy-shell failsafe.dexcom status
omarchy-shell failsafe.dexcom refresh
omarchy-shell failsafe.dexcom pause
omarchy-shell failsafe.dexcom resume
```

The target is registered when the widget first loads. It can remain registered after removal until the shell restarts, but refresh/resume cannot fetch with no widgets attached.

## Settings reference

Options are stored on the bar entry in `~/.config/omarchy/shell.json`. There is no settings GUI; use `omarchy bar set`:

```sh
omarchy bar set failsafe.dexcom glucoseUnit mmol/L
omarchy bar set failsafe.dexcom glucoseUnit mg/dL

omarchy bar set failsafe.dexcom lowMgdl 70
omarchy bar set failsafe.dexcom highMgdl 180
omarchy bar set failsafe.dexcom urgentLowMgdl 54
omarchy bar set failsafe.dexcom urgentHighMgdl 250

omarchy bar set failsafe.dexcom credentialsPath ~/.config/omarchy/dexcom-share.json
omarchy bar set failsafe.dexcom refreshIntervalSec 60
```

| Key | Default | Notes |
|-----|---------|--------|
| `glucoseUnit` | `mg/dL` | `mg/dL` or `mmol/L` — display only (÷ 18.0156) |
| `lowMgdl` | `70` | Low threshold, always mg/dL |
| `highMgdl` | `180` | High threshold, always mg/dL |
| `urgentLowMgdl` | `54` | Urgent low, always mg/dL |
| `urgentHighMgdl` | `250` | Urgent high, always mg/dL |
| `refreshIntervalSec` | `60` | 30–600 |
| `credentialsPath` | _(empty)_ | Empty → `~/.config/omarchy/dexcom-share.json` |

Rough mmol/L equivalents: 54 → 3.0, 70 → 3.9, 180 → 10.0, 250 → 13.9.

## Tests

No network required. Needs `node` and `python3`; the singleton lifecycle test also needs `qs` (skipped only when unavailable):

```sh
./tests/run.sh
# or:
node tests/test_model.js
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

Covers `DexcomModel.js` (trends, units, payload parsing, range-colored segments), `dexcom_fetch.py` (credentials, normalize, session cache, mocked login/glucose), and the actual Quickshell singleton (shared polling, pause/resume, last-widget cancellation and reattachment). The runtime test uses an isolated synthetic fetch helper, never real credentials or the network.

## Architecture notes

- On Omarchy 4.5, custom bars do not expose host service lookup. `BarWidget.qml` imports the plugin-local `Service.qml` singleton, registered explicitly in `qmldir`; the manifest registers only the bar widget.
- Widgets synchronize settings before attaching and detach on destruction. The shared backend polls only while at least one widget is attached and monitoring is not paused. Removing the final widget cancels an in-flight fetch without changing the pause state.
- A 15-second clock timer rechecks reading age between Share polls, including while paused, and moves the chart window with that clock. The chart's own "now" and hover use that same clock. Because age is recomputed on that tick, a refresh interval up to 600 seconds cannot leave a reading looking live after the 15-minute (900 second) stale threshold, and a younger reading is not marked stale just because the next poll has not run.
- The shell does not open the credentials file. A `FileView` watches it with `preload: false` and never calls `text()` or `reload()`. Changing `credentialsPath` bumps the fetch generation in that same turn, clears the reading, and drops any in-flight fetch or probe. A change to the same path orphans the in-flight fetch immediately and probes again; the reading is cleared only when that probe reports a different tag. `dexcom_fetch.py` reads the file once per check. That byte string is both the HMAC source tag and the login. `--source-tag` uses the same snapshot and reads one stdin line (the path). A glucose fetch reads two lines from one `os.read` of stdin, path then tag, with a single 5 second deadline. It does not log in when the tag line is missing or is not the snapshot. Before the session cache is saved, the file is read again and the cache is skipped if the tag moved. A probe that times out, exits badly, or cannot start `python3` shows that error and tries again after 90 seconds, then 180, up to 30 minutes. A manual refresh tries the probe immediately. Re-attaching, saving the same file, a probe that finds the same account, and resuming after pause all use that same automatic path, so a rejected login is not sent again. Only the Refresh button, R, a middle-click, and the IPC refresh try once while a login is blocked. A fetch whose tag does not match waits 90 seconds, then 180, up to 30 minutes, before another automatic try. A successful fetch clears that wait. A tag change still clears the block. The generation counter only increases. `sourceTag` is an HMAC-SHA256 keyed by `tag.key` (mode `0600`), not a plain SHA-256. Other tags are `missing`, `invalid`, `too_large`, and `unreadable`. A result is applied only when its tag and generation are still current. A fetch whose tag does not match does not become the current account; it asks for a new probe. The password is not passed on argv or in the environment. The path is on the helper's stdin (`--credentials-stdin`), because assigning `Process.environment` fails on Qt 6.8 (`Unable to assign QJSValue to QVariantHash`). Quickshell tests need `qs` 0.3.x.
- The session cache stores that source tag, the account name, and the Dexcom session id. It does not store the password. A different tag deletes the cache instead of reusing the session. The cache file and `tag.key` are mode `0600`; the `omarchy-dexcom` directory is mode `0700`, under `$XDG_CACHE_HOME` or `~/.cache`.
- A failed fetch for the current account keeps the last reading and history, grays the chip, and shows the error. A rejected username or password is not retried automatically until the credentials file changes; other login failures wait 90s, then 180s, then 360s, up to 30 minutes. One invalid session is retried once per process, then the process exits.
- mmol/L display uses 18.0156 mg/dL per mmol/L and rounds to one decimal. Share timestamps are UTC epoch milliseconds (a 10-digit value is already seconds). `WT`, then `ST`, then `DT` are tried; a stamp more than five minutes in the future is skipped. Duplicate epochs collapse to one point.
- Share fetches go through `dexcom_fetch.py` (Python 3 stdlib only). The password stays in the credentials file and is never placed on argv or in the environment. Unexpected exceptions are reported as `Fetch failed` with no traceback.
- Credential and session-cache files use no-follow open checks (owner / mode / size); session cache is written via temp file + atomic replace under `$XDG_CACHE_HOME/omarchy-dexcom/` (or `~/.cache/omarchy-dexcom/`).
- Dexcom's `SessionNotValid` and `SessionIdNotFound` responses invalidate the cached session. The fetcher logs in again and retries once, saving the replacement only after a successful read; unrelated server errors do not trigger reauthentication.
- HTTP responses are size-capped; each exchange also has a wall-clock deadline so a trickling peer cannot leave the service stuck in `checking`.
- Uses the community Dexcom Share publisher API (same class of approach as Nightscout / pydexcom). Dexcom may change or break that API at any time.
- Chart colors follow each historical value’s range (not only the current reading). Share’s `Flat` trend is shown as **Steady**.

## Previews

- Marketplace hero: root `preview.png`
- Extra README shots: `docs/preview-steady.png`, `docs/preview-1h-low.png`

When replacing screenshots, prefer a tight panel crop (optional thin bar strip with the glucose chip) and avoid wallpaper chrome.
