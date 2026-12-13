import RecursiveLegoRefinement

namespace OrdivonR21

-- Property-scoped frame rule for an environment-dependent LEGO boundary.
-- A source hash alone cannot discharge readset coverage, changed-ref
-- detection, runtime authority or the refinement of the concrete adapter.
-- These are EXPLICIT hypotheses; the Lean kernel only transfers the claim
-- under these hypotheses. This reuses R2.1 contracts, not a new calculus.

def AgreesOn {Ref Value : Type}
    (read : Ref → Prop) (oldEnv newEnv : Ref → Value) : Prop :=
  ∀ ref, read ref → oldEnv ref = newEnv ref

def ReadsetDetermines {Ref Value Observation : Type}
    (read : Ref → Prop)
    (observe : (Ref → Value) → Observation) : Prop :=
  ∀ oldEnv newEnv, AgreesOn read oldEnv newEnv →
    observe oldEnv = observe newEnv

def DirectlyAffected {Ref : Type}
    (read changed : Ref → Prop) : Prop :=
  ∃ ref, read ref ∧ changed ref

-- A qualified negative-miss witness is a constructive frame condition:
-- every *unmarked* Ref has demonstrably equal values across the two worlds.
-- It is stronger as an evidence interface than treating caller-declared
-- 'no observed difference' as a full proof of readset closure.
theorem no_hit_implies_agreement
    {Ref Value : Type}
    (read changed : Ref → Prop)
    (oldEnv newEnv : Ref → Value)
    (unchangedIfNotMarked :
      ∀ ref, ¬ changed ref → oldEnv ref = newEnv ref)
    (noHit : ¬ DirectlyAffected read changed) :
    AgreesOn read oldEnv newEnv := by
  intro ref isRead
  apply unchangedIfNotMarked ref
  intro isChanged
  exact noHit ⟨ref, isRead, isChanged⟩

-- This is the precise boundary at which a changed implementation can be
-- opaque to a consumer. It does NOT construct the readset or prove
-- ReadsetDetermines for any actual Rust/TS/Python implementation.
theorem property_scoped_reuse_if_frame_qualified
    {Ref Value Observation : Type}
    (read changed : Ref → Prop)
    (oldEnv newEnv : Ref → Value)
    (observe : (Ref → Value) → Observation)
    (consumerProperty : Observation → Prop)
    (readsetComplete : ReadsetDetermines read observe)
    (unchangedIfNotMarked :
      ∀ ref, ¬ changed ref → oldEnv ref = newEnv ref)
    (noHit : ¬ DirectlyAffected read changed)
    (oldProof : consumerProperty (observe oldEnv)) :
    consumerProperty (observe newEnv) := by
  have hAgree :=
    no_hit_implies_agreement read changed oldEnv newEnv unchangedIfNotMarked noHit
  have hSame : observe oldEnv = observe newEnv :=
    readsetComplete oldEnv newEnv hAgree
  exact hSame ▸ oldProof

-- Source declarations are not automatically complete. This is a checked
-- countermodel: untracked authority:credential flips while the tracked
-- config:proxy remains equal, changing the consumer's observed effect.
theorem omitted_dependency_invalidates_unqualified_frame :
    ∃ (read : Bool → Prop) (oldEnv newEnv : Bool → Bool)
      (observe : (Bool → Bool) → Bool),
      AgreesOn read oldEnv newEnv ∧
      observe oldEnv ≠ observe newEnv := by
  refine ⟨(fun ref => ref = false),
    (fun _ => false), (fun ref => ref),
    (fun environment => environment true), ?_, ?_⟩
  · intro ref isRead
    cases ref with
    | false => rfl
    | true => cases isRead
  · decide

-- R2.1 environment qualifier refinement for the actual native Formal
-- consumer: loader state is an independent read dependency of a process
-- verdict, even when the selected executable bytes stay unchanged.
-- This is a two-Ref MODEL counterexample; it does not attest libc/ELF.
namespace FormalLoaderFrame

def verdict (environment : Bool → Bool) : Bool :=
  environment false && environment true

theorem same_entrypoint_does_not_preserve_loader_dependent_verdict :
    ∃ (before after : Bool → Bool),
      before false = after false ∧
      verdict before ≠ verdict after := by
  refine ⟨(fun _ => true), (fun ref => if ref then false else true),
    rfl, ?_⟩
  decide

-- To reuse a bounded process-verdict property, this consumer needs an
-- actual frame obligation for BOTH entrypoint and loader dependency.
theorem qualified_binary_and_loader_frame_preserves_verdict
    (before after : Bool → Bool)
    (binaryStable : before false = after false)
    (loaderStable : before true = after true) :
    verdict before = verdict after := by
  simp only [verdict, binaryStable, loaderStable]

end FormalLoaderFrame

#print axioms OrdivonR21.FormalLoaderFrame.same_entrypoint_does_not_preserve_loader_dependent_verdict
#print axioms OrdivonR21.FormalLoaderFrame.qualified_binary_and_loader_frame_preserves_verdict


-- Interface output alone is NOT full R2.1 behavior: an adapter may return
-- the same Unit response while its external-effect flag changes from
-- "not authorized" to "effect performed". The existing contract refinement
-- law rejects this as a substitution for the old consumer.
theorem data_equal_but_effect_changed_is_not_refinement :
    ∃ (oldContract newContract : IOContract Unit (Unit × Bool)),
      ¬ Refines newContract oldContract := by
  let oldContract : IOContract Unit (Unit × Bool) := {
    assume := fun _ => True
    guarantee := fun _ out => out.2 = false
  }
  let newContract : IOContract Unit (Unit × Bool) := {
    assume := fun _ => True
    guarantee := fun _ out => out.2 = true
  }
  refine ⟨oldContract, newContract, ?_⟩
  intro hRefines
  have hFalse : (true : Bool) = false :=
    hRefines.2 () ((), true) True.intro rfl
  cases hFalse

