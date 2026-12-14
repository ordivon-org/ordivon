from contextlib import closing
from decimal import Decimal as D

import pytest
from test_research_lab import CUT, REV, fixture

from ordivon_capital.applications import finance_p0 as p0
from ordivon_capital.applications import research_lab as lab
from ordivon_capital.applications.usdm_readiness import Market
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import perp_experiment as market
from ordivon_capital.research.opportunity_resume import ready_ms
from ordivon_capital.research.signal_execution import derive


def test_from_frozen_signal_to_qualified_sqlite_books(monkeypatch, tmp_path):
    from signal_market import complete, prepare, terms

    end = CUT + 2 * market.DAY
    config = terms(end)
    spec = lab.proposal(market.Hypothesis.CURRENT, CUT, REV)
    panel = fixture(CUT - market.HISTORY * market.DAY, market.HISTORY + 2)
    row = derive(spec, market.digest(spec), "a" * 64, panel, {}, config, end)
    assert row["state"] == "READY" and row["signal"] == -1
    order = row["plan"]
    assert order["quantity"] == "1" and order["side"] == "SHORT"
    monkeypatch.setattr(tape, "capacity", lambda root: True)
    now = end
    monkeypatch.setattr(p0.time, "time_ns", lambda: now * p0.MS)
    prepare(tmp_path, now)
    with closing(tape.reader(tmp_path)) as db:
        view = Market.load(tmp_path, db, now * p0.MS, True)
        offer = view.check(view.snapshot["products"][0], order)
        assert offer.action == "PAPER_IOC" and not offer.reasons
    with pytest.raises(ValueError, match="WAIT_FOR_EXIT_WINDOW"):
        p0.replay(order, tmp_path)
    now = ready_ms(order)
    assert p0.replay(order, tmp_path)["state"] == "INCOMPLETE"
    complete(tmp_path, config)
    outcome = p0.replay(order, tmp_path)
    assert outcome["state"] == "CLOSED" and outcome["reasons"] == []
    assert not outcome["financialWrites"] and not outcome["fundingIncluded"]
    assert D(outcome["netUSDT"]) == D("-0.090004")
    assert outcome["frameCount"] >= 32
    assert outcome == p0.replay(order, tmp_path)
