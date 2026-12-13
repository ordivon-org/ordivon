from dataclasses import replace
from itertools import product
from os import getenv

import psycopg
import pytest
from test_research_lab import CUT, REV, fixture

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research.perp_experiment import DAY, Hypothesis, Phase


def test_goal_legal_actions_and_deadlines_without_text():
    from ordivon_capital.research.paper_goal import Facts, Step, resolve

    facts = Facts(
        phase=Phase.PAPER, ledger_goal=True, observed=False, synced=False, due=False, current=True
    )
    assert resolve(facts) == Step.WAIT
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
    waiting = follow(tested)
    assert waiting["step"] == "WAIT" and waiting["call"] is None
    q = waiting["resume"]["args"]["query"]
    assert check(q) == waiting
    now = CUT + 2 * DAY
    due = check(q)
    assert due["step"] == "OBSERVE_PAPER"
    sync = follow(due)
    assert sync["step"] == "SYNC"
    done = follow(sync)
    assert done["state"] == "SATISFIED" and done["ledgerDigest"]
    assert check(q) == done
    assert done["financialWrites"] is False
    assert done["receipt"] == sync["receipt"]


@pytest.mark.skipif(not getenv("ORDIVON_CAPITAL_PG_TEST_DSN"), reason="disposable PostgreSQL")
def test_crossing_cut_cannot_turn_an_old_proposal_into_another_write(monkeypatch):
    dsn = getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    monkeypatch.setattr(lab, "now_ms", lambda: CUT + DAY + 10)
    prior = lab.digest(lab.proposal(Hypothesis.CURRENT, CUT + 10, REV))
    with psycopg.connect(dsn) as db:
        db.execute(lab.DDL)
        today = lab.digest(lab.proposal(Hypothesis.CURRENT, CUT + DAY + 10, REV))
        assert prior != today
        before = [lab.read_rows(db, eid) for eid in (prior, today)]
        with pytest.raises(ValueError, match="PROPOSAL_BINDING_CHANGED"):
            lab.execute(
                db, "propose", dict(hypothesis=Hypothesis.CURRENT, expected_experiment=prior), REV
            )
        assert before == [lab.read_rows(db, eid) for eid in (prior, today)]
