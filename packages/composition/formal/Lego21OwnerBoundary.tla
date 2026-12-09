---- MODULE Lego21OwnerBoundary ----
EXTENDS Naturals

(***************************************************************************)
(* Tiny owner-composition model. The execution/network/domain owners are   *)
(* independent: an observation or Tool proposal is not effect authority.   *)
(* This is a bounded model, NOT an implementation-refinement proof.         *)
(***************************************************************************)

CONSTANTS RequiresHarness, RequiresNetwork

VARIABLES host, harness, network, runtime, dispatchCount, consumerEvidence,
          sourceEvidenceBinding, admissionInputsWitness, terminalReceipt,
          receiptAttemptBinding, qualifiedEvidenceAvailable,
          epoch, verifiedEpoch, acceptedEpochs

vars == <<host, harness, network, runtime, dispatchCount, consumerEvidence,
          sourceEvidenceBinding, admissionInputsWitness, terminalReceipt,
          receiptAttemptBinding, qualifiedEvidenceAvailable,
          epoch, verifiedEpoch, acceptedEpochs>>

HostStates == {"open", "accepted"}
HarnessStates == {"idle", "proposed"}
NetworkStates == {"unknown", "ready"}
RuntimeStates == {"idle", "admitted", "running", "ambiguous", "terminal"}
EvidenceStates == {"none", "matching", "foreign"}
SourceBindingStates == {"none", "admission-bound", "different-source"}
ReceiptStates == {"none", "pending", "committed"}
ReceiptAttemptBindings == {"none", "foreign", "attempt-bound"}

TypeOK ==
    /\ RequiresHarness \in BOOLEAN
    /\ RequiresNetwork \in BOOLEAN
    /\ host \in HostStates
    /\ harness \in HarnessStates
    /\ network \in NetworkStates
    /\ runtime \in RuntimeStates
    /\ dispatchCount \in 0..2
    /\ consumerEvidence \in EvidenceStates
    /\ sourceEvidenceBinding \in SourceBindingStates
    /\ admissionInputsWitness \in BOOLEAN
    /\ terminalReceipt \in ReceiptStates
    /\ receiptAttemptBinding \in ReceiptAttemptBindings
    /\ qualifiedEvidenceAvailable \in BOOLEAN
    /\ epoch \in 1..2
    /\ verifiedEpoch \in 0..2
    /\ acceptedEpochs \subseteq 1..2

Init ==
    /\ host = "open"
    /\ harness = "idle"
    /\ network = "unknown"
    /\ runtime = "idle"
    /\ dispatchCount = 0
    /\ consumerEvidence = "none"
    /\ sourceEvidenceBinding = "none"
    /\ admissionInputsWitness = FALSE
    /\ terminalReceipt = "none"
    /\ receiptAttemptBinding = "none"
    /\ qualifiedEvidenceAvailable = FALSE
    /\ epoch = 1
    /\ verifiedEpoch = 0
    /\ acceptedEpochs = {}

NetworkObserve ==
    /\ network = "unknown"
    /\ network' = "ready"
    /\ UNCHANGED <<host, harness, runtime, dispatchCount, consumerEvidence, sourceEvidenceBinding,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

NetworkDegrade ==
    /\ network = "ready"
    /\ network' = "unknown"
    /\ UNCHANGED <<host, harness, runtime, dispatchCount, consumerEvidence, sourceEvidenceBinding,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

HarnessPropose ==
    /\ harness = "idle"
    /\ harness' = "proposed"
    /\ UNCHANGED <<host, network, runtime, dispatchCount, consumerEvidence, sourceEvidenceBinding,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

RuntimeAdmit ==
    /\ runtime = "idle"
    /\ (~RequiresHarness \/ harness = "proposed")
    /\ (~RequiresNetwork \/ network = "ready")
    /\ runtime' = "admitted"
    /\ admissionInputsWitness' =
        /\ (~RequiresHarness \/ harness = "proposed")
        /\ (~RequiresNetwork \/ network = "ready")
    /\ UNCHANGED <<host, harness, network, dispatchCount, consumerEvidence, sourceEvidenceBinding, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

RuntimeDispatch ==
    /\ runtime = "admitted"
    /\ dispatchCount = 0
    /\ runtime' = "running"
    /\ dispatchCount' = dispatchCount + 1
    /\ UNCHANGED <<host, harness, network, consumerEvidence, sourceEvidenceBinding,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

