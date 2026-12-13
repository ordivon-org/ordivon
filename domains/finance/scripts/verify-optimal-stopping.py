import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research import optimal_stopping as s

model = (Path(__file__).resolve().parents[1] / "formal/OptimalStoppingR1.smt2").read_text()
cases = []
for flags in product((False, True), repeat=4):
    args = " ".join(str(x).lower() for x in flags)
    for x, y, k in product((-4, 0, 5), (-5, 0, 5, 6), (0, 1, 5)):
        cases.append(f"(distinct (step {args} {x} {y} {k}) {s.step(*flags, x, y, k).value})")
for flags in product((False, True), repeat=8):
    args = " ".join(str(x).lower() for x in flags)
    cases.append(f"(distinct (admit {args}) {str(s.admit(*flags)).lower()})")
r = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if r.stdout.split() != ["unsat"] * 4 + ["sat"] * 2 + ["unsat"]:
    raise ValueError("STOP_DIVERGENCE", r.stdout)
print("optimalStopping", len(cases), "divergence UNSAT")
