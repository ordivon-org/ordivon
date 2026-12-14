import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research import joint_execution as joint


def query():
    cases = []
    for values in product((False, True), repeat=7):
        result = ("ABSTAIN", "TAKER", "MAKER").index(joint.choose(*values))
        args = " ".join(str(x).lower() for x in values)
        cases.append(f"(distinct (choose {args}) {result})")
    for values in product((-3, 0, 7), (0, 2), (-2, 0, 1), (0, 1, 2)):
        result = joint.stress(*values)
        args = " ".join(map(str, values))
        cases.append(f"(distinct (stress {args}) {result})")
    model = (Path(__file__).resolve().parents[1] / "formal/JointExecutionR1.smt2").read_text()
    parsed = subprocess.run(
        ["z3", "-in", "-smt2"],
        input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
        capture_output=True,
        text=True,
        check=True,
    )
    if parsed.stdout.split() != ["unsat"] * 4 + ["sat"] * 3 + ["unsat"]:
        raise ValueError("JOINT_EXECUTION_DIVERGENCE", parsed.stdout)
    print("jointExecution", len(cases), "divergence UNSAT")


if __name__ == "__main__":
    query()
