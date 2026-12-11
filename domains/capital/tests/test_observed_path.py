"""Falsifiers for observed-mark path metrics (not broker executions)."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from ordivon_capital.research.observed_path import observe_path


class ObservedPathTests(unittest.TestCase):
    def test_equal_terminal_opposite_survival(self):
        stop = observe_path([100, 120, 50], side="short", delay=0, stop=.1, target=.4)
        target = observe_path([100, 90, 50], side="short", delay=0, stop=.1, target=.4)
        self.assertEqual(stop.terminal_mark_return, target.terminal_mark_return)
        self.assertEqual((stop.exit_reason, stop.exit_index, stop.exit_mark_return), ("stop", 1, -.2))
        self.assertEqual((target.exit_reason, target.exit_index, target.exit_mark_return), ("target", 2, .5))
        self.assertEqual((stop.held_mae, stop.held_mfe, stop.full_mfe), (.2, 0, .5))

    def test_delay_rebases_and_ignores_prior_crossing(self):
        r = observe_path([100, 125, 100, 80], side="short", delay=1, stop=.1, target=.2)
        self.assertEqual((r.entry_index, r.exit_index, r.exit_reason), (1, 2, "target"))
        self.assertEqual((r.exit_mark_return, r.terminal_mark_return, r.full_mae), (.2, .36, 0))

    def test_exact_touch_and_observed_gap(self):
        for side, marks in [("long", [100, 90, 150]), ("short", [100, 110, 50])]:
            with self.subTest(side=side):
                r = observe_path(marks, side=side, delay=0, stop=.1, target=.4)
                self.assertEqual((r.exit_reason, r.exit_mark_return), ("stop", -.1))
        r = observe_path([100, 80], side="long", delay=0, stop=.1, target=.4)
        self.assertEqual(r.exit_mark_return, -.2)

    def test_sign_symmetry_and_positive_scale(self):
        marks = [100, 105, 90, 101]
        a = observe_path(marks, side="long", delay=0, stop=.5, target=.5)
        b = observe_path(marks, side="short", delay=0, stop=.5, target=.5)
        scaled = observe_path([x * 19 for x in marks], side="long", delay=0, stop=.5, target=.5)
        self.assertEqual(a, scaled)
        self.assertEqual(a.exit_reason, "horizon")
        self.assertEqual((a.full_mae, a.full_mfe, a.terminal_mark_return), (b.full_mfe, b.full_mae, -b.terminal_mark_return))

    def test_invalid_inputs_fail(self):
        for marks in ([1], [1, 0], [1, float("nan")], [1, float("inf")], [True, 1], [1, -1]):
            with self.subTest(marks=marks), self.assertRaises(ValueError):
                observe_path(marks, side="long", delay=0, stop=.1, target=.1)
        for delay in (-1, 1, True):
            with self.subTest(delay=delay), self.assertRaises(ValueError):
                observe_path([1, 2], side="long", delay=delay, stop=.1, target=.1)
        for stop in (0, -.1, float("nan"), True):
            with self.subTest(stop=stop), self.assertRaises(ValueError):
                observe_path([1, 2], side="long", delay=0, stop=stop, target=.1)

    def test_public_cli_consumes_multiple_paths(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "paths.json"
            path.write_text('{"a":[100,120,50],"b":[100,90,50]}', encoding="utf-8")
            r = subprocess.run(
                [sys.executable, "-m", "ordivon_capital.research.observed_path",
                 "--input", str(path), "--side", "short", "--delay", "0",
                 "--stop", ".1", "--target", ".4"],
                capture_output=True, text=True, check=True,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
            )
            data = json.loads(r.stdout)
            self.assertEqual(data["effectBoundary"], "RESEARCH_ONLY")
            self.assertEqual({k: v["exit_reason"] for k,v in data["paths"].items()}, {"a": "stop", "b": "target"})


if __name__ == "__main__":
    unittest.main()
