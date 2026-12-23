from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from .domain import (
    Evaluation,
    Observation,
    PaceState,
    Schedule,
    Thresholds,
    UsageMetric,
    UsageMode,
    evaluate,
    limit_label,
    limit_seconds,
    previous_calendar_month,
)
from .settings import app_data_home


PERIOD_TIMESTAMP_TOLERANCE = timedelta(seconds=1)


def _same_boundary(first: datetime, second: datetime) -> bool:
    return abs(first - second) <= PERIOD_TIMESTAMP_TOLERANCE


@dataclass(frozen=True)
class Window:
    id: int
    account_key: str
    start: datetime
    end: datetime
    timezone_name: str
    schedule: Schedule
    metric: UsageMetric = UsageMetric.CREDITS

    @property
    def seconds(self) -> int:
        return limit_seconds(self.metric, self.start, self.end)

    @property
    def label(self) -> str:
        if self.metric is UsageMetric.USD:
            return "Budget (USD)"
        return limit_label(self.seconds)


@dataclass(frozen=True)
class CommitResult:
    window: Window
    observation: Observation
    evaluation: Evaluation
    notify: bool


class HistoryStore:
    def __init__(self, path: Path | None = None) -> None:
        database = path or app_data_home() / "history.sqlite"
        database.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(database)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA journal_mode = WAL")
        with self.connection:
            self.connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts(account_key TEXT PRIMARY KEY, user_id TEXT NOT NULL, workspace_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS windows(id INTEGER PRIMARY KEY, account_key TEXT NOT NULL REFERENCES accounts(account_key), start_at TEXT NOT NULL, end_at TEXT NOT NULL, timezone TEXT NOT NULL, start_minutes INTEGER NOT NULL, end_minutes INTEGER NOT NULL, completed INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY, window_id INTEGER NOT NULL REFERENCES windows(id), account_key TEXT NOT NULL, observed_at TEXT NOT NULL, limit_text TEXT NOT NULL, used_text TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS notification_state(window_id INTEGER PRIMARY KEY, armed INTEGER NOT NULL, last_state TEXT NOT NULL);
            """
            )
            self.connection.execute("BEGIN")
            if "metric" not in {
                row["name"]
                for row in self.connection.execute("PRAGMA table_info(windows)")
            }:
                self.connection.execute(
                    "ALTER TABLE windows ADD COLUMN metric TEXT NOT NULL DEFAULT 'credits'"
                )
            if "usage_mode" not in {
                row["name"]
                for row in self.connection.execute("PRAGMA table_info(windows)")
            }:
                self.connection.execute(
                    "ALTER TABLE windows ADD COLUMN usage_mode TEXT NOT NULL DEFAULT 'work'"
                )
            if "series_seconds" not in {
                row["name"]
                for row in self.connection.execute("PRAGMA table_info(windows)")
            }:
                self.connection.execute(
                    "ALTER TABLE windows ADD COLUMN series_seconds INTEGER NOT NULL DEFAULT 0"
                )
                self.connection.execute(
                    """
                    UPDATE windows SET series_seconds=ROUND((julianday(end_at)-julianday(start_at))*86400)
                    WHERE metric='plan_usage'
                """
                )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS window_series ON windows(account_key, series_seconds, completed)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS reading_time ON observations(window_id, observed_at)"
            )
            if any(
                row["name"] == "account_key" and row["pk"]
                for row in self.connection.execute(
                    "PRAGMA table_info(notification_state)"
                )
            ):
                self.connection.execute(
                    "ALTER TABLE notification_state RENAME TO old_notification_state"
                )
                self.connection.execute(
                    "CREATE TABLE notification_state(window_id INTEGER PRIMARY KEY, armed INTEGER NOT NULL, last_state TEXT NOT NULL)"
                )
                self.connection.execute(
                    "INSERT INTO notification_state SELECT window_id,armed,last_state FROM old_notification_state"
                )
                self.connection.execute("DROP TABLE old_notification_state")
        self._repair_split_periods(database)

    def _repair_split_periods(self, database: Path) -> None:
        """Rejoin adjacent periods split by timestamp jitter, preserving readings."""
        previous: dict[tuple[str, int], Window] = {}
        merges: list[tuple[Window, Window]] = []
        for row in self.connection.execute("SELECT * FROM windows ORDER BY id"):
            current = self._decode(row)
            key = (current.account_key, current.seconds)
            older = previous.get(key)
            if (
                older is not None
                and older.metric is current.metric
                and older.schedule == current.schedule
                and older.timezone_name == current.timezone_name
                and _same_boundary(older.start, current.start)
                and _same_boundary(older.end, current.end)
                and max(older.start, current.start) < min(older.end, current.end)
            ):
                merges.append((older, current))
                current = replace(current, start=older.start, end=older.end)
            previous[key] = current
        if not merges:
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup_path = database.with_name(
            f"{database.name}.before-period-repair-{stamp}.bak"
        )
        backup = sqlite3.connect(backup_path)
        try:
            self.connection.backup(backup)
        finally:
            backup.close()
        with self.connection:
            for older, current in merges:
                self.connection.execute(
                    "UPDATE observations SET window_id=? WHERE window_id=?",
                    (current.id, older.id),
                )
                self.connection.execute(
                    "UPDATE OR IGNORE notification_state SET window_id=? WHERE window_id=?",
                    (current.id, older.id),
                )
                self.connection.execute(
                    "UPDATE windows SET start_at=?,end_at=? WHERE id=?",
                    (_iso(older.start), _iso(older.end), current.id),
                )
                self.connection.execute(
                    "DELETE FROM notification_state WHERE window_id=?", (older.id,)
                )
                self.connection.execute("DELETE FROM windows WHERE id=?", (older.id,))

    def close(self) -> None:
        self.connection.close()

    def commit(
        self,
        observation: Observation,
        schedule: Schedule,
        thresholds: Thresholds,
        timezone_name: str,
    ) -> CommitResult:
        return self.commit_snapshot(
            (observation,), schedule, thresholds, timezone_name
        )[0]

    def commit_snapshot(
        self,
        observations: tuple[Observation, ...],
        schedule: Schedule,
        thresholds: Thresholds,
        timezone_name: str,
    ) -> tuple[CommitResult, ...]:
        zone = ZoneInfo(timezone_name)
        with self.connection:
            results = tuple(
                self._record(item, schedule, thresholds, zone) for item in observations
            )
            # The response contains the active allowances for this workspace.
            active = [r.window.id for r in results]
            placeholders = ",".join("?" for _ in active)
            self.connection.execute(
                f"UPDATE windows SET completed=1 WHERE account_key=? AND completed=0 AND id NOT IN ({placeholders})",
                (observations[0].account_key, *active),
            )
            return results

    def _record(
        self,
        observation: Observation,
        schedule: Schedule,
        thresholds: Thresholds,
        zone: ZoneInfo,
    ) -> CommitResult:
        timezone_name = zone.key
        self.connection.execute(
            "INSERT OR IGNORE INTO accounts(account_key,user_id,workspace_id) VALUES(?,?,?)",
            (
                observation.account_key,
                observation.user_id,
                observation.workspace_id,
            ),
        )
        seconds = limit_seconds(
            observation.metric, observation.window_start, observation.reset_at
        )
        window = self._current_window(observation.account_key, seconds)
        # A changed reset or explicit start identifies a separate period,
        # even when it arrives before the previous period was due to end.
        # Keep the previous dates attached to their recorded observations.
        is_new = (
            window is None
            or observation.observed_at >= window.end
            or observation.metric is not window.metric
            or not _same_boundary(observation.reset_at, window.end)
            or (
                observation.window_start is not None
                and not _same_boundary(observation.window_start, window.start)
            )
        )
        if is_new:
            if window:
                self.connection.execute(
                    "UPDATE windows SET completed=1 WHERE id=?", (window.id,)
                )
            start = observation.window_start or previous_calendar_month(
                observation.reset_at, zone
            )
            cursor = self.connection.execute(
                "INSERT INTO windows(account_key,start_at,end_at,timezone,start_minutes,end_minutes,completed,metric,usage_mode,series_seconds) VALUES(?,?,?,?,?,?,0,?,?,?)",
                (
                    observation.account_key,
                    _iso(start),
                    _iso(observation.reset_at),
                    timezone_name,
                    schedule.start_minutes,
                    schedule.end_minutes,
                    observation.metric.value,
                    schedule.mode.value,
                    seconds,
                ),
            )
            window = Window(
                cursor.lastrowid,
                observation.account_key,
                start,
                observation.reset_at,
                timezone_name,
                schedule,
                observation.metric,
            )
        self.connection.execute(
            "INSERT INTO observations(window_id,account_key,observed_at,limit_text,used_text) VALUES(?,?,?,?,?)",
            (
                window.id,
                observation.account_key,
                _iso(observation.observed_at),
                str(observation.limit),
                str(observation.used),
            ),
        )
        pacing_changed = (
            window.schedule != schedule or window.timezone_name != timezone_name
        )
        if pacing_changed:
            window = self._set_pacing(window, schedule, timezone_name)
        evaluation = evaluate(
            observation,
            observation.observed_at,
            window.start,
            schedule,
            thresholds,
            zone,
        )
        return CommitResult(
            window,
            observation,
            evaluation,
            self._update_notification(
                window.id,
                evaluation,
                is_new or pacing_changed,
            ),
        )

    def update_pacing(
        self,
        window_id: int,
        schedule: Schedule,
        thresholds: Thresholds,
        timezone_name: str,
    ) -> Window:
        """Apply settings without inventing another usage observation or alert."""
        zone = ZoneInfo(timezone_name)
        with self.connection:
            window = self._set_pacing(self.window(window_id), schedule, timezone_name)
            observations = self.observations(window_id)
            if observations:
                latest = observations[-1]
                evaluation = evaluate(
                    latest, latest.observed_at, window.start, schedule, thresholds, zone
                )
                self._update_notification(window.id, evaluation, True)
            return window

    def _set_pacing(
        self, window: Window, schedule: Schedule, timezone_name: str
    ) -> Window:
        self.connection.execute(
            "UPDATE windows SET start_minutes=?,end_minutes=?,usage_mode=?,timezone=? WHERE id=?",
            (
                schedule.start_minutes,
                schedule.end_minutes,
                schedule.mode.value,
                timezone_name,
                window.id,
            ),
        )
        return replace(window, schedule=schedule, timezone_name=timezone_name)

    def observations(
        self, window_id: int, start: datetime | None = None, end: datetime | None = None
    ) -> list[Observation]:
        window = self.window(window_id)
        bounds = ""
        params = [window_id]
        if start is not None and end is not None:
            bounds = " AND o.observed_at>=? AND o.observed_at<?"
            params.extend((_iso(start), _iso(end)))
        rows = self.connection.execute(
            "SELECT a.user_id,a.workspace_id,o.limit_text,o.used_text,o.observed_at FROM observations o JOIN accounts a ON a.account_key=o.account_key WHERE o.window_id=?"
            + bounds
            + " ORDER BY o.observed_at, o.id",
            params,
        ).fetchall()
        return [
            Observation(
                row["user_id"],
                row["workspace_id"],
                Decimal(row["limit_text"]),
                Decimal(row["used_text"]),
                window.end,
                _datetime(row["observed_at"]),
                window.start,
                window.metric,
            )
            for row in rows
        ]

    def companion_periods(
        self, window: Window
    ) -> list[tuple[Window, list[Observation]]]:
        """Pair limits from the selected period's last refresh, as of that refresh."""
        if window.metric is not UsageMetric.PLAN_USAGE:
            return []
        at = self.connection.execute(
            """SELECT MAX(observed_at) FROM observations
               WHERE window_id=? AND observed_at>=? AND observed_at<?""",
            (window.id, _iso(window.start), _iso(window.end)),
        ).fetchone()[0]
        if at is None:
            return []
        # All limits from a single response have the same observation time.
        # A week may span many five-hour windows, but only one belongs here.
        rows = self.connection.execute(
            """
            SELECT w.* FROM windows w
            WHERE w.account_key=? AND w.metric='plan_usage' AND w.series_seconds<>?
              AND w.start_at<=? AND w.end_at>?
              AND EXISTS (SELECT 1 FROM observations o
                          WHERE o.window_id=w.id AND o.observed_at=?)
            ORDER BY w.series_seconds
            """,
            (window.account_key, window.seconds, at, at, at),
        )
        end = _datetime(at) + timedelta(microseconds=1)
        periods = []
        for row in rows:
            period = self._decode(row)
            periods.append((period, self.observations(period.id, period.start, end)))
        return periods

    def windows(self, account_key: str) -> list[Window]:
        return [
            self._decode(row)
            for row in self.connection.execute(
                "SELECT * FROM windows WHERE account_key=? ORDER BY end_at DESC",
                (account_key,),
            )
        ]

    def window(self, window_id: int) -> Window:
        row = self.connection.execute(
            "SELECT * FROM windows WHERE id=?", (window_id,)
        ).fetchone()
        if row is None:
            raise KeyError(window_id)
        return self._decode(row)

    def delete_all(self) -> None:
        with self.connection:
            self.connection.executescript(
                "DELETE FROM notification_state; DELETE FROM observations; DELETE FROM windows; DELETE FROM accounts;"
            )

    def _current_window(self, account_key: str, seconds: int) -> Window | None:
        row = self.connection.execute(
            "SELECT * FROM windows WHERE account_key=? AND series_seconds=? AND completed=0 ORDER BY id DESC LIMIT 1",
            (account_key, seconds),
        ).fetchone()
        return self._decode(row) if row else None

    @staticmethod
    def _decode(row: sqlite3.Row) -> Window:
        return Window(
            row["id"],
            row["account_key"],
            _datetime(row["start_at"]),
            _datetime(row["end_at"]),
            row["timezone"],
            Schedule(
                row["start_minutes"], row["end_minutes"], UsageMode(row["usage_mode"])
            ),
            UsageMetric(row["metric"]),
        )

    def _update_notification(
        self, window_id: int, evaluation: Evaluation, baseline: bool
    ) -> bool:
        row = self.connection.execute(
            "SELECT armed,last_state FROM notification_state WHERE window_id=?",
            (window_id,),
        ).fetchone()
        critical, notify = evaluation.state is PaceState.CRITICAL, False
        if baseline or row is None:
            armed = not critical
        else:
            armed = bool(row["armed"])
            if (
                not armed
                and evaluation.critical_threshold is not None
                and evaluation.difference <= evaluation.critical_threshold - 1
            ):
                armed = True
            elif armed and critical and row["last_state"] != PaceState.CRITICAL.value:
                armed, notify = False, True
        self.connection.execute(
            "INSERT INTO notification_state(window_id,armed,last_state) VALUES(?,?,?) ON CONFLICT(window_id) DO UPDATE SET armed=excluded.armed,last_state=excluded.last_state",
            (window_id, int(armed), evaluation.state.value),
        )
        return notify


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _datetime(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(timezone.utc)
