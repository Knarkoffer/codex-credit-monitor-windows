# Changelog

Entries use the date of the application version change. Version history before
0.2.0 was reconstructed from repository history without rewriting Git history.

## 1.3.2 - 2026-12-23

Added by: Knarkoffer

### Fixed

- Use the longest available limit for usage pace, the expiry forecast, and
  alerts. The graph limit selector controls which usage windows can be browsed.

## 1.3.1 - 2026-12-22

Added by: Knarkoffer

### Changed

- Show five-hour usage and its forecast in amber and weekly usage and its
  forecast in blue.

### Fixed

- Use solid lines for recorded five-hour and weekly usage and dotted lines
  for forecasts in both the graph and its legend.

## 1.3.0 - 2026-12-22

Added by: Knarkoffer

### Changed

- Compare five-hour and weekly usage by percentage of each period elapsed.
  Each limit shows its own history and forecast and resets independently.
- Show both five-hour and weekly usage in the tray tooltip regardless of
  the selected pace reference.

### Fixed

- Restore the green pace guide and dotted forecasts when both limits are
  visible. Keep earlier weekly readings visible after a five-hour reset.

## 1.2.0 - 2026-12-19

Added by: Knarkoffer

### Added

- Show the active Codex plan alongside the Personal or Work usage mode.
- Track five-hour and weekly usage with separate reset times and history
  lines. Select which limit drives pace, forecasts and alerts.

### Changed

- Keep the summary and work-hour fields in fixed positions across modes.
  Credit allocations and USD budgets use the same summary layout.

## 1.1.0 - 2026-12-15

Added by: Knarkoffer

### Added

- Show Enterprise `ent26` budgets in USD, keep credit allocations in credits,
  and show plan usage as a percentage for personal rate limits. Label each
  usage window and keep forecasts separate when the unit changes.

## 1.0.1 - 2026-12-15

Added by: Knarkoffer

### Fixed

- Plot historical usage against the credit limit recorded with each reading
  so allocation changes no longer distort earlier percentages.

## 1.0.0 - 2026-11-16

Added by: Knarkoffer

### Added

- Add an About dialog beside the version in the bottom bar and in the tray menu,
  showing the application version, developer credit, and a GitHub repository link.

## 0.6.3 - 2026-10-21

Added by: Knarkoffer

### Fixed

- Retry unavailable Codex token files every 2 minutes, including when the
  selected WSL distribution is stopped. Resume 15-minute refreshes after
  recovery and cancel pending retries when refreshing manually.

## 0.6.2 - 2026-10-10

Added by: Knarkoffer

### Fixed

- Remove the question-mark icon from "Usage unavailable" and hide the Usage
  window selector until usage is available.

## 0.6.1 - 2026-10-05

Added by: Knarkoffer

### Fixed

- Draw historical usage as a solid blue line, including the initial segment and
  gaps between readings. Reserve the dotted blue line for the forecast.

## 0.6.0 - 2026-09-25

Added by: Knarkoffer

### Added

- Show an orange "At risk" warning instead of Safe or On pace when the forecast
  predicts exhaustion more than 5% of the full calendar allowance period before
  renewal. Keep the normal pace status within that margin and retain the expiry
  forecast row for all predicted shortfalls.

## 0.5.1 - 2026-09-23

Added by: Knarkoffer

### Fixed

- Include days with refreshed but unchanged usage in the forecast's last two
  observed days, so quiet days replace older busy days in the average.

## 0.5.0 - 2026-09-21

Added by: Knarkoffer

### Added

- Show a blue dotted forecast in the usage graph from the latest reading until
  exhaustion or reset, including flat usage and pauses outside working hours.

### Changed

- Base the expiry forecast on the last two active local days, including idle
  time through the latest reading, so reduced activity gradually flattens the
  estimate without reacting to every short pause. Use available history when
  fewer days are active; retain the selected schedule and reset boundary.

## 0.4.1 - 2026-09-15

Added by: Knarkoffer

### Changed

