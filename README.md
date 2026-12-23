# Codex Credit Monitor for Windows + WSL

Codex Credit Monitor is a small Windows desktop app that shows your Codex plan
usage, credit allocation, or USD budget, how quickly you are using it, and when
the current window resets. It refreshes when it opens and then every 15 minutes.
If the token file is unavailable, it retries every 2 minutes until it can read
the login again, including when the selected WSL distribution is stopped.

![Usage over time in Work mode, with recorded credit usage in blue, the working-time guide in green, and a dotted blue forecast through the reset](docs/images/usage-monitor.png)

*Work mode in version 1.0.0 shows a Safe pace. The account has used 46.6% of its
credits with 66.5% of the period’s working time elapsed.*

## Before you start

You need:

- Windows with [Python 3.12 or later](https://www.python.org/downloads/windows/)
  installed. During installation, select **Add Python to PATH**.
- A ChatGPT account with Codex access.
- A current Codex login. If you normally use Codex in WSL, open your WSL
  terminal and run `codex login` first.

## Get the app

This repository currently distributes the monitor as Python source rather than
as a prebuilt installer or `.exe` file. Download the complete project folder in
one of these ways:

- On the [GitHub repository](https://github.com/Knarkoffer/codex-credit-monitor-windows),
  select **Code**, then **Download ZIP**, and extract the ZIP to a permanent
  folder.
- Or clone it with Git:

  ```powershell
  git clone https://github.com/Knarkoffer/codex-credit-monitor-windows.git
  cd codex-credit-monitor-windows
  ```

Keep the source folder and both `Launch Codex Credit Monitor` files together.
The launcher runs the app from that folder.

## Start the monitor

Double-click **`Launch Codex Credit Monitor.vbs`** in this folder. It opens the
monitor without leaving a command window on screen.

On the first launch, the launcher creates a private `.venv` Python environment
inside the project folder and installs the app and its dependencies there. This
can take a minute or two; later launches open directly. Neither `.venv` nor the
temporary `build` folder belongs in the download: the launcher recreates what it
needs from the tracked source files. If Windows asks whether to allow the script
to run, allow it only when you obtained this folder from a source you trust.

Minimizing the monitor hides its window and leaves a tray icon in the Windows
notification area near the clock. Double-click the icon or choose **Open** from
its menu to restore the window. Hover over the icon to see rounded usage.
When both limits are available, `5% D / 76% W` means 5% of the five-hour
limit and 76% of the weekly limit used. A single allowance shows one
percentage. Choose **Quit** from the tray menu, the app's Quit
button, or the window's close button to stop the monitor.

The first time it is minimized during each run, the monitor shows a notification
explaining where to find the icon. Windows may put new icons behind the **^**
button in the notification area.

Only one monitor can run at a time. Starting it again restores and focuses the
existing monitor instead of opening another copy.

The current application version appears at the bottom of the monitor. The
launcher runs the current source from the local project folder, using
[`VERSION`](VERSION) for the displayed version. Version changes do not require
a package download; setup installs dependencies only when they are missing. See
[`CHANGELOG.md`](CHANGELOG.md) for the changes in each version.

Select **About** beside the version or in the tray menu to see the application
version, developer credit, and a link to the GitHub repository.

### Manual setup and start

If you prefer PowerShell, or need to see installation errors, run these commands
from the extracted or cloned project folder:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe -m codex_credit_monitor_windows
```

The generated `build` directory is only temporary packaging output. The app
does not run from it, so it can be deleted and is intentionally excluded from
Git.

## Set it up

Select **Settings** in the monitor after it opens.

- Set your time zone with an IANA name, such as `Europe/Stockholm` or
  `America/New_York`.
- Choose **Personal** or **Work** under **Usage mode**. Personal spreads your
  usage pace evenly across the full reset period, including evenings and
  weekends, with no working hours to configure. Work counts Monday through
  Friday within your chosen working hours.
- In Work mode, choose when your working day starts and ends.
- Leave **Codex login source** set to **Automatic** to prefer a native Windows
  login and otherwise use Windows' default WSL distribution. To use a different
  WSL distribution, choose the one where you ran `codex login`.
- Enable notifications if you want Windows to alert you when your usage is
  critically ahead of your selected pace.

On the first launch, the monitor defaults to Work if the Windows computer is
joined to a domain, and Personal otherwise. If domain membership cannot be
determined, it uses Personal. This initial choice is saved immediately; later
launches use your saved mode even if domain membership changes. You can change
the mode in Settings at any time. Existing settings are preserved, including
Work mode for settings saved before the mode selector was added.

Either mode works with either account type. Switching modes
updates the current period's pace and graph immediately, keeps your saved
working hours and usage history, and applies to future periods. Completed
periods retain their saved mode. Switching itself does not send an alert.

The monitor displays **Usage mode** alongside **Plan**. On each refresh, it
checks the plan in the usage response, then the Codex login. If neither
identifies the plan, it displays **Unknown**. Personal and Work control pacing.

When a plan such as Plus or Pro reports both five-hour and weekly limits,
the summary shows each percentage used and its local reset time. For example,
30% left appears as 70% used. Amber shows five-hour usage and blue shows
weekly usage. Each solid line ends at a dot marking the latest reading.
A dotted line in the same color shows the forecast.

The horizontal axis shows the percentage of each limit's own period that
has elapsed. The vertical axis shows the percentage used. For example, halfway
through a five-hour period and a quarter of the way through a week, the amber
marker sits at 50% across the graph and the blue marker at 25%. Each line
starts at its first reading and resets independently. The green diagonal
shows even consumption over calendar time. Above it, usage is ahead of that
pace. Below it, usage is behind.

Usage pace, the expiry forecast, and alerts follow the longest available limit.
For five-hour and weekly limits, they follow the weekly limit.
**Graph limit** chooses which limit's periods are listed in **Usage window**.
The shorter limit is selected initially. Use **Usage window** to inspect a
current or earlier period for that limit.
Switching between current limits keeps the same graph. For an earlier
period, the graph shows both limits as of that period's last refresh.

Enterprise `ent26` accounts with an individual spending limit show **Budget
used (USD)** and **Budget left (USD)**. Credit allocations show **Credits
spent** and **Credits left**. Both include the reset time.

An explicit USD or credit unit on the individual limit takes precedence over
the plan. The monitor never converts amounts between credits and dollars.
When the unit changes, the graph starts a separate usage window and the
forecast waits for fresh readings. Older windows keep their recorded units.

The monitor prefers a native Windows Codex login at
`%USERPROFILE%\.codex\auth.json`. Otherwise, it reads the login from the selected
WSL distribution. It never changes either login.

## Usage status

The header normally shows Safe, On pace, Ahead, or Critically ahead based on
your usage relative to the selected schedule. At 100% usage or above,
**Allowance exhausted** takes priority over pace. This refers to the monitored
credits, USD budget, or plan allowance.

**At risk** appears in orange with a warning symbol instead of Safe or On pace
when the expiry forecast predicts running out more than 5% of the full allowance
period before renewal (about 8 hours for a week or 1½ days for a 30-day period).
This margin uses calendar time in both Personal and Work modes. Within the
margin, the normal pace status remains and the expiry forecast still appears
below it. Ahead and Critically ahead keep their existing warnings.

Once the reset time passes, **Period ended** replaces the previous status and
asks you to refresh for the new allowance. Stale readings and refresh errors
remain explained below the details; they do not confirm your current balance.

## Usage forecast

A red **Expiry forecast** row appears below **Updated** only when your recent
usage trend predicts exhausting your allowance or budget before the next
reset. Dates use the period's configured time zone, for example
"Monday, 14 September at 19:00", or "Today at 19:00 (in 4 hours)" for today.
Hover anywhere over the row for the full explanation and the number of readings
and hours behind the estimate. This always refers to the current period, even
when you view an older period in the graph.

The estimate uses readings covering the **last two days with recorded readings**
in the current period, including today so far. Dates use the period's configured
time zone. Refreshes count even when usage is unchanged, so quiet days replace
older busy days in the average. Days without readings do not count toward the
two selected days. It uses the reading before the older selected day's first
reading as the baseline, then
divides the usage increase by elapsed time through the latest reading. Idle time
between those days and since the last activity counts too, so using Codex less
often gradually flattens the forecast. Earlier days' consumption is excluded.

With fewer than two days with readings, it uses the available history. It needs
at least two distinct readings with elapsed time in the selected mode. Personal uses
calendar hours; Work measures weekday working hours and assumes future usage
stays within those hours. If the monitor was closed, an increase is attributed
to the day it is next observed; the history cannot establish exactly when that
usage happened.

This is an estimate, not a guarantee: changes in your tasks and usage can move
the date. A partial first day can still produce a volatile estimate. An unchanged
reading gradually lowers the average instead of immediately erasing the trend.
It does not calculate raw token counts. The monitor waits for new
history after a usage counter decreases or the allocation changes, and withholds
estimates when readings are at least 30 minutes old. The row also stays hidden
when there is insufficient history, no measured increase, an already exhausted
allowance, or an ended period. Predictions never extend beyond the next reset.

Each dotted forecast extends from its latest reading to 100% usage or its
own reset, whichever comes first. The five-hour forecast is amber and the
weekly forecast is blue. A new period needs two readings before its
forecast can appear. The other limit's forecast can continue across that reset.

Reduced usage makes the forecast shallower. No measured increase makes it
horizontal. In Work mode, forecasts stay flat through nights and weekends.
The pace status uses working hours even though the diagonal on a plan graph
shows even calendar usage. The graph uses the same active-day history as
the expiry row. Forecasts are hidden
for stale data, insufficient history, exhausted allowances, and ended periods.

## Your data

The monitor stores its settings and local usage history in
`%LOCALAPPDATA%\CodexCreditMonitor`. If that location is unavailable, it uses
`%APPDATA%\CodexCreditMonitor` instead.

Use **Delete history** in the app to remove the stored observations and
notification state. Your settings and Codex login are kept.

## Troubleshooting

**The monitor does not open**

Install Python 3.12 or later, then double-click the launcher again. The
launcher supports Python installed through the Windows `py` launcher or a
`python` command on your PATH. If Python was updated after an earlier failed
setup, delete the `.venv` folder next to the launcher and try again. To see
full setup errors, open Command Prompt in the project folder and run:

```cmd
"Launch Codex Credit Monitor.cmd" --diagnose
```

`--diagnose` runs the launcher visibly and starts the monitor if setup succeeds.
The older `--background` argument does the same thing and remains supported.
If setup reports `401 Credentials not correct`, refresh your credentials for the
configured Python package index, then retry. An existing environment with all
runtime dependencies can start without accessing that index.

**The monitor cannot find your Codex login**

If the selected WSL distribution is stopped, start that distribution and then
refresh the monitor.

In the WSL distribution you use for Codex, run `codex login`. If you have more
than one distribution, select it in **Settings**, then refresh the monitor.

**The monitor says your account is not eligible or shows HTTP 402**

Check that the logged-in ChatGPT account has an eligible Codex plan or spending
limit. Run `codex login` again if you need to choose a different account.

**The displayed pace is wrong**

Review **Usage mode** in **Settings**. Personal uses elapsed time across the
entire reset period. Work uses weekday working hours only, so check the time
zone and working-day values when using that mode.

## Privacy

To refresh the display, the app requests Codex usage data from ChatGPT. It does
not write OAuth tokens, response bodies, account IDs, or usage amounts to logs.
If a refresh fails, the last successful display and history remain available.
