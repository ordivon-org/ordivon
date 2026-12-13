from collections import Counter
from decimal import Decimal as D
from decimal import localcontext
from pathlib import Path

from ordivon_capital.applications import (
    finance_p0 as p0,
)
from ordivon_capital.applications import (
    flow_discovery as discovery,
)
from ordivon_capital.applications import flow_learning as learning
from ordivon_capital.applications import (
    flow_store as store,
)
from ordivon_capital.applications import (
    opportunity_ledger as ledger,
)
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.research import flow_credibility as cred
from ordivon_capital.research import flow_lifecycle as life
from ordivon_capital.research.flow_contract import normalize
from ordivon_capital.research.opportunity_resume import decision
from ordivon_capital.research.registration_protocol import identity
from ordivon_capital.research.signal_admission import REQUIRED, permits
from ordivon_capital.trading.usdm_protocol import require


def next_slot(anchor, at, interval):
    ms = interval * 1000
    return anchor + ((at - anchor) // ms + 1) * ms


def progress(run, heads, now, revision, market=None, allowed=(), draining=False):
    actions = {h["opportunity"]: decision(h, now)["nextAction"] for h in heads}
    pending = any(
        a not in {"COMPLETE", "EXCLUDE_INTERVAL", "REVIEW_REMAINDER", "REVIEW_RULES"}
        for a in actions.values()
    )
    spent = run.rounds >= run.config["cycles"]
    due = not run.last or run.last["nextMs"] <= now
    effects = run.allowed if run.seq >= 0 and run.enabled else allowed
    return life.advance(
        run.seq >= 0,
        run.enabled,
        run.revision == revision,
        pending or (spent and draining),
        spent,
        due,
        market is None or not market["reasons"],
        bool(market and market["ranked"]),
        "RESEARCH_PG" in effects,
        "PUBLIC_CAPTURE" in effects,
    )


def inspect_market(run, residuals, root, now):
    excluded = {r["symbol"] for r in residuals if r["state"] != "COMPENSATED"}
    return discovery.scan(root, run.config, now, run.visited, excluded, run.rotationUntil <= now)


def cycle(db, root, run, revision):
    heads = run.heads(db)
    labels = learning.read(db, run)
    if run.enabled and run.revision == revision:
        learning.mature(db, root, run, labels)
    now = ledger._clock(db)
    residuals = learning.residuals(db, root, run, heads, now, revision, advance=True)
    now = ledger._clock(db)
    draining = bool(
        learning.pending(run, labels) or any(r["state"] != "COMPENSATED" for r in residuals)
    )
    step = progress(run, heads, now, revision, draining=draining)
    if step != life.Step.SAMPLE:
        return step.name
    m = inspect_market(run, residuals, root, now)
    at = ledger._clock(db)
    cfg = run.config
    if m["ranked"] and (at >= m["expiresMs"] or at - now > cfg["maxGapMs"]):
        m.update(ranked=[], reasons=["SCAN_EXPIRED"], rotation=None)
    panel, chosen, spec = learning.propose(run, m, labels, at)
    step = progress(run, heads, at, revision, m | dict(ranked=bool(chosen)))
    boundary = next_slot(run.last["nextMs"] if run.last else now, at, cfg["intervalSec"])
    if panel["trials"]:
        boundary = max(boundary, max(learning.ready_ms(t["plan"]) for t in panel["trials"]))
    r = dict(
        ordinal=run.rounds + 1,
        action=step.name,
        atMs=at,
        nextMs=boundary,
        adaptive=panel,
        coverage=m["coverage"],
        capture=m["capture"],
        measured=m["measured"],
        screen=m["screen"],
        total=m["total"],
        eligible=m["eligible"],
        selected=m["selected"],
        blocked=m["blocked"],
        ranked=[x["candidate"]["symbol"] for x in m["ranked"]],
        selection=chosen,
        plan=spec,
        opportunity=identity(spec) if spec else None,
        rotation=m["rotation"],
        reasons=m["reasons"],
    )
    run.append(db, "ROUND", r)
    if spec:
        try:
            p0.register(db, root, flow_receipt=run.receipt, **spec)
        except ValueError as error:
            run.append(db, "ERROR", p0.safe_reason(error))
    if m["rotation"]:
        try:
            result = selection.focus(root, m["rotation"], cfg["rotationMinutes"], ledger._clock(db))
            if result["state"] != "REQUESTED":
                run.append(db, "ERROR", "ROTATION_" + result["state"])
        except ValueError as error:
            run.append(db, "ERROR", p0.safe_reason(error))
    return (
        "REGISTRATION_FAILED"
        if spec and run.errors and not ledger._heads(db, oid=r["opportunity"])
        else step.name
    )


def tick(db, root, eid, revision):
    with store.fence(db, eid):
        return cycle(db, root, store.load(db, eid), revision)


def scheduled(db, root):
    for eid, state in store.runs(db).items():
        if state == "PAUSE":
            continue
        try:
            rev = (Path(__file__).resolve().parents[3] / "REVISION").read_text().strip()
            result = tick(db, root, eid, rev)
            yield (
                dict(flow=eid, error=result)
                if result == "REGISTRATION_FAILED"
                else dict(flow=eid, step=result)
            )
        except Exception as err:
            yield dict(flow=eid, error=p0.safe_reason(err))


def evidence(heads, trials, policy, plans):
    samples = []
    with localcontext(prec=80):
        by_id = {h["opportunity"]: h for h in heads}
        for oid in plans:
            h = by_id.get(oid)
            if h and h["state"] == "NO_ENTRY":
                continue
            if not h or h["state"] != "CLOSED":
                break
            s = h["spec"]
            e = h["evidence"]
            ledger.evidence_trip(h["opportunity"], s, e)
            extra = D(e["feesUSDT"]) + sum(
                max(D(e[key]), 0) for key in ["spreadUSDT", "impactUSDT", "timingUSDT"]
            )
            samples.append(
                cred.Sample(
                    startMs=s["entry_ms"],
                    endMs=s["exit_ms"] + s["latency_ms"] + s["max_gap_ms"],
                    netUSDT=e["netUSDT"],
                    stressedNetUSDT=format(D(e["netUSDT"]) - extra, "f"),
                    riskUSDT=s["planned_risk_usdt"],
                )
            )
    return cred.assess(samples, max(1, trials), policy)


def link(tool, **args):
    return dict(tool=tool, args=args, effects=["READ"])


def query(db, root, q, revision):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return project(db, root, q, revision)


def project(db, root, q, revision):
    goal = q.get("goal", "DISCOVER")
    allowed = q.get("allowedEffects", [])
    permits(allowed)
    require(goal in {"DISCOVER", "RECOVER", "PAUSE", "RESUME"}, "INVALID_FLOW_GOAL")
    config = normalize(q.get("config", {}))
    eid = q.get("experiment") or store.key(revision, config)
    ordinal = q.get("ordinal")
    require(
        ordinal is None or (goal == "RECOVER" and type(ordinal) is int and ordinal > 0),
        "INVALID_ROUND",
    )
    run = store.load(db, eid, revision, config, ordinal)
    require(ordinal is None or run.record, "UNKNOWN_ROUND")
    exists = run.seq >= 0
    require(exists or goal == "DISCOVER", "UNKNOWN_FLOW")
    require("config" not in q or config == run.config, "FLOW_CONFIG_MISMATCH")
    heads = run.heads(db)
    now = ledger._clock(db)
    residuals = learning.residuals(db, root, run, heads, now, revision)
    market = inspect_market(run, residuals, root, now) if goal == "DISCOVER" else None
    labels = learning.read(db, run)
    draining = bool(
        learning.pending(run, labels) or any(r["state"] != "COMPENSATED" for r in residuals)
    )
    step = progress(run, heads, now, revision, allowed=allowed, draining=draining)
    preview = None
    if market is not None and "adaptive" in run.config:
        preview = learning.propose(
            run, market, labels, now, run.enabled or set(REQUIRED) <= set(allowed)
        )[0]
    action = None
    if not exists:
        action = "START"
    elif goal == "PAUSE" and run.enabled:
        action = "PAUSE"
    elif (
        goal == "RESUME"
        and not run.enabled
        and run.revision == revision
        and run.rounds < run.config["cycles"]
    ):
        action = "RESUME"
    effects = ["RESEARCH_PG"] if action == "PAUSE" else list(REQUIRED) if action else []
    missing = [e for e in effects if e not in allowed]
    call = None
    if action and not missing:
        args = dict(
            experiment=eid,
            expected=run.receipt,
            action=action,
            config=run.config,
            allowedEffects=effects,
        )
        call = dict(tool="finance_flow_apply", args=args, effects=effects)

    def history_link(i):
        return (
            link("finance_flow", query=dict(goal="RECOVER", experiment=eid, ordinal=i))
            if i
            else None
        )

    if run.record:
        oid = run.record["round"]["opportunity"]
        match = next((h for h in heads if h["opportunity"] == oid), None)
        run.record.update(
            labels=labels.get(ordinal),
            previous=history_link(ordinal - 1),
            registered=link("finance_opportunity_status", opportunity=oid) if match else None,
            latestReceipt=match["receipt"] if match else None,
        )
    ids = store.runs(db)
    links = []
    if heads:
        links = [
            link("finance_next", query=dict(goal="RECOVER", experiment=eid)),
            link("finance_opportunity_distribution", experiment=eid, window="executionPaper"),
        ]
    last = run.last
    reasons = []
    if missing:
        reasons.append("EFFECT_OUTSIDE_GOAL")
    reasons.extend(run.errors)
    if run.revision != revision:
        reasons.append("VERSION_CHANGED")
    if last:
        reasons.extend(last["reasons"])
    if (
        last
        and last["opportunity"]
        and not any(h["opportunity"] == last["opportunity"] for h in heads)
    ):
        reasons.append("REGISTRATION_NOT_OBSERVED")
    if goal == "RESUME" and run.rounds >= run.config["cycles"]:
        reasons.append("CYCLE_LIMIT")
    if last and last["action"] == "SAMPLE":
        reasons.extend(last.get("adaptive", {}).get("reasons", ["NO_READY_CANDIDATE"]))
    unregistered = len(run.plans) - len(heads)
    review = [
        h["opportunity"] for h in heads if h["state"] not in ("CLOSED", "NO_ENTRY", "REGISTERED")
    ]
    complete = not review and not unregistered and all(h["state"] != "REGISTERED" for h in heads)
    report = evidence(heads, len(ids), run.config["credibility"], run.plans)
    selected = evidence(heads, len(ids), run.config["credibility"], run.screened)
    learning_state = learning.summary(run, labels)
    pending = []
    if any(h["state"] == "REGISTERED" for h in heads):
        pending.append("IOC_SETTLEMENT")
    if learning_state["pending"]:
        pending.append("SHADOW_REPLAY")
    if any(row["state"] != "COMPENSATED" for row in residuals):
        pending.append("RESIDUAL")
    work_due = (
        run.rounds < run.config["cycles"]
        or learning_state["pending"]
        or any(r["nextAction"] != "REVIEW" or r["state"] == "WAIT" for r in residuals)
    )
    return dict(
        experiment=eid,
        revision=run.revision,
        receipt=run.receipt,
        sequence=run.seq,
        config=run.config,
        exists=exists,
        enabled=run.enabled,
        cycles=run.rounds,
        nextMs=last["nextMs"]
        if last and run.enabled and run.rounds < run.config["cycles"]
        else None,
        step=step.name,
        state="OFFERED" if call else "DENIED" if missing else step.name,
        call=call,
        missingEffects=missing,
        reasons=reasons,
        readbacks=links,
        resume=link(
            "finance_flow",
            query=dict(
                goal="RECOVER" if exists else "DISCOVER",
                experiment=eid,
                **({} if exists else dict(config=run.config)),
            ),
        ),
        historyEntry=history_link(run.rounds),
        history=run.record,
        registered=list(ids),
        last=last,
        market=market,
        preview=preview,
        learning=learning_state,
        outcomes=dict(Counter(h["state"] for h in heads)),
        unregistered=unregistered,
        review=review,
        evidenceComplete=complete,
        strategyCredibility=selected,
        residuals=residuals,
        pendingWork=pending,
        eligibility=selected["state"] if complete else "INCOMPLETE",
        measuredSymbols=sorted(run.measured),
        rotationAttempts=sorted(run.attempts),
        serviceEffects=list(run.allowed)
        if run.enabled and run.revision == revision and work_due
        else [],
        credibility=report,
        executionLedger=ledger.execution_ledger(heads) if heads else None,
        financialWrites=False,
        submissionAllowed=False,
    )


def apply(db, root, p, revision):
    require(
        set(p) == {"experiment", "expected", "action", "config", "allowedEffects"},
        "UNKNOWN_FLOW_INPUT",
    )
    eid = p["experiment"]
    action = p["action"]
    config = normalize(p["config"])
    require(
        action in {"START", "RESUME", "PAUSE"}
        and p["allowedEffects"] == (["RESEARCH_PG"] if action == "PAUSE" else list(REQUIRED)),
        "EFFECT_OUTSIDE_GOAL",
    )
    with store.fence(db, eid):
        run = store.load(db, eid, revision, config)
        require(
            (p["config"] if action == "PAUSE" else config) == run.config, "FLOW_CONFIG_MISMATCH"
        )
        if action == "START":
            require(p["expected"] == eid and eid == store.key(revision, config), "STALE_FLOW")
            if run.seq < 0:
                require(not ledger._heads(db, eid=eid), "FLOW_FOREIGN_ORDER")
                run.append(db, "START")
                cycle(db, root, run, revision)
        else:
            require(run.seq >= 0 and run.receipt == p["expected"], "STALE_FLOW")
            require(run.enabled == (action == "PAUSE"), "FLOW_CONTROL_CONFLICT")
            if action == "RESUME":
                require(
                    run.revision == revision and run.rounds < config["cycles"], "FLOW_NOT_RESUMABLE"
                )
            run.append(db, action)
        return query(db, root, dict(goal="RECOVER", experiment=eid), revision)
