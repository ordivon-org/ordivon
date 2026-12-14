"""State-space and cashflow checks. All passing investment examples here are synthetic."""

import copy
import os
from collections.abc import Iterator
from decimal import Decimal as D
from uuid import uuid4

import psycopg
import pytest

from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research import perp_experiment as e

CUT = 20500 * e.DAY
REV = "a" * 40


def fixture(start, days):
    def series():
        result = []
        for i in range(days * 24):
            ts = start + i * e.HOUR_MS
            n = (ts - CUT) // e.HOUR_MS
            op = D("50") - D(n) / 100
            funding = [ts + 1, "0", str(op)] if i % 8 == 0 else None
            result.append([ts, str(op), str(op - D(".01")), funding])
        return result

    return {s: series() for s in e.UNIVERSE}


def test_transition_graph_is_total_on_nonterminals_and_live_has_no_shortcut():
    reached = {e.Phase.PROPOSED}
    paths = [(e.Phase.PROPOSED,)]
    while paths:
        path = paths.pop()
        node = path[-1]
        if node == e.Phase.LIVE_ELIGIBLE:
            assert path == tuple(
                e.Phase(k)
                for k in [
                    "PROPOSED",
                    "FROZEN",
                    "VALIDATED",
                    "OOS_PASSED",
                    "PAPER",
                    "LIVE_REVIEW",
                    "LIVE_ELIGIBLE",
                ]
            )
        if node not in e.EDGES:
            assert node in [e.Phase.ELIMINATED, e.Phase.LIVE_ELIGIBLE]
            continue
        for child in e.EDGES[node][1]:
            reached.add(child)
            if child in path:
                assert node == child == e.Phase.PAPER
            else:
                paths.append((*path, child))
    assert reached == set(e.Phase)
    assert set(a for a, _ in e.EDGES.values()) == set(e.Action)


def test_decisions_are_prefix_causal_and_fit_does_not_see_validation():
    panel = fixture(CUT, 60)
    changed = copy.deepcopy(panel)
    for rows in changed.values():
        for r in rows[720:]:
            r[1] = r[2] = "9000"
    fit = e.fit(e.Hypothesis.RIDGE, panel)
    assert fit == e.fit(e.Hypothesis.RIDGE, changed)
    symbol = e.UNIVERSE[0]
    from test_program_path import PROGRAM

    for family in e.Hypothesis:
        strategy = PROGRAM if family == e.Hypothesis.PROGRAM else family

        def path(p):
            return e.targets(strategy, p[symbol], fit[symbol], D("0.0004"))

        assert path(panel)[:720] == path(changed)[:720]


@pytest.mark.parametrize("issue", ["missing", "duplicates", "funding", "bad_price", "incomplete"])
def test_no_gaps_or_silent_funding_imputation(issue):
    p = fixture(CUT, 1)
    rows = p[e.UNIVERSE[0]]
    if issue == "missing":
        rows.pop()
    elif issue == "duplicates":
        rows[1] = rows[0]
    elif issue == "funding":
        rows[8][3] = None
    elif issue == "incomplete":
        p.pop(e.UNIVERSE[1])
    else:
        rows[-1][2] = "NaN"
    with pytest.raises(ValueError):
        e.validate_panel(p, CUT, 1)


def test_costs_and_funding_use_carried_position_only():
    p = fixture(CUT, 1)
    for rows in p.values():
        for r in rows:
            r[1] = r[2] = "100"
            if r[3]:
                r[3][1:] = ["0.001", "100"]
    cfg = {s: dict(lot="0.01", taker_fee="0.0004", clip_lots=1) for s in p}
    m = e.score(p, cfg, "HOLD", {}, 8, 24)
    assert D(m["grossUSDT"]) == 0 and m["trades"] == 6
    assert D(m["feesUSDT"]) == D(".0048") and D(m["slippageUSDT"]) == D(".0024")
    assert D(m["fundingUSDT"]) == D("-.006")
    assert D(m["netUSDT"]) == D("-.0132")
    assert D(m["stressedNetUSDT"]) == D("-.0204")


