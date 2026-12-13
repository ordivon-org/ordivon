import Std

namespace ClaimSupport

variable {Evidence Atom : Type}

inductive Derives (root : Evidence → Atom → Prop) (rules : Atom → List Atom → Prop)
    (active : Evidence → Prop) : Atom → Prop where
  | fact (e : Evidence) (a : Atom) (live : active e) (src : root e a) :
      Derives root rules active a
  | step (head : Atom) (body : List Atom) (alternative : rules head body)
      (ne : body ≠ []) (each : ∀ a ∈ body, Derives root rules active a) :
      Derives root rules active head

def Closed (rules : Atom → List Atom → Prop) (model : Atom → Prop) : Prop :=
  ∀ head body, rules head body → body ≠ [] → (∀ a ∈ body, model a) → model head

variable {root : Evidence → Atom → Prop} {rules : Atom → List Atom → Prop}
  {active : Evidence → Prop} {goal : Atom}

theorem allModels :
    Derives root rules active goal ↔
      ∀ model : Atom → Prop, (∀ e a, active e → root e a → model a) →
        Closed rules model → model goal := by
  constructor
  · intro proof model facts closed
    induction proof with
    | fact e a live src => exact facts e a live src
    | step head body alternative ne _ ih => exact closed head body alternative ne ih
  · intro entails
    exact entails (Derives root rules active) Derives.fact Derives.step

theorem retainedSupport {remaining : Evidence → Prop}
    (retained : ∀ e, active e → remaining e)
    (proof : Derives root rules active goal) : Derives root rules remaining goal := by
  apply allModels.mpr
  intro model facts closed
  exact allModels.mp proof model (fun e a live src => facts e a (retained e live) src) closed

theorem unfounded (region : Atom → Prop)
    (noRoot : ∀ e a, active e → root e a → ¬ region a)
    (noEntry : ∀ h b, rules h b → b ≠ [] → region h → ∃ a ∈ b, region a)
    (inside : region goal) : ¬ Derives root rules active goal := by
  intro proof
  have closed : Closed rules (fun a => ¬ region a) := by
    intro h b rule ne each member
    obtain ⟨a, premise, blocked⟩ := noEntry h b rule ne member
    exact each a premise blocked
  exact allModels.mp proof (fun a => ¬ region a) noRoot closed inside

theorem noEvidence (empty : ∀ e, ¬ active e) : ¬ Derives root rules active goal := by
  intro proof
  have closed : Closed rules (fun _ => False) := by
    intro _ body _ ne each
    cases body with
    | nil => exact ne rfl
    | cons a _ => exact each a (by simp)
  exact allModels.mp proof (fun _ => False) (fun e _ live _ => empty e live) closed

-- The shared-evidence fixture in test_claim_semantics.py, including the G/H cycle.
theorem sharedSupport (a b c : Prop) :
    (∀ p q g h : Prop, (a → p) → (c → p) → (b → q) → (c → q) →
      (p → q → g) → (h → g) → (g → h) → g) ↔ c ∨ (a ∧ b) := by
  constructor
  · intro entails
    refine entails (a ∨ c) (b ∨ c) (c ∨ (a ∧ b)) (c ∨ (a ∧ b))
      Or.inl Or.inr Or.inl Or.inr ?_ id id
    intro p q
    rcases p with ha | hc
    · rcases q with hb | hc
      · exact Or.inr ⟨ha, hb⟩
      · exact Or.inl hc
    · exact Or.inl hc
  · intro witness p q g h ap cp bq cq combine _ _
    rcases witness with hc | ⟨ha, hb⟩
    · exact combine (cp hc) (cq hc)
    · exact combine (ap ha) (bq hb)

