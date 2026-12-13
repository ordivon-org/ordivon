(set-logic QF_LIA)
; 0 DENIED 1 START 2 PAUSED 3 VERSION 4 RECOVER 5 COMPLETE
; 6 WAIT 7 REFRESH 8 SAMPLE 9 REGISTER
(define-fun advance ((known Bool) (active Bool) (version Bool) (pending Bool)
 (spent Bool) (due Bool) (fresh Bool) (candidate Bool) (pg Bool) (capture Bool)) Int
 (ite (not known) (ite (and pg capture) 1 0)
 (ite (not active) 2
 (ite (not version) 3
 (ite pending 4
 (ite spent 5
 (ite (not due) 6
 (ite (not (and pg capture)) 0
 (ite (not fresh) 7 (ite candidate 9 8))))))))))
(declare-const k Bool)
(declare-const a Bool)
(declare-const v Bool)
(declare-const p Bool)
(declare-const s Bool)
(declare-const d Bool)
(declare-const f Bool)
(declare-const c Bool)
(declare-const g Bool)
(declare-const h Bool)
(define-fun op () Int (advance k a v p s d f c g h))
(push)
(assert (and (or (= op 1) (>= op 7)) (not (and g h))))
(check-sat)
(pop)
(push)
(assert (and (= op 9) (not (and k a v (not p) (not s) d f c))))
(check-sat)
(pop)
(push)
(assert (and k a v p (not (= op 4))))
(check-sat)
(pop)
(push)
(assert (= op 9))
(check-sat)
(pop)
(push)
(assert (= op 8))
(check-sat)
(pop)