- Color the status text green for Safe and On pace, dark yellow for Ahead,
  orange for Critically ahead, and red for Allowance exhausted.
- Use monochrome status symbols and match their color to the status message.

### Fixed

- Keep readings in the same period when start or reset timestamps differ by
  at most one second. Repair existing splits on startup after backing up history.
- Match the usage status font family to surrounding labels while keeping its
  larger 16-point size. Remove bold styling from the status and "Usage pace".
- Display the status symbol in a separate, smaller label centered vertically
  beside the heading so it no longer shares the text baseline.

## 0.4.0 - 2026-09-14

Added by: Knarkoffer

### Added

- Show "Allowance exhausted" with a cross mark at 100% usage or above, regardless
  of pace, and "Period ended" once the reset time passes until updated usage is
  loaded.

### Changed

- Add distinct symbols to pace, loading, and unavailable status labels.
  Stale data and refresh errors retain a single warning symbol instead of the
  normal pace symbol.

## 0.3.0 - 2026-09-14

Added by: Knarkoffer

### Added

- Show a red "Expiry forecast" row after Updated only when the recent usage
  trend predicts running out before the next reset. Hover over the row for the
  explanation, number of readings, and calendar or working hours used.
- Format forecast dates as "Monday, 14 September at 19:00", or "Today at 19:00"
  with a countdown for same-day estimates in the configured time zone.
- Estimate from the recent average usage increase and selected Personal or Work
  schedule; withhold warnings when history is insufficient, data is stale, usage
  is flat, or the allowance is already exhausted. Restart the trend after usage
  corrections or allocation changes.

## 0.2.3 - 2026-09-14

Added by: Knarkoffer

### Changed

- Detect the local IANA time zone on Windows and use the selected time zone
  consistently for pace calculations, usage-window labels, graph dates, and
  displayed timestamps.
- Pass refresh results back to the Tk main thread through a queue so background
  network work never calls Tk directly.

### Fixed

- Keep the automatic login source selected when settings are saved, rather than
  silently pinning the monitor to the first installed WSL distribution.

## 0.2.2 - 2026-09-13

Added by: Knarkoffer

### Fixed

- Keep usage periods separate when their reported start or reset changes,
  preserving the dates and readings of previous periods.
- Exclude readings outside the selected period from the graph, including older
  mixed history, to prevent false drops and points piled up at the graph edges.
  Existing readings remain stored; deleting history is not required.
- Keep the graph on the current period after a reset when it was already showing
  current usage, while preserving explicitly selected historical periods.

## 0.2.1 - 2026-09-09

Added by: Knarkoffer

### Fixed

- Launch updated source without reinstalling the package when runtime dependencies
  are present, avoiding startup failures caused by expired package-index credentials.
- Check timezone data alongside tray dependencies before starting the app.
- Clarify visible launcher diagnostics with `--diagnose`, while keeping
  `--background` compatible with existing commands and the hidden launcher.

## 0.2.0 - 2026-09-07

Added by: Knarkoffer

### Added

- Added personal-plan usage monitoring alongside enterprise credit allocation.
- Added Personal and Work pacing modes, with a saved initial default based on
  Windows domain membership and immediate pace and graph updates when switching.
- Added workday start and end time selectors in Work mode.
- Added notification-area support, minimize-to-tray behavior, and single-instance
  handling.
- Added application version tracking with a single `VERSION` source, package
  metadata integration, an in-app version label, and launcher-driven local
  upgrades.
- Added specific guidance when a selected WSL distribution is not running.

### Changed

- Improved the usage graph, status messages, launcher diagnostics, application
  icon, and Windows taskbar identity.

### Fixed

- Close temporary test database connections before cleanup on Windows.

## 0.1.0 - 2026-08-18

Added by: Knarkoffer
Source commit: `d112f79` (`Migrated`)

### Added

- Added the initial Windows desktop monitor, including authenticated Codex usage
  retrieval from native Windows or WSL, local history, pace evaluation,
  notifications, settings, tests, and Windows launchers.
