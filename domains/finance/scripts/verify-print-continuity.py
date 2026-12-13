import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.markets.print_continuity import _certified

model = (Path(__file__).resolve().parents[1] / "formal/PrintContinuityR1.smt2").read_text()
cases = []
for a, delta, n, edges, chain, late, delayed in product(
    (0, 9007199254740993), range(4), range(4), (True, False), (True, False), range(2), range(2)
):
    if n > delta:
        continue
    args = a, a + delta, n, edges, chain, late, delayed
    terms = " ".join(str(x).lower() for x in args)
    cases.append(f"(distinct (cert {terms}) {str(_certified(*args)).lower()})")
output = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n",
    capture_output=True,
    text=True,
    check=True,
)
if output.stdout.split() != ["sat", "unsat", "sat", "sat", "unsat", "unsat", "unsat"]:
    raise ValueError("PRINT_CONTINUITY_DIVERGENCE", output.stdout)
print("PrintContinuity", len(cases), "divergence UNSAT")
