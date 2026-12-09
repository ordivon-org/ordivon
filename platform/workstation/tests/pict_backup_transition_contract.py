"""Explicit native PICT consumer; pure transition policy, no backup dispatch."""

from __future__ import annotations

import csv
import io
import itertools
import os
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from postgresql import backup_transition as policy

FACTORS = {
    "kind": ("full", "diff", "incr"),
    "size": ("small", "medium", "large"),
    "deadline": ("elapsed", "valid", "limit", "far", "naive"),
    "disk": ("below", "exact", "above"),
    "memory": ("below", "exact", "above"),
}


def triples(rows):
    return {
        (positions, tuple(row[i] for i in positions))
        for row in rows
        for positions in itertools.combinations(range(len(FACTORS)), 3)
    }


class NativePictBackupTransitionContract(unittest.TestCase):
    def test_three_way_capacity_and_deadline(self):
        with tempfile.TemporaryDirectory(prefix="pict-backup-transition-") as directory:
            model = Path(directory) / "capacity.pict"
            model.write_text(
                "\n".join(f"{name}: {', '.join(values)}" for name, values in FACTORS.items()) + "\n"
            )
            result = subprocess.run(
                [os.environ["ORDIVON_PICT_EXECUTABLE"], str(model), "/o:3"],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
        rows = list(csv.reader(io.StringIO(result.stdout), delimiter="\t"))
        self.assertEqual(rows.pop(0), list(FACTORS))
        full = set(itertools.product(*FACTORS.values()))
        self.assertTrue(set(map(tuple, rows)) <= full)
        required = triples(full)
        self.assertEqual(triples(rows), required)

        now = datetime(2026, 1, 1, tzinfo=UTC)
        deadlines = {
            "elapsed": now,
            "valid": now + timedelta(days=1),
            "limit": now + timedelta(days=14),
            "far": now + timedelta(days=14, seconds=1),
            "naive": now.replace(tzinfo=None),
        }
        sizes = {"small": 1, "medium": 7_000_000_000, "large": 50_000_000_000}
        offsets = {"below": -1, "exact": 0, "above": 1}
        accepted = 0
        for kind, size_name, deadline, disk, memory in rows:
            size = sizes[size_name]
            free = 3 * size + 8 * (1 << 30) + offsets[disk]
            available = (1 << 30) + offsets[memory]
            qualified = deadline in {"valid", "limit"} and disk != "below" and memory != "below"
            with self.subTest(
                kind=kind, size=size_name, deadline=deadline, disk=disk, memory=memory
            ):
                args = ({"type": kind, "size": size}, now, deadlines[deadline], free, available)
                if qualified:
                    actual = policy.transition_args(*args)
                    self.assertEqual(
                        actual[-5:],
                        (
                            f"--type={kind}",
                            "--no-expire-auto",
                            "--process-max=1",
                            "--log-level-console=info",
                            "backup",
                        ),
                    )
                    accepted += 1
                else:
                    with self.assertRaises(policy.Unqualified):
                        policy.transition_args(*args)
        self.assertGreater(accepted, 0)
        self.assertLess(accepted, len(rows))
        print(
            f"PICT native: {len(rows)}/{len(full)} configurations, "
            f"{len(required)} three-way tuples, {accepted} accepted, "
            f"{len(rows) - accepted} rejected"
        )
