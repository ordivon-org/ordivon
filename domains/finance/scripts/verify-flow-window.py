import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.markets import flow_window as flow


def probes():
    for same, depth, stamp, key, link in product(
        (False, True), (False, True), (10, 11, 15, 16), (6, 7, 8, 10), (6, 7)
    ):
        yield "ordered", (10, stamp, 5, same, depth, 7, key, link)
    for event, trade in product((0, 4, 5, 6, 10, 11), repeat=2):
        yield "causal", (10, event, trade, 5)
    for start, now, pub, market in product((0, 5, 10), (9, 10, 12), (9, 10, 11), (9, 10, 11)):
        yield "closed", (start, 10, now, pub, market)


def query():
    cases = []
    for key, values in probes():
        result = getattr(flow, key)(*values)
        args = " ".join(str(x).lower() for x in values)
        cases.append(f"(distinct ({key} {args}) {str(result).lower()})")
    model = (Path(__file__).resolve().parents[1] / "formal/FlowWindowR1.smt2").read_text()
    parsed = subprocess.run(
        ["z3", "-in", "-smt2"],
        input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
        capture_output=True,
        text=True,
        check=True,
    )
    if parsed.stdout.split() != ["sat"] + ["unsat"] * 4 + ["sat", "unsat"]:
        raise ValueError("FLOW_WINDOW_DIVERGENCE", parsed.stdout)
    print("flowWindow", len(cases), "divergence UNSAT")


if __name__ == "__main__":
    query()
