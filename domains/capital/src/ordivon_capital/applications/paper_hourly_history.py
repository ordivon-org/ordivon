"""Public completed-hour history and exact gap closure for the existing paper policy."""
from __future__ import annotations

import json
from collections.abc import Callable
from decimal import Decimal

from ordivon_capital.research.paper_hourly_policy import HOUR_MS, WINDOW, HourlyPaperState


def latest_complete_close(server_ms: int) -> int:
    if type(server_ms) is not int or server_ms < HOUR_MS * WINDOW:
        raise ValueError("invalid venue clock")
    return server_ms // HOUR_MS * HOUR_MS - 1


def catch_up(
    state: HourlyPaperState,
    server_ms: int,
    page: Callable[[int, int, int], list],
    commit: Callable[[int, Decimal, HourlyPaperState, str], None],
) -> HourlyPaperState:
    """Commit only consecutive, completed bars; never fabricate missed executions."""
    last = latest_complete_close(server_ms)
    start = state.last_close_ms + 1 if state.last_close_ms is not None else last + 1 - WINDOW * HOUR_MS
    if start > last + 1:
        raise ValueError("venue time behind committed close")
    while start <= last:
        limit = min(1000, (last - start + 1) // HOUR_MS)
        rows = page(start, last, limit)
        if not isinstance(rows, list) or not rows or len(rows) > limit:
            raise ValueError("incomplete hourly page")
        for row in rows:
            if not isinstance(row, list) or len(row) < 7:
                raise ValueError("malformed hourly bar")
            end = start + HOUR_MS - 1
            if type(row[0]) is not int or type(row[6]) is not int or row[0] != start or row[6] != end or end > last:
                raise ValueError("missing, unordered, or unfinished hourly bar")
            if not isinstance(row[4], str):
                raise ValueError("non-exact hourly price")
            close = Decimal(row[4])
            state, reason = state.step(end, close)
            if reason in ("DUPLICATE", "GAP_EXIT_INTENT"):
                raise RuntimeError("nonconsecutive history admitted")
            commit(end, close, state, reason)
            start += HOUR_MS
    if state.last_close_ms != last:
        raise RuntimeError("hourly cursor not current")
    return state


def _history_require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def replay_policy(rows, *, signed=False) -> HourlyPaperState:
    current = HourlyPaperState(signed=signed)
    # Independent replay of policy history: no execution occurs while catching up.
    for _seq, identity, _pred, raw, delta in rows:
        doc = json.loads(raw)
        _history_require(doc["kind"] == "closed_hour" and identity == "bar:" + str(doc["close_ms"]) and delta == 0,
                "invalid policy history")
        state, reason = current.step(doc["close_ms"], Decimal(doc["price"]))
        _history_require(state.document() == doc["state"] and reason == doc["reason"]
                and reason not in ("DUPLICATE", "GAP_EXIT_INTENT"), "policy replay mismatch")
        current = state
    return current
