import subprocess
from itertools import product

MODEL = """
(set-logic QF_LIRA)
; 0 missing, 1 summary only, 2 split. Four bits track concurrent conditions.
(define-fun signal ((s Int) (d Real) (early Real) (late Real)
                    (a Real) (b Real) (flow Real) (step Real)) Int
 (+ (ite (and (= s 2) (<= d 6500)) 1 0)
    (ite (and (= s 2)
      (or (and (>= early 2) (<= late (- 2))) (and (<= early (- 2)) (>= late 2)))) 2 0)
    (ite (and (= s 2) (>= b 9) (>= (* b 10000) (* a 22500))) 4 0)
    (ite (or
      (and (= s 1) (or (>= flow 8000) (<= flow (- 8000))))
      (and (= s 2) (or (and (>= flow 2000) (>= step 5000))
                        (and (<= flow (- 2000)) (<= step (- 5000)))))) 8 0)))
(define-fun pick ((s Int) (l Bool) (r Bool) (v Bool) (f Bool)) Int
 (ite (= s 2) (ite l 1 (ite r 2 (ite v 3 (ite f 4 5))))
 (ite (and (= s 1) f) 4 0)))
(declare-const s Int)
(declare-const d Real)
(declare-const e Real)
(declare-const h Real)
(declare-const x Real)
(declare-const y Real)
(declare-const u Real)
(declare-const v Real)
(assert (and (>= s 0) (<= s 2) (>= x 0) (>= y 0) (> d 0)))
(define-fun mask () Int (signal s d e h x y u v))
(push)
(assert (distinct mask (signal s d (- e) (- h) x y (- u) (- v))))
(check-sat)
(pop)
(push)
(assert (or (and (= s 0) (distinct mask 0))
  (and (= s 1) (distinct mask 0) (distinct mask 8))))
(check-sat)
(pop)
(push)
(assert (and (= s 2) (= x 0) (= y 0)
  (or (and (>= mask 4) (< mask 8)) (>= mask 12))))
(check-sat)
(pop)
(push)
(assert (= mask 15))
(check-sat)
(pop)
"""


def check(query, expected):
    out = subprocess.run(
        ["z3", "-in", "-smt2"], input=MODEL + query, capture_output=True, text=True, check=True
    )
    if out.stdout.split() != ["unsat"] * 3 + ["sat"] + expected:
        raise ValueError("REGIME_DIVERGENCE", out.stdout)


def verify():
    check("", [])
    from ordivon_capital.research import market_regime as model

    cases = []
    labels = (
        "UNRESOLVED",
        "LIQUIDITY_CONTRACTION",
        "REVERSAL",
        "VOLATILITY_EXPANSION",
        "FLOW_SHOCK",
        "BALANCED",
    )
    for s, source in enumerate(("INSUFFICIENT", "SUMMARY_ONLY", "SPLIT_WINDOW")):
        for flags in product((False, True), repeat=4):
            result = labels.index(model.pick(source, *flags))
            args = " ".join(str(x).lower() for x in flags)
            cases.append(f"(distinct (pick {s} {args}) {result})")
        for depth, (a, b), (x, y), (f, j) in product(
            (6500, 6501),
            ((-2, 2), (1, -3), (2, -2), (3, 3)),
            ((0, 0), (0, 8), (4, 9), (5, 9)),
            ((-8000, -5000), (2000, 5000), (1999, 5000), (8000, -6000), (2500, 4999)),
        ):
            values = depth, a, b, x, y, f, j
            flags = model.conditions(source, *values, model.DEFAULT)
            mask = sum(2**i for i, value in enumerate(flags) if value)
            args = " ".join(str(v) if v >= 0 else f"(- {-v})" for v in values)
            cases.append(f"(distinct (signal {s} {args}) {mask})")
    check("(assert (or " + " ".join(cases) + "))\n(check-sat)\n", ["unsat"])
    print("marketRegime", len(cases), "divergence UNSAT")


if __name__ == "__main__":
    verify()
