"""Paper execution evidence is a typed economic fact, not a trusted summary."""

from decimal import Decimal as D
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from test_execution_realism import SYM, T0, sim, tape
from test_opportunity_ledger import connect as connect

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.research.opportunity_execution import evidence_trip, plan
from ordivon_capital.research.perp_experiment import digest


def terms(**kwargs):
    params = dict(
        experiment=digest(uuid4().hex),
        symbol=SYM,
        side="LONG",
        quantity="0.12",
        entry_ms=T0,
        exit_ms=T0 + 300,
        entry_limit="100.12",
        exit_limit="101.18",
        planned_risk_usdt="0.05",
        depth_fraction="1",
        latency_ms=70,
        max_gap_ms=2000,
    )
    return plan(**(params | kwargs))


def report(spec, rows=None):
    e = sim(
        rows,
        leg=spec["side"],
        entry_limit=spec["entry_limit"],
        exit_limit=spec["exit_limit"],
        quantity=spec["quantity"],
    )
    return e | dict(tapeDigest=digest(["tape", spec, e]))


@pytest.mark.parametrize(
    "where,field,value",
    [
        ("entry", "vwap", "1234"),
        ("entry", "impactUSDT", "1000"),
        ("exit", "timingUSDT", "12"),
        ("entry", "spreadUSDT", "-5"),
        ("exit", "receivedNs", (T0 + 7000) * 1000000),
        ("entry", "decisionReceivedNs", (T0 - 2101) * 1000000),
        ("exit", "eventMs", T0 - 3000),
        ("exit", "updateId", 1),
        ("entry", "arrivalTouch", "101"),
        (None, "spreadUSDT", "0"),
        (None, "timingUSDT", "0"),
        (None, "impactUSDT", "0"),
        (None, "netR", "999"),
        (None, "reasons", ["ENTRY_MISSING_ARRIVAL_BOOK"]),
    ],
)
def test_reject_contradictory_receipt_with_unchanged_cash(where, field, value):
    spec = terms()
    evidence = report(spec)
    assert evidence_trip(ledger._id(spec), spec, evidence)
    (evidence[where] if where else evidence)[field] = value
    with pytest.raises(ValueError):
        evidence_trip(ledger._id(spec), spec, evidence)


def test_split_and_duplicate_price_level_cannot_reenter_a_single_ioc():
    spec = terms()
    evidence = report(spec)
    first = evidence["entry"]["fills"][0]
    half = first | dict(
        quantity=str(D(first["quantity"]) / 2), feeUSDT=str(D(first["feeUSDT"]) / 2)
    )
    evidence["entry"]["fills"][:1] = [half, half]
    with pytest.raises(ValueError):
        evidence_trip(ledger._id(spec), spec, evidence)


def test_invalid_net_return_cannot_be_published_for_open_exposure():
    spec = terms(exit_limit="101.2")
    evidence = report(spec)
    assert evidence["state"] == "OPEN"
    evidence["netR"] = "0"
    with pytest.raises(ValueError):
        evidence_trip(ledger._id(spec), spec, evidence)


@pytest.mark.parametrize(
    "side,entry,exit", [("LONG", "100.12", "101.20"), ("SHORT", "100.06", "101.22")]
)
def test_restart_rebuilds_unique_partial_inventory_with_no_fictitious_close(
    connect, monkeypatch, side, entry, exit
):
    spec = terms(side=side, entry_limit=entry, exit_limit=exit)
    now = T0 - 1
    monkeypatch.setattr(ledger, "_clock", lambda db: now)
    with connect() as db:
        oid = ledger.register(db, **spec)["opportunity"]
        now = T0 + 6000
        row = ledger.settle(db, oid, report)
        assert row["state"] == "OPEN"
        initial = ledger.query(db, spec["experiment"], "executionPaper")
    with connect() as db:
        assert ledger.settle(db, oid, lambda _: pytest.fail("duplicate replay")) == row
        restarted = ledger.query(db, spec["experiment"], "executionPaper")
        assert restarted == initial
        assert restarted["distribution"]["netUSDT"] is None
        journal = restarted["executionLedger"]
        assert journal["orderCount"] == 2 and journal["fillCount"] == 3
        assert journal["unresolvedCount"] == 1
        (position,) = journal["openPositions"]
        assert position["opportunity"] == oid and position["receipt"] == row["receipt"]
        sign, a, b, c = (
            (1, D("100.1"), D("100.12"), D("101.20"))
            if side == "LONG"
            else (-1, D("100.08"), D("100.06"), D("101.22"))
        )
        debit = a * D("0.05") + b * D("0.07")
        credit = c * D("0.05")
        fees = (debit + credit) * D("0.0004")
        assert D(position["signedQuantity"]) == sign * D("0.07")
        assert D(journal["feesUSDT"]) == fees == D(position["feesUSDT"])
        assert (
            D(journal["signedBasisUSDT"]) == sign * b * D("0.07") == D(position["signedBasisUSDT"])
        )
        assert D(journal["syntheticCashFlowUSDT"]) == sign * (credit - debit) - fees
        assert (
            D(journal["realizedNetUSDT"])
            == sign * (c - a) * D("0.05") - fees
            == D(position["realizedNetUSDT"])
        )


