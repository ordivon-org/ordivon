import Init
namespace ArtifactSelection
variable {J A : Type}
inductive Outcome (A : Type) where
  | missing
  | unique (a : A)
  | ambiguous
  deriving DecidableEq, Repr
def countMatches : List A → Outcome A
  | [] => .missing
  | [a] => .unique a
  | _ :: _ :: _ => .ambiguous
variable {xs ys : List A} {a : A} {p : A → Bool}
theorem missing_iff : countMatches xs = .missing ↔ xs.length = 0 := by
  match xs with
  | [] | [_] | _ :: _ :: _ => simp [countMatches]
theorem unique_iff : countMatches xs = .unique a ↔ xs = [a] := by
  match xs with
  | [] | [_] | _ :: _ :: _ => simp [countMatches]
theorem one_iff : (∃ x, countMatches xs = .unique x) ↔ xs.length = 1 := by
  simp only [unique_iff, List.length_eq_one_iff]
theorem ambiguous_iff : countMatches xs = .ambiguous ↔ 2 ≤ xs.length := by
  match xs with
  | [] | [_] | _ :: _ :: _ => simp [countMatches]
theorem count_perm (h : xs.Perm ys) : countMatches xs = countMatches ys := by
  match xs with
  | [] => rw [h.nil_eq]
  | [x] => rw [h.symm.eq_singleton]
  | x :: y :: zs =>
    have hx : countMatches (x :: y :: zs) = .ambiguous := rfl
    exact hx.trans (ambiguous_iff.mpr (h.length_eq ▸ ambiguous_iff.mp hx)).symm

structure Manifest (J A : Type) where
  owner : J
  rows : List A
variable [DecidableEq J] {j k : J} {m : Manifest J A} {v b v' b' : Bool}
def bind (j : J) : Outcome A → Option (J × A)
  | .unique x => some (j, x)
  | _ => none
def propose (j : J) (m : Manifest J A) (p : A → Bool) (visible permitted : Bool) :
    Option (J × A) :=
  if j = m.owner ∧ visible = true ∧ permitted = true then
    bind j (countMatches (m.rows.filter p))
  else none
omit [DecidableEq J] in
theorem bind_iff {o : Outcome A} :
    bind j o = some (k, a) ↔ k = j ∧ o = .unique a := by
  cases o <;> simp [bind, eq_comm]
theorem propose_iff :
    propose j m p v b = some (k, a) ↔
    j = m.owner ∧ k = j ∧ m.rows.filter p = [a] ∧ v = true ∧ b = true := by
  unfold propose
  split
  · rename_i h
    simp [bind_iff, unique_iff, h.1, h.2.1, h.2.2]
  · rename_i h
    constructor
    · intro bad; cases bad
    · exact fun e => (h ⟨e.1, e.2.2.2⟩).elim
theorem classify_perm (h : xs.Perm ys) :
    countMatches (xs.filter p) = countMatches (ys.filter p) :=
  count_perm (h.filter p)
theorem proposal_perm (h : xs.Perm ys) :
    propose j ⟨k, xs⟩ p v b = propose j ⟨k, ys⟩ p v b := by
  unfold propose
  rw [classify_perm (p := p) h]
theorem foreign_job (h : j ≠ m.owner) : propose j m p v b = none := by
  simp [propose, h]
theorem unique_source (h : propose j m p v b = some (k, a)) :
    k = m.owner ∧ a ∈ m.rows ∧ p a = true ∧
    ∀ x, x ∈ m.rows → p x = true → x = a := by
  obtain ⟨hj, hk, hx, _, _⟩ := propose_iff.mp h
  have ha := List.mem_filter.mp (show a ∈ m.rows.filter p by rw [hx]; simp)
  refine ⟨hk.trans hj, ha.1, ha.2, ?_⟩
  intro x hm hp
  have mem := List.mem_filter.mpr (show x ∈ m.rows ∧ p x = true from ⟨hm, hp⟩)
  rw [hx] at mem
  exact List.mem_singleton.mp mem
