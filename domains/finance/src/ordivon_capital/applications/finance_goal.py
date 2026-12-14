"""A read-only projection of owner receipts. The caller explicitly dispatches each effect."""

from decimal import Decimal

from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.applications import research_lab as lab
from ordivon_capital.research import strategy_program
from ordivon_capital.research.opportunity import CASH, total
from ordivon_capital.research.opportunity_replay import reconstruct
from ordivon_capital.research.paper_goal import WRITE, Facts, Step, effects, limit, resolve
from ordivon_capital.research.paper_intent import intent
from ordivon_capital.research.perp_experiment import DAY, FORWARD, Hypothesis, Phase, digest
from ordivon_capital.trading.usdm_protocol import require


def ledger_witness(db, eid, rows, window, idx):
    receipt = rows[idx][1]
    try:
        doc = ledger._projection(db, eid, window, receipt)
    except ValueError as exc:
        if str(exc) == "SYNC_OPPORTUNITIES_REQUIRED":
            return None
        raise
    data = lab.payloads(rows)
    panel = lab.forward_panel(data) if window == "forwardPaper" else data[1]["panel"]
    m = data[idx]["metrics"]
    candidate = m["candidate"]
    rebuilt = reconstruct(data[0], panel, m, data[2]["model"], receipt)
    amounts = total(rebuilt)
    require(
        doc["groups"] == rebuilt
        and doc["fundingIncluded"] is True
        and doc["snapshotDigest"] == digest(panel)
        and doc["tradeDigest"] == candidate["tradeDigest"]
        and all(Decimal(amounts[k]) == Decimal(candidate[k]) for k in CASH),
        "FORWARD_LEDGER_MISMATCH" if window == "forwardPaper" else "HISTORICAL_LEDGER_MISMATCH",
    )
    return doc["ledgerDigest"]


def call(step, hypothesis, eid, receipt, program=None):
    if step == Step.PROPOSE:
        tool = "finance_lab_propose"
        args = dict(hypothesis=hypothesis, expected_experiment=eid)
        if program is not None:
            args["program"] = program
    elif step == Step.SYNC:
        tool = "finance_opportunity_sync"
        args = dict(experiment=eid, expected=receipt)
    else:
        tool = "finance_lab_advance"
        args = dict(experiment=eid, expected=receipt, action=step.name)
    return dict(tool=tool, args=args, effects=effects(step))


def project(db, query, revision):
    target = query["target"]
    days = query.get("closedDays", 1)
    allowed = query.get("allowedEffects", [])
    require(
        target in {"PAPER", "PAPER_LEDGER"}
        and type(days) is int
        and 1 <= days <= FORWARD
        and set(allowed) <= {"PUBLIC_READ", "RESEARCH_PG"},
        "INVALID_PAPER_GOAL",
    )
    now = lab.now_ms()
    family = Hypothesis(query["hypothesis"]) if query.get("hypothesis") else None
    require(family or query.get("experiment"), "MISSING_SUBJECT")
    program = query.get("program")
    require(program is None or family == Hypothesis.PROGRAM, "UNEXPECTED_PROGRAM")
    draft = (
        lab.proposal(family, now, revision, program=program)
        if family
        and (family != Hypothesis.PROGRAM or program is not None or not query.get("experiment"))
        else None
    )
    candidate = digest(draft) if draft else None
    eid = query.get("experiment") or candidate
    rows = lab.read_rows(db, eid)
    ledger_goal = target == "PAPER_LEDGER"
    proof = None
    current = True
    if rows:
        spec = rows[0][2]["data"]
        require(family is None or spec["hypothesis"] == family, "HYPOTHESIS_MISMATCH")
        family = Hypothesis(spec["hypothesis"])
        if program is not None:
            require(
                digest(strategy_program.normalize(program)) == spec.get("programDigest"),
                "PROGRAM_MISMATCH",
            )
        head = lab.execute(db, "status", dict(experiment=eid), revision)
        require(head["receipt"] == rows[-1][1] and head["experiment"] == eid, "RECEIPT_CHANGED")
        phase = Phase(head["phase"])
        if phase == Phase.PROPOSED:
            current = spec["cut"] == now // DAY * DAY
        if phase == Phase.OOS_PASSED:
            current = now < head["paperStartMs"]
        if len(rows) >= 4:
            proof = lab.execute(db, "replay", dict(experiment=eid), revision)
            require(
                proof["matched"] is True and proof["receipt"] == head["receipt"],
                "REPLAY_HEAD_CHANGED",
            )
    else:
        require(family and candidate == eid, "UNKNOWN_OR_EXPIRED_EXPERIMENT")
        spec = draft
        head = {}
        phase = None

    seen = head.get("paperDays") or 0
    observed = seen >= days
    wake = head.get("nextObservationMs")
    ledgers = {}
    missing = []
    if ledger_goal and proof and phase in (Phase.PAPER, Phase.LIVE_REVIEW, Phase.LIVE_ELIGIBLE):
        _, refs = ledger._sources(db, eid, rows[-1][1])
        for window, (idx, _, _) in refs.items():
            witness = ledger_witness(db, eid, rows, window, idx)
            if witness is None:
                missing.append(window)
            else:
                ledgers[window] = witness
    booked = ledgers.get("forwardPaper")
    f = Facts(
        phase,
        ledger_goal,
        observed,
        booked is not None,
        wake is not None and wake <= now,
        current,
        bool(missing),
    )
    requested = resolve(f)
    action = limit(requested, allowed)
    receipt = head.get("receipt")
    proposal = call(action, family, eid, receipt, spec.get("program")) if action in WRITE else None
    state = (
        "OFFERED" if proposal else "BLOCKED" if action in (Step.STOP, Step.DENIED) else action.name
    )
    cause = list(head.get("reasons", []))
    if action == Step.STOP:
        cause.append("CUT_OR_ADMISSION_EXPIRED" if not current else "NO_PAPER_PATH")
    if action == Step.WAIT:
        cause.append("WAIT_FOR_CLOSED_UTC_DAY")
    if requested == Step.SYNC:
        cause.append("SYNC_OPPORTUNITIES_REQUIRED")
    if action == Step.DENIED:
        cause.append("EFFECT_OUTSIDE_GOAL")
    resume = dict(
        query=dict(
            target=target,
            closedDays=days,
            hypothesis=family,
            experiment=eid,
            allowedEffects=allowed,
        )
    )
    if spec.get("program") is not None:
        resume["query"]["program"] = spec["program"]
    return dict(
        independent=proof["independent"] if proof else None,
        target=target,
        experiment=eid,
        hypothesis=family,
        phase=phase,
        intent=intent(spec)
        if spec["revision"] == revision and spec["contractDigest"] == digest(lab.contract())
        else None,
        state=state,
        step=action.name,
        receipt=receipt,
        sequence=head.get("sequence"),
        call=proposal,
        resume=dict(tool="finance_goal", args=resume, effects=["READ"]),
        missingEffects=sorted(set(effects(requested)) - set(allowed)),
        reasons=cause,
        snapshotDigest=head.get("snapshotDigest"),
        modelDigest=head.get("modelDigest"),
        replayMatched=bool(proof),
        dataSource=(head.get("dataEvidence") or {}).get("source"),
        validationSeal=head.get("validationSeal"),
        testSeal=head.get("testSeal"),
        paperStartMs=head.get("paperStartMs"),
        paperDays=seen,
        nextObservationMs=wake,
        ledgerDigest=booked,
        ledgerDigests=ledgers,
        missingLedgers=missing,
        financialWrites=False,
        submissionAllowed=False,
        automaticRetryAdmissible=False,
    )
