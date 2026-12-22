from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from codex_credit_monitor_windows.domain import (
    Observation,
    Schedule,
    UsageMetric,
    UsageMode,
)
from codex_credit_monitor_windows.graph import (
    FIVE_HOUR,
    GUIDE,
    USAGE,
    WEEKLY,
    UsageGraph,
    daily_observations,
)
from codex_credit_monitor_windows.storage import Window


UTC = ZoneInfo("UTC")


def observation(at: datetime, used: str) -> Observation:
    return Observation(
        "user",
        "workspace",
        Decimal("100"),
        Decimal(used),
        datetime(2025, 2, 1, tzinfo=UTC),
        at,
    )


class DailyObservationTests(TestCase):
    def test_graph_uses_only_the_latest_observation_for_each_local_day(self):
        earlier = observation(datetime(2025, 1, 8, 9, tzinfo=UTC), "20")
        latest = observation(datetime(2025, 1, 8, 17, tzinfo=UTC), "30")
        next_day = observation(datetime(2025, 1, 9, 9, tzinfo=UTC), "40")

        self.assertEqual(
            daily_observations([next_day, earlier, latest], UTC), [latest, next_day]
        )


class GraphWindowTests(TestCase):
    def setUp(self):
        self.start = datetime(2025, 1, 8, tzinfo=UTC)
        self.end = self.start + timedelta(days=7)
        self.graph = Mock(spec=UsageGraph)
        self.graph._draw_header.return_value = 42
        self.graph._draw_allocation.side_effect = (
            lambda *args: UsageGraph._draw_allocation(self.graph, *args)
        )
        self.graph.winfo_width.return_value = 520
        self.graph.winfo_height.return_value = 300
        self.graph.window_data = Window(
            1,
            "account",
            self.start,
            self.end,
            "UTC",
            Schedule(mode=UsageMode.PERSONAL),
        )

    def usage_lines(self):
        return [
            call
            for call in self.graph.create_line.call_args_list
            if call.kwargs.get("fill") == USAGE
        ]

    def test_old_readings_are_not_clamped_onto_the_start_of_the_graph(self):
        old = observation(self.start - timedelta(days=1), "19")
        first = observation(self.start, "10")
        latest = observation(self.start + timedelta(days=1), "16")
        outside = replace(observation(self.end, "90"), limit=Decimal(200))
        self.graph.observations = [old, first, latest, outside]

        UsageGraph.draw(self.graph)

        self.graph.create_oval.assert_called_once()
        self.graph.create_rectangle.assert_called_once()
        lines = self.usage_lines()
        self.assertEqual(len(lines), 1)
        # A 520 x 300 canvas has a 448 x 224 plot starting at (54, 42).
        expected = (54, 42 + 224 * 0.9, 118, 42 + 224 * 0.84)
        for actual, value in zip(lines[0].args, expected):
            self.assertAlmostEqual(actual, value)

    def test_history_uses_each_readings_own_credit_or_budget_limit(self):
        for metric in (UsageMetric.CREDITS, UsageMetric.USD):
            with self.subTest(metric=metric):
                self.graph.create_line.reset_mock()
                self.graph.window_data = replace(self.graph.window_data, metric=metric)
                self.graph.observations = [
                    replace(
                        observation(self.start, "2300"),
                        limit=Decimal(10000),
                        metric=metric,
                    ),
                    replace(
                        observation(self.start + timedelta(days=3), "100"),
                        limit=Decimal(400),
                        metric=metric,
                    ),
                ]

                UsageGraph.draw(self.graph)

                (line,) = self.usage_lines()
                self.assertAlmostEqual(line.args[1], 42 + 224 * (1 - 0.23))
                self.assertAlmostEqual(line.args[3], 42 + 224 * (1 - 0.25))

    def test_history_is_solid_from_period_start_including_long_gaps(self):
        self.graph.observations = [
            observation(self.start + timedelta(hours=12), "10"),
            observation(self.start + timedelta(days=6), "30"),
        ]

        UsageGraph.draw(self.graph)

        lines = self.usage_lines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].args[:2], (54, 266))
        self.assertEqual(lines[0].args[2:], lines[1].args[:2])
        for line in lines:
            self.assertNotIn("dash", line.kwargs)
            self.assertEqual(line.kwargs["width"], 3)

    def test_window_filter_runs_before_selecting_the_last_reading_of_each_day(self):
        self.graph.window_data = replace(
            self.graph.window_data,
            start=self.start + timedelta(hours=12),
            end=self.end + timedelta(hours=12),
        )
        valid = observation(self.end + timedelta(hours=11), "16")
        at_reset = observation(self.end + timedelta(hours=12), "0")
        after_reset = observation(self.end + timedelta(hours=13), "1")
        self.graph.observations = [valid, at_reset, after_reset]

        UsageGraph.draw(self.graph)

        self.graph.create_oval.assert_not_called()
        self.graph.create_rectangle.assert_called_once()
        _, top, _, bottom = self.graph.create_rectangle.call_args.args
        self.assertAlmostEqual((top + bottom) / 2, 42 + 224 * 0.84)

    def test_no_usage_is_drawn_when_all_readings_are_outside_the_window(self):
        self.graph.observations = [
            observation(self.start - timedelta(microseconds=1), "19"),
            observation(self.end, "0"),
        ]

        UsageGraph.draw(self.graph)

        self.assertEqual(self.usage_lines(), [])
        self.graph.create_oval.assert_not_called()
        self.graph.create_rectangle.assert_not_called()
        self.assertTrue(
            any(
                "history" in call.kwargs.get("text", "").lower()
                for call in self.graph.create_text.call_args_list
            )
        )

    def test_date_labels_use_the_window_timezone(self):
        window = replace(
            self.graph.window_data,
            timezone_name="America/New_York",
        )

        UsageGraph._draw_time_grid(
            self.graph,
            window,
            lambda at, _fraction: ((at - window.start).total_seconds(), 0),
            42,
            224,
        )

        labels = [
            call.kwargs.get("text") for call in self.graph.create_text.call_args_list
        ]
        self.assertIn("07 Jan", labels)

    def test_graph_fits_reduced_height_in_a_compact_window(self):
        self.graph.winfo_height.return_value = 200
        self.graph.observations = [observation(self.start, "10")]

        UsageGraph.draw(self.graph)

        # Leave room for the header and date labels inside the actual canvas.
        self.assertEqual(self.graph._draw_time_grid.call_args.args[2:], (42, 124))
        _, top, _, bottom = self.graph.create_rectangle.call_args.args
        self.assertGreaterEqual(top, 42)
        self.assertLess(bottom, 200 - 34)

    def plan_series(self, hours, elapsed, used):
        now = self.start + timedelta(days=1)
        start = now - elapsed
        window = replace(
            self.graph.window_data,
            start=start,
            end=start + timedelta(hours=hours),
            metric=UsageMetric.PLAN_USAGE,
        )
        readings = [
            replace(
                observation(at, amount),
                window_start=start,
                reset_at=window.end,
                metric=window.metric,
            )
            for at, amount in [(start, "0"), (now, used)]
        ]
        return window, readings

    def draw_plan(self, selected, companion):
        graph = UsageGraph.__new__(UsageGraph)
        graph.winfo_width = Mock(return_value=588)
        graph.winfo_height = Mock(return_value=300)
        graph.bbox = Mock(
            side_effect=[
                (54, 22, 148, 38),
                (166, 22, 260, 38),
                (278, 22, 410, 38),
                (428, 22, 510, 38),
            ]
        )
        for method in (
            "delete",
            "create_text",
            "create_line",
            "create_rectangle",
            "create_oval",
        ):
            setattr(graph, method, Mock())
        with patch("codex_credit_monitor_windows.graph.datetime") as clock:
            clock.now.return_value = self.start + timedelta(days=1)
            graph.update(*selected, companions=[companion])
        return graph

    def test_both_limits_use_solid_history_and_dotted_forecasts_in_plot_and_legend(
        self,
    ):
        short = self.plan_series(5, timedelta(hours=2), "20")
        weekly = self.plan_series(168, timedelta(hours=60), "78")
        graph = self.draw_plan(short, weekly)
        labels = {
            call.kwargs["text"]: call.kwargs["fill"]
            for call in graph.create_text.call_args_list
        }
        self.assertEqual(labels["5-hour used"], "#ffba36")
        self.assertEqual(labels["Weekly used"], "#2797ff")
        for color in (FIVE_HOUR, WEEKLY):
            with self.subTest(color=color):
                lines = {
                    call.kwargs.get("tags"): call.kwargs.get("dash")
                    for call in graph.create_line.call_args_list
                    if call.kwargs.get("fill") == color
                }
                self.assertIsNone(lines["limit-legend"])
                self.assertIsNone(lines["limit-history"])
                self.assertEqual(lines["pace-legend"], (2, 5))
                self.assertEqual(lines["forecast"], (2, 5))
                markers = [
                    call
                    for call in graph.create_oval.call_args_list
                    if call.kwargs.get("fill") == color
                ]
                self.assertEqual(len(markers), 2)

    def test_limits_use_their_own_elapsed_percentages_and_forecasts(self):
        short = self.plan_series(5, timedelta(hours=2, minutes=51), "29")
        weekly = self.plan_series(168, timedelta(hours=20, minutes=15), "12")
        for selected, companion in [(short, weekly), (weekly, short)]:
            with self.subTest(reference=selected[0].label):
                graph = self.draw_plan(selected, companion)
                lines = graph.create_line.call_args_list
                histories = [
                    c for c in lines if c.kwargs.get("tags") == "limit-history"
                ]
                forecasts = [c for c in lines if c.kwargs.get("tags") == "forecast"]
                self.assertEqual(len(histories), 2)
                self.assertEqual(len(forecasts), 2)
                for color, elapsed, used in [
                    (FIVE_HOUR, 171 / 300, 0.29),
                    (WEEKLY, 20.25 / 168, 0.12),
                ]:
                    (history,) = [c for c in histories if c.kwargs["fill"] == color]
                    (forecast,) = [c for c in forecasts if c.kwargs["fill"] == color]
                    self.assertEqual(history.args[:2], (54, 266))
                    self.assertAlmostEqual(history.args[-2], 54 + 516 * elapsed)
                    self.assertAlmostEqual(history.args[-1], 266 - 224 * used)
                    self.assertEqual(forecast.args[:2], history.args[-2:])
                    self.assertEqual(forecast.kwargs["dash"], (2, 5))
                    self.assertEqual(forecast.args[-2], 570)
                    self.assertAlmostEqual(
                        forecast.args[-1], 266 - 224 * used / elapsed
                    )
                guides = [
                    c.args
                    for c in lines
                    if c.kwargs.get("fill") == GUIDE and c.args[1] > 42
                ]
                self.assertEqual(guides, [(54, 266, 570, 42)])
                labels = [c.kwargs["text"] for c in graph.create_text.call_args_list]
                self.assertIn("Even pace", labels)
                self.assertIn("Forecasts", labels)
                self.assertEqual(labels[-5:], ["0%", "25%", "50%", "75%", "100%"])

    def test_new_short_period_has_no_forecast_until_its_second_reading(self):
        short, readings = self.plan_series(5, timedelta(minutes=5), "2")
        weekly = self.plan_series(168, timedelta(hours=20), "25")
        graph = self.draw_plan((short, readings[-1:]), weekly)
        forecasts = [
            c
            for c in graph.create_line.call_args_list
            if c.kwargs.get("tags") == "forecast"
        ]
        self.assertEqual(len(forecasts), 1)
        self.assertEqual(forecasts[0].kwargs["fill"], WEEKLY)
        self.assertLess(forecasts[0].args[-2], 570)
        self.assertEqual(forecasts[0].args[-1], 42)

    def test_dotted_forecast_uses_same_day_readings_and_expires_when_stale(self):
        self.graph.observations = [
            replace(observation(self.start, "20"), reset_at=self.end),
            replace(
                observation(self.start + timedelta(minutes=15), "30"),
                reset_at=self.end,
            ),
        ]
        with patch("codex_credit_monitor_windows.graph.datetime") as clock:
            clock.now.return_value = self.start + timedelta(minutes=15)
            UsageGraph.draw(self.graph)
            forecasts = [
                call
                for call in self.usage_lines()
                if call.kwargs.get("tags") == "forecast"
            ]
            self.assertEqual(len(forecasts), 1)
            self.assertEqual(forecasts[0].kwargs["dash"], (2, 5))
            start_x, start_y, end_x, end_y = forecasts[0].args
            self.assertAlmostEqual(start_x, 54 + 448 * 0.25 / 168)
            self.assertAlmostEqual(start_y, 42 + 224 * 0.7)
            self.assertAlmostEqual(end_x, 54 + 448 * 2 / 168, places=3)
            self.assertEqual(end_y, 42)

            clock.now.return_value += timedelta(minutes=30)
            self.graph.create_line.reset_mock()
            UsageGraph.draw(self.graph)
            self.assertFalse(
                any(
                    call.kwargs.get("tags") == "forecast" for call in self.usage_lines()
                )
            )
