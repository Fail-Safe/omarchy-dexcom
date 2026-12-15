# Dexcom Share for Omarchy (unofficial)

See your, or your loved one’s, **Dexcom Share** CGM readings on your Omarchy desktop bar — live reading, trend arrow, and a simple history chart.

This is a **community project for those with Type 1 diabetes, their caregivers, and/or followers** who already use Dexcom Share. It is **not** made by Dexcom, **not** a medical device, and **not** for treatment decisions.

Best-effort community visibility on the desktop — not a Dexcom product, not affiliated with Dexcom, and not meant to compete with or harm Dexcom in any way.

![Dexcom Share on the Omarchy bar and detail panel](preview.png)

![Another view with a steady reading](docs/preview-steady.png)

![One-hour view when glucose is trending down](docs/preview-1h-low.png)

## Before you start

You need:

1. **Omarchy** already installed and working on your computer
2. A **Dexcom Share** login that can already see the readings in the official Share / Follow apps
3. About five minutes

You do **not** need to be a programmer or even computer savvy to use this!

## Install (three steps)

### 1. Add the plugin

Open a terminal and run:

```sh
omarchy plugin add https://github.com/Fail-Safe/omarchy-dexcom.git --enable
```

That downloads the widget and puts it on your Omarchy bar.

### 2. Create your Share login file

Still in the terminal:

```sh
cp ~/.config/omarchy/plugins/failsafe.dexcom/dexcom-share.example.json ~/.config/omarchy/dexcom-share.json
chmod 600 ~/.config/omarchy/dexcom-share.json
```

Or create it in one step with `install -m 600`:

```sh
install -m 600 ~/.config/omarchy/plugins/failsafe.dexcom/dexcom-share.example.json ~/.config/omarchy/dexcom-share.json
```

Then open this file in any text editor:

`~/.config/omarchy/dexcom-share.json`

It looks like below. Don't feel overwhelmed by the curly braces (sometimes referred to as 'moustaches'). Simply replace the example values that begin with 'your-dexcom-...' with **your Dexcom Share username and password**:

```json
{
  "accountName": "your-dexcom-share-username",
  "password": "your-dexcom-share-password",
  "region": "us"
}
```

- Use the same Share login you use to follow readings
- Set `"region"` to `"us"` if you are in the United States, or `"ous"` if you are outside the US
- Save the file
- Leave the file permissions alone (`chmod 600` keeps it private to you). The file must be a regular file you own, not a symlink, and not readable by anyone else.

### 3. Wait a moment

Within about a minute, the bar should show a glucose number and trend arrow (for example `111 →` or `90 ↓`).

If it still says offline or shows an error, see [Something went wrong?](#something-went-wrong) below.

## How to use it

| Action                         | What it does                              |
| ------------------------------ | ----------------------------------------- |
| **Left-click** the bar reading | Opens the detail panel (chart and ranges) |
| **Middle-click**               | Refreshes now                             |
| **Right-click**                | Pause / resume updates                    |

In the panel you can pick **1h / 4h / 12h / 24h** history. The chart line is green in range, amber when high or low, and red for urgent highs/lows (based on your thresholds).

## Reading freshness

Dexcom Share sends a new reading about every 5 minutes. The newest one counts as current for **15 minutes**.

- **Up to date:** the bar shows the number and trend arrow in the usual range color (green, amber, or red).
- **Older than 15 minutes:** the bar chip turns gray and says `stale`. The panel still shows the last number, labeled `Stale · <age> ago`. Those readings stay on the chart.
- **No timestamp, or a timestamp in the future:** the bar shows `--` and the panel says **Unavailable**. Older readings that did have a real time stay on the chart. The widget does not invent a clock time.

The age is checked about every 15 seconds, even if refresh is set as high as 10 minutes. A reading cannot stay green after it is 15 minutes old, and a newer reading is not marked stale early.

Changing the credentials path clears the reading, trend, and chart immediately, before the new file is checked. A fetch already running for the previous path is dropped and cannot update the display. Changing the account inside the same file drops that fetch too. The reading stays up until a check of the file shows a different account. The helper reads the file once and will not log in if those bytes are not the account the panel asked for. Saving the same account again does not clear the reading. If a fetch fails for the same account, the last reading and chart stay up, the chip turns gray, and the panel shows the error. If the credentials check itself cannot run, the panel says so and tries again, waiting longer each time, up to 30 minutes. Middle-click, Refresh, or R tries again immediately.

The desktop shell never reads the password. A small helper reads the private credentials file and Share responses. The shell only receives a source tag and glucose readings. The password is not put on the command line or in the environment; the helper is told the file path on its standard input. Share requests go to Dexcom over HTTPS and are not followed off HTTPS.

**What leaves this computer.** Glucose requests go to Dexcom Share (`share2.dexcom.com` or `shareous1.dexcom.com`) over HTTPS. The username and password are sent only to Dexcom, inside that helper. They are not shown in the panel.

**What is stored.** The credentials file stays on this computer, mode `600`. A private cache holds a Dexcom session id, the account name, and a source tag. It does not hold the password. The tag is an HMAC that cannot be checked without a `0600` key in that cache.

**Login retries.** A wrong username or password is sent once. Further automatic fetches pause until the credentials file changes, so the account is not locked by retries. Opening the panel does not try again. You can still middle-click the widget, press Refresh or R in the panel, or run `omarchy-shell failsafe.dexcom refresh`, to try once. Other login failures wait 90 seconds, then 180, then 360, up to 30 minutes. A successful fetch clears that wait. `python3` must be installed.

## Common settings

There is no settings window yet. Change options with a short terminal command.

**Show mmol/L instead of mg/dL** (common outside the US):

```sh
omarchy bar set failsafe.dexcom glucoseUnit mmol/L
```

Switch back:

```sh
omarchy bar set failsafe.dexcom glucoseUnit mg/dL
```

**How often it refreshes** (seconds; default is 60):

```sh
omarchy bar set failsafe.dexcom refreshIntervalSec 60
```

Thresholds (low / high colors on the chart) are also adjustable; details are in [DEVELOPMENT.md](DEVELOPMENT.md).

## Update

```sh
omarchy plugin update failsafe.dexcom
```

## Remove

```sh
omarchy plugin remove failsafe.dexcom --yes
```

## Something went wrong?

**Bar shows offline / error**

- Confirm Share works in the official Follow / Share app with the **same** username and password
- Re-check `~/.config/omarchy/dexcom-share.json` for typos, and that `region` is `us` or `ous`
- Make sure you replaced the placeholder username/password text
- Wait one refresh cycle, or middle-click the widget to refresh now

**I don’t see the widget on the bar**

```sh
omarchy plugin enable failsafe.dexcom --section right
```

**I use mmol/L but numbers still look like mg/dL**

Run the `glucoseUnit mmol/L` command in [Common settings](#common-settings) again.

## Important safety note

**Not a medical device.** For informational monitoring only — do **not** use this for treatment decisions. Readings can be delayed or missing. Always follow your clinician’s guidance and your CGM / pump’s own alerts.

**Not affiliated with Dexcom, Inc.** Dexcom® and Dexcom Share® are trademarks of their respective owners.

## For developers

Local install, tests, full settings list, and technical notes: **[DEVELOPMENT.md](DEVELOPMENT.md)**

## License

MIT
