"""Replay the retained R2 FOMC path results without refitting or broker effects."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from pathlib import Path

from ordivon_capital.research.observed_path import observe_path


def replay_fomc_r2(raw: bytes, expected_sha256: str) -> dict:
    """Consume exact archived R2 results; report descriptive mark returns only."""
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        raise ValueError("R2 source digest mismatch")
    data = json.loads(raw)
    hits, rows = data["hits"], data["rows"]
    if not isinstance(hits, list) or not hits or len(set(hits)) != len(hits):
        raise ValueError("unique event identities required")
    matrix = []
    for series in ("spot", "lever"):
        paths = {
            ident: [1 + value / 100 for value in rows[ident][series]]
            for ident in hits
            if rows[ident][series] is not None
        }
        if not paths or not all(len(p) == 21 and p[0] == 1 for p in paths.values()):
            raise ValueError("R2 requires normalized 21-mark paths")
        for side in ("long", "short"):
            for delay in (0, 1, 3, 5):
                observations = [
                    observe_path(p, side=side, delay=delay, stop=.1, target=.2)
                    for p in paths.values()
                ]
                matrix.append({
                    "series": series,
                    "side": side,
                    "delay_obs": delay,
                    "n": len(observations),
                    "stop": sum(z.exit_reason == "stop" for z in observations),
                    "target": sum(z.exit_reason == "target" for z in observations),
                    "horizon": sum(z.exit_reason == "horizon" for z in observations),
                    "terminal_positive": sum(z.terminal_mark_return > 0 for z in observations),
                    "positive_terminal_stopped": sum(
                        z.terminal_mark_return > 0 and z.exit_reason == "stop" for z in observations
                    ),
                    "mean_terminal_pct": round(100 * statistics.mean(z.terminal_mark_return for z in observations), 4),
                    "mean_exit_pct": round(100 * statistics.mean(z.exit_mark_return for z in observations), 4),
                    "mean_full_mae_pct": round(100 * statistics.mean(z.full_mae for z in observations), 4),
                })
    return {
        "effectBoundary": "RESEARCH_ONLY",
        "source_sha256": actual,
        "stop_fraction": .1,
        "target_fraction": .2,
        "scope": "DESCRIPTIVE_PREVIOUSLY_OBSERVED_VIX_INDEX_AND_SIMULATED_LEVERAGED_ROLL",
        "limitations": "Discrete marks; no fill, fees, funding, margin, or prospective holdout",
        "matrix": matrix,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    args = parser.parse_args()
    try:
        result = replay_fomc_r2(args.input.read_bytes(), args.expected_sha256)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
