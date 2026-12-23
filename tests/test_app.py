import queue
import sys
from dataclasses import replace
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest import TestCase
from unittest.mock import Mock, patch

from codex_credit_monitor_windows.app import (
    AUTOMATIC_LOGIN_SOURCE,
    WINDOWS_APP_USER_MODEL_ID,
    MonitorApplication,
    _HoverTooltip,
    _clock_time_choices,
    _configure_windows_app_identity,
    _distro_from_login_source,
    _format_clock_time,
    _format_forecast_date,
    _format_in_timezone,
    _format_pace_status,
    _forecast_message,
    _login_source_choices,
    _parse_clock_time,
    _timezone_name,
)
from codex_credit_monitor_windows.domain import (
    Observation,
    PaceState,
    Schedule,
    UsageMetric,
    UsageMode,
)
from codex_credit_monitor_windows.settings import Settings, SettingsStore
from codex_credit_monitor_windows.forecast import ForecastState, UsageForecast
from codex_credit_monitor_windows.storage import HistoryStore, Window
from codex_credit_monitor_windows.usage import (
    CredentialsUnavailableError,
    UsageError,
    UsageSnapshot,
)


class FakeShell32:
    def __init__(self) -> None:
        self.app_ids = []

    def SetCurrentProcessExplicitAppUserModelID(self, app_id) -> None:
        self.app_ids.append(app_id)


class WindowsIdentityTests(TestCase):
    def test_application_registers_its_own_windows_taskbar_identity(self):
        shell32 = FakeShell32()

        with patch("codex_credit_monitor_windows.app.os.name", "nt"):
            _configure_windows_app_identity(shell32)

        self.assertEqual(shell32.app_ids, [WINDOWS_APP_USER_MODEL_ID])

    def test_application_does_not_call_windows_api_on_other_platforms(self):
        shell32 = FakeShell32()

        with patch("codex_credit_monitor_windows.app.os.name", "posix"):
            _configure_windows_app_identity(shell32)

        self.assertEqual(shell32.app_ids, [])


class ClockTimeTests(TestCase):
    def test_clock_times_convert_to_and_from_stored_minutes(self):
        self.assertEqual(_format_clock_time(8 * 60), "08:00")
        self.assertEqual(_parse_clock_time("17:30"), 17 * 60 + 30)
        self.assertEqual(_parse_clock_time("24:00", allow_day_end=True), 24 * 60)

    def test_start_time_rejects_end_of_day_value(self):
        with self.assertRaisesRegex(ValueError, "valid time"):
            _parse_clock_time("24:00")

    def test_choices_keep_an_existing_time_outside_the_fifteen_minute_steps(self):
        choices = _clock_time_choices(8 * 60 + 7)

        self.assertIn("08:07", choices)
        self.assertIn("08:15", choices)


class LoginSourceTests(TestCase):
    def test_automatic_source_round_trips_without_selecting_a_distribution(self):
        choices = _login_source_choices(None, ["Ubuntu", "Debian"])

        self.assertEqual(choices[0], AUTOMATIC_LOGIN_SOURCE)
        self.assertIsNone(_distro_from_login_source(choices[0]))

    def test_saved_unavailable_distribution_remains_selectable(self):
        choices = _login_source_choices("Archived Linux", ["Ubuntu"])

        self.assertEqual(choices, (AUTOMATIC_LOGIN_SOURCE, "Archived Linux", "Ubuntu"))
        self.assertEqual(
            _distro_from_login_source(" Archived Linux "), "Archived Linux"
        )


class TimezoneTests(TestCase):
    def test_detected_iana_timezone_is_used_when_none_is_configured(self):
        module = ModuleType("tzlocal")
        module.get_localzone_name = Mock(return_value="America/New_York")

        with patch.dict(sys.modules, {"tzlocal": module}):
            self.assertEqual(_timezone_name(None), "America/New_York")

    def test_invalid_local_timezone_detection_uses_the_legacy_fallback(self):
        module = ModuleType("tzlocal")
        module.get_localzone_name = Mock(side_effect=ValueError("misconfigured"))

        with (
            patch.dict(sys.modules, {"tzlocal": module}),
            patch("codex_credit_monitor_windows.app.time.tzname", ("CET", "CEST")),
        ):
            self.assertEqual(_timezone_name(None), "Europe/Stockholm")

    def test_timestamp_is_formatted_in_the_selected_timezone(self):
        value = datetime(2025, 1, 1, 1, 30, tzinfo=timezone.utc)

        self.assertEqual(
            _format_in_timezone(value, "America/New_York", "%d %b %Y, %H:%M"),
            "31 Dec 2024, 20:30",
        )


