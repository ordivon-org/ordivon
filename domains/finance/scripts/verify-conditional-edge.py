import subprocess
from itertools import product
from pathlib import Path

from ordivon_capital.research.conditional_edge import DEFAULT, assess, verdict

model = (Path(__file__).resolve().parents[1] / "formal/ConditionalEdgeR1.smt2").read_text()
cases = []
states = ("INSUFFICIENT", "ABSTAIN", "QUALIFIED")
for bits in product([False, True], repeat=6):
    args = " ".join(str(f).lower() for f in bits)
    state, _ = verdict(*bits)
    cases.append(f"(distinct (verdict {args}) {states.index(state)})")

policy = DEFAULT | dict(minSamples=3, dropBest=1)
for p, q, s, t, e, same in product(
    (2499, 2500, -2500),
    (-4999, -2500, -1, 1, 2499, 2500, 4999, 5000),
    (3, 4),
    (3, 4),
    (1999, 2000, 2001, 4001),
    (False, True),
):
    side = lambda x: "LONG" if x > 0 else "SHORT"
    candidate = dict(symbol="ABCUSDT", side=side(p), pressureBps=str(p), spreadBps=str(s))
    window = dict(symbol="ABCUSDT", startMs=3000, endMs=4000, digest="a" * 64)
    rows = [
        dict(**candidate, startMs=i, endMs=i + 100, netBps=r, stressedBps=r)
        for i, r in [(1, "20"), (200, "-1")]
    ]
    rows.append(
        dict(
            symbol="ABCUSDT" if same else "XYZUSDT",
            side=side(q),
            pressureBps=str(q),
            spreadBps=str(t),
            startMs=1000,
            endMs=e,
            netBps="20",
            stressedBps="20",
        )
    )
    report = assess(candidate, window, rows, 4000, policy)
    sign = lambda n: str(n) if n >= 0 else f"(- {-n})"
    ok = f"(and {str(same).lower()} (visible 1000 {e} 1000 3000 4000 4000) (aligned {sign(p)} {sign(q)} {s} {t}))"
    cases.append(f"(distinct (ite {ok} 2 0) {states.index(report['state'])})")
result = subprocess.run(
    ["z3", "-in", "-smt2"],
    input=model + "\n(assert (or " + " ".join(cases) + "))\n(check-sat)\n",
    text=True,
    capture_output=True,
    check=True,
)
if result.stdout.split() != ["unsat"] * 4 + ["sat"] * 2 + ["unsat"]:
    raise ValueError("CONDITIONAL_EDGE_DIVERGENCE", result.stdout)
print("conditionalEdge", len(cases), "divergence UNSAT")
