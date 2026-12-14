---
schema_version: 1
id: harness.start
title: Ordivon Harness
type: start
profile: organization
lifecycle: active
source_role: canonical
visibility: public
owners:
  - ordivon-harness
audience:
  - user
  - builder
  - operator
  - agent
updated: 2026-11-09
summary: Public entry to the durable cognitive execution substrate for bounded Agent Runs, with explicit cognition, Provider and Tool continuity, recovery, evidence, and caller/domain boundaries.
evidence_status: verified
readiness: READY
applies_to:
  - ordivon-harness
related:
  - harness.quickstart
  - harness.status
  - harness.architecture
  - harness.compatibility
  - harness.verification
  - harness.operations
  - harness.data-privacy
  - harness.releases
  - harness.authority
---
# Ordivon Harness

An Agent Run is more than one model response.

A Provider call may be interrupted. A Tool may have changed the world before its response is lost. The caller may supply new information. The Agent may decide that some evidence should remain in its current cognition while other history should not be replayed. A model may conclude that its bounded Run is finished while the caller's Task is still unresolved.

**Ordivon Harness makes that bounded Agent Run durable without taking the Agent's semantic choices away from it.**

The caller binds one exact `HarnessRunContract`. Higher-level planning, resource allocation, profile selection, retries across separate Runs, and successor creation remain caller/domain/workflow responsibilities. Harness preserves only the structural truth needed to run, pause, recover, and inspect that exact bounded Run: Provider identity, current cognition, admitted actions, Tool effects, budget, evidence, and completion proposal.

It does **not** build the Agent's world model, decide which evidence is important, or decide whether a domain objective is finally satisfied.

## PostgreSQL persistence direction (PG-first)

Harness's long-term persistence backend is **PostgreSQL only**. PG owns the
Harness Journal, content-addressed objects (`BYTEA` with verified canonical
hashes), Run projections, and revision-fenced leases in an explicitly
provisioned Harness schema. Host and Runtime retain their separate authority;
shared database technology is *not* shared domain truth.

The first consumer-qualified PG path is
`PostgresHarnessStore(dsn, schema="harness", initialize=False)`, and the
supported `HarnessAgentRun.create(...)` / `open(...)` APIs.
The operator must provision the named Harness schema and supply the DSN; the
Run API never silently creates a database, switches to SQLite, or dual-writes.
A fresh test schema can be initialized explicitly with `initialize=True`.

Run `HARNESS_PG_TEST_DSN='...' mise run pg:verify` against a dedicated
PostgreSQL test database. The tests use separate temporary schemas and check
real two-connection leases, atomic event admission, exact replay, H06
cognition replan/commit, H04 Tool receipt fencing, and supported Run
pause/reopen/resume. No real PostgreSQL service means **not qualified**, not
an automatic success.

**PG-only CLI cutover:** The first-party ordivon-harness CLI now
requires HARNESS_PG_DSN, optionally HARNESS_PG_SCHEMA (default harness).
Store, independent Run, pause/reopen/resume and inspection commands use
PostgreSQL. Without PG configuration it fails; --state-root and legacy
SQLite backup/restore are retired. No old data are migrated. The old
direct Python API and legacy implementation are not yet fully retired;
do not confuse CLI cutover with whole-library PG-only completion.

Workspace-bearing Gateway `run` and `resume` also take
`--runtime-claim-url http://127.0.0.1:<port>/harness/mcp` and
`--runtime-claim-bearer-token-file <private-runtime-bearer>`. Use the Runtime
owner for the same physical Workspace, not the Gateway bearer or a second
registry. A fresh Run reserves the Workspace before the Harness PG commit;
resume reads the original held claim, never adopts another Workspace
automatically. A finished Run or Job does not release the only workspace
copy. Model-only Runs and the read-only `gateway-profile` need neither flag.

## Backend-neutral Continuity and Bridge LEGO

The reusable continuity and bridge implementations are backend-neutral:
`ordivon.run_continuity.EventSourcedRunContinuity`,
`ordivon.agent_bridge.HarnessAgentBridge` and
`ordivon.runtime_bridge.HarnessRuntimeBridge`. They consume the
`HarnessStore` behavioral port, not a SQLite connection. The first-party
CLI continues to bind that port through `PostgresHarnessStore` only.
Neither Bridge owns Runtime, Host, Provider or domain truth.

