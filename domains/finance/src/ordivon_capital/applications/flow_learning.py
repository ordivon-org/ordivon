from collections import Counter
from decimal import Decimal as D
from decimal import localcontext

from psycopg.types.json import Jsonb

from ordivon_capital.applications import (
    finance_p0 as p0,
)
from ordivon_capital.applications import (
    flow_discovery as discovery,
)
from ordivon_capital.applications import (
    opportunity_ledger as ledger,
)
from ordivon_capital.markets import stopping_funding as funding
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import adaptive_paper as ap
from ordivon_capital.research import optimal_stopping as stop
from ordivon_capital.research import passive_queue
from ordivon_capital.research import stopping_study as study
from ordivon_capital.research.opportunity_resume import ready_ms
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.research.registration_protocol import identity
from ordivon_capital.trading.usdm_protocol import require


def _due(p):
    return max(ready_ms(t["plan"]) for t in p["trials"])


def _outcome(root, panel, trial, policy, e):
    spec = trial["plan"]
    row = ap.Outcome(
        bucket=trial["edge"]["bucket"],
        holdMs=trial["holdMs"],
        state=e["state"],
        reasons=e["reasons"],
        evidenceDigest=digest(e),
        sample=None,
        passive=None,
    )
    if e["state"] not in {"CLOSED", "NO_ENTRY"}:
        return row
    if e["state"] == "CLOSED":
        ledger.evidence_trip(identity(spec), spec, e)
    with localcontext(prec=72):
        extra = D(e["feesUSDT"]) + sum(
            max(0, D(e[k])) for k in ("spreadUSDT", "impactUSDT", "timingUSDT")
        )
        net = D(e["netUSDT"] or "0")
        basis = D(e["entry"]["decisionMid"]) * D(spec["quantity"])
        row["basisUSDT"] = format(basis, "f")
        row["takerFillBps"] = format(D(e["entry"]["filled"]) * 10000 / D(spec["quantity"]), "f")
        row["sample"] = dict(
            symbol=spec["symbol"],
            side=spec["side"],
            startMs=spec["entry_ms"],
            endMs=spec["exit_ms"] + spec["latency_ms"] + spec["max_gap_ms"],
            pressureBps=panel["pressureBps"],
            spreadBps=panel["spreadBps"],
            netBps=format(net * 10000 / basis, "f"),
            stressedBps=format((net - extra) * 10000 / basis, "f"),
        )
    if e["state"] == "CLOSED":
        row["passive"] = passive_queue.compare(root, spec, e, policy)
    return row


def read(db, run):
    result = {}
    keys = {}
    for ordinal, key, row in db.execute(
        "SELECT ordinal,receipt,body FROM public.research_flow_labels WHERE experiment=%s ORDER BY ordinal",
        (run.eid,),
    ):
        panel = run.panels.get(ordinal)
        require(
            panel
            and row["experiment"] == run.eid
            and row["ordinal"] == ordinal
            and key == digest(row)
            and panel[0] == row["decisionReceipt"]
            and panel[1]["trials"]
            and row["atMs"] >= _due(panel[1])
            and [t["holdMs"] for t in panel[1]["trials"]] == [o["holdMs"] for o in row["outcomes"]],
            "LABEL_MISMATCH",
        )
        proposal = panel[1].get("study")
        require(("study" in row) == bool(proposal), "STOP_MISSING")
        if proposal:
            label = row["study"]
            path = label["path"]
            specs = panel[1]["trials"]
            require(
                label["decisionDigest"] == proposal["digest"]
                and label["action"] == proposal["action"]
                and label["trained"] == proposal["model"]["trained"]
                and path["atMs"] == row["atMs"]
                and path["symbol"] == panel[1]["signal"]
                and path["startMs"] == specs[0]["plan"]["entry_ms"]
                and path["endMs"] == _due(panel[1]) - funding.LAG_MS
                and path["endMs"] + funding.LAG_MS <= path["atMs"]
                and label["baseline"] == study.grid(run.config).index(run.config["holdMs"])
                and path["riskUSDT"] == specs[0]["plan"]["planned_risk_usdt"]
                and study.reconcile(label, proposal, row["outcomes"])
                and stop.settle(proposal["model"], path) == label["receipt"],
                "STOP_RECEIPT_MISMATCH",
            )
        result[ordinal] = row
        keys[ordinal] = key
    head = digest([])
    for n, (_, panel) in run.panels.items():
        require(panel["historyRoot"] == head, "FLOW_LABEL_REWRITE")
        # A later round commits to the entire prefix. Never backfill a gap
        # behind it even if the stored digest still matches the shorter prefix.
        require(n == run.rounds or not panel["trials"] or n in keys, "FLOW_LABEL_REWRITE")
        if n in keys:
            head = digest([head, keys[n]])
    return result


def pending(run, labels):
    return {n: _due(p) for n, (_, p) in run.panels.items() if p["trials"] and n not in labels}


