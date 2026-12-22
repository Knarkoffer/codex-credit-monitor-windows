from __future__ import annotations

import tkinter as tk
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .domain import Observation, UsageMetric, UsageMode, limit_label, pace_guide_points
from .forecast import forecast_points
from .storage import Window


BACKGROUND = "#111315"
GRID = "#383d42"
MUTED = "#9ba3ad"
TEXT = "#e7ebf0"
USAGE = "#2797ff"
WEEKLY = "#ffba36"
GUIDE = "#35d56a"


def daily_observations(
    observations: list[Observation], zone: ZoneInfo
) -> list[Observation]:
    """Return the latest observation for each local calendar day."""
    latest_by_day: dict[object, Observation] = {}
    for observation in observations:
        day = observation.observed_at.astimezone(zone).date()
        previous = latest_by_day.get(day)
        if previous is None or observation.observed_at > previous.observed_at:
            latest_by_day[day] = observation
    return sorted(latest_by_day.values(), key=lambda item: item.observed_at)


class UsageGraph(tk.Canvas):
    def __init__(self, master: tk.Misc) -> None:
        super().__init__(
            master, height=300, background=BACKGROUND, highlightthickness=0
        )
        self.window_data: Window | None = None
        self.observations: list[Observation] = []
        self.companions: list[tuple[Window, list[Observation]]] = []
        self.bind("<Configure>", lambda _: self.draw())

    def update(
        self,
        window: Window,
        observations: list[Observation],
        *,
        companions: list[tuple[Window, list[Observation]]] | None = None,
    ) -> None:
        self.companions = companions or []
        self.window_data, self.observations = window, observations
        self.draw()

    def clear(self) -> None:
        self.companions = []
        self.window_data, self.observations = None, []
        self.draw()

    def draw(self) -> None:
        self.delete("all")
        width, height = max(self.winfo_width(), 520), max(self.winfo_height(), 150)
        left, right, bottom = 54, 18, 34
        window = self.window_data
        top = self._draw_header(left, width - right)
        plot_width, plot_height = width - left - right, height - top - bottom
        self._draw_horizontal_grid(left, top, plot_width, plot_height)
        # Older history may contain readings whose original period dates were
        # overwritten. Preserve them in storage, but never clamp them into view.
        observations = (
            [
                item
                for item in self.observations
                if window.start <= item.observed_at < window.end
            ]
            if window is not None
            else []
        )
        if window is None or not observations or window.end <= window.start:
            self.create_text(
                left + plot_width / 2,
                top + plot_height / 2,
                text="Usage history will appear after a successful refresh.",
                fill=MUTED,
                anchor="center",
                font=("Segoe UI", 10),
            )
            return

        zone = ZoneInfo(window.timezone_name)

        def point(
            at: datetime, fraction: float, period: Window = window
        ) -> tuple[float, float]:
            # Each limit spans the full width, even when their resets differ.
            x = left + plot_width * max(
                0, min(1, (at - period.start) / (period.end - period.start))
            )
            y = top + plot_height * (1 - max(0, min(1, fraction)))
            return x, y

        self._draw_time_grid(window, point, top, plot_height)
        plan = window.metric is UsageMetric.PLAN_USAGE
        if plan:
            guide = [point(window.start, 0), point(window.end, 1)]
        else:
            guide = [
                point(at, float(value / 100))
                for at, value in pace_guide_points(
                    window.start, window.end, window.schedule, zone
                )
            ]
        if len(guide) > 1:
            self.create_line(
                *[coordinate for item in guide for coordinate in item],
                fill=GUIDE,
                width=3,
                joinstyle="round",
            )

        series = [(window, observations)]
        if plan:
            series.extend(self.companions)
            series.sort(key=lambda pair: pair[0].seconds)
        now = datetime.now(timezone.utc)
        for period, readings in series:
            if plan:
                color, dash = self._limit_style(period.seconds)
                self._draw_limit(period, readings, point, color, dash)
            else:
                color = USAGE
                self._draw_allocation(daily_observations(readings, zone), period, point)

            projected = [
                point(at, float(percent / 100), period)
                for at, percent in forecast_points(
                    readings,
                    period.start,
                    period.schedule,
                    ZoneInfo(period.timezone_name),
                    now,
                )
            ]
            if len(projected) > 1:
                self.create_line(
                    *[coordinate for item in projected for coordinate in item],
                    fill=color,
                    width=2,
                    dash=(2, 5),
                    joinstyle="round",
                    tags="forecast",
                )

    def _draw_allocation(self, actual_observations, window, point) -> None:
        actual = [
            point(item.observed_at, float(item.used / item.limit))
            for item in actual_observations
        ]
        if actual:
            first_x, first_y = actual[0]
            start_x, start_y = point(window.start, 0)
            if first_x > start_x:
                self.create_line(
                    start_x,
                    start_y,
                    first_x,
                    first_y,
                    fill=USAGE,
                    width=3,
                    joinstyle="round",
                )
        for (start_x, start_y), (end_x, end_y) in zip(actual, actual[1:]):
            self.create_line(
                start_x,
                start_y,
                end_x,
                end_y,
                fill=USAGE,
                width=3,
                joinstyle="round",
            )
        for index, (x, y) in enumerate(actual):
            is_current = index == len(actual) - 1
            radius = 4 if is_current else 3
            if is_current:
                self.create_rectangle(
                    x - radius,
                    y - radius,
                    x + radius,
                    y + radius,
                    outline=USAGE,
                    fill=USAGE,
                )
            else:
                self.create_oval(
                    x - radius,
                    y - radius,
                    x + radius,
                    y + radius,
                    outline=USAGE,
                    fill=USAGE,
                )

    def _limit_style(self, seconds: int) -> tuple[str, tuple[int, ...]]:
        durations = {
            self.window_data.seconds,
            *(period.seconds for period, _ in self.companions),
        }
        secondary = seconds == 7 * 86400 or (
            len(durations) > 1
            and 7 * 86400 not in durations
            and seconds == max(durations)
        )
        return (WEEKLY, (7, 4)) if secondary else (USAGE, ())

    def _draw_limit(self, period, readings, point, color, dash) -> None:
        if not readings:
            return
        points = [
            point(item.observed_at, float(item.used / item.limit), period)
            for item in readings
        ]
        if len(points) > 1:
            self.create_line(
                *[coord for xy in points for coord in xy],
                fill=color,
                dash=dash,
                width=3,
                tags="limit-history",
            )
        x, y = points[-1]
        marker = self.create_oval if dash else self.create_rectangle
        marker(x - 4, y - 4, x + 4, y + 4, fill=color, outline=color, tags="limit-end")

    def _draw_header(self, left: int, right: int) -> int:
        """Return the plot's top edge after fitting the legend to the canvas."""
        plan = self.window_data and self.window_data.metric is UsageMetric.PLAN_USAGE
        self.create_text(
            left,
            15,
            text="USAGE VS. TIME ELAPSED" if plan else "USAGE OVER TIME",
            fill=TEXT,
            anchor="w",
            font=("Segoe UI", 9, "bold"),
        )
        forecast_colors = []
        if plan:
            durations = sorted(
                {
                    self.window_data.seconds,
                    *(period.seconds for period, _ in self.companions),
                }
            )
            x = left
            for seconds in durations:
                color, dash = self._limit_style(seconds)
                forecast_colors.append(color)
                self.create_line(x, 30, x + 20, 30, fill=color, dash=dash, width=3)
                marker = self.create_oval if dash else self.create_rectangle
                marker(x + 7, 27, x + 13, 33, fill=color, outline=color)
                label = self.create_text(
                    x + 26,
                    30,
                    text=limit_label(seconds).removesuffix(" limit") + " used",
                    fill=color,
                    anchor="w",
                    font=("Segoe UI", 9, "bold"),
                )
                x = self.bbox(label)[2] + 18
        else:
            forecast_colors.append(USAGE)
            self.create_line(left, 30, left + 14, 30, fill=USAGE, width=3)
            label = self.create_text(
                left + 20,
                30,
                text="Usage",
                fill=USAGE,
                anchor="w",
                font=("Segoe UI", 9, "bold"),
            )
            x = self.bbox(label)[2] + 18

        guide_label = "Calendar-time guide"
        if plan:
            guide_label = "Even pace"
        elif self.window_data and self.window_data.schedule.mode is UsageMode.WORK:
            guide_label = "Working-time guide"
        self.create_line(x, 30, x + 14, 30, fill=GUIDE, width=3, tags="pace-legend")
        guide = self.create_text(
            x + 20,
            30,
            text=guide_label,
            fill=GUIDE,
            anchor="w",
            font=("Segoe UI", 9, "bold"),
            tags="pace-legend",
        )
        forecast_x = self.bbox(guide)[2] + 18
        multiple = len(forecast_colors) > 1
        for color, y in zip(forecast_colors, (27, 33) if multiple else (30,)):
            self.create_line(
                forecast_x,
                y,
                forecast_x + 24,
                y,
                fill=color,
                width=2,
                dash=(2, 5),
                tags="pace-legend",
            )
        label = self.create_text(
            forecast_x + 30,
            30,
            text="Forecasts" if multiple else "Forecast",
            fill=TEXT if multiple else forecast_colors[0],
            anchor="w",
            font=("Segoe UI", 9, "bold"),
            tags="pace-legend",
        )
        _, y1, end, y2 = self.bbox(label)
        if end > right:
            self.move("pace-legend", left - x, y2 - y1 + 2)
            y2 += y2 - y1 + 2
        return max(42, y2 + 4)

    def _draw_horizontal_grid(
        self, left: int, top: int, plot_width: int, plot_height: int
    ) -> None:
        for percent in range(0, 101, 25):
            y = top + plot_height * (1 - percent / 100)
            self.create_line(left, y, left + plot_width, y, fill=GRID, width=1)
            self.create_text(
                left - 8,
                y,
                text=f"{percent}%",
                fill=MUTED,
                anchor="e",
                font=("Segoe UI", 9),
            )

    def _draw_time_grid(
        self, window: Window, point, top: int, plot_height: int
    ) -> None:
        duration = window.end - window.start
        zone = ZoneInfo(window.timezone_name)
        short = duration.total_seconds() <= 86400
        plan = window.metric is UsageMetric.PLAN_USAGE
        intervals = 5 if short and not plan else 4
        for index in range(intervals + 1):
            at = window.start + duration * index / intervals
            x, _ = point(at, 0)
            self.create_line(x, top, x, top + plot_height, fill=GRID, dash=(3, 5))
            self.create_text(
                x,
                top + plot_height + 12,
                text=(
                    f"{index * 100 // intervals}%"
                    if plan
                    else at.astimezone(zone).strftime("%H:%M" if short else "%d %b")
                ),
                fill=MUTED,
                anchor="ne" if index == intervals else "n",
                font=("Segoe UI", 9),
            )
