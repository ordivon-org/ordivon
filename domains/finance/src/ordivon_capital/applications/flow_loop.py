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
from ordivon_capital.applications import flow_scheduler
from ordivon_capital.applications import (
    flow_store as store,
)
from ordivon_capital.applications import (
    opportunity_ledger as ledger,
)
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.research import execution_routing as routing
from ordivon_capital.research import flow_credibility as cred
from ordivon_capital.research import flow_lifecycle as life
from ordivon_capital.research import stopping_study as study
from ordivon_capital.research.flow_contract import normalize
from ordivon_capital.research.opportunity_resume import decision
from ordivon_capital.research.registration_protocol import identity
from ordivon_capital.research.signal_admission import REQUIRED, permits
from ordivon_capital.trading.usdm_protocol import require


def next_slot(anchor, at, interval):
    ms = interval * 1000
    return anchor + ((at - anchor) // ms + 1) * ms


def backlog(run, labels, residuals) -> life.Backlog:
    return life.Backlog(
        shadow=bool(learning.pending(run, labels)),
        residual=any(r["state"] != "COMPENSATED" for r in residuals),
    )


def progress(run, heads, now, revision, work: life.Backlog, market=None, allowed=()) -> life.Step:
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
        work.recover(pending, spent, due),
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
        learning.mature(db, root, run, labels, ledger._clock(db))
    now = ledger._clock(db)
    residuals = learning.residuals(db, root, run, heads, now, revision, advance=True)
    now = ledger._clock(db)
    work = backlog(run, labels, residuals)
    step = progress(run, heads, now, revision, work)
    if step != life.Step.SAMPLE:
        return step.name
    m = inspect_market(run, residuals, root, now)
    at = ledger._clock(db)
    cfg = run.config
    if m["ranked"] and (at >= m["expiresMs"] or at - now > cfg["maxGapMs"]):
        m.update(ranked=[], reasons=["SCAN_EXPIRED"], rotation=None)
    panel, chosen, spec = learning.propose(run, m, labels, at, families=max(1, len(store.runs(db))))
    step = progress(run, heads, at, revision, work, m | dict(ranked=bool(chosen)))
    boundary = next_slot(run.last["nextMs"] if run.last else now, at, cfg["intervalSec"])
    if panel["trials"]:
        boundary = max(boundary, max(learning.ready_ms(t["plan"]) for t in panel["trials"]))
    r = dict(
        ordinal=run.rounds + 1,
        action="STOP_POLICY"
        if panel.get("study", {}).get("action") == "ENTER"
        else "QUEUE"
        if panel["route"] == "MAKER"
        else step.name,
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
    if panel["trials"] and spec is None:
        try:
            focused = selection.focus(root, panel["signal"], 1, ledger._clock(db))
            if focused["state"] != "REQUESTED":
                run.append(db, "ERROR", "OBSERVATION_" + focused["state"])
        except ValueError as exc:
            run.append(db, "ERROR", p0.safe_reason(exc))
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
        else r["action"]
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


def evidence(heads, trials, policy, plans, queued=None):
    samples = []
    with localcontext(prec=80):
        by_id = {h["opportunity"]: h for h in heads}
        joint = queued[0].config.get("joint") if queued else None
        for oid in plans:
            h = by_id.get(oid)
            if h and h["state"] == "NO_ENTRY" and not joint:
                continue
            if not h or h["state"] not in ("CLOSED", "NO_ENTRY"):
                break
            s = h["spec"]
            e = h["evidence"]
            extra = D(0)
            if h["state"] == "CLOSED":
                ledger.evidence_trip(h["opportunity"], s, e)
                extra = D(e["feesUSDT"]) + sum(
                    max(D(e[key]), 0) for key in ["spreadUSDT", "impactUSDT", "timingUSDT"]
                )
            if joint:
                extra += (
                    D(e["entry"]["decisionMid"])
                    * (D(s["quantity"]) - D(e["entry"]["filled"]))
                    * joint["missPenaltyBps"]
                    / 10000
                )
            net = e["netUSDT"] or "0"
            samples.append(
                cred.Sample(
                    startMs=s["entry_ms"],
                    endMs=s["exit_ms"] + s["latency_ms"] + s["max_gap_ms"],
                    netUSDT=net,
                    stressedNetUSDT=format(D(net) - extra, "f"),
                    riskUSDT=s["planned_risk_usdt"],
                )
            )
        if queued:
            run, labels, rows = queued
            until = min(
                (
                    s["entry_ms"]
                    for oid, s in plans.items()
                    if oid not in by_id or by_id[oid]["state"] not in {"CLOSED", "NO_ENTRY"}
                ),
                default=2**63,
            )
            for n, r in rows.items():
                if r["mode"] != "SELECT":
                    continue
                panel = run.panels[n][1]
                s = next(t["plan"] for t in panel["trials"] if t["holdMs"] == r["holdMs"])
                if r["state"] in ("PENDING", "UNAVAILABLE"):
                    until = min(until, s["entry_ms"])
                    break
                row = next(o for o in labels[n]["outcomes"] if o["holdMs"] == r["holdMs"])
                p = row["passive"]
                extra = (
                    D(r["feesUSDT"])
                    + max(0, D(p["adverseSelectionUSDT"]))
                    + D(row["basisUSDT"])
                    / D(r["requested"])
                    * (D(r["requested"]) - D(r["filled"]))
                    * run.config["joint"]["missPenaltyBps"]
                    / 10000
                )
                samples.append(
                    cred.Sample(
                        startMs=s["entry_ms"],
                        endMs=s["exit_ms"] + s["latency_ms"] + s["max_gap_ms"],
                        netUSDT=r["netUSDT"],
                        stressedNetUSDT=format(D(r["netUSDT"]) - extra, "f"),
                        riskUSDT=s["planned_risk_usdt"],
                    )
                )
            samples = sorted(
                (s for s in samples if s["startMs"] < until), key=lambda x: x["startMs"]
            )
    return cred.assess(samples, max(1, trials), policy)


def link(tool, **args):
    return dict(tool=tool, args=args, effects=["READ"])


def _holdout_link(run, labels):
    times = [
        run.panels[n][1]["trials"][0]["plan"]["entry_ms"] - run.config["leadMs"]
        for n, row in labels.items()
        if "study" in row
    ]
    if len(times) < 2:
        return None
    return link(
        "finance_flow_holdout",
        query=dict(
            experiment=run.eid,
            trainBeforeMs=times[len(times) // 2],
            endExclusiveMs=times[-1] + 1,
            folds=3,
        ),
    )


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
    work = backlog(run, labels, residuals)
    step = progress(run, heads, now, revision, work, allowed=allowed)
    draining = work.shadow or work.residual
    preview = None
    if market is not None and not work.shadow and "adaptive" in run.config:
        preview = learning.propose(
            run,
            market,
            labels,
            now,
            (run.enabled and run.revision == revision)
            or (not exists and set(REQUIRED) <= set(allowed)),
            max(1, len(store.runs(db)) + int(not exists)),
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
        and (run.rounds < run.config["cycles"] or draining)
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

    queue, receipts = routing.ledger(run.panels, labels)
    if run.record:
        oid = run.record["round"]["opportunity"]
        match = next((h for h in heads if h["opportunity"] == oid), None)
        run.record.update(
            labels=labels.get(ordinal),
            queue=receipts.get(ordinal),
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
    spent = run.rounds >= run.config["cycles"]
    if spent and not run.measured:
        reasons.append("NO_MARKET_OBSERVATIONS")
    if last:
        reasons.extend(last["reasons"])
    if (
        last
        and last["opportunity"]
        and not any(h["opportunity"] == last["opportunity"] for h in heads)
    ):
        reasons.append("REGISTRATION_NOT_OBSERVED")
    if goal == "RESUME" and run.rounds >= run.config["cycles"] and not draining:
        reasons.append("CYCLE_LIMIT")
    if last and last["action"] == "SAMPLE":
        reasons.extend(last.get("adaptive", {}).get("reasons", ["NO_READY_CANDIDATE"]))
    unregistered = len(run.plans) - len(heads)
    review = [
        h["opportunity"] for h in heads if h["state"] not in ("CLOSED", "NO_ENTRY", "REGISTERED")
    ]
    complete = not review and not unregistered and all(h["state"] != "REGISTERED" for h in heads)
    report = evidence(heads, len(ids), run.config["credibility"], run.plans)
    ioc_complete = complete
    complete = complete and not queue["unresolved"] and not queue["pending"]
    selected = evidence(
        heads, len(ids), run.config["credibility"], run.screened, (run, labels, receipts)
    )
    if "stopping" in run.config:
        selected = study.actual(labels, len(ids), run.config)
    stopping = study.ledger(run.panels, labels)
    strategy_complete = (
        ioc_complete and stopping["entered"] == stopping["settledEntries"]
        if "stopping" in run.config
        else complete
    )
    complete = complete and strategy_complete
    learning_state = learning.summary(run, labels)
    pending = []
    if any(h["state"] == "REGISTERED" for h in heads):
        pending.append("IOC_SETTLEMENT")
    if learning_state["pending"]:
        pending.append("SHADOW_REPLAY")
    if queue["pending"]:
        pending.append("QUEUE_SETTLEMENT")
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
        holdoutEntry=_holdout_link(run, labels),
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
        queueLedger=queue,
        stoppingLedger=stopping,
        schedule=flow_scheduler.schedule(run, heads, labels, residuals, now, revision),
        researchComplete=life.finished(bool(run.measured), spent, bool(pending), complete),
        strategyCredibility=selected,
        eligibilityBasis="STOP_ENTER_ONLY" if "stopping" in run.config else "SELECT_ONLY_OR_LEGACY",
        strategyCostBasis="INTENDED_SIZE_MISSES_CHARGED_IN_STRESS"
        if "joint" in run.config
        else "LEGACY_IOC",
        residuals=residuals,
        pendingWork=pending,
        eligibility=selected["state"] if strategy_complete else "INCOMPLETE",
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
                draining = learning.pending(run, learning.read(db, run)) or any(
                    row["state"] != "COMPENSATED"
                    for row in learning.residuals(
                        db, root, run, run.heads(db), ledger._clock(db), revision
                    )
                )
                require(
                    run.revision == revision and (run.rounds < config["cycles"] or draining),
                    "FLOW_NOT_RESUMABLE",
                )
            run.append(db, action)
        return query(db, root, dict(goal="RECOVER", experiment=eid), revision)