-- The retained region is backward closed in both rule graphs.
-- Exact root and rule agreement there transports derivations in either direction.
theorem retainedDerives
    {root' : Evidence → Atom → Prop} {rules' : Atom → List Atom → Prop}
    (keep : Atom → Prop)
    (sameRoot : ∀ e a, keep a → (root e a ↔ root' e a))
    (sameRule : ∀ h b, keep h → (rules h b ↔ rules' h b))
    (closed : ∀ h b, keep h → rules h b → ∀ a ∈ b, keep a)
    (proof : Derives root rules active goal) :
    keep goal → Derives root' rules' active goal := by
  induction proof with
  | fact e a live src =>
    intro inside
    exact Derives.fact e a live ((sameRoot e a inside).mp src)
  | step h b alternative ne _ ih =>
    intro inside
    exact Derives.step h b ((sameRule h b inside).mp alternative) ne
      (fun a ha => ih a ha (closed h b inside alternative a ha))

theorem retainedRegionEquivalence
    {root' : Evidence → Atom → Prop} {rules' : Atom → List Atom → Prop}
    (keep : Atom → Prop)
    (sameRoot : ∀ e a, keep a → (root e a ↔ root' e a))
    (sameRule : ∀ h b, keep h → (rules h b ↔ rules' h b))
    (closed : ∀ h b, keep h → (rules h b ∨ rules' h b) → ∀ a ∈ b, keep a)
    (inside : keep goal) :
    Derives root rules active goal ↔ Derives root' rules' active goal := by
  constructor
  · intro proof
    exact retainedDerives keep sameRoot sameRule
      (fun h b kh r a ha => closed h b kh (Or.inl r) a ha) proof inside
  · intro proof
    exact retainedDerives keep
      (fun e a ka => (sameRoot e a ka).symm)
      (fun h b kh => (sameRule h b kh).symm)
      (fun h b kh r a ha => closed h b kh (Or.inr r) a ha) proof inside

section Readback
variable {R S A : Type}
variable (demanded : R → A → Option Bool)
variable (bound readOnly live : R × S → Prop)
variable (observed : R × S → A → Option Bool)
variable (r : R) (s : S) (a : A) (p : Bool)

-- Only explicit signed facts enter this cut. No cross-role rules.
def ReadSupport : Prop :=
  Derives
    (fun id (q : A × Bool) =>
      id = (r, s) ∧ bound id ∧ readOnly id ∧
      demanded r q.1 = some q.2 ∧ observed id q.1 = some q.2)
    (fun _ _ => False) live (a, p)

theorem readSupport_iff :
    ReadSupport demanded bound readOnly live observed r s a p ↔
      live (r, s) ∧ bound (r, s) ∧ readOnly (r, s) ∧
        demanded r a = some p ∧ observed (r, s) a = some p := by
  constructor
  · intro h
    unfold ReadSupport at h
    cases h with
    | fact id _ active src =>
      obtain ⟨rfl, rest⟩ := src
      exact ⟨active, rest⟩
    | step _ _ impossible _ _ => exact False.elim impossible
  · rintro ⟨active, rest⟩
    exact Derives.fact (r, s) (a, p) active ⟨rfl, rest⟩

theorem readSupport_isolated
    (live' : R × S → Prop) (observed' : R × S → A → Option Bool)
    (hl : live (r, s) ↔ live' (r, s))
    (ho : observed (r, s) a = observed' (r, s) a) :
    ReadSupport demanded bound readOnly live observed r s a p ↔
      ReadSupport demanded bound readOnly live' observed' r s a p := by
  rw [readSupport_iff, readSupport_iff, hl, ho]

theorem readSupport_rejects_undeclared (mismatch : demanded r a ≠ some p) :
    ¬ ReadSupport demanded bound readOnly live observed r s a p := by
  simp [readSupport_iff, mismatch]

theorem readSupport_revoked :
    ¬ ReadSupport demanded bound readOnly (fun id => live id ∧ id.2 ≠ s) observed r s a p := by
  simp [readSupport_iff]

end Readback

section ReadbackDelta
variable {R I O : Type} [DecidableEq I]
variable (qualify : I → O) (previous current : R → Option I)

-- None denotes unchanged; some none denotes removal, not retained support.
def roleDelta (r : R) : Option (Option O) :=
  if previous r = current r then none else some ((current r).map qualify)

def replayDelta (r : R) : Option O :=
  match roleDelta qualify previous current r with
  | none => (previous r).map qualify
  | some replacement => replacement

theorem delta_replay (r : R) :
    replayDelta qualify previous current r = (current r).map qualify := by
  by_cases h : previous r = current r
  · simp [replayDelta, roleDelta, h]
  · simp [replayDelta, roleDelta, h]

theorem delta_removed (r : R) (absent : current r = none) :
    replayDelta qualify previous current r = none := by
  rw [delta_replay, absent]
  rfl

theorem delta_retained (r : R) :
    roleDelta qualify previous current r = none ↔ previous r = current r := by
  by_cases h : previous r = current r <;> simp [roleDelta, h]

theorem delta_composition (next : R → Option I) (r : R) :
    replayDelta qualify previous next r = replayDelta qualify current next r := by
  rw [delta_replay, delta_replay]

end ReadbackDelta

end ClaimSupport
