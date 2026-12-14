import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.adaptive_paper import choice, reduction

model = (Path(__file__).resolve().parents[1] / "formal/AdaptivePaperR1.smt2").read_text()
cases = []
for flags in product((False, True), repeat=8):
    args = " ".join(str(f).lower() for f in flags)
    cases.append(f"(distinct (decide {args}) {choice(*flags).value})")
for flags in product((False, True), repeat=4):
    args = " ".join(str(f).lower() for f in flags)
    for state, name in enumerate(("COMPENSATED", "BLOCKED", "READY", "WAIT", "DUE")):
        for n, k in product(range(7), range(4)):
            act = ("REVIEW", "PLAN", "SETTLE").index(reduction(*flags, name, n, k))
            cases.append(f"(distinct (reducePlan {args} {state} {n} {k}) {act})")
output = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n",
    capture_output=True,
    text=True,
    check=True,
)
if output.stdout.split() != ["unsat"] * 3 + ["sat"] * 2 + ["unsat"] * 4:
    raise ValueError("ADAPTIVE_DIVERGENCE", output.stdout)
print("adaptivePaper", len(cases), "divergence UNSAT")
