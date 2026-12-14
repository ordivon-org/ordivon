import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.flow_wake import delay_ms, first

model = (Path(__file__).resolve().parents[1] / "formal/FlowWakeR1.smt2").read_text()


def integer(ms):
    return "(- 1)" if ms is None else str(ms)


times = [None, 0, 1, 999, 1000, 1001, 59999, 60000, 60001, 61000, 61001, 120000]
cases = []
for a, b in product(times, repeat=2):
    cases.append(f"(distinct (first {integer(a)} {integer(b)}) {integer(first(a, b))})")
for start, now, due in product(times[1:], times[1:], times):
    if start <= now:
        cases.append(f"(distinct (delay {start} {now} {integer(due)}) {delay_ms(start, now, due)})")
result = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if result.stdout.split() != ["unsat"] * 3 + ["sat", "unsat"]:
    raise ValueError("FLOW_WAKE_DIVERGENCE", result.stdout)
print("FlowWake", len(cases), "divergence UNSAT")
