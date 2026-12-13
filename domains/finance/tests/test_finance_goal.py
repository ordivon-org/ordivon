from dataclasses import replace
from itertools import product
from os import getenv

import psycopg
import pytest
from test_research_lab import CUT, fixture

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research.perp_experiment import DAY, Hypothesis, Phase


def test_goal_legal_actions_and_deadlines_without_text():
    from ordivon_capital.research.paper_goal import Facts, Step, resolve

    facts = Facts(
        phase=Phase.PAPER, ledger_goal=True, observed=False, synced=False, due=False, current=True
    )
    assert resolve(facts) == Step.WAIT
    missing = replace(facts, pending=True)
    assert resolve(missing) == Step.SYNC
    assert resolve(replace(missing, due=True)) == Step.OBSERVE_PAPER
    assert resolve(replace(missing, ledger_goal=False)) == Step.SATISFIED
    assert resolve(replace(missing, observed=True, synced=True)) == Step.SYNC
    assert resolve(replace(facts, due=True)) == Step.OBSERVE_PAPER
    assert resolve(replace(facts, observed=True)) == Step.SYNC
    assert resolve(replace(facts, observed=True, synced=True)) == Step.SATISFIED
    for phase, observed, due in product(Phase, [True, False], [True, False]):
        action = resolve(replace(facts, phase=phase, observed=observed, due=due))
        assert action.name != "REVIEW_LIVE"
        if phase == Phase.ELIMINATED:
            assert action == Step.ELIMINATED


