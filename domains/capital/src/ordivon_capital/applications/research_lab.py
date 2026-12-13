"""Append-only experiment receipts. The lab owns research evidence, never order submission."""

import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from ordivon_capital.applications.equity_perp_paper_product import RunConfig
from ordivon_capital.markets.equity_perp_paper_feed import BinancePerpPublic
from ordivon_capital.research import experiment_gate as gate
from ordivon_capital.research import freeze_evidence as frozen
from ordivon_capital.research import independent_windows, strategy_program
from ordivon_capital.research.experiment_protocol import freeze_experiment_plan
from ordivon_capital.research.perp_experiment import (
    DAY,
    EDGES,
    FORWARD,
    HISTORY,
    HOUR_MS,
    SLIP,
    TRAIN,
    UNIVERSE,
    VALID,
    Action,
    Hypothesis,
    Phase,
    digest,
    evaluate,
    fit,
    replay,
    validate_panel,
    verdict,
)
from ordivon_capital.trading.usdm_protocol import require

ROOT = Path(__file__).resolve().parents[3]
BINDING = Path("/etc/ordivon-capital-paper/public-binding.json")
DDL = """
CREATE TABLE IF NOT EXISTS public.research_events(
 experiment text NOT NULL, seq int NOT NULL, receipt text UNIQUE NOT NULL, body jsonb NOT NULL,
 PRIMARY KEY(experiment,seq));
"""


def stamp(ms):
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


def now_ms():
    return int(datetime.now(UTC).timestamp() * 1000)


def capture(start, days):
    end = start + days * DAY - 1
    require(start % DAY == 0 and 0 < days <= HISTORY and end < now_ms(), "UNFINISHED_SAMPLE")

    def read(symbol):
        venue = BinancePerpPublic(symbol, BINDING)
        bars = venue.bars(start, end, days * 24)
        funding = {}
        for f in venue.funding(start, end):
            key = f.ts // HOUR_MS * HOUR_MS
            require(key not in funding, "DUPLICATE_FUNDING")
            funding[key] = [f.ts, f.rate, f.mark]
        rows = []
        for bar in bars:
            require(
                bar[6] == bar[0] + HOUR_MS - 1
                and isinstance(bar[1], str)
                and isinstance(bar[4], str),
                "MALFORMED_BAR",
            )
            rows.append([bar[0], bar[1], bar[4], funding.pop(bar[0], None)])
        require(not funding, "UNALIGNED_FUNDING")
        return symbol, rows

    with ThreadPoolExecutor(3) as pool:
        panel = dict(pool.map(read, UNIVERSE))
    validate_panel(panel, start, days)
    return frozen.PublicPanel(panel)


def contract():
    configs = {}
    for s in UNIVERSE:
        cfg = RunConfig.load(ROOT / "config/equity_perp_paper" / (s + ".json"))
        require(cfg.symbol == s and cfg.signed, "CONFIG_BINDING")
        configs[s] = vars(cfg)
    paths = (
        "uv.lock",
        frozen.SOURCE_FILE,
        "src/ordivon_capital/markets/paper_network_binding.py",
        "src/ordivon_capital/research/perp_experiment.py",
        "src/ordivon_capital/research/paper_hourly_policy.py",
        "src/ordivon_capital/research/experiment_protocol.py",
        "src/ordivon_capital/markets/equity_perp_paper_feed.py",
        "src/ordivon_capital/applications/research_lab.py",
        "src/ordivon_capital/applications/equity_perp_paper_product.py",
        "src/ordivon_capital/markets/equity_perp_product.py",
        "src/ordivon_capital/trading/usdm_protocol.py",
        "src/ordivon_capital/research/strategy_program.py",
        "src/ordivon_capital/research/strategy_oracle.py",
        "src/ordivon_capital/research/independent_windows.py",
        gate.SOURCE_FILE,
        "src/ordivon_capital/research/experiment_rules.py",
    )
    return dict(
        configs=configs,
        sources={p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in paths},
        slippage=str(SLIP),
        python=sys.version.split()[0],
        universe=UNIVERSE,
    )