-- Equal endpoint snapshots can hide a transient authorization revocation
-- between observations. A time-continuity witness is an independent
-- premise; pairwise equality of point samples is not such a witness.
theorem endpoint_snapshots_do_not_prove_continuity :
    ∃ (trace : Fin 3 → Bool),
      trace 0 = trace 2 ∧ trace 1 ≠ trace 0 := by
  refine ⟨(fun t : Fin 3 => match t.val with
    | 1 => true
    | _ => false), ?_, ?_⟩
  · rfl
  · intro impossible
    cases impossible


-- A SECOND independent counterexample: the readset itself is correct, but
-- the change detector omitted a changed tracked source. A negative "no hit"
-- report cannot establish stable consumer behavior without changedCoversDelta.
theorem omitted_changed_source_invalidates_no_hit :
    ∃ (read changed : Bool → Prop) (oldEnv newEnv : Bool → Bool)
      (observe : (Bool → Bool) → Bool),
      ReadsetDetermines read observe ∧
      ¬ DirectlyAffected read changed ∧
      observe oldEnv ≠ observe newEnv := by
  refine ⟨(fun ref => ref = true), (fun ref => ref = false),
    (fun _ => false), (fun ref => ref), (fun env => env true), ?_, ?_, ?_⟩
  · intro oldEnv newEnv hAgreement
    exact hAgreement true rfl
  · intro hHit
    obtain ⟨ref, inRead, isChanged⟩ := hHit
    cases ref with
    | false => cases inRead
    | true => cases isChanged
  · decide

-- R2.1 scoped changed-source completeness is a set obligation, independent
-- of queue task selection. Observed source paths are a subset of real Git
-- changes; when source membership is decidable, no missing source is exactly
-- the condition needed to call the scope complete. This theorem does NOT
-- qualify whether the Python/Git producer discovered the *actual* paths.
theorem scoped_git_complete_iff_no_unobserved
    {Path : Type} (changed observed : Path → Prop)
    (observedIsChanged : ∀ path, observed path → changed path)
    (decObserved : ∀ path, Decidable (observed path)) :
    (∀ path, changed path ↔ observed path) ↔
      ¬ ∃ path, changed path ∧ ¬ observed path := by
  constructor
  · intro complete ⟨path, isChanged, isMissing⟩
    exact isMissing ((complete path).mp isChanged)
  · intro noMissing path
    constructor
    · intro isChanged
      letI := decObserved path
      by_cases isObserved : observed path
      · exact isObserved
      · exact False.elim (noMissing ⟨path, isChanged, isObserved⟩)
    · exact observedIsChanged path

-- Two genuinely changed paths may map to the SAME mandatory task. The
-- selected task image can therefore be identical even if an entire changed
-- source path has been omitted. Comparing task lists is NOT a lawful bridge
-- from task-set equality to SourceCut membership completeness.
theorem equal_task_images_can_hide_unobserved_git_source :
    ∃ (changed observed : Bool → Prop) (task : Bool → Bool),
      (∀ path, observed path → changed path) ∧
      (∀ t : Bool,
        (∃ path, changed path ∧ task path = t) ↔
        (∃ path, observed path ∧ task path = t)) ∧
      (∃ path, changed path ∧ ¬ observed path) := by
  refine ⟨(fun _ => True), (fun path => path = false),
    (fun _ => true), ?_, ?_, ?_⟩
  · intro path _
    trivial
  · decide
  · refine ⟨true, True.intro, ?_⟩
    decide

-- The admitted assumptions are not vacuous: disjoint source mutation
-- plus a complete property-specific readset permits reusing the *model*
-- consumer property without inspecting the mutated unrelated source.
theorem independent_config_change_preserves_model_property :
    let oldEnv : Bool → Bool := fun _ => false
    let newEnv : Bool → Bool := fun ref => if ref then false else true
    (fun env : Bool → Bool => env true) newEnv =
      (fun env : Bool → Bool => env true) oldEnv := by
  intro oldEnv newEnv
  have hFrame :
      ReadsetDetermines (fun ref : Bool => ref = true)
        (fun env : Bool → Bool => env true) := by
    intro before after agree
    exact agree true rfl
  have hNoFalseNegative :
      ∀ ref : Bool, ¬ ref = false → oldEnv ref = newEnv ref := by
    intro ref notMarked
    cases ref with
    | false => exact False.elim (notMarked rfl)
    | true => rfl
  have hNoHit :
      ¬ DirectlyAffected (fun ref : Bool => ref = true)
        (fun ref => ref = false) := by
    intro h
    obtain ⟨ref, inRead, changed⟩ := h
    cases ref with
    | false => cases inRead
    | true => cases changed
  exact property_scoped_reuse_if_frame_qualified
    (read := fun ref : Bool => ref = true)
    (changed := fun ref : Bool => ref = false)
    (oldEnv := oldEnv)
    (newEnv := newEnv)
    (observe := fun env : Bool → Bool => env true)
    (consumerProperty :=
      fun value => value = (fun env : Bool → Bool => env true) oldEnv)
    hFrame hNoFalseNegative hNoHit rfl

-- Negative universal statements are themselves kernel-checked: omitting a
-- required frame or temporal condition is mathematically FALSE, not UNKNOWN.
theorem unqualified_frame_is_false :
    ¬ (∀ (read : Bool → Prop) (oldEnv newEnv : Bool → Bool)
        (observe : (Bool → Bool) → Bool),
        AgreesOn read oldEnv newEnv →
        observe oldEnv = observe newEnv) := by
  intro universal
  obtain ⟨read, oldEnv, newEnv, observe, hAgrees, hDiffers⟩ :=
    omitted_dependency_invalidates_unqualified_frame
  exact hDiffers (universal read oldEnv newEnv observe hAgrees)