RuntimeLoseKnowledge ==
    /\ runtime = "running"
    /\ runtime' = "ambiguous"
    /\ UNCHANGED <<host, harness, network, dispatchCount, consumerEvidence, sourceEvidenceBinding,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

RuntimeObserveTerminal ==
    /\ runtime \in {"running", "ambiguous"}
    /\ runtime' = "terminal"
    /\ terminalReceipt' = "pending"
    /\ UNCHANGED <<host, harness, network, dispatchCount, consumerEvidence, sourceEvidenceBinding,
                  admissionInputsWitness, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

(* A durable terminal result is not identical to observing terminal state. *)
RuntimeCommitTerminal ==
    /\ runtime = "terminal"
    /\ terminalReceipt = "pending"
    /\ terminalReceipt' = "committed"
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  consumerEvidence, sourceEvidenceBinding, admissionInputsWitness, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

(* Counterexample input: an externally presented receipt for another Attempt.
   This is NOT a Runtime-authorized CommitTerminal transition. A boolean
   "receipt present" abstraction would wrongly allow Host acceptance. *)
(* Presentation is not authority; even after acceptance a foreign or
   merely matching-looking receipt may arrive. Neither can bind an epoch. *)
RuntimeObserveForeignReceipt ==
    /\ runtime = "terminal"
    /\ receiptAttemptBinding # "foreign"
    /\ receiptAttemptBinding' = "foreign"
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  consumerEvidence, sourceEvidenceBinding, admissionInputsWitness,
                  terminalReceipt, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

RuntimeObserveMatchingReceipt ==
    /\ runtime = "terminal"
    /\ receiptAttemptBinding # "attempt-bound"
    /\ receiptAttemptBinding' = "attempt-bound"
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  consumerEvidence, sourceEvidenceBinding, admissionInputsWitness,
                  terminalReceipt, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

(* Exact original, committed receipt requalification by the authoritative
   owner. The model assumes this read is available after commit; no authority
   is inferred from the last presented receipt. *)
RuntimeBindCommittedReceipt ==
    /\ runtime = "terminal"
    /\ terminalReceipt = "committed"
    /\ verifiedEpoch # epoch
    /\ verifiedEpoch' = epoch
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  consumerEvidence, sourceEvidenceBinding, admissionInputsWitness,
                  terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable,
                  epoch, acceptedEpochs>>

(* One bounded authoritative invalidation of qualification, NOT a rollback
   of the physical effect or deletion of historical acceptance. New epoch
   requires fresh qualification; provider availability is not presumed. *)
AuthorityAdvanceEpoch ==
    /\ runtime = "terminal"
    /\ terminalReceipt = "committed"
    /\ epoch = 1
    /\ epoch' = 2
    /\ host' = "open"
    /\ consumerEvidence' = "none"
    /\ sourceEvidenceBinding' = "none"
    /\ qualifiedEvidenceAvailable' = FALSE
    /\ UNCHANGED <<harness, network, runtime, dispatchCount, admissionInputsWitness,
                  terminalReceipt, receiptAttemptBinding, verifiedEpoch, acceptedEpochs>>

ConsumerObserve ==
    /\ runtime = "terminal"
    /\ consumerEvidence = "none"
    /\ sourceEvidenceBinding = "none"
    (* Evidence can belong to this Work or a different consumer. *)
    /\ consumerEvidence' \in {"matching", "foreign"}
    (* Abstract admission SourceCut binding; not a live digest check. *)
    /\ sourceEvidenceBinding' \in {"admission-bound", "different-source"}
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

(* An independently qualified consumer witness becomes stably obtainable.
   This environment action is NOT fair: a real provider may never supply it.
   Availability does not authenticate an arbitrary caller-supplied object. *)
ConsumerEvidenceAvailable ==
    /\ runtime = "terminal"
    /\ host = "open"
    /\ ~qualifiedEvidenceAvailable
    /\ qualifiedEvidenceAvailable' = TRUE
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  consumerEvidence, sourceEvidenceBinding, admissionInputsWitness,
                  terminalReceipt, receiptAttemptBinding, epoch, verifiedEpoch, acceptedEpochs>>

(* Reacquire exact Work and admission SourceCut from the independent consumer.
   No new physical dispatch; do not promote an unqualified observed witness. *)
