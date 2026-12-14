; Time in PG milliseconds. -1 denotes no actionable deadline. A wake only
; requests a rescan. Admission and settlement still require their own fences.
(set-logic QF_LIA)
(define-fun first ((a Int) (b Int)) Int
  (ite (= a (- 1)) b (ite (or (= b (- 1)) (< a b)) a b)))
(define-fun delay ((start Int) (now Int) (due Int)) Int
  (ite (or (= due (- 1)) (>= due (+ now 60000))) 60000
    (ite (<= due start) 1000 (ite (<= due now) 0 (- due now)))))
(declare-const a Int)
(declare-const b Int)
(declare-const start Int)
(declare-const now Int)
(assert (and (>= start 0) (>= now start) (>= a (- 1)) (>= b (- 1))))
(define-fun due () Int (first a b))
(define-fun wait () Int (delay start now due))
(push)
; no pending source can be hidden by another or by an absent source
(assert (or (and (>= a 0) (or (< due 0) (> due a)))
            (and (>= b 0) (or (< due 0) (> due b)))
            (and (distinct due a) (distinct due b))))
(check-sat)
(pop)
(push)
; New work missed while sweeping catches up immediately. Future timeouts
; are exact up to the periodic recovery cap. No clock or dispatch SLA.
(assert (and (> due start)
  (distinct wait (ite (<= due now) 0 (ite (< due (+ now 60000)) (- due now) 60000)))))
(check-sat)
(pop)
(push)
; A persistently due receipt cannot busy-loop. Idle scans are bounded.
(assert (or (< wait 0) (> wait 60000)
            (and (= due (- 1)) (distinct wait 60000))
            (and (<= due start) (< wait 1000))))
(check-sat)
(pop)
(push)
; Negative witness: prior :20 timer can miss a due receipt by 24 seconds.
(assert (and (= start 20000) (= now start) (= a 56000) (= b (- 1))
             (= (- 80000 (+ now wait)) 24000)))
(check-sat)
(pop)