theorem endpoint_equality_cannot_prove_full_time_continuity :
    ¬ (∀ (trace : Fin 3 → Bool), trace 0 = trace 2 →
       trace 1 = trace 0) := by
  intro universal
  obtain ⟨trace, hEndpoints, hMiddle⟩ :=
    endpoint_snapshots_do_not_prove_continuity
  exact hMiddle (universal trace hEndpoints)


-- FORMAL BRIDGE between the already-proved typed dependency graph and a
-- consumer-specific property frame. An edge is prerequisite -> consumer;
-- correctness of this graph against the ACTUAL implementation readset is an
-- explicit prerequisite, NOT inferred from path/Owner names or test PASS.
theorem graph_reuse_candidate_excludes_direct_readset_change
    {Ref : Type}
    (dependency : Ref → Ref → Prop)
    (changed unresolved read : Ref → Prop) (consumer : Ref)
    (readsHaveEdges : ∀ ref, read ref → dependency ref consumer)
    (candidate : StandsAt dependency changed unresolved consumer
      .reuseCandidate) :
    ¬ DirectlyAffected read (fun ref => changed ref ∨ unresolved ref) := by
  intro hHit
  obtain ⟨ref, hRead, hVariation⟩ := hHit
  have hEdge := readsHaveEdges ref hRead
  cases hVariation with
  | inl hChanged =>
      have reached : ImpactReach dependency changed consumer :=
        ImpactReach.successor ref consumer
          (ImpactReach.origin ref hChanged) hEdge
      exact candidate.1 reached
  | inr hUnresolved =>
      have reached : ImpactReach dependency unresolved consumer :=
        ImpactReach.successor ref consumer
          (ImpactReach.origin ref hUnresolved) hEdge
      exact candidate.2 reached

-- Under the required semantic implementation/refinement premises,
-- the (graph-only!) REUSE_CANDIDATE is sufficient for preserving a previously
-- proved, property-scoped mathematical goal. It is not domain acceptance or
-- an installed-program guarantee unless every premise is separately proved.
theorem graph_reuse_preserves_property_if_qualified
    {Ref Value Observation : Type}
    (dependency : Ref → Ref → Prop)
    (changed unresolved read : Ref → Prop) (consumer : Ref)
    (oldEnv newEnv : Ref → Value)
    (observe : (Ref → Value) → Observation)
    (consumerProperty : Observation → Prop)
    (readsHaveEdges : ∀ ref, read ref → dependency ref consumer)
    (readsetComplete : ReadsetDetermines read observe)
    (variationCoversDelta :
      ∀ ref, ¬ (changed ref ∨ unresolved ref) →
        oldEnv ref = newEnv ref)
    (candidate : StandsAt dependency changed unresolved consumer
      .reuseCandidate)
    (oldProof : consumerProperty (observe oldEnv)) :
    consumerProperty (observe newEnv) := by
  exact property_scoped_reuse_if_frame_qualified
    read (fun ref => changed ref ∨ unresolved ref)
    oldEnv newEnv observe consumerProperty
    readsetComplete variationCoversDelta
    (graph_reuse_candidate_excludes_direct_readset_change
      dependency changed unresolved read consumer readsHaveEdges candidate)
    oldProof

-- Constructive negative witness: the source change IS listed, the readset
-- IS correct, but the consumer edge is absent. The graph returns a reuse
-- candidate anyway while the actual observable flips. Thus a proof about
-- reachable declared nodes cannot prove real read-edge coverage.
theorem missing_consumer_edge_invalidates_graph_reuse :
    ∃ (dependency : Bool → Bool → Prop)
      (changed unresolved read : Bool → Prop)
      (consumer : Bool)
      (oldEnv newEnv : Bool → Bool)
      (observe : (Bool → Bool) → Bool),
      StandsAt dependency changed unresolved consumer .reuseCandidate ∧
      ReadsetDetermines read observe ∧
      (∀ ref, ¬ (changed ref ∨ unresolved ref) →
        oldEnv ref = newEnv ref) ∧
      observe oldEnv ≠ observe newEnv := by
  refine ⟨(fun _ _ => False), (fun ref => ref = true),
    (fun _ => False), (fun ref => ref = true), false,
    (fun _ => false), (fun ref => ref),
    (fun env => env true), ?_, ?_, ?_, ?_⟩
  · constructor
    · intro hReach
      cases hReach with
      | origin _ hChanged => cases hChanged
      | successor _ _ _ hEdge => exact False.elim hEdge
    · intro hReach
      cases hReach with
      | origin _ hUnresolved => exact False.elim hUnresolved
      | successor _ _ _ hEdge => exact False.elim hEdge
  · intro before after hAgree
    exact hAgree true rfl
  · intro ref noVariation
    cases ref with
    | false => rfl
    | true => exact False.elim (noVariation (Or.inl rfl))
  · decide

-- R2.1 original-repository history closure: Git ancestry may be checked on
-- a shallow repository which suppresses real parent edges. A positive path
-- witnessed in the partial graph remains a positive path in the complete
-- graph; a negative result is NOT a certificate of non-ancestry. This
-- distinction affects historical evidence admission and proof currentness.
--
-- NOTE: this is only an abstract graph-contract theorem. It does NOT show
-- that the actual Git objects, source repository identity, immutable import
-- bytes, or current implementation were qualified by the Python verifier.
inductive GitParentReach {Commit : Type}
    (parent : Commit → Commit → Prop) : Commit → Commit → Prop
  | refl (commit : Commit) : GitParentReach parent commit commit
  | step {older middle newer : Commit} :
      GitParentReach parent older middle →
      parent middle newer →
      GitParentReach parent older newer

theorem observed_git_ancestor_implies_actual
    {Commit : Type} (actual observed : Commit → Commit → Prop)
    (observedSubset : ∀ a b, observed a b → actual a b)
    {older newer : Commit}
    (observedPath : GitParentReach observed older newer) :
    GitParentReach actual older newer := by
  induction observedPath with
  | refl =>
      exact GitParentReach.refl _
  | step previous edge ih =>
      exact GitParentReach.step ih (observedSubset _ _ edge)

