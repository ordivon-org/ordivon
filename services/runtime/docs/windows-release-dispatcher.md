# Windows Release Dispatcher (R1)

Status: architecture + typed decision core landed; hosted executor is the
next slice. This document is normative for both.

## 1. Problem

A running PostgreSQL Runtime's normal Runner must not execute a self-release:
the release stops the Runtime, and a process cannot reliably replace its own
image. The Linux platform solves this with an independent systemd timer that
consumes accepted ReleaseEffects. Windows has no systemd, and the current
readiness probe hard-codes `/usr/bin/systemctl`, so `release.apply` is absent
even when every real prerequisite exists.

The missing component is not a permission bit. It is a durable consumer that
lives outside the Runtime and the Broker.

## 2. Non-goals

- No second policy engine, scheduler or message broker.
- No self-update performed by the Runtime process.
- No unverified payload: the executor verifies provenance before apply.
- No forced `structuredReleaseConfigured = true`; readiness is evidence.

## 3. Reference architectures

| Concern | Reference | What we adopt |
| --- | --- | --- |
| Updater outside the target | Omaha (Chrome/Google Update) | separate privileged executor, signed manifest, ping-back |
| Immutable payload + pointer switch | Capistrano `releases/` + `current` | `install_dir/<commit>` + SCM `ImagePath` switch, preimage retained |
| Plan / drain / execute | Rancher `system-upgrade-controller` | effect intent, drain gate, idempotent apply, receipt |
| Trust root | Sigstore + SLSA + GitHub attestations | verify at install time, not only in CI |
| Exactly-once intent | transactional outbox + idempotency key + receipt | effect + Job in one transaction, receipt is authority |

Deliberately not adopted: an updater framework dependency. Under a single-node,
no-orchestrator, PostgreSQL-as-intent-store constraint, these projects supply a
shape, not code we can reuse without importing their operating model.

## 4. Formal model

### 4.1 State

For one ReleaseEffect Job, the durable facts are:

```
terminal        : Bool          -- jobs.resolution IS NOT NULL
dispatch_issued : Bool          -- RELEASE_OPERATOR_DISPATCH_ISSUED committed
reserved        : Bool          -- admission reservation active/held
receipt         : Unobserved | Ambiguous | Observed(Disposition)
Disposition     = Deployed | RolledBack | NotCommitted | RollbackFailed | ReconciliationRequired
```

`receipt` is three-valued on purpose. Absence is not failure, and ambiguity is
not success. This is the same truncation the runtime applies elsewhere: an
unresolved external effect stays unresolved rather than being coerced.

### 4.2 Transition

`decide : Snapshot -> Action` is total and pure:

```
terminal                                  -> Idle
dispatch ∧ Observed(Deployed)             -> SettleDeployed
dispatch ∧ Observed(RolledBack)           -> SettleRolledBack
dispatch ∧ (Unobserved | Ambiguous |
            NotCommitted | RollbackFailed |
            ReconciliationRequired)       -> ReconcileOnly
¬dispatch ∧ Observed(NotCommitted)        -> SettleNotCommitted
¬dispatch ∧ Observed(RolledBack)          -> SettleRolledBack
¬dispatch ∧ (Observed(Deployed) |
             Observed(RollbackFailed) |
             Observed(ReconciliationRequired) | Ambiguous)
                                          -> ReconcileOnly
¬dispatch ∧ Unobserved ∧ reserved         -> ClaimAndDispatch
¬dispatch ∧ Unobserved ∧ ¬reserved        -> ReconcileOnly
```

### 4.3 Invariants (safety)

- I1: `terminal` is absorbing. No action other than `Idle`.
- I2: once `dispatch_issued`, the effect is never dispatched again — even when
  the receipt is missing. Crash recovery is reconciliation, never replay.
- I3: `Deployed` without a dispatch boundary is contradictory evidence and is
  never settled.
