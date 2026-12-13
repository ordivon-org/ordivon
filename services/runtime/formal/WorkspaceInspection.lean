namespace WorkspaceInspection
variable {Target : Type}

inductive Local where
  | clear | blocked | incomplete
  deriving DecidableEq

inductive Native where
  | boundClean | blocked | incomplete | wrongIdentity | denied | notQueried
  deriving DecidableEq

def passes (s : Local) := decide (s = .clear)

def accepted (s : Native) := decide (s = .boundClean)

def evidence (batch : List Target) (gate : Target → Local) (read : Target → Native) :=
  batch.filter (fun x => passes (gate x) && accepted (read x))

def queries (batch : List Target) (gate : Target → Local) :=
  batch.filter (fun x => passes (gate x))

def recheck (batch : List Target) (gate : Target → Local) (read : Target → Native) :=
  (queries batch gate).filter (fun x => accepted (read x))

theorem stable_projection (batch : List Target) (gate : Target → Local)
    (full small : Target → Native)
    (stable : ∀ x ∈ batch, gate x = .clear → accepted (full x) = accepted (small x)) :
    evidence batch gate full = recheck batch gate small := by
  unfold evidence recheck queries
  rw [List.filter_filter]
  apply List.filter_congr
  intro x hx
  cases h : gate x with
  | clear => simp [passes, stable x hx h]
  | blocked | incomplete => simp [passes]

theorem recheck_sound (batch : List Target) (gate : Target → Local)
    (read : Target → Native) (x : Target) :
    x ∈ recheck batch gate read ↔ x ∈ batch ∧ gate x = .clear ∧ read x = .boundClean := by
  simp [recheck, queries, passes, accepted]
  intro _
  exact and_comm

def rpcCount (targets : List Target) (visible : Bool) : Nat :=
  if targets.isEmpty then 0 else 1 + if visible then targets.length else 0

theorem query_budget (batch : List Target) (gate : Target → Local) (visible : Bool) :
    rpcCount (queries batch gate) visible ≤ rpcCount batch visible := by
  cases batch with
  | nil => simp [queries, rpcCount]
  | cons x xs =>
    have bound : (queries (x :: xs) gate).length ≤ (x :: xs).length :=
      List.length_filter_le _ _
    cases visible <;> simp [rpcCount] at * <;> split <;> omega

theorem no_queries_if_locally_blocked (batch : List Target) (gate : Target → Local)
    (blocked : ∀ x ∈ batch, gate x ≠ .clear) : queries batch gate = [] := by
  simp [queries, List.filter_eq_nil_iff, passes]
  exact blocked

theorem observation_change_invalidates_reuse :
    evidence [true] (fun _ => .clear) (fun _ => .blocked) ≠
      recheck [true] (fun _ => .clear) (fun _ => .boundClean) := by decide

theorem refill_changes_scope :
    queries ([false, true].take 1) (fun x => if x then .clear else .blocked) ≠
      (queries [false, true] (fun x => if x then .clear else .blocked)).take 1 := by decide

end WorkspaceInspection
