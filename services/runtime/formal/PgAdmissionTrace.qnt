// Regenerate with pinned Quint 0.33.0: run --invariant=valid --max-samples=12
// --n-traces=12 --max-steps=20 --n-threads=1 --seed=0x20261209 --out-itf=trace_{seq}.itf.json
// Preserve the initial 12 traces in lexical filename order. For coverage,
// run again with --max-samples=200 --n-traces=200; append native traces by
// numeric seq [30,63,67,11,51,153,25,26,56,120,180] (greedy missing-row coverage).
// Bundle the ITF documents in a JSON array, replacing only top-level #meta
// with format=ITF, source=PgAdmissionTrace.qnt, status=ok (omit volatile paths/time).
// Narrow PG ledger model: no process dispatch or physical-effect proof.
module PgAdmissionTrace {
  var cancelled: bool
  var outcome: int
  var actionCode: int
  var outcomeCode: int
  action init = all { cancelled' = false, outcome' = -1, actionCode' = -1, outcomeCode' = 0 }
  action step = {
    nondet a = Set(0, 1, 2, 3, 4, 5, 6).oneOf()
    nondet v = Set(0, 1, 2, 3).oneOf()
    all {
      actionCode' = a,
      outcomeCode' = v,
      cancelled' = (cancelled or (a == 2 and (outcome == -1 or outcome == 3))),
      outcome' = (if (a == 3 and outcome == -1) v else outcome)
    }
  }
  val valid = outcome >= -1 and outcome <= 3
}
