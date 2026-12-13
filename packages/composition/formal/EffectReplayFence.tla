---- MODULE EffectReplayFence ----
EXTENDS Naturals

(***************************************************************************)
(* C06 task-local effect uncertainty, finite abstract transition model.     *)
(* R2.1 adopted semantics: state-machine safety with an explicit I/O seam. *)
(* This verifies ONLY this small mathematical model, not Python/Runtime,   *)
(* deployed facts or provider effects. No actor/owner approval is a proof. *)
(***************************************************************************)

VARIABLES phase, remoteState, terminal, recovery, delivery, coherent, indexed,
          recommendation, impacted, retryAllowed, effectEstablished

vars == <<phase, remoteState, terminal, recovery, delivery, coherent, indexed,
          recommendation, impacted, retryAllowed, effectEstablished>>

RemoteStates == {"started", "reconcile_required", "completed", "succeeded", "failed",
                 "timed_out", "cancelled", "lost", "orphaned"}
DeliveryStates == {"missing", "unknown", "in_progress", "committed", "reconciliation_required"}
Phases == {"new", "observed", "classified"}
Recommendations == {"none", "observe", "reconcile", "verify"}
Obligations == {"write", "client", "media"}

(***************************************************************************)
(* The output is intentionally monotone in uncertainty. "committed" here  *)
(* means only process delivery, never provider-effect completion.           *)
(***************************************************************************)
Conclusive == {"succeeded", "failed", "timed_out", "cancelled"}

(* c abstracts agreement with JobResolution and successful exit evidence.
   Missing recovery evidence maps to r = TRUE. *)
Decision(s, t, r, d, c) ==
    IF ~c \/ (t /\ s \notin Conclusive) \/ r \/ d \in {"missing", "unknown", "reconciliation_required"}
       \/ (t # (d = "committed"))
       \/ s \in {"reconcile_required", "lost", "orphaned"}
    THEN "reconcile"
    ELSE IF ~t THEN "observe"
    ELSE "verify"

UnknownObligations(known) ==
    IF known THEN {"write", "client"} ELSE Obligations

TypeOK ==
    /\ phase \in Phases
    /\ remoteState \in RemoteStates
    /\ terminal \in BOOLEAN
    /\ recovery \in BOOLEAN
    /\ delivery \in DeliveryStates
    /\ coherent \in BOOLEAN
    /\ indexed \in BOOLEAN
    /\ recommendation \in Recommendations
    /\ impacted \subseteq Obligations
    /\ retryAllowed \in BOOLEAN
    /\ effectEstablished \in BOOLEAN

Init ==
    /\ phase = "new"
    /\ remoteState = "started"
    /\ terminal = FALSE
    /\ recovery = FALSE
    /\ delivery = "in_progress"
    /\ coherent = TRUE
    /\ indexed = FALSE
    /\ recommendation = "none"
    /\ impacted = {}
    /\ retryAllowed = FALSE
    /\ effectEstablished = FALSE

Observe(s, t, r, d, c, i) ==
    /\ phase = "new"
    /\ s \in RemoteStates
    /\ t \in BOOLEAN
    /\ r \in BOOLEAN
    /\ d \in DeliveryStates
    /\ c \in BOOLEAN
    /\ i \in BOOLEAN
    /\ phase' = "observed"
    /\ remoteState' = s
    /\ terminal' = t
    /\ recovery' = r
    /\ delivery' = d
    /\ coherent' = c
    /\ indexed' = i
    /\ UNCHANGED <<recommendation, impacted, retryAllowed, effectEstablished>>

Classify ==
    /\ phase = "observed"
    /\ phase' = "classified"
    /\ recommendation' = Decision(remoteState, terminal, recovery, delivery, coherent)
    /\ impacted' = UnknownObligations(indexed)
    (* Neither a Runtime exit receipt nor owner-shaped text is a proof. *)
    /\ retryAllowed' = FALSE
    /\ effectEstablished' = FALSE
    /\ UNCHANGED <<remoteState, terminal, recovery, delivery, coherent, indexed>>

Next ==
    \/ \E s \in RemoteStates :
         \E t \in BOOLEAN :
           \E r \in BOOLEAN :
             \E d \in DeliveryStates :
               \E c \in BOOLEAN : \E i \in BOOLEAN : Observe(s, t, r, d, c, i)
    \/ Classify

Spec == Init /\ [][Next]_vars

NoBlindRetry ==
    phase = "classified" => ~retryAllowed

ReconciliationDeliveryNeedsOriginalObservation ==
    phase = "classified" /\ delivery = "reconciliation_required"
    => recommendation = "reconcile"

UncertainNativeResolutionNeverVerifies ==
    phase = "classified" /\ remoteState \in {"lost", "orphaned"}
    => recommendation = "reconcile"

ObservationRequiresInProgress ==
    phase = "classified" /\ recommendation = "observe"
    => ~terminal /\ delivery = "in_progress" /\ coherent /\ ~recovery

VerificationRequiresCommittedDelivery ==
    phase = "classified" /\ recommendation = "verify"
    => terminal /\ delivery = "committed" /\ coherent /\ ~recovery
       /\ remoteState \in Conclusive

NoEffectEstablishedFromProcessExit ==
    phase = "classified" => ~effectEstablished

RecommendationMatchesObservedCase ==
    phase = "classified" =>
      recommendation = Decision(remoteState, terminal, recovery, delivery, coherent)

ExactKnownAndUnknownImpact ==
    phase = "classified" =>
      impacted = UnknownObligations(indexed)

NoFalseIsolationOnUnindexedEffect ==
    phase = "classified" /\ ~indexed => impacted = Obligations

IndependentMediaIsUnaffectedByIndexedEffect ==
    phase = "classified" /\ indexed => "media" \notin impacted

(* Deliberately false property: its counterexample demonstrates that the
   exact fourth Runtime/Gateway delivery state is reachable and does not
   silently collapse into a nonexistent branch. *)
ReconciliationDeliveryIsUnreachable ==
    phase = "classified" => delivery # "reconciliation_required"

(* The live PG native-stop-only LOST response was actually observed with
   delivery=committed, yet no Runner result. Keep that contradictory old
   transport case reachable in the model so a model/code refinement cannot
   make this counterexample disappear by restricting its inputs. *)
LostCommittedIsUnreachable ==
    phase = "classified" =>
      ~(remoteState = "lost" /\ delivery = "committed")

(* Nonvacuity probes: these are intentionally FALSE, and their TLC counter *)
(* examples demonstrate reconciliation, successful process exit with no    *)
(* effect confirmation, and unindexed spill are REACHABLE.                *)
ReconciliationIsUnreachable ==
    phase = "classified" => recommendation # "reconcile"

TerminalCommittedWithoutEffectIsUnreachable ==
    phase = "classified" =>
      ~(terminal /\ delivery = "committed" /\ recommendation = "verify" /\ ~effectEstablished)

UnindexedUncertaintyIsUnreachable ==
    phase = "classified" => indexed

=============================================================================
