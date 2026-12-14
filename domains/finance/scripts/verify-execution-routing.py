import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.markets.flow_window import bridge
from ordivon_capital.research.execution_routing import route

cases = []
for name, fn, n in (("route", route, 9), ("bridge", bridge, 6)):
    for flags in product((False, True), repeat=n):
        args = " ".join(str(v).lower() for v in flags)
        value = fn(*flags)
        expected = str(value if name == "bridge" else value.value).lower()
        cases.append(f"(distinct ({name} {args}) {expected})")
model = Path(__file__).resolve().parents[1] / "formal/ExecutionRoutingR1.smt2"
r = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model.read_text() + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if r.stdout.split() != ["unsat"] * 4 + ["sat"] * 3 + ["unsat"]:
    raise ValueError(r.stdout)
print("executionRouting", len(cases), "divergence UNSAT")
