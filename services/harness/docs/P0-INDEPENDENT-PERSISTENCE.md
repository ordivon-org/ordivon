---
schema_version: 1
id: harness.p0-independent-persistence
title: P0 independent persistence foundation
type: architecture
profile: engineering
lifecycle: historical
source_role: historical
visibility: public
owners:
  - ordivon-harness
audience:
  - builder
  - operator
  - agent
updated: 2026-08-06
summary: Current implementation boundary, contracts, operations, evidence, and remaining cutover work for the independent Harness Journal and CAS.
evidence_status: historical
readiness: EXPERIMENTAL
applies_to:
  - ordivon-harness
related:
  - harness.start
  - harness.architecture
  - harness.status
  - harness.operations
  - harness.compatibility
---
# P0 independent persistence foundation

> Historical SQLite Run Store design and evidence. The current Run Store is PostgreSQL; see the owner README.

## Result before phase detail

Ordivon Harness has a Host-independent persistence kernel for caller-neutral Run contracts, an append-only Run Journal, immutable CAS objects, revision and lease fencing, full-history Doctor checks, and verified backup and restore. H1 promotes that authority into the default CLI for canonical no-Tool DeepSeek `run`, `resume`, `status`, `inspect`, `recover` and `doctor` operations.

This operational promotion does **not** migrate retained production roots. Historical Host Task/Assignment work remains available only through the explicit `host ...` compatibility namespace, and cutover receipts still govern migration of existing deployment state. No Run is dual-written.

## Implemented boundary

The independent path consists of:

```text
HarnessRunContract
→ HarnessRunContinuityStore protocol
   ├── owner-neutral Provider Call, Tool Step and Snapshot values
   ├── stable Run/Assignment binding identity
   ├── scalar caller revision compatibility
   └── no Host store, Journal, CAS or projection types
→ SQLiteHarnessStore
   ├── runs projection
   ├── append-only run_events
   ├── run leases and revision fencing
   ├── caller bindings
   ├── reserved provider_calls and tool_steps projection tables
   └── immutable content-addressed objects
→ EventSourcedRunContinuity
   ├── Provider claim, dispatch, terminal outcome and safe retry
   ├── Tool Intent, Harness-owned Dispatch Fence and Receipt chain
   ├── Run Snapshot, pause and replay source reconstruction
   └── event-sourced continuity Doctor
→ HarnessAgentBridge
   ├── canonical empty Tool surface
   ├── real OrdivonAgentLoop Provider lifecycle
   ├── needs-input Snapshot and resume
   └── durable Provider result replay after response loss
→ HarnessRuntimeBridge
   ├── observation-only search_workspace surface
   ├── caller-neutral HarnessExecutionBinding
   ├── Harness-owned version-2 Runtime Dispatch Fence
   └── exact clientRequestId response-loss reconciliation
→ StandaloneHarnessRunner / IndependentRunRecorder
   ├── pause/resume Trace segments
   ├── caller-neutral Run Receipt
   ├── Recovery Assessment
   └── immutable CompletionProposal without Task acceptance
→ store Doctor / backup / verification / restore
```

`HarnessRunContract` binds caller, objective, Context, Provider, Adapter, requested model, Tool catalog and grant digests, complete budget, completion contract, System Manifest, source and Artifact references, correlation context, privacy policy, creation time, and optional deadline. It contains no Host projection, Host lease, Host Journal revision, Host CAS metadata, Host extension event, Runtime credential, Provider secret, or domain outcome field.

## State root

The P0 state root is explicit and separate from Host:

```text
/var/lib/ordivon/harness/
├── harness.sqlite3
├── objects/
└── SQLite WAL/SHM while open
```

The root and object directory use mode `0700`. The database, WAL/SHM files, and objects use mode `0600`. State roots, databases, and objects reject symlinks and irregular files.

Normal opening does not create a missing database. Only `store-init` initializes a state root.

## Journal schema v1

| Table | Current role |
| --- | --- |
| `schema_info` | active schema version |
| `schema_migrations` | reserved migration receipts and backup path |
| `runs` | checked current Run projection |
| `run_events` | append-only authoritative Run event stream |
| `object_refs` | admitted CAS metadata |
| `run_object_refs` | causal payload and reference retention |
| `run_leases` | bounded single-writer admission |
| `caller_bindings` | caller request to one Run identity |
| `provider_calls` | reserved checked Provider Call projection |
| `tool_steps` | reserved checked Tool Step projection |
| `object_validation` | full-object validation cache |

