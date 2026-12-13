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
    return panel


def contract():
    configs = {}
    for s in UNIVERSE:
        cfg = RunConfig.load(ROOT / "config/equity_perp_paper" / (s + ".json"))
        require(cfg.symbol == s and cfg.signed, "CONFIG_BINDING")
        configs[s] = vars(cfg)
    paths = (
        "uv.lock",
        "src/ordivon_capital/research/perp_experiment.py",
        "src/ordivon_capital/research/paper_hourly_policy.py",
        "src/ordivon_capital/research/experiment_protocol.py",
        "src/ordivon_capital/markets/equity_perp_paper_feed.py",
        "src/ordivon_capital/applications/research_lab.py",
    )
    return dict(
        configs=configs,
        sources={p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in paths},
        slippage=str(SLIP),
        python=sys.version.split()[0],
        universe=UNIVERSE,
    )


def proposal(hypothesis, now, revision):
    spec = contract()
    return dict(
        hypothesis=Hypothesis(hypothesis).value,
        cut=now // DAY * DAY,
        revision=revision,
        contract=spec,
        contractDigest=digest(spec),
    )


def freeze_plan(spec, panel, accepted):
    end = spec["cut"]
    train = end - (HISTORY - TRAIN) * DAY

    def span(start, stop):
        return dict(start=stamp(start)[:10], end=stamp(stop - 1)[:10])

    hold = (accepted // DAY + 1) * DAY
    return freeze_experiment_plan(
        dict(
            schemaVersion=1,
            kind="ordivon.capital.research.plan",
            hypothesisId=spec["hypothesis"],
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
                    sourceId="BINANCE_UM_1H_AND_FUNDING",
                    snapshotDigest="sha256:" + digest(panel),
                    observedThrough=stamp(end - 1),
                    availableAt=stamp(accepted),
                )
            ],
        )
    )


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
    if len(data) > 1:
        result.update(
            snapshotDigest=data[1]["snapshotDigest"],
            planDigest=data[1]["plan"]["planDigest"],
            paperStartMs=data[1]["paperStartMs"],
        )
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


def reproduce(rows):
    data = payloads(rows)
    require(len(data) >= 4, "TEST_REQUIRED")
    spec, snap = data[:2]
    require(digest(contract()) == spec["contractDigest"], "CONTRACT_CHANGED")
    require(snap["snapshotDigest"] == digest(snap["panel"]), "SNAPSHOT_CHANGED")
    validate_panel(snap["panel"], spec["cut"] - HISTORY * DAY, HISTORY)
    config = spec["contract"]["configs"]
    family = spec["hypothesis"]
    model = data[2]["model"]
    v, t = replay(snap["panel"], config, family, model)
    require(
        v == data[2]["metrics"] and t == data[3]["metrics"] and verdict(v, t) == data[3]["reasons"],
        "HISTORY_MISMATCH",
    )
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
    return dict(
        experiment=rows[0][2]["experiment"],
        receipt=rows[-1][1],
        matched=True,
        historicalDigest=digest(t),
        independentReproduction=False,
        financialWrites=False,
    )