theorem tighter (hv : v' = true → v = true) (hb : b' = true → b = true) :
    propose j m p v' b' = some (k, a) → propose j m p v b = some (k, a) := by
  rw [propose_iff, propose_iff]
  exact fun ⟨ho, hk, hs, hv', hb'⟩ => ⟨ho, hk, hs, hv hv', hb hb'⟩
theorem no_proposal :
    propose j m p v b = none ↔
    ¬(j = m.owner ∧ (m.rows.filter p).length = 1 ∧ v = true ∧ b = true) := by
  constructor
  · intro h e
    obtain ⟨ho, he, hv, hb⟩ := e
    obtain ⟨x, hx⟩ := List.length_eq_one_iff.mp he
    have hy : propose j m p v b = some (j, x) :=
      propose_iff.mpr ⟨ho, rfl, hx, hv, hb⟩
    rw [h] at hy
    cases hy
  · intro h
    cases e : propose j m p v b with
    | none => rfl
    | some pair =>
      obtain ⟨k, x⟩ := pair
      obtain ⟨ho, _, hs, hv, hb⟩ := propose_iff.mp e
      exact (h ⟨ho, List.length_eq_one_iff.mpr ⟨x, hs⟩, hv, hb⟩).elim

def oddID (x : Nat) : Bool := x % 2 == 1
def first (xs : List Nat) := (xs.filter oddID).head?
def m1 : Manifest Nat Nat := ⟨100, [2, 7]⟩
def m2 : Manifest Nat Nat := ⟨200, [7]⟩
theorem id_alone :
    first m1.rows = first m2.rows ∧
    propose 100 m1 oddID true true = some (100,7) ∧
    propose 200 m2 oddID true true = some (200,7) ∧
    propose 100 m2 oddID true true = none := by decide
theorem first_is_order_dependent :
    first [7,9] ≠ first [9,7] ∧
    propose 100 ⟨100,[7,9]⟩ oddID true true = none ∧
    propose 100 ⟨100,[9,7]⟩ oddID true true = none ∧
    propose 100 ⟨100,[7,7]⟩ oddID true true = none := by decide
theorem gates :
    propose 100 m1 oddID false true = none ∧
    propose 100 m1 oddID true false = none ∧
    propose 100 ⟨100,[2]⟩ oddID true true = none := by decide
structure ReadReceipt where
  key : Nat × Nat
  complete : Bool
  digestVerified : Bool
def checked (receipt : Option ReadReceipt) (target : Nat × Nat) : Bool :=
  match receipt with
  | none => false
  | some r => r.key == target && r.complete && r.digestVerified
theorem proposal_without_verification :
    propose 100 m1 oddID true true = some (100,7) ∧
    checked none (100,7) = false ∧
    checked (some ⟨(200,7), true, true⟩) (100,7) = false ∧
    checked (some ⟨(100,7), true, false⟩) (100,7) = false ∧
    checked (some ⟨(100,7), false, true⟩) (100,7) = false ∧
    checked (some ⟨(100,7), true, true⟩) (100,7) = true := by decide

inductive Snapshot (J A : Type) where
  | pending
  | contradicted
  | verified (manifest : Manifest J A)

def plan (j : J) (s : Snapshot J A) (p : A → Bool) (v b : Bool) : Option (J × A) :=
  match s with
  | .pending | .contradicted => none
  | .verified manifest => propose j manifest p v b

theorem plan_iff {s : Snapshot J A} :
    plan j s p v b = some (k, a) ↔
    ∃ manifest, s = .verified manifest ∧ j = manifest.owner ∧ k = j ∧
      manifest.rows.filter p = [a] ∧ v = true ∧ b = true := by
  cases s <;> simp [plan, propose_iff]

structure Artifact where
  id : Nat
  digest : Nat
  deriving DecidableEq
theorem stale_attempt :
    plan ((100, 1) : Nat × Nat) (.verified ⟨(100, 2), [Artifact.mk 7 33]⟩)
      (fun _ => true) true true = none := by decide