@pytest.fixture
def experiment_dsn() -> Iterator[str]:
    base = os.getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not base:
        pytest.skip("disposable PostgreSQL")
    # Forward sweep reads every nonterminal experiment. Each test needs its own ledger
    # across real reconnects, including reruns against the same PostgreSQL service.
    name = "finance_lab_" + uuid4().hex
    ident = psycopg.sql.Identifier(name)
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(psycopg.sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(ident))
        try:
            yield psycopg.conninfo.make_conninfo(base, dbname=name)
        finally:
            admin.execute(psycopg.sql.SQL("DROP DATABASE {}").format(ident))


@pytest.mark.parametrize("win", [False, True])
def test_pg_restart_idempotent_receipts_and_forward_only_promotion(
    monkeypatch, win, experiment_dsn
):
    dsn = experiment_dsn
    at = CUT + 1000
    monkeypatch.setattr(lab, "now_ms", lambda: at)
    # Model the trusted public adapter only in this positive-control fixture.
    # A plain unverified panel cannot enter review (test_experiment_gate).
    monkeypatch.setattr(
        lab, "capture", lambda start, days: lab.frozen.PublicPanel(fixture(start, days))
    )
    with psycopg.connect(dsn) as db:
        db.execute(lab.DDL)

    def call(op, **params):
        with psycopg.connect(dsn) as db:
            return lab.execute(
                db,
                op,
                params,
                REV,
                lambda start: dict(
                    blockers=blocks,
                    revision=REV,
                    startMs=start,
                    endMs=start + 14 * e.DAY,
                    nativePaperFills={s: 1 for s in e.UNIVERSE},
                ),
            )

    blocks = ["NO_AVAILABLE_BUDGET"]
    family = e.Hypothesis.CURRENT if win else e.Hypothesis.REVERT
    head = call("propose", hypothesis=family)
    assert call("propose", hypothesis=family) == head
    eid = head["experiment"]

    def step(action, proof=None):
        return call("advance", experiment=eid, action=action, expected=proof or head["receipt"])

    assert step("REVIEW_LIVE")["reasons"] == ["ILLEGAL_ACTION"]
    assert step("FREEZE", "0" * 64)["reasons"] == ["STALE_RECEIPT"]
    prev = head["receipt"]
    head = step("FREEZE")
    assert head == step("FREEZE", prev) == call("status", experiment=eid)
    assert head["paperStartMs"] == CUT + e.DAY
    head = step("VALIDATE")
    assert "historicalOOS" not in head
    head = step("TEST")
    assert call("replay", experiment=eid)["matched"]
    assert not head["financialWrites"]
    audit = call("audit", experiment=eid)
    assert audit["matched"] and audit["independentCandidate"]
    assert audit["independentAttribution"] is (not win)
    assert audit["receipt"] == head["receipt"]
    if not win:
        assert head["phase"] == "ELIMINATED" and not head["nextAction"]
        assert step("ADMIT_PAPER")["phase"] == "ELIMINATED"
        return
    assert head["phase"] == "OOS_PASSED"
    head = step("ADMIT_PAPER")
    assert head["phase"] == "PAPER"
    wait = step("OBSERVE_PAPER")
    assert wait["receipt"] == head["receipt"] and wait["reasons"] == ["WAIT_FOR_CLOSED_UTC_DAY"]
    import runpy
    from pathlib import Path

    sweep = runpy.run_path(str(Path(__file__).parents[1] / "tools/finance_forward_paper.py"))[
        "sweep"
    ]

    def tick():
        with psycopg.connect(dsn, autocommit=True) as db:
            return [r for r in sweep(db, REV) if r["experiment"] == eid]

    assert tick()[0]["receipt"] == head["receipt"]
    at = CUT + 3 * e.DAY
    assert tick()[0]["paperDays"] == 2
    head = step("OBSERVE_PAPER")
    assert head["paperDays"] == 2 and head["phase"] == "PAPER"
    at = CUT + 15 * e.DAY
    head = step("OBSERVE_PAPER")
    assert head["paperDays"] == 14 and head["phase"] == "LIVE_REVIEW"
    assert tick() == []
    with psycopg.connect(dsn) as db:
        rows = lab.read_rows(db, eid)
    early = copy.deepcopy(rows)
    early[-1][2]["recordedMs"] -= 1
    with pytest.raises(ValueError, match="INVALID_HOLDOUT_TIME"):
        lab.verify_decisions(early)
    wrong = copy.deepcopy(rows)
    wrong[-1][2]["phase"] = "ELIMINATED"
    with pytest.raises(ValueError, match="FORWARD_VERDICT_MISMATCH"):
        lab.verify_decisions(wrong)
    changed = copy.deepcopy(rows)
    changed[1][2]["data"]["plan"]["plan"]["trialsPlanned"] = 20
    with pytest.raises(ValueError, match="PLAN_MISMATCH"):
        lab.verify_decisions(changed)
    assert step("REVIEW_LIVE")["reasons"] == blocks
    blocks = []
    head = step("REVIEW_LIVE")
    assert head["phase"] == "LIVE_ELIGIBLE" and not head["financialWrites"]
    assert call("replay", experiment=eid)["matched"]
    with psycopg.connect(dsn) as db:
        db.execute(
            "UPDATE public.research_events SET body=body-'data' WHERE experiment=%s AND seq=2",
            (eid,),
        )
        with pytest.raises(ValueError, match="CORRUPT_CHAIN"):
            lab.execute(db, "status", dict(experiment=eid), REV)
        db.rollback()
    assert call("status", experiment=eid) == head