def test_retry_must_extend_the_observed_prefix_and_apply_entry_once(monkeypatch, connect):
    spec = terms()
    now = T0 - 1
    monkeypatch.setattr(ledger, "_clock", lambda db: now)
    with connect() as db:
        oid = ledger.register(db, **spec)["opportunity"]
        now = T0 + 6000
        partial = ledger.settle(db, oid, lambda x: report(x, tape()[:-1]))
        assert partial["state"] == "INCOMPLETE" and partial["evidence"]["entry"]["fills"]
    now += 30001
    with connect() as db:
        with pytest.raises(ValueError, match="IOC_PREFIX_CONFLICT"):
            ledger.settle(db, oid, lambda x: report(x, []))
        assert ledger.inspect_registration(db, oid) == partial
        prior = ledger.query(db, spec["experiment"], "executionPaper")["executionLedger"]
        assert prior["openPositions"][0]["standing"] == "INCOMPLETE"
        assert prior["fillCount"] == 2 and prior["unresolvedCount"] == 1
        final = ledger.settle(db, oid, report)
        assert final["previous"] == partial["receipt"]
    with connect() as db:
        journal = ledger.query(db, spec["experiment"], "executionPaper")["executionLedger"]
        assert (
            journal["fillCount"] == 4
            and journal["orderCount"] == 2
            and journal["openPositions"] == []
        )
        assert journal["realizedNetUSDT"] == final["evidence"]["netUSDT"]
        assert journal["feesUSDT"] == final["evidence"]["feesUSDT"]
        assert journal["unresolvedCount"] == 0


def test_reopened_rehashed_pg_receipt_still_needs_economic_validation(monkeypatch, connect):
    spec = terms()
    now = T0 - 1
    monkeypatch.setattr(ledger, "_clock", lambda db: now)
    with connect() as db:
        oid = ledger.register(db, **spec)["opportunity"]
        now = T0 + 6000
        row = ledger.settle(db, oid, report)
        del row["receipt"]
        row["evidence"]["exit"]["impactUSDT"] = "3"
        db.execute(
            "UPDATE public.research_ioc_events SET receipt=%s,body=%s WHERE opportunity=%s AND seq=1",
            (digest(row), Jsonb(row), oid),
        )
    with connect() as db:
        with pytest.raises(ValueError):
            ledger.inspect_registration(db, oid)


def test_sync_rechecks_decision_receipt_before_any_pg_projection(connect, monkeypatch):
    from test_opportunity_ledger import CUT, candles, lab

    rev = uuid4().hex + "0" * 8
    monkeypatch.setattr(lab, "now_ms", lambda: CUT + 100)
    monkeypatch.setattr(lab, "capture", candles)
    with connect() as db:
        head = lab.execute(db, "propose", {"hypothesis": "REVERSAL_24H"}, rev)
        eid = head["experiment"]
        for act in ["FREEZE", "VALIDATE", "TEST"]:
            prior = head["receipt"]
            head = lab.execute(db, "advance", dict(experiment=eid, expected=prior, action=act), rev)
        with pytest.raises(ValueError, match="STALE_RECEIPT"):
            ledger.sync(db, eid, expected=prior)
        assert (
            db.execute(
                "SELECT COUNT(*) FROM research_opportunities WHERE experiment=%s", (eid,)
            ).fetchone()[0]
            == 0
        )
        correct = ledger.sync(db, eid, expected=head["receipt"])
        assert correct["receipt"] == head["receipt"]
        assert ledger.sync(db, eid) == correct


@pytest.mark.parametrize("expired", [True, False])
@pytest.mark.parametrize("entered", [True, False])
def test_unrecoverable_missing_book_keeps_residual_in_pending_only(
    connect, monkeypatch, expired, entered
):
    from ordivon_capital.applications.finance_next import resume
    from ordivon_capital.research.opportunity_resume import RETRY_WINDOW_MS, ready_ms

    spec = terms()
    now = T0 - 1
    monkeypatch.setattr(ledger, "_clock", lambda db: now)
    rows = tape()[:-1] if entered else []
    if not expired:
        rows = tape()
        rows[2 if entered else 1]["epoch"] = "B"
    with connect() as db:
        oid = ledger.register(db, **spec)["opportunity"]
        now = ready_ms(spec)
        row = ledger.settle(db, oid, lambda x: report(x, rows))
        assert row["state"] == "INCOMPLETE"
        assert bool(D(row["evidence"]["remaining"])) == entered
        if expired:
            now += RETRY_WINDOW_MS + 1
    with connect() as db:
        restored = ledger.inspect_registration(db, oid)
        view = resume([restored], now, dict(goal="RECOVER", pending_only=True))
        assert view["matched"] == int(entered)
        if entered:
            (item,) = view["entries"]
            assert item["nextAction"] == "REVIEW_REMAINDER"
            assert item["retryAtMs"] is None and item["call"]["effect"] == "READ"
        else:
            assert view["counts"] == {"EXCLUDE_INTERVAL": 1}
        assert oid not in ledger.pending(db, now)
        assert ledger.settle(db, oid, lambda _: pytest.fail("replayed unsalvageable gap")) == row


def test_missing_book_cannot_hide_a_complete_pair_of_fills():
    spec = terms()
    evidence = report(spec)
    evidence.update(
        state="INCOMPLETE",
        reasons=["EXIT_MISSING_ARRIVAL_BOOK"],
        netR=None,
        grossUSDT=None,
        netUSDT=None,
    )
    with pytest.raises(ValueError):
        evidence_trip(ledger._id(spec), spec, evidence)