The Provider Call and Tool Step projection tables remain reserved and non-authoritative. The independent continuity implementation reconstructs its current heads from the append-only Run Event chain and immutable CAS objects. This avoids a two-stage failure window between Event admission and projection update. A later projection migration must prove exact reconstruction before those tables may become operational accelerators.

`RuntimeToolBridge` consumes `HarnessRunContinuityStore` rather than the concrete `HostHarnessRunStore`. Common retained Provider Call, Tool Step, Snapshot, object-view and lifecycle-error values live outside the Host implementation. Both the legacy Host Store and `EventSourcedRunContinuity` implement the same behavioral boundary.

`HarnessAgentBridge` executes and resumes a no-Tool Agent Run using only the independent state root. It now binds both the canonical empty Tool surface and canonical empty Tool Grant, persists the complete Provider lifecycle, records `needs_input` Snapshot state, and replays a completed Provider result after a lost Bridge response without another physical invocation. It deliberately rejects every Tool Call. The first-party CLI binds this backend-neutral continuity through `PostgresHarnessStore`, not a SQLite state root. The historical `HarnessRunner` remains a separate compatibility consumer, not proof of PostgreSQL cutover for every Python entrypoint.

`HarnessExecutionBinding` now owns the caller-neutral immutable inputs required to lower a Tool Call into a Runtime request: Harness Run identity, Workspace reference, binding identity and digest, Tool catalog and optional Tool Grant digests, deadline, Runtime binding digest, and uniquely sorted foreign references. Generic Runtime request construction and `lower_runtime_tool` no longer import Host types. The legacy `RuntimeToolBridge` adapts its current `CommittedHarnessAssignment` into the same Binding and preserves the exact existing client request identity and foreign-reference bytes.

`HarnessRuntimeBridge` proves a Tool-bearing `OrdivonAgentLoop` can execute from only the independent Harness state plus a caller-supplied Runtime client. P0 deliberately exposes only observation-only `search_workspace`, lowers it to `workspace.exec`, appends a version-2 Harness Dispatch Fence, records the Tool Intent before physical admission, and reconciles transport response loss through the original `clientRequestId` without redispatch. Zero or multiple matching Runtime Jobs become durable UNKNOWN observations; pre-admission Runtime rejection remains model-correctable and does not claim physical dispatch.

`StandaloneHarnessRunner` is the Host-free execution surface underneath the primary CLI and Python API. `IndependentRunRecorder` retains every returned Trace segment without changing a paused Run back to active, combines those segments on terminal admission, and binds the resulting Trace to an `IndependentHarnessRunReceipt`. Candidate completion additionally creates an immutable caller-neutral `IndependentCompletionProposal`; this completes the Harness Run but does not accept a Host Task or domain outcome. Recovery Assessments use the same independent binding and remain status-preserving Journal events. H1 `recover` records a safe assessment only when the CLI can prove a no-Tool Run has no active ambiguous Provider state; Tool-bearing or ambiguous work remains UNKNOWN and requires external reconciliation.

Independent Provider Call writes now use schema v4, and the exact schema-v3 decoder remains only for retained historical Provider Call objects. The obsolete caller-neutral Provider Call v2 typed codec is no longer a supported reader or writer; current estate evidence shows its remaining bytes only as superseded historical references in completed experiment roots, which remain inspectable through the generic Journal/CAS read surfaces. Dispatch Fence v2 remains current where Runtime effect fencing requires its independent Run revision and `ordivon.harness` authority projection.

## Store operations

Initialize and inspect the independent root:

```bash
ordivon-harness \
  --harness-state-root /var/lib/ordivon/harness \
  store-init

ordivon-harness \
  --harness-state-root /var/lib/ordivon/harness \
  store-doctor

ordivon-harness \
  --harness-state-root /var/lib/ordivon/harness \
  store-inspect HARNESS_RUN_ID

ordivon-harness \
  --harness-state-root /var/lib/ordivon/harness \
  store-events HARNESS_RUN_ID
```

Create and verify an online backup:

```bash
ordivon-harness \
  --harness-state-root /var/lib/ordivon/harness \
  store-backup /root/backups/ordivon-harness/backup-001

ordivon-harness \
  store-verify-backup /root/backups/ordivon-harness/backup-001
```