def proposal(hypothesis, now, revision, *, program=None):
    extra = {}
    if hypothesis == Hypothesis.PROGRAM:
        require(program is not None, "MISSING_PROGRAM")
        frozen_program = strategy_program.normalize(program)
        extra = dict(program=frozen_program, programDigest=digest(frozen_program))
    else:
        require(program is None, "UNEXPECTED_PROGRAM")
    spec = contract()
    return dict(
        **extra,
        protocol=gate.VERSION,
        hypothesis=Hypothesis(hypothesis).value,
        cut=now // DAY * DAY,
        revision=revision,
        contract=spec,
        contractDigest=digest(spec),
    )


def freeze_plan(spec, panel, accepted, source=frozen.PUBLIC):
    end = spec["cut"]
    train = end - (HISTORY - TRAIN) * DAY

    def span(start, stop):
        return dict(start=stamp(start)[:10], end=stamp(stop - 1)[:10])

    hold = (accepted // DAY + 1) * DAY
    return freeze_experiment_plan(
        dict(
            schemaVersion=1,
            kind="ordivon.capital.research.plan",
            hypothesisId=spec["hypothesis"]
            + (":" + spec["programDigest"] if "programDigest" in spec else ""),
            effectBoundary="RESEARCH_ONLY",
            frozenAt=stamp(accepted),
            codeRevision=spec["revision"],
            configDigest="sha256:" + spec["contractDigest"],
            environmentDigest="sha256:" + digest(spec["contract"]["sources"]),
            trialsPlanned=1,
            baselineId="HOLD+DIRECTIONAL_V2",
            metricDefinition="NET_AFTER_FUNDING_FEES_SLIPPAGE_AND_FORCED_EXIT",
            partitions=dict(
                train=span(end - HISTORY * DAY, train),
                validation=span(train, end),
                holdout=span(hold, hold + FORWARD * DAY),
            ),
            historicalSources=[
                dict(
                    sourceId=source,
                    snapshotDigest="sha256:" + digest(panel),
                    observedThrough=stamp(end - 1),
                    availableAt=stamp(accepted),
                )
            ],
        )
    )


def verify_obs(rows):
    if len(rows) < 2:
        return
    spec = rows[0][2]["data"]
    if frozen.SOURCE_FILE not in spec["contract"]["sources"]:
        require(
            "protocol" not in spec
            and all("dataEvidence" not in event["data"] for _, _, event in rows),
            "EVIDENCE_DOWNGRADE",
        )
        return
    snap = rows[1][2]["data"]
    at = rows[1][2]["recordedMs"]
    as_of = now_ms()
    require(type(at) is int and at <= as_of, "INVALID_CAPTURE_TIME")
    evidence = snap.get("dataEvidence")
    cut = spec["cut"]
    frozen.verify(snap["panel"], cut - HISTORY * DAY, HISTORY, evidence, at)
    require(evidence["snapshotDigest"] == snap["snapshotDigest"], "SNAPSHOT_CHANGED")
    capture_ms = evidence["capturedMs"]
    require(
        rows[0][2]["recordedMs"] <= capture_ms
        and capture_ms // DAY * DAY == cut
        and snap["paperStartMs"] == cut + DAY,
        "INVALID_FREEZE_TIME",
    )
    require(
        snap["plan"] == freeze_plan(spec, snap["panel"], capture_ms, evidence["source"]),
        "PLAN_MISMATCH",
    )
    start = cut
    for _, _, event in rows[5:]:
        if event["action"] == Action.OBSERVE_PAPER:
            data = event["data"]
            forward = data["forward"]
            require(
                isinstance(forward, dict) and isinstance(forward.get(UNIVERSE[0]), list),
                "INVALID_BARS",
            )
            days = len(forward[UNIVERSE[0]]) // 24
            frozen.verify(forward, start, days, data.get("dataEvidence"), event["recordedMs"])
            require(
                at <= data["dataEvidence"]["capturedMs"] <= event["recordedMs"] <= as_of,
                "INVALID_CAPTURE_TIME",
            )
            at = event["recordedMs"]
            start += days * DAY
            require(cut + DAY < start <= cut + (1 + FORWARD) * DAY, "INVALID_HOLDOUT_TIME")


def verify_chain(rows, eid):
    prev = None
    phase = None
    for i, (seq, key, event) in enumerate(rows):
        require(
            seq == i
            and key == digest(event)
            and event["previous"] == prev
            and event["experiment"] == eid,
            "CORRUPT_CHAIN",
        )
        state = Phase(event["phase"])
        if i == 0:
            require(
                state == Phase.PROPOSED
                and digest(event["data"]) == eid
                and event["action"] == "PROPOSE",
                "INVALID_PROPOSAL",
            )
        else:
            require(
                phase in EDGES and event["action"] == EDGES[phase][0] and state in EDGES[phase][1],
                "ILLEGAL_EDGE",
            )
        prev = key
        phase = state
    verify_obs(rows)
    gate.verify(rows)


def payloads(rows):
    return [event["data"] for _, _, event in rows]


def checkpoint(rows, extra=()):
    _, head, event = rows[-1]
    data = payloads(rows)
    spec = data[0]
    phase = Phase(event["phase"])
    result = dict(
        experiment=event["experiment"],
        hypothesis=spec["hypothesis"],
        revision=spec["revision"],
        contractDigest=spec["contractDigest"],
        historyEndMs=spec["cut"] - 1,
        receipt=head,
        phase=phase,
        sequence=len(rows) - 1,
        nextAction=EDGES[phase][0] if phase in EDGES else None,
        reasons=list(extra) or event["data"].get("reasons", []),
        trialScope="SINGLE_SPEC_EXPLORATORY",
        financialWrites=False,
    )
    if "protocol" in spec:
        result["protocol"] = spec["protocol"]
        if "program" in spec:
            result.update(programDigest=spec["programDigest"], program=spec["program"])
        if len(data) > 2:
            result["validationSeal"] = data[2]["validationSeal"]
        if len(data) > 3:
            result["testSeal"] = data[3]["testSeal"]
    if len(data) > 1:
        result.update(
            snapshotDigest=data[1]["snapshotDigest"],
            planDigest=data[1]["plan"]["planDigest"],
            paperStartMs=data[1]["paperStartMs"],
        )
    evidence = next((r["dataEvidence"] for r in reversed(data) if "dataEvidence" in r), None)
    if evidence:
        result["dataEvidence"] = evidence
    if len(data) > 2:
        result.update(validation=data[2]["metrics"], modelDigest=digest(data[2]["model"]))
    if len(data) > 3:
        result.update(historicalOOS=data[3]["metrics"])
    if len(data) > 4 and rows[4][2]["phase"] == Phase.PAPER:
        observed = [d for d in data[5:] if "forward" in d]
        n = sum(len(d["forward"][UNIVERSE[0]]) for d in observed) // 24
        n = max(0, n - (data[1]["paperStartMs"] - spec["cut"]) // DAY)
        result.update(
            paperDays=n,
            nextObservationMs=data[1]["paperStartMs"] + (n + 1) * DAY if n < FORWARD else None,
        )
        if observed:
            result["forwardPaper"] = observed[-1]["metrics"]
    return result


def forward_panel(data):
    return {
        s: data[1]["panel"][s] + [r for d in data[5:] if "forward" in d for r in d["forward"][s]]
        for s in UNIVERSE
    }


def valid_native_window(review, start):
    return (
        review.get("startMs") == start
        and review.get("endMs") == start + FORWARD * DAY
        and all(
            type(review.get("nativePaperFills", {}).get(s)) is int
            and review["nativePaperFills"][s] > 0
            for s in UNIVERSE
        )
    )


def verify_decisions(rows):
    """Verify chronology and terminal decisions independently of the receipt hash chain."""
    data = payloads(rows)
    spec, snap = data[:2]
    times = [event["recordedMs"] for _, _, event in rows]
    require(times == sorted(times) and times[-1] <= now_ms(), "INVALID_EVENT_TIME")
    at = round(datetime.fromisoformat(snap["plan"]["plan"]["frozenAt"]).timestamp() * 1000)
    start = snap["paperStartMs"]
    require(
        times[0] <= at <= times[1]
        and spec["cut"] == at // DAY * DAY
        and start == spec["cut"] + DAY,
        "INVALID_FREEZE_TIME",
    )
    source = snap.get("dataEvidence", {}).get("source", frozen.PUBLIC)
    require(snap["plan"] == freeze_plan(spec, snap["panel"], at, source), "PLAN_MISMATCH")
    gate.verify(rows)
    reasons = verdict(data[2]["metrics"], data[3]["metrics"])
    expected = Phase.ELIMINATED if reasons else Phase.OOS_PASSED
    require(rows[3][2]["phase"] == expected and data[3]["reasons"] == reasons, "VERDICT_MISMATCH")
    if len(rows) <= 4:
        return
    if rows[4][2]["phase"] == Phase.ELIMINATED:
        require(
            times[4] >= start and data[4]["reasons"] == ["MISSED_PRECOMMITTED_START"],
            "INVALID_MISSED_START",
        )
        return
    require(times[4] < start, "LATE_ADMISSION")
    end = spec["cut"]
    for _, _, event in rows[5:]:
        record = event["data"]
        if event["action"] == Action.REVIEW_LIVE:
            if spec.get("protocol") == gate.VERSION:
                require(gate.observed_sources(rows), "UNATTESTED_SOURCE")
            require(
                end == start + FORWARD * DAY
                and spec["hypothesis"] == Hypothesis.CURRENT
                and record["review"]["blockers"] == []
                and valid_native_window(record["review"], start),
                "INVALID_LIVE_EVIDENCE",
            )
            continue
        hours = len(record["forward"][UNIVERSE[0]])
        require(hours > 0 and hours % 24 == 0, "INCOMPLETE_FORWARD_DAY")
        validate_panel(record["forward"], end, hours // 24)
        end += hours * HOUR_MS
        require(
            start < end <= min(event["recordedMs"], start + FORWARD * DAY), "INVALID_HOLDOUT_TIME"
        )
        done = end == start + FORWARD * DAY
        reasons = verdict(data[3]["metrics"], record["metrics"]) if done else []
        expected = Phase.PAPER if not done else Phase.ELIMINATED if reasons else Phase.LIVE_REVIEW
        require(
            record["reasons"] == reasons and event["phase"] == expected, "FORWARD_VERDICT_MISMATCH"
        )


def replay_report(rows, proof):
    independent = independent_windows.attest(rows)
    return proof | dict(
        independent=independent, independentReproduction=independent["scope"] == "FULL"
    )


def reproduce(rows, *, report=False):
    data = payloads(rows)
    require(len(data) >= 4, "TEST_REQUIRED")
    spec, snap = data[:2]
    require(digest(contract()) == spec["contractDigest"], "CONTRACT_CHANGED")
    require(snap["snapshotDigest"] == digest(snap["panel"]), "SNAPSHOT_CHANGED")
    validate_panel(snap["panel"], spec["cut"] - HISTORY * DAY, HISTORY)
    config = spec["contract"]["configs"]
    family = spec.get("program", spec["hypothesis"])
    model = data[2]["model"]
    v, t = replay(snap["panel"], config, family, model)
    require(
        v == data[2]["metrics"] and t == data[3]["metrics"] and verdict(v, t) == data[3]["reasons"],
        "HISTORY_MISMATCH",
    )
    verify_decisions(rows)
    if len(data) > 5:
        combined = forward_panel(data)
        days = len(combined[UNIVERSE[0]]) // 24
        validate_panel(combined, spec["cut"] - HISTORY * DAY, days)
        offset = (snap["paperStartMs"] - spec["cut"]) // DAY
        n = HISTORY
        for record in data[5:]:
            if "forward" in record:
                n += len(record["forward"][UNIVERSE[0]]) // 24
                require(
                    evaluate(combined, config, family, model, HISTORY + offset, n)
                    == record["metrics"],
                    "PAPER_MISMATCH",
                )
    proof = gate.proof(rows[0][2]["experiment"], rows[-1][1], t)
    if report:
        return replay_report(rows, proof)
    independent_windows.attest(rows)
    return proof


def validation_record(history, config, family, frozen_receipt):
    train = {k: v[: TRAIN * 24] for k, v in history.items()}
    validation = {k: v[: VALID * 24] for k, v in history.items()}
    model = fit(family, train)
    metrics = evaluate(validation, config, family, model, TRAIN, VALID)
    return dict(
        model=model,
        metrics=metrics,
        validationSeal=gate.validation_seal(frozen_receipt, model, metrics),
    )


def advance(rows, action, now, live_checks=None, archived_proof=None):
    _, _, event = rows[-1]
    phase = Phase(event["phase"])
    require(phase in EDGES and action == EDGES[phase][0], "ILLEGAL_ACTION")
    data = payloads(rows)
    spec = data[0]
    require(
        spec["contractDigest"] == digest(contract())
        or (
            action == Action.REVIEW_LIVE
            and archived_proof
            and archived_proof["matched"]
            and archived_proof["receipt"] == rows[-1][1]
        ),
        "CONTRACT_CHANGED",
    )
    config = spec["contract"]["configs"]
    family = spec.get("program", spec["hypothesis"])
    verify_obs(rows)
    if action == Action.FREEZE:
        require(now // DAY * DAY == spec["cut"], "EXPIRED_CUT_PROPOSE_TODAY")
        history = capture(spec["cut"] - HISTORY * DAY, HISTORY)
        at = now_ms()
        require(at // DAY == now // DAY, "EXPIRED_CUT_PROPOSE_TODAY")
        evidence = frozen.seal(history, spec["cut"] - HISTORY * DAY, HISTORY, at)
        plan = freeze_plan(spec, history, at, evidence["source"])
        return Phase.FROZEN, dict(
            panel=history,
            snapshotDigest=evidence["snapshotDigest"],
            dataEvidence=evidence,
            plan=plan,
            paperStartMs=(at // DAY + 1) * DAY,
        )
    snap = data[1]
    history = snap["panel"]
    if action == Action.VALIDATE:
        record = validation_record(history, config, family, rows[1][1])
        independent_windows.check(spec, history, record["metrics"], record["model"])
        return Phase.VALIDATED, record
    model = data[2]["model"]
    if action == Action.TEST:
        expected = validation_record(history, config, family, rows[1][1])
        require(digest(expected) == digest(data[2]), "VALIDATION_REPLAY_MISMATCH")
        metrics = evaluate(history, config, family, model, VALID, HISTORY)
        independent_windows.check(spec, history, metrics, model)
        reasons = verdict(data[2]["metrics"], metrics)
        return (Phase.ELIMINATED if reasons else Phase.OOS_PASSED), dict(
            metrics=metrics, reasons=reasons, testSeal=gate.test_seal(rows[2][1], metrics, reasons)
        )
    start = snap["paperStartMs"]
    if action == Action.ADMIT_PAPER:
        proof = reproduce(rows)
        if now_ms() >= start:
            return Phase.ELIMINATED, dict(reasons=["MISSED_PRECOMMITTED_START"])
        return Phase.PAPER, dict(proof=proof)
    if action == Action.OBSERVE_PAPER:
        offset = (start - spec["cut"]) // DAY
        seen = sum(len(row["forward"][UNIVERSE[0]]) for row in data[5:]) // 24
        elapsed = min(FORWARD, (now - start) // DAY)
        if elapsed <= max(0, seen - offset):
            return None, ["WAIT_FOR_CLOSED_UTC_DAY"]
        first = spec["cut"] + seen * DAY
        days = elapsed + offset - seen
        new = capture(first, days)
        evidence = frozen.seal(new, first, days, now_ms())
        panel = forward_panel([*data, dict(forward=new)])
        validate_panel(panel, spec["cut"] - HISTORY * DAY, HISTORY + offset + elapsed)
        metrics = evaluate(
            panel, config, family, model, HISTORY + offset, HISTORY + offset + elapsed
        )
        independent_windows.check(spec, panel, metrics, model)
        reasons = verdict(data[3]["metrics"], metrics) if elapsed == FORWARD else []
        state = (
            Phase.PAPER if elapsed < FORWARD else Phase.ELIMINATED if reasons else Phase.LIVE_REVIEW
        )
        return state, dict(metrics=metrics, forward=new, dataEvidence=evidence, reasons=reasons)
    if not gate.observed_sources(rows):
        return None, ["UNATTESTED_SOURCE"]
    proof = archived_proof or reproduce(rows)
    if family != Hypothesis.CURRENT:
        return None, ["NO_MATCHING_EXECUTION_ADAPTER"]
    if not live_checks or live_checks["blockers"]:
        return None, live_checks["blockers"] if live_checks else ["LIVE_EVIDENCE_MISSING"]
    require(valid_native_window(live_checks, start), "NATIVE_WINDOW_MISMATCH")
    return Phase.LIVE_ELIGIBLE, dict(proof=proof, review=live_checks)


def append(db, eid, rows, action, state, payload):
    recorded = now_ms()
    if action == Action.ADMIT_PAPER and recorded >= rows[1][2]["data"]["paperStartMs"]:
        state = Phase.ELIMINATED
        payload = dict(reasons=["MISSED_PRECOMMITTED_START"])
    body = dict(
        experiment=eid,
        phase=state,
        action=action,
        previous=rows[-1][1] if rows else None,
        recordedMs=recorded,
        data=payload,
    )
    row = (len(rows), digest(body), body)
    new = [*rows, row]
    verify_chain(new, eid)
    db.execute(
        "INSERT INTO public.research_events VALUES (%s,%s,%s,%s)",
        (eid, row[0], row[1], Jsonb(body)),
    )
    return checkpoint(new)


def read_rows(db, eid):
    rows = db.execute(
        "SELECT seq,receipt,body FROM public.research_events WHERE experiment=%s ORDER BY seq",
        (eid,),
    ).fetchall()
    verify_chain(rows, eid)
    return rows


def audit(db, eid, revision):
    from ordivon_capital.research.reversal_audit import audit_reversal

    rows = read_rows(db, eid)
    require(rows, "UNKNOWN_EXPERIMENT")
    check = execute(db, "replay", dict(experiment=eid), revision)
    require(check["matched"] and check["receipt"] == rows[-1][1], "REPLAY_HEAD_CHANGED")
    data = payloads(rows)
    spec, snap = data[:2]
    verify_decisions(rows)
    reports = {}
    if spec["hypothesis"] == Hypothesis.REVERT:
        reports["validation"] = audit_reversal(spec, snap["panel"], data[2]["metrics"])
        reports["historicalOOS"] = audit_reversal(spec, snap["panel"], data[3]["metrics"])
        forward = [d["metrics"] for d in data[5:] if "forward" in d]
        if forward:
            reports["forwardPaper"] = audit_reversal(spec, forward_panel(data), forward[-1])
    trials = db.execute(
        """SELECT count(*) FROM public.research_events WHERE seq=0
       AND body->'data'->>'cut'=%s""",
        (str(spec["cut"]),),
    ).fetchone()[0]
    return dict(
        experiment=eid,
        receipt=check["receipt"],
        phase=rows[-1][2]["phase"],
        sequence=rows[-1][0],
        revision=spec["revision"],
        currentRevision=revision,
        archivedEngine=digest(contract()) != spec["contractDigest"],
        hypothesis=spec["hypothesis"],
        matched=True,
        independentCandidate=check["independentReproduction"],
        independentAttribution=bool(reports),
        independent=check["independent"],
        attribution=reports,
        snapshotDigest=snap["snapshotDigest"],
        registeredAtSameCut=trials,
        financialWrites=False,
    )


def execute(db, operation, request, revision, live_reader=None):
    now = now_ms()
    if operation == "list":
        entries = db.execute("""SELECT experiment,seq,receipt,body->>'phase' FROM
                (SELECT DISTINCT ON (experiment) * FROM public.research_events
                 ORDER BY experiment,seq DESC) q ORDER BY (body->>'recordedMs')::bigint DESC LIMIT 32""").fetchall()
        return dict(
            entries=[
                dict(experiment=eid, sequence=n, receipt=k, phase=p) for eid, n, k, p in entries
            ]
        )
    if operation == "propose":
        spec = proposal(request["hypothesis"], now, revision, program=request.get("program"))
        eid = digest(spec)
        require(request.get("expected_experiment", eid) == eid, "PROPOSAL_BINDING_CHANGED")
    else:
        eid = request["experiment"]
    archived = False
    if operation == "audit":
        return audit(db, eid, revision)
    if operation in ("status", "advance", "replay"):
        first = db.execute(
            "SELECT receipt,body FROM public.research_events WHERE experiment=%s AND seq=0", (eid,)
        ).fetchone()
        require(first, "UNKNOWN_EXPERIMENT")
        key, body = first
        require(
            digest(body) == key and body["experiment"] == eid and digest(body["data"]) == eid,
            "CORRUPT_CHAIN",
        )
        original = body["data"]
        require(digest(original["contract"]) == original["contractDigest"], "CORRUPT_CONTRACT")
        if digest(contract()) != original["contractDigest"]:
            from ordivon_capital.applications.research_release import run_frozen

            require(
                not os.getenv("ORDIVON_RESEARCH_PINNED") and original["revision"] != revision,
                "FROZEN_CONTRACT_CHANGED",
            )
            archived = True
            if operation == "replay":
                rows = read_rows(db, eid)
                require(len(rows) >= 4, "TEST_REQUIRED")
                verify_decisions(rows)
            if operation != "advance" or request.get("action") != Action.REVIEW_LIVE:
                reply = run_frozen(original, operation, request)
                if operation == "replay":
                    require(
                        reply["receipt"] == rows[-1][1] and reply["matched"], "REPLAY_HEAD_CHANGED"
                    )
                    return replay_report(rows, reply)
                return reply
    if operation in ("propose", "advance"):
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (eid,))
    rows = read_rows(db, eid)
    if operation == "propose":
        return checkpoint(rows) if rows else append(db, eid, rows, "PROPOSE", Phase.PROPOSED, spec)
    require(rows, "UNKNOWN_EXPERIMENT")
    if operation == "status":
        return checkpoint(rows)
    if operation == "replay":
        return reproduce(rows, report=True)
    require(operation == "advance", "UNKNOWN_OPERATION")
    action = Action(request["action"])
    if request["expected"] != rows[-1][1]:
        # Lost acknowledgement can be recovered without repeating the effect.
        if any(e["previous"] == request["expected"] and e["action"] == action for _, _, e in rows):
            return checkpoint(rows)
        return checkpoint(rows, ["STALE_RECEIPT"])
    if rows[-1][2]["phase"] not in EDGES or EDGES[rows[-1][2]["phase"]][0] != action:
        return checkpoint(rows, ["ILLEGAL_ACTION"])
    if action == Action.REVIEW_LIVE and rows[0][2]["data"]["hypothesis"] != Hypothesis.CURRENT:
        return checkpoint(rows, ["NO_MATCHING_EXECUTION_ADAPTER"])
    proof = checks = None
    if action == Action.REVIEW_LIVE:
        if not gate.observed_sources(rows):
            return checkpoint(rows, ["UNATTESTED_SOURCE"])
        if archived:
            if not compatible_execution(original["contract"], contract()):
                return checkpoint(rows, ["EXECUTION_CONTRACT_CHANGED"])
            proof = execute(db, "replay", dict(experiment=eid), revision)
        if live_reader:
            checks = live_reader(rows[1][2]["data"]["paperStartMs"])
            require(checks["revision"] == revision, "REVISION_MISMATCH")
    state, payload = advance(rows, action, now, checks, proof)
    if state is None:
        return checkpoint(rows, payload)
    return append(db, eid, rows, action, state, payload)


def compatible_execution(frozen, current):
    # Only the coordinator may change between frozen scoring and current review.
    def inputs(c):
        return {
            **c,
            "sources": {
                k: v
                for k, v in c["sources"].items()
                if k != "src/ordivon_capital/applications/research_lab.py"
            },
        }

    return inputs(frozen) == inputs(current)


def live_evidence(revision, start):
    import subprocess

    # No input evidence is accepted from a model or saved in its request.
    proc = subprocess.run(
        [
            "/usr/local/lib/hermes-agent-v0.23.6/venv314/bin/python",
            str(ROOT / "tools/finance_lab_mcp.py"),
        ],
        input=json.dumps(dict(start=start, end=start + FORWARD * DAY)).encode(),
        capture_output=True,
        check=True,
        timeout=65,
        env={
            k: os.environ[k]
            for k in ("PATH", "PYTHONPATH", "ORDIVON_CAPITAL_USDM_PG_DSN")
            if k in os.environ
        },
    )
    response = json.loads(proc.stdout)
    require(response["revision"] == revision, "REVISION_MISMATCH")
    return response


def main():
    operation, request = json.load(sys.stdin)
    revision = (ROOT / "REVISION").read_text().strip()
    dsn = os.environ["ORDIVON_RESEARCH_DSN"]
    with psycopg.connect(dsn, connect_timeout=3) as db:
        require(
            db.info.dbname == "ordivon_research" and db.info.user == "ordivon_research",
            "WRONG_STORE",
        )
        if operation == "goal":
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL lock_timeout='5s'")
        if operation == "goal":
            from ordivon_capital.applications.finance_goal import project

            result = project(db, request, revision)
        elif operation == "initialize":
            db.execute(DDL)
            heads = db.execute("""SELECT experiment,phase FROM (SELECT DISTINCT ON (experiment)
                  experiment,body->>'phase' AS phase FROM public.research_events
                  ORDER BY experiment,seq DESC) q WHERE phase NOT IN ('LIVE_ELIGIBLE','ELIMINATED')""").fetchall()
            for eid, phase in heads:
                op = (
                    "replay"
                    if phase in (Phase.PAPER, Phase.LIVE_REVIEW, Phase.OOS_PASSED)
                    else "status"
                )
                execute(db, op, dict(experiment=eid), revision)
            result = {"initialized": True, "verifiedActive": len(heads)}
        else:
            result = execute(
                db, operation, request, revision, lambda start: live_evidence(revision, start)
            )
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        reason = str(exc)
        print(
            json.dumps(
                {
                    "error": reason
                    if re.fullmatch("[A-Z_]{3,64}", reason)
                    else "INVALID_LAB_EVIDENCE"
                }
            )
        )
    except psycopg.Error:
        print(json.dumps({"error": "PG_UNAVAILABLE_CHECK_STATUS_BEFORE_RETRY"}))
