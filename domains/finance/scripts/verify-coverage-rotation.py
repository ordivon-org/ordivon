import subprocess
from dataclasses import asdict
from itertools import product
from pathlib import Path

from ordivon_capital.markets.coverage_rotation import DEFAULT, choose
from ordivon_capital.markets.usdm_universe import capture_budget, policy

model = (Path(__file__).resolve().parents[1] / "formal/CoverageRotationR1.smt2").read_text()
cases = []


def compare(function, inputs, output):
    args = " ".join(str(arg).lower() for arg in inputs)
    cases.append(f"(distinct ({function} {args}) {str(output).lower()})")


base = asdict(policy()) | dict(slots=3, continuity=[], maxSpreadBps="8")


def snapshot(n):
    c = base.copy()
    return dict(
        state="CURRENT",
        observedMs=1,
        expiresMs=2,
        policy=c,
        products=[
            dict(
                symbol=f"S{i}USDT",
                productValid=True,
                eligible=True,
                quoteMs=1,
                tickerMs=1,
                spreadBps="1",
                quoteVolume="1000000",
                topPerSideUSDT="500",
                tradeCount=5000,
            )
            for i in range(n)
        ],
    )


for flags in product((False, True), repeat=5):
    fresh, eligible, excluded, selected, reserved = flags
    for used in range(5):
        s = snapshot(1)
        s["products"][0]["eligible"] = eligible
        sym = "S0USDT"
        leases = {f"L{i}USDT": 2 for i in range(used)}
        leases[sym] = 2 if reserved else 1
        decision = choose(
            s,
            {sym: "RANKED"} if selected else {},
            leases,
            {},
            1 if fresh else 2,
            {sym} if excluded else set(),
        )
        compare("admit", (*flags, used + int(reserved), 3), decision["symbol"] == sym)


for span, a, b, qa, qb in product((1, 2, 3), range(5), range(5), range(3), range(3)):
    s = snapshot(2)
    for i, quality in enumerate((qa, qb)):
        s["products"][i]["spreadBps"] = str(3 - quality)
    visits = {f"S{i}USDT": turn for i, turn in enumerate((a, b)) if turn}
    decision = choose(s, {}, {}, visits, 1, set(), DEFAULT | {"ageBandRounds": span})
    compare("first", (a, b, span, qa, qb), decision["symbol"] == "S0USDT")


for n, limit in product(range(17), range(11)):
    s = snapshot(n)
    names = [r["symbol"] for r in s["products"]]
    for count in {0, min(n, limit, 3)}:
        pinned = list(reversed(names))[:count]
        s["policy"].update(slots=16, restSlots=limit, continuity=pinned)
        result = capture_budget(s, dict.fromkeys(names, "RANKED"))
        for rank, name in enumerate(pinned + [x for x in names if x not in pinned]):
            compare("raw", (n, limit, rank), name in result["restTrades"])


output = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)\n",
    capture_output=True,
    text=True,
    check=True,
)
if output.stdout.split() != [
    "unsat",
    "sat",
    "unsat",
    "unsat",
    "unsat",
    "unsat",
    "unsat",
    "sat",
    "unsat",
]:
    raise ValueError("COVERAGE_ROTATION_DIVERGENCE", output.stdout)
print("CoverageRotation", len(cases), "divergence UNSAT")
