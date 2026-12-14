---------------- MODULE WorkspaceMultiAgentReleaseR1 ----------------
EXTENDS TLC, FiniteSets

\* A distinct cross-Agent scope refinement of WorkspaceConsumerCloseR1,
\* NOT a replacement for its implemented four-hour/native guard.
\* Two logical Harness Runs may use the same physical Runtime Workspace,
\* even after one Run has already received its terminal Tool/Run receipt.
\* Each abstract Release is ASSUMED accurate; real principal identity,
\* PG claim persistence, durable delivery and installed refinement remain
\* UNKNOWN until a source-owned owner/consumer binding exists.
\*
\* The current native consumerReleased=true is a single CALLER ASSERTION.
\* The UnsafeSingle/UnsafeAge models must exhibit the missing consumer B
\* being displaced by early closing, rather than assuming one Run owns all.

Consumers == {"runA", "runB"}

VARIABLES phase, finished, released, liveJob, gitDependent, age, answers

vars == <<phase, finished, released, liveJob, gitDependent, age>>
recoveryVars == <<vars, answers>>

Init ==
    /\ phase = "open"
    /\ finished = {}
    /\ released = {}
    /\ liveJob = FALSE
    /\ gitDependent = FALSE
    /\ age = "fresh"

Finish(c) ==
    /\ phase = "open"
    /\ c \in Consumers
    /\ c \notin finished
    /\ finished' = finished \cup {c}
    /\ UNCHANGED <<phase, released, liveJob, gitDependent, age>>

Release(c) ==
    /\ phase = "open"
    /\ c \in finished
    /\ c \notin released
    /\ released' = released \cup {c}
    /\ UNCHANGED <<phase, finished, liveJob, gitDependent, age>>

BeginJob ==
    /\ phase = "open"
    /\ ~liveJob
    /\ liveJob' = TRUE
    /\ UNCHANGED <<phase, finished, released, gitDependent, age>>

EndJob ==
    /\ phase = "open"
    /\ liveJob
    /\ liveJob' = FALSE
    /\ UNCHANGED <<phase, finished, released, gitDependent, age>>

AddGitDependency ==
    /\ phase = "open"
    /\ ~gitDependent
    /\ gitDependent' = TRUE
    /\ UNCHANGED <<phase, finished, released, liveJob, age>>

RemoveGitDependency ==
    /\ phase = "open"
    /\ gitDependent
    /\ gitDependent' = FALSE
    /\ UNCHANGED <<phase, finished, released, liveJob, age>>

AgeExpires ==
    /\ phase = "open"
    /\ age = "fresh"
    /\ age' = "expired"
    /\ UNCHANGED <<phase, finished, released, liveJob, gitDependent>>

Close ==
    /\ phase = "open"
    /\ released = Consumers
    /\ ~liveJob
    /\ ~gitDependent
    /\ phase' = "closed"
    /\ UNCHANGED <<finished, released, liveJob, gitDependent, age>>

Progress ==
    \/ \E c \in Consumers: Finish(c)
    \/ \E c \in Consumers: Release(c)
    \/ BeginJob
    \/ EndJob
    \/ AddGitDependency
    \/ RemoveGitDependency
    \/ AgeExpires

SafeNext == Progress \/ Close
BaseInit == Init /\ answers = {}
SafeSpec == BaseInit /\ [][SafeNext /\ UNCHANGED answers]_recoveryVars
FairSafeSpec == SafeSpec /\ WF_vars(Close)

Eligible ==
    /\ phase = "open"
    /\ released = Consumers
    /\ ~liveJob
    /\ ~gitDependent

StableEligibleEventuallyClosed ==
    (<>[]Eligible) => <> (phase = "closed")

TypeOK ==
    /\ phase \in {"open", "closed"}
    /\ finished \in SUBSET Consumers
    /\ released \in SUBSET Consumers
    /\ released \subseteq finished
    /\ liveJob \in BOOLEAN
    /\ gitDependent \in BOOLEAN
    /\ age \in {"fresh", "expired"}

ClosedImpliesEveryConsumerReleased ==
    phase = "closed" => released = Consumers

ClosedHasNoPhysicalDependencies ==
    phase = "closed" => ~liveJob /\ ~gitDependent

\* We must demonstrate legitimate closure, not prove safety vacuously.
ClosedUnreachable == phase # "closed"

\* Existing source's single consumerReleased=true, presented here as an
\* unsafe abstract early close after run A releases, regardless of run B.
UnsafeSingleReleaseClose ==
    /\ phase = "open"
    /\ released = {"runA"}
    /\ ~liveJob
    /\ ~gitDependent
    /\ phase' = "closed"
    /\ UNCHANGED <<finished, released, liveJob, gitDependent, age>>

UnsafeSingleNext == Progress \/ UnsafeSingleReleaseClose
UnsafeSingleSpec == BaseInit /\ [][UnsafeSingleNext /\ UNCHANGED answers]_recoveryVars

\* Existing age-only fallback may close while a Run is paused between Jobs;
\* this counterexample is a requirement discovery, NOT an installed defect
\* attribution for an individual Workspace removed by existing GC policy.
UnsafeAgeOnlyClose ==
    /\ phase = "open"
    /\ age = "expired"
    /\ released # Consumers
    /\ ~liveJob
    /\ ~gitDependent
    /\ phase' = "closed"
    /\ UNCHANGED <<finished, released, liveJob, gitDependent, age>>

UnsafeAgeNext == Progress \/ UnsafeAgeOnlyClose
UnsafeAgeSpec == BaseInit /\ [][UnsafeAgeNext /\ UNCHANGED answers]_recoveryVars

\* Durable claim history is not the live Workspace.  Consumers abstracts two
\* *already bound* (principal, clientRequestId) keys for distinct Runs; it
\* is not a list of Runs later discovered from active Jobs.  Release(c) above
\* remains conditional on a trusted external finalizer; a terminal Run alone
\* is not its implementation.  Here we refine only observations AFTER Close.
\* A fresh transport or process may submit the same original durable key.

Requests == {"getOriginal", "reserveExact", "reserveChangedRun", "reserveFresh"}
\* PgRuntime::get_workspace_claim / reserve_workspace_claim: first resolve
\* the immutable key.  An existing row is replayed only for its original
\* Workspace, Run and admission digest.  Only a new key needs a live checkout.
ClosedResult(request) ==
    CASE request = "reserveFresh" -> "notFound"
      [] request = "reserveChangedRun" -> "conflict"
      [] OTHER -> IF "runA" \in released THEN "released" ELSE "held"

ReadAfterClose(request) ==
    /\ phase = "closed"
    /\ request \in Requests
    /\ answers' = answers \cup {<<request, ClosedResult(request)>>}
    /\ UNCHANGED vars

RecoveryNext ==
    \/ SafeNext /\ UNCHANGED answers
    \/ \E r \in Requests : ReadAfterClose(r)
RecoverySpec == BaseInit /\ [][RecoveryNext]_recoveryVars
FairRecoverySpec == RecoverySpec /\ WF_vars(Close)

\* Independent consumer oracle. A blanket refusal is as observable as a
\* new HELD birth; neither can satisfy both safety and the SAME closed trace.
ExpectedAnswers ==
    {<<"getOriginal", "released">>, <<"reserveExact", "released">>,
     <<"reserveChangedRun", "conflict">>, <<"reserveFresh", "notFound">>}
ClosedRepliesSound == answers \subseteq ExpectedAnswers
CompleteClosedReadbackUnreachable == ~(phase = "closed" /\ answers = ExpectedAnswers)

=============================================================================
