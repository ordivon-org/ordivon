universe u v
namespace InputCompletion
variable {Action : Type u} {Key : Type v}
abbrev Keys (K : Type v) := K → Prop
def Covers (need supply : Keys Key) := ∀ k, need k → supply k
def Unique (missing : Action → Keys Key) (a : Action) (supply : Keys Key) :=
  Covers (missing a) supply ∧ ∀ b, Covers (missing b) supply → b = a
def Minimal (missing : Action → Keys Key) (a : Action) :=
  ∀ b, Covers (missing b) (missing a) → Covers (missing a) (missing b)
def MinimalSupply (m : Action → Keys Key) (s : Keys Key) :=
  (∃ a, Covers (m a) s) ∧
    ∀ t, Covers t s → (∃ b, Covers (m b) t) → Covers s t

theorem minimal_supply_iff (m : Action → Keys Key) (s : Keys Key) :
    MinimalSupply m s ↔ ∃ a, Minimal m a ∧ Covers (m a) s ∧ Covers s (m a) := by
  constructor
  · rintro ⟨⟨a, ha⟩, least⟩
    refine ⟨a, ?_, ha, least _ ha ⟨a, fun _ h => h⟩⟩
    intro b hb k h
    exact least _ (fun x hx => ha x (hb x hx)) ⟨b, fun _ e => e⟩ k (ha k h)
  · rintro ⟨a, minimal, ha, hs⟩
    refine ⟨⟨a, ha⟩, ?_⟩
    rintro t ht ⟨b, hb⟩ k h
    exact hb k (minimal b (fun x hx => hs x (ht x (hb x hx))) k (hs k h))

theorem unique_iff (m : Action → Keys Key) (a : Action) :
    (∃ s, Unique m a s) ↔ (∀ b, Covers (m b) (m a) → b = a) := by
  constructor
  · rintro ⟨s, h, u⟩ b i
    exact u b (fun k e => h k (i k e))
  · exact fun u => ⟨m a, fun _ h => h, u⟩

theorem minimal_matches (m : Action → Keys Key) (a : Action) (h : Minimal m a) (b : Action) :
    Covers (m b) (m a) ↔ (∀ k, m b k ↔ m a k) := by
  constructor
  · exact fun i k => ⟨i k, h b i k⟩
  · exact fun same k => (same k).mp

theorem unchanged_tie (m : Action → Keys Key) (a b : Action) (hne : a ≠ b)
    (h : Covers (m b) (m a)) : ¬ ∃ s, Unique m a s := by
  exact fun witness => hne ((unique_iff m a).mp witness b h).symm

#print axioms minimal_supply_iff
#print axioms unique_iff
#print axioms minimal_matches
#print axioms unchanged_tie
end InputCompletion