class FakeRoot:
    def __init__(self, state: str) -> None:
        self.window_state = state
        self.withdrawn = False
        self.deiconified = False
        self.lifted = False
        self.focused = False

    def state(self, new_state=None):
        if new_state is not None:
            self.window_state = new_state
        return self.window_state

    def withdraw(self) -> None:
        self.withdrawn = True

    def deiconify(self) -> None:
        self.deiconified = True

    def lift(self) -> None:
        self.lifted = True

    def focus_force(self) -> None:
        self.focused = True


class FakeTray:
    def __init__(self) -> None:
        self.shown = 0
        self.hidden = 0
        self.minimize_hints = 0

    def show(self) -> None:
        self.shown += 1

    def hide(self) -> None:
        self.hidden += 1

    def show_minimize_hint(self) -> None:
        self.minimize_hints += 1


class MinimizeToTrayTests(TestCase):
    def application(self, state: str) -> MonitorApplication:
        application = MonitorApplication.__new__(MonitorApplication)
        application.root = FakeRoot(state)
        application.tray = FakeTray()
        application.closing = False
        return application

    def test_minimized_window_is_hidden_after_tray_icon_appears(self):
        application = self.application("iconic")

        application._hide_if_minimized()

        self.assertEqual(application.tray.shown, 1)
        self.assertEqual(application.tray.minimize_hints, 1)
        self.assertTrue(application.root.withdrawn)

    def test_non_minimized_window_is_not_hidden(self):
        application = self.application("normal")

        application._hide_if_minimized()

        self.assertEqual(application.tray.shown, 0)
        self.assertFalse(application.root.withdrawn)

    def test_restore_hides_tray_icon_and_activates_window(self):
        application = self.application("withdrawn")

        application._restore_from_tray()

        self.assertEqual(application.tray.hidden, 1)
        self.assertTrue(application.root.deiconified)
        self.assertEqual(application.root.state(), "normal")
        self.assertTrue(application.root.lifted)
        self.assertTrue(application.root.focused)


class UsageModeTests(TestCase):
    def test_saving_mode_updates_display_and_current_graph_without_refresh(self):
        with TemporaryDirectory() as directory, ExitStack() as resources:
            app = MonitorApplication.__new__(MonitorApplication)
            app.settings_store = SettingsStore(Path(directory) / "settings.json")
            app.store = HistoryStore(Path(directory) / "history.sqlite")
            resources.callback(app.store.close)
            app.settings = Settings(schedule=Schedule(), timezone_name="UTC")
            start = datetime.now(timezone.utc) - timedelta(days=1)
            app.result = app.store.commit(
                Observation(
                    "u",
                    "w",
                    Decimal(100),
                    Decimal(25),
                    start + timedelta(days=7),
                    datetime.now(timezone.utc),
                    start,
                ),
                app.settings.schedule,
                app.settings.thresholds,
                "UTC",
            )
            window_id = app.result.window.id
            app.selected_window = window_id
            app.graph = Mock()
            app.window_box = {}
            app.window_choice = Mock()
            app.results = {app.result.window.label: app.result}
            app.values = {
                key: Mock() for key in ("spent", "left", "working", "pace", "updated")
            }
            app.mode = Mock()
            app.window_selector = Mock()
            app.labels = {key: Mock() for key in ("spent", "left", "working")}
            app.tray = Mock()
            app.status = Mock()
            app.message = Mock()
            app.forecast = Mock()
            app.forecast_row = Mock()
            app.forecast_tooltip = Mock()
            app.last_error = None
            personal = Settings(
                schedule=Schedule(mode=UsageMode.PERSONAL), timezone_name="UTC"
            )

            app._apply_settings(personal)

            self.assertEqual(app.settings_store.load(), personal)
            self.assertEqual(app.result.window.schedule.mode, UsageMode.PERSONAL)
            app.labels["working"].set.assert_called_with("Calendar time")
            app.mode.set.assert_called_with("Personal")
            graph_window, observations = app.graph.update.call_args.args
            self.assertEqual(graph_window.schedule.mode, UsageMode.PERSONAL)
            self.assertEqual(len(observations), 1)
            self.assertEqual(app.selected_window, window_id)

    def test_settings_can_be_saved_before_first_successful_refresh(self):
        app = MonitorApplication.__new__(MonitorApplication)
        app.settings_store = Mock()
        app.result = None
        app._refresh_display = Mock()
        settings = Settings()

        app._apply_settings(settings)

        app.settings_store.save.assert_called_once_with(settings)
        self.assertEqual(app.settings, settings)
        app._refresh_display.assert_called_once_with()


