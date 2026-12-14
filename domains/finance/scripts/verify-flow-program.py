import subprocess
from decimal import Decimal as D
from itertools import product
from pathlib import Path

from ordivon_capital.research.flow_program import DEFAULT, evaluate

model = (Path(__file__).resolve().parents[1] / "formal/FlowProgramR1.smt2").read_text()
cases = []
for p, flags, fee in product(
    (-10000, -500, -499, 0, 499, 500, 10000),
    product((False, True), repeat=4),
    ("0", "0.0005", "0.00088", "0.000881", "0.0015"),
):
    market, size, liquid, tight = flags
    row = dict(
        symbol="ABCUSDT",
        eligible=market,
        productValid=True,
        reasons=[],
        takerFee=fee,
        tick="0.01",
        step="0.01",
        minNotionalUSDT="5",
        minQuantity="0.06",
    )
    book = dict(
        symbol=row["symbol"],
        endMs=2000,
        frames=10,
        prints=5,
        bid="99.99",
        ask="100.01",
        spreadBps="2",
        changeBps="0",
        flow=str(D(p) / 10000),
        imbalance=str(D(p) / 10000),
        buyUSDT=str(10000 + p),
        sellUSDT=str(10000 - p),
        digest="a" * 64,
    )
    policy = DEFAULT | dict(
        maxSpreadBps=2 if tight else 1,
        minFlowUSDT=100 if liquid else 20001,
        maxTicketUSDT=100 if size else 5,
    )
    r = evaluate(row, book, policy, fee)
    action = {"LONG": "1", "SHORT": "(- 1)", None: "0"}[r["side"]]
    args = " ".join(str(x).lower() for x in flags)
    cost = 4 + D(fee) * 20000
    signal = p if p >= 0 else f"(- {-p})"
    cases.append(f"(distinct (route {args} {signal} 500 72 12 {cost:f} 15000) {action})")
res = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if res.stdout.split() != ["unsat"] * 3 + ["sat"] * 3 + ["unsat"]:
    raise ValueError("FLOW_PROGRAM_DIVERGENCE", res.stdout)
print("flowProgram", len(cases), "divergence UNSAT")