**Recursive LEGO R2.1 (source representation):**

- `I`: exact `HarnessRunContract`, `HarnessStore` port, clock and optional
  caller-bound Runtime binding / Tool grant
- `O`: Provider, Tool and Run snapshot records, dispatch fences and receipts
  or an explicit UNKNOWN recovery requirement
- `S`: event-sourced Run revisions, leases, claim/dispatch/commit state,
  Tool step and WorkingSet projections
- `pre`: matching Run/Contract digest, qualified Store, current lease and
  revision, and exact Tool authorization
- `post`: exact event/receipt identity; response loss never permits blind
  redispatch or unqualified domain success
- `inv`: scoped Provider Claim model invariants on dispatch, acknowledgement,
  leases and privacy, with deliberately reachable counterexample probes
- `eff`: existing Store transactions and caller-supplied Runtime/Provider
  effects; no new registry or authority
- `c`: UNKNOWN for general execution cost without real measurement
- `epsilon`: UNKNOWN until Python/SQL refinement and deployed execution
  are independently qualified
- `prov`: `formal/ProviderClaimR1.tla`, native tests, and exact Git SourceCut
- `unfold`: specification -> TLC bounded model -> implementation/Store
  readset -> real PostgreSQL and Runtime/Provider consumers

**Human:** use `ordivon-harness doctor` with `HARNESS_PG_DSN` and an
explicit Harness schema. Use the existing `mise run formal:verify` and
`HARNESS_PG_TEST_DSN=<dedicated-test-DSN> mise run pg:verify` workflows.
Never infer live deployment from a local model or a mocked Store.

**Agent:** read the exact SourceCut and Contract, bind the current three
modules through the established Store port, then verify the affected
property with Owner-native formal and real-consumer evidence. Report
`MODEL_VERIFIED`, `IMPLEMENTATION_REFINEMENT_UNKNOWN`,
`PG_CONSUMER_VERIFIED/UNKNOWN` and `INSTALLED_VERIFIED/UNKNOWN` separately.
Do not create aliases for deleted names or reinterpret UNKNOWN as FALSE.

Browserless conversation binding payload and receipt semantics now live in
the backend-neutral scripts/conversation_binding_contract.py. Normal PG read
and write no longer depend on importing the SQLite concrete Store.
Historical source qualification still imports SQLite explicitly, when needed.
No new Store or database authority is introduced.

Browserless wake-turn identity validation now lives in
`scripts/wake_turn_contract.py` (digest/text checks and `WakeTurnConflict`),
shared by PostgreSQL and the legacy SQLite source reader. The PostgreSQL
cutover adapter still imports `SQLiteWakeTurnMap` only when qualifying an
explicit legacy source; this does not make SQLite a PG write authority.
No new Store, persistence registry, or Owner is introduced.

The unconsumed `store_ops.py` SQLite backup/restore utility and its dedicated
self-contained tests are retired. The first-party CLI has already rejected
those legacy commands; native PostgreSQL backup/recovery is a database Owner
duty, not a second Harness SQLite restoration implementation.


The legacy Run Store and its file CAS are retired. Run persistence uses
`PostgresHarnessStore`; backend-neutral recovery contracts now run against
isolated PostgreSQL. Historical Git evidence preserves the former files.
Separate browser automation migration inputs are not Run Store authority.

## Why Harness exists

Consider a Tool-bearing Run:

```text
Agent asks for a Tool effect
→ Harness admits one exact Tool intent
→ Runtime begins physical work
→ the effect may occur
→ the response path breaks
→ the Agent process disappears
```

On restart, blindly issuing the Tool again may duplicate the effect. Replaying every old message may also give the model stale or irrelevant cognition. Treating a recovered Provider response as Task completion would be a third error.

Harness therefore keeps three questions separate:

1. **What actually happened in this Run?** — canonical execution history and receipts.
2. **What should the Agent see now?** — Agent-selected cognition plus current caller/Tool context.
3. **What actions are admitted now?** — exact per-turn capabilities, Tools, budgets, and provenance.

Those answers are related, but they are not one message list.

## Responsibility boundary

Harness owns **how one admitted Agent execution attempt becomes durable, executable, and recoverable**.

```text
Canonical History       what happened in the Run
Durable Cognition       Agent-selected WorkingSet
Interaction Cognition   current caller ingress
Attempt Cognition       current Provider/Tool exchange
Execution Control       exact actions, provenance and budgets allowed now
Effects                  admitted Tool intents and bound physical evidence
```