Restore only into an absent destination:

```bash
ordivon-harness \
  store-restore \
  /root/backups/ordivon-harness/backup-001 \
  /var/lib/ordivon/harness-restored
```

A backup contains an online SQLite snapshot, every object referenced by `object_refs`, and a canonical manifest binding the database digest, object file digests, content addresses, kinds, lengths, creation time, and source Doctor summary. Verification compares the manifest, SQLite integrity, object envelopes, content addresses, and exact database object-reference set. Restore opens the copied state and runs a full Doctor before publication.

## Bounded atomic Event batches

`SQLiteHarnessStore.append_events()` admits up to 256 contiguous Events for one Run under one exact lease and one SQLite transaction. The batch advances the checked Run projection once to the final revision, inserts every Event and object edge, and consumes the lease only after the complete commit. A complete exact replay after response loss returns the existing batch; a partial replay, same identity with different bytes, later-in-batch cause, Event after a terminal transition, stale revision, or stale lease fails without advancing the Run.

Single-Event `append_event()` uses the same path, so batching does not introduce a second admission semantics. The batch is a storage optimization for already ordered Harness-owned Events, not a parallel Tool scheduler, distributed transaction, or permission to hide intermediate causal records.

The repository-owned `scripts/harness_p0_scale_acceptance.py` constructs the accepted 1,000-Run / 100,000-Event workload, reopens the Store, runs full Doctor reconstruction, samples current Run inspection, and emits an integrity-bound receipt. `scripts/local-acceptance run` includes a small deterministic smoke; the full scale receipt remains a deliberate release/closeout action.

## Admission semantics

- one caller identity and caller Run reference bind at most one Harness Run;
- exact duplicate Run creation returns the existing Run;
- one Event identity may be replayed only with identical content, references, revision, cause, and time;
- each non-creation Event requires the exact current Run revision and a live exact lease;
- an admitted Event consumes its lease;
- an expired lease may be replaced with a higher lease revision;
- terminal Run status refuses another Event or lease;
- missing, modified, wrong-kind, wrong-mode, or symlinked objects fail closed;
- Doctor reconstructs Run revision, status, terminal identity, update time, and Contract binding from the event history.

These semantics are local single-node fencing. They do not claim distributed consensus.

## Frozen migration inventory

`specs/p0-persistence-inventory-v1.json` (removed in H3) freezes 27 current durable object classes and 15 Host extension Event kinds at Harness revision `796e9f07899a250ea4d87ae3e96f38c7172ff674`.

Each entry records its current owner, intended P0 owner, schema versions, source literal, privacy class, causal role, and migration disposition. The checker `scripts/check_p0_persistence_inventory.py` (removed in H3) verifies that the inventory remains bound to current source literals and its canonical digest.

The cutover rules are fixed and now executable:

```text
new Run dual write                forbidden
bulk historical byte rewrite      forbidden
active legacy Run at cutover       forbidden
active independent Run at cutover  forbidden
legacy Host-backed reader          retained
legacy writer after activation     rejected before Runtime access
rollback after independent work    forbidden
```

`cutover-inventory` scans every Host Task for legacy native Harness state and Ordivon Harness external requests, fully doctors the target independent Store, and lists every Run projection. `cutover-activate` publishes the canonical inventory plus an append-only, digest-chained receipt under the Host state root. That deployment receipt—not either Run database—selects the writer. Receipt or inventory tampering, a sequence gap, root drift, or mode-chain conflict fails closed.

## Verified evidence

The focused P0 suite proves:

- caller-neutral Contract round-trip and exact decoding;
- no Host imports in the new core Contract, Store protocol, or SQLite store modules;
- deterministic Contract and Event identities;
- close/reopen reconstruction;
- Event idempotency and conflict detection;
- Run revision and lease fencing;
- terminal closure;
- private modes and symlink rejection;
- missing CAS failure on reopen;
- online backup, tamper detection, verification, and independent restore;
- Provider claim exclusion, expiry takeover, dispatch fencing, terminal idempotency, UNKNOWN recovery and safe retry accounting;
- losing Provider completion cannot retain an unreferenced result object;
- Tool Intent, version-2 Harness authority Fence, non-terminal and terminal Receipt chains, stale Fence rejection and Snapshot replay;
- a real no-Tool Agent Loop candidate completion with no Host or Runtime access;
- Provider result replay after a durable completion response loss with zero physical redispatch;
- `needs_input` Snapshot close/reopen and second-turn completion;
- caller-neutral Execution Binding round-trip, deterministic request and patch identities, and Host-free Tool lowering;
- exact compatibility of legacy Host Runtime request identity and foreign references through the Host adapter;
- a Tool-bearing independent Agent Loop using Harness-owned Runtime references and Dispatch Fence authority;
- Runtime response-loss reconciliation with one physical dispatch, plus fail-closed zero/multiple-match handling;
- pre-admission Runtime rejection represented as a model-correctable durable Tool Observation;
- direct and pause/resume Standalone Runner completion with combined restart-inspectable Trace segments;
- immutable independent Run Receipt and caller-neutral CompletionProposal bound to the Contract and Trace;
- status-preserving Recovery Assessment admission and close/reopen validation;
- explicit CLI separation between Host state and Harness state;
- Host request-only commit gap followed by response-loss retry to the same completed Harness Run;
- two independently reopenable histories with one physical Harness execution and no Host Task completion;
- caller-neutral CompletionProposal collection through the Host foreign-Run binding;
- active legacy and independent Run inventory with exact blocker identities;
- append-only activation/rollback receipts with inventory binding and tamper detection;
- legacy writer rejection after activation and rollback refusal after independent work;
- compatibility with the complete existing Host-backed Harness suite.

Repository gates and exact revision receipts remain the stronger evidence for a particular commit.

## Not yet implemented

This foundation does not yet provide:

- production `HarnessRunner` selection of the independent Agent path;
- checked Provider Call and Tool Step accelerator projections; the Event chain remains authoritative;
- production `/var/lib/ordivon/harness` deployment;
- automatic observation export.

## Package boundary

The base wheel now depends only on the exact Protocol revision. `ordivon_harness.api`, package-root discovery, explicit owner modules, independent CLI commands, SQLite Journal/CAS operations and the Standalone Runner import and execute without `ordivon-host`. The isolated wheel gate proves a candidate-completed Run can be persisted, closed, reopened, inspected and fully doctored in an environment where `ordivon_host` is absent.

The historical Host-backed API remains available through the exact `host` extra and is installed by the repository development group for the complete regression suite. Package-root compatibility exports resolve lazily so importing the package itself does not silently pull Host.

## Historical Host foreign-Run integration (retired)

`OrdivonHarnessExternalExecutorAdapter` existed during the P0 migration as a duck-typed Host-free bridge. This section records that historical cut only. The current package no longer ships the adapter because no tracked production-code, CLI, service, or deployment consumer remained; higher-level orchestration uses the caller-neutral Harness API/CLI instead.

The local P0 roundtrip injects delivery loss after Harness completion but before Host binding. Host retains only its immutable request; retry calls the Adapter again, finds the same terminal Harness Run, records one foreign binding, and collects the proposal. The receipt proves one physical Harness execution, two Adapter start calls, independently healthy Host and Harness histories, Host Task state `ready`, and Harness Run state `completed`.

## Cutover control

The cutover journal lives under the Host state root because the legacy writer always knows that root and must be unable to bypass the selected mode. It is operational deployment authority, not Task or Harness Run authority. Inventories and receipts are immutable private files; receipts form a contiguous previous-digest chain. At that historical cut, the independent adapter wrote only the Harness Journal/CAS, while legacy reads remained available from Host history.

Activation does not migrate or rewrite historical bytes. It disables only legacy Host-backed write commands. At that historical cut, independent work could enter through either the primary Harness CLI/Python API or the Host external-executor boundary; both wrote only the Harness Journal/CAS. A rollback receipt can restore legacy selection only while no independent Run or Host external request has been created since activation.

## Next migration slice

The atomic batch implementation, complete regression gate, 1,000 Run / 100,000 Event receipt, and bounded fault matrix now pass. Work moves to reachable exact cross-repository release pins, production state-root initialization, backup/rollback receipts, and final no-dual-write cutover disposition. Runtime or foreign Run success must still never become semantic Task acceptance.

## Stop conditions

Stop and redesign if the migration requires mutable Host projection fields for Run recovery, makes Host decode Harness internal events, writes a new Run to both stores, weakens Provider or Runtime response-loss reconciliation, or turns the Store protocol into a general workflow or domain state model.
