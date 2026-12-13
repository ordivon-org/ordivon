from copy import deepcopy
from os import getenv
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.research.opportunity_resume import (
    RETRY_DELAY_MS,
    RETRY_REASONS,
    RETRY_WINDOW_MS,
    TAPE_FLUSH_MS,
    decision,
    ready_ms,
)

SPEC = dict(exit_ms=1_800_000_000_000, latency_ms=180, max_gap_ms=5_000)
READY = SPEC["exit_ms"] + 8_180
DEADLINE = READY + RETRY_WINDOW_MS
REGISTERED = dict(state="REGISTERED", spec=SPEC, settledMs=None, evidence=None)


def missing(reason, at=READY):
    return dict(state="INCOMPLETE", spec=SPEC, settledMs=at, evidence={"reasons": [reason]})


def test_registration_without_ready_field_retains_immutable_receipt_and_no_retry_cutoff():
    row = dict(**REGISTERED, receipt="a" * 64)
    original = deepcopy(row)
    assert TAPE_FLUSH_MS == 3_000
    assert ready_ms(SPEC) == READY
    assert decision(row, READY - 1) == dict(
        nextAction="WAIT_FOR_SWEEP", retryAtMs=READY, retryUntilMs=None
    )
    for now in (READY, DEADLINE + 1):
        assert decision(row, now) == dict(
            nextAction="READY_TO_SETTLE", retryAtMs=READY, retryUntilMs=None
        )
    assert row == original


@pytest.mark.parametrize("stage", ("ENTRY", "EXIT"))
@pytest.mark.parametrize("point", ("DECISION", "ARRIVAL"))
def test_missing_book_delay_and_inclusive_retry_deadline(stage, point):
    row = missing(f"{stage}_MISSING_{point}_BOOK", READY + 4_000)
    first = READY + 34_000
    assert DEADLINE - READY == 300_000
    assert decision(row, first - 1) == dict(
        nextAction="CHECK_MISSING_BOOK", retryAtMs=first, retryUntilMs=DEADLINE
    )
    for now in (first, DEADLINE):
        assert decision(row, now) == dict(
            nextAction="READY_TO_SETTLE", retryAtMs=first, retryUntilMs=DEADLINE
        )
    assert decision(row, DEADLINE + 1) == dict(
        nextAction="EXCLUDE_INTERVAL", retryAtMs=None, retryUntilMs=DEADLINE
    )


def test_first_failure_controls_recovery_and_late_sweeps_cannot_extend_window():
    row = missing("EXIT_EPOCH_BREAK")
    row["evidence"]["reasons"].append("ENTRY_MISSING_ARRIVAL_BOOK")
    for bad in (row, missing("ENTRY_MISSING_OTHER")):
        assert decision(bad, READY + RETRY_DELAY_MS) == dict(
            nextAction="EXCLUDE_INTERVAL", retryAtMs=None, retryUntilMs=None
        )
    too_late = missing("EXIT_MISSING_ARRIVAL_BOOK", DEADLINE - RETRY_DELAY_MS + 1)
    assert decision(too_late, DEADLINE - 1) == dict(
        nextAction="EXCLUDE_INTERVAL", retryAtMs=None, retryUntilMs=DEADLINE
    )


@pytest.mark.parametrize(
    ("state", "action"),
    [
        ("OPEN", "REVIEW_REMAINDER"),
        ("REJECTED", "REVIEW_RULES"),
        ("CLOSED", "COMPLETE"),
        ("NO_ENTRY", "COMPLETE"),
    ],
)
def test_no_automatic_retry_for_final_states(state, action):
    assert decision({"state": state}, READY) == dict(
        nextAction=action, retryAtMs=None, retryUntilMs=None
    )


def test_future_state_or_bad_clock_does_not_default_to_complete():
    with pytest.raises(ValueError, match="INVALID_OPPORTUNITY_STATE"):
        decision({"state": "UNKNOWN"}, READY)
    for invalid in (None, True, -1, 1.25):
        with pytest.raises(ValueError, match="INVALID_RESUME_TIME"):
            decision(REGISTERED, invalid)


def test_pg_pending_and_read_projection_agree_on_each_boundary():
    dsn = getenv("ORDIVON_CAPITAL_PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PostgreSQL required")
    later = READY + 41
    rows = [
        REGISTERED,
        *[missing(reason, later) for reason in RETRY_REASONS],
        missing("EXIT_EPOCH_BREAK"),
        missing("ENTRY_MISSING_ARRIVAL_BOOK", DEADLINE - RETRY_DELAY_MS + 1),
        {**REGISTERED, "state": "CLOSED"},
    ]
    heads = {uuid4().hex: row for row in rows}
    with psycopg.connect(dsn) as db, db.transaction(force_rollback=True):
        db.execute(ledger.DDL)
        eid = uuid4().hex
        for oid, row in heads.items():
            history = [REGISTERED] if row is REGISTERED else [REGISTERED, row]
            for seq, event in enumerate(history):
                db.execute(
                    """INSERT INTO public.research_ioc_events
                    (experiment,opportunity,seq,receipt,body) VALUES (%s,%s,%s,%s,%s)""",
                    (eid, oid, seq, uuid4().hex, Jsonb(event)),
                )
        for boundary in (READY, later + RETRY_DELAY_MS, DEADLINE):
            for t in (boundary - 1, boundary, boundary + 1):
                scheduled = set(ledger.pending(db, t, limit=256)) & heads.keys()
                projected = {
                    oid
                    for oid, row in heads.items()
                    if decision(row, t)["nextAction"] == "READY_TO_SETTLE"
                }
                assert scheduled == projected