theorem complete_git_edges_transfer_actual_ancestry
    {Commit : Type} (actual observed : Commit → Commit → Prop)
    (actualCovered : ∀ a b, actual a b → observed a b)
    {older newer : Commit}
    (actualPath : GitParentReach actual older newer) :
    GitParentReach observed older newer := by
  exact observed_git_ancestor_implies_actual observed actual
    actualCovered actualPath

theorem empty_git_parent_edges_only_refl
    {Commit : Type} {older newer : Commit}
    (path : GitParentReach (fun _ _ => False) older newer) :
    older = newer := by
  induction path with
  | refl => rfl
  | step _ edge _ => exact False.elim edge

-- Non-vacuous countermodel: the complete graph has one real parent link
-- false -> true, the shallow graph sees no links, and therefore reports a
-- negative ancestry relation which is false in the full graph.
theorem shallow_git_non_ancestor_is_not_authoritative :
    ∃ (actual observed : Bool → Bool → Prop),
      (∀ a b, observed a b → actual a b) ∧
      GitParentReach actual false true ∧
      ¬ GitParentReach observed false true := by
  refine ⟨(fun a b => a = false ∧ b = true),
    (fun _ _ => False), ?_, ?_, ?_⟩
  · intro _ _ h
    exact False.elim h
  · exact GitParentReach.step (GitParentReach.refl false) ⟨rfl, rfl⟩
  · intro shallowPath
    exact (by decide : false ≠ true)
      (empty_git_parent_edges_only_refl shallowPath)

-- Distinguish a proven negative ancestor answer from merely having no
-- observable path: a negative answer transfers ONLY if the necessary
-- complete-history/parent-edge inclusion premise was discharged.
theorem qualified_git_non_ancestor_if_complete
    {Commit : Type} (actual observed : Commit → Commit → Prop)
    (actualCovered : ∀ a b, actual a b → observed a b)
    {older newer : Commit}
    (noObservedPath : ¬ GitParentReach observed older newer) :
    ¬ GitParentReach actual older newer := by
  intro actualPath
  exact noObservedPath
    (complete_git_edges_transfer_actual_ancestry actual observed
      actualCovered actualPath)

-- R2.1 successor-evaluation *necessary* source identity condition.
-- An external-to-candidate label cannot coexist with an anchor whose
-- declared controlling owner is the very candidate under evaluation.
-- This predicate does NOT establish authenticated external independence:
-- a second distinct string can still be a forged or candidate-controlled
-- identity; owner attestation and domain semantics remain UNKNOWN.
def ExternalAnchorIdentityConsistent {Identity : Type}
    (candidate owner : Identity) (claimedExternal : Prop) : Prop :=
  claimedExternal → owner ≠ candidate

theorem declared_external_anchor_cannot_be_self_owned {Identity : Type}
    (candidate owner : Identity)
    (hConsistent : ExternalAnchorIdentityConsistent candidate owner True) :
    owner ≠ candidate :=
  hConsistent True.intro

theorem self_owned_external_anchor_is_inconsistent {Identity : Type}
    (candidate : Identity) :
    ¬ ExternalAnchorIdentityConsistent candidate candidate True := by
  intro hQualified
  exact (hQualified True.intro) rfl

-- Independent negative witness: accepting the external relation label alone
-- for every identity is false. At least one owner/candidate alias makes it
-- logically impossible to claim independence on that exact identity basis.
theorem relation_label_alone_cannot_certify_external_identity :
    ¬ (∀ (candidate owner : Bool), ExternalAnchorIdentityConsistent candidate owner True) := by
  intro h
  exact self_owned_external_anchor_is_inconsistent true (h true true)

end OrdivonR21

#print axioms OrdivonR21.observed_git_ancestor_implies_actual
#print axioms OrdivonR21.shallow_git_non_ancestor_is_not_authoritative
#print axioms OrdivonR21.qualified_git_non_ancestor_if_complete
#print axioms OrdivonR21.scoped_git_complete_iff_no_unobserved
#print axioms OrdivonR21.equal_task_images_can_hide_unobserved_git_source
#print axioms OrdivonR21.graph_reuse_candidate_excludes_direct_readset_change
#print axioms OrdivonR21.graph_reuse_preserves_property_if_qualified
#print axioms OrdivonR21.missing_consumer_edge_invalidates_graph_reuse

#print axioms OrdivonR21.declared_external_anchor_cannot_be_self_owned
#print axioms OrdivonR21.self_owned_external_anchor_is_inconsistent
#print axioms OrdivonR21.relation_label_alone_cannot_certify_external_identity


-- Restricted communication core LEGO: every "reply_to" edge must point to
-- an already committed, earlier Host Message sequence.  It does not constrain
-- "references", "about", or other graph relations.
-- Reply edges strictly descend in the immutable ordinal order.
-- This is a mathematical model, NOT automatic implementation refinement of
-- Python/psycopg or a claim that PostgreSQL commits by sequence order.
namespace OrdivonR21.CausalReply

def Qualified {Ref : Type} (ordinal : Ref → Int)
    (reply : Ref → Ref → Prop) : Prop :=
  ∀ source target, reply source target → ordinal target < ordinal source

theorem causal_chain_descends {Ref : Type}
    (ordinal : Ref → Int) (reply : Ref → Ref → Prop)
    (hQualified : Qualified ordinal reply)
    {source target : Ref} (hPath : Relation.TransGen reply source target) :
    ordinal target < ordinal source := by
  induction hPath with
  | single hEdge =>
      exact hQualified _ _ hEdge
  | tail hPrefix hFinal ih =>
      exact Int.lt_trans (hQualified _ _ hFinal) ih

