from contextlib import closing
from decimal import Decimal

from ordivon_capital.applications import finance_p0 as p0
from ordivon_capital.applications.usdm_readiness import Market
from ordivon_capital.markets import flow_window
from ordivon_capital.markets import usdm_selection as selection
from ordivon_capital.markets import usdm_tape as tape
from ordivon_capital.research import flow_lifecycle as life
from ordivon_capital.research import flow_program
from ordivon_capital.research.flow_contract import Ranked, Scan
from ordivon_capital.research.opportunity_execution import plan


def terms(eid, c, config, entry):
    return plan(
        experiment=eid,
        symbol=c["symbol"],
        side=c["side"],
        quantity=c["quantity"],
        entry_ms=entry,
        exit_ms=entry + config["holdMs"],
        entry_limit=c["entryLimit"],
        exit_limit=c["exitLimit"],
        planned_risk_usdt=c["riskUSDT"],
        latency_ms=config["latencyMs"],
        depth_fraction=config["depthFraction"],
        max_gap_ms=config["maxGapMs"],
    )


def scan(root, config, now, visited, excluded=(), rotate=True) -> Scan:
    end = now - config["lagMs"]
    result = Scan(
        atMs=now,
        endMs=end,
        screen=None,
        expiresMs=None,
        total=0,
        valid=0,
        eligible=0,
        byType={},
        exclusions={},
        selected={},
        measured=[],
        blocked={},
        ranked=[],
        rotation=None,
        reasons=[],
    )

    def fail(reason):
        return result | dict(reasons=[reason])

    if not (root / "tape.sqlite").exists():
        return fail("NO_TAPE")
    try:
        with closing(tape.reader(root)) as db:
            db.execute("BEGIN")
            m = Market.load(root, db, now * 1000000, p0.owner_running(root))
        s = m.snapshot
        counts = s["counts"]
        result.update(
            screen=s["snapshotDigest"],
            expiresMs=s["expiresMs"],
            total=counts["total"],
            valid=counts["valid"],
            eligible=counts["eligible"],
            byType=counts["eligibleByType"],
            exclusions=counts["exclusions"],
            selected=m.selected,
        )
        if s["state"] != "CURRENT":
            return fail("STALE_SCREEN")
        if not m.running:
            return fail("COLLECTOR_OFFLINE")
        if not m.has_space:
            return fail("DISK_RESERVE")
        products = {r["symbol"]: r for r in s["products"] if r["eligible"]}
        if not products:
            return fail("NO_ELIGIBLE_PRODUCT")
    except (ValueError, OSError) as error:
        return fail(p0.safe_reason(error))

    if rotate and config["rotationMinutes"]:
        sym = life.rotate(products, set(m.selected) | set(excluded), visited)
        if sym and selection.can_reserve(s, m.leases, sym, now):
            result["rotation"] = sym
    blocked = result["blocked"]
    for symbol in m.selected:
        if symbol in excluded:
            blocked[symbol] = ["REVIEW_REMAINDER"]
            continue
        row = products.get(symbol)
        if not row:
            blocked[symbol] = ["EXCLUDED_BY_SCREEN"]
            continue
        try:
            window = flow_window.read(root, symbol, end, config["seconds"], config["maxGapMs"])
            result["measured"].append(symbol)
            c = flow_program.evaluate(row, window, config["program"], row["takerFee"])
            if c["reasons"] or not c["side"]:
                blocked[symbol] = c["reasons"] or ["NEUTRAL"]
                continue
            checked = m.check(row, terms("0" * 64, c, config, now + config["leadMs"]))
            if checked.action != "PAPER_IOC":
                blocked[symbol] = list(checked.reasons)
                continue
            result["ranked"].append(
                Ranked(
                    candidate=c, window=window, takerFee=row["takerFee"], feeSource=row["feeSource"]
                )
            )
        except (ValueError, OSError) as exc:
            blocked[symbol] = [p0.safe_reason(exc)]
    result["ranked"].sort(
        key=lambda item: (-Decimal(item["candidate"]["score"]), item["candidate"]["symbol"])
    )
    return result