class HoverTooltipTests(TestCase):
    def setUp(self):
        self.tooltip = _HoverTooltip.__new__(_HoverTooltip)
        self.tooltip.row = Mock()
        self.tooltip.text = Mock()
        self.tooltip.text.get.return_value = "Based on 16 readings."
        self.tooltip.pending = None
        self.tooltip.popup = None

    def test_hover_is_delayed_and_leaving_cancels_it(self):
        self.tooltip.row.after.return_value = "timer"
        self.tooltip._schedule()
        self.tooltip.row.after.assert_called_once_with(400, self.tooltip._show)
        self.tooltip.hide()
        self.tooltip.row.after_cancel.assert_called_once_with("timer")
        self.assertIsNone(self.tooltip.pending)

    def test_clearing_text_destroys_an_open_tooltip(self):
        popup = self.tooltip.popup = Mock()
        self.tooltip.set_text("")
        self.tooltip.text.set.assert_called_once_with("")
        popup.destroy.assert_called_once_with()
        self.assertIsNone(self.tooltip.popup)
        self.tooltip.hide()
        popup.destroy.assert_called_once_with()

    def test_delayed_callback_does_not_show_a_hidden_row(self):
        self.tooltip.row.winfo_ismapped.return_value = False
        with patch("codex_credit_monitor_windows.app.tk.Toplevel") as popup:
            self.tooltip._show()
        popup.assert_not_called()


