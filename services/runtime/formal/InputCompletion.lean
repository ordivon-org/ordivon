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

inductive Source (K : Type v) where
  | guaranteed
  | ifNonNull (input : K)
  | absent

variable {Field : Type u}
def requiredFor (base : Keys Key) (rule : Field → Source Key) (goal : Keys Field) : Keys Key :=
  fun k => base k ∨ ∃ f, goal f ∧ rule f = .ifNonNull k

def provides (rule : Field → Source Key) (nonNull : Keys Key) (f : Field) : Prop :=
  match rule f with
  | .guaranteed => True
  | .ifNonNull k => nonNull k
  | .absent => False

theorem lower_iff (base nonNull : Keys Key) (rule : Field → Source Key) (goal : Keys Field) :
    (Covers base nonNull ∧ Covers goal (provides rule nonNull)) ↔
    ((∀ f, goal f → rule f ≠ .absent) ∧ Covers (requiredFor base rule goal) nonNull) := by
  constructor
  · rintro ⟨hb, hg⟩
    constructor
    · intro f hf ha
      have h := hg f hf
      unfold provides at h
      rw [ha] at h
      exact h
    · rintro k (hk | ⟨f, hf, he⟩)
      · exact hb k hk
      · simpa [provides, he] using hg f hf
  · rintro ⟨valid, h⟩
    refine ⟨fun k hk => h k (.inl hk), ?_⟩
    intro f hf
    unfold provides
    cases e : rule f with
    | guaranteed => trivial
    | absent => exact (valid f hf e).elim
    | ifNonNull k => exact h k (.inr ⟨f, hf, e⟩)

theorem available_is_not_supplied :
    ∃ (rule : Unit → Source Unit) (goal : Keys Unit),
      Covers (requiredFor (fun _ => False) rule goal) (fun _ => True) ∧
      ¬ Covers goal (provides rule (fun _ => False)) :=
  ⟨fun _ => .ifNonNull (), fun _ => True, fun _ _ => trivial, fun h => h () trivial⟩

#print axioms lower_iff
#print axioms available_is_not_supplied
end InputCompletion
