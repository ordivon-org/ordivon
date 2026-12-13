import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.paper_hourly_policy import HOUR_MS
from ordivon_capital.research.strategy_program import targets

model = (Path(__file__).resolve().parents[1] / "formal/StrategyProgramR1.smt2").read_text()
cases = []


def predicate(previous, current):
    # First change is strictly upward. Equal closes on the next bar.
    if current:
        return [dict(op="BELOW" if previous else "ABOVE", hours=1), dict(op="NOT")]
    return [dict(op="ABOVE" if previous else "BELOW", hours=1)]


rows = [[i * HOUR_MS, "10", v, None] for i, v in enumerate(["10", "11", "11"])]
for previous in (-1, 0, 1):
    for tick, long, short, hold in product((False, True), repeat=4):
        rule = dict(
            version=1,
            rebalanceHours=1 if tick else 2,
            conflict="FLAT",
            neutral="HOLD" if hold else "FLAT",
            long=predicate(previous == 1, long),
            short=predicate(previous == -1, short),
        )
        _, entry, result = targets(rule, rows)
        if entry != previous:
            raise ValueError("UNREACHABLE_PREVIOUS_STATE")
        args = " ".join(str(x).lower() for x in (tick, long, short, hold))

        def smt(x):
            return "(- 1)" if x == -1 else str(x)

        cases.append(f"(distinct (step 2 1 {smt(previous)} {args}) {smt(result)})")
r = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if r.stdout.split() != ["sat"] + ["unsat"] * 4 + ["sat"] * 3 + ["unsat"]:
    raise ValueError("STRATEGY_DIVERGENCE", r.stdout)
print("strategyProgram", len(cases), "divergence UNSAT")
