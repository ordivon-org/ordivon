import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.flow_lifecycle import advance

model = (Path(__file__).resolve().parents[1] / "formal/FlowLifecycleR1.smt2").read_text()
cases = []
for flags in product((False, True), repeat=10):
    args = " ".join(str(f).lower() for f in flags)
    cases.append(f"(distinct (advance {args}) {advance(*flags).value})")
output = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n",
    capture_output=True,
    text=True,
    check=True,
)
if output.stdout.split() != ["unsat"] * 3 + ["sat"] * 2 + ["unsat"]:
    raise ValueError("FLOW_DIVERGENCE", output.stdout)
print("FlowLifecycle", len(cases), "divergence UNSAT")
