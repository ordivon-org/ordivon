namespace WorkspaceCloseProposal

inductive Intent (B : Type) where
  | inspect
  | released (binding : B)

inductive Decision (B : Type) where
  | hidden
  | blocked
  | needsRelease (binding : B)
  | stale
  | proposed (binding : B)

variable {B : Type} [DecidableEq B]

def decide (visible : Bool) (current : Option B) (intent : Intent B) : Decision B :=
  match visible, current, intent with
  | false, _, _ => .hidden
  | _, none, _ => .blocked
  | _, some b, .inspect => .needsRelease b
  | _, some b, .released a => if b = a then .proposed b else .stale

theorem proposed_iff (v : Bool) (c : Option B) (i : Intent B) (b : B) :
    decide v c i = .proposed b ↔ v = true ∧ c = some b ∧ i = .released b := by
  constructor
  · intro hp
    cases v with
    | false => cases hp
    | true =>
      cases c with
      | none => cases hp
      | some x =>
        cases i with
        | inspect => cases hp
        | released a =>
          change (if x = a then Decision.proposed x else .stale) = .proposed b at hp
          split at hp
          · rename_i h
            cases hp
            cases h
            exact ⟨rfl, rfl, rfl⟩
          · cases hp
  · rintro ⟨rfl, rfl, rfl⟩
    exact ite_eq_left rfl

theorem inspection_never_proposes (v : Bool) (c : Option B) (b : B) :
    decide v c .inspect ≠ .proposed b := by
  intro hp
  cases ((proposed_iff v c .inspect b).mp hp).2.2

theorem drift_retracts (v : Bool) (old : B) (now : Option B) (h : now ≠ some old) (b : B) :
    decide v now (.released old) ≠ .proposed b := by
  intro hp
  obtain ⟨_, hn, hi⟩ := (proposed_iff v now (.released old) b).mp hp
  cases hi
  exact h hn

#print axioms proposed_iff
#print axioms inspection_never_proposes
#print axioms drift_retracts
end WorkspaceCloseProposal
open WorkspaceCloseProposal

def main (args : List String) : IO Unit := do
  let [path] := args | throw (IO.userError "output")
  let mut rows := #[]
  for v in [false, true] do
    for c in [:33] do
      for r in [:33] do
        let current := if c = 32 then none else some c
        let intent := if r = 32 then Intent.inspect else Intent.released r
        let kind := match WorkspaceCloseProposal.decide v current intent with
          | .hidden => "not_visible"
          | .blocked => "blocked"
          | .needsRelease _ => "requires_consumer_release"
          | .stale => "stale_binding"
          | .proposed _ => "proposed"
        rows := rows.push kind
  IO.FS.writeFile path (String.intercalate "\n" rows.toList)