class PaceStatusTests(TestCase):
    def _display(self):
        app = MonitorApplication.__new__(MonitorApplication)
        app.values = {
            key: Mock() for key in ("spent", "left", "working", "pace", "updated")
        }
        app.mode = Mock()
        app.window_selector = Mock()
        app.labels = {key: Mock() for key in ("spent", "left", "working")}
        for name in (
            "tray",
            "status",
            "message",
            "forecast",
            "forecast_row",
            "forecast_tooltip",
        ):
            setattr(app, name, Mock())
        app.last_error = None
        app.store = Mock()
        app.result = Mock()
        app.results = {"reference": app.result}
        return app

    def test_weekly_pace_and_dual_tray_usage_for_either_graph_limit(self):
        app = self._display()
        app.settings = Settings(schedule=Schedule(mode=UsageMode.PERSONAL))
        app.store.observations.return_value = []
        now = datetime.now(timezone.utc)
        app.results = {}
        for ident, duration, elapsed, used in (
            (1, timedelta(days=7), timedelta(hours=88), 96),
            (2, timedelta(hours=5), timedelta(hours=3), 5),
        ):
            start = now - elapsed
            end = start + duration
            window = Window(
                ident,
                "account",
                start,
                end,
                "UTC",
                app.settings.schedule,
                UsageMetric.PLAN_USAGE,
            )
            reading = Observation(
                "u",
                "w",
                Decimal(100),
                Decimal(used),
                end,
                now,
                start,
                UsageMetric.PLAN_USAGE,
            )
            app.results[window.label] = Mock(window=window, observation=reading)

        for reference in app.results.values():
            app.result = reference
            app.tray.reset_mock()
            app.store.reset_mock()
            app._refresh_display()
            app.tray.set_utilization.assert_called_once_with(Decimal(5), Decimal(96))
            app.status.set.assert_called_with("Critically ahead  ⚠️")
            app.labels["working"].set.assert_called_with("Calendar time (weekly limit)")
            app.values["working"].set.assert_called_with("52.4% passed")
            app.store.observations.assert_called_once_with(1)

    def test_labels_values_and_forecast_follow_each_reading_in_the_same_mode(self):
        app = self._display()
        app.settings = Settings(schedule=Schedule(mode=UsageMode.WORK))
        now = datetime.now(timezone.utc)
        start, end = now - timedelta(days=1), now + timedelta(days=6)
        reset = f" · resets {end:%d %b, %H:%M}"
        forecast = UsageForecast(
            ForecastState.RUNS_OUT, now + timedelta(hours=2), 3, 3600
        )
        cases = (
            (
                UsageMetric.CREDITS,
                10000,
                "1250",
                "Credits spent",
                "1250 of 10000 (12.5%)",
                "Credits left",
                "8750 (87.5%)" + reset,
                "credits",
            ),
            (
                UsageMetric.USD,
                400,
                "50.01",
                "Budget used (USD)",
                "$50.01 of $400.00 (12.5%)",
                "Budget left (USD)",
                "$349.99 (87.5%)" + reset,
                "budget",
            ),
            (
                UsageMetric.PLAN_USAGE,
                100,
                "12.5",
                "Weekly limit",
                "12.5% used" + reset,
                "Usage remaining",
                "87.5%",
                "plan allowance",
            ),
        )
        with patch(
            "codex_credit_monitor_windows.app.estimate_usage", return_value=forecast
        ):
            for (
                metric,
                limit,
                used,
                spent_label,
                spent,
                left_label,
                left,
                noun,
            ) in cases:
                with self.subTest(metric=metric):
                    app.result.observation = Observation(
                        "u", "w", Decimal(limit), Decimal(used), end, now, start, metric
                    )
                    app.result.window = Window(
                        1, "account", start, end, "UTC", app.settings.schedule, metric
                    )
                    app._refresh_display()
                    app.labels["spent"].set.assert_called_with(spent_label)
                    app.labels["left"].set.assert_called_with(left_label)
                    app.values["spent"].set.assert_called_with(spent)
                    app.values["left"].set.assert_called_with(left)
                    self.assertIn(
                        f"run out of {noun}",
                        app.forecast_tooltip.set_text.call_args.args[0],
                    )

    def test_early_exhaustion_overrides_only_green_statuses_in_both_modes(self):
        start = datetime(2026, 9, 21, tzinfo=timezone.utc)
        end = start + timedelta(days=7)
        now = start + timedelta(days=3, hours=12)
        app = self._display()
        with patch("codex_credit_monitor_windows.app.datetime") as clock:
            clock.now.return_value = now
            for mode in UsageMode:
                app.settings = Settings(schedule=Schedule(mode=mode))
                app.result.window = Mock(
                    start=start, schedule=app.settings.schedule, timezone_name="UTC"
                )
                # Thursday noon: 50% of calendar time or 31/45 working hours.
                on_pace_used = 50 if mode is UsageMode.PERSONAL else 69
                for used, expected in (
                    (on_pace_used - 10, "At risk  ⚠️"),
                    (on_pace_used, "At risk  ⚠️"),
                    (on_pace_used + 8, "Ahead  🟠"),
                    (on_pace_used + 30, "Critically ahead  ⚠️"),
                    (100, "Allowance exhausted  ❌"),
                ):
                    with self.subTest(mode=mode, used=used):
                        latest = Observation(
                            "u", "w", Decimal(100), Decimal(used), end, now, start
                        )
                        app.result.observation = latest
                        app.store.observations.return_value = [
                            replace(
                                latest,
                                used=latest.used - 20,
                                observed_at=now - timedelta(hours=1),
                            ),
                            latest,
                        ]
                        app._refresh_display()
                        app.status.set.assert_called_with(expected)
                        if used < 100:
                            app.forecast_row.grid.assert_called()

                # The forecast is withdrawn at the freshness boundary.
                latest = replace(latest, used=Decimal(on_pace_used))
                app.result.observation = latest
                app.store.observations.return_value = [
                    replace(
                        latest,
                        used=latest.used - 20,
                        observed_at=now - timedelta(hours=1),
                    ),
                    latest,
                ]
                clock.now.return_value = now + timedelta(minutes=30)
                app._refresh_display()
                app.status.set.assert_called_with("On pace  ⚠️")
                app.forecast.set.assert_called_with("")
                clock.now.return_value = end
                app._refresh_display()
                app.status.set.assert_called_with("Period ended  ❔")
                clock.now.return_value = now

                # Small shortfalls retain the pace status and expiry row.
                cutoff = end - (end - start) / 20
                for offset, expected in (
                    (-1, "At risk  ⚠️"),
                    (0, "On pace  ✅"),
                    (1, "On pace  ✅"),
                ):
                    with (
                        self.subTest(mode=mode, cutoff_offset=offset),
                        patch(
                            "codex_credit_monitor_windows.app.estimate_usage",
                            return_value=UsageForecast(
                                ForecastState.RUNS_OUT,
                                cutoff + timedelta(seconds=offset),
                            ),
                        ),
                    ):
                        app.forecast_row.reset_mock()
                        app._refresh_display()
                        app.status.set.assert_called_with(expected)
                        app.forecast_row.grid.assert_called_once_with()

    def test_each_pace_state_gets_its_agreed_symbol(self):
        expected = {
            PaceState.BEHIND: "Safe  ✅",
            PaceState.ON_PACE: "On pace  ✅",
            PaceState.AHEAD: "Ahead  🟠",
            PaceState.CRITICAL: "Critically ahead  ⚠️",
            PaceState.UNAVAILABLE: "Unavailable  ❔",
        }
        for state, label in expected.items():
            with self.subTest(state=state):
                self.assertEqual(_format_pace_status(state), label)

    def test_stale_or_failed_refresh_keeps_one_warning_instead_of_a_checkmark(self):
        for state in PaceState:
            with self.subTest(state=state):
                self.assertEqual(
                    _format_pace_status(state, warning=True), f"{state.value}  ⚠️"
                )

    def test_exhaustion_overrides_pace_until_the_period_ends(self):
        app = MonitorApplication.__new__(MonitorApplication)
        app.settings = Settings(schedule=Schedule(mode=UsageMode.PERSONAL))
        now = datetime(2026, 9, 14, 12, tzinfo=timezone.utc)
        start, end = now - timedelta(days=7), now + timedelta(minutes=1)
        app.values = {
            key: Mock() for key in ("spent", "left", "working", "pace", "updated")
        }
        app.mode = Mock()
        app.window_selector = Mock()
        app.labels = {key: Mock() for key in ("spent", "left", "working")}
        app.tray = Mock()
        app.status = Mock()
        app.message = Mock()
        app.last_error = None
        app._hide_forecast = Mock()
        app.store = Mock()
        app.store.observations.return_value = []
        app.result = Mock()
        app.results = {"reference": app.result}
        app.result.window = Mock(
            start=start, schedule=app.settings.schedule, timezone_name="UTC"
        )
        with patch("codex_credit_monitor_windows.app.datetime") as clock:
            for metric in UsageMetric:
                for used in (99, 100, 101):
                    with self.subTest(metric=metric, used=used):
                        clock.now.return_value = now
                        app.result.observation = Observation(
                            "u",
                            "w",
                            Decimal(100),
                            Decimal(used),
                            end,
                            now,
                            start,
                            metric,
                        )
                        app._refresh_display()
                        # Near reset, pace alone says On pace even at 100%.
                        app.status.set.assert_called_with(
                            "On pace  ✅" if used < 100 else "Allowance exhausted  ❌"
                        )
                        clock.now.return_value = end
                        app._refresh_display()
                        app.status.set.assert_called_with("Period ended  ❔")
                        self.assertIn("Refresh", app.message.set.call_args.args[0])
            clock.now.return_value = now
            app.result.observation = Observation(
                "u",
                "w",
                Decimal(100),
                Decimal(100),
                end,
                now - timedelta(hours=1),
                start,
            )
            app.last_error = "Refresh failed."
            app._refresh_display()
            app.status.set.assert_called_with("Allowance exhausted  ❌")
            self.assertIn("stale", app.message.set.call_args.args[0])
            self.assertIn("Refresh failed", app.message.set.call_args.args[0])

            app.result = None
            for refreshing, label in (
                (True, "Refreshing…  ⏳"),
                (False, "Usage unavailable"),
            ):
                app.refreshing = refreshing
                app._refresh_display()
                app.status.set.assert_called_with(label)
                app.window_selector.grid_remove.assert_called()
                app.labels["spent"].set.assert_called_with("Usage")
                app.values["spent"].set.assert_called_with("—")


