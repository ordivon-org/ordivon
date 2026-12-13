import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.paper_goal import Facts, Phase, limit, resolve

phases = (
    None,
    Phase.PROPOSED,
    Phase.FROZEN,
    Phase.VALIDATED,
    Phase.OOS_PASSED,
    Phase.PAPER,
    Phase.ELIMINATED,
    Phase.LIVE_REVIEW,
    Phase.LIVE_ELIGIBLE,
)
if set(phases) != {None, *Phase}:
    raise ValueError("UNMODELED_PHASE")
model = (Path(__file__).resolve().parents[1] / "formal/FinanceGoalR1.smt2").read_text()
cases = []
for i, p in enumerate(phases):
    for bits in product([False, True], repeat=7):
        *flags, db, network = bits
        allowed = (["RESEARCH_PG"] if db else []) + (["PUBLIC_READ"] if network else [])
        step = limit(resolve(Facts(p, *flags)), allowed)
        args = " ".join(str(x).lower() for x in bits)
        cases.append(
            f"(distinct (limit (qualified {i} {' '.join(args.split()[:5])}) {str(db).lower()} {str(network).lower()}) {step.value})"
        )
query = model + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n"
r = subprocess.run(["z3", "-in", "-smt2"], input=query, text=True, capture_output=True, check=True)
if r.stdout.split() != ["unsat"] * 3 + ["sat"] * 2 + ["unsat"]:
    raise ValueError("GOAL_DIVERGENCE", r.stdout)
print(
    "goal: two reachable witnesses, 3 violations UNSAT, model/runtime divergence UNSAT", len(cases)
)
