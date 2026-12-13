import Std

namespace ManifestGoal

variable {Gate Branch Input Action : Type}

/-- A gate's declared prerequisites and the gate itself form its closure. -/
def Closure (reads : Gate → Input → Prop) (goals : Gate → Prop) : Sum Gate Input → Prop
  | .inl g => goals g
  | .inr i => ∃ g, goals g ∧ reads g i

-- In a manifest there are no proof-to-proof edges. Therefore the AND/OR
-- selector's closure quotient cannot lose a distinct set of gate identities.
theorem closureOrder (reads : Gate → Input → Prop) (a b : Gate → Prop) :
    (∀ r, Closure reads a r → Closure reads b r) ↔ (∀ g, a g → b g) := by
  constructor
  · exact fun h g => h (.inl g)
  · intro h r
    cases r with
    | inl g => exact h g
    | inr i =>
      rintro ⟨g, ha, hi⟩
      exact ⟨g, h g ha, hi⟩

-- The retained branches must cover each original one by a prerequisite subset.
-- Under this condition pruning preserves every monotone admissibility query.
theorem preservesAlternatives (offered kept : Branch → Prop) (need : Branch → Gate → Prop)
    (retained : ∀ b, kept b → offered b)
    (cover : ∀ b, offered b → ∃ k, kept k ∧ ∀ g, need k g → need b g)
    (available : Gate → Prop) :
    (∃ b, offered b ∧ ∀ g, need b g → available g) ↔
      (∃ k, kept k ∧ ∀ g, need k g → available g) := by
  constructor
  · rintro ⟨b, hb, usable⟩
    obtain ⟨k, hk, sub⟩ := cover b hb
    exact ⟨k, hk, fun g hg => usable g (sub g hg)⟩
  · rintro ⟨k, hk, usable⟩
    exact ⟨k, retained k hk, usable⟩

def Common (kept : Branch → Prop) (work : Branch → Action → Prop) (a : Action) :=
  ∀ b, kept b → work b a

-- Actions are atomic (reason, next action, reference) triples.
theorem reconstruct (kept : Branch → Prop) (work : Branch → Action → Prop)
    (b : Branch) (hb : kept b) (a : Action) [Decidable (Common kept work a)] :
    (Common kept work a ∨ (work b a ∧ ¬ Common kept work a)) ↔ work b a := by
  constructor
  · rintro (common | extra)
    · exact common b hb
    · exact extra.1
  · intro required
    by_cases shared : Common kept work a
    · exact Or.inl shared
    · exact Or.inr ⟨required, shared⟩

-- Any change outside a retained branch's declared read set leaves its local
-- trigger relation unchanged. This says nothing about proof or binding reuse.
def Trigger (reads : Gate → Input → Prop) (changed : Input → Prop) (g : Gate) (i : Input) :=
  reads g i ∧ changed i

theorem localTriggers (reads : Gate → Input → Prop) (before after : Input → Prop)
    (g : Gate) (same : ∀ i, reads g i → (before i ↔ after i)) :
    ∀ i, Trigger reads before g i ↔ Trigger reads after g i := by
  intro i
  constructor
  · exact fun h => ⟨h.1, (same i h.1).mp h.2⟩
  · exact fun h => ⟨h.1, (same i h.1).mpr h.2⟩

-- Each key identifies a section and object within one gate's bounded scope.
-- None denotes absence from that scope, without claiming global deletion.
def applyChanges {Key Value : Type} (old new : Key → Option Value)
    (reported : Key → Prop) [DecidablePred reported] (k : Key) : Option Value :=
  if reported k then new k else old k

-- A set of reported keys suffices for replay iff it covers every difference.
-- Taking the difference itself is therefore sufficient and inclusion-minimal.
theorem exactScopeChanges {Key Value : Type} (old new : Key → Option Value)
    (reported : Key → Prop) [DecidablePred reported] :
    applyChanges old new reported = new ↔ ∀ k, old k ≠ new k → reported k := by
  constructor
  · intro replay k different
    by_cases h : reported k
    · exact h
    · have eq := congrFun replay k
      simp [applyChanges, h] at eq
      exact False.elim (different eq)
  · intro cover
    funext k
    by_cases h : reported k
    · simp [applyChanges, h]
    · simp [applyChanges, h]
      exact Classical.byContradiction fun ne => h (cover k ne)

end ManifestGoal
