import subprocess
import sys
from itertools import product

MODEL = """
(set-logic QF_LRA)
(define-fun before ((x Bool) (s Real) (u Real) (y Bool) (t Real) (v Real)) Bool
 (ite (= x y) (ite x (>= s t) (>= u v)) x))
(declare-const a Bool) (declare-const b Bool) (declare-const c Bool)
(declare-const d Real) (declare-const e Real) (declare-const f Real)
(declare-const g Real) (declare-const h Real) (declare-const i Real)
(define-fun ab () Bool (before a d g b e h))
(push)
(assert (and ab b (not a)))
(check-sat)
(pop)
(push)
(assert (and a b ab (< d e)))
(check-sat)
(pop)
(push)
(assert (and (not a) (not b) ab (< g h)))
(check-sat)
(pop)
(push)
(assert (and ab (before b e h c f i) (not (before a d g c f i))))
(check-sat)
(pop)
(push)
(assert (not (or ab (before b e h a d g))))
(check-sat)
(pop)
(push)
(assert (and (= a b) (= d e) (= g h) (not ab)))
(check-sat)
(pop)
(push)
(assert (and ab (not a) (< d e) (> g h)))
(check-sat)
(pop)
(push)
(assert (and ab a b (< g h) (> d e)))
(check-sat)
(pop)
"""


def verify(model, expected):
    p = subprocess.run(
        ["z3", "-in", "-smt2"], input=model, text=True, check=True, capture_output=True
    )
    if p.stdout.split() != expected:
        raise ValueError(p.stdout)


proofs = ["unsat"] * 6 + ["sat"] * 2
verify(MODEL, proofs)
if "--model" in sys.argv:
    print("sequentialAllocation", *proofs)
    sys.exit()


def refine():
    from ordivon_capital.research.sequential_allocation import Arm, Observation, choose

    def arm(symbol, value, admitted):
        return Arm(symbol=symbol, side="LONG", regime="R", qualified=admitted, scoreBps=str(value))

    def arm_history(candidate, reward, at):
        return Observation(
            symbol=candidate["symbol"],
            side="LONG",
            regime="R",
            atMs=at,
            rewardBps=str(reward) if reward is not None else None,
        )

    policy = dict(priorCount=1, clipBps=8, explorationBps=2, missingPenaltyBps=4)
    cases = []
    # First observation is visible at the cutoff, the second one may be embargoed.
    for x, y, s, t, r, k, late in product(
        (False, True),
        (False, True),
        (-1, 0, 1),
        (-1, 0, 1),
        (-20, -2, 0, 10, None),
        (-20, -2, 0, 10, None),
        (False, True),
    ):
        a, b = arm("BTCUSDT", s, x), arm("SOLUSDT", t, y)
        rows = [arm_history(a, r, 1), arm_history(b, k, 2)]
        cutoff = 1 if late else 2
        result = choose([a, b], rows, cutoff, policy)

        # Utilities multiplied by 2: posterior mass is 2 for known outcomes, 1 if unseen.
        def utility(value):
            return max(-8, min(8, value if value is not None else -4)) + 2 * cutoff

        u = utility(r)
        v = 4 if late else utility(k)
        before = f"(before {x} {s} {u} {y} {t} {v})".lower()
        cases.append(f"(distinct (ite {before} 0 1) {result['index']})")
    verify(MODEL + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)", proofs + ["unsat"])
    print("sequentialAllocation", len(cases), "divergence UNSAT")


refine()
