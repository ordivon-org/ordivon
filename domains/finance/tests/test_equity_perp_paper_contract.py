import json
from dataclasses import asdict, replace
from decimal import Decimal as D

import pytest

from ordivon_capital.applications.equity_perp_paper_ledger import State, replay, seed, transition
from ordivon_capital.applications.equity_perp_paper_product import (
    SEED,
    Plan,
    RunConfig,
)
from ordivon_capital.applications.paper_hourly_history import latest_complete_close
from ordivon_capital.markets.equity_perp_product import Book, Rules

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


def test_signed_book_partial_terminal_reversal_and_short_funding():
    cfg = RunConfig(
        "QQQUSDT",
        "finance-qqqusdt-usd-m-hourly-v2",
        "0.01",
        "0.0004",
        "hourly-directional-v2",
        clip_lots=2,
    )
    rules = replace(RULES, base="QQQ", symbol=cfg.symbol)
    state = State(NOW, NOW + 300000)

    def execute(target, bid, ask, depth="1"):
        nonlocal state
        book = Book(NOW + 1 + len(state.fills), bid, ask, depth, depth)
        plan = Plan.towards(cfg, state.lots, latest_complete_close(NOW), target, book, bid, rules)
        n = len(state.fills) + 1
        state, _ = transition(
            cfg, state, f"intent:{n}", {"kind": "intent", "plan": plan.document()}
        )
        fill = plan.expected_fill(cfg)
        state, _ = transition(cfg, state, f"fill:intent:{n}", {"kind": "fill", "observed": fill})
        return fill

    with pytest.raises(ValueError, match="opening minimum"):
        execute(-2, "100", "101")
    partial = execute(-2, "600", "601", "0.01")
    assert partial["canceled_lots"] == 1 and state.lots == -1 and state.entry == 600
    assert state.fees == 240000 and state.pending is None
    execute(-2, "610", "611")
    assert state.lots == -3
    execute(2, "589", "590")
    assert state.lots == -1
    execute(2, "98", "99")
    assert state.lots == 0 and not state.entry and state.realized == 541000000
    execute(2, "599", "600")
    assert state.lots == 2
    execute(-2, "605", "606")
    assert state.lots == 0
    execute(-2, "600", "601")
    assert state.lots == -2
    state, delta = transition(
        cfg,
        state,
        f"funding:{state.funding_due}",
        {
            "kind": "funding",
            "settlement": {"ts": state.funding_due, "mark": "600", "rate": "0.001"},
            "lots": -2,
        },
    )
    assert delta == 1200000 and state.cash == SEED + state.realized + state.funding - state.fees


def test_signed_hourly_replay_and_gap_recovery():
    from ordivon_capital.research.paper_hourly_policy import HOUR_MS, HourlyPaperState

    s = HourlyPaperState(signed=True)
    for i in range(169):
        s, _ = s.step((i + 1) * HOUR_MS - 1, D(400 - i))
    assert s.target == -2 and HourlyPaperState.restore(s.document()) == s
    s, reason = s.step(170 * HOUR_MS - 1, D("244"))
    assert s.target == 0 and s.locked and reason == "RISK_EXIT"
    s, reason = s.step(172 * HOUR_MS - 1, D("222"))
    assert s.signed and s.locked and reason == "GAP_EXIT_INTENT"


def test_signed_targets_never_reverse_or_increase_a_closing_leg():
    cfg = RunConfig(
        "QQQUSDT",
        "finance-qqqusdt-usd-m-hourly-v2",
        "0.01",
        "0.0004",
        "hourly-directional-v2",
        clip_lots=2,
    )
    rules = replace(RULES, base="QQQ", symbol=cfg.symbol)
    for lots in range(-4, 5):
        for target in (-2, 0, 2):
            goal = target * cfg.clip_lots
            if goal == lots:
                continue
            for depth in ("0.01", "0.02", "1"):
                book = replace(BOOK, bid="599", ask="600", bid_qty=depth, ask_qty=depth)
                plan = Plan.towards(
                    cfg, lots, latest_complete_close(NOW), target, book, "600", rules
                )
                state = State(NOW, NOW + 300000, lots=lots, entry=D(600) if lots else D(0))
                state, _ = transition(
                    cfg, state, "intent:1", {"kind": "intent", "plan": plan.document()}
                )
                state, _ = transition(
                    cfg,
                    state,
                    "fill:intent:1",
                    {"kind": "fill", "observed": plan.expected_fill(cfg)},
                )
                assert abs(state.lots - goal) < abs(lots - goal)
                assert state.lots * lots >= 0
                if plan.side != plan.position_side:
                    assert abs(state.lots) < abs(lots)
