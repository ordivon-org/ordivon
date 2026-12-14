(set-logic QF_LIA)
; pg 0 absent, 1 committed, 2 inconsistent, 3 unavailable
; local 0 absent, 1 prepared, 2 confirmed
; action 0 retain, 1 confirm, 2 compensate, 3 review
(define-fun action ((pg Int) (local Int) (fenced Bool)) Int
  (ite (= pg 2) 3
  (ite (or (not fenced) (= pg 3)) 0
  (ite (= local 1) (ite (= pg 1) 1 2)
  (ite (= (= pg 1) (= local 2)) 0 3)))))
(define-fun step ((pg Int) (local Int) (fenced Bool)) Int
  (ite (= (action pg local fenced) 1) 2
  (ite (= (action pg local fenced) 2) 0 local)))
(declare-const pg Int)
(declare-const local Int)
(declare-const fenced Bool)
(declare-const prior Int)
(declare-const requested Int)
(assert (and (<= 0 pg 3) (<= 0 local 2) (<= 0 prior) (< prior requested)))
(define-fun after () Int (step pg local fenced))
(define-fun lease ((phase Int)) Int (ite (= phase 0) prior requested))
; Red witness: a symbol-level MAX keeps a rejected request despite PG rollback.
(push)
(assert (and (= pg 0) (= local 1) (> (lease local) prior)))
(check-sat)
(pop)
; Recovery of a known rollback preserves any previous independently owned lease.
(push)
(assert (and (= pg 0) (= local 1) fenced (distinct (lease after) prior)))
(check-sat)
(pop)
(push)
(assert (and (= pg 1) (= local 1) fenced (distinct after 2)))
(check-sat)
(pop)
(push)
(assert (and (or (not fenced) (>= pg 2)) (distinct after local)))
(check-sat)
(pop)
(push)
(assert (and (= after 0) (distinct local 0) (not (and fenced (= pg 0) (= local 1)))))
(check-sat)
(pop)
(push)
(assert (distinct (step pg after fenced) after))
(check-sat)
(pop)
(push)
(assert (and (= pg 1) (= local 1) fenced (= after 2)))
(check-sat)
(pop)
