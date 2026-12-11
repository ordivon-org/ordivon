"""Exact public completed-hour catchup; no provider calls or simulated fills."""

import pytest

from ordivon_capital.applications.paper_hourly_history import catch_up, latest_complete_close
from ordivon_capital.research.paper_hourly_policy import HOUR_MS, WINDOW, HourlyPaperState

NOW = 1800000000000
CLOSE = latest_complete_close(NOW)

def page(start, end, limit):
    return [[t, "1", "1", "1", str(100 + t // HOUR_MS), "1", t + HOUR_MS - 1]
            for t in range(start, end + 1, HOUR_MS)][:limit]

def test_bootstrap_and_gap_catchup_no_replayed_actions():
    rows = []
    state = catch_up(HourlyPaperState(), NOW, page, lambda *r: rows.append(r))
    assert len(rows) == WINDOW and state.last_close_ms == CLOSE and state.target == 2
    later = NOW + 1002 * HOUR_MS
    calls = []
    def paged(a, b, n):
        calls.append((a,b,n))
        return page(a,b,n)
    state = catch_up(state, later, paged, lambda *r: rows.append(r))
    assert len(rows) == WINDOW + 1002 and len(calls) == 2
    assert calls[0][2] == 1000 and calls[1][2] == 2
    assert state.last_close_ms == latest_complete_close(later)
    assert all(b[0] - a[0] == HOUR_MS for a,b in zip(rows,rows[1:]))
    old = len(rows)
    assert catch_up(state, later, page, lambda *r: rows.append(r)) == state
    assert len(rows) == old

@pytest.mark.parametrize("bad", ["empty","gap","partial","conflict","bad_price"])
def test_invalid_pages_fail_closed(bad):
    rows = []
    def invalid(a,b,n):
        r = page(a,b,n)
        if bad == "empty": return []
        if bad == "gap": r.pop(0)
        if bad == "partial": r[0][6] += 1
        if bad == "conflict": r[0][0] -= HOUR_MS
        if bad == "bad_price": r[0][4] = "NaN"
        return r
    with pytest.raises(ValueError):
        catch_up(HourlyPaperState(), NOW, invalid, lambda *r: rows.append(r))
    assert not rows