theorem qualified_reply_graph_acyclic {Ref : Type}
    (ordinal : Ref → Int) (reply : Ref → Ref → Prop)
    (hQualified : Qualified ordinal reply) (source : Ref) :
    ¬ Relation.TransGen reply source source := by
  intro hCycle
  have hDescending : ordinal source < ordinal source :=
    causal_chain_descends ordinal reply hQualified hCycle
  exact (Int.lt_irrefl _ hDescending)

theorem guarded_append_preserves_qualification {Ref : Type}
    (ordinal : Ref → Int) (reply : Ref → Ref → Prop)
    (hQualified : Qualified ordinal reply)
    (source target : Ref) (hEarlier : ordinal target < ordinal source) :
    Qualified ordinal
      (fun a b => reply a b ∨ (a = source ∧ b = target)) := by
  intro a b edge
  rcases edge with hOld | ⟨ha, hb⟩
  · exact hQualified _ _ hOld
  · subst a
    subst b
    exact hEarlier

theorem unguarded_self_reply_is_cyclic :
    ∃ (reply : Bool → Bool → Prop),
      Relation.TransGen reply true true := by
  exact ⟨(fun a b => a = b), Relation.TransGen.single rfl⟩

-- Pure decision: Python checks target_sequence >= source_sequence
-- and raises ConflictError. This proves order semantics for Nat only;
-- SQL decoding and real Python control flow remain separate obligations.
def decision (sourceOrdinal targetOrdinal : Int) : Bool :=
  decide (targetOrdinal < sourceOrdinal)

def decisionContract : OrdivonR21.IOContract (Int × Int) Bool where
  assume := fun _ => True
  guarantee := fun input output =>
    output = decision input.1 input.2

def decisionBehavior (input : Int × Int) (output : Bool) : Prop :=
  output = decision input.1 input.2

theorem decision_implements_model :
    OrdivonR21.Implements decisionContract decisionBehavior := by
  constructor
  · intro input output _ h
    exact h
  · intro input _
    exact ⟨decision input.1 input.2, rfl⟩

theorem python_rejection_predicate_iff_model_not_permitted
    (sourceOrdinal targetOrdinal : Int) :
    (sourceOrdinal ≤ targetOrdinal) ↔
      decision sourceOrdinal targetOrdinal = false := by
  simp [decision, decide_eq_false_iff_not]

theorem reversed_message_pair_rejected :
    ¬ (1 < (0 : Int)) := by
  decide

end OrdivonR21.CausalReply

#print axioms OrdivonR21.CausalReply.causal_chain_descends
#print axioms OrdivonR21.CausalReply.qualified_reply_graph_acyclic
#print axioms OrdivonR21.CausalReply.guarded_append_preserves_qualification
#print axioms OrdivonR21.CausalReply.unguarded_self_reply_is_cyclic
#print axioms OrdivonR21.CausalReply.decision_implements_model
#print axioms OrdivonR21.CausalReply.python_rejection_predicate_iff_model_not_permitted

namespace OrdivonR21.SemanticQueryKey

/-- An incremental query key is adequate for a particular consumer observation
    only if equal keys imply equal observations. This is not a claim that
    a digest, a facet set, or a declared source graph is adequate. -/
def Adequate {Input Key Observation : Type}
    (key : Input → Key) (observe : Input → Observation) : Prop :=
  ∀ before after, key before = key after → observe before = observe after

/-- If every observation property can be transported by key equality,
    the key must distinguish every change visible to that consumer.
    Conversely, adequacy suffices for property transport.
    No cache engine, proof database, or installed refinement is asserted. -/
theorem adequate_iff_all_properties_transport {Input Key Observation : Type}
    (key : Input → Key) (observe : Input → Observation) :
    Adequate key observe ↔
      ∀ before after, key before = key after →
        ∀ property : Observation → Prop,
          property (observe before) → property (observe after) := by
  constructor
  · intro adequate before after same property oldProof
    exact adequate before after same ▸ oldProof
  · intro transport before after same
    exact (transport before after same (fun o => observe before = o) rfl)

/-- A finer key may reuse a qualified coarser key, but not conversely. -/
theorem refinement_preserves_adequacy {Input Coarse Fine Observation : Type}
    (coarse : Input → Coarse) (fine : Input → Fine)
    (observe : Input → Observation)
    (refinesKey : ∀ before after, fine before = fine after →
      coarse before = coarse after)
    (qualified : Adequate coarse observe) : Adequate fine observe := by
  intro before after same
  exact qualified before after (refinesKey before after same)