The effective model view is compiled from current cognition and execution control. It is not a replay of complete Run history.

Other owners keep their own meaning:

| Fact or responsibility | Owner |
| --- | --- |
| caller Task, domain objective, final semantic acceptance | caller / Host / domain |
| Agent selection of current evidence and next action | Agent within delegated authority |
| bounded Run structure, Provider/Tool continuity, current cognition mechanics | Harness |
| local Workspace/Job/Attempt execution truth | Runtime |
| external-world/native occurrence truth | the external owner/provider/domain |

A Host may call Harness, but Host is not a Harness dependency and does not store Harness Run state. Harness may return a `CompletionProposal`; that proposal is **not** Host Task completion or domain truth.

**Typed Tool/Run state LEGO** (`harness.direct-protocol-enum-boundary`): direct
construction of a Tool Step Intent, Tool Step Receipt, or Run Snapshot accepts
only the Owner's existing `HarnessRecoveryConsequence`,
`HarnessToolStepStatus`, and `HarnessRunPauseReason` enum members. A raw
string must never bypass CANCEL_REQUESTED Runtime Job binding,
EFFECT_DISPATCH_PENDING active-intent fencing, or recovery classification.
Implementation: `src/ordivon_harness/protocol.py`. Native negative consumers:
`tests/test_postgres_tool_continuity.py`, including `python -O` fault cases;
acceptance: `mise run verify`. This is Harness bounded-Run continuity, not
external-effect truth and not a new status registry.

## One normal Run

```text
caller authors Contract
→ Harness creates durable Run identity
→ current Working View is projected
→ Provider receives exact request-bound actions
→ Agent reasons and may:
     • conclude the bounded Run
     • call an admitted Runtime/World Tool
     • change selected durable cognition
     • promote exact caller ingress into durable cognition
     • inspect bounded cognition history when admitted
→ Harness records structural/effect evidence
→ pause, recover, or continue as needed
→ Harness emits Run Receipt + optional CompletionProposal
→ caller/domain decides what that result means
```

Provider-specific wire state may exceed reconstructed semantic messages, but the current contracted product does **not** expose a generic `ProviderToolContinuation` primitive. Opaque Provider-local continuation therefore remains Provider/integration-local unless fresh direct pressure earns a bounded Harness surface.

## Status

Harness is **pre-1.0 but operational** as an independent, caller-neutral durable cognitive execution substrate. The first-party CLI uses the PostgreSQL Harness Journal/CAS only; the supported Python Agent Run create/open API requires the selected PostgreSQL schema; old state-root entrypoints are retired. The former Host-backed Assignment/Runner/cutover product line was removed and has no supported compatibility path.

Current maturity and known limits live in [`docs/STATUS.md`](docs/STATUS.md). Exact evidence interpretation lives in [`docs/VERIFICATION.md`](docs/VERIFICATION.md).

## What works

The current product includes:

