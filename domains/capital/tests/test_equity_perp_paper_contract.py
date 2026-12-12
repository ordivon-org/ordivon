import json
from dataclasses import asdict, replace
from decimal import Decimal as D

import pytest

from ordivon_capital.applications.equity_perp_paper_ledger import State, replay, seed, transition
from ordivon_capital.applications.equity_perp_paper_product import (
    SEED,
    Book,
    Plan,
    Rules,
    RunConfig,
)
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


def test_commission_change_replays_legacy_fills_and_freezes_pending_taker_price():
    old = CONFIG
    observed = NOW + 5
    new = replace(old, maker_fee="0", taker_fee=".0004", fees_observed_at_ms=observed)
    old_seed = seed(old, NOW, NOW + 300_000)
    for key in ("maker_fee", "fees_observed_at_ms"):
        del old_seed["config"][key]
    close = latest_complete_close(NOW)
    trade = Plan(close, 2, 1, replace(BOOK, bid="100.00", ask="100.01"), "100", RULES)
    fee_event = {
        "kind": "fee_schedule",
        "schedule": asdict(new.fee_schedule),
        "source": "BINANCE_USDM_COMMISSION_RATE",
    }
    fee_id = f"fee-schedule:{observed}"
    previous = trade.expected_fill(old)
    rows = []

    def row(identity, document, delta=0):
        rows.append(
            (len(rows) + 1, identity, rows[-1][1] if rows else "", json.dumps(document), delta)
        )

    row("seed", old_seed, SEED)
    row("intent:1", {"kind": "intent", "plan": trade.document()})
    pending = replay(new, rows, SEED, {close: 2})
    assert pending.active_config(new).taker_fee == old.taker_fee
    with pytest.raises(ValueError, match="commission schedule"):
        transition(new, pending, fee_id, fee_event)
    row("fill:intent:1", {"kind": "fill", "observed": previous}, -previous["fee_minor"])
    row(fee_id, fee_event)
    next_trade = replace(trade, book=replace(trade.book, ts=NOW + 6))
    row("intent:2", {"kind": "intent", "plan": next_trade.document()})
    future = next_trade.expected_fill(new)
    assert (previous["fee_minor"], future["fee_minor"]) == (1250125, 1000100)
    row("fill:intent:2", {"kind": "fill", "observed": future}, -future["fee_minor"])
    wallet = SEED - previous["fee_minor"] - future["fee_minor"]
    final = replay(new, rows, wallet, {close: 2})
    assert final.cash == wallet and final.lots == 2 and final.fee_schedule == new.fee_schedule
