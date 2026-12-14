-------------------- MODULE HostCursorReceiptR1 --------------------
EXTENDS Integers, FiniteSets, Sequences, TLC

\* One independent cursor key (Attention actor or Topic actor/topic).
\* Model the linearization of a native monotone UPSERT and durable receipt.
\* Two request IDs suffice to falsify the absent-row first-ACK race.
\* This is a bounded abstract transition system; PG source refinement,
\* actual receipt transaction and installed/authorized consumers are separate.
CONSTANT Horizon
ASSUME Horizon \in Nat \ {0}

\* A delivery slot is not a durable request identity. Slots 1 and 3 are
\* compatible caller/worker generations on the SAME Host PG schema. Their
\* order is nondeterministic; neither slot grants authority. The two payloads
\* may match or conflict. Slot 2 models an independent command on this cursor.
\* Native: command_receipts.try_claim_command_receipt serializes the stable
\* client_request_id; operation+request_digest reject different content.
\* AttentionStore.ack / SocialStore.ack_topic_cursor update cursor and receipt
\* in the same transaction. This does not model physical effects outside PG.
Requests == 1..2
Deliveries == 1..3
Key(d) == IF d = 3 THEN 1 ELSE d
NoReceipt == [before |-> -1, after |-> -1]
NoReplay == [id |-> 0, before |-> -1, after |-> -1,
             inFlight |-> FALSE, observedAt |-> 0]
ReceiptType == [before: 0..Horizon, after: 0..Horizon]

VARIABLES cursor, pending, requested, sawAbsent, receipts, history, lastReplay
vars == <<cursor, pending, requested, sawAbsent, receipts, history, lastReplay>>

Init ==
  /\ cursor = 0
  /\ pending = {}
  /\ requested = [i \in Deliveries |-> 0]
  /\ sawAbsent = [i \in Deliveries |-> FALSE]
  /\ receipts = [i \in Requests |-> NoReceipt]
  /\ history = <<>>
  /\ lastReplay = NoReplay

Begin(d, n) ==
  /\ d \notin pending
  /\ receipts[Key(d)] = NoReceipt
  /\ pending' = pending \cup {d}
  /\ requested' = [requested EXCEPT ![d] = n]
  /\ sawAbsent' = [sawAbsent EXCEPT ![d] = (Len(history) = 0)]
  /\ UNCHANGED <<cursor, receipts, history, lastReplay>>

Admissible(d) ==
  /\ d \in pending
  /\ cursor <= requested[d]
  /\ requested[d] <= Horizon
  /\ receipts[Key(d)] = NoReceipt

CommitWithBefore(d, b) ==
  /\ Admissible(d)
  /\ cursor' = requested[d]
  /\ receipts' = [receipts EXCEPT
       ![Key(d)] = [before |-> b, after |-> requested[d]]]
  /\ history' = Append(history, Key(d))
  /\ pending' = pending \ {d}
  /\ UNCHANGED <<requested, sawAbsent, lastReplay>>

\* The native SQL effect returns OLD/NEW at the actual write.
Commit(d) == CommitWithBefore(d, cursor)

\* Prior implementation: a missing row did not lock anything. A second
\* first writer could report zero after the first commit was already visible.
UnsafeCommit(d) ==
  CommitWithBefore(d, IF sawAbsent[d] THEN 0 ELSE cursor)