class ForecastDisplayTests(TestCase):
    def test_forecast_dates_use_readable_dates_or_today_with_a_countdown(self):
        now = datetime(2026, 9, 14, 13, tzinfo=timezone.utc)
        cases = (
            (timedelta(days=1, hours=4), "Tuesday, 15 September at 19:00"),
            (timedelta(hours=4), "Today at 19:00 (in 4 hours)"),
            (timedelta(hours=1, minutes=1), "Today at 16:01 (in 1 hour 1 minute)"),
            (timedelta(minutes=20), "Today at 15:20 (in 20 minutes)"),
            (timedelta(seconds=20), "Today at 15:00 (in less than a minute)"),
            (timedelta(), "Today at 15:00 (estimate passed)"),
            (timedelta(minutes=-1), "Today at 14:59 (estimate passed)"),
        )
        for offset, expected in cases:
            with self.subTest(offset=offset):
                self.assertEqual(
                    _format_forecast_date(now + offset, "Europe/Stockholm", now),
                    expected,
                )

    def test_today_uses_the_configured_timezone_not_the_utc_date(self):
        now = datetime(2026, 9, 14, 23, tzinfo=timezone.utc)
        self.assertEqual(
            _format_forecast_date(now + timedelta(hours=2), "Europe/Stockholm", now),
            "Today at 03:00 (in 2 hours)",
        )
        now = datetime(2026, 9, 14, 21, tzinfo=timezone.utc)
        self.assertEqual(
            _format_forecast_date(now + timedelta(hours=2), "Europe/Stockholm", now),
            "Tuesday, 15 September at 01:00",
        )

    def test_countdown_measures_elapsed_time_across_the_dst_clock_change(self):
        from zoneinfo import ZoneInfo

        zone = ZoneInfo("Europe/Stockholm")
        now = datetime(2026, 10, 25, 2, 30, tzinfo=zone, fold=0)
        later = datetime(2026, 10, 25, 2, 30, tzinfo=zone, fold=1)
        self.assertEqual(
            _format_forecast_date(later, "Europe/Stockholm", now),
            "Today at 02:30 (in 1 hour)",
        )

    def test_forecast_uses_current_history_even_when_graph_shows_an_old_period(self):
        with TemporaryDirectory() as directory, ExitStack() as resources:
            app = MonitorApplication.__new__(MonitorApplication)
            app.store = HistoryStore(Path(directory) / "history.sqlite")
            resources.callback(app.store.close)
            app.settings = Settings(
                schedule=Schedule(mode=UsageMode.PERSONAL),
                timezone_name="Europe/Stockholm",
            )
            start = datetime(2025, 1, 6, 8, tzinfo=timezone.utc)
            for offset in (-7, 0):
                period_start = start + timedelta(days=offset)
                for hour in range(3):
                    app.result = app.store.commit(
                        Observation(
                            "u",
                            "w",
                            Decimal(100),
                            Decimal(10 * hour),
                            period_start + timedelta(days=7),
                            period_start + timedelta(hours=hour),
                            period_start,
                            UsageMetric.PLAN_USAGE,
                        ),
                        app.settings.schedule,
                        app.settings.thresholds,
                        app.settings.timezone_name,
                    )
                if offset == -7:
                    app.selected_window = app.result.window.id
            app.results = {app.result.window.label: app.result}
            app.values = {
                key: Mock() for key in ("spent", "left", "working", "pace", "updated")
            }
            app.mode = Mock()
            app.window_selector = Mock()
            app.labels = {key: Mock() for key in ("spent", "left", "working")}
            app.tray = Mock()
            app.status = Mock()
            app.message = Mock()
            app.forecast = Mock()
            app.forecast_row = Mock()
            app.forecast_tooltip = Mock()
            app.last_error = None
            with patch("codex_credit_monitor_windows.app.datetime") as clock:
                clock.now.return_value = start + timedelta(hours=2)
                app._refresh_display()
                app.forecast.set.assert_called_with("Today at 19:00 (in 8 hours)")
                app.forecast_row.grid.assert_called_once_with()
                text = app.forecast_tooltip.set_text.call_args.args[0]
                self.assertIn(
                    "run out of plan allowance around Monday, 06 January 2025 at 19:00 CET",
                    text,
                )
                self.assertIn("3 readings over 2.0 calendar hours", text)
                self.assertIn("last 1 day with readings", text)
                self.assertIn("idle time through the latest reading", text)
                self.assertNotEqual(app.selected_window, app.result.window.id)
                # Minute ticks must withdraw a forecast when data goes stale.
                clock.now.return_value += timedelta(minutes=30)
                app._refresh_display()
                app.forecast.set.assert_called_with("")
                app.forecast_tooltip.set_text.assert_called_with("")
                app.forecast_row.grid_remove.assert_called_once_with()

                # Every non-warning state stays out of the details list.
                clock.now.return_value = start + timedelta(hours=2)
                for state in ForecastState:
                    if state is ForecastState.RUNS_OUT:
                        continue
                    with (
                        self.subTest(state=state),
                        patch(
                            "codex_credit_monitor_windows.app.estimate_usage",
                            return_value=UsageForecast(state),
                        ),
                    ):
                        app.forecast_row.reset_mock()
                        app._refresh_display()
                        app.forecast_row.grid.assert_not_called()
                        app.forecast_row.grid_remove.assert_called_once_with()
                        app.forecast_tooltip.set_text.assert_called_with("")

                app.result = None
                app.refreshing = False
                app.forecast_row.reset_mock()
                app._refresh_display()
                app.forecast_row.grid_remove.assert_called_once_with()
                app.forecast_tooltip.set_text.assert_called_with("")

    def test_prediction_in_the_past_requests_a_refresh_instead_of_a_future_claim(self):
        now = datetime(2025, 1, 6, 12, tzinfo=timezone.utc)
        reading = Observation(
            "u", "w", Decimal(100), Decimal(99), now + timedelta(days=1), now
        )
        text = _forecast_message(
            UsageForecast(ForecastState.RUNS_OUT, now - timedelta(minutes=1), 3, 3600),
            reading,
            Schedule(),
            "UTC",
            now,
        )
        self.assertIn("may already be exhausted", text)
        self.assertIn("Refresh", text)
        self.assertIn("working hours", text)
        self.assertNotIn("you'll run out", text)


