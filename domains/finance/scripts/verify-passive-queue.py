import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research import passive_queue as queue


def probes():
    times = (99, 100, 101, 199, 200)
    for buy, maker, price, event, receipt in product(
        (True, False), (True, False), (1, 2, 3), times, times
    ):
        yield "hit", (buy, maker, price, 2, 100, event, receipt, 200)
    for args in product(range(1, 5), range(6), range(12)):
        yield "matched", args


def query():
    cases = []
    for key, values in probes():
        result = getattr(queue, key)(*values)
        args = " ".join(str(x).lower() for x in values)
        cases.append(f"(distinct ({key} {args}) {str(result).lower()})")
    model = (Path(__file__).resolve().parents[1] / "formal/PassiveQueueR1.smt2").read_text()
    parsed = subprocess.run(
        ["z3", "-in", "-smt2"],
        input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
        capture_output=True,
        text=True,
        check=True,
    )
    if parsed.stdout.split() != ["unsat"] * 5 + ["sat"] * 2 + ["unsat"]:
        raise ValueError("PASSIVE_QUEUE_DIVERGENCE", parsed.stdout)
    print("passiveQueue", len(cases), "divergence UNSAT")


if __name__ == "__main__":
    query()