theorem no_early_proposal :
    plan 100 (.pending : Snapshot Nat Nat) oddID true true = none ∧
    plan 100 (.contradicted : Snapshot Nat Nat) oddID true true = none := by decide

theorem uniform_utf8_budget (budget : Nat) :
    (∀ width : Nat, 1 ≤ width → width ≤ 4 → width ≤ budget) ↔ 4 ≤ budget := by
  constructor
  · exact fun h => h 4 (by decide) (by decide)
  · intro h width _ upper
    exact Nat.le_trans upper h

theorem utf8_progress (boundary : Nat → Prop) (start limit stop budget : Nat)
    (valid : ∃ width : Nat, 1 ≤ width ∧ width ≤ 4 ∧ start + width ≤ limit ∧
      boundary (start + width))
    (room : 4 ≤ budget)
    (maximal : ∀ n, boundary n → n ≤ min limit (start + budget) → n ≤ stop) :
    start < stop := by
  obtain ⟨w, positive, upper, fits, edge⟩ := valid
  have hw := (uniform_utf8_budget budget).mpr room w positive upper
  have hs := maximal (start + w) edge (by omega)
  omega


namespace Reattach
inductive Result where
  | absent | exact | conflict
  deriving DecidableEq
inductive Cut where
  | unqualified | live (recover : Bool) | held | released (lost : Bool) (runner : Result)
  deriving DecidableEq
inductive Delivery where
  | inProgress | unknown | committed | reconcile
  deriving DecidableEq

def delivery : Cut → Delivery
  | .live _ => .inProgress
  | .released true _ => .unknown
  | .released false .exact => .committed
  | _ => .reconcile

def recovery : Cut → Bool
  | .live r => r
  | .released _ r => decide (r = .conflict)
  | _ => true

def converged : Cut → Bool
  | .released _ r => decide (r ≠ .conflict)
  | _ => false

def available (c : Cut) : Bool := decide (delivery c = .committed)

theorem exact_iff (c : Cut) :
    available c = true ↔ c = .released false .exact := by
  cases c with
  | released lost runner => cases lost <;> cases runner <;> decide
  | _ => simp [available, delivery]

theorem read_implies_settled (c : Cut) (h : available c = true) :
    converged c = true ∧ recovery c = false ∧ delivery c = .committed := by
  rw [(exact_iff c).mp h]
  decide

theorem convergence_insufficient :
    ∃ c, converged c = true ∧ available c = false :=
  ⟨.released false .absent, by decide⟩

variable {B : Type}

-- Rows here are already scoped by the authenticated principal and request.
theorem unique_for_exact {rows : List B} {seen : B}
    (unique : rows.length ≤ 1) (member : seen ∈ rows) :
    countMatches rows = .unique seen := by
  apply unique_iff.mpr
  match rows with
  | [] => simp at member
  | [x] => simp at member; rw [member]
  | _ :: _ :: _ => simp at unique

theorem inspection_refines_crosscheck
    {rows : List B} {seen expected : B} {cut : Cut} (rest : Prop)
    (unique : rows.length ≤ 1) (member : seen ∈ rows) :
    (seen = expected ∧ available cut = true ∧ rest) ↔
    (countMatches rows = .unique expected ∧ seen = expected ∧
      delivery cut = .committed ∧ recovery cut = false ∧
      converged cut = true ∧ available cut = true ∧ rest) := by
  constructor
  · rintro ⟨rfl, witness, valid⟩
    obtain ⟨finished, clear, committed⟩ := read_implies_settled cut witness
    exact ⟨unique_for_exact unique member, rfl, committed, clear, finished, witness, valid⟩
  · rintro ⟨_, same, _, _, _, witness, valid⟩
    exact ⟨same, witness, valid⟩

theorem ambiguity_counterexample :
    countMatches [1, 2] = .ambiguous ∧
    countMatches ([1, 2].filter (· == 1)) = .unique 1 := by decide

end Reattach

end ArtifactSelection
