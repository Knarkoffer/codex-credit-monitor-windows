import sqlite3
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from codex_credit_monitor_windows.domain import (
    Observation,
    PaceState,
    Schedule,
    Thresholds,
    UsageMetric,
    UsageMode,
)
from codex_credit_monitor_windows.storage import HistoryStore


class StorageTests(TestCase):
    def test_dollar_budget_starts_separate_history_even_with_the_same_reset(self):
        now = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
        end = datetime(2027, 1, 1, tzinfo=timezone.utc)
        credits = Observation("u", "w", Decimal(10000), Decimal(500), end, now)
        usd = Observation(
            "u",
            "w",
            Decimal(400),
            Decimal("20.0123"),
            end,
            now + timedelta(minutes=15),
            metric=UsageMetric.USD,
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite"
            with closing(HistoryStore(path)) as store:
                old = store.commit(credits, Schedule(), Thresholds(), "UTC")
                current = store.commit(usd, Schedule(), Thresholds(), "UTC")
                self.assertNotEqual(old.window.id, current.window.id)
                self.assertFalse(current.notify)
            with closing(HistoryStore(path)) as store:
                for result in (old, current):
                    (reading,) = store.observations(result.window.id)
                    self.assertEqual(reading.metric, result.observation.metric)
                    self.assertEqual(reading.used, result.observation.used)

    def test_one_second_boundary_jitter_keeps_the_period(self):
        for shift in (-1, 1):
            with self.subTest(shift=shift), TemporaryDirectory() as directory:
                with closing(HistoryStore(Path(directory) / "history.sqlite")) as store:
                    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
                    end = start + timedelta(days=31)
                    for index, delta in enumerate((0, shift, 0)):
                        result = store.commit(
                            Observation(
                                "u",
                                "w",
                                Decimal(100),
                                Decimal(index + 1),
                                end + timedelta(seconds=delta),
                                start + timedelta(days=1, hours=index),
                                start + timedelta(seconds=delta),
                            ),
                            Schedule(),
                            Thresholds(),
                            "UTC",
                        )
                    self.assertEqual(
                        len(store.windows(result.observation.account_key)), 1
                    )
                    self.assertEqual(len(store.observations(result.window.id)), 3)
                    self.assertEqual(store.window(result.window.id).start, start)
                    self.assertEqual(store.window(result.window.id).end, end)

    def test_existing_split_is_backed_up_and_rejoined_on_open(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite"
            start = datetime(2025, 1, 1, tzinfo=timezone.utc)
            end = start + timedelta(days=31)
            with closing(HistoryStore(path)) as store:
                for index in range(2):
                    result = store.commit(
                        Observation(
                            "u",
                            "w",
                            Decimal(100),
                            Decimal(index + 1),
                            end + timedelta(seconds=index * 2),
                            start + timedelta(days=1, hours=index),
                            start + timedelta(seconds=index * 2),
                        ),
                        Schedule(),
                        Thresholds(),
                        "UTC",
                    )
                latest_id = result.window.id
                with store.connection:
                    store.connection.execute(
                        "UPDATE windows SET start_at=?,end_at=? WHERE id=?",
                        (
                            (start + timedelta(seconds=1)).isoformat(),
                            (end + timedelta(seconds=1)).isoformat(),
                            latest_id,
                        ),
                    )
            with closing(HistoryStore(path)) as store:
                self.assertEqual(len(store.windows(result.observation.account_key)), 1)
                self.assertEqual(len(store.observations(latest_id)), 2)
                self.assertEqual(store.window(latest_id).start, start)
                self.assertEqual(store.window(latest_id).end, end)
                self.assertEqual(
                    store.connection.execute(
                        "SELECT window_id FROM notification_state"
                    ).fetchone()[0],
                    latest_id,
                )
                self.assertEqual(
                    store.connection.execute("PRAGMA foreign_key_check").fetchall(), []
                )
            backups = list(Path(directory).glob("*.bak"))
            self.assertEqual(len(backups), 1)
            with closing(sqlite3.connect(backups[0])) as backup:
                self.assertEqual(
                    backup.execute("SELECT COUNT(*) FROM windows").fetchone()[0], 2
                )
                self.assertEqual(
                    backup.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 2
                )
            with closing(HistoryStore(path)) as store:
                self.assertEqual(len(store.observations(latest_id)), 2)
            self.assertEqual(list(Path(directory).glob("*.bak")), backups)

    def test_existing_database_gets_the_metric_column(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite"
            connection = sqlite3.connect(path)
            connection.execute(
                "CREATE TABLE windows(id INTEGER PRIMARY KEY, account_key TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL, timezone TEXT NOT NULL, start_minutes INTEGER NOT NULL, end_minutes INTEGER NOT NULL, completed INTEGER NOT NULL)"
            )
            connection.execute(
                "INSERT INTO windows VALUES(1,'account','2025-01-01T00:00:00+00:00','2025-02-01T00:00:00+00:00','UTC',480,1020,1)"
            )
            connection.commit()
            connection.close()
            store = HistoryStore(path)
            columns = {
                row["name"]
                for row in store.connection.execute("PRAGMA table_info(windows)")
            }
            self.assertIn("metric", columns)
            self.assertIn("usage_mode", columns)
            self.assertEqual(store.window(1).schedule.mode, UsageMode.WORK)
            store.close()

    def test_history_and_notification_crossing_are_persisted(self):
        with TemporaryDirectory() as directory:
            store = HistoryStore(Path(directory) / "history.sqlite")
            reset, first_at = datetime(2025, 2, 1, tzinfo=timezone.utc), datetime(
                2025, 1, 6, 12, tzinfo=timezone.utc
            )
            initial = store.commit(
                Observation(
                    "user", "workspace", Decimal(100), Decimal(90), reset, first_at
                ),
                Schedule(),
                Thresholds(),
                "UTC",
            )
            self.assertEqual(initial.evaluation.state, PaceState.CRITICAL)
            self.assertFalse(initial.notify)
            store.commit(
                Observation(
                    "user",
                    "workspace",
                    Decimal(100),
                    Decimal(0),
                    reset,
                    first_at + timedelta(minutes=15),
                ),
                Schedule(),
                Thresholds(),
                "UTC",
            )
            crossing = store.commit(
                Observation(
                    "user",
                    "workspace",
                    Decimal(100),
                    Decimal(90),
                    reset,
                    first_at + timedelta(minutes=30),
                ),
                Schedule(),
                Thresholds(),
                "UTC",
            )
            self.assertTrue(crossing.notify)
            self.assertEqual(len(store.observations(initial.window.id)), 3)
            store.close()

    def test_delete_all_removes_windows(self):
        with TemporaryDirectory() as directory:
            store = HistoryStore(Path(directory) / "history.sqlite")
            observed = datetime(2025, 1, 6, tzinfo=timezone.utc)
            item = Observation(
                "u",
                "w",
                Decimal(100),
                Decimal(1),
                datetime(2025, 2, 1, tzinfo=timezone.utc),
                observed,
            )
            store.commit(item, Schedule(), Thresholds(), "UTC")
            store.delete_all()
            self.assertEqual(store.windows(item.account_key), [])
            store.close()

    def test_plan_usage_preserves_the_exact_weekly_window(self):
        with TemporaryDirectory() as directory:
            store = HistoryStore(Path(directory) / "history.sqlite")
            start = datetime(2025, 1, 6, tzinfo=timezone.utc)
            reset = start + timedelta(days=7)
            item = Observation(
                "u",
                "w",
                Decimal(100),
                Decimal(8),
                reset,
                start + timedelta(days=1),
                start,
                UsageMetric.PLAN_USAGE,
            )
            result = store.commit(item, Schedule(), Thresholds(), "UTC")
            restored = store.observations(result.window.id)[0]
            self.assertEqual(result.window.start, start)
            self.assertEqual(result.window.metric, UsageMetric.PLAN_USAGE)
            self.assertEqual(restored.metric, UsageMetric.PLAN_USAGE)
            self.assertEqual(restored.window_start, start)
            store.close()

    def test_changed_period_boundaries_preserve_history_and_reset_alerts(self):
        start = datetime(2025, 1, 6, tzinfo=timezone.utc)
        end = start + timedelta(days=7)
        cases = (
            (
                "early renewal",
                UsageMetric.PLAN_USAGE,
                start + timedelta(days=2),
                end + timedelta(days=2),
            ),
            (
                "earlier reset",
                UsageMetric.PLAN_USAGE,
                start - timedelta(days=1),
                end - timedelta(days=1),
            ),
            (
                "changed duration",
                UsageMetric.PLAN_USAGE,
                start + timedelta(days=1),
                end,
            ),
            ("credit reset", UsageMetric.CREDITS, None, end + timedelta(days=2)),
            ("scheduled reset", UsageMetric.PLAN_USAGE, end, end + timedelta(days=7)),
        )
        for name, metric, new_start, new_end in cases:
            with (
                self.subTest(name=name),
                TemporaryDirectory() as directory,
                ExitStack() as resources,
            ):
                path = Path(directory) / "history.sqlite"
                store = HistoryStore(path)
                resources.callback(store.close)
                schedule = Schedule(mode=UsageMode.PERSONAL)
                initial = Observation(
                    "u",
                    "w",
                    Decimal(100),
                    Decimal(10),
                    end,
                    start + timedelta(days=1),
                    start if metric is UsageMetric.PLAN_USAGE else None,
                    metric,
                )
                old = store.commit(initial, schedule, Thresholds(), "UTC")
                old_readings = store.observations(old.window.id)
                current = Observation(
                    "u",
                    "w",
                    Decimal(100),
                    Decimal(99),
                    new_end,
                    max(start + timedelta(days=2), new_start or start),
                    new_start,
                    metric,
                )
                new = store.commit(current, schedule, Thresholds(), "UTC")

                self.assertNotEqual(new.window.id, old.window.id)
                self.assertEqual(store.window(old.window.id), old.window)
                self.assertEqual(store.observations(old.window.id), old_readings)
                self.assertEqual(new.window.end, new_end)
                if new_start is not None:
                    self.assertEqual(new.window.start, new_start)
                self.assertEqual(new.evaluation.state, PaceState.CRITICAL)
                self.assertFalse(new.notify)
                self.assertEqual(
                    store.connection.execute(
                        "SELECT completed FROM windows WHERE id=?", (old.window.id,)
                    ).fetchone()[0],
                    1,
                )

                repeated = store.commit(current, schedule, Thresholds(), "UTC")
                self.assertEqual(repeated.window.id, new.window.id)
                self.assertEqual(len(store.observations(new.window.id)), 2)
                restored = HistoryStore(path)
                resources.callback(restored.close)
                self.assertEqual(restored.window(old.window.id), old.window)
                self.assertEqual(restored.observations(old.window.id), old_readings)
                self.assertEqual(len(restored.windows(initial.account_key)), 2)

    def test_mode_switch_preserves_observations_and_resets_alert_baseline(self):
        with TemporaryDirectory() as directory, ExitStack() as resources:
            path = Path(directory) / "history.sqlite"
            store = HistoryStore(path)
            resources.callback(store.close)
            start = datetime(2025, 1, 10, 8, tzinfo=timezone.utc)
            at = start + timedelta(hours=9)
            end = start + timedelta(days=3, hours=9)
            item = Observation("u", "w", Decimal(100), Decimal(50), end, at, start)
            work = store.commit(item, Schedule(), Thresholds(), "UTC")
            self.assertEqual(work.evaluation.state, PaceState.ON_PACE)
            personal = Schedule(mode=UsageMode.PERSONAL)
            window = store.update_pacing(
                work.window.id, personal, Thresholds(), "Europe/Stockholm"
            )
            self.assertEqual(len(store.observations(window.id)), 1)
            self.assertEqual(window.timezone_name, "Europe/Stockholm")
            with closing(sqlite3.connect(path)) as connection:
                self.assertEqual(
                    connection.execute("SELECT usage_mode FROM windows").fetchone()[0],
                    "personal",
                )
            for minutes, used, notify in (
                (15, 50, False),
                (30, 0, False),
                (45, 90, True),
            ):
                with self.subTest(minutes=minutes):
                    result = store.commit(
                        Observation(
                            "u",
                            "w",
                            Decimal(100),
                            Decimal(used),
                            end,
                            at + timedelta(minutes=minutes),
                            start,
                        ),
                        personal,
                        Thresholds(),
                        "Europe/Stockholm",
                    )
                    self.assertEqual(result.window.id, window.id)
                    self.assertEqual(result.notify, notify)
            self.assertEqual(result.evaluation.state, PaceState.CRITICAL)
            restored = HistoryStore(path)
            resources.callback(restored.close)
            self.assertEqual(restored.window(window.id).schedule, personal)
            self.assertEqual(len(restored.observations(window.id)), 4)

    def test_mode_change_on_refresh_does_not_trigger_an_alert(self):
        with TemporaryDirectory() as directory, ExitStack() as resources:
            store = HistoryStore(Path(directory) / "history.sqlite")
            resources.callback(store.close)
            start = datetime(2025, 1, 10, 8, tzinfo=timezone.utc)
            at = start + timedelta(hours=9)
            end = start + timedelta(days=3, hours=9)
            item = Observation("u", "w", Decimal(100), Decimal(50), end, at, start)
            store.commit(item, Schedule(), Thresholds(), "UTC")
            result = store.commit(
                item, Schedule(mode=UsageMode.PERSONAL), Thresholds(), "UTC"
            )
            self.assertEqual(result.evaluation.state, PaceState.CRITICAL)
            self.assertFalse(result.notify)

    def test_completed_windows_keep_their_mode(self):
        with TemporaryDirectory() as directory, ExitStack() as resources:
            store = HistoryStore(Path(directory) / "history.sqlite")
            resources.callback(store.close)
            start = datetime(2025, 1, 6, tzinfo=timezone.utc)
            end = start + timedelta(days=7)
            old = store.commit(
                Observation("u", "w", Decimal(100), Decimal(10), end, start, start),
                Schedule(),
                Thresholds(),
                "UTC",
            )
            current = store.commit(
                Observation(
                    "u",
                    "w",
                    Decimal(100),
                    Decimal(10),
                    end + timedelta(days=7),
                    end,
                    end,
                ),
                Schedule(),
                Thresholds(),
                "UTC",
            )
            store.update_pacing(
                current.window.id,
                Schedule(mode=UsageMode.PERSONAL),
                Thresholds(),
                "UTC",
            )
            self.assertEqual(store.window(old.window.id).schedule.mode, UsageMode.WORK)
            self.assertEqual(
                store.window(current.window.id).schedule.mode, UsageMode.PERSONAL
            )