- I4: ambiguity never produces a terminal settlement.
- I5: dispatch requires both no boundary and a live durable reservation.

I2 is the typed form of "at-most-once external effect". It is enforced by the
transition function, not by dispatcher etiquette.

### 4.4 Categorical reading

- An effect intent is an object in a category of durable facts; a transition is
  a morphism; `decide` is the unique morphism out of the initial object for a
  given snapshot (the mediating arrow of the coproduct of cases).
- The receipt is a section of the readback projection: it witnesses that the
  external transition happened. `Unobserved` and `Ambiguous` are not sections.
- Reconciliation is path-equivalence: two histories are equivalent exactly when
  they present the same receipt identity. This is why restart resumes by
  reading a receipt rather than by remembering an in-process step.
- The dispatcher is a functor from accepted effects to world transitions,
  preserving composition (`apply ∘ plan`) and identity (exact replay), with the
  receipt as the natural transformation witnessing the external leg.

These are design constraints, not decoration: they are exactly the properties
encoded as `decide` and its tests.

## 5. Modules and boundaries

```
runtime-release effect (PG, atomic with Job)
        │  release.apply (MCP) — only when readiness is evidence
        ▼
ReleaseEffect row  ──►  hosted dispatcher (outside Runtime/Broker)
        │                     │ claim: advisory lock + DISPATCH_ISSUED
        │                     │ execute: platform deployer (idempotent, receipt)
        │                     └─ heartbeat: bounded liveness file
        ▼
immutable receipt  ◄── release.get / reconciliation
```

Current slice:

- `server/pg_server/dispatcher.rs` — `DispatcherProbe`, `ProbeStanding`,
  `EffectSnapshot`, `ReceiptStanding`, `DispatcherAction`, `decide`, and the
  heartbeat evaluator. Pure; no SQL, no process spawn, no mutation.
- `server/pg_server/catalog.rs` — readiness consults the configured probe:
  `SystemdTimer` on Linux, `HeartbeatFile` where systemd does not exist.
- `pg_main/server_bind.rs` — `ORDIVON_PG_RELEASE_DISPATCH_HEARTBEAT` selects
  the heartbeat probe; otherwise the existing timer name is required.

Next slice:

- `ordivon-runtime-pg-release-dispatch` binary: claim/settle port of the
  Linux operator over the same PG state machine, invoking
  `ordivon-runtime-windows-deploy.exe apply`, plus attestation verification.
- Windows packaging: Scheduled Task (LocalSystem, 30 s) or Shawl-hosted
  service; install/uninstall scripts; heartbeat written every iteration.

## 6. Readiness contract

`structuredReleaseConfigured` becomes true only when all hold:

1. `ORDIVON_PG_RELEASE_SOURCE_REPO`, `_OPERATOR_BIN`, `_RECEIPT_ROOT` are set and
   valid.
2. `_stage_control` has `QUALIFIED_RELEASE` for the configured source SHA with
   `promotion_allowed = true`.
3. The configured dispatcher is alive:
   - Linux: `systemctl is-active --quiet <timer>`.
   - Windows: a fresh, well-formed heartbeat from the dispatcher image.

A missing, stale, malformed, future-dated or unreadable heartbeat is never
readiness. The writer must replace the file atomically (temp file + rename):
a torn read is `Malformed` and therefore not alive. The default maximum age is
90 seconds; a dispatcher that polls every 30 seconds leaves room for two missed
iterations before readiness drops.

Setting the environment without a dispatcher cannot enable release.

## 7. Enabling sequence (after the executor slice)

1. Land and sign a Runtime build containing this probe.
2. Install the dispatcher with its heartbeat path and a bounded max age.
3. Write the `QUALIFIED_RELEASE` row for the exact source SHA.
4. Confirm `runtime.describe.structuredReleaseConfigured = true`.
5. Apply one release effect in a controlled window; verify receipt, preimage,
   and rollback path.
6. Only then leave the dispatcher enabled.