-- Model of the Research G07c counterexample (#31628): equal reachable
-- facets need not preserve an independent consumer gate.
-- The first coordinate models reachability; the second models the gate.
def facetKey (input : Bool × Bool) : Bool := input.1

def gatedObservation (input : Bool × Bool) : Bool := input.1 && input.2

theorem facet_only_key_not_adequate :
    ¬ Adequate facetKey gatedObservation := by
  intro qualified
  have impossible : (true : Bool) = false :=
    qualified (true, true) (true, false) rfl
  cases impossible

theorem full_model_key_adequate :
    Adequate (fun input : Bool × Bool => input) gatedObservation := by
  intro before after same
  exact congrArg gatedObservation same

end OrdivonR21.SemanticQueryKey

#print axioms OrdivonR21.SemanticQueryKey.adequate_iff_all_properties_transport
#print axioms OrdivonR21.SemanticQueryKey.refinement_preserves_adequacy
#print axioms OrdivonR21.SemanticQueryKey.facet_only_key_not_adequate
#print axioms OrdivonR21.SemanticQueryKey.full_model_key_adequate

namespace OrdivonR21.SourceMembershipDelta

theorem delta_partition {α : Type} (a b : Option α) :
    a ≠ b ↔
      (a = none ∧ b ≠ none) ∨
      (a ≠ none ∧ b = none) ∨
      (a ≠ none ∧ b ≠ none ∧ a ≠ b) := by
  cases a <;> cases b <;> simp

theorem membership_partition {α : Type} (a b : Option α) :
    a.isSome ≠ b.isSome ↔
      (a = none ∧ b ≠ none) ∨ (a ≠ none ∧ b = none) := by
  cases a <;> cases b <;> simp

theorem delta_disjoint {α : Type} (a b : Option α) :
    ¬ ((a = none ∧ b ≠ none) ∧ (a ≠ none ∧ b = none)) ∧
    ¬ ((a = none ∧ b ≠ none) ∧ (a ≠ none ∧ b ≠ none ∧ a ≠ b)) ∧
    ¬ ((a ≠ none ∧ b = none) ∧ (a ≠ none ∧ b ≠ none ∧ a ≠ b)) := by
  cases a <;> cases b <;> simp

#print axioms delta_partition
#print axioms membership_partition
#print axioms delta_disjoint

end OrdivonR21.SourceMembershipDelta

namespace OrdivonR21.GoalNavigation

-- A branch is the backward closure of a conjunction of goal references.
-- Keeping a cofinal family of smaller closures preserves *common* blockers.
-- An item can be a (cause, action, reference) triple, never just a reference.
variable {Ref Item : Type}
abbrev Branch (Ref : Type) := Ref → Prop

def Common (family : Branch Ref → Prop) (needs : Branch Ref → Item → Prop)
    (i : Item) : Prop := ∀ b, family b → needs b i

theorem common_iff_after_pruning
    (original kept : Branch Ref → Prop) (needs : Branch Ref → Item → Prop)
    (subset : ∀ b, kept b → original b)
    (cover : ∀ b, original b → ∃ k, kept k ∧ ∀ r, k r → b r)
    (mono : ∀ k b, (∀ r, k r → b r) → ∀ i, needs k i → needs b i)
    (i : Item) : Common original needs i ↔ Common kept needs i := by
  constructor
  · exact fun all b hb => all b (subset b hb)
  · intro all b hb
    obtain ⟨k, hk, contained⟩ := cover b hb
    exact mono k b contained i (all k hk)

-- A unscoped unknown survives even on a branch with no local reference.
theorem scoped_monotone
    (unscoped : Item → Prop) (ref : Item → Ref)
    (k b : Branch Ref) (sub : ∀ r, k r → b r) (i : Item) :
    unscoped i ∨ k (ref i) → unscoped i ∨ b (ref i) :=
  fun h => h.imp_right (sub (ref i))

theorem reconstruct
    (family : Branch Ref → Prop) (needs : Branch Ref → Item → Prop)
    (b : Branch Ref) (member : family b) (i : Item)
    [Decidable (Common family needs i)] :
    needs b i ↔ Common family needs i ∨ (needs b i ∧ ¬ Common family needs i) := by
  constructor
  · intro h
    by_cases shared : Common family needs i
    · exact Or.inl shared
    · exact Or.inr ⟨h, shared⟩
  · exact fun h => h.elim (fun all => all b member) And.left

-- Two distinct required actions can have the same reference.
theorem reference_only_not_adequate :
    ¬ OrdivonR21.SemanticQueryKey.Adequate
      (fun x : Bool × Bool => x.1) (fun x => x.2) := by
  intro same
  have impossible : (true : Bool) = false := same (true, true) (true, false) rfl
  cases impossible

#print axioms common_iff_after_pruning
#print axioms scoped_monotone
#print axioms reconstruct
#print axioms reference_only_not_adequate

end OrdivonR21.GoalNavigation

namespace OrdivonR21.ObservationBoundary

open OrdivonR21.SemanticQueryKey

variable {World Owner Predicate Value Key : Type}

-- A consumer may forget a distinction exactly when every requested read can.
theorem joint_adequacy (key : World → Key) (read : Owner → Predicate → World → Value) :
    Adequate key (fun w o p => read o p w) ↔ ∀ o p, Adequate key (read o p) := by
  constructor
  · intro h o p x y eq
    exact congrFun (congrFun (h x y eq) o) p
  · intro h x y eq
    funext o p
    exact h o p x y eq

-- A fact about one Owner cannot discharge the same predicate on another.
theorem predicate_alone_insufficient :
    ¬ Adequate (fun w : Bool → Bool => w false) (fun w => w true) := by
  intro h
  have nope : false = true := h (fun _ => false) id rfl
  cases nope

structure Evidence where
  ready : Bool
  permitted : Bool
  delivered : Bool
  accepted : Bool

theorem route_does_not_decide_permission :
    ¬ Adequate Evidence.ready Evidence.permitted := by
  intro h
  have nope : false = true := h ⟨true, false, false, false⟩ ⟨true, true, false, false⟩ rfl
  cases nope

theorem process_does_not_decide_acceptance :
    ¬ Adequate (fun e : Evidence => (e.ready, e.permitted, e.delivered)) Evidence.accepted := by
  intro h
  have nope : false = true := h ⟨true, true, true, false⟩ ⟨true, true, true, true⟩ rfl
  cases nope

inductive Delivery where
  | unresolved | inProgress | committed

inductive NextRead where
  | reconcile | observe | verify

def project : Bool → Bool → Delivery → NextRead
  | true, false, .inProgress => .observe
  | true, true, .committed => .verify
  | _, _, _ => .reconcile

theorem observe_iff (clear terminal : Bool) (d : Delivery) :
    project clear terminal d = .observe ↔ clear = true ∧ terminal = false ∧ d = .inProgress := by
  cases clear <;> cases terminal <;> cases d <;> simp [project]

theorem verify_iff (clear terminal : Bool) (d : Delivery) :
    project clear terminal d = .verify ↔ clear = true ∧ terminal = true ∧ d = .committed := by
  cases clear <;> cases terminal <;> cases d <;> simp [project]

#print axioms joint_adequacy
#print axioms predicate_alone_insufficient
#print axioms route_does_not_decide_permission
#print axioms process_does_not_decide_acceptance
#print axioms observe_iff
#print axioms verify_iff

end OrdivonR21.ObservationBoundary

namespace OrdivonR21.ObservationBoundary.Readback

open SemanticQueryKey

inductive Standing where
  | supported | refuted | unknown | unsupported | conflict | stale
  deriving DecidableEq

inductive Effect where
  | read | reconcile | write | openTail
  deriving DecidableEq

-- A binding includes producer, backend/operation, subject, source, context and
-- the pinned sample. Equality and the adapter's fidelity are separate obligations.
def qualifies {Binding Fact : Type} [DecidableEq Binding]
    (expected actual : Binding) (effects : List Effect) (needs : List Fact)
    (facts : Fact → Option Standing) : Bool :=
  decide (expected = actual) && decide (effects = [.read]) && !needs.isEmpty &&
    needs.all (fun f => decide (facts f = some .supported))

theorem qualifies_iff {B F : Type} [DecidableEq B] (a b : B) (e : List Effect)
    (n : List F) (p : F → Option Standing) :
    qualifies a b e n p = true ↔ a = b ∧ e = [.read] ∧ n ≠ [] ∧
      ∀ f ∈ n, p f = some .supported := by
  cases n <;> simp [qualifies, List.all_eq_true, and_assoc]

theorem recovery_identity {B F : Type} [DecidableEq B] (a b : B)
    (e : List Effect) (n : List F) (p : F → Option Standing)
    (different : a ≠ b) : qualifies a b e n p = false := by
  simp [qualifies, different]

theorem effect_open_tail {B F : Type} [DecidableEq B] (a : B)
    (e : List Effect) (n : List F) (p : F → Option Standing)
    (openEffect : Effect.openTail ∈ e) : qualifies a a e n p = false := by
  have h : e ≠ [.read] := by
    intro eq
    simp [eq] at openEffect
  simp [qualifies, h]

theorem exact_demand {B F : Type} [DecidableEq B] (a b : B)
    (e : List Effect) (n : List F) (p q : F → Option Standing)
    (agree : ∀ f ∈ n, p f = q f) :
    qualifies a b e n p = qualifies a b e n q := by
  apply Bool.eq_iff_iff.mpr
  rw [qualifies_iff, qualifies_iff]
  simp only [and_congr_right_iff]
  intros
  exact forall_congr' fun f => forall_congr' fun h => by rw [agree f h]

-- Process convergence, current blockers and acceptance are independent.
-- Reading a clear snapshot still leaves the owner's final checks outstanding.
inductive Closure where
  | unavailable | blocked | recheck
  deriving DecidableEq

structure Sample where
  revision : Nat
  converged : Bool
  operation : Nat
  blockers : Option Bool
  accepted : Bool

def closure (s : Sample) : Closure :=
  match s.blockers with
  | none => .unavailable
  | some true => .blocked
  | some false => .recheck

def coarse (s : Sample) := (s.revision, s.converged)

theorem same_commit_loses_recovery : ¬ Adequate coarse Sample.operation := by
  intro h
  have bad : (1 : Nat) = 2 :=
    h ⟨0, true, 1, none, false⟩ ⟨0, true, 2, none, false⟩ rfl
  cases bad

theorem same_commit_loses_blockers : ¬ Adequate coarse closure := by
  intro h
  have bad : Closure.recheck = .blocked :=
    h ⟨0, true, 1, some false, false⟩ ⟨0, true, 1, some true, false⟩ rfl
  cases bad

theorem full_navigation_is_not_acceptance :
    ¬ Adequate (fun s => (coarse s, s.operation, closure s)) Sample.accepted := by
  intro h
  have bad : false = true :=
    h ⟨0, true, 1, some false, false⟩ ⟨0, true, 1, some false, true⟩ rfl
  cases bad

theorem read_reachable :
    qualifies 0 0 [.read] [true] (fun _ => some .supported) = true := by decide

#print axioms qualifies_iff
#print axioms exact_demand
#print axioms same_commit_loses_recovery
#print axioms same_commit_loses_blockers
#print axioms full_navigation_is_not_acceptance

end OrdivonR21.ObservationBoundary.Readback

namespace OrdivonR21.ObservationBoundary.Readback.Qualification

inductive Demand where
  | positive | negative
  deriving DecidableEq

def required : Demand → Standing
  | .positive => .supported
  | .negative => .refuted

-- The adapter expands each role into nonempty checks. A binding includes
-- all six coordinates, including the digest of the original sample.
structure Check (B : Type) where
  expected : B
  actual : Option B
  effects : List Effect
  demand : Demand
  observed : Option Standing

variable {B : Type} [DecidableEq B]

def matchesCheck (c : Check B) : Bool :=
  decide (c.actual = some c.expected) && decide (c.effects = [.read]) &&
    decide (c.observed = some (required c.demand))

def meets (cs : List (Check B)) : Bool := !cs.isEmpty && cs.all matchesCheck

theorem matches_iff (c : Check B) :
    matchesCheck c = true ↔ c.actual = some c.expected ∧ c.effects = [.read] ∧
      c.observed = some (required c.demand) := by
  simp [matchesCheck, and_assoc]

theorem explicit_negative (c : Check B) (h : c.demand = .negative) :
    matchesCheck c = true ↔ c.actual = some c.expected ∧ c.effects = [.read] ∧
      c.observed = some .refuted := by
  rw [matches_iff, h, required]

theorem meets_iff (cs : List (Check B)) :
    meets cs = true ↔ cs ≠ [] ∧ ∀ c ∈ cs, c.actual = some c.expected ∧
      c.effects = [.read] ∧ c.observed = some (required c.demand) := by
  cases cs <;> simp [meets, List.all_eq_true, matches_iff]

theorem mismatch_blocks {cs : List (Check B)} {c : Check B}
    (hc : c ∈ cs) (wrong : c.actual ≠ some c.expected) : meets cs = false := by
  apply Bool.eq_false_iff.mpr
  intro h
  exact wrong (((meets_iff cs).mp h).2 c hc).1

theorem independent_product (xs ys : List (Check B)) (hx : xs ≠ []) (hy : ys ≠ []) :
    meets (xs ++ ys) = (meets xs && meets ys) := by
  cases xs <;> cases ys <;> simp_all [meets, List.all_append, Bool.and_assoc]

theorem repeated_origin (xs : List (Check B)) : meets (xs ++ xs) = meets xs := by
  by_cases h : xs = []
  · simp [h]
  · simp [independent_product xs xs h h]

theorem positive_agreement {F : Type} (a b : B) (effects : List Effect)
    (needs : List F) (facts : F → Option Standing) :
    meets (needs.map fun f => (⟨a, some b, effects, .positive, facts f⟩ : Check B)) =
      qualifies a b effects needs facts := by
  apply Bool.eq_iff_iff.mpr
  rw [meets_iff, qualifies_iff]
  cases needs <;> simp [required] <;> grind

#print axioms explicit_negative
#print axioms meets_iff
#print axioms mismatch_blocks
#print axioms independent_product
#print axioms repeated_origin
#print axioms positive_agreement

end OrdivonR21.ObservationBoundary.Readback.Qualification

namespace OrdivonR21.ObservationBoundary.WheelRoot

open SemanticQueryKey Readback

-- One expected digest for each declared, non-relocated member of the wheel.
-- A missing installed member cannot contribute positive evidence.
def compareRoot {Path Digest : Type} [DecidableEq Digest]
    (metadata : Standing) (comparable : Bool)
    (members : List (Path × Digest)) (installed : Path → Option Digest) : Standing :=
  if !comparable then .unsupported
  else if metadata ≠ .supported then metadata
  else if members.isEmpty then .unknown
  else if members.all (fun m => decide (installed m.1 = some m.2)) then .supported
  else .refuted

theorem supported_iff {P D : Type} [DecidableEq D]
    (s : Standing) (ok : Bool) (ms : List (P × D)) (actual : P → Option D) :
    compareRoot s ok ms actual = .supported ↔
      ok = true ∧ s = .supported ∧ ms ≠ [] ∧ ∀ m ∈ ms, actual m.1 = some m.2 := by
  cases ok <;> cases s <;> by_cases h : ms = [] <;>
    simp [compareRoot, h, List.all_eq_true]

theorem missing_blocks {P D : Type} [DecidableEq D]
    {ms : List (P × D)} {m : P × D} {actual : P → Option D}
    (member : m ∈ ms) (missing : actual m.1 = none) :
    compareRoot .supported true ms actual ≠ .supported := by
  intro supported
  have h := ((supported_iff _ _ _ _).mp supported).2.2.2 m member
  rw [missing] at h
  cases h

structure Sample where
  version : Nat
  member : Nat
  consumed : Bool

def bytes (s : Sample) := (s.version, s.member)

def witness (s : Sample) :=
  compareRoot .supported true [(0, 1)] (fun _ => some s.member)

theorem version_loses_content :
    ¬ Adequate Sample.version witness := by
  intro h
  have bad : Standing.supported = .refuted := h ⟨1, 1, false⟩ ⟨1, 2, false⟩ rfl
  cases bad

theorem bytes_lose_consumption :
    ¬ Adequate bytes Sample.consumed := by
  intro h
  have bad : true = false := h ⟨1, 1, true⟩ ⟨1, 1, false⟩ rfl
  cases bad

#print axioms supported_iff
#print axioms missing_blocks
#print axioms version_loses_content
#print axioms bytes_lose_consumption

end OrdivonR21.ObservationBoundary.WheelRoot

namespace OrdivonR21.ObservationBoundary.Reattachment

open SemanticQueryKey

-- For one original (capability, requestId), after wire and owner checks.
-- A legacy receipt carries an operation but no matching request witness.
inductive Evidence (Op : Type) where
  | missing
  | legacy (op : Op)
  | linked (op : Op)
  | stop
  deriving DecidableEq

inductive Read (Op : Type) where
  | resolve
  | inspect (op : Op)
  deriving DecidableEq

variable {Op : Type} [DecidableEq Op]

def nextRead (pin : Option Op) (e : Evidence Op) : Option (Read Op) :=
  match pin, e with
  | _, .stop => none
  | none, .linked op => some (.inspect op)
  | none, _ => some .resolve
  | some op, .missing => some (.inspect op)
  | some op, .legacy x | some op, .linked x =>
    if x = op then some (.inspect op) else none

theorem inspect_iff (p : Option Op) (e : Evidence Op) (op : Op) :
    nextRead p e = some (.inspect op) ↔
      (p = some op ∧ (e = .missing ∨ e = .legacy op ∨ e = .linked op)) ∨
      (p = none ∧ e = .linked op) := by
  cases p <;> cases e <;> simp [nextRead] <;> grind

theorem resolve_iff (p : Option Op) (e : Evidence Op) :
    nextRead p e = some .resolve ↔
      p = none ∧ (e = .missing ∨ ∃ x, e = .legacy x) := by
  cases p <;> cases e <;> simp [nextRead] <;> split <;> simp

theorem visible_only_removes (p : Option Op) (e : Evidence Op)
    (visible : Read Op → Bool) (r : Read Op) :
    (nextRead p e).filter visible = some r ↔ nextRead p e = some r ∧ visible r := by
  cases nextRead p e <;> simp [Option.filter] <;> grind

-- Identical native coordinates do not establish request membership.
theorem operation_alone_loses_binding :
    ¬ Adequate (fun x : Nat × Bool => x.1)
      (fun x => nextRead none (if x.2 then .linked x.1 else .legacy x.1)) := by
  intro h
  have bad : some (Read.inspect 1) = some .resolve := h (1, true) (1, false) rfl
  cases bad

#print axioms inspect_iff
#print axioms resolve_iff
#print axioms visible_only_removes
#print axioms operation_alone_loses_binding

end OrdivonR21.ObservationBoundary.Reattachment