\* Reject an invalid monotone/horizon request or lose/abort a pending
\* transaction before commit. No cursor or durable receipt effect.
Reject(d) ==
  /\ d \in pending
  /\ ~Admissible(d)
  /\ (receipts[Key(d)] = NoReceipt \/ requested[d] # receipts[Key(d)].after)
  /\ pending' = pending \ {d}
  /\ UNCHANGED <<cursor, requested, sawAbsent, receipts, history, lastReplay>>

Abort(d) ==
  /\ d \in pending
  /\ pending' = pending \ {d}
  /\ UNCHANGED <<cursor, requested, sawAbsent, receipts, history, lastReplay>>

\* inFlight/observedAt are model observations at return, not durable SQL
\* columns, authorization or extra fields in the wire receipt.
ReplayValue(i, held) ==
  [id |-> i, before |-> receipts[i].before, after |-> receipts[i].after,
   inFlight |-> held, observedAt |-> cursor]

\* A call began before the other generation committed this key. Its eventual
\* INSERT will not acquire the key. Replay the original receipt, not a live
\* cursor SELECT. A mismatched coordinate is rejected (Reject above).
FinishHeld(d) ==
  LET i == Key(d) IN
    /\ d \in pending
    /\ receipts[i] # NoReceipt
    /\ requested[d] = receipts[i].after
    /\ lastReplay' = ReplayValue(i, TRUE)
    /\ pending' = pending \ {d}
    /\ UNCHANGED <<cursor, requested, sawAbsent, receipts, history>>

\* Same request ID and same coordinate: replay the historical transition.
Replay(i, n) ==
  /\ receipts[i] # NoReceipt
  /\ n = receipts[i].after
  /\ lastReplay' = ReplayValue(i, FALSE)
  /\ UNCHANGED <<cursor, pending, requested, sawAbsent, receipts, history>>

\* Same ID with changed coordinate is a conflict, not a new transition.
RejectReuse(i, n) ==
  /\ receipts[i] # NoReceipt
  /\ n # receipts[i].after
  /\ UNCHANGED vars

\* Falsifier: recompute a lost response from the current cursor instead of
\* replaying the historical transaction's durable receipt.
UnsafeReplay(i, n) ==
  /\ receipts[i] # NoReceipt
  /\ n = receipts[i].after
  /\ lastReplay' = [id |-> i, before |-> cursor, after |-> cursor,
                    inFlight |-> FALSE, observedAt |-> cursor]
  /\ UNCHANGED <<cursor, pending, requested, sawAbsent, receipts, history>>

Common ==
  \/ \E d \in Deliveries, n \in 0..(Horizon + 1): Begin(d, n)
  \/ \E d \in Deliveries: Reject(d) \/ Abort(d) \/ FinishHeld(d)
  \/ \E i \in Requests, n \in 0..(Horizon + 1): RejectReuse(i, n)

Next ==
  \/ Common
  \/ \E d \in Deliveries: Commit(d)
  \/ \E i \in Requests, n \in 0..(Horizon + 1): Replay(i, n)

UnsafeNext ==
  \/ Common
  \/ \E d \in Deliveries: UnsafeCommit(d)
  \/ \E i \in Requests, n \in 0..(Horizon + 1): Replay(i, n)

UnsafeReplayNext ==
  \/ Common
  \/ \E d \in Deliveries: Commit(d)
  \/ \E i \in Requests, n \in 0..(Horizon + 1): UnsafeReplay(i, n)

Spec == Init /\ [][Next]_vars
UnsafeSpec == Init /\ [][UnsafeNext]_vars
UnsafeReplaySpec == Init /\ [][UnsafeReplayNext]_vars

TypeOK ==
  /\ cursor \in 0..Horizon
  /\ pending \subseteq Deliveries
  /\ requested \in [Deliveries -> 0..(Horizon + 1)]
  /\ sawAbsent \in [Deliveries -> BOOLEAN]
  /\ receipts \in [Requests -> ReceiptType \cup {NoReceipt}]
  /\ history \in Seq(Requests)
  /\ Len(history) <= Cardinality(Requests)
  /\ lastReplay \in {NoReplay} \cup [id: Requests, before: 0..Horizon, after: 0..Horizon,
                                        inFlight: BOOLEAN, observedAt: 0..Horizon]

NoOrphanReceipt ==
  /\ Cardinality({history[j] : j \in 1..Len(history)}) = Len(history)
  /\ \A i \in Requests:
       (receipts[i] # NoReceipt) <=> i \in {history[j] : j \in 1..Len(history)}
  \* A committed key can still have another generation in flight. Its slot
  \* cannot be mistaken for a second logical commit (first conjunct).

ReceiptChain ==
  /\ \A j \in 1..Len(history):
       LET receipt == receipts[history[j]]
           predecessor == IF j = 1 THEN 0 ELSE receipts[history[j-1]].after
       IN /\ receipt.before = predecessor
          /\ predecessor <= receipt.after
          /\ receipt.after <= Horizon
  /\ cursor = IF Len(history) = 0 THEN 0 ELSE receipts[history[Len(history)]].after

ReplayExact ==
  lastReplay # NoReplay =>
    /\ receipts[lastReplay.id] # NoReceipt
    /\ lastReplay.before = receipts[lastReplay.id].before
    /\ lastReplay.after = receipts[lastReplay.id].after

\* Positive witness, via the expected counterexample of the dedicated cfg:
\* the delayed call replays the original after a different logical command
\* advanced this cursor. Ordinary post-commit retry alone cannot satisfy it.
NoHeldHistoricalReplay ==
  ~(lastReplay.inFlight /\ lastReplay.before < lastReplay.after
                         /\ lastReplay.after < lastReplay.observedAt)

=============================================================================