@pytest.mark.skipif(not getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PostgreSQL")
@pytest.mark.parametrize("positive", [True, False])
def test_restart_from_goal_without_inventing_an_action(monkeypatch, positive):
    from ordivon_capital.applications.finance_goal import project

    dsn = getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    now = CUT + 1000
    monkeypatch.setattr(lab, "now_ms", lambda: now)
    monkeypatch.setattr(lab, "capture", fixture)
    with psycopg.connect(dsn) as db:
        db.execute(lab.DDL)
        db.execute(ledger.DDL)
    spec = {
        "target": "PAPER_LEDGER",
        "hypothesis": Hypothesis.CURRENT if positive else Hypothesis.REVERT,
        "allowedEffects": ["RESEARCH_PG", "PUBLIC_READ"],
        "closedDays": 1,
    }
    rev = "b" * 40

    def check(q):
        with psycopg.connect(dsn, options="-c default_transaction_read_only=on") as db:
            return project(db, q, rev)

    assert check(spec | {"allowedEffects": []})["state"] == "BLOCKED"
    plan = check(spec)

    def follow(decision):
        action = decision["call"]
        with psycopg.connect(dsn) as db:
            if action["tool"] == "finance_opportunity_sync":
                ledger.sync(db, **action["args"])
            else:
                lab.execute(db, action["tool"].removeprefix("finance_lab_"), action["args"], rev)
        return check(decision["resume"]["args"]["query"])

    assert plan["step"] == "PROPOSE"
    head = follow(plan)
    frozen = follow(head)
    assert frozen["step"] == "VALIDATE"
    tested = follow(follow(frozen))
    if not positive:
        assert tested["state"] == "ELIMINATED" and tested["call"] is None
        return
    assert tested["step"] == "ADMIT_PAPER"
    history = follow(tested)
    assert history["step"] == "SYNC" and history["missingLedgers"] == [
        "validation",
        "historicalOOS",
    ]
    hq = history["resume"]["args"]["query"]
    denied = check(hq | {"allowedEffects": []})
    assert denied["step"] == "DENIED" and denied["call"] is None
    assert denied["missingEffects"] == ["RESEARCH_PG"] and denied["nextObservationMs"]
    waiting = follow(history)
    assert waiting["receipt"] == history["receipt"]
    assert not waiting["missingLedgers"] and set(waiting["ledgerDigests"]) == {
        "validation",
        "historicalOOS",
    }
    assert waiting["step"] == "WAIT" and waiting["call"] is None
    q = waiting["resume"]["args"]["query"]
    assert check(q) == waiting
    now = CUT + 2 * DAY
    due = check(q)
    assert due["step"] == "OBSERVE_PAPER"
    sync = follow(due)
    assert sync["step"] == "SYNC" and sync["missingLedgers"] == ["forwardPaper"]
    done = follow(sync)
    assert done["state"] == "SATISFIED" and done["ledgerDigest"]
    assert check(q) == done
    assert done["financialWrites"] is False
    assert done["receipt"] == sync["receipt"]


@pytest.mark.skipif(not getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PostgreSQL")
def test_crossing_cut_cannot_turn_an_old_proposal_into_another_write(monkeypatch):
    dsn = getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    monkeypatch.setattr(lab, "now_ms", lambda: CUT + DAY + 10)
    rev = "c" * 40
    prior = lab.digest(lab.proposal(Hypothesis.CURRENT, CUT + 10, rev))
    with psycopg.connect(dsn) as db:
        db.execute(lab.DDL)
        today = lab.digest(lab.proposal(Hypothesis.CURRENT, CUT + DAY + 10, rev))
        assert prior != today
        before = [lab.read_rows(db, eid) for eid in (prior, today)]
        with pytest.raises(ValueError, match="PROPOSAL_BINDING_CHANGED"):
            lab.execute(
                db, "propose", dict(hypothesis=Hypothesis.CURRENT, expected_experiment=prior), rev
            )
        assert before == [lab.read_rows(db, eid) for eid in (prior, today)]


def test_first_contact_exposes_the_costed_hypothesis_before_proposal(monkeypatch):
    from ordivon_capital.applications import finance_goal

    monkeypatch.setattr(lab, "now_ms", lambda: CUT + 1)
    monkeypatch.setattr(lab, "read_rows", lambda *a: [])
    for family in Hypothesis:
        q = dict(target="PAPER", hypothesis=family)
        if family == Hypothesis.PROGRAM:
            from test_program_path import PROGRAM

            q["program"] = PROGRAM
        plan = finance_goal.project(None, q, "d" * 40)
        assert plan["state"] == "BLOCKED" and not plan["call"]
        contract = lab.contract()
        intent = plan["intent"]
        assert intent["contractDigest"] == lab.digest(contract)
        assert set(intent["instruments"]) == set(contract["universe"])
        assert all(
            row["takerFee"] == contract["configs"][s]["taker_fee"]
            for s, row in intent["instruments"].items()
        )
        assert intent["windowsDays"] == dict(train=30, validation=14, historicalOOS=16, forward=14)
        assert intent["signal"]["family"] == family
        assert len(intent["gates"]) == 6
        assert intent["metricsTradesUnit"] == "NONZERO_QUANTITY_CHANGE"
        assert intent["ledgerTradeCountUnit"] == "CLOSED_ROUND_TRIP"
        assert intent["stressMultipliers"] == dict(fees=2, slippage=2, funding=1)
        assert intent["directionalBenchmark"]["onDisagreement"] == "FLAT_AT_REBALANCE"
        if family == Hypothesis.CURRENT:
            assert intent["directionalBenchmark"] == intent["signal"]
        if family == Hypothesis.REVERT:
            assert intent["signal"] == dict(
                family=family,
                windowHours=24,
                rebalanceHours=6,
                longBelowSigma=-2,
                shortAboveSigma=2,
                sigmaDDoF=0,
                includeSignalClose=True,
                insideBand="FLAT_AT_REBALANCE",
            )


def test_gate_program_equivalent_at_every_joint_boundary():
    from ordivon_capital.research import perp_experiment as e

    assert len(e.rules.GATES) == 6
    for val, trades, net, stress, hold, other in product((-1, 0, 1), (0, 1), *([(-1, 0, 1)] * 4)):
        reasons = e.verdict(
            dict(candidate=dict(netUSDT=str(val))),
            dict(
                candidate=dict(trades=trades, netUSDT=str(net), stressedNetUSDT=str(stress)),
                hold=dict(netUSDT=str(hold)),
                directional=dict(netUSDT=str(other)),
            ),
        )
        assert reasons == [
            r
            for r, bad in zip(
                (
                    "VALIDATION_NONPOSITIVE",
                    "NO_TRADES",
                    "NET_NONPOSITIVE",
                    "DOUBLE_COST_FAILURE",
                    "HOLD_NOT_BEATEN",
                    "BELOW_DIRECTIONAL",
                ),
                (val <= 0, not trades, net <= 0, stress <= 0, net <= hold, net < other),
                strict=True,
            )
            if bad
        ]