- immutable `HarnessRunContract` attempt authority with caller/objective/context, Provider/Adapter, Tool catalog/grant, budgets, privacy and completion contract;
- PostgreSQL-backed CLI Journal/CAS with leases, revision fencing and Doctor; the remaining direct Python SQLite writer is a legacy API, not an alternative CLI backend;
- durable Provider Call claim/dispatch/completion/failure state and response-loss recovery;
- durable Tool intent, dispatch fence, receipt/observation and Runtime reconciliation boundaries;
- Agent-owned WorkingSet/WorkingView selection separated from canonical history;
- caller interaction ingress that can remain transient or be explicitly promoted by the Agent into durable cognition;
- attempt-local Tool cognition that survives recovery but expires when a successor cognition attempt commits;
- bounded historical committed-cognition inspection and exact pin re-selection;
- cross-Run reusable cognition remains caller/domain-owned: an external owner selects and verifies an exact `HarnessWorkingViewSource`, then passes it through the existing `HarnessCognitionSeedSource` path; Harness adds no reusable-reference registry, resolver or topology ontology;
- request-bound `AgentTurnRequest.tools` and Harness-native capabilities, so installed mechanisms do not silently become current action authority;
- advanced opt-in bounded ToolProgram composition: the Agent may author one linear program over only the exact Tools admitted on that turn, while every inner step remains one normal physical Tool Call with existing budget, effect evidence, recovery and UNKNOWN semantics; intermediate Tool content is mechanically consumed and only one compact program result returns to the model;
- exact request-bound action truth stays on `AgentTurnRequest`; `HarnessAgentRun.explain()` reports validated in-process Contract/process composition directly, without an aggregate capability/workbench registry;
- exact request-bound Tool working-set subtraction remains in the existing turn projection; application/domain code owns current standing and branches directly on owner-native facts rather than compiling a second InteractionContext ontology;
- historical currentness-pressure experiments remain evidence that current standing can matter to Agent action choice, but the experimental generic InteractionContext/Affordance compiler is retired from current product code;
- `HarnessAgentRun` as the supported Python handle for an exact Run; PG-native composition uses create(dsn, schema, ...) and open(dsn, schema, ...) without a legacy state-root overload, with `HarnessAgentRun.explain()` for process-local composition inspection without Provider/Runtime liveness claims;
- observation-only source retrieval remains available through the existing Runtime-backed `search_workspace` / `workspace.read` mechanics plus exact Execution Binding and digest fences; caller/domain code owns source selection, authority-publication schemas and semantic projection rather than a Harness-specific observation ontology;
- durable `inspect` is the single exact Journal/CAS read view; CLI `explain` returns that same view plus explicit proof boundaries instead of maintaining a second workbench read model;
- one exact caller-authored `HarnessRunContract` as the execution-authority waist; higher-level allocation/orchestration and experimental loop-morphology selection do not get parallel Harness control planes;
- caller-defined structured completion shapes, with optional Contract-bound local structural conformance verification while semantic/evidence admission remains outside Harness;
- explicit non-support for a generic opaque Provider-continuation primitive in the contracted current core; Provider-local continuation remains integration-local unless new direct pressure earns a bounded surface;
- conservative UNKNOWN handling: ambiguous Provider or Tool delivery is reconciled from durable evidence rather than blindly repeated.

Detailed API and compatibility contracts are linked below instead of reproduced here.

## What it does not do

Harness does not:

- own Host Tasks, Assignments, commitments, `TaskOutcome`, or domain completion;
- import or require `ordivon-host`;
- own Runtime Workspace/Job/Attempt truth;
- infer external effect success from local or transport success;
- choose which evidence is semantically relevant to the Agent;
- own a global capability registry, semantic capability ranker, task-conditioned discovery service, or owner-currentness service; current affordances arrive from their actual caller/owner and never become authority merely by being retrieved;
- provide a generic Memory/RAG store, semantic ranking, automatic knowledge extraction, hidden cross-Run injection, or Harness-owned procedure evaluation/promotion service;
- own a Mandate/Profile/Strategy/Consumption layer, aggregate prior attempts into a generic selection context, choose/schedule a successor Run, or persist a second workflow/resource-allocation engine;
- turn Provider JSON Schema, cache locality, or Tool pruning into semantic policy;
- treat a model-correct Run conclusion as automatically authoritative outside the bounded Run.

If a new shared mechanism cannot survive deletion against Agent-owned choice, caller/domain ownership, or mature Provider/Runtime mechanics, it should remain deleted or local.

## Requirements

- Python 3.15.1 (exact owner environment, pinned by pyproject.toml and mise.toml);
- the owner-local `anc_canonical` compatibility shim for already-issued Harness identities (see [`docs/CANONICAL_COMPATIBILITY.md`](docs/CANONICAL_COMPATIBILITY.md));
- `uv` for repository workflows;
- the `harness.execution.runtime-search.v1` physical profile requires `/bin/bash`, `/usr/bin/awk`, and `/usr/bin/rg` on the Runtime execution target; these are target executables, not Python dependencies or authority grants;
- Provider credentials only for the Provider profile actually used.

Repository checks use isolated Ruff rather than assuming it is installed inside the project environment:

```bash
uvx ruff==0.17.2 check src tests scripts
python scripts/check_dependencies.py
python scripts/check_docs.py
```

## Quick start

Set up and verify the checkout:

```bash
scripts/owner-environment bootstrap
scripts/owner-environment doctor
scripts/owner-environment test
rm -rf dist
uv build --wheel --out-dir dist
.venv/bin/python scripts/check_wheel.py "$(find dist -maxdepth 1 -type f -name '*.whl' -print -quit)"
```

