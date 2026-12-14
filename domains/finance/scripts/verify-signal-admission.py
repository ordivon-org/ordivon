import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.signal_admission import decide

model = (Path(__file__).resolve().parents[1] / "formal/SignalAdmissionR1.smt2").read_text()
cases = []
for bits in product((False, True), repeat=8):
    args = " ".join(str(b).lower() for b in bits)
    cases.append(f"(distinct (decide {args}) {decide(*bits).value})")
r = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if r.stdout.split() != ["unsat"] * 3 + ["sat"] * 3 + ["unsat"]:
    raise ValueError("ADMISSION_DIVERGENCE", r.stdout)
print("signalAdmission", len(cases), "divergence UNSAT")
