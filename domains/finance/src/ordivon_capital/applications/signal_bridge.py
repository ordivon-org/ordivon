from contextlib import closing

from ordivon_capital.applications import finance_p0 as p0
from ordivon_capital.applications import opportunity_ledger as ledger
from ordivon_capital.applications import research_lab as lab
from ordivon_capital.applications.finance_goal import project
from ordivon_capital.applications.usdm_readiness import Market
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import signal_execution, strategy_oracle
from ordivon_capital.research.perp_experiment import HOUR_MS, Phase, digest
from ordivon_capital.research.registration_protocol import identity
from ordivon_capital.research.signal_admission import REQUIRED, SignalProof, decide, permits
from ordivon_capital.trading.usdm_protocol import require


def market_reasons(root, plan):
    if not (root / "tape.sqlite").is_file():
        return ["TAPE_UNINITIALIZED"]
    ns = p0.time.time_ns()
    with closing(tape.reader(root)) as db:
        db.execute("BEGIN")
        view = Market.load(root, db, ns, p0.owner_running(root))
        row = next((r for r in view.snapshot["products"] if r["symbol"] == plan["symbol"]), None)
        if not row:
            return ["EXCLUDED_BY_SCREEN"]
        checked = view.check(row, plan)
        return [] if checked.action == "PAPER_IOC" else list(checked.reasons or (checked.action,))


def read_links(heads):
    return [
        dict(
            tool="finance_opportunity_status",
            args=dict(opportunity=h["opportunity"]),
            effects=["READ"],
        )
        for h in heads
        if h.get("signalProof")
    ]


def resolve(db, root, query, revision):
    eid = query["experiment"]
    allowed = query.get("allowedEffects", [])
    permits(allowed)
    config = query.get("config")
    heads = ledger._heads(db, eid=eid)
    result = dict(
        experiment=eid,
        receipt=None,
        source=None,
        state="BLOCKED",
        reasons=[],
        readbacks=read_links(heads),
        targets={},
        observedMs=lab.now_ms(),
        signalCloseMs=None,
        entryFromMs=None,
        exitBeforeMs=None,
        plan=None,
        opportunity=None,
        binding=None,
        call=None,
        missingEffects=[],
        financialWrites=False,
        automaticRetryAdmissible=False,
        submissionAllowed=False,
    )
    if result["readbacks"]:
        result["readbacks"].append(
            dict(
                tool="finance_next",
                args=dict(query=dict(goal="RECOVER", experiment=eid)),
                effects=["READ"],
            )
        )
        result["readbacks"].append(
            dict(
                tool="finance_opportunity_distribution",
                args=dict(experiment=eid, window="executionPaper"),
                effects=["READ"],
            )
        )

    def stop(reason):
        return result | dict(reasons=[reason])

    goal = project(db, dict(target="PAPER_LEDGER", experiment=eid), revision)
    result.update(receipt=goal["receipt"], source=goal["dataSource"], resume=goal["resume"])
    if goal["phase"] != Phase.PAPER:
        return stop("PAPER_REQUIRED")
    if not goal["paperDays"]:
        return stop("FORWARD_DAY_REQUIRED")
    if not goal["ledgerDigest"]:
        return stop("SYNC_OPPORTUNITIES_REQUIRED")
    rows = lab.read_rows(db, eid)
    data = lab.payloads(rows)
    spec = data[0]
    panel = lab.forward_panel(data)
    model = data[2]["model"]
    targets = signal_execution.signals(spec, panel, model)
    require(
        targets == strategy_oracle.latest_signals(spec, panel, model), "INDEPENDENT_SIGNAL_MISMATCH"
    )
    independent = goal["independent"]
    require(
        independent and independent["matched"] and "forwardPaper" in independent["windows"],
        "ORACLE_REQUIRED",
    )
    end = panel[next(iter(panel))][-1][0] + HOUR_MS
    start, stop_ms = signal_execution.window(end - 1)
    result.update(targets=targets, signalCloseMs=end - 1, entryFromMs=start, exitBeforeMs=stop_ms)
    if config is None:
        if lab.now_ms() >= result["exitBeforeMs"]:
            return stop("SIGNAL_WINDOW_EXPIRED")
        if not any(targets.values()):
            return stop("FLAT_SIGNAL")
        return result | dict(state="CONFIG_REQUIRED")
    decision = signal_execution.derive(
        spec, eid, goal["receipt"], panel, model, config, lab.now_ms()
    )
    binding = decision["binding"]
    result["binding"] = binding
    existing = next(
        (h for h in heads if (h.get("signalProof") or {}).get("binding") == binding), None
    )

    def disposition(known, same, ready, depth):
        return decide(
            known,
            same,
            goal["phase"] == Phase.PAPER,
            independent["matched"],
            ready,
            depth,
            "RESEARCH_PG" in allowed,
            "PUBLIC_CAPTURE" in allowed,
        )

    if existing:
        return result | dict(
            state=disposition(True, True, False, False).name,
            plan=existing["spec"],
            opportunity=existing["opportunity"],
        )
    plan = decision["plan"]
    if not plan:
        return stop(decision["reason"])
    oid = identity(plan)
    result.update(plan=plan, opportunity=oid)
    if any(h["opportunity"] == oid for h in heads):
        return stop("REGISTRATION_CONFLICT") | dict(
            state=disposition(True, False, True, False).name
        )
    reasons = market_reasons(root, plan)
    if lab.now_ms() >= plan["entry_ms"]:
        return stop("PAST_DECISION")
    action = disposition(False, False, decision["state"] == "READY", not reasons)
    result.update(
        state=action.name, reasons=reasons, missingEffects=sorted(set(REQUIRED) - set(allowed))
    )
    if action.name == "REGISTER":
        args = dict(
            experiment=eid,
            config=config,
            expected=goal["receipt"],
            binding=binding,
            allowedEffects=allowed,
        )
        result["call"] = dict(tool="finance_signal_register", args=args, effects=list(REQUIRED))
        result["proof"] = SignalProof(
            binding=binding,
            configDigest=digest(config),
            experimentReceipt=goal["receipt"],
            planDigest=digest(plan),
            signalCloseMs=end - 1,
            target=decision["signal"],
            forwardLedgerDigest=goal["ledgerDigest"],
            source=goal["dataSource"],
            oracleDigest=independent["digest"],
        )
    return result


def preview(db, root, query, revision):
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        return resolve(db, root, query, revision)


def commit(db, root, params, revision):
    require(
        set(params) == {"experiment", "config", "allowedEffects", "expected", "binding"},
        "CALL_BINDING_CHANGED",
    )
    require(permits(params["allowedEffects"]), "EFFECT_OUTSIDE_GOAL")
    query = {k: params[k] for k in ("experiment", "config", "allowedEffects")}
    for head in ledger._heads(db, eid=query["experiment"]):
        proof = head.get("signalProof")
        if proof and proof["binding"] == params["binding"]:
            require(
                proof["experimentReceipt"] == params["expected"]
                and proof["configDigest"] == digest(query["config"]),
                "BINDING_CHANGED",
            )
            return head
    result = preview(db, root, query, revision)
    require(params["expected"] == result["receipt"], "STALE_RECEIPT")
    require(params["binding"] == result["binding"], "BINDING_CHANGED")
    if result["state"] == "RECOVER":
        return ledger.inspect_registration(db, result["opportunity"])
    require(result["state"] == "REGISTER", next(iter(result["reasons"]), "REGISTER_BLOCKED"))
    require(result["call"]["args"] == params, "CALL_BINDING_CHANGED")
    return p0.register(db, root, signal_proof=result["proof"], **result["plan"])
