---
schema_version: 1
id: runtime.currentness
title: Runtime Currentness and Agent Cognitive Contract
type: architecture
profile: engineering
lifecycle: active
source_role: canonical
visibility: public
owners:
  - ordivon-runtime
audience:
  - builder
  - operator
  - agent
updated: 2026-10-18
summary: Canonical rules for separating Runtime source, live deployment, planning projections, client-visible capabilities, execution evidence, and semantic completion.
evidence_status: verified
readiness: READY
applies_to:
  - ordivon-runtime
related:
  - runtime.model
  - runtime.status
  - runtime.releases
---

# Runtime Currentness and Agent Cognitive Contract

## One sentence

Runtime commits and reconciles physical execution truth. It does not decide what a Task means or whether the user's objective is semantically complete.

## Four currentness scopes

Never collapse these four scopes into one word such as `current`:

| Question | Authority |
| --- | --- |
| What does current source implement? | exact Git revision plus source/tests/generated Tool catalog |
| What is this node running now? | live service/configuration, deployment receipt, `runtime.describe`, and Runtime inspection |
| What did a design or refactor plan intend at its recorded revision? | the planning projection and its `truthRole` / source revision |
| What can this caller invoke now? | that caller's effective discovered/exposed Tool surface |

A fact from one row is not evidence for another row. Source ahead of deployment is not a production failure by itself. A healthy server catalog does not prove an external connector exposes every Tool. A planning file remains historical analysis when source moves past its recorded revision.

## Agent lookup law

Before acting, classify the question:

1. **Source question** — inspect the exact Git owner revision and tests.
2. **Live-node question** — query live Runtime state; do not copy a repository claim into production truth.
3. **Planning question** — use planning files only as revision-bound analysis, never as current implementation truth.
4. **Client-capability question** — inspect the effective client/connector Tool set; server discovery or a deployment receipt alone is insufficient.

If two scopes disagree, preserve both identities and report the mismatch. Do not resolve it by guessing which one is newer or intended.

For live-node status or diagnosis, use the receipt-bound installed operator artifact set unless validating one exact candidate bundle. Do not combine a source-tree operator wrapper with companion binaries from a different deployed receipt; a version-mixed diagnostic result is not live Runtime truth.

## Identity law

- Host Work / WorkSnapshot: durable semantic work continuity and revisioned checkpoint evidence.
- Harness Run Contract / Agent Run: bounded cognition, provider/tool loop, checkpoints, and completion proposal.
- Runtime Job / Attempt: one admitted physical operation and one bounded execution history.

Correlation does not transfer ownership. Runtime foreign references remain opaque.

## Completion law

- **execution completion** — Runtime has conclusive terminal execution evidence;
- **delivery/effect standing** — a structured effect owner has evidence that the external effect committed, did not commit, rolled back, or remains unknown;
- **semantic completion** — Host/domain/human judgment that the actual objective is satisfied.

`semanticCompletionEvaluated=false` is a boundary, not an error. Process exit zero and Artifact existence never promote themselves to semantic success.

## Authority law

Information visibility, execution authority, provider permission, and domain acceptance are different facts.

`trusted_local` inherits the installed service user's authority. `contained_local` reduces ambient authority but is not a hostile-code sandbox. Credential/InputAuthority binding proves only the Runtime-owned binding/delivery contract; it does not prove external-provider permission or success.

## Replay and ambiguity law

- Exact replay resolves an existing Job before reinterpreting today's Workspace, policy, provider, credential, or input world.
- A durably admitted operation may be physically dispatched later.
- `job.get` and `job.list` are projection-only.
- `job.observe` may reconcile or dispatch the exact already-admitted Job; it never creates a new Job.
- Unknown or ambiguous physical commitment is reconciled, not blindly retried with a new operation identity.

## Planning law

Files under `planning/` are analysis, refactor fences, evidence, or historical plans. Every planning JSON must declare a non-authoritative `truthRole` and at least one exact source revision binding. Their recorded source revision scopes their claims; age alone does not make them invalid evidence, and age never promotes them to current truth.

When a planning projection conflicts with current source, the source/test contract answers implementation questions and the planning projection remains historical rationale unless explicitly refreshed.

## Client catalog law

The Runtime server Tool catalog and an external client's visible Tool set are separate compatibility gates. If a required Tool exists on the live server but is absent from the controlling client, classify the workflow as a client/connector capability gap and use that client's refresh/review path. Do not manufacture an equivalent effect through a weaker generic Tool merely to bypass the gap.

## Stop rule

Do not add another state owner, scheduler, workflow engine, effect registry, or semantic-completion database to solve a currentness misunderstanding. First point the Agent at the existing authority above.