class RefreshHandoffTests(TestCase):
    def test_fetch_worker_queues_result_without_calling_tk(self):
        app = MonitorApplication.__new__(MonitorApplication)
        app.settings = Settings()
        app.refresh_results = queue.SimpleQueue()
        app.root = Mock()
        observation = Mock()

        with (
            patch("codex_credit_monitor_windows.app.read_credentials"),
            patch(
                "codex_credit_monitor_windows.app.fetch_usage",
                return_value=observation,
            ),
        ):
            app._fetch_worker()

        self.assertEqual(app.refresh_results.get_nowait(), (observation, None))
        self.assertEqual(app.root.mock_calls, [])

    def test_main_thread_poll_dispatches_queued_result(self):
        app = MonitorApplication.__new__(MonitorApplication)
        app.refresh_results = queue.SimpleQueue()
        observation = Mock()
        app.refresh_results.put((observation, None))
        app.root = Mock()
        app.closing = False
        app._commit_observation = Mock()
        app._finish_refresh = Mock()

        app._poll_refresh_results()

        app._commit_observation.assert_called_once_with(observation)
        app._finish_refresh.assert_not_called()
        self.assertEqual(app.root.after.call_args.args[0], 100)


class RefreshRetryTests(TestCase):
    def setUp(self):
        self.app = MonitorApplication.__new__(MonitorApplication)
        self.app.root = Mock()
        self.app.root.after.return_value = "refresh-timer"
        self.app.settings = Settings()
        self.app.refresh_results = queue.SimpleQueue()
        self.app.refresh_timer = None
        self.app.refresh_pending = False
        self.app.refreshing = False
        self.app.refresh_button = Mock()
        self.app._refresh_display = Mock()

    def test_missing_credentials_retry_repeatedly_then_resume_normal_interval(self):
        app = self.app
        error = CredentialsUnavailableError("Credentials could not be read.")
        observation = Mock()
        app._commit_observation = Mock(side_effect=lambda _: app._finish_refresh(None))
        app.closing = False
        with (
            patch(
                "codex_credit_monitor_windows.app.read_credentials",
                side_effect=[error, error, Mock()],
            ),
            patch(
                "codex_credit_monitor_windows.app.fetch_usage",
                return_value=observation,
            ) as fetch,
        ):
            for delay in (120_000, 120_000, 900_000):
                app.root.reset_mock()
                app._fetch_worker()
                app._poll_refresh_results()
                app.root.after.assert_any_call(delay, app._scheduled_refresh)

        fetch.assert_called_once()
        app._commit_observation.assert_called_once_with(observation)
        self.assertFalse(app.refreshing)

    def test_other_errors_and_success_use_normal_interval(self):
        for error in (UsageError("HTTP 402"), "Unexpected failure", None):
            with self.subTest(error=error):
                self.app.root.reset_mock()
                self.app._finish_refresh(error)
                self.app.root.after.assert_called_once_with(
                    900_000, self.app._scheduled_refresh
                )

    def test_manual_refresh_cancels_retry_and_success_schedules_normal_refresh(self):
        app = self.app
        app._finish_refresh(CredentialsUnavailableError("Missing token file"))
        self.assertEqual(app.last_error, "Missing token file")
        app.root.reset_mock()

        with patch("codex_credit_monitor_windows.app.threading.Thread") as thread:
            app.refresh()

        app.root.after_cancel.assert_called_once_with("refresh-timer")
        self.assertIsNone(app.refresh_timer)
        self.assertIsNone(app.last_error)
        thread.return_value.start.assert_called_once()
        app._finish_refresh(None)
        app.root.after.assert_called_once_with(900_000, app._scheduled_refresh)

    def test_pending_manual_refresh_runs_immediately_without_scheduling_retry(self):
        self.app.refresh_pending = True

        self.app._finish_refresh(CredentialsUnavailableError("Missing token file"))

        self.app.root.after.assert_called_once_with(0, self.app.refresh)
        self.assertFalse(self.app.refresh_pending)

    def test_scheduled_refresh_consumes_timer_before_refreshing(self):
        self.app.refresh_timer = "expired-timer"
        self.app.refresh = Mock()

        self.app._scheduled_refresh()

        self.assertIsNone(self.app.refresh_timer)
        self.app.refresh.assert_called_once_with()
        self.app.root.after.assert_not_called()