def advance(rows, action, now, live_checks=None):
    _, _, event = rows[-1]
    phase = Phase(event["phase"])
    require(phase in EDGES and action == EDGES[phase][0], "ILLEGAL_ACTION")
    data = payloads(rows)
    spec = data[0]
    require(spec["contractDigest"] == digest(contract()), "CONTRACT_CHANGED")
    config = spec["contract"]["configs"]
    family = spec["hypothesis"]
    if action == Action.FREEZE:
        require(now // DAY * DAY == spec["cut"], "EXPIRED_CUT_PROPOSE_TODAY")
        history = capture(spec["cut"] - HISTORY * DAY, HISTORY)
        at = now_ms()
        require(at // DAY == now // DAY, "EXPIRED_CUT_PROPOSE_TODAY")
        plan = freeze_plan(spec, history, at)
        return Phase.FROZEN, dict(
            panel=history,
            snapshotDigest=digest(history),
            plan=plan,
            paperStartMs=(at // DAY + 1) * DAY,
        )
    snap = data[1]
    history = snap["panel"]
    if action == Action.VALIDATE:
        train = {k: v[: TRAIN * 24] for k, v in history.items()}
        model = fit(family, train)
        return Phase.VALIDATED, dict(
            model=model, metrics=evaluate(history, config, family, model, TRAIN, VALID)
        )
    model = data[2]["model"]
    if action == Action.TEST:
        metrics = evaluate(history, config, family, model, VALID, HISTORY)
        reasons = verdict(data[2]["metrics"], metrics)
        return (Phase.ELIMINATED if reasons else Phase.OOS_PASSED), dict(
            metrics=metrics, reasons=reasons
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
        new = capture(spec["cut"] + seen * DAY, elapsed + offset - seen)
        panel = forward_panel([*data, dict(forward=new)])
        validate_panel(panel, spec["cut"] - HISTORY * DAY, HISTORY + offset + elapsed)
        metrics = evaluate(
            panel, config, family, model, HISTORY + offset, HISTORY + offset + elapsed
        )
        reasons = verdict(data[3]["metrics"], metrics) if elapsed == FORWARD else []
        state = (
            Phase.PAPER if elapsed < FORWARD else Phase.ELIMINATED if reasons else Phase.LIVE_REVIEW
        )
        return state, dict(metrics=metrics, forward=new, reasons=reasons)
    proof = reproduce(rows)
    if family != Hypothesis.CURRENT:
        return None, ["NO_MATCHING_EXECUTION_ADAPTER"]
    if not live_checks or live_checks["blockers"]:
        return None, live_checks["blockers"] if live_checks else ["LIVE_EVIDENCE_MISSING"]
    return Phase.LIVE_ELIGIBLE, dict(proof=proof, review=live_checks)


def append(db, eid, rows, action, state, payload):
    body = dict(
        experiment=eid,
        phase=state,
        action=action,
        previous=rows[-1][1] if rows else None,
        recordedMs=now_ms(),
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
        spec = proposal(request["hypothesis"], now, revision)
        eid = digest(spec)
    else:
        eid = request["experiment"]
    if operation in ("propose", "advance"):
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (eid,))
    rows = read_rows(db, eid)
    if operation == "propose":
        return checkpoint(rows) if rows else append(db, eid, rows, "PROPOSE", Phase.PROPOSED, spec)
    require(rows, "UNKNOWN_EXPERIMENT")
    if operation == "status":
        return checkpoint(
            rows,
            ["CONTRACT_CHANGED"]
            if digest(contract()) != rows[0][2]["data"]["contractDigest"]
            else [],
        )
    if operation == "replay":
        return reproduce(rows)
    require(operation == "advance", "UNKNOWN_OPERATION")
    action = Action(request["action"])
    if request["expected"] != rows[-1][1]:
        # Lost acknowledgement can be recovered without repeating the effect.
        if any(e["previous"] == request["expected"] and e["action"] == action for _, _, e in rows):
            return checkpoint(rows)
        return checkpoint(rows, ["STALE_RECEIPT"])
    if rows[-1][2]["phase"] not in EDGES or EDGES[rows[-1][2]["phase"]][0] != action:
        return checkpoint(rows, ["ILLEGAL_ACTION"])
    checks = live_reader() if action == Action.REVIEW_LIVE and live_reader else None
    state, payload = advance(rows, action, now, checks)
    if state is None:
        return checkpoint(rows, payload)
    return append(db, eid, rows, action, state, payload)


def live_evidence(revision):
    import subprocess

    # No input evidence is accepted from a model or saved in its request.
    proc = subprocess.run(
        [
            "/usr/local/lib/hermes-agent-v0.23.6/venv314/bin/python",
            str(ROOT / "tools/finance_lab_mcp.py"),
        ],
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
        db.execute("SET LOCAL lock_timeout='5s'")
        if operation == "initialize":
            db.execute(DDL)
            result = {"initialized": True}
        else:
            result = execute(db, operation, request, revision, lambda: live_evidence(revision))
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
