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

end ClaimSupport