def test_pinned_release_rejects_absence_tamper_review_and_unknown_revision(tmp_path, monkeypatch):
    import hashlib

    from ordivon_capital.applications import research_release as old

    monkeypatch.setattr(old, "RELEASES", tmp_path)
    spec = lab.proposal(e.Hypothesis.REVERT, CUT, REV)
    with pytest.raises(ValueError, match="FROZEN_RELEASE_MISSING"):
        old.frozen_root(spec)
    with pytest.raises(ValueError, match="INVALID_REVISION"):
        old.frozen_root({**spec, "revision": "../other"})
    root = tmp_path / REV / "domains/capital"
    root.mkdir(parents=True)
    (root / "REVISION").write_text(REV)
    for name in spec["contract"]["sources"]:
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"sample")
        spec["contract"]["sources"][name] = hashlib.sha256(b"sample").hexdigest()
    assert old.frozen_root(spec) == root
    with pytest.raises(ValueError, match="CURRENT_LIVE_REVIEW_REQUIRED"):
        old.run_frozen(spec, "advance", dict(action="REVIEW_LIVE"))
    (root / "uv.lock").write_bytes(b"different")
    with pytest.raises(ValueError, match="FROZEN_SOURCE_CHANGED"):
        old.frozen_root(spec)


def test_only_coordinator_upgrades_can_reuse_execution_binding():
    frozen = lab.contract()
    current = copy.deepcopy(frozen)
    current["sources"]["src/ordivon_capital/applications/research_lab.py"] = "changed"
    assert lab.compatible_execution(frozen, current)
    current["configs"][e.UNIVERSE[0]]["clip_lots"] += 1
    assert not lab.compatible_execution(frozen, current)
    assert not lab.valid_native_window(
        dict(startMs=CUT, endMs=CUT + e.FORWARD * e.DAY, nativePaperFills={}), CUT
    )


def test_fraction_reconstruction_for_long_short_funding_and_forged_net():
    from ordivon_capital.research.reversal_audit import audit_reversal

    x = lab.proposal(e.Hypothesis.REVERT, CUT, REV)
    panel = fixture(CUT, 12)
    for rows in panel.values():
        rows[203][2] = "62"
        rows[221][2] = "40"
        rows[208][3][1] = "0.0001"
        rows[224][3][1] = "-0.0005"
    score = e.evaluate(panel, x["contract"]["configs"], e.Hypothesis.REVERT, {}, 8, 12)
    audit = audit_reversal(x, panel, score)
    assert all(r["trades"] > 0 and D(r["fundingUSDT"]) > 0 for r in audit["symbols"].values())
    score["candidate"]["netUSDT"] = "999"
    with pytest.raises(ValueError, match="CASH_ATTRIBUTION_MISMATCH"):
        audit_reversal(x, panel, score)
