"""The OOS metric must be a single consequence of the exact committed validation."""

from copy import deepcopy
from os import getenv
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from test_research_lab import CUT, fixture

from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research import perp_experiment as engine


@pytest.fixture
def run(monkeypatch):
    dsn = getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    rev = uuid4().hex + "a" * 8
    clock = [CUT + 100]
    monkeypatch.setattr(lab, "now_ms", lambda: clock[0])
    monkeypatch.setattr(lab, "capture", fixture)
    with psycopg.connect(dsn) as db:
        db.execute(lab.DDL)

    def invoke(op, request, reader=None):
        with psycopg.connect(dsn) as db:
            return lab.execute(db, op, request, rev, reader)

    def start(hypothesis=engine.Hypothesis.CURRENT):
        return invoke("propose", dict(hypothesis=hypothesis))

    def step(h, reader=None):
        return invoke(
            "advance",
            dict(experiment=h["experiment"], action=h["nextAction"], expected=h["receipt"]),
            reader,
        )

    def until(phase):
        head = start()
        for _ in range(5):
            if head["phase"] == phase:
                return head
            head = step(head)
        raise AssertionError(head)

    return invoke, start, step, until, clock, dsn


def test_proposal_identity_is_bound_before_writing(run):
    invoke, start, _, _, _, dsn = run
    with pytest.raises(ValueError, match="PROPOSAL_BINDING_CHANGED"):
        invoke("propose", dict(hypothesis=engine.Hypothesis.CURRENT, expected_experiment="0" * 64))
    head = start()
    assert head["protocol"] == "finance.experiment.v1"
    assert (
        invoke(
            "propose",
            dict(hypothesis=engine.Hypothesis.CURRENT, expected_experiment=head["experiment"]),
        )
        == head
    )


def test_validation_cannot_read_oos_even_inside_the_scorer(run, monkeypatch):
    _, _, step, until, _, _ = run
    frozen = until("FROZEN")
    inputs = []

    def observe(fn):
        def record(*args, **kwargs):
            panel = args[1] if fn == engine.fit else args[0]
            inputs.append({len(v) for v in panel.values()})
            return fn(*args, **kwargs)

        return record

    monkeypatch.setattr(lab, "fit", observe(engine.fit))
    monkeypatch.setattr(lab, "evaluate", observe(engine.evaluate))
    head = step(frozen)
    assert inputs == [{24 * engine.TRAIN}, {24 * engine.VALID}]
    assert len(head["validationSeal"]) == 64
    assert "historicalOOS" not in head and "testSeal" not in head


@pytest.mark.parametrize("tamper", ["model", "metrics"])
@pytest.mark.parametrize("reseal", [False, True])
def test_rehashed_validation_cannot_open_oos(run, monkeypatch, tamper, reseal):
    _, _, step, until, _, dsn = run
    head = until("VALIDATED")
    with psycopg.connect(dsn) as db:
        _, _, record = lab.read_rows(db, head["experiment"])[-1]
        if tamper == "model":
            record["data"]["model"]["foo"] = 123
        else:
            record["data"]["metrics"]["candidate"]["netUSDT"] = "999999"
        if reseal:
            data = record["data"]
            data["validationSeal"] = lab.gate.validation_seal(
                record["previous"], data["model"], data["metrics"]
            )
        head["receipt"] = lab.digest(record)
        db.execute(
            "UPDATE public.research_events SET receipt=%s,body=%s WHERE experiment=%s AND seq=2",
            (head["receipt"], Jsonb(record), head["experiment"]),
        )

    def forbid(panel, cfg, name, model, left, right):
        assert right <= engine.VALID, "OOS opened before validation verification"
        return engine.evaluate(panel, cfg, name, model, left, right)

    monkeypatch.setattr(lab, "evaluate", forbid)
    expected = "VALIDATION_REPLAY_MISMATCH" if reseal else "VALIDATION_SEAL_MISMATCH"
    with pytest.raises(ValueError, match=expected):
        step(head)
    with psycopg.connect(dsn) as db:
        assert (
            db.execute(
                "SELECT max(seq) FROM public.research_events WHERE experiment=%s",
                (head["experiment"],),
            ).fetchone()[0]
            == 2
        )


def test_test_receipt_is_single_use_and_elimination_is_terminal(run, monkeypatch):
    invoke, start, step, _, _, _ = run
    head = start(engine.Hypothesis.REVERT)
    validated = step(step(head))
    last = step(validated)
    assert last["phase"] == "ELIMINATED" and last["nextAction"] is None

    def forbidden(*args, **kw):
        raise AssertionError("OOS revisited")

    monkeypatch.setattr(lab, "evaluate", forbidden)
    assert step(validated) == last
    denied = invoke(
        "advance",
        dict(experiment=head["experiment"], action="ADMIT_PAPER", expected=last["receipt"]),
    )
    assert denied["phase"] == "ELIMINATED" and denied["receipt"] == last["receipt"]
    assert len(last["testSeal"]) == 64


def test_admission_deadline_at_append_is_exclusive(run, monkeypatch):
    invoke, _, step, until, clock, _ = run
    original = lab.advance
    head = until("OOS_PASSED")

    def delay(*args, **kwargs):
        result = original(*args, **kwargs)
        clock[0] = head["paperStartMs"]
        return result

    monkeypatch.setattr(lab, "advance", delay)
    outcome = step(head)
    assert outcome["phase"] == "ELIMINATED"
    assert outcome["reasons"] == ["MISSED_PRECOMMITTED_START"]
    assert invoke("replay", dict(experiment=outcome["experiment"]))["matched"]


@pytest.mark.parametrize(
    "field,forgery",
    [
        ("receipt", "0" * 64),
        ("experiment", "0" * 64),
        ("matched", False),
        ("financialWrites", True),
    ],
)
def test_admission_must_bind_exact_test_receipt(run, field, forgery):
    _, _, _, until, _, dsn = run
    head = until("PAPER")
    with psycopg.connect(dsn) as db:
        rows = deepcopy(lab.read_rows(db, head["experiment"]))
    record = rows[-1][2]
    record["data"]["proof"][field] = forgery
    rows[-1] = (4, lab.digest(record), record)
    with pytest.raises(ValueError, match="PAPER_PROOF_MISMATCH"):
        lab.verify_decisions(rows)


@pytest.mark.parametrize("public", ["none", "history", "forward"])
def test_unattested_forward_never_invokes_live_reader(run, monkeypatch, public):
    _, _, step, until, clock, _ = run

    def mixed(start, days):
        panel = fixture(start, days)
        which = "history" if start < CUT else "forward"
        return lab.frozen.PublicPanel(panel) if public == which else panel

    monkeypatch.setattr(lab, "capture", mixed)
    head = until("PAPER")
    clock[0] = head["paperStartMs"] + engine.FORWARD * engine.DAY
    final = step(head)
    assert final["phase"] == "LIVE_REVIEW"

    def no_external_read(*args):
        raise AssertionError("unattested live reader")

    result = step(final, no_external_read)
    assert result["reasons"] == ["UNATTESTED_SOURCE"]
    assert result["receipt"] == final["receipt"]