class WindowSelectionTests(TestCase):
    def test_pace_reference_survives_short_reset_and_switches_to_usd_budget(self):
        app = MonitorApplication.__new__(MonitorApplication)
        app.settings = Settings(timezone_name="UTC", notifications_enabled=False)
        app.result = None
        app.graph = Mock()
        app.window_box = {}
        app.window_choice = Mock()
        app.plan = Mock()
        app.reference_choice = Mock()
        app.reference_box = Mock()
        app._finish_refresh = Mock()
        app._refresh_display = Mock()
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        weekly = Observation(
            "u",
            "w",
            Decimal(100),
            Decimal(8),
            start + timedelta(days=7),
            start,
            start,
            UsageMetric.PLAN_USAGE,
        )
        short = replace(weekly, reset_at=start + timedelta(hours=5), used=Decimal(3))
        with TemporaryDirectory() as directory, ExitStack() as resources:
            app.store = HistoryStore(Path(directory) / "history.sqlite")
            resources.callback(app.store.close)
            app._commit_observation(UsageSnapshot("plus", (short, weekly)))
            self.assertIsNone(app.last_error)
            self.assertEqual(app.result.observation, short)
            first_short_id = app.selected_window
            app.reference_choice.get.return_value = "Weekly limit"
            app._reference_changed()
            weekly_id = app.selected_window
            next_short = replace(
                short,
                window_start=short.reset_at,
                observed_at=short.reset_at,
                reset_at=short.reset_at + timedelta(hours=5),
                used=Decimal(1),
            )
            latest = replace(weekly, observed_at=short.reset_at, used=Decimal(12))
            app._commit_observation(UsageSnapshot("plus", (next_short, latest)))
            self.assertIsNone(app.last_error)
            self.assertEqual(app.selected_window, weekly_id)
            self.assertEqual(app.result.observation, latest)
            self.assertEqual(app.graph.update.call_args.args[1], [weekly, latest])
            periods = app.graph.update.call_args.kwargs["companions"]
            self.assertEqual([items for _, items in periods], [[next_short]])

            # Switching the reference must not truncate earlier weekly history.
            app.reference_choice.get.return_value = "5-hour limit"
            app._reference_changed()
            self.assertEqual(app.graph.update.call_args.args[1], [next_short])
            periods = app.graph.update.call_args.kwargs["companions"]
            self.assertEqual([items for _, items in periods], [[weekly, latest]])

            # A historical selection should not include future weekly readings.
            app._load_window(first_short_id)
            self.assertEqual(app.graph.update.call_args.args[1], [short])
            periods = app.graph.update.call_args.kwargs["companions"]
            self.assertEqual([items for _, items in periods], [[weekly]])

            budget = replace(latest, metric=UsageMetric.USD, window_start=None)
            app._commit_observation(UsageSnapshot("ent26", (budget,)))
            self.assertIsNone(app.last_error)
            app.plan.set.assert_called_with("Enterprise")
            app.reference_choice.set.assert_called_with("Budget (USD)")
            self.assertIn(" · USD", app.window_choice.set.call_args.args[0])
            self.assertEqual(app.graph.update.call_args.kwargs["companions"], [])

    def test_refresh_follows_current_period_but_preserves_a_historical_selection(self):
        for selection in ("current", "historical", "initial"):
            with (
                self.subTest(selection=selection),
                TemporaryDirectory() as directory,
                ExitStack() as resources,
            ):
                app = MonitorApplication.__new__(MonitorApplication)
                app.store = HistoryStore(Path(directory) / "history.sqlite")
                resources.callback(app.store.close)
                app.settings = Settings(timezone_name="UTC")
                app.graph = Mock()
                app.window_box = {}
                app.window_choice = Mock()
                app._finish_refresh = Mock()
                app._notify_critical = Mock()
                start = datetime(2025, 1, 6, tzinfo=timezone.utc)

                def sample(period_start, at):
                    return Observation(
                        "u",
                        "w",
                        Decimal(100),
                        Decimal(1),
                        period_start + timedelta(days=7),
                        at,
                        period_start,
                        UsageMetric.PLAN_USAGE,
                    )

                def commit(item):
                    return app.store.commit(
                        item, app.settings.schedule, app.settings.thresholds, "UTC"
                    )

                historical = commit(
                    sample(start - timedelta(days=7), start - timedelta(days=6))
                )
                current = commit(sample(start, start + timedelta(days=1)))
                app.result = current if selection != "initial" else None
                app.selected_window = {
                    "current": current.window.id,
                    "historical": historical.window.id,
                    "initial": None,
                }[selection]
                # An earlier reported reset means sorting by end date alone
                # would select the previous period ahead of the current one.
                incoming = sample(start - timedelta(days=1), start + timedelta(days=2))

                app.plan = Mock()
                app.reference_choice = Mock()
                app.reference_box = Mock()
                app._commit_observation(UsageSnapshot("plus", (incoming,)))

                self.assertIsNone(app.last_error)
                self.assertNotEqual(app.result.window.id, current.window.id)
                expected_id = (
                    historical.window.id
                    if selection == "historical"
                    else app.result.window.id
                )
                self.assertEqual(app.selected_window, expected_id)
                plotted_window, readings = app.graph.update.call_args.args
                self.assertEqual(plotted_window.id, expected_id)
                self.assertEqual(len(readings), 1)
                app._finish_refresh.assert_called_once_with(None)