The owner environment binds the exact development lint dependency separately from Harness runtime semantics; it does not reintroduce Host as a Harness dependency. `scripts/owner-environment cold-start` proves the default suite from an empty temporary venv.

The **Harness owner-toolchain consumer LEGO** (historical local-Main
`f66021ba318e`, GIT-01) uses the existing `services/harness/mise.toml`
as its sole uv version authority. `owner-environment bootstrap` resolves uv
through `mise which uv`, rejects a mismatched `UV_BIN` override before any
dependency install, and executes under the selected mise environment.
`local-acceptance run` reuses that selected uv rather than ambient PATH.
The native negative CDC is
`tests/test_owner_environment_doctor_contract.py::test_bootstrap_selects_owner_pinned_uv_not_ambient_path`;
the positive consumer is `mise run verify`. This selects the useful
historical behavior **without cherry-picking the old script** or creating
another toolchain registry.

Initialize the caller-provisioned PostgreSQL Harness schema (with HARNESS_PG_DSN set):

```bash
ordivon-harness store-init
```

A caller then supplies an exact Run Contract:

```bash
ordivon-harness \
  run RUN_CONTRACT.json --message 'Start the bounded Run'

ordivon-harness status HARNESS_RUN_ID
ordivon-harness inspect HARNESS_RUN_ID
ordivon-harness explain HARNESS_RUN_ID
```

`explain` is a durable read model: it can prove Contract/Journal/CAS facts but deliberately does not invent whether an application-owned Adapter or Runtime client is currently live. Executable CLI commands are defined by the parser/`--help`; exact Run action authority remains on the Contract and request-bound Agent turn rather than a separate package capability projection.

The CLI does not invent the Objective, Context, Tool grant, Provider, budget, or completion authority. See [`docs/QUICKSTART.md`](docs/QUICKSTART.md) for Contract construction, Python examples, cognition profiles, Tool-bearing Runtime clients, and structured completion.

## Public API

Use `ordivon_harness.api` for normal applications. The recommended execution handle is `HarnessAgentRun`: the caller supplies the exact Contract, Contract-bound Adapter factory, and any Runtime execution authority; Harness mechanically reconstructs the durable composition on resume. The former aggregate `ordivon_harness.capability_catalog` and generic task-conditioned capability-discovery layer are retired; exact request-bound action truth remains on `AgentTurnRequest` and process-local composition is exposed by `HarnessAgentRun.explain()`, while caller/domain current standing remains outside Harness and only exact already-admitted Tool subsets enter the existing turn projection; cross-Run knowledge/procedure selection remains external and enters Harness directly as exact cognition seed sources; bounded programmatic Tool composition/recovery lives in `ordivon_harness.tool_program` and `ordivon_harness.tool_program_recovery`; observation-only source retrieval uses the existing Runtime/search-read mechanics without a specialized Harness observation wrapper. These advanced mechanics are not promoted into the supported `ordivon_harness.api` facade. These projections/admission helpers do not grant authority or own external knowledge repositories/effects.

ToolProgram's **pure wire contract** (step, program, action and bounded observation
references) is in `ordivon_harness.tool_program_contract`. The existing
`ordivon_harness.tool_program` import remains available to consumers
and owns execution against the already-admitted ToolBridge; recovery stays in
`ordivon_harness.tool_program_recovery`. The AgentTurnResult model
depends on the contract directly, not the executor or Runtime. This is an
internal seam, not a new Tool grant or a new owner.

ToolProgram's public frozen data classes contain mutable nested JSON values.
Both the direct executor and the native action/recovery entrypoints therefore
deep-copy and revalidate the complete versioned contract **before any Tool
effect or restart projection**. A Tool callback modifying caller-held input
cannot redirect later steps or change the active program digest. This is a
per-execution snapshot boundary, not a claim that external references or
arbitrary concurrent mutation during input capture are deeply immutable.
Record the exact admitted action/digest before dispatch when durability is
required; never equate a model proposal with actual external effect authority.

The result boundary is separate from the input boundary: ToolProgram result
and ToolObservation preserve canonical construction-time bytes for evidence
and model serialization. Public output dictionaries remain convenience views;
mutating them does not rewrite a sealed result digest or the model projection.
This is not a guarantee of deep immutability, a durable receipt, or external
occurrence truth.

The current execution path is deliberately one waist:

```text
caller/domain/workflow/resource allocator
→ exact HarnessRunContract
→ HarnessAgentRun
```

Cross-Run budgeting, profile discovery, resource reallocation, successor selection, and retry policy remain with their actual caller/domain/workflow or mature external orchestrator. Harness does not maintain a second Mandate/Profile/Strategy/Consumption/CompiledAttempt authority above the Run Contract.

Use `ordivon_harness.api` as the supported application facade. The package root now exposes only `package_version`; it is not a second application facade. Advanced integrations import the explicit owner modules for Store, Continuity, Provider, Runtime, or recovery primitives; the duplicate `ordivon_harness.core` aggregation facade and historical `Standalone*` aliases are retired. Historical names remain documented in the changelog rather than kept as live compatibility surfaces.

Exact supported exports and upgrade expectations are owned by [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md), not by this summary.

## Operator interface

Operators normally need three questions:

```bash
ordivon-harness status HARNESS_RUN_ID
ordivon-harness inspect HARNESS_RUN_ID
ordivon-harness doctor
```

`inspect` remains the exact durable evidence read surface; machine/process observability belongs to the external observability substrate rather than a second Harness-owned telemetry projection.

Recovery is evidence-driven and occurs through the normal Run reopen/resume path plus the concrete Provider/Runtime owner reconciliation required by the effect boundary. Harness no longer writes a second generic Recovery Assessment merely to restate those facts. A dispatched operation with uncertain physical outcome is not automatically safe to repeat. `doctor` is the authority-wide history replay; normal Run reopen validates the relevant Run before new execution.

See [`docs/OPERATIONS.md`](docs/OPERATIONS.md) for PostgreSQL-native backup/recovery ownership, cancellation, concurrent worker fencing, Provider/Tool UNKNOWN, and escalation.

## Documentation map

Choose the document for the job you have:

| Need | Read |
| --- | --- |
| understand why Harness exists and where it stops | this README |
| perform a first Run | [`docs/QUICKSTART.md`](docs/QUICKSTART.md) |
| understand semantic ownership and internal state domains | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| inspect current maturity and known limits | [`docs/STATUS.md`](docs/STATUS.md) |
| look up supported API/dependency compatibility | [`docs/COMPATIBILITY.md`](docs/COMPATIBILITY.md) |
| decide what a receipt or experiment actually proves | [`docs/VERIFICATION.md`](docs/VERIFICATION.md) |
| operate, recover, back up, cancel or diagnose | [`docs/OPERATIONS.md`](docs/OPERATIONS.md) |
| understand retention and private-content authority | [`docs/DATA_AND_PRIVACY.md`](docs/DATA_AND_PRIVACY.md) |
| understand release/deprecation rules | [`docs/RELEASES.md`](docs/RELEASES.md) |
| inspect which document owns which fact | [`docs/authority.md`](docs/authority.md) |
| inspect research derivation and historical closeouts | linked research/closeout documents and `evidence/index.json` |

Research phases remain valuable evidence, but a reader does not need to learn their numbering before understanding the current product.

## Security and data

The Run Contract privacy policy is execution authority. Default `metadata-only` continuity can preserve identities, digests, causal/effect receipts and budgets without retaining exact model or Tool content. Exact model/Tool recovery across process loss requires the corresponding private-content authority; Harness does not recover forbidden content from a hidden second store.

Tool and Provider effect fencing remains independent of content retention. A digest-only durable Provider Call can still block duplicate physical dispatch after response loss.

See [`docs/DATA_AND_PRIVACY.md`](docs/DATA_AND_PRIVACY.md) and [`SECURITY.md`](SECURITY.md).

## License

Apache License 2.0. See [`LICENSE`](LICENSE).

## Agent tool selection and local execution

Start with the real Agent run, tool call or provider continuity requirement.
Current interfaces and consumers are documented by
[domain tool bridge](docs/DOMAIN-TOOL-BRIDGE-P0.md) and
[browser routing](docs/BROWSER_CAPABILITY_ROUTER_R1.md); executable Tool
definitions belong to the actual connected provider, not this README.
The root-relative path `catalogs/capabilities/README.md` describes advisory
routing; `platform/workstation/inventory/README.md` documents command
resolution inside the chosen Runtime target and execution identity.
A Skill is procedure, MCP/CLI is callable transport, Runtime is physical
execution, and the consuming domain decides semantic success.
