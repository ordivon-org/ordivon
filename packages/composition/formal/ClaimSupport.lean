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

section WorkPartition
variable {Node Work : Type}
variable (owner : Node → Work) (affected : Node → Prop)

def WorkImpact (work : Work) (node : Node) : Prop :=
  owner node = work ∧ affected node

theorem groupedImpactExact (node : Node) :
    (∃ work, WorkImpact owner affected work node) ↔ affected node := by
  constructor
  · rintro ⟨_, _, h⟩
    exact h
  · intro h
    exact ⟨owner node, rfl, h⟩

theorem groupedImpactUnique (first second : Work) (node : Node)
    (hfirst : WorkImpact owner affected first node)
    (hsecond : WorkImpact owner affected second node) : first = second :=
  hfirst.1.symm.trans hsecond.1

theorem groupedImpactCrossesBoundary (edge : Node → Node → Prop)
    (closed : ∀ x y, affected x → edge x y → affected y)
    (x y : Node) (h : WorkImpact owner affected (owner x) x)
    (step : edge x y) : WorkImpact owner affected (owner y) y :=
  ⟨rfl, closed x y h.2 step⟩

end WorkPartition

section NativeReference
variable {Ref : Type}
variable (present : Ref → Prop) (job artifact digest : Ref)
variable (completeBytes digestMatches : Prop)

def ArtifactBound : Prop :=
  present job ∧ present artifact ∧ present digest ∧ completeBytes ∧ digestMatches

theorem artifactBound_requires_complete
    (h : ArtifactBound present job artifact digest completeBytes digestMatches) :
    completeBytes ∧ digestMatches := h.2.2.2

theorem artifactBound_rejects_missing
    (missing : ¬ present job ∨ ¬ present artifact ∨ ¬ present digest) :
    ¬ ArtifactBound present job artifact digest completeBytes digestMatches := by
  intro h
  rcases missing with hj | ha | hd
  · exact hj h.1
  · exact ha h.2.1
  · exact hd h.2.2.1

theorem artifactBound_membership_extensional (other : Ref → Prop)
    (same : ∀ ref, present ref ↔ other ref) :
    ArtifactBound present job artifact digest completeBytes digestMatches ↔
      ArtifactBound other job artifact digest completeBytes digestMatches := by
  simp only [ArtifactBound, same]

theorem artifactBound_does_not_entail_consumer_dependency :
    ¬ (ArtifactBound (fun _ : Unit => True) () () () True True → False) := by
  intro h
  exact h ⟨trivial, trivial, trivial, trivial, trivial⟩

end NativeReference

end ClaimSupport