ConsumerBindQualifiedEvidence ==
    /\ runtime = "terminal"
    /\ qualifiedEvidenceAvailable
    /\ host = "open"
    /\ (consumerEvidence # "matching" \/ sourceEvidenceBinding # "admission-bound")
    /\ consumerEvidence' = "matching"
    /\ sourceEvidenceBinding' = "admission-bound"
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding,
                  qualifiedEvidenceAvailable, epoch, verifiedEpoch, acceptedEpochs>>

HostAccept ==
    /\ host = "open"
    /\ runtime = "terminal"
    (* A foreign Work's valid result is NOT evidence for this Work. *)
    /\ consumerEvidence = "matching"
    /\ sourceEvidenceBinding = "admission-bound"
    /\ terminalReceipt = "committed"
    /\ verifiedEpoch = epoch
    /\ host' = "accepted"
    /\ acceptedEpochs' = acceptedEpochs \cup {epoch}
    /\ UNCHANGED <<harness, network, runtime, dispatchCount, consumerEvidence, sourceEvidenceBinding,
                  admissionInputsWitness, terminalReceipt, receiptAttemptBinding, qualifiedEvidenceAvailable, epoch, verifiedEpoch >>

Next ==
    \/ NetworkObserve
    \/ NetworkDegrade
    \/ HarnessPropose
    \/ RuntimeAdmit
    \/ RuntimeDispatch
    \/ RuntimeLoseKnowledge
    \/ RuntimeObserveTerminal
    \/ RuntimeCommitTerminal
    \/ RuntimeObserveForeignReceipt
    \/ RuntimeObserveMatchingReceipt
    \/ RuntimeBindCommittedReceipt
    \/ AuthorityAdvanceEpoch
    \/ ConsumerObserve
    \/ ConsumerEvidenceAvailable
    \/ ConsumerBindQualifiedEvidence
    \/ HostAccept

Spec == Init /\ [][Next]_vars

(* A pending obligation may be accepted or explicitly superseded. Once its
   epoch remains current, weak fairness suffices because presentations no
   longer overwrite authoritative qualification. *)
QualifiedProgressSpec ==
    /\ Spec
    /\ WF_vars(RuntimeBindCommittedReceipt)
    /\ WF_vars(ConsumerBindQualifiedEvidence)
    /\ WF_vars(HostAccept)

(* Negative control: recreate the conflation of presentation and authority.
   Only the mutant can erase an already verified binding. *)
LegacyForeignOverwrite ==
    /\ runtime = "terminal"
    /\ host = "open"
    /\ verifiedEpoch = epoch
    /\ verifiedEpoch' = 0
    /\ receiptAttemptBinding' = "foreign"
    /\ UNCHANGED <<host, harness, network, runtime, dispatchCount,
                  consumerEvidence, sourceEvidenceBinding, admissionInputsWitness,
                  terminalReceipt, qualifiedEvidenceAvailable, epoch, acceptedEpochs>>

LegacyNext == Next \/ LegacyForeignOverwrite
WeakAcceptanceSpec ==
    /\ Init
    /\ [][LegacyNext]_vars
    /\ WF_vars(RuntimeBindCommittedReceipt)
    /\ WF_vars(ConsumerBindQualifiedEvidence)
    /\ WF_vars(HostAccept)

CommittedWithAvailableEvidenceEventuallyAccepted ==
    \A e \in 1..2 :
      (epoch = e /\ runtime = "terminal" /\ terminalReceipt = "committed"
        /\ qualifiedEvidenceAvailable)
      ~> (e \in acceptedEpochs \/ epoch > e)

BindingHistoryMonotone == [][verifiedEpoch' >= verifiedEpoch]_vars
AcceptanceHistoryMonotone == [][acceptedEpochs \subseteq acceptedEpochs']_vars
CurrentAcceptanceHasHistory == host = "accepted" => epoch \in acceptedEpochs
NoFutureQualification == verifiedEpoch <= epoch
NoHistoryFromFuture == \A e \in acceptedEpochs : e <= epoch

ForeignAfterAcceptanceIsUnreachable ==
    ~(host = "accepted" /\ receiptAttemptBinding = "foreign" /\ verifiedEpoch = epoch)
RevokedHistoricalAcceptanceIsUnreachable ==
    ~(epoch = 2 /\ 1 \in acceptedEpochs /\ host = "open" /\ verifiedEpoch = 1)
RequalifiedSecondEpochIsUnreachable ==
    ~(epoch = 2 /\ host = "accepted" /\ acceptedEpochs = {1,2})
MatchingPresentationWithoutBindingIsUnreachable ==
    ~(receiptAttemptBinding = "attempt-bound" /\ verifiedEpoch # epoch /\ terminalReceipt = "committed")

NoBadEvidenceBlocksQualifiedRecovery ==
    (runtime = "terminal" /\ host = "open" /\ qualifiedEvidenceAvailable
        /\ (consumerEvidence # "matching" \/ sourceEvidenceBinding # "admission-bound"))
    => ENABLED ConsumerBindQualifiedEvidence

BadEvidenceWithAvailableRecoveryIsUnreachable ==
    ~(runtime = "terminal" /\ terminalReceipt = "committed" /\ host = "open"
      /\ qualifiedEvidenceAvailable /\ consumerEvidence = "foreign")

QualifiedAcceptanceIsUnreachable ==
    ~(host = "accepted" /\ qualifiedEvidenceAvailable)


AtMostOnePhysicalDispatch == dispatchCount <= 1

NoHostAcceptanceFromRuntimeAlone ==
    host = "accepted" => (runtime = "terminal" /\ consumerEvidence = "matching")

(***************************************************************************)
(* Physical dispatch requires the admission-time witness. Route readiness  *)
(* can later disappear; a current network reading cannot rewrite history.  *)
(* This boolean models the existence of admitted evidence, not live TLS or *)
(* actual effect authorization.                                             *)
(***************************************************************************)
NoDispatchWithoutRequiredInputs ==
    dispatchCount > 0 => admissionInputsWitness

AmbiguityCannotBeTreatedAsCompletion ==
    runtime = "ambiguous" => (host = "open" /\ consumerEvidence = "none" /\ dispatchCount = 1)

NoHostAcceptanceWithoutConsumerEvidence ==
    consumerEvidence # "matching" => host = "open"

NoHostAcceptanceWithWrongSource ==
    sourceEvidenceBinding # "admission-bound" => host = "open"

(* Correct Work/SourceCut evidence does not establish a durable Runtime finish. *)
NoHostAcceptanceWithoutCommittedTerminalReceipt ==
    host = "accepted" => terminalReceipt = "committed"

NoHostAcceptanceWithoutAttemptBoundReceipt ==
    host = "accepted" => verifiedEpoch = epoch

(* A foreign presented receipt is untrusted evidence, not an authoritative
   Runtime commit mutation. Even when an attacker has presented one, the
   exact source/Attempt-qualified recovery step remains ENABLED. This is a
   local option invariant, not fairness or eventual recovery. *)
NoForeignReceiptBlocksLocalRecovery ==
    (runtime = "terminal" /\ terminalReceipt = "committed"
      /\ receiptAttemptBinding = "foreign" /\ verifiedEpoch # epoch /\ host = "open")
    => ENABLED RuntimeBindCommittedReceipt

(* False reachability assertion: matching source and Work may predate commit. *)
PendingMatchedTerminalReceiptIsUnreachable ==
    ~(runtime = "terminal" /\ terminalReceipt = "pending"
      /\ consumerEvidence = "matching"
      /\ sourceEvidenceBinding = "admission-bound" /\ host = "open")

(***************************************************************************)
(* Intentionally FALSE non-vacuity probe, not an admitted safety invariant. *)
(* The standalone probe cfg must find a post-admission NetworkDegrade path. *)
(***************************************************************************)
NetworkNeverDegradesAfterAdmission ==
    ~(
        network = "unknown"
        /\ runtime \in {"admitted", "running", "ambiguous", "terminal"}
        /\ admissionInputsWitness
    )

(***************************************************************************)
(* Intentionally FALSE reachability probe, not an admitted safety law.    *)
(* TLC must find an actual foreign consumer witness or the model is empty. *)
(***************************************************************************)
ForeignEvidenceIsUnreachable ==
    consumerEvidence # "foreign"

(* Deliberately false reachability probe: a foreign Attempt receipt must
   be representable, even while domain evidence matches this Work+SourceCut. *)
ForeignTerminalReceiptIsUnreachable ==
    ~(terminalReceipt = "committed"
      /\ receiptAttemptBinding = "foreign"
      /\ verifiedEpoch # epoch
      /\ consumerEvidence = "matching"
      /\ sourceEvidenceBinding = "admission-bound"
      /\ host = "open")


(* Intentionally false negative oracle: a matching Work can have wrong source. *)
WrongSourceEvidenceIsUnreachable ==
    ~(consumerEvidence = "matching" /\ sourceEvidenceBinding = "different-source")

(* Positive progress cover: a normal authorized Work must be able to complete. *)
HostAcceptanceUnreachable == host # "accepted"

=============================================================================