def mature(db, root, run, labels, cutoff_ms: int) -> None:
    for n, at in pending(run, labels).items():
        if at > cutoff_ms:
            continue
        key, p = run.panels[n]
        plans = [t["plan"] for t in p["trials"]]
        evidence = [p0.replay(plan, root) for plan in plans]
        results = [
            _outcome(root, p, t, run.config["adaptive"]["maker"], e)
            for t, e in zip(p["trials"], evidence, strict=True)
        ]
        if "study" in p:
            require(set(run.allowed) == {"PUBLIC_CAPTURE", "RESEARCH_PG"}, "STOP_EFFECTS")
            proof = funding.settle(
                p["signal"],
                plans[0]["entry_ms"],
                at - funding.LAG_MS,
                ledger._clock(db),
                isolated=root != tape.ROOT,
            )
        body = ap.Labels(
            experiment=run.eid,
            ordinal=n,
            decisionReceipt=key,
            atMs=ledger._clock(db),
            outcomes=results,
        )
        require(body["atMs"] >= cutoff_ms, "RESEARCH_CLOCK_REGRESSION")
        if "study" in p:
            body["study"] = study.label(
                p["study"], plans, evidence, proof, body["atMs"], run.config, root=root
            )
        db.execute(
            "INSERT INTO public.research_flow_labels VALUES (%s,%s,%s,%s)",
            (run.eid, n, digest(body), Jsonb(body)),
        )
        labels[n] = body


def summary(run, labels):
    rows = [o for b in labels.values() for o in b["outcomes"]]
    states = Counter(o["state"] for o in rows)
    left = pending(run, labels)
    return ap.Learning(
        pending=len(left),
        readyMs=min(left.values(), default=None),
        closed=states["CLOSED"],
        outcomes=dict(states),
        modes=dict(Counter(p["mode"] for _, p in run.panels.values())),
        passive=dict(Counter(o["passive"]["state"] for o in rows if o["passive"])),
        labelDigest=digest([digest(b) for b in labels.values()]),
        source="PROSPECTIVE_SHADOW_IOC",
        independentLedger=True,
    )


def propose(run, m, labels, now, effects=True, families=1):
    cfg = run.config
    candidates = m["ranked"]
    proposal = None
    if candidates and not m["reasons"] and "stopping" in cfg:
        history = [row["study"] for row in labels.values() if "study" in row]
        proposal = study.decide(candidates, history, cfg, now, effects, families)
        candidates = [candidates[proposal["allocation"]["index"]]]
    panel, subject, tests = ap.evaluate(
        candidates, cfg, run.rounds + 1, labels.values(), now, not m["reasons"], effects
    )
    if proposal:
        panel["study"] = proposal
        panel["evaluated"] = len(m["ranked"])
        if panel["mode"] == "SELECT" or proposal["action"] == "ENTER":
            panel.update(mode="SKIP", route="ABSTAIN", holdMs=None)
        if panel["mode"] == "SKIP":
            panel["reasons"] = proposal["validation"]["reasons"]
    chosen = spec = None
    for h, report, lost in tests:
        plan = discovery.terms(
            run.eid, subject["candidate"], cfg | dict(holdMs=h), now + cfg["leadMs"]
        )
        panel["trials"].append(
            ap.Trial(holdMs=h, plan=plan, edge=report["taker"], joint=report, unresolved=lost)
        )
        if h == panel["holdMs"]:
            chosen, spec = subject, (plan if panel["route"] == "TAKER" else None)
    return panel, chosen, spec


def residuals(db, root, run, heads, now, revision, advance=False):
    from ordivon_capital.research.opportunity_resume import decision

    statuses = []
    for head in heads:
        if decision(head, now)["nextAction"] != "REVIEW_REMAINDER":
            continue
        from ordivon_capital.applications import flow_exit

        data = flow_exit.execute(
            db, root, dict(experiment=run.eid, opportunity=head["opportunity"])
        )
        limit = run.config.get("adaptive", {}).get("reduceAttempts", 0)

        def next_action(data):
            return ap.reduction(
                run.enabled and limit > 0,
                run.revision == revision,
                "RESEARCH_PG" in run.allowed,
                "PUBLIC_CAPTURE" in run.allowed,
                data["state"],
                data["eventCount"],
                limit,
            )

        failure = None
        action = next_action(data)
        if advance and action != "REVIEW" and data["call"]:
            args = data["call"]["args"]
            require(
                args["action"] == action
                and set(args["allowedEffects"]) <= {"PUBLIC_CAPTURE", "RESEARCH_PG"},
                "INVALID_REDUCTION",
            )
            try:
                data = flow_exit.execute(db, root, args)
            except ValueError as error:
                failure = p0.safe_reason(error)
        statuses.append(
            ap.Residual(
                state=data["state"],
                reasons=data["reasons"] + ([failure] if failure else []),
                opportunity=data["opportunity"],
                symbol=head["spec"]["symbol"],
                remaining=data["remaining"],
                feesUSDT=data["feesUSDT"],
                realizedNetUSDT=data["realizedNetUSDT"],
                receipt=data["receipt"],
                nextAction=next_action(data),
                readyMs=data["readyMs"],
                resume=data["resume"],
            )
        )
    return statuses
