"""Research-only valuation at observed marks, not a fill or liquidation engine."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from math import isfinite
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class ObservedPath:
    entry_index: int
    exit_index: int
    exit_reason: Literal["stop", "target", "horizon"]
    terminal_mark_return: float
    exit_mark_return: float
    full_mae: float
    full_mfe: float
    held_mae: float
    held_mfe: float


def _positive(value: int | float) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("positive finite numeric price or barrier required")
    if not isfinite(value) or value <= 0:
        raise ValueError("positive finite numeric price or barrier required")
    return Fraction(str(value))


def observe_path(
    prices: Sequence[int | float],
    *,
    side: Literal["long", "short"],
    delay: int,
    stop: float,
    target: float,
) -> ObservedPath:
    """Evaluate a fixed-entry, fixed-barrier path at discrete observed marks.

    Delay is an observation count, not clock time. Signed linear mark returns
    are relative to entry notional; no fees, funding, fill, margin, or
    intra-observation crossing is inferred. Full excursions are counterfactual
    after exit, while held excursions terminate at the observed exit.
    """
    if side not in ("long", "short"):
        raise ValueError("side must be long or short")
    if type(delay) is not int or not 0 <= delay < len(prices) - 1:
        raise ValueError("entry requires at least one later observation")
    adverse, favorable = _positive(stop), _positive(target)
    marks = tuple(_positive(x) for x in prices)
    entry = marks[delay]
    sign = 1 if side == "long" else -1
    returns = tuple(sign * (p / entry - 1) for p in marks[delay:])
    exit_offset = len(returns) - 1
    reason: Literal["stop", "target", "horizon"] = "horizon"
    for i, r in enumerate(returns[1:], start=1):
        if r <= -adverse:
            exit_offset, reason = i, "stop"
            break
        if r >= favorable:
            exit_offset, reason = i, "target"
            break
    held = returns[: exit_offset + 1]
    return ObservedPath(
        entry_index=delay,
        exit_index=delay + exit_offset,
        exit_reason=reason,
        terminal_mark_return=float(returns[-1]),
        exit_mark_return=float(returns[exit_offset]),
        full_mae=float(-min(returns)),
        full_mfe=float(max(returns)),
        held_mae=float(-min(held)),
        held_mfe=float(max(held)),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="JSON object: path ID -> ordered positive marks")
    parser.add_argument("--side", choices=("long", "short"), required=True)
    parser.add_argument("--delay", type=int, required=True)
    parser.add_argument("--stop", type=float, required=True)
    parser.add_argument("--target", type=float, required=True)
    args = parser.parse_args()
    try:
        paths = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(paths, dict) or not paths:
            raise ValueError("nonempty path object required")
        if not all(isinstance(p, list) for p in paths.values()):
            raise ValueError("each path must be an ordered list of marks")
        results = {
            ident: asdict(observe_path(p, side=args.side, delay=args.delay, stop=args.stop, target=args.target))
            for ident, p in paths.items()
        }
        print(json.dumps({"effectBoundary": "RESEARCH_ONLY", "paths": results}, sort_keys=True, allow_nan=False))
    except (ValueError, TypeError, OverflowError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
