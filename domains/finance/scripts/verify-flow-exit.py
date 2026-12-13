import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.flow_exit import accepts, close, route

model = (Path(__file__).resolve().parents[1] / "formal/FlowExitR1.smt2").read_text()
cases = []


def check(name, fun, *inputs):
    for args in product(*inputs):
        out = fun(*args)
        s = " ".join(
            str(x).lower() if type(x) is bool else str(x) if x >= 0 else f"(- {-x})" for x in args
        )
        value = (
            str(out).lower()
            if type(out) is bool
            else str(("COMPENSATED", "BLOCKED", "READY", "WAIT", "DUE").index(out))
        )
        cases.append(f"(distinct ({name} {s}) {value})")


bits = (False, True)
check("route", route, *[bits] * 4)
check("accepts", accepts, range(5), *[bits] * 4)
check("close", close, *[bits] * 3, range(4), range(4), range(-1, 5))
check_result = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if check_result.stdout.split() != ["unsat"] * 3 + ["sat", "unsat"]:
    raise ValueError("FLOW_EXIT_DIVERGENCE", check_result.stdout)
print("flowExit", len(cases), "divergence UNSAT")
