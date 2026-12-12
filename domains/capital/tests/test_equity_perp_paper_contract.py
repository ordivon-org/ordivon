from dataclasses import replace
from decimal import Decimal as D

import pytest

from ordivon_capital.applications.equity_perp_paper_ledger import State, transition
from ordivon_capital.applications.equity_perp_paper_product import Book, Plan, Rules, RunConfig
from ordivon_capital.applications.paper_hourly_history import latest_complete_close

CONFIG = RunConfig(
    "SNDKUSDT", "finance-sndkusdt-usd-m-hourly-v1", "0.25", "0.0005", "hourly-existing-v1"
)
NOW = 1_800_000_010_000
RULES = Rules("SNDKUSDT", "SNDK", ".01", ".01", ".01", ".01", "10", "5")
BOOK = Book(NOW + 1, "10.00", "10.01", "1", "1")


def test_below_minimum_is_only_a_blocker_for_opening():
    plan = Plan(latest_complete_close(NOW), 1, 1, BOOK, "10", RULES)
    with pytest.raises(ValueError, match="opening minimum"):
        plan.expected_fill(CONFIG)
    close = replace(plan, side=-1, target=0)
    state = State(NOW, NOW + 300_000, lots=1, entry=D("12"))
    pending, effect = transition(
        CONFIG, state, "intent:1", {"kind": "intent", "plan": close.document()}
    )
    assert effect == 0 and pending.pending == close


def test_funding_deadline_blocks_new_exposure_before_settlement():
    state = State(NOW - 1, BOOK.ts)
    plan = Plan(latest_complete_close(NOW), 1, 1, BOOK, "10", RULES)
    with pytest.raises(ValueError, match="outside settled strategy interval"):
        transition(CONFIG, state, "intent:1", {"kind": "intent", "plan": plan.document()})


def test_same_stream_config_cannot_be_used_for_a_new_symbol():
    with pytest.raises(ValueError, match="stream identity"):
        replace(CONFIG, symbol="SOXLUSDT")
