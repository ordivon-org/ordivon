import subprocess
import sys
from itertools import product

MODEL = """
(set-logic QF_LRA)
(define-fun supported ((claim Bool) (n Real) (missing Real)) Bool
 (and claim (> n missing)))
(define-fun before ((x Bool) (s Real) (u Real) (p Real)
                    (y Bool) (t Real) (v Real) (q Real)) Bool
 (ite (= x y) (ite x (ite (= s t) (>= p q) (> s t)) (>= u v)) x))
(declare-const a Bool) (declare-const b Bool) (declare-const c Bool)
(declare-const d Real) (declare-const e Real) (declare-const f Real)
(declare-const g Real) (declare-const h Real) (declare-const i Real)
(declare-const p Real) (declare-const q Real) (declare-const r Real)
(define-fun ab () Bool (before a d g p b e h q))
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
(assert (and ab (before b e h q c f i r) (not (before a d g p c f i r))))
(check-sat)
(pop)
(push)
(assert (not (or ab (before b e h q a d g p))))
(check-sat)
(pop)
(push)
(assert (and (= a b) (= d e) (= g h) (= p q) (not ab)))
(check-sat)
(pop)
(push)
(assert (and (supported a d e) (or (not a) (<= d e))))
(check-sat)
(pop)
(push)
(assert (and ab a b (= d e) (< p q)))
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
(push)
(assert (supported a d e))
(check-sat)
(pop)
"""


def verify(model, expected):
    p = subprocess.run(
        ["z3", "-in", "-smt2"], input=model, text=True, check=True, capture_output=True
    )
    if p.stdout.split() != expected:
        raise ValueError(p.stdout)


proofs = ["unsat"] * 8 + ["sat"] * 3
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

        def doubled_mean(value):
            return max(-8, min(8, value if value is not None else -4))

        p = doubled_mean(r)
        q = 0 if late else doubled_mean(k)
        u = p + 2 * cutoff
        v = 4 if late else q + 2 * cutoff
        l = f"(supported {x} 1 {int(r is None)})"
        m = f"(supported {y} {int(not late)} {int(k is None and not late)})"
        before = f"(before {l} {s} {u} {p} {m} {t} {v} {q})"
        left, right = result["arms"]
        cases.append(
            (
                f"(or (distinct (ite {before} 0 1) {result['index']}) "
                f"(distinct {l} {left['qualified']}) (distinct {m} {right['qualified']}))"
            ).lower()
        )
    verify(MODEL + "\n(assert (or " + "\n".join(cases) + "))\n(check-sat)", proofs + ["unsat"])
    print("sequentialAllocation", len(cases), "divergence UNSAT")


refine()
