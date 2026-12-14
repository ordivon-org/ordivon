from ordivon_capital.applications import flow_learning, flow_store, opportunity_ledger
from ordivon_capital.research import flow_holdout as holdout
from ordivon_capital.research import stopping_study as study
from ordivon_capital.research.perp_experiment import digest
from ordivon_capital.trading.usdm_protocol import require


def logged(
    db, *, experiment: str, trainBeforeMs: int, endExclusiveMs: int, folds: int = 3
) -> holdout.Readback:
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        as_of = opportunity_ledger._clock(db)
        run = flow_store.load(db, experiment)
        require(run.seq >= 0 and "stopping" in run.config, "UNKNOWN_STOPPING_FLOW")
        labels = flow_learning.read(db, run)
        times = dict(
            db.execute(
                """SELECT (body->'value'->>'ordinal')::int,(body->'value'->>'atMs')::bigint
        FROM public.research_flow_events WHERE experiment=%s AND body->>'kind'='ROUND'
        ORDER BY seq""",
                (experiment,),
            )
        )
    rows = []
    skipped = 0
    for n, (_, p) in run.panels.items():
        if not trainBeforeMs <= times[n] < endExclusiveMs:
            continue
        if "study" not in p:
            skipped += 1
            continue
        d = p["study"]
        label = labels.get(n, {}).get("study")
        plans = [trial["plan"] for trial in p["trials"]]
        options = holdout.choices(study.grid(run.config), label)
        rows.append(
            holdout.Trial(
                ordinal=n,
                decisionMs=times[n],
                throughMs=d["model"]["throughMs"],
                startMs=plans[0]["entry_ms"],
                endMs=plans[-1]["exit_ms"] + plans[-1]["latency_ms"] + plans[-1]["max_gap_ms"],
                availableMs=label["path"]["atMs"] if label else None,
                action=d["action"],
                matched=True,
                choices=options,
            )
        )
    return holdout.Readback(
        experiment=experiment,
        revision=run.revision,
        sourceReceipt=run.receipt,
        designDigest=digest(
            ["finance.flow.holdout.v1", experiment, trainBeforeMs, endExclusiveMs, folds]
        ),
        basis="LOGGED_DECISIONS_ONLY",
        timing="POSTHOC_PARTITION",
        skippedRounds=skipped,
        result=holdout.assess(rows, trainBeforeMs, endExclusiveMs, as_of, folds),
        financialWrites=False,
        submissionAllowed=False,
    )
