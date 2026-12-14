-- Restricted R2.1 relational composition; not an installed-code refinement.
theorem r21_assume_guarantee_refinement {α : Type}
    (P Q : α → Prop) (h : ∀ x, P x → Q x)
    (x : α) (hp : P x) : Q x :=
  h x hp

theorem r21_seq_relation_monotone {α β γ : Type}
    (R R' : α → β → Prop) (S : β → γ → Prop)
    (h : ∀ x y, R' x y → R x y) :
    ∀ x z, (∃ y, R' x y ∧ S y z) → ∃ y, R x y ∧ S y z := by
  intro x z ⟨y, hr, hs⟩
  exact ⟨y, h x y hr, hs⟩


-- A task-scoped input/output profile of the canonical R2.1 contract.
-- No new universal calculus is introduced. Here the accepted-input
-- totality clause excludes the empty-relation/vacuous-safety failure.
namespace OrdivonR21

structure IOContract (α β : Type) where
  assume : α → Prop
  guarantee : α → β → Prop

def Implements {α β : Type} (C : IOContract α β)
    (behavior : α → β → Prop) : Prop :=
  (∀ x y, C.assume x → behavior x y → C.guarantee x y) ∧
  (∀ x, C.assume x → ∃ y, behavior x y)

def Refines {α β : Type}
    (new old : IOContract α β) : Prop :=
  (∀ x, old.assume x → new.assume x) ∧
  (∀ x y, old.assume x → new.guarantee x y → old.guarantee x y)

-- R2.1 behavioral contract semantics adopted from standard saturated
-- assume/guarantee algebra. The pair (x,y) denotes one *consumer-observable*
-- input/output behavior. Restricted to the SAME α and β: no port adapter,
-- effect projection or installed equivalence follows from type alignment.
def SaturatedGuarantee {α β : Type}
    (C : IOContract α β) (x : α) (y : β) : Prop :=
  ¬ C.assume x ∨ C.guarantee x y

-- Safety satisfaction and admissible-input totality are distinct R2.1
-- obligations. Saturation cannot make an output-free implementation total.
theorem safety_satisfaction_iff_saturated {α β : Type}
    (C : IOContract α β) (behavior : α → β → Prop)
    (decidableAssume : ∀ x, Decidable (C.assume x)) :
    (∀ x y, C.assume x → behavior x y → C.guarantee x y) ↔
    (∀ x y, behavior x y → SaturatedGuarantee C x y) := by
  constructor
  · intro h x y hBehavior
    letI : Decidable (C.assume x) := decidableAssume x
    by_cases hA : C.assume x
    · exact Or.inr (h x y hA hBehavior)
    · exact Or.inl hA
  · intro h x y hA hBehavior
    rcases h x y hBehavior with hNot | hG
    · exact False.elim (hNot hA)
    · exact hG

-- R2.1 Refines is precisely the same-port saturated contract preorder.
-- This theorem connects the existing executable formal carrier to the
-- project's canonical contract algebra, not to any external real consumer.
theorem refinement_iff_saturated_guarantee {α β : Type}
    (new old : IOContract α β)
    (decidableOldAssume : ∀ x, Decidable (old.assume x)) :
    Refines new old ↔
      (∀ x, old.assume x → new.assume x) ∧
      (∀ x y, SaturatedGuarantee new x y →
        SaturatedGuarantee old x y) := by
  constructor
  · intro h
    constructor
    · exact h.1
    · intro x y hSat
      letI : Decidable (old.assume x) := decidableOldAssume x
      by_cases hOld : old.assume x
      · rcases hSat with hNotNew | hGNew
        · exact False.elim (hNotNew (h.1 x hOld))
        · exact Or.inr (h.2 x y hOld hGNew)
      · exact Or.inl hOld
  · intro h
    constructor
    · exact h.1
    · intro x y hOld hGNew
      rcases h.2 x y (Or.inr hGNew) with hNotOld | hGOld
      · exact False.elim (hNotOld hOld)
      · exact hGOld

-- Negative finite witness: the new component accepts only true whereas
-- the old consumer may send false. Equal output guarantees cannot rescue
-- an implementation that excludes a previously admitted input.
theorem narrowed_assumptions_cannot_substitute :
    ∃ (old new : IOContract Bool Unit),
      (∀ x y, new.guarantee x y ↔ old.guarantee x y) ∧
      ¬ Refines new old := by
  let old : IOContract Bool Unit := {
    assume := fun _ => True
    guarantee := fun _ _ => True
  }
  let new : IOContract Bool Unit := {
    assume := fun value => value = true
    guarantee := fun _ _ => True
  }
  refine ⟨old, new, ?_, ?_⟩
  · intro _ _
    exact Iff.rfl
  · intro hRef
    have hNarrow : (false : Bool) = true := hRef.1 false True.intro
    cases hNarrow

theorem refinement_preserves_implementation {α β : Type}
    (new old : IOContract α β) (behavior : α → β → Prop)
    (hImpl : Implements new behavior) (hRef : Refines new old) :
    Implements old behavior := by
  constructor
  · intro x y hOldA hBehavior
    have hNewA : new.assume x := hRef.1 x hOldA
    exact hRef.2 x y hOldA (hImpl.1 x y hNewA hBehavior)
  · intro x hOldA
    exact hImpl.2 x (hRef.1 x hOldA)

-- The negative case is mechanically PROVED, not merely hand-waved:
-- a purely safety-based requirement would accept a component with no output.
theorem vacuous_safety_is_not_total :
    ∃ (R : Unit → Unit → Prop),
      (∀ x y, R x y → True) ∧ ¬ (∀ x, ∃ y, R x y) := by
  refine ⟨(fun _ _ => False), ?_, ?_⟩
  · intro _ _ h
    exact False.elim h
  · intro h
    exact (h ()).elim (fun _ hf => hf)


-- Existing R2.1 contracts compose only when the first component's
-- output guarantee discharges the second component's input assumption.
-- This is a standard assume–guarantee compatibility obligation.
def sequentialContract {α β γ : Type}
    (first : IOContract α β) (second : IOContract β γ) :
    IOContract α γ where
  assume := first.assume
  guarantee := fun x z =>
    ∃ y, first.guarantee x y ∧ second.guarantee y z

def sequentialBehavior {α β γ : Type}
    (R : α → β → Prop) (S : β → γ → Prop) : α → γ → Prop :=
  fun x z => ∃ y, R x y ∧ S y z

theorem sequential_implements_if_compatible {α β γ : Type}
    (first : IOContract α β) (second : IOContract β γ)
    (R : α → β → Prop) (S : β → γ → Prop)
    (hFirst : Implements first R) (hSecond : Implements second S)
    (compatible : ∀ x y, first.assume x →
      first.guarantee x y → second.assume y) :
    Implements (sequentialContract first second)
      (sequentialBehavior R S) := by
  constructor
  · intro x z hA ⟨y, hR, hS⟩
    have hG1 := hFirst.1 x y hA hR
    exact ⟨y, hG1, hSecond.1 y z (compatible x y hA hG1) hS⟩
  · intro x hA
    obtain ⟨y, hR⟩ := hFirst.2 x hA
    have hG1 := hFirst.1 x y hA hR
    obtain ⟨z, hS⟩ := hSecond.2 y (compatible x y hA hG1)
    exact ⟨z, y, hR, hS⟩

-- R2.1 refinement is a preorder at the same exposed ports.  Replacing a
-- component along this relation is meaningful only under the old consumer's
-- assumptions; this is not a proof of installed source or external effects.
theorem refines_refl {α β : Type} (C : IOContract α β) :
    Refines C C := by
  constructor
  · intro x h
    exact h
  · intro x y _ h
    exact h

theorem refines_trans {α β : Type}
    (new intermediate old : IOContract α β)
    (hNI : Refines new intermediate)
    (hIO : Refines intermediate old) :
    Refines new old := by
  constructor
  · intro x hOld
    exact hNI.1 x (hIO.1 x hOld)
  · intro x y hOld hNew
    have hIntermediateA := hIO.1 x hOld
    have hIntermediateG := hNI.2 x y hIntermediateA hNew
    exact hIO.2 x y hOld hIntermediateG

-- The middle wire is a *real contract boundary*: a new first module may
-- emit values outside the old second module's admitted input domain.
-- Independent refinement of each factor is insufficient. The exact side
-- condition below discharges that missing consumer assumption.
theorem sequential_refines_if_intermediate_admissible
    {α β γ : Type}
    (firstNew firstOld : IOContract α β)
    (secondNew secondOld : IOContract β γ)
    (hFirst : Refines firstNew firstOld)
    (hSecond : Refines secondNew secondOld)
    (hIntermediate : ∀ x y,
      firstOld.assume x →
      firstNew.guarantee x y →
      secondOld.assume y) :
    Refines
      (sequentialContract firstNew secondNew)
      (sequentialContract firstOld secondOld) := by
  constructor
  · intro x hOld
    exact hFirst.1 x hOld
  · intro x z hOld ⟨y, hNewFirst, hNewSecond⟩
    have hOldFirst := hFirst.2 x y hOld hNewFirst
    have hOldMiddle := hIntermediate x y hOld hNewFirst
    have hOldSecond := hSecond.2 y z hOldMiddle hNewSecond
    exact ⟨y, hOldFirst, hOldSecond⟩

-- Constructive CEGAR witness: the first component only emits true, while
-- the old second consumer admits false. The new second component accepts
-- both but weakens the guarantee at true. Both LOCAL refinements pass;
-- their UNGUARDED sequential substitution nevertheless fails.
theorem local_refinements_do_not_imply_unconditional_sequential_refinement :
    ∃ (firstNew firstOld : IOContract Unit Bool)
      (secondNew secondOld : IOContract Bool Unit),
      Refines firstNew firstOld ∧
      Refines secondNew secondOld ∧
      ¬ Refines
        (sequentialContract firstNew secondNew)
        (sequentialContract firstOld secondOld) := by
  let first : IOContract Unit Bool := {
    assume := fun _ => True
    guarantee := fun _ output => output = true
  }
  let secondOld : IOContract Bool Unit := {
    assume := fun input => input = false
    guarantee := fun input _ => input = false
  }
  let secondNew : IOContract Bool Unit := {
    assume := fun _ => True
    guarantee := fun _ _ => True
  }
  refine ⟨first, first, secondNew, secondOld, ?_, ?_, ?_⟩
  · exact refines_refl first
  · constructor
    · intro _ _
      trivial
    · intro input _ _ _
      trivial
  · intro hComposite
    have hAccepted := hComposite.2 () () True.intro
      (show (sequentialContract first secondNew).guarantee () () from
        ⟨true, rfl, True.intro⟩)
    obtain ⟨middle, hFirst, hSecond⟩ := hAccepted
    have hTrue : middle = true := hFirst
    have hFalse : middle = false := hSecond
    cases middle <;> simp_all

#print axioms refines_refl
#print axioms refines_trans
#print axioms sequential_refines_if_intermediate_admissible
#print axioms local_refinements_do_not_imply_unconditional_sequential_refinement


-- Standard saturated assume-guarantee *parallel CONTRACT ALGEBRA*.
-- This is a lifted common-behavior universe B, represented by the EXISTING
-- IOContract B Unit; a B value is the whole observation, not merely an
-- input port. No second contract schema or executable synchronization claim.
def tensorGuarantee {B : Type} (C D : IOContract B Unit) (b : B) : Prop :=
  SaturatedGuarantee C b () ∧ SaturatedGuarantee D b ()

def tensorContract {B : Type} (C D : IOContract B Unit) :
    IOContract B Unit where
  assume := fun b =>
    (C.assume b ∧ D.assume b) ∨ ¬ tensorGuarantee C D b
  guarantee := fun b _ => tensorGuarantee C D b

-- The extra negative-guarantee assumption is ESSENTIAL: it ensures that
-- saturation of the composite is exactly conjunction of saturations.
theorem tensor_saturation_exact {B : Type}
    (C D : IOContract B Unit) (b : B) :
    SaturatedGuarantee (tensorContract C D) b () ↔
      tensorGuarantee C D b := by
  classical
  change (¬ ((C.assume b ∧ D.assume b) ∨
    ¬ tensorGuarantee C D b) ∨ tensorGuarantee C D b) ↔
      tensorGuarantee C D b
  constructor
  · intro h
    rcases h with hNotA | hG
    · exact Classical.byContradiction (fun hNotG =>
        hNotA (Or.inr hNotG))
    · exact hG
  · intro hG
    exact Or.inr hG

theorem refinement_preserves_saturated_guarantee {α β : Type}
    (new old : IOContract α β) (hRef : Refines new old)
    (x : α) (y : β) :
    SaturatedGuarantee new x y →
      SaturatedGuarantee old x y := by
  classical
  intro hNew
  by_cases hOld : old.assume x
  · rcases hNew with hNotNew | hNewG
    · exact False.elim (hNotNew (hRef.1 x hOld))
    · exact Or.inr (hRef.2 x y hOld hNewG)
  · exact Or.inl hOld

-- Local component refinement is monotone for this SAME-BEHAVIOR contract
-- operation. This DOES NOT prove installed concurrent composition, I/O
-- synchronization, hiding, effect interleavings or reactive realizability.
theorem tensor_refinement_monotone {B : Type}
    (Cnew Cold Dnew Dold : IOContract B Unit)
    (hC : Refines Cnew Cold)
    (hD : Refines Dnew Dold) :
    Refines (tensorContract Cnew Dnew)
      (tensorContract Cold Dold) := by
  have preserve (b : B) :
      tensorGuarantee Cnew Dnew b →
        tensorGuarantee Cold Dold b := by
    intro hG
    exact ⟨refinement_preserves_saturated_guarantee Cnew Cold hC b () hG.1,
      refinement_preserves_saturated_guarantee Dnew Dold hD b () hG.2⟩
  constructor
  · intro b hOld
    change (Cold.assume b ∧ Dold.assume b) ∨
      ¬ tensorGuarantee Cold Dold b at hOld
    rcases hOld with hBoth | hNotG
    · exact Or.inl ⟨hC.1 b hBoth.1, hD.1 b hBoth.2⟩
    · exact Or.inr (fun hNewG => hNotG (preserve b hNewG))
  · intro b y _ hNewG
    cases y
    exact preserve b hNewG

-- A real Bool-sized countermodel: replacing saturated tensor with naive
-- (A1 ∧ A2, G1 ∧ G2) falsely permits an observable behavior when one
-- component rejects it under its own legal assumption.
theorem naive_parallel_conjunction_is_not_tensor :
    ∃ (C D : IOContract Unit Unit),
      SaturatedGuarantee
        { assume := fun b => C.assume b ∧ D.assume b
          guarantee := fun b y => C.guarantee b y ∧ D.guarantee b y }
        () () ∧
      ¬ SaturatedGuarantee (tensorContract C D) () () := by
  let C : IOContract Unit Unit := {
    assume := fun _ => False
    guarantee := fun _ _ => False
  }
  let D : IOContract Unit Unit := {
    assume := fun _ => True
    guarantee := fun _ _ => False
  }
  refine ⟨C, D, ?_, ?_⟩
  · exact Or.inl (fun h => h.1)
  · intro h
    have hG := (tensor_saturation_exact C D ()).mp h
    simp [tensorGuarantee, SaturatedGuarantee, D] at hG

#print axioms tensor_saturation_exact
#print axioms refinement_preserves_saturated_guarantee
#print axioms tensor_refinement_monotone
#print axioms naive_parallel_conjunction_is_not_tensor


-- Representation boundary: IOContract B Unit represents FULL-BEHAVIOR
-- saturated algebra, but existing Implements treats B as ENVIRONMENT INPUT.
-- An algebraic tensor is NOT automatically executable implementation evidence.
theorem tensor_io_implementation_iff_universal_saturation {B : Type}
    (C D : IOContract B Unit) :
    (∃ behavior : B → Unit → Prop,
      Implements (tensorContract C D) behavior) ↔
      (∀ b, tensorGuarantee C D b) := by
  constructor
  · intro ⟨behavior, hImpl⟩ b
    classical
    by_cases hSat : tensorGuarantee C D b
    · exact hSat
    · have hAssume : (tensorContract C D).assume b :=
        Or.inr hSat
      obtain ⟨u, hBehavior⟩ := hImpl.2 b hAssume
      cases u
      exact False.elim (hSat (hImpl.1 b () hAssume hBehavior))
  · intro hSat
    refine ⟨(fun _ _ => True), ?_⟩
    constructor
    · intro b u _ _
      cases u
      exact hSat b
    · intro _ _
      exact ⟨(), True.intro⟩

-- Concrete finite falsifier: a well-defined saturated tensor has an
-- excluded behavior; its naive B-input implementation must fail totality.
-- This is a projection mismatch, not general contract unrealizability.
theorem algebraic_tensor_does_not_imply_io_implementation :
    ∃ (C D : IOContract Unit Unit),
      ¬ (∃ behavior : Unit → Unit → Prop,
          Implements (tensorContract C D) behavior) := by
  let C : IOContract Unit Unit := {
    assume := fun _ => False
    guarantee := fun _ _ => False
  }
  let D : IOContract Unit Unit := {
    assume := fun _ => True
    guarantee := fun _ _ => False
  }
  refine ⟨C, D, ?_⟩
  intro hExists
  have hUniversal :=
    (tensor_io_implementation_iff_universal_saturation C D).mp hExists
  have hSat := hUniversal ()
  simp [tensorGuarantee, SaturatedGuarantee, D] at hSat

#print axioms tensor_io_implementation_iff_universal_saturation
#print axioms algebraic_tensor_does_not_imply_io_implementation


-- Real H04 identity boundary, stated as a pure finite-state refinement
-- obligation. These labels are ABSTRACT Nat names, not runtime identity
-- strings. The Python source and effects need separate owner-native tests.
structure NativeOperationBinding where
  nativeId : Nat
  operationRef : Nat
  requestId : Nat
  deriving DecidableEq

def BindingCompatible (a b : NativeOperationBinding) : Prop :=
  (a.nativeId = b.nativeId ↔ a.operationRef = b.operationRef) ∧
  (a.nativeId = b.nativeId ↔ a.requestId = b.requestId)

def BindingHistoryCoherent (history : List NativeOperationBinding) : Prop :=
  ∀ a ∈ history, ∀ b ∈ history, BindingCompatible a b

theorem binding_compatible_refl (a : NativeOperationBinding) :
    BindingCompatible a a := by
  constructor
  · constructor <;> intro _ <;> rfl
  · constructor <;> intro _ <;> rfl

theorem binding_compatible_symm (a b : NativeOperationBinding)
    (h : BindingCompatible a b) : BindingCompatible b a := by
  constructor
  · constructor
    · intro hNative
      exact (h.1.mp hNative.symm).symm
    · intro hOperation
      exact (h.1.mpr hOperation.symm).symm
  · constructor
    · intro hNative
      exact (h.2.mp hNative.symm).symm
    · intro hRequest
      exact (h.2.mpr hRequest.symm).symm

-- A newly admitted owner receipt preserves every previously admitted
-- binding in each of the three directions (native, operation, request).
theorem admitted_binding_preserves_coherence
    (old : List NativeOperationBinding) (candidate : NativeOperationBinding)
    (hOld : BindingHistoryCoherent old)
    (hAdmit : ∀ prior ∈ old, BindingCompatible candidate prior) :
    BindingHistoryCoherent (candidate :: old) := by
  intro a ha b hb
  simp only [List.mem_cons] at ha hb
  rcases ha with ha | ha
  · subst a
    rcases hb with hb | hb
    · subst b
      exact binding_compatible_refl candidate
    · exact hAdmit b hb
  · rcases hb with hb | hb
    · subst b
      exact binding_compatible_symm candidate a (hAdmit a ha)
    · exact hOld a ha b hb

-- Without admission checking, the same native ID can be given a new
-- request ID; the next accepted-state invariant fails (finite countermodel).
theorem unguarded_native_request_rebinding_breaks_coherence :
    ∃ (old fresh : NativeOperationBinding),
      old.nativeId = fresh.nativeId ∧
      ¬ BindingHistoryCoherent [fresh, old] := by
  refine ⟨⟨0, 0, 0⟩, ⟨0, 0, 1⟩, rfl, ?_⟩
  intro hHistory
  have hPair := hHistory ⟨0, 0, 1⟩ (by simp) ⟨0, 0, 0⟩ (by simp)
  have hRequest : (1 : Nat) = 0 := hPair.2.1 rfl
  contradiction

#print axioms admitted_binding_preserves_coherence
#print axioms unguarded_native_request_rebinding_breaks_coherence


-- Nonvacuity: two implementations can each satisfy their own contracts,
-- yet their sequential composition is not total when assumptions conflict.
theorem incompatible_components_are_not_composable :
    ∃ (first : IOContract Unit Bool) (second : IOContract Bool Unit)
      (R : Unit → Bool → Prop) (S : Bool → Unit → Prop),
      Implements first R ∧ Implements second S ∧
      ¬ Implements (sequentialContract first second)
          (sequentialBehavior R S) := by
  let first : IOContract Unit Bool := {
    assume := fun _ => True
    guarantee := fun _ b => b = true
  }
  let second : IOContract Bool Unit := {
    assume := fun b => b = false
    guarantee := fun _ _ => True
  }
  let R : Unit → Bool → Prop := fun _ b => b = true
  let S : Bool → Unit → Prop := fun b _ => b = false
  refine ⟨first, second, R, S, ?_, ?_, ?_⟩
  · constructor
    · intro _ _ _ h
      exact h
    · intro _ _
      exact ⟨true, rfl⟩
  · constructor
    · intro _ _ _ _
      trivial
    · intro b hb
      exact ⟨(), hb⟩
  · intro h
    obtain ⟨_, y, hR, hS⟩ := h.2 () trivial
    have ht : y = true := hR
    have hf : y = false := hS
    simp [ht] at hf


-- Proof/readset incrementality is a *conditional* theorem. The proposition
-- depends only on a projection if equal projections make its truth invariant.
-- This obligation is not established merely by Git object identity.
def DependsOnlyOn {α ρ : Type} (readset : α → ρ)
    (goal : α → Prop) : Prop :=
  ∀ before after, readset before = readset after →
    (goal before ↔ goal after)

theorem reuse_if_readset_covers_goal {α ρ : Type}
    (readset : α → ρ) (goal : α → Prop)
    (hClosed : DependsOnlyOn readset goal)
    (before after : α)
    (hSame : readset before = readset after)
    (hVerified : goal before) : goal after :=
  (hClosed before after hSame).mp hVerified

-- Adding a needed dependency to the readset cannot weaken soundness.
-- The reverse (discarding dependencies) is NOT generally valid.
theorem extending_qualified_readset_preserves_soundness {α ρ δ : Type}
    (readset : α → ρ) (extra : α → δ) (goal : α → Prop)
    (hClosed : DependsOnlyOn readset goal) :
    DependsOnlyOn (fun x => (readset x, extra x)) goal := by
  intro before after hPair
  exact hClosed before after (congrArg Prod.fst hPair)

-- Concrete independent counterexample: the immutable *source* input agrees
-- while an environmental assumption (including a dynamic consumer, plugin,
-- permission or installed dependency) changes, reversing a required goal.
structure SourceEnvironment (σ ε : Type) where
  source : σ
  environment : ε

def environmentGoal (s : SourceEnvironment Unit Bool) : Prop :=
  s.environment = true

theorem source_only_readset_is_not_complete :
    ¬ DependsOnlyOn
      (fun s : SourceEnvironment Unit Bool => s.source)
      environmentGoal := by
  intro hClosed
  have hOld : environmentGoal ⟨(), true⟩ := rfl
  have hNew : environmentGoal ⟨(), false⟩ :=
    (hClosed ⟨(), true⟩ ⟨(), false⟩ rfl).mp hOld
  simp [environmentGoal] at hNew

-- In this bounded two-field model, an explicit source+environment readset
-- is complete for this goal. This is NOT a proof of real-world dependency
-- closure, toolchain identity, installed currentness or actual code refinement.
theorem source_and_environment_readset_is_complete :
    DependsOnlyOn
      (fun s : SourceEnvironment Unit Bool => (s.source, s.environment))
      environmentGoal := by
  intro before after hInput
  have hEnv : before.environment = after.environment := by
    simpa only using (congrArg Prod.snd hInput)
  change (before.environment = true ↔ after.environment = true)
  constructor
  · intro hBefore
    rw [← hEnv]
    exact hBefore
  · intro hAfter
    rw [hEnv]
    exact hAfter

end OrdivonR21

-- Incremental reasoning requires a CLOSED actual dependency scope, not an
-- Owner label, source-path lookup, unchanged Git blob, or a caller's guess.
-- This is a conditional frame rule for pure, deterministic observations.
-- Real effectful/non-deterministic systems need a separately proved trace
-- and environment refinement satisfying the explicit extensional premise.
namespace OrdivonR21

def DependencyClosed {δ : Type}
    (declared actual : δ → Prop) : Prop :=
  ∀ d, actual d → declared d

def StableWithin {δ β : Type}
    (declared : δ → Prop) (before after : δ → β) : Prop :=
  ∀ d, declared d → before d = after d

def ObservableDependsOnlyOn {δ β γ : Type}
    (actual : δ → Prop) (observable : (δ → β) → γ) : Prop :=
  ∀ before after,
    (∀ d, actual d → before d = after d) →
    observable before = observable after

-- A sound frame conclusion is available ONLY after independently justifying
-- each premise, including the closure and the implementation's dependency
-- extensionality. No Agent or Repo Owner identity occurs in the theorem.
theorem closed_dependency_frame {δ β γ : Type}
    (declared actual : δ → Prop)
    (before after : δ → β) (observable : (δ → β) → γ)
    (hClosed : DependencyClosed declared actual)
    (hStable : StableWithin declared before after)
    (hObserves : ObservableDependsOnlyOn actual observable) :
    observable before = observable after := by
  apply hObserves before after
  intro d hActual
  exact hStable d (hClosed d hActual)

-- Counterexample: both source states coincide at EVERY declared dependency,
-- but a hidden (real) dependency differs, and an actual observable changes.
-- Therefore "declared scope unchanged" alone cannot justify a reuse PASS.
theorem unlisted_dependency_breaks_frame :
    ∃ (declared actual : Bool → Prop)
      (before after : Bool → Bool)
      (observable : (Bool → Bool) → Bool),
      StableWithin declared before after ∧
      ObservableDependsOnlyOn actual observable ∧
      ¬ DependencyClosed declared actual ∧
      observable before ≠ observable after := by
  refine ⟨(fun d => d = false), (fun d => d = true),
    (fun _ => false), (fun d => d),
    (fun values => values true), ?_, ?_, ?_, ?_⟩
  · intro d hd
    cases d with
    | false => rfl
    | true => cases hd
  · intro old new hSame
    exact hSame true rfl
  · intro hClosed
    have hImpossible : true = false := hClosed true rfl
    cases hImpossible
  · decide

-- A SOURCE/API-only equivalence cannot justify LEGO replacement when
-- environment-visible effects or authority outcomes differ.  This theorem
-- instantiates the existing IOContract with (public output, observable effect)
-- rather than creating another module calculus or assuming an Agent Owner.
-- The candidates are total and have identical public output projections.
theorem equal_public_outputs_do_not_prove_effect_substitution :
    ∃ (spec : IOContract Unit (Unit × Bool))
      (original candidate : Unit → (Unit × Bool) → Prop),
      Implements spec original ∧
      (∀ inp out,
        (∃ effect : Bool, original inp (out, effect)) ↔
        (∃ effect : Bool, candidate inp (out, effect))) ∧
      ¬ Implements spec candidate := by
  let spec : IOContract Unit (Unit × Bool) := {
    assume := fun _ => True
    guarantee := fun _ result => result.2 = false
  }
  let original : Unit → (Unit × Bool) → Prop :=
    fun _ result => result.2 = false
  let candidate : Unit → (Unit × Bool) → Prop :=
    fun _ result => result.2 = true
  refine ⟨spec, original, candidate, ?_, ?_, ?_⟩
  · constructor
    · intro _ result _ hOriginal
      exact hOriginal
    · intro _ _
      exact ⟨((), false), rfl⟩
  · intro inp out
    constructor
    · intro _
      exact ⟨true, rfl⟩
    · intro _
      exact ⟨false, rfl⟩
  · intro hCandidate
    have hContradiction : true = false :=
      hCandidate.1 () ((), true) True.intro rfl
    cases hContradiction

-- This countermodel disproves the inference
-- "same public I/O projection => effect/authority-preserving replacement".
-- It does NOT assert that any particular Gateway or Runtime implementation
-- violates its contract: that requires separate model-to-code refinement.

end OrdivonR21

#print axioms OrdivonR21.closed_dependency_frame
#print axioms OrdivonR21.unlisted_dependency_breaks_frame

-- The source-only Agent transport projection can OMIT only declared misses.
-- This small standard List.filter law is separate from dependency-frame
-- soundness: it is NOT permission to reuse an implementation proof.
namespace OrdivonR21

inductive SourceImpactStanding where
  | noDeclaredHit
  | unknown
  | recheckRequired
  | changed
  deriving DecidableEq, Repr

def CompactImpact (rows : List SourceImpactStanding) :
    List SourceImpactStanding :=
  rows.filter (fun standing => standing != .noDeclaredHit)

theorem agent_impact_preserves_nontrivial_standings
    (rows : List SourceImpactStanding) (standing : SourceImpactStanding) :
    standing ∈ CompactImpact rows ↔
      standing ∈ rows ∧ standing ≠ .noDeclaredHit := by
  simp [CompactImpact]

theorem agent_impact_cannot_hide_unknown
    (rows : List SourceImpactStanding)
    (h : SourceImpactStanding.unknown ∈ rows) :
    SourceImpactStanding.unknown ∈ CompactImpact rows := by
  exact (agent_impact_preserves_nontrivial_standings rows
    .unknown).2 ⟨h, by decide⟩

theorem agent_impact_cannot_hide_recheck
    (rows : List SourceImpactStanding)
    (h : SourceImpactStanding.recheckRequired ∈ rows) :
    SourceImpactStanding.recheckRequired ∈ CompactImpact rows := by
  exact (agent_impact_preserves_nontrivial_standings rows
    .recheckRequired).2 ⟨h, by decide⟩

theorem agent_impact_excludes_declared_misses
    (rows : List SourceImpactStanding) :
    SourceImpactStanding.noDeclaredHit ∉ CompactImpact rows := by
  intro h
  exact ((agent_impact_preserves_nontrivial_standings rows
    .noDeclaredHit).1 h).2 rfl

end OrdivonR21

#print axioms OrdivonR21.agent_impact_preserves_nontrivial_standings
#print axioms OrdivonR21.agent_impact_cannot_hide_unknown
#print axioms OrdivonR21.agent_impact_cannot_hide_recheck
#print axioms OrdivonR21.agent_impact_excludes_declared_misses

#print axioms OrdivonR21.reuse_if_readset_covers_goal
#print axioms OrdivonR21.extending_qualified_readset_preserves_soundness

-- R2.1 incremental selector's task-local *priority* semantics.
-- This is deliberately separate from the real Python worklist: theorem
-- validity does not establish Python implementation refinement.
-- A rank is one of 0=REUSE_CANDIDATE, 1=UNKNOWN, 2=RECHECK_REQUIRED.
-- Dependency edges point from consumer to prerequisite.
namespace OrdivonR21.PriorityClosure

universe u
variable {Node : Type u}

inductive Demand (base : Node → Nat)
    (edges : Node → Node → Prop) : Node → Nat → Prop where
  | seed {node threshold} (h : threshold ≤ base node) :
      Demand base edges node threshold
  | consumer {node prerequisite threshold}
      (edge : edges node prerequisite)
      (need : Demand base edges prerequisite threshold) :
      Demand base edges node threshold

-- Every derived priority must be below ANY proposed post-state assignment
-- satisfying the seed and consumer-edge obligations; therefore no smaller
-- closed status assignment can discard a justified change/unknown.
theorem least_closed_priority
    (base : Node → Nat) (edges : Node → Node → Prop)
    (candidate : Node → Nat)
    (seedBound : ∀ node, base node ≤ candidate node)
    (edgeBound : ∀ node prerequisite,
      edges node prerequisite →
      candidate prerequisite ≤ candidate node)
    {node threshold} (proof : Demand base edges node threshold) :
    threshold ≤ candidate node := by
  induction proof with
  | seed h =>
      exact Nat.le_trans h (seedBound _)
  | consumer edge _ ih =>
      exact Nat.le_trans ih (edgeBound _ _ edge)

-- The inductive closure is the *least* relation containing the local seeds
-- and closed under the existing directed consumer/prerequisite relation.
theorem demand_least_inductive_closure
    (base : Node → Nat) (edges : Node → Node → Prop)
    (closed : Node → Nat → Prop)
    (seed : ∀ node threshold, threshold ≤ base node → closed node threshold)
    (step : ∀ node prerequisite threshold,
      edges node prerequisite →
      closed prerequisite threshold → closed node threshold)
    {node threshold} (proof : Demand base edges node threshold) :
    closed node threshold := by
  induction proof with
  | seed h => exact seed _ _ h
  | consumer edge _ ih => exact step _ _ _ edge ih

-- More local evidence or additional consumer edges may raise, never lower,
-- the mathematical demand closure. In particular RECHECK(2) dominates
-- UNKNOWN(1) independent of queue ordering.
theorem demand_monotone
    (before after : Node → Nat)
    (oldEdges newEdges : Node → Node → Prop)
    (moreSeeds : ∀ node, before node ≤ after node)
    (moreEdges : ∀ node prerequisite,
      oldEdges node prerequisite → newEdges node prerequisite)
    {node threshold}
    (proof : Demand before oldEdges node threshold) :
    Demand after newEdges node threshold := by
  induction proof with
  | seed h =>
      exact Demand.seed (Nat.le_trans h (moreSeeds _))
  | consumer edge _ ih =>
      exact Demand.consumer (moreEdges _ _ edge) ih

-- A priority-2 change also witnesses priority-1; the selector's explicit
-- RECHECK > UNKNOWN decision must keep the stronger established demand.
theorem demand_is_downward_closed
    (base : Node → Nat) (edges : Node → Node → Prop)
    {node high low} (hThreshold : low ≤ high)
    (proof : Demand base edges node high) :
    Demand base edges node low := by
  induction proof with
  | seed h =>
      exact Demand.seed (Nat.le_trans hThreshold h)
  | consumer edge _ ih =>
      exact Demand.consumer edge (ih hThreshold)

def RecheckDemand (base : Node → Nat)
    (edges : Node → Node → Prop) (node : Node) : Prop :=
  Demand base edges node 2

def UnknownOnlyDemand (base : Node → Nat)
    (edges : Node → Node → Prop) (node : Node) : Prop :=
  Demand base edges node 1 ∧ ¬ RecheckDemand base edges node

def ReuseCandidateDemand (base : Node → Nat)
    (edges : Node → Node → Prop) (node : Node) : Prop :=
  ¬ Demand base edges node 1 ∧ ¬ RecheckDemand base edges node

theorem recheck_supersedes_unknown
    (base : Node → Nat) (edges : Node → Node → Prop)
    {node} (h : RecheckDemand base edges node) :
    Demand base edges node 1 ∧ ¬ UnknownOnlyDemand base edges node := by
  constructor
  · exact demand_is_downward_closed base edges (by decide) h
  · intro hUnknown
    exact hUnknown.2 h

theorem unknown_only_not_reuse
    (base : Node → Nat) (edges : Node → Node → Prop)
    {node} (h : UnknownOnlyDemand base edges node) :
    ¬ ReuseCandidateDemand base edges node := by
  intro hReuse
  exact hReuse.1 h.1

-- A claimed owner/agent approval has no input to Demand or its closure.
-- It is a mathematical *candidate* selector, never a proof-reuse certificate.
end OrdivonR21.PriorityClosure

#print axioms OrdivonR21.PriorityClosure.least_closed_priority
#print axioms OrdivonR21.PriorityClosure.demand_least_inductive_closure
#print axioms OrdivonR21.PriorityClosure.demand_monotone
#print axioms OrdivonR21.PriorityClosure.demand_is_downward_closed
#print axioms OrdivonR21.PriorityClosure.recheck_supersedes_unknown
#print axioms OrdivonR21.PriorityClosure.unknown_only_not_reuse


-- Task-local dependency impact calculus, separate from physical source/install truth.
-- The direction is prerequisite -> consumer: a changed prerequisite affects the
-- downstream consumer; unrelated components are not poisoned without a path.
-- This is a logical model of Composition.select_impacted_obligations, NOT a
-- mechanized refinement of its Python worklist, nor proof of readset closure.
namespace OrdivonR21

inductive ImpactReach {α : Type}
    (dependency : α → α → Prop) (roots : α → Prop) : α → Prop where
  | origin (x : α) : roots x → ImpactReach dependency roots x
  | successor (upstream downstream : α) :
      ImpactReach dependency roots upstream →
      dependency upstream downstream →
      ImpactReach dependency roots downstream

-- Sound scheduling must include every changed root and every downstream node.
theorem impact_includes_changed {α : Type}
    (dependency : α → α → Prop) (changed : α → Prop)
    (x : α) (h : changed x) :
    ImpactReach dependency changed x :=
  ImpactReach.origin x h

theorem impact_includes_consumer {α : Type}
    (dependency : α → α → Prop) (changed : α → Prop)
    (upstream downstream : α)
    (hu : ImpactReach dependency changed upstream)
    (hedge : dependency upstream downstream) :
    ImpactReach dependency changed downstream :=
  ImpactReach.successor upstream downstream hu hedge

-- Minimality: no smaller impact set can contain all roots and remain closed
-- under actual declared dependency edges.
theorem impact_least_forward_closed {α : Type}
    (dependency : α → α → Prop) (roots admissible : α → Prop)
    (hroot : ∀ x, roots x → admissible x)
    (hclosed : ∀ x y, admissible x → dependency x y → admissible y) :
    ∀ x, ImpactReach dependency roots x → admissible x := by
  intro x h
  induction h with
  | origin y hy => exact hroot y hy
  | successor a b _ hab ih => exact hclosed a b ih hab

-- An additional dependency never removes an already impacted consumer.
theorem impact_monotone_in_declared_edges {α : Type}
    (oldEdges newEdges : α → α → Prop) (roots : α → Prop)
    (hedge : ∀ x y, oldEdges x y → newEdges x y) :
    ∀ x, ImpactReach oldEdges roots x → ImpactReach newEdges roots x := by
  intro x h
  induction h with
  | origin y hy => exact ImpactReach.origin y hy
  | successor a b _ hab ih =>
      exact ImpactReach.successor a b ih (hedge a b hab)

-- A newly selected project with no downstream seams contributes only
-- itself. More generally the added roots may already be forward closed.
theorem impact_add_closed_roots {α : Type}
    (edge : α → α → Prop) (roots added : α → Prop)
    (closed : ∀ x y, added x → edge x y → added y) (x : α) :
    ImpactReach edge (fun y => roots y ∨ added y) x ↔
      ImpactReach edge roots x ∨ added x := by
  constructor
  · apply impact_least_forward_closed edge _ (fun y => ImpactReach edge roots y ∨ added y)
    · intro y hy
      exact hy.imp_left (ImpactReach.origin y)
    · intro y z hy h
      exact hy.imp (fun r => ImpactReach.successor y z r h) (fun a => closed y z a h)
  · intro hx
    cases hx with
    | inl r =>
      exact impact_least_forward_closed edge roots _
        (fun y h => ImpactReach.origin y (.inl h))
        (fun y z h e => ImpactReach.successor y z h e) x r
    | inr a => exact ImpactReach.origin x (.inr a)

-- Moving from a legacy task label to a native project path must transport
-- the selected roots, all dependency edges and the separately added tests.
-- Only production edges participate in the closure.
theorem impact_relabel {α β : Type} (f : α → β)
    (covers : ∀ y, ∃ x, f x = y)
    (edge : α → α → Prop) (edge' : β → β → Prop)
    (roots tests : α → Prop) (roots' tests' : β → Prop)
    (hr : ∀ x, roots x ↔ roots' (f x))
    (he : ∀ x y, edge x y ↔ edge' (f x) (f y))
    (ht : ∀ x, tests x ↔ tests' (f x)) (x : α) :
    (ImpactReach edge roots x ∨ tests x) ↔
      (ImpactReach edge' roots' (f x) ∨ tests' (f x)) := by
  have forward := impact_least_forward_closed edge roots
    (fun a => ImpactReach edge' roots' (f a))
    (fun a h => ImpactReach.origin _ ((hr a).mp h))
    (fun a b h e => ImpactReach.successor _ _ h ((he a b).mp e))
  have back : ∀ y, ImpactReach edge' roots' y → ∀ a, f a = y → ImpactReach edge roots a := by
    apply impact_least_forward_closed
    · intro y h a eq
      exact ImpactReach.origin _ ((hr a).mpr (eq.symm ▸ h))
    · intro y z ih e b eq
      obtain ⟨a, ha⟩ := covers y
      exact ImpactReach.successor a b (ih a ha) ((he a b).mpr (by rw [ha, eq]; exact e))
  exact or_congr ⟨forward x, fun h => back (f x) h x rfl⟩ (ht x)

-- A newly observed test read adds only its consumer. Even after changing
-- project names, there is no closure step from the added tests to products.
theorem impact_relabel_test_delta {α β : Type} (f : α → β)
    (covers : ∀ y, ∃ x, f x = y)
    (edge : α → α → Prop) (edge' : β → β → Prop)
    (roots tests : α → Prop) (roots' tests' added : β → Prop)
    (hr : ∀ x, roots x ↔ roots' (f x))
    (he : ∀ x y, edge x y ↔ edge' (f x) (f y))
    (ht : ∀ x, tests' (f x) ↔ tests x ∨ added (f x)) (x : α) :
    (ImpactReach edge' roots' (f x) ∨ tests' (f x)) ↔
      (ImpactReach edge roots x ∨ tests x) ∨ added (f x) := by
  have transport := impact_relabel f covers edge edge' roots
    (fun a => tests a ∨ added (f a)) roots' tests' hr he (fun a => (ht a).symm) x
  exact transport.symm.trans or_assoc.symm

-- The three-valued result distinguishes RECHECK, UNKNOWN and mere reuse
-- CANDIDATE. The logical status is not a verifier PASS or proof-admission.
inductive ImpactStanding where
  | reuseCandidate | unknown | recheck

def StandsAt {α : Type}
    (dependency : α → α → Prop)
    (changed unresolved : α → Prop) (x : α) :
    ImpactStanding → Prop
  | .recheck => ImpactReach dependency changed x
  | .unknown =>
      ¬ ImpactReach dependency changed x ∧
        ImpactReach dependency unresolved x
  | .reuseCandidate =>
      ¬ ImpactReach dependency changed x ∧
        ¬ ImpactReach dependency unresolved x

theorem changed_never_reuse_candidate {α : Type}
    (dependency : α → α → Prop)
    (changed unresolved : α → Prop)
    (x : α) (hc : ImpactReach dependency changed x) :
    ¬ StandsAt dependency changed unresolved x .reuseCandidate := by
  intro h
  exact h.1 hc

-- A hard change always dominates UNKNOWN on the same dependency branch.
theorem recheck_dominates_unknown {α : Type}
    (dependency : α → α → Prop)
    (changed unresolved : α → Prop)
    (x : α) (hc : ImpactReach dependency changed x) :
    StandsAt dependency changed unresolved x .recheck ∧
      ¬ StandsAt dependency changed unresolved x .unknown := by
  constructor
  · exact hc
  · intro h
    exact h.1 hc

theorem unknown_never_reuse_candidate {α : Type}
    (dependency : α → α → Prop)
    (changed unresolved : α → Prop)
    (x : α) (hu : ImpactReach dependency unresolved x) :
    ¬ StandsAt dependency changed unresolved x .reuseCandidate := by
  intro h
  exact h.2 hu

theorem unaffected_branch_is_reuse_candidate_not_proof {α : Type}
    (dependency : α → α → Prop)
    (changed unresolved : α → Prop)
    (x : α)
    (hc : ¬ ImpactReach dependency changed x)
    (hu : ¬ ImpactReach dependency unresolved x) :
    StandsAt dependency changed unresolved x .reuseCandidate :=
  ⟨hc, hu⟩

-- Closed finite negative oracle: with no edges, changing A does not impact B.
inductive DisjointLEGO where
  | a | b

def noDependency : DisjointLEGO → DisjointLEGO → Prop := fun _ _ => False

def changedA : DisjointLEGO → Prop := fun x => x = .a

theorem unrelated_lego_not_impacted :
    ¬ ImpactReach noDependency changedA DisjointLEGO.b := by
  intro h
  have hOnlyA : ∀ x, ImpactReach noDependency changedA x → x = .a := by
    intro x hx
    induction hx with
    | origin y hy => exact hy
    | successor _ _ _ edge _ => exact False.elim edge
  have contradiction : DisjointLEGO.b = DisjointLEGO.a := hOnlyA _ h
  cases contradiction

-- A real typed edge from A to B instead requires rechecking B.
def aToB : DisjointLEGO → DisjointLEGO → Prop :=
  fun upstream downstream => upstream = .a ∧ downstream = .b

theorem real_consumer_must_be_rechecked :
    ImpactReach aToB changedA DisjointLEGO.b := by
  apply ImpactReach.successor DisjointLEGO.a DisjointLEGO.b
  · exact ImpactReach.origin DisjointLEGO.a rfl
  · exact ⟨rfl, rfl⟩

end OrdivonR21

#print axioms OrdivonR21.impact_least_forward_closed
#print axioms OrdivonR21.impact_monotone_in_declared_edges
#print axioms OrdivonR21.impact_add_closed_roots
#print axioms OrdivonR21.impact_relabel
#print axioms OrdivonR21.impact_relabel_test_delta
#print axioms OrdivonR21.recheck_dominates_unknown
#print axioms OrdivonR21.unrelated_lego_not_impacted

-- Machine-checked bridge between the existing two native mathematical models:
-- Boolean graph reachability (#978) and the three-priority impact demand
-- (#977). The reversed edge is intentional: PriorityClosure edges point
-- consumer->prerequisite, ImpactReach edges prerequisite->consumer.
namespace OrdivonR21.PriorityClosure

private theorem reach_change_roots {Node : Type}
    (edges : Node → Node → Prop) (fromRoot toRoot : Node → Prop)
    (hRoot : ∀ n, fromRoot n → toRoot n)
    {node} (hReach : OrdivonR21.ImpactReach edges fromRoot node) :
    OrdivonR21.ImpactReach edges toRoot node := by
  induction hReach with
  | origin n h => exact OrdivonR21.ImpactReach.origin n (hRoot n h)
  | successor a b _ hEdge ih =>
      exact OrdivonR21.ImpactReach.successor a b ih hEdge

theorem demand_iff_typed_impact_reach {Node : Type}
    (base : Node → Nat) (consumerRequires : Node → Node → Prop)
    (node : Node) (threshold : Nat) :
    Demand base consumerRequires node threshold ↔
      OrdivonR21.ImpactReach
        (fun prerequisite consumer => consumerRequires consumer prerequisite)
        (fun n => threshold ≤ base n) node := by
  constructor
  · intro hDemand
    induction hDemand with
    | seed h => exact OrdivonR21.ImpactReach.origin _ h
    | consumer hEdge _ ih =>
        exact OrdivonR21.ImpactReach.successor _ _ ih hEdge
  · intro hReach
    induction hReach with
    | origin _ h => exact Demand.seed h
    | successor _ _ _ hEdge ih => exact Demand.consumer hEdge ih

theorem demand_reach_respects_root_predicate {Node : Type}
    (base : Node → Nat) (consumerRequires : Node → Node → Prop)
    (root : Node → Prop) (threshold : Nat)
    (hRoot : ∀ n, threshold ≤ base n ↔ root n)
    (node : Node) :
    Demand base consumerRequires node threshold ↔
      OrdivonR21.ImpactReach
        (fun prerequisite consumer => consumerRequires consumer prerequisite)
        root node := by
  constructor
  · intro h
    apply reach_change_roots _ (fun n => threshold ≤ base n) root
      (fun n hn => (hRoot n).mp hn)
    exact (demand_iff_typed_impact_reach base consumerRequires node threshold).mp h
  · intro h
    apply (demand_iff_typed_impact_reach base consumerRequires node threshold).mpr
    exact reach_change_roots _ root (fun n => threshold ≤ base n)
      (fun n hn => (hRoot n).mpr hn) h

theorem recheck_is_impact_reach {Node : Type}
    (base : Node → Nat) (consumerRequires : Node → Node → Prop)
    (changed : Node → Prop)
    (hChanged : ∀ node, 2 ≤ base node ↔ changed node)
    (node : Node) :
    RecheckDemand base consumerRequires node ↔
      OrdivonR21.StandsAt
        (fun prerequisite consumer => consumerRequires consumer prerequisite)
        changed (fun _ => False) node .recheck := by
  exact demand_reach_respects_root_predicate base consumerRequires changed 2 hChanged node


private theorem impact_reach_union {Node : Type}
    (edge : Node → Node → Prop) (left right : Node → Prop) (node : Node) :
    OrdivonR21.ImpactReach edge (fun n => left n ∨ right n) node ↔
      (OrdivonR21.ImpactReach edge left node ∨
        OrdivonR21.ImpactReach edge right node) := by
  constructor
  · intro h
    induction h with
    | origin n h =>
        cases h with
        | inl hl => exact Or.inl (OrdivonR21.ImpactReach.origin n hl)
        | inr hr => exact Or.inr (OrdivonR21.ImpactReach.origin n hr)
    | successor a b _ hedge ih =>
        cases ih with
        | inl hl => exact Or.inl (OrdivonR21.ImpactReach.successor a b hl hedge)
        | inr hr => exact Or.inr (OrdivonR21.ImpactReach.successor a b hr hedge)
  · intro h
    cases h with
    | inl hl =>
        exact reach_change_roots edge left (fun n => left n ∨ right n)
          (fun _ h => Or.inl h) hl
    | inr hr =>
        exact reach_change_roots edge right (fun n => left n ∨ right n)
          (fun _ h => Or.inr h) hr

-- The actual two-source changed/unknown graph status (#978) and the
-- three-priority status (#977) are definitionally equivalent when and ONLY
-- when the local rank thresholds faithfully encode the actual source sets.
-- The two threshold calibration premises are not inferred from agent identity
-- or unverified dynamic readset completeness.
theorem unknown_only_iff_typed_impact_standing {Node : Type}
    (base : Node → Nat) (consumerRequires : Node → Node → Prop)
    (changed unresolved : Node → Prop)
    (hTwo : ∀ n, 2 ≤ base n ↔ changed n)
    (hOne : ∀ n, 1 ≤ base n ↔ changed n ∨ unresolved n)
    (node : Node) :
    UnknownOnlyDemand base consumerRequires node ↔
      OrdivonR21.StandsAt
        (fun prerequisite consumer => consumerRequires consumer prerequisite)
        changed unresolved node .unknown := by
  let reversed := fun prerequisite consumer => consumerRequires consumer prerequisite
  have hRecheck := demand_reach_respects_root_predicate base consumerRequires changed 2 hTwo node
  have hMaybe := demand_reach_respects_root_predicate base consumerRequires
    (fun n => changed n ∨ unresolved n) 1 hOne node
  have hUnion := impact_reach_union reversed changed unresolved node
  change (Demand base consumerRequires node 1 ∧ ¬ Demand base consumerRequires node 2) ↔
    (¬ OrdivonR21.ImpactReach reversed changed node ∧
      OrdivonR21.ImpactReach reversed unresolved node)
  constructor
  · intro h
    have noChange : ¬ OrdivonR21.ImpactReach reversed changed node := by
      intro hc
      exact h.2 (hRecheck.mpr hc)
    have hOr := hUnion.mp (hMaybe.mp h.1)
    cases hOr with
    | inl hc => exact False.elim (noChange hc)
    | inr hu => exact ⟨noChange, hu⟩
  · intro h
    constructor
    · apply hMaybe.mpr
      apply hUnion.mpr
      exact Or.inr h.2
    · intro hard
      exact h.1 (hRecheck.mp hard)

theorem reuse_candidate_iff_typed_impact_standing {Node : Type}
    (base : Node → Nat) (consumerRequires : Node → Node → Prop)
    (changed unresolved : Node → Prop)
    (hTwo : ∀ n, 2 ≤ base n ↔ changed n)
    (hOne : ∀ n, 1 ≤ base n ↔ changed n ∨ unresolved n)
    (node : Node) :
    ReuseCandidateDemand base consumerRequires node ↔
      OrdivonR21.StandsAt
        (fun prerequisite consumer => consumerRequires consumer prerequisite)
        changed unresolved node .reuseCandidate := by
  let reversed := fun prerequisite consumer => consumerRequires consumer prerequisite
  have hRecheck := demand_reach_respects_root_predicate base consumerRequires changed 2 hTwo node
  have hMaybe := demand_reach_respects_root_predicate base consumerRequires
    (fun n => changed n ∨ unresolved n) 1 hOne node
  have hUnion := impact_reach_union reversed changed unresolved node
  change (¬ Demand base consumerRequires node 1 ∧ ¬ Demand base consumerRequires node 2) ↔
    (¬ OrdivonR21.ImpactReach reversed changed node ∧
      ¬ OrdivonR21.ImpactReach reversed unresolved node)
  constructor
  · intro h
    have noUnion : ¬ OrdivonR21.ImpactReach reversed
        (fun n => changed n ∨ unresolved n) node := by
      intro hu
      exact h.1 (hMaybe.mpr hu)
    constructor
    · intro hc
      exact noUnion (hUnion.mpr (Or.inl hc))
    · intro hu
      exact noUnion (hUnion.mpr (Or.inr hu))
  · intro h
    constructor
    · intro hd
      have hdOr := hUnion.mp (hMaybe.mp hd)
      cases hdOr with
      | inl hc => exact h.1 hc
      | inr hu => exact h.2 hu
    · intro hd
      exact h.1 (hRecheck.mp hd)


-- Non-vacuity counterexample: if a changed root is NOT assigned priority 2,
-- mathematical reachability can demand recheck while rank propagation misses it.
-- Thus the pointwise calibration obligation hTwo is indispensable.
theorem missing_changed_seed_calibration_breaks_recheck_bridge :
    ∃ (base : Bool → Nat) (requires : Bool → Bool → Prop)
      (changed : Bool → Prop) (node : Bool),
      OrdivonR21.ImpactReach
        (fun upstream downstream => requires downstream upstream)
        changed node ∧ ¬ RecheckDemand base requires node := by
  refine ⟨(fun _ => 0), (fun _ _ => False), (fun n => n = true), true, ?_, ?_⟩
  · exact OrdivonR21.ImpactReach.origin true rfl
  · intro hDemand
    have hImpossible : 2 ≤ (0 : Nat) := by
      cases hDemand with
      | seed h => exact h
      | consumer hEdge _ => exact False.elim hEdge
    exact (by decide : ¬ (2 ≤ (0 : Nat))) hImpossible

end OrdivonR21.PriorityClosure

#print axioms OrdivonR21.PriorityClosure.demand_iff_typed_impact_reach
#print axioms OrdivonR21.PriorityClosure.demand_reach_respects_root_predicate
#print axioms OrdivonR21.PriorityClosure.recheck_is_impact_reach
#print axioms OrdivonR21.PriorityClosure.unknown_only_iff_typed_impact_standing
#print axioms OrdivonR21.PriorityClosure.reuse_candidate_iff_typed_impact_standing
#print axioms OrdivonR21.PriorityClosure.missing_changed_seed_calibration_breaks_recheck_bridge

-- Audit the new canonical R2.1 saturated-contract bridge for extra axioms.
#print axioms OrdivonR21.safety_satisfaction_iff_saturated
#print axioms OrdivonR21.refinement_iff_saturated_guarantee
#print axioms OrdivonR21.narrowed_assumptions_cannot_substitute

-- K1 bounded Harness -> Gateway -> Runtime timeout connection, as a
-- mathematical input adapter ONLY. Gateway/Python/Rust implementation
-- refinement and installed Runtime defaults are separate proof obligations.
-- The absent optional Agent timeout must not erase the caller's grant.
namespace OrdivonR21.TimeoutConnection

def forwarded (grant : Nat) (requested : Option Nat) : Nat :=
  requested.getD grant

def admitted (grant : Nat) : Option Nat → Prop
  | none => 0 < grant
  | some timeout => 0 < timeout ∧ timeout ≤ grant

theorem accepted_request_preserves_grant
    (grant : Nat) (requested : Option Nat)
    (h : admitted grant requested) :
    0 < forwarded grant requested ∧ forwarded grant requested ≤ grant := by
  cases requested with
  | none =>
      exact ⟨h, Nat.le_refl grant⟩
  | some timeout =>
      exact h

theorem absent_request_uses_caller_grant (grant : Nat) :
    forwarded grant none = grant := rfl

theorem explicit_request_preserves_admitted_value
    (grant timeout : Nat)
    (_h : admitted grant (some timeout)) :
    forwarded grant (some timeout) = timeout := rfl

-- Nonvacuous model counterexample: delegating absent timeout to a
-- wider downstream default loses the upstream authorized bound.
theorem runtime_default_can_exceed_caller_grant :
    ∃ (grant runtimeDefault : Nat),
      0 < grant ∧ grant < runtimeDefault ∧
      forwarded grant none ≤ grant ∧ ¬ runtimeDefault ≤ grant := by
  exact ⟨10000, 86400000, by decide, by decide, by decide, by decide⟩

-- Invariance is a property of an admitted relation, not of a component record.
def PreservesInvariant {I O S : Type}
    (contract : IOContract (S × I) (O × S)) (inv : S → Prop) : Prop :=
  ∀ x y, contract.assume x → contract.guarantee x y → inv y.2

def asInvariantClosedContract {I O S : Type}
    (contract : IOContract (S × I) (O × S)) (inv : S → Prop) :
    IOContract (S × I) (O × S) where
  assume := contract.assume
  guarantee := fun x y => contract.guarantee x y ∧ inv y.2

theorem invariant_closed_contract_refines_existing {I O S : Type}
    (contract : IOContract (S × I) (O × S)) (inv : S → Prop) :
    Refines (asInvariantClosedContract contract inv) contract := by
  exact ⟨fun _ h => h, fun _ _ _ h => h.1⟩

theorem invariant_preserved_by_qualified_implementation {I O S : Type}
    (contract : IOContract (S × I) (O × S)) (inv : S → Prop)
    (behavior : (S × I) → (O × S) → Prop)
    (hImpl : Implements contract behavior)
    (hClosed : PreservesInvariant contract inv) :
    ∀ x y, contract.assume x → behavior x y → inv y.2 := by
  intro x y hA hB
  exact hClosed x y hA (hImpl.1 x y hA hB)

theorem qualified_implementation_implements_invariant_closed_contract
    {I O S : Type}
    (contract : IOContract (S × I) (O × S)) (inv : S → Prop)
    (behavior : (S × I) → (O × S) → Prop)
    (hImpl : Implements contract behavior)
    (hClosed : PreservesInvariant contract inv) :
    Implements (asInvariantClosedContract contract inv) behavior := by
  constructor
  · intro x y hA hB
    exact ⟨hImpl.1 x y hA hB, hClosed x y hA (hImpl.1 x y hA hB)⟩
  · exact hImpl.2

theorem input_only_invariant_is_insufficient :
    ∃ (contract : IOContract (Bool × Unit) (Unit × Bool))
      (inv : Bool → Prop) (behavior : (Bool × Unit) → (Unit × Bool) → Prop),
      Implements contract behavior ∧
      (∀ x, contract.assume x → inv x.1) ∧ ¬ PreservesInvariant contract inv := by
  let contract : IOContract (Bool × Unit) (Unit × Bool) := {
    assume := fun x => x.1 = true
    guarantee := fun _ y => y.2 = false
  }
  let inv : Bool → Prop := fun s => s = true
  let behavior : (Bool × Unit) → (Unit × Bool) → Prop := fun _ y => y = ((), false)
  refine ⟨contract, inv, behavior, ?_, ?_, ?_⟩
  · constructor
    · intro x y _ h
      change y = ((), false) at h
      subst y
      rfl
    · intro _ _
      exact ⟨((), false), rfl⟩
  · intro _ h
    exact h
  · intro h
    have hBad : false = true := h (true, ()) ((), false) rfl rfl
    cases hBad

def timeoutInvariant (grant : Nat) : Prop := 0 < grant ∧ grant ≤ 900000

def timeoutContract : IOContract (Nat × Option Nat) (Nat × Nat) where
  assume := fun x => timeoutInvariant x.1 ∧ admitted x.1 x.2
  guarantee := fun x y =>
    y.1 = forwarded x.1 x.2 ∧ y.2 = x.1 ∧ 0 < y.1 ∧ y.1 ≤ x.1

-- The OLD contract is owned by existing Harness consumers, independent of
-- the replacement candidate's invariant/precondition definitions. Without
-- independence, narrowing the new admissible grant range also silently
-- narrows this old domain, making a claimed refinement tautological.
-- The 1..900000 millisecond limit is the existing source-level grant contract
-- (PluginGatewayExecutionGrant.__post_init__), not a new policy.
def oldConsumerContract : IOContract (Nat × Option Nat) (Nat × Nat) where
  assume := fun x =>
    (0 < x.1 ∧ x.1 ≤ 900000) ∧
      match x.2 with
      | none => True
      | some requested => 0 < requested ∧ requested ≤ x.1
  guarantee := fun x y => 0 < y.1 ∧ y.1 ≤ x.1 ∧ y.2 = x.1

-- The mathematical implementation transition is explicitly deterministic.
-- Its equality with the native Python branch still requires an independent
-- trusted program/source-to-model bridge; this statement cannot mint one.
def modeledBehavior :
    (Nat × Option Nat) → (Nat × Nat) → Prop :=
  fun x y => y = (forwarded x.1 x.2, x.1)

theorem timeout_refines_existing_consumer :
    Refines timeoutContract oldConsumerContract := by
  constructor
  · intro ⟨grant, requested⟩ hOld
    rcases hOld with ⟨hGrant, hRequest⟩
    refine ⟨hGrant, ?_⟩
    cases requested with
    | none => exact hGrant.1
    | some t => exact hRequest
  · intro x y _ hNew
    exact ⟨hNew.2.2.1, hNew.2.2.2, hNew.2.1⟩

def narrowedTimeout : IOContract (Nat × Option Nat) (Nat × Nat) :=
  { timeoutContract with assume := fun x => x.1 = 10000 ∧ admitted x.1 x.2 }

theorem narrowed_candidate_is_nonvacuous :
    ∃ x, narrowedTimeout.assume x := by
  refine ⟨(10000, none), rfl, ?_⟩
  change 0 < 10000
  decide

theorem narrowed_candidate_cannot_replace_old_consumer :
    ¬ Refines narrowedTimeout oldConsumerContract := by
  intro hRef
  have hOld : oldConsumerContract.assume (300000, none) := by
    change (0 < 300000 ∧ 300000 ≤ 900000) ∧ True
    decide
  have hNew := hRef.1 (300000, none) hOld
  exact (by decide : (300000 : Nat) ≠ 10000) hNew.1

theorem old_consumer_admits_explicit_50000 :
    oldConsumerContract.assume (300000, some 50000) := by
  change (0 < 300000 ∧ 300000 ≤ 900000) ∧ (0 < 50000 ∧ 50000 ≤ 300000)
  decide

def narrowedRequestTimeout : IOContract (Nat × Option Nat) (Nat × Nat) :=
  { timeoutContract with assume := fun x =>
      timeoutContract.assume x ∧
      match x.2 with
      | none => True
      | some timeout => timeout ≤ 10000 }

theorem narrowedRequestTimeout_has_admitted_input :
    ∃ x, narrowedRequestTimeout.assume x := by
  refine ⟨(10000, some 5000), ?_⟩
  change ((0 < 10000 ∧ 10000 ≤ 900000) ∧ (0 < 5000 ∧ 5000 ≤ 10000)) ∧ 5000 ≤ 10000
  decide

theorem narrowedRequestTimeout_cannot_replace_oldConsumer :
    ¬ Refines narrowedRequestTimeout oldConsumerContract := by
  intro hRef
  have hNew := hRef.1 (300000, some 50000) old_consumer_admits_explicit_50000
  exact (by decide : ¬ ((50000 : Nat) ≤ 10000)) hNew.2

theorem modeledBehavior_implements_timeout :
    Implements timeoutContract modeledBehavior := by
  constructor
  · intro x y hA hB
    change y = (forwarded x.1 x.2, x.1) at hB
    subst y
    exact ⟨rfl, rfl, accepted_request_preserves_grant x.1 x.2 hA.2⟩
  · intro x _
    exact ⟨(forwarded x.1 x.2, x.1), rfl⟩

theorem modeledBehavior_preserves_old_consumer :
    Implements oldConsumerContract modeledBehavior :=
  refinement_preserves_implementation timeoutContract oldConsumerContract modeledBehavior
    modeledBehavior_implements_timeout timeout_refines_existing_consumer

theorem timeout_has_transition_invariant_closure :
    PreservesInvariant timeoutContract timeoutInvariant := by
  intro x y hA hG
  change timeoutInvariant y.2
  rw [hG.2.1]
  exact hA.1

theorem timeout_model_implements_invariant_closed_contract :
    Implements (asInvariantClosedContract timeoutContract timeoutInvariant) modeledBehavior :=
  qualified_implementation_implements_invariant_closed_contract
    timeoutContract timeoutInvariant modeledBehavior modeledBehavior_implements_timeout
    timeout_has_transition_invariant_closure

theorem timeout_has_admitted_input : ∃ x, timeoutContract.assume x := by
  refine ⟨(10000, none), ?_⟩
  change (0 < 10000 ∧ 10000 ≤ 900000) ∧ 0 < 10000
  decide

-- An uncontrolled downstream default violates the old consumer guarantee.
-- The countermodel is concrete and cannot be disguised as a compatible
-- refinement merely by supplying an arbitrary evidence reference.
theorem unbounded_default_not_a_refinement :
    ¬ oldConsumerContract.guarantee
      (10000, none) (86400000, 10000) := by
  intro h
  have hBad : 86400000 ≤ 10000 := h.2.1
  exact (by decide : ¬ (86400000 ≤ 10000)) hBad

end OrdivonR21.TimeoutConnection

#print axioms OrdivonR21.TimeoutConnection.old_consumer_admits_explicit_50000
#print axioms OrdivonR21.TimeoutConnection.narrowedRequestTimeout_has_admitted_input
#print axioms OrdivonR21.TimeoutConnection.narrowedRequestTimeout_cannot_replace_oldConsumer
#print axioms OrdivonR21.TimeoutConnection.narrowed_candidate_is_nonvacuous
#print axioms OrdivonR21.TimeoutConnection.narrowed_candidate_cannot_replace_old_consumer
#print axioms OrdivonR21.TimeoutConnection.modeledBehavior_implements_timeout
#print axioms OrdivonR21.TimeoutConnection.timeout_refines_existing_consumer
#print axioms OrdivonR21.TimeoutConnection.modeledBehavior_preserves_old_consumer
#print axioms OrdivonR21.TimeoutConnection.timeout_has_admitted_input
#print axioms OrdivonR21.TimeoutConnection.unbounded_default_not_a_refinement
#print axioms OrdivonR21.TimeoutConnection.input_only_invariant_is_insufficient
#print axioms OrdivonR21.TimeoutConnection.invariant_preserved_by_qualified_implementation
#print axioms OrdivonR21.TimeoutConnection.timeout_has_transition_invariant_closure
#print axioms OrdivonR21.TimeoutConnection.timeout_model_implements_invariant_closed_contract

#print axioms OrdivonR21.TimeoutConnection.accepted_request_preserves_grant
#print axioms OrdivonR21.TimeoutConnection.absent_request_uses_caller_grant
#print axioms OrdivonR21.TimeoutConnection.explicit_request_preserves_admitted_value
#print axioms OrdivonR21.TimeoutConnection.runtime_default_can_exceed_caller_grant

-- R2.1 Representation-first / Equivalence-first: an evidence identity is
-- stable only if source numeric meaning is preserved by the chosen encoding.
-- This is the MODEL contract for the Composition JSON Decimal/Float boundary.
-- The real Python Decimal/float admission check remains a separate
-- implementation refinement obligation; it is not established by this proof.
namespace OrdivonR21.NumericRepresentation

universe u v
theorem qualified_same_encoding_implies_same_exact_value
    {Exact : Type u} {Encoded : Type v}
    (decodeCanonical : Encoded → Exact)
    {a b : Exact} {encodedA encodedB : Encoded}
    (acceptA : a = decodeCanonical encodedA)
    (acceptB : b = decodeCanonical encodedB)
    (sameEncoding : encodedA = encodedB) : a = b := by
  calc
    a = decodeCanonical encodedA := acceptA
    _ = decodeCanonical encodedB := congrArg decodeCanonical sameEncoding
    _ = b := acceptB.symm

-- If two exact source values differ, the same encoded output cannot ACCEPT
-- BOTH lexemes. At least one must be refused instead of reusing its digest.
theorem different_source_same_encoding_requires_refusal
    {Exact : Type u} {Encoded : Type v}
    (decodeCanonical : Encoded → Exact)
    {a b : Exact} {encodedA encodedB : Encoded}
    (differentSource : a ≠ b)
    (sameEncoding : encodedA = encodedB) :
    ¬ (a = decodeCanonical encodedA ∧ b = decodeCanonical encodedB) := by
  intro bothAccepted
  exact differentSource
    (qualified_same_encoding_implies_same_exact_value decodeCanonical
      bothAccepted.1 bothAccepted.2 sameEncoding)

-- Non-vacuity: a many-to-one representation without the admission predicate
-- DOES have distinct source values sharing the same encoded identity.
theorem unchecked_numeric_alias_is_possible :
    ∃ (encode : Bool → Nat) (a b : Bool),
      a ≠ b ∧ encode a = encode b := by
  exact ⟨(fun _ => 0), false, true, by decide, rfl⟩

end OrdivonR21.NumericRepresentation

#print axioms OrdivonR21.NumericRepresentation.qualified_same_encoding_implies_same_exact_value
#print axioms OrdivonR21.NumericRepresentation.different_source_same_encoding_requires_refusal
#print axioms OrdivonR21.NumericRepresentation.unchecked_numeric_alias_is_possible

-- R2.1 K1/Cross-Agent evidence message LEGO, one scoped responsibility.
-- Message model: concrete input, output and state relations.
-- I=(ref,digest) of an already authenticated, open-topic message;
-- O=(success status, unchanged or appended ledger); S=ref→(digest,seq), nextSeq;
-- pre=ref and digest nonempty; authorized writer/open topic/transactional
--      admission are externally required preconditions, not proven by Lean;
-- post=matching replay returns existing, conflicting digest refuses mutation,
--      unseen ref appends exactly once, no other ref is changed;
-- inv=previously committed digest and order never silently change;
-- eff=one append or none (not downstream execution);
-- c=one abstract atomic insertion; epsilon=0 in this exact finite-step model;
-- prov=Host v2 social_store.post_message ON CONFLICT/transaction sourcecut;
-- unfold=(Gateway.message_post, Host.post_message, Host.topic_resume).
-- These are mandatory *for this instantiated LEGO*; this namespace is NOT a
-- universal metadata registry. SQL isolation, network authentication, the
-- actual Python implementation, installed revision, and result-currentness
-- are independent K2 refinement obligations, NOT claimed here.
namespace OrdivonR21.MessageEvidence

-- This ledger is a LOGICAL successful-commit projection: nextSeq is
-- an abstract ordinal, NOT PostgreSQL nextval(), which may have gaps.
-- The physical wire sequence, request-receipt table and allocator are
-- outside this modeled observation universe. K2 must separately prove an
-- order-preserving realization to wire sequences. Equality is NOT assumed.
structure Ledger where
  messages : String → Option (String × Nat)
  nextSeq : Nat

inductive Admission where
  | committed
  | existing
  | conflict
  deriving DecidableEq

def append (s : Ledger) (ref digest : String) : Ledger :=
  { messages := fun k =>
      if k = ref then some (digest, s.nextSeq) else s.messages k
    nextSeq := s.nextSeq + 1 }

def deliver (s : Ledger) (ref digest : String) : Ledger × Admission :=
  match s.messages ref with
  | none => (append s ref digest, .committed)
  | some (oldDigest, _) =>
      if oldDigest = digest then (s, .existing) else (s, .conflict)

-- Positive and negative results follow by full case analysis, with no
-- axioms for delivery or external verifier success.
theorem same_ref_digest_replay_is_state_preserving
    (s : Ledger) (ref digest : String) (seq : Nat)
    (h : s.messages ref = some (digest, seq)) :
    deliver s ref digest = (s, .existing) := by
  simp [deliver, h]

theorem different_digest_conflict_is_state_preserving
    (s : Ledger) (ref stored incoming : String) (seq : Nat)
    (h : s.messages ref = some (stored, seq))
    (hDifferent : stored ≠ incoming) :
    deliver s ref incoming = (s, .conflict) := by
  simp [deliver, h, hDifferent]

theorem fresh_ref_appends_once
    (s : Ledger) (ref digest : String)
    (h : s.messages ref = none) :
    (deliver s ref digest).2 = .committed ∧
    (deliver s ref digest).1.messages ref =
      some (digest, s.nextSeq) ∧
    (deliver s ref digest).1.nextSeq = s.nextSeq + 1 := by
  simp [deliver, h, append]

theorem fresh_ref_does_not_mutate_other_messages
    (s : Ledger) (ref digest other : String)
    (h : s.messages ref = none) (hOther : other ≠ ref) :
    (deliver s ref digest).1.messages other = s.messages other := by
  simp [deliver, h, append, hOther]

-- State-transition semantics: the first delivery commits, any identical
-- repeated delivery returns the SAME state. No second sequence allocation.
theorem fresh_then_replay_is_idempotent
    (s : Ledger) (ref digest : String)
    (h : s.messages ref = none) :
    deliver (deliver s ref digest).1 ref digest =
      ((deliver s ref digest).1, .existing) := by
  have hInserted :
      (deliver s ref digest).1.messages ref =
        some (digest, s.nextSeq) := (fresh_ref_appends_once s ref digest h).2.1
  exact same_ref_digest_replay_is_state_preserving
    (deliver s ref digest).1 ref digest s.nextSeq hInserted

-- A non-constant abstract specification is deliberately independent of the
-- algorithm: it constrains every previously present message and all new
-- references, including unrelated references.
def Guarantees (input : Ledger × String × String)
    (output : Ledger × Admission) : Prop :=
  let s := input.1
  let ref := input.2.1
  let digest := input.2.2
  let next := output.1
  let status := output.2
  (∀ old seq, s.messages ref = some (old, seq) →
      next = s ∧ (if old = digest then status = .existing
                  else status = .conflict)) ∧
  (s.messages ref = none →
      status = .committed ∧
      next.messages ref = some (digest, s.nextSeq) ∧
      next.nextSeq = s.nextSeq + 1 ∧
      ∀ other, other ≠ ref → next.messages other = s.messages other)

def protocol : IOContract (Ledger × String × String) (Ledger × Admission) :=
  { assume := fun i => i.2.1 ≠ "" ∧ i.2.2 ≠ ""
    guarantee := Guarantees }

def executableModel (input : Ledger × String × String)
    (output : Ledger × Admission) : Prop :=
  output = deliver input.1 input.2.1 input.2.2

-- Admitted problem instances demonstrably exist; model satisfaction is not
-- achieved by assuming an impossible or empty input domain.
theorem protocol_assumptions_are_nonvacuous :
    ∃ (input : Ledger × String × String), protocol.assume input := by
  refine ⟨({ messages := fun _ => none, nextSeq := 1 }, "ref", "digest"), ?_⟩
  simp [protocol]

-- Strict model-level refinement to the INDEPENDENT behavioral postcondition,
-- with totality for every admitted input. This does NOT certify Host Python
-- or Postgres as an implementation of executableModel.
theorem executable_model_refines_protocol :
    Implements protocol executableModel := by
  constructor
  · intro ⟨s, ref, digest⟩ output _ hExec
    subst output
    change Guarantees (s, ref, digest) (deliver s ref digest)
    unfold Guarantees
    constructor
    · intro old seq hOld
      change s.messages ref = some (old, seq) at hOld
      by_cases hd : old = digest
      · subst old
        simp [deliver, hOld]
      · simp [deliver, hOld, hd]
    · intro hFresh
      change s.messages ref = none at hFresh
      constructor
      · simp [deliver, hFresh]
      constructor
      · simp [deliver, hFresh, append]
      constructor
      · simp [deliver, hFresh, append]
      · intro other hOther
        change other ≠ ref at hOther
        simp [deliver, hFresh, append, hOther]
  · intro ⟨s, ref, digest⟩ _
    exact ⟨deliver s ref digest, rfl⟩

-- Counterexample when the assumed uniqueness/atomicity contract is removed:
-- overwriting a previously committed digest cannot satisfy this protocol.
theorem overwrite_breaks_existing_immutability :
    ∃ (s : Ledger) (ref old incoming : String) (seq : Nat),
      old ≠ incoming ∧
      s.messages ref = some (old, seq) ∧
      ¬ Guarantees (s, ref, incoming)
        (append s ref incoming, .committed) := by
  let s : Ledger := { messages := fun _ => some ("old", 0), nextSeq := 1 }
  refine ⟨s, "message", "old", "new", 0, by decide, rfl, ?_⟩
  intro h
  have hConflict := (h.1 "old" 0 rfl).2
  simp at hConflict

-- Ledger invariance follows from the actual message relation.
def LedgerInvariant (s : Ledger) : Prop :=
  0 < s.nextSeq ∧
    ∀ ref digest seq, s.messages ref = some (digest, seq) →
      seq < s.nextSeq

theorem append_preserves_ledger_invariant (s : Ledger) (ref digest : String)
    (hInv : LedgerInvariant s) :
    LedgerInvariant (append s ref digest) := by
  constructor
  · exact Nat.zero_lt_succ s.nextSeq
  · intro key stored seq hStored
    change (if key = ref then some (digest, s.nextSeq) else s.messages key) =
      some (stored, seq) at hStored
    change seq < s.nextSeq + 1
    by_cases hKey : key = ref
    · rw [ite_eq_left hKey] at hStored
      cases hStored
      exact Nat.lt_succ_self s.nextSeq
    · rw [ite_eq_right hKey] at hStored
      exact Nat.lt_trans (hInv.2 key stored seq hStored)
        (Nat.lt_succ_self s.nextSeq)

theorem deliver_preserves_ledger_invariant (s : Ledger) (ref digest : String)
    (hInv : LedgerInvariant s) :
    LedgerInvariant (deliver s ref digest).1 := by
  unfold deliver
  cases h : s.messages ref with
  | none =>
      simpa [h] using append_preserves_ledger_invariant s ref digest hInv
  | some old =>
      by_cases same : old.1 = digest
      · simpa [h, same] using hInv
      · simpa [h, same] using hInv

def messageContract : IOContract (Ledger × String × String) (Admission × Ledger) where
  assume := fun x => LedgerInvariant x.1 ∧ x.2.1 ≠ "" ∧ x.2.2 ≠ ""
  guarantee := fun x y =>
    deliver x.1 x.2.1 x.2.2 = (y.2, y.1) ∧
    ((y.1 = .committed → y.2.nextSeq = x.1.nextSeq + 1) ∧
     (y.1 ≠ .committed → y.2 = x.1)) ∧
    Guarantees (x.1, x.2.1, x.2.2) (y.2, y.1)

def oldMessageConsumer : IOContract
    (Ledger × String × String) (Admission × Ledger) where
  assume := fun x => LedgerInvariant x.1 ∧
    x.2.1 ≠ "" ∧ x.2.2 ≠ ""
  guarantee := fun x y =>
    Guarantees (x.1, x.2.1, x.2.2) (y.2, y.1)

def messageBehavior (x : Ledger × String × String)
    (y : Admission × Ledger) : Prop :=
  deliver x.1 x.2.1 x.2.2 = (y.2, y.1)

-- Exact effect discipline follows from the three independent cases of the
-- durable-message model (fresh, same digest, conflicting digest).
theorem admitted_delivery_effect (s : Ledger) (ref digest : String) :
    let result := deliver s ref digest
    (result.2 = .committed → result.1.nextSeq = s.nextSeq + 1) ∧
    (result.2 ≠ .committed → result.1 = s) := by
  cases h : s.messages ref with
  | none =>
      simp [deliver, h, append]
  | some entry =>
      by_cases same : entry.1 = digest
      · simp [deliver, h, same]
      · simp [deliver, h, same]

theorem message_model_implements_contract :
    Implements
      messageContract
      messageBehavior := by
  constructor
  · intro ⟨s, ref, digest⟩ ⟨admission, next⟩ hAssume hBehavior
    change deliver s ref digest = (next, admission) at hBehavior
    change LedgerInvariant s ∧
      (ref ≠ "" ∧ digest ≠ "") at hAssume
    change
      (deliver s ref digest = (next, admission)) ∧
      ((admission = .committed → next.nextSeq = s.nextSeq + 1) ∧
       (admission ≠ .committed → next = s)) ∧
      Guarantees (s, ref, digest) (next, admission)
    constructor
    · exact hBehavior
    constructor
    · have hEffect := admitted_delivery_effect s ref digest
      rw [hBehavior] at hEffect
      exact hEffect
    · have hOld : protocol.assume (s, ref, digest) := hAssume.2
      have hModel : executableModel (s, ref, digest) (next, admission) :=
        hBehavior.symm
      exact executable_model_refines_protocol.1
        (s, ref, digest) (next, admission) hOld hModel
  · intro ⟨s, ref, digest⟩ _
    exact ⟨((deliver s ref digest).2, (deliver s ref digest).1), rfl⟩

theorem message_refines_existing_consumer :
    Refines
      messageContract
      oldMessageConsumer := by
  constructor
  · intro x hOld
    exact hOld
  · intro x y _ hNew
    exact hNew.2.2

theorem message_preserves_existing_consumers :
    Implements oldMessageConsumer messageBehavior :=
  refinement_preserves_implementation
    messageContract
    oldMessageConsumer messageBehavior
    message_model_implements_contract
    message_refines_existing_consumer

theorem message_has_transition_invariant_closure :
    OrdivonR21.TimeoutConnection.PreservesInvariant messageContract LedgerInvariant := by
  intro x y hA hG
  have hNext : (deliver x.1 x.2.1 x.2.2).1 = y.2 := congrArg Prod.fst hG.1
  exact hNext ▸ deliver_preserves_ledger_invariant x.1 x.2.1 x.2.2 hA.1

theorem message_implements_invariant_closed_contract :
    Implements
      (OrdivonR21.TimeoutConnection.asInvariantClosedContract messageContract LedgerInvariant)
      messageBehavior :=
  OrdivonR21.TimeoutConnection.qualified_implementation_implements_invariant_closed_contract
    messageContract LedgerInvariant messageBehavior
    message_model_implements_contract message_has_transition_invariant_closure

theorem message_has_admitted_state_and_request :
    ∃ x, messageContract.assume x := by
  refine ⟨({ messages := fun _ => none, nextSeq := 1 }, "ref", "digest"), ?_, ?_⟩
  · constructor
    · exact (by decide : 0 < (1 : Nat))
    · intro ref digest seq h
      cases h
  · exact ⟨by decide, by decide⟩

end OrdivonR21.MessageEvidence

#print axioms OrdivonR21.MessageEvidence.admitted_delivery_effect
#print axioms OrdivonR21.MessageEvidence.message_model_implements_contract
#print axioms OrdivonR21.MessageEvidence.message_refines_existing_consumer
#print axioms OrdivonR21.MessageEvidence.message_preserves_existing_consumers
#print axioms OrdivonR21.MessageEvidence.message_has_transition_invariant_closure
#print axioms OrdivonR21.MessageEvidence.message_implements_invariant_closed_contract
#print axioms OrdivonR21.MessageEvidence.message_has_admitted_state_and_request

#print axioms OrdivonR21.MessageEvidence.same_ref_digest_replay_is_state_preserving
#print axioms OrdivonR21.MessageEvidence.different_digest_conflict_is_state_preserving
#print axioms OrdivonR21.MessageEvidence.fresh_ref_appends_once
#print axioms OrdivonR21.MessageEvidence.fresh_ref_does_not_mutate_other_messages
#print axioms OrdivonR21.MessageEvidence.fresh_then_replay_is_idempotent
#print axioms OrdivonR21.MessageEvidence.protocol_assumptions_are_nonvacuous
#print axioms OrdivonR21.MessageEvidence.executable_model_refines_protocol
#print axioms OrdivonR21.MessageEvidence.overwrite_breaks_existing_immutability

-- Consumer-rooted retirement: an empty observed readset is NOT evidence
-- of consumer absence without both root/dependency completeness and freshness.
-- This is an existing R2.1 pre/invariant/provenance proof obligation,
-- not another LEGO declaration, admission service or registry.
--
-- snapshotEdges is the observed source/dependency graph; currentEdges
-- is the graph at the instant of removal. A safe proof must establish that
-- every CURRENT relevant edge was in the snapshot, that every CURRENT live
-- consumer was live in the snapshot, and that the bounded observer covered
-- all reachable live snapshot consumers. None follows from Git SHA alone.
namespace OrdivonR21.RetirementClosure

def HasLiveConsumer {Node : Type}
    (dependency : Node → Node → Prop) (live : Node → Prop)
    (workspace : Node) : Prop :=
  ∃ consumer, OrdivonR21.ImpactReach dependency
    (fun node => node = workspace) consumer ∧ live consumer

theorem no_live_consumer_if_closed_and_current {Node : Type}
    (workspace : Node)
    (snapshotEdges currentEdges : Node → Node → Prop)
    (snapshotLive currentLive observed : Node → Prop)
    (hEdges : ∀ upstream downstream,
      currentEdges upstream downstream →
        snapshotEdges upstream downstream)
    (hLive : ∀ node, currentLive node → snapshotLive node)
    (hComplete : ∀ node,
      OrdivonR21.ImpactReach snapshotEdges
        (fun candidate => candidate = workspace) node →
      snapshotLive node → observed node)
    (hNoWitness : ∀ node, ¬ observed node) :
    ¬ HasLiveConsumer currentEdges currentLive workspace := by
  intro hConsumer
  obtain ⟨node, hReach, hCurrentLive⟩ := hConsumer
  have hSnapshotReach :
      OrdivonR21.ImpactReach snapshotEdges
        (fun candidate => candidate = workspace) node :=
    OrdivonR21.impact_monotone_in_declared_edges
      currentEdges snapshotEdges
      (fun candidate => candidate = workspace) hEdges node hReach
  exact hNoWitness node (hComplete node hSnapshotReach
    (hLive node hCurrentLive))

-- Negative proof: a syntactically empty observer may overlook a real
-- downstream live consumer. UNKNOWN cannot be promoted to absence.
theorem no_match_without_coverage_is_not_safe :
    ∃ observed : OrdivonR21.DisjointLEGO → Prop,
      (∀ node, ¬ observed node) ∧
      HasLiveConsumer OrdivonR21.aToB
        (fun node => node = .b) .a := by
  refine ⟨(fun _ => False), ?_, ?_⟩
  · intro _ h
    exact h
  · exact ⟨.b, OrdivonR21.real_consumer_must_be_rechecked, rfl⟩

-- Negative proof: a new dependency after observation introduces a reachable
-- live consumer. Even a complete old empty graph cannot certify the new one.
theorem new_edge_invalidates_old_negative_observation :
    (¬ HasLiveConsumer OrdivonR21.noDependency
      (fun node : OrdivonR21.DisjointLEGO => node = .b) .a) ∧
    HasLiveConsumer OrdivonR21.aToB
      (fun node => node = .b) .a := by
  constructor
  · intro ⟨node, hReach, hLive⟩
    cases hLive
    exact OrdivonR21.unrelated_lego_not_impacted hReach
  · exact ⟨.b, OrdivonR21.real_consumer_must_be_rechecked, rfl⟩

-- Negative proof: a consumer becoming live after the source check can defeat
-- a valid earlier negative result even when all dependency edges stay fixed.
theorem new_live_consumer_invalidates_old_negative_observation :
    (¬ HasLiveConsumer OrdivonR21.aToB
      (fun _ : OrdivonR21.DisjointLEGO => False) .a) ∧
    HasLiveConsumer OrdivonR21.aToB
      (fun node => node = .b) .a := by
  constructor
  · intro ⟨_, _, hLive⟩
    exact hLive
  · exact ⟨.b, OrdivonR21.real_consumer_must_be_rechecked, rfl⟩

-- Consumer-rooted replacement is stronger than a zero-reference search.
-- Review covers obligations, not just consumer names. A Cut denotes the
-- exact Spec/source/input/environment/readset subject (qualification is
-- external); Observation includes the contract-relevant effect and error.
-- This predicate does not authorize physical deletion, or prove that the
-- independently supplied demand frontier is complete.
def DemandEquivalent {Cut Consumer Scenario Observation : Type}
    (cut : Cut) (required : Consumer → Scenario → Prop)
    (before after : Cut → Consumer → Scenario → Observation) : Prop :=
  ∀ consumer scenario, required consumer scenario →
    before cut consumer scenario = after cut consumer scenario

-- Cooperative review is a qualified cover of consumer × scenario cells.
-- There is no required number of reviewers and no voting rule: scope and
-- qualification, not repeated agreement, justify the inference.
theorem equivalent_of_qualified_review_cover
    {Reviewer Cut Consumer Scenario Observation : Type}
    (cut : Cut) (required : Consumer → Scenario → Prop)
    (before after : Cut → Consumer → Scenario → Observation)
    (qualified : Reviewer → Cut → Prop)
    (covered : Reviewer → Cut → Consumer → Scenario → Prop)
    (hCover : ∀ c s, required c s →
      ∃ r, qualified r cut ∧ covered r cut c s)
    (hEvidence : ∀ r c s, qualified r cut → covered r cut c s →
      before cut c s = after cut c s) :
    DemandEquivalent cut required before after := by
  intro c s need
  obtain ⟨r, hQualified, hCovered⟩ := hCover c s need
  exact hEvidence r c s hQualified hCovered

-- One real incompatible demanded observation refutes a redundancy claim,
-- independently of the number of positive reviews or passed other cells.
theorem one_required_counterexample_refutes_equivalence
    {Cut Consumer Scenario Observation : Type}
    (cut : Cut) (required : Consumer → Scenario → Prop)
    (before after : Cut → Consumer → Scenario → Observation)
    (c : Consumer) (s : Scenario) (need : required c s)
    (different : before cut c s ≠ after cut c s) :
    ¬ DemandEquivalent cut required before after := by
  intro equivalent
  exact different (equivalent c s need)

-- Every named consumer was reviewed for a normal scenario; the recovery
-- scenario was not. Consumer-name coverage alone cannot qualify removal.
theorem named_consumer_coverage_without_scenarios_insufficient :
    (∀ c : Unit, ∃ s : Bool,
      (fun (_ : Unit) (_ : Unit) (_ : Bool) => false) () c s =
      (fun (_ : Unit) (_ : Unit) (s : Bool) => s) () c s) ∧
    ¬ DemandEquivalent () (fun (_ : Unit) (_ : Bool) => True)
      (fun _ _ _ => false) (fun _ _ s => s) := by
  constructor
  · intro c
    exact ⟨false, rfl⟩
  · intro h
    have wrong : false = true := h () true trivial
    contradiction

-- A fully reviewed old cut cannot certify the same named obligation at a
-- new cut when a relevant observation changes. Valid transport would need
-- a separate refinement/readset theorem rather than a Host ACK.
theorem stale_exact_subject_review_insufficient :
    DemandEquivalent false (fun (_ : Unit) (_ : Unit) => True)
      (fun _ _ _ => false) (fun cut _ _ => cut) ∧
    ¬ DemandEquivalent true (fun (_ : Unit) (_ : Unit) => True)
      (fun _ _ _ => false) (fun cut _ _ => cut) := by
  constructor
  · intro _ _ _
    rfl
  · intro h
    have wrong : false = true := h () () trivial
    contradiction

end OrdivonR21.RetirementClosure

#print axioms OrdivonR21.RetirementClosure.no_live_consumer_if_closed_and_current
#print axioms OrdivonR21.RetirementClosure.no_match_without_coverage_is_not_safe
#print axioms OrdivonR21.RetirementClosure.new_edge_invalidates_old_negative_observation
#print axioms OrdivonR21.RetirementClosure.new_live_consumer_invalidates_old_negative_observation
#print axioms OrdivonR21.RetirementClosure.equivalent_of_qualified_review_cover
#print axioms OrdivonR21.RetirementClosure.one_required_counterexample_refutes_equivalence
#print axioms OrdivonR21.RetirementClosure.named_consumer_coverage_without_scenarios_insufficient
#print axioms OrdivonR21.RetirementClosure.stale_exact_subject_review_insufficient

-- Stateful/effectful relation for this particular model.
-- I,O,S,pre,post,visible eff are instantiated here. Invariants, cost,
-- epsilon, provenance, unfold and installed environment remain separate.
namespace OrdivonR21

structure ObservableStep (σ ι ο ε : Type) where
  enabled : σ → ι → Prop
  step : σ → ι → ο → ε → σ → Prop

-- The relation is NEW concrete state -> OLD abstract state. An old input
-- must remain accepted; a visible output must actually be produced; and
-- every new visible response/effect must match an old transition.
-- Strict one-step observations: no claims about hidden/stuttering actions,
-- fairness, divergence, resource budgets or installed Rust behavior.
def StepRefines {σNew σOld ι ο ε : Type}
    (new : ObservableStep σNew ι ο ε)
    (old : ObservableStep σOld ι ο ε)
    (related : σNew → σOld → Prop) : Prop :=
  (∀ n o i, related n o → old.enabled o i → new.enabled n i) ∧
  (∀ n o i, related n o → old.enabled o i →
    ∃ output effect n', new.step n i output effect n') ∧
  (∀ n o i output effect n', related n o → old.enabled o i →
    new.step n i output effect n' →
    ∃ o', old.step o i output effect o' ∧ related n' o')

theorem step_refinement_has_real_progress {σNew σOld ι ο ε : Type}
    (new : ObservableStep σNew ι ο ε)
    (old : ObservableStep σOld ι ο ε)
    (related : σNew → σOld → Prop)
    (h : StepRefines new old related)
    (n : σNew) (o : σOld) (i : ι)
    (hRelated : related n o) (hEnabled : old.enabled o i) :
    ∃ output effect n', new.step n i output effect n' :=
  h.2.1 n o i hRelated hEnabled

theorem step_refinement_preserves_two_visible_effects
    {σNew σOld ι ο ε : Type}
    (new : ObservableStep σNew ι ο ε)
    (old : ObservableStep σOld ι ο ε)
    (related : σNew → σOld → Prop)
    (h : StepRefines new old related)
    (n n' n'' : σNew) (o : σOld) (i₁ i₂ : ι)
    (y₁ y₂ : ο) (effect₁ effect₂ : ε)
    (hRelated : related n o) (hFirstEnabled : old.enabled o i₁)
    (hSecondEnabled : ∀ oldNext, old.step o i₁ y₁ effect₁ oldNext →
      old.enabled oldNext i₂)
    (hNewFirst : new.step n i₁ y₁ effect₁ n')
    (hNewSecond : new.step n' i₂ y₂ effect₂ n'') :
    ∃ o' o'', old.step o i₁ y₁ effect₁ o' ∧
      old.step o' i₂ y₂ effect₂ o'' ∧ related n'' o'' := by
  obtain ⟨o', hOldFirst, hRelatedNext⟩ :=
    h.2.2 n o i₁ y₁ effect₁ n' hRelated hFirstEnabled hNewFirst
  obtain ⟨o'', hOldSecond, hRelatedFinal⟩ :=
    h.2.2 n' o' i₂ y₂ effect₂ n'' hRelatedNext
      (hSecondEnabled o' hOldFirst) hNewSecond
  exact ⟨o', o'', hOldFirst, hOldSecond, hRelatedFinal⟩

-- A safety-only simulation permits a new component that never responds,
-- since EVERY new effect is vacuously matched when there are no new effects.
-- The full StepRefines progress clause rejects this counterexample.
theorem vacuous_effect_safety_cannot_prove_step_refinement :
    ∃ (old new : ObservableStep Unit Unit Unit Unit),
      (∀ n o i y effect n', new.step n i y effect n' →
        ∃ o', old.step o i y effect o' ∧ True) ∧
      ¬ StepRefines new old (fun _ _ => True) := by
  let old : ObservableStep Unit Unit Unit Unit := {
    enabled := fun _ _ => True
    step := fun _ _ _ _ _ => True
  }
  let new : ObservableStep Unit Unit Unit Unit := {
    enabled := fun _ _ => True
    step := fun _ _ _ _ _ => False
  }
  refine ⟨old, new, ?_, ?_⟩
  · intro _ _ _ _ _ _ hImpossible
    exact False.elim hImpossible
  · intro h
    obtain ⟨_, _, _, hImpossible⟩ :=
      h.2.1 () () () True.intro True.intro
    exact hImpossible


-- StepRefines alone can be satisfied by an empty state relation. Initial
-- admissibility is a separate requirement for a real consumer.
theorem empty_relation_satisfies_step_refinement
    {σNew σOld ι ο ε : Type}
    (new : ObservableStep σNew ι ο ε)
    (old : ObservableStep σOld ι ο ε) :
    StepRefines new old (fun _ _ => False) := by
  constructor
  · intro _ _ _ hRelated
    exact False.elim hRelated
  constructor
  · intro _ _ _ hRelated
    exact False.elim hRelated
  · intro _ _ _ _ _ _ hRelated
    exact False.elim hRelated

-- Derived initial-state coverage, not another coordinate of R2.1.
def InitialCoverage {σNew σOld : Type}
    (newInitial : σNew → Prop) (oldInitial : σOld → Prop)
    (related : σNew → σOld → Prop) : Prop :=
  ∀ oldState, oldInitial oldState →
    ∃ newState, newInitial newState ∧ related newState oldState

theorem initial_coverage_supplies_related_state
    {σNew σOld : Type}
    (newInitial : σNew → Prop) (oldInitial : σOld → Prop)
    (related : σNew → σOld → Prop)
    (hOld : ∃ oldState, oldInitial oldState)
    (hCoverage : InitialCoverage newInitial oldInitial related) :
    ∃ newState oldState, newInitial newState ∧
      oldInitial oldState ∧ related newState oldState := by
  obtain ⟨oldState, hOldState⟩ := hOld
  obtain ⟨newState, hNewState, hRelated⟩ :=
    hCoverage oldState hOldState
  exact ⟨newState, oldState, hNewState, hOldState, hRelated⟩

theorem empty_relation_fails_real_initial_coverage :
    ¬ InitialCoverage
      (fun _ : Unit => True) (fun _ : Unit => True)
      (fun _ _ => False) := by
  intro hCoverage
  obtain ⟨_, _, impossible⟩ := hCoverage () True.intro
  exact impossible

#print axioms empty_relation_satisfies_step_refinement
#print axioms initial_coverage_supplies_related_state
#print axioms empty_relation_fails_real_initial_coverage

end OrdivonR21

-- Scope: extensional set membership, with a separate presence bit for empty keys.
-- Does not model allocator failure, Rust implementation or physical effects.
namespace EvidenceUnion
def Cell (α : Type) := Option (α → Prop)
def member {α : Type} (c : Cell α) (x : α) : Prop :=
  match c with
  | none => False
  | some s => s x
def present {α : Type} (c : Cell α) : Bool := c.isSome
def old {α : Type} (c : Cell α) (m : α → Prop) : Cell α :=
  some (fun x => member c x ∨ m x)
def new {α : Type} (c : Cell α) (m : α → Prop) : Cell α :=
  match c with
  | none => some m
  | some s => some (fun x => s x ∨ m x)
def equiv {α : Type} (a b : Cell α) : Prop :=
  present a = present b ∧ ∀ x, member a x ↔ member b x
theorem step_equiv {α : Type} (c : Cell α) (m : α → Prop) :
    equiv (old c m) (new c m) := by
  cases c with
  | none =>
    constructor
    · rfl
    · intro x
      change (False ∨ m x) ↔ m x
      exact ⟨fun h => h.elim False.elim id, Or.inr⟩
  | some s =>
    exact ⟨rfl, fun _ => Iff.rfl⟩
theorem new_congr {α : Type} (a b : Cell α) (m : α → Prop)
    (h : equiv a b) : equiv (new a m) (new b m) := by
  cases a with
  | none =>
    cases b with
    | none => exact ⟨rfl, fun _ => Iff.rfl⟩
    | some b => have h' := h.1; contradiction
  | some a =>
    cases b with
    | none => have h' := h.1; contradiction
    | some b =>
      refine ⟨rfl, ?_⟩
      intro x
      change (a x ∨ m x) ↔ (b x ∨ m x)
      exact or_congr (h.2 x) Iff.rfl
theorem equiv_trans {α : Type} {a b c : Cell α}
    (h : equiv a b) (k : equiv b c) : equiv a c :=
  ⟨h.1.trans k.1, fun x => (h.2 x).trans (k.2 x)⟩
theorem trace_refinement {α : Type} (ms : List (α → Prop))
    (a b : Cell α) (h : equiv a b) :
    equiv (ms.foldl old a) (ms.foldl new b) := by
  induction ms generalizing a b with
  | nil => exact h
  | cons m rest ih =>
    exact ih (old a m) (new b m) (equiv_trans (step_equiv a m) (new_congr a b m h))
theorem empty_key_observable {α : Type} :
    ¬ equiv (none : Cell α) (some (fun _ => False)) := by
  intro h
  have h' := h.1
  contradiction
#print axioms step_equiv
#print axioms trace_refinement
#print axioms empty_key_observable
end EvidenceUnion

-- The caller supplies the real Git delta (both sides of a rename), head
-- source_partition matches and the existing execution-path check. The model
-- makes no claim about Git decoding, speculative paths or task execution.
namespace OrdivonR21.GitPathAdmission

inductive Change where
  | present (labels : List String)
  | deleted

structure Input where
  change : Change
  projectOK : Bool

def uniqueNow : Change → Bool
  | .present [_] | .deleted => true
  | .present _ => false

def covered : Change → Prop
  | .present labels => ∃ label, labels = [label]
  | .deleted => True

theorem uniqueNow_iff (c : Change) : uniqueNow c ↔ covered c := by
  cases c with
  | deleted => simp [uniqueNow, covered]
  | present xs =>
    cases xs with
    | nil => simp [uniqueNow, covered]
    | cons x rest => cases rest <;> simp [uniqueNow, covered]

variable {Plan : Type} (observe : String → Input) (previous : List String → Option Plan)

def ready (paths : List String) : Bool :=
  paths.all fun p => (observe p).projectOK && uniqueNow (observe p).change

def project (paths : List String) : Option Plan :=
  if ready observe paths then previous paths else none

theorem ready_iff (paths : List String) :
    ready observe paths ↔ ∀ p ∈ paths, (observe p).projectOK ∧ covered (observe p).change := by
  simp [ready, List.all_eq_true, uniqueNow_iff]

-- Rejection is an observable result. Do not discard invalid inputs by
-- narrowing the contract's assumption or filtering paths before selection.
def contract : IOContract (List String) (Option Plan) where
  assume _ := True
  guarantee paths output := ∀ plan, output = some plan ↔ previous paths = some plan ∧
    ∀ p ∈ paths, (observe p).projectOK ∧ covered (observe p).change

theorem exact : Implements (contract observe previous)
    (fun paths output => output = project observe previous paths) := by
  constructor
  · intro paths output _ same plan
    rw [same, ← ready_iff]
    by_cases h : ready observe paths <;> simp [project, h]
  · exact fun paths _ => ⟨_, rfl⟩

theorem batch (xs ys : List String) :
    ready observe (xs ++ ys) = (ready observe xs && ready observe ys) := by
  simp [ready]

theorem same_members {xs ys : List String} (members : ∀ p, p ∈ xs ↔ p ∈ ys) :
    ready observe xs = ready observe ys := by
  apply Bool.eq_iff_iff.mpr
  simp only [ready_iff, members]

theorem one_bad_path {paths : List String} {p : String} (member : p ∈ paths)
    (bad : (observe p).projectOK = false ∨ ¬ covered (observe p).change) :
    project observe previous paths = none := by
  have denied : ¬ ready observe paths := by
    intro ok
    obtain ⟨registered, unique⟩ := (ready_iff observe paths).mp ok p member
    exact bad.elim (fun reject => Bool.noConfusion (registered.symm.trans reject)) (· unique)
  simp [project, denied]

theorem previous_rejection (paths : List String) (rejected : previous paths = none) :
    project observe previous paths = none := by
  simp [project, rejected]

theorem keep_deletion (p : String) (paths : List String)
    (gone : (observe p).change = .deleted) :
    project observe previous (p :: paths) =
      if (observe p).projectOK && ready observe paths then previous (p :: paths) else none := by
  simp [project, ready, gone, uniqueNow]

private def fixture : String → Input
  | "old" => ⟨.deleted, true⟩
  | "blocked" => ⟨.deleted, false⟩
  | "region" => ⟨.present ["REGION:ordinary"], true⟩
  | "restricted" => ⟨.present ["REGION:ordinary"], false⟩
  | "gap" => ⟨.present [], true⟩
  | "overlap" => ⟨.present ["a", "b"], true⟩
  | _ => ⟨.present ["ROOT:current"], true⟩

example : project fixture some ["old", "new"] = some ["old", "new"] := by decide
example : project fixture some ["old", "gap", "new"] = none := by decide
example : project fixture some ["new", "overlap"] = none := by decide
example : project fixture some ["region"] = some ["region"] := by decide
example : project fixture some ["restricted"] = none := by decide
example : project fixture some ["blocked"] = none := by decide

#print axioms exact
#print axioms one_bad_path
#print axioms keep_deletion
end OrdivonR21.GitPathAdmission

namespace OrdivonR21.MiseInputs

-- Inputs denote path predicates on the subject commit. The finite Git/Mise
-- differential checks interpretation of declarations separately.
variable {Project Path : Type} (shared : Path → Bool)
  (localOrMoved inputs : Project → Path → Bool)

def impacted (p : Project) (delta : List Path) : Bool :=
  delta.any fun x => shared x || localOrMoved p x || inputs p x

theorem batch (p : Project) (xs ys : List Path) :
    impacted shared localOrMoved inputs p (xs ++ ys) =
      (impacted shared localOrMoved inputs p xs || impacted shared localOrMoved inputs p ys) := by
  simp [impacted]

theorem congruent (before : Project → Path → Bool) (p : Project) (delta : List Path)
    (same : ∀ x ∈ delta, inputs p x = before p x) :
    impacted shared localOrMoved inputs p delta = impacted shared localOrMoved before p delta := by
  induction delta with
  | nil => rfl
  | cons x xs ih =>
    have rest := ih (fun y hy => same y (List.mem_cons_of_mem x hy))
    simp only [impacted, List.any_cons] at rest ⊢
    rw [rest, same x (by simp)]

theorem direct (p : Project) (delta : List Path) (x : Path) (changed : x ∈ delta)
    (read : inputs p x = true) :
    impacted shared localOrMoved inputs p delta = true := by
  exact List.any_eq_true.mpr ⟨x, changed, by simp [read]⟩

theorem preserve (p : Project) (delta : List Path) (x : Path) (changed : x ∈ delta)
    (existing : shared x || localOrMoved p x) :
    impacted shared localOrMoved inputs p delta = true := by
  exact List.any_eq_true.mpr ⟨x, changed, by simp [existing]⟩

#print axioms batch
#print axioms congruent
#print axioms direct
#print axioms preserve
end OrdivonR21.MiseInputs
