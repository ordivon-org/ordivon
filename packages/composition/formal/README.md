# LEGO 2.1 — four-owner transition-system seam

**Status:** bounded formal model and falsification evidence, not a deployed owner implementation, a universal LEGO registry, or a new mathematical engine.

## Mature mathematical core

OL uses task-relative mathematical structures and native owner contracts, not a universal declaration shape. Keep checker/version/provenance, implementation refinement, effects and real consumer evidence distinct when the claim depends on them.

For this owner boundary, reuse the standard typed transition-system model `(S, Init, Next)`, invariant checking by TLC, and **assume–guarantee** contracts on its seams. The existing `packages/composition` Cognitive Circuit, JSON Schema and Verification Obligation remain responsible for typed ports, caller-authored gate requirements, exact digests and bound verifier identities. This model is not their replacement.

- **Host:** maintains Work continuity; it may record verified acceptance, but does not create the domain verdict.
- **Harness:** proposes a bounded Agent action, not physical dispatch authority.
- **Network:** observes route readiness, not effect permission.

- **Runtime:** owns physical admission, dispatch, ambiguity and terminal standing.
- **Consumer/domain:** supplies an independent outcome witness; `ConsumerObserve` is an abstract oracle in this model.

**Contract composition is conditional**, not a requirement to invoke every owner.
A direct deterministic Runtime Tool may have no Harness Run, and a local contained
job may have no Network route consumer. `RequiresHarness` and `RequiresNetwork`
are *abstract model parameters*, not production flags or policy. An Owner seam
must discharge only assumptions actually demanded by that task. The four TLC
configs cover direct-local, direct-egress, Harness-local, and Harness-egress.
All still require Runtime-owned dispatch and separate Consumer evidence for
Host semantic acceptance. A passing mode says nothing about an authority
grant at live admission.

In `Lego21OwnerBoundary.tla`, TLC checks at-most-once physical dispatch, that neither a ready route nor Harness proposal alone grants physical execution, that ambiguity never implies success, and that Host acceptance requires a consumer witness. `dispatchCount ∈ 0..2` deliberately permits the invalid value 2 in `TypeOK`, so at-most-once is an independently falsifiable invariant.

## Reuse the existing native checker

The Composition Owner native verify now requires the Formal task and checks all four Harness/Network optionality configurations using the existing Runtime public SHA-verified upstream TLA+ toolchain. The exact tool-only cross-Owner dependency is admitted in the canonical dependency contracts. No Runtime Job/Attempt internals or execution authority are imported. A model, tool integrity, or configuration failure now blocks Owner acceptance.

The Runtime owner pins both TLA+ tools digests in `services/runtime/formal/toolchain.lock.json`. Use the digest-verified tool; **no extra formal checker or package is introduced**.

```bash
# Optional: set ORDIVON_TLA_TOOLS_JAR to an absolute external JAR first.
# `ensure` verifies either that override or Runtime's pinned local cache.
export ORDIVON_TLA_TOOLS_JAR="$(services/runtime/scripts/tla-formal ensure)"
(
  cd packages/composition/formal
  java -cp "$ORDIVON_TLA_TOOLS_JAR" tla2sany.SANY Lego21OwnerBoundary.tla
  for cfg in Lego21OwnerBoundary.cfg Lego21OwnerBoundary.direct-local.cfg Lego21OwnerBoundary.direct-egress.cfg Lego21OwnerBoundary.harness-local.cfg; do
    java -cp "$ORDIVON_TLA_TOOLS_JAR" tlc2.TLC -workers 1 -config "$cfg" Lego21OwnerBoundary.tla
  done
)
```

**2026-10-25 original model:** pinned TLC 2.19, 12 generated states,
10 distinct states, complete graph depth 8, zero invariant violations.

**Conditional-assumption model:** the same pinned TLC checked all four
independent Boolean configurations with zero invariant violations:

| Required input pair | Model configuration | Distinct states |
| --- | --- | ---: |
| Harness + Network | `Lego21OwnerBoundary.cfg` | 10 |
| Neither (direct-local) | `Lego21OwnerBoundary.direct-local.cfg` | 28 |
| Network only (direct-egress) | `Lego21OwnerBoundary.direct-egress.cfg` | 16 |
| Harness only (Harness-local) | `Lego21OwnerBoundary.harness-local.cfg` | 16 |

A transient negative oracle disabled both proposal and Network observation.
The direct-local model still reached dispatch (a TLC counterexample to the
intentionally false `NoDispatchEver` claim); the other three could not
dispatch without their required input. This rejects an **unconditional**
all-owner prerequisite without weakening the required ones. Independent temporary mutations (remove the Host consumer-evidence guard; remove the Runtime Network-readiness guard) each triggered the intended TLC invariant violation. These mutations were not committed.

**R2.1 type refinement — consumer witness scope.** The previous
`consumerEvidence: BOOLEAN` could not express the concrete error class
"a terminal result carries evidence belonging to another Work/consumer".
The existing model now uses the *same single variable* with the finite
standing `{"none", "matching", "foreign"}`. The abstract
`ConsumerObserve` can report either matching or foreign evidence after
terminal observation; only matching evidence can authorize the existing
`HostAccept` transition. A foreign observation remains visible as
non-admissible evidence rather than being silently treated as `TRUE`.

A deliberate RED mutation broadened `HostAccept` to any non-none
evidence. The already configured `NoHostAcceptanceFromRuntimeAlone`
invariant then produced a real TLC counterexample: terminal Runtime,
`consumerEvidence="foreign"`, `host="accepted"`. Restoring the exact
matching guard and retaining the concurrently selected admission-time
Network degradation model produced four GREEN TLC finite-state exhaustions
under the upstream digest-verified tool: **18, 32, 32 and 18** distinct
states for Harness+Network, direct-local, direct-egress and Harness-local.
The committed native non-vacuity probe for post-admission Network
degradation remains PASS. This is a typed abstract source/consumer
contract and
does **not** establish that a deployed Host checks provenance; the
actual Owner verifier remains responsible for binding evidence to
the correct Work and SourceCut. This replacement needs no new proof
engine, global registry or test framework.

**Non-vacuity admission:** the existing Composition native Formal task now
requires the *opposite* reachability witness as a standalone negative TLC
configuration. The intentionally false
`ForeignEvidenceIsUnreachable` invariant must produce a real TLC
counterexample with `consumerEvidence="foreign"`; an exit status by
itself never qualifies. If future simplification accidentally makes
foreign evidence unrepresentable, owner verification fails instead of
silently reporting an easy safety PASS. This reuses the same digest-verified
TLC and the existing expected-counterexample gate structure used for
post-admission Network degradation.

**Claims explicitly excluded:** implementation refinement for Rust/Host/Harness/Network, current network availability, authorization, identity, consumer evidence authenticity, domain success, retries, liveness, unbounded safety and deadlock freedom. `CHECK_DEADLOCK FALSE` is intentional for terminal stuttering; no fairness property is included. Real acceptance needs existing natural-owner native tests mapping abstract transitions to their physical and semantic effects. Do not promote model PASS into reality PASS.

Foundations: Leslie Lamport's TLA+/TLC, established assume–guarantee contracts (e.g., Pacti), and existing JSON Schema Draft 2020-12 port contracts.

**R2.1 follow-up (2026-10-25):** distinguish *actual consumer obligations* from indiscriminate all-owner participation. Original network-and-Harness-required model is preserved as one of four profiles. Other configurations remove only the optional prerequisite, not any owned effect or consumer-evidence invariant. A TLC invariant counterexample against an intentionally false `dispatchCount=0` assertion for direct-local is the reachability witness that modeling optional modes is not vacuous.

## Admission-time evidence and mutable readiness (2026-10-25)

In the four-owner bounded model, Network may change from ready to unknown
after Runtime admission. An admission witness is latched only by RuntimeAdmit,
and the existing dispatch invariant checks that historical witness rather
than claiming a mutable route always stays ready.

The four TLC configurations explored 16, 28, 28 and 16 distinct states,
respectively, with no invariant violations. Negative controls showed
that freezing the old live-readiness invariant gives a counterexample,
and removing Network's admission guard produces an unwitnessed dispatch.

This is bounded model evidence, not live Runtime/Network refinement.
The native `formal:verify` task also checks the model is **non-vacuous**:
a dedicated expected-counterexample config must make TLC find an admitted
Network degradation. A missing transition or incorrectly restricted model
therefore fails owner verification instead of silently yielding four PASSes.


## Admission SourceCut refinement (2026-10-25)

The older `consumerEvidence = "matching"` classified only Work/consumer identity.
It could not represent a terminal result for the correct Work whose evidence
belongs to a **different admission-frozen source revision**. The bounded Owner
model now also tracks `sourceEvidenceBinding` with `none`,
`admission-bound`, and `different-source`. `ConsumerObserve` admits both
source cases independently of Work identity; `HostAccept` requires *both*
a matching consumer and an admission-bound source. The separate
`NoHostAcceptanceWithWrongSource` invariant checks this safety obligation.

Four native digest-verified TLC configurations explored **22, 40, 40, 22**
distinct states without violations (Harness+Network, direct-local,
direct-egress, Harness-local respectively). The existing Owner formal gate
requires a negative oracle where the correct Work and wrong SourceCut must be
reachable; this prevents silently deleting the adversarial abstract state.
A separate temporary RED guard mutation is needed to validate that the new
invariant can actually catch an erroneous Host acceptance.

**Truth boundary:** Source binding is a *symbolic classification* supplied by
an abstract consumer oracle. This model does not hash-check the actual Job
plan, Git revision, Workspace digest, Host Work, or independent consumer
receipt. Concrete owner refinement and trustworthy witness production remain
UNKNOWN until separately qualified by those native owners. A moving Git
`main` is not the admission-frozen source identity.

## R2.1 COMP-TERM-01: committed terminal evidence is independent of observed terminal (2026-10-25)

**Typed problem LEGO:** COMP-TERM-01 = {class: STATE / EVIDENCE_QUALIFICATION / CROSS_OWNER, naturalOwner: Composition Formal, consumers: Host Work acceptance and Runtime terminal-result source, standing: FINITE_MODEL_VERIFIED; IMPLEMENTATION_REFINEMENT_UNKNOWN}. Registered here in the existing owner-owned Formal README and native tests; no new global issue registry, scheduler, verifier or proof language.

**Counterexample-guided question.** The former four-Owner composition model represented a terminal Runtime and matching domain evidence, but did not separately represent the durability of the terminal result. A matching Consumer observation does not automatically establish a committed Runtime receipt. Runtime's existing RuntimeDispatchR1 model has a distinct TerminalEvidenceIsCommitted obligation: reuse its assumed meaning at the Composition boundary without copying Runtime private Registry code.

**Refinement.** Add a finite variable terminalReceipt in {none, pending, committed}. RuntimeObserveTerminal marks pending; RuntimeCommitTerminal independently marks committed. HostAccept needs consumerEvidence=matching AND terminalReceipt=committed. Admission/dispatch Network and Harness optionality are unchanged. Safety invariant NoHostAcceptanceWithoutCommittedTerminalReceipt requires host=accepted => terminalReceipt=committed.

**Concrete bounded evidence (native SHA-256-verified TLA+ Tools v1.7.4, TLC 2.19):** Harness+Network 24 distinct / 52 generated states; direct-local 44 / 124; direct-egress 44 / 118; Harness-local 24 / 54. No admitted safety invariant violation. A deliberately false PendingMatchedTerminalReceiptIsUnreachable condition produced an actual TLC trace RuntimeAdmit -> RuntimeDispatch -> RuntimeObserveTerminal -> ConsumerObserve, with terminalReceipt=pending, consumerEvidence=matching, host=open. In a temporary RED copy, removing only HostAccept's committed-receipt guard yielded a named NoHostAcceptanceWithoutCommittedTerminalReceipt violation with host=accepted, terminalReceipt=pending. The temporary mutation was not committed. The existing native formal:verify task now requires the named reachable counterexample as a non-vacuity gate.

**Proof boundary.** This is a finite abstract state-machine result, NOT a machine proof that live Host/Runtime always preserve the invariant. Model RuntimeCommitTerminal is an abstract owner guarantee, not proof of physical database commit. Concrete follow-up requires exact Work, Attempt, SourceCut, Runtime committed result, and independent domain-acceptance witnesses from their native owners. Semantic task success, fairness/liveness, bounded completion, real network authority, exact-once external effects and Rust-to-TLA refinement remain UNKNOWN. No automatic promotion from a model PASS to production PASS. No generic Minimum Sufficient Representation assumption.

Mathematical LEGO reused: Lamport TLA+ transition systems and TLC; assume-guarantee contract composition; counterexample-guided abstraction refinement (Clarke et al., CAV 2000, DOI 10.1007/10722167_15). No new math engine.

### Combined SourceCut + terminal-receipt owner proof, latest main merge

This is the **combined** independent follow-up to the two separate historical snapshots above; do not add their state counts or claim an unlimited guarantee. Merging the protected PR #638 SourceCut model with COMP-TERM-01 kept both independent Host acceptance guards:

- consumerEvidence must match the Work;
- sourceEvidenceBinding must be the admission-frozen source;
- terminalReceipt must be committed.

TLC 2.19, using the existing SHA-256-verified v1.7.4 JAR, enumerated the joint four-Owner finite state graph under four obligation profiles: **32, 60, 60, 32 distinct states** (72, 172, 166, 74 generated respectively). All configured safety invariants passed. The native Composition `mise run verify` still runs Python tests, Ruff, its unchanged existing owner tests, and the owner Formal task. Four named intentionally false reachability probes were verified by TLC: Network readiness loss after admission, foreign Work evidence, wrong admission SourceCut, and matching Work+SourceCut with an uncommitted terminal receipt. The last reaches `consumerEvidence=matching, sourceEvidenceBinding=admission-bound, terminalReceipt=pending` without Host acceptance.

In temporary non-committed model copies, **two independent RED mutations** removed (a) only the committed-receipt guard or (b) only the SourceCut guard. The same TLC independently found their expected named safety violations: Host accepted while receipt was pending, or Host accepted with a different SourceCut. Those tests demonstrate falsifiability of the two guards, not a concrete bug in live Host.

Important proof gap remains: Runtime's already modeled committed-result semantics, concrete Host Work decision rules, Harness provenance, Network carrier readiness, and actual Consumer authenticity must be joined by separate exact-source and owner-native witnesses before claiming any *deployed* refinement. No new stateful services or model-checking frameworks were introduced.

**Host semantic standing fence:** The real Host Social Work Fabric permits a human/Agent to mark a Work snapshot complete via its own versioned-CAS continuity record. Such `WorkState.COMPLETED` is **not** this model's `host="accepted"` domain-evidence predicate, and may legitimately occur without any Runtime Job at all. The committed terminal receipt guard applies **only** when an admitted Composition consumer claims verified acceptance of an outcome from a Runtime-backed operation. Do not impose a universal Runtime dependency on all Host Work completion or mistake the social journal's committed snapshot for a provider/domain result.

## R2.1 CEGAR source qualification — foreign Runtime terminal receipts (2026-10-25)

**Consumer and actual origin.** The existing Runtime model asserts `TerminalEvidenceIsCommitted`, and its always-on Rust test `terminal_evidence_requires_result_finish_matching_resolution_and_no_current_attempt` constrains terminal evidence to the correct Attempt and durable result. Composition previously distinguished a pending vs committed terminal *status*, but could not even express the distinct scenario "another Attempt's otherwise well-formed receipt is presented to this Work". The Host-facing consumer also needs a Work-matching result and the admission SourceCut. The missing expressivity, not an observed production bypass, is the problem LEGO `FORMAL-EVIDENCE-IDENTITY`.

**Representation-first refinement.** Preserve all existing Owner and proof engines. Extend the existing `terminalReceipt` state from `{none,pending,committed}` to `{none,pending,committed,foreign}`. `RuntimeObserveForeignReceipt` is a deliberately adversarial observation in the abstract environment, not an authorized Runtime `RuntimeCommitTerminal` action. `HostAccept` still requires `runtime=terminal`, `consumerEvidence=matching`, `sourceEvidenceBinding=admission-bound`, and `terminalReceipt=committed`. None of those independently scoped facts is inferred from a different Owner's successful test.

**Non-vacuity and independent falsification.** In the existing direct-local TLC mode, the false invariant `ForeignTerminalReceiptIsUnreachable` must fail with a concrete trace containing **foreign terminal receipt, matching Work consumer evidence, and correct admission SourceCut**. In an isolated copy of the same model, deliberately weaken only the Host guard to accept `{committed,foreign}`. TLC must then produce a named `NoHostAcceptanceWithoutCommittedTerminalReceipt` counterexample containing `terminalReceipt=foreign`. An unrelated error, parse failure, or an empty reachable state space fails this test. The negative control is generated inside the existing native `mise run formal:verify`; no second registry, runner, engine or service was added.

The pinned upstream TLC v2.19 checked the same four bounded optionality profiles with no accepted invariant violations: 42 distinct reachable states when Harness+Network are required, 80 for direct-local, 80 for direct-egress, and 42 for Harness-local. The exact scope is the admitted finite state graph under the current `Init/Next` and Boolean prerequisite constants. This is *not* a mechanically checked Rust-to-TLA refinement, actual Runtime result persistence, a domain-acceptance claim, adversarial provider authentication or unbounded correctness proof. External correctness still depends on concrete Runtime admission/Attempt identity and Host Work evidence consumers.

This is **CEGAR-inspired counterexample-driven model refinement**, not a claim that an automatic abstraction-refinement loop was run. The user-facing property is conditional: for the modeled transitions, an unrelated Attempt receipt cannot authorize Host acceptance. Avoid promoting the model PASS to real host deployment PASS without a separate source-to-runtime bridge.

Upstream mathematical substrate: TLA+/TLC (state-transition invariant checking); Clarke et al. (2000), *Counterexample-Guided Abstraction Refinement*, DOI 10.1007/10722167_15; assume–guarantee composition as supported by Pacti. These are reused concepts, not proof of production integration.

## R3 Trust-domain refinement — external Attempt receipt does not mutate durable Runtime result (2026-10-25)

**Problem LEGO:** \`COMP-TERM-FOREIGN-02 / TRUST_BOUNDARY / ABSTRACTION_MISMATCH\`. Previous R2.1 added \`foreign\` to the same \`terminalReceipt\` variable as \`pending\` and \`committed\`. That conflated an **untrusted presented receipt** with an **authoritative Runtime commit**. In the abstract model, observing a foreign receipt could permanently disable \`RuntimeCommitTerminal\`, despite the genuine committed result and qualified receipt being independently obtainable. This is an abstraction error; it is not evidence that the real Host has such a bug.

**Formal representation:**
- \`terminalReceipt ∈ {none,pending,committed}\`: the Runtime-owned durable result standing.
- \`receiptAttemptBinding ∈ {none,foreign,attempt-bound}\`: the currently presented/qualified receipt for the admitted Attempt.
- \`RuntimeObserveForeignReceipt\` changes the untrusted *presentation* while a Work is open; it cannot rewrite \`terminalReceipt\`. An accepted Work's bound evidence is frozen in this small model.
- \`RuntimeBindCommittedReceipt\` is a separately qualified abstract owner transition requiring a committed Runtime result and an exact Attempt/SourceCut evidence bridge. It replaces an untrusted presentation with an accepted binding; the actual concrete owner implementation of this source-to-model bridge remains UNKNOWN.
- \`HostAccept\` requires \`terminalReceipt=committed ∧ receiptAttemptBinding=attempt-bound ∧ consumerEvidence=matching ∧ sourceEvidenceBinding=admission-bound\`. No condition can be inferred from an unrelated verified tool's PASS.

**CEGAR counterexample and refinement:** An intermediate variant of the model failed \`NoHostAcceptanceWithoutAttemptBoundReceipt\`: TLC produced a trace where Host accepted a correctly qualified result, then an attacker overwrote the mutable presentation afterward. The local model now scopes \`RuntimeObserveForeignReceipt\` to \`host=open\`, preserving the accepted evidence record. This is a model-level snapshot discipline, not proof of a real database CAS invariant.

**Independent native falsification:** Four TLC profiles (Harness+Network, direct-local, direct-egress, Harness-local) enumerate **62 / 120 / 120 / 62 distinct states**, all declared safety invariants PASS under the admitted finite model. Non-vacuity traces reach \`terminalReceipt=committed, receiptAttemptBinding=foreign, consumerEvidence=matching, sourceEvidenceBinding=admission-bound, host=open\`. A temporary model mutation permitting Host acceptance with \`receiptAttemptBinding=foreign\` produces the exact named \`NoHostAcceptanceWithoutAttemptBoundReceipt\` violation. A separate temporary mutation disabling re-binding from \`foreign\` produces the exact named \`NoForeignReceiptBlocksLocalRecovery\` violation. Both RED controls are executed by the existing \`mise run formal:verify\` task and removed afterward; there is no second verifier.

**Proof fence:** \`NoForeignReceiptBlocksLocalRecovery\` checks \`ENABLED RuntimeBindCommittedReceipt\` for the specified source state. It proves a locally possible abstract step, **not** eventual execution, fairness, convergence, provider authentication, side-effect idempotency, or the correctness of Runtime's real evidence. A real Host consumer still needs exact Runtime Attempt identity, admission SourceCut, durable result witness, immutable external evidence qualification and consumer outcome. Maintain UNKNOWN across that implementation bridge until its native CDC test is observed.


## R2 conditional cross-owner progress and evidence recovery

The old finite model's `ConsumerObserve` could run only when both evidence
fields were "none". A first foreign Work or different admission SourceCut
permanently disabled a legitimate acceptance path, even after a terminal
commit and fair receipt recovery. Pinned TLC on the old direct-local model
with the additional temporal property returned a real lasso (120 distinct
states, exhausted queue, exit 13). This is a defect in the abstraction and
its test obligations, not demonstrated production Host behavior.

The same model now represents `qualifiedEvidenceAvailable` as a monotone
environment premise and `ConsumerBindQualifiedEvidence` as independent
reacquisition of exact Work and admission SourceCut evidence. Availability
is not fair: a provider may never produce a valid witness. HostAccept's
existing safety guards and at-most-one dispatch remain unchanged.

The four primary configurations check
`CommittedWithAvailableEvidenceEventuallyAccepted` under weak fairness of
receipt and consumer binding and strong fairness of HostAccept. There is no
fairness assumption on admission, dispatch, provider availability or commit.
The strong fairness premise is necessary in the retained adversarial
presentation abstraction: a foreign receipt can repeatedly interrupt an
otherwise available acceptance action. The weak-only probe must fail with
an actual temporal lasso, not a parse failure or arbitrary nonzero exit.
An experimental narrower environment forbidding invalidation of an already
bound receipt passes under weak fairness; it was not adopted because it
removes repeated foreign-presentation transitions. A real implementation
must qualify either scheduling fairness or stable authentic evidence, not
assume the model premise is deployed.

The four primary state counts are 114 / 224 / 224 / 114; an independent
finite enumeration found 108 old committed-open states without any path to
acceptance and zero such failures among 180 new qualified committed-open
states. Existential reachability is not the temporal proof. The native
gate also requires two new reachability witnesses, a missing consumer
recovery guard mutant and a weak fairness mutant. No extra framework,
effect permission, provider truth, security change or whole-system
liveness claim is introduced. The actual Host consumer and scheduling
refinement remain independent obligations.


## R3 monotone evidence, epoch invalidation and weak-fair recovery

The R2 presentation field conflated authoritative qualification with the
latest externally presented Attempt receipt. The current model keeps
`receiptAttemptBinding` as presentation only, `verifiedEpoch` as the
highest independently verified qualification generation, and
`acceptedEpochs` as append-only historical acceptance. A matching-looking
presentation alone is not authority; both foreign and matching presentations
remain enabled after acceptance without changing any authority state.

The bounded authority action can advance epoch 1 to 2 after terminal
commit, reopening current qualification and clearing current consumer
evidence/availability without undoing a physical result or deleting
historical acceptance. Old verified epoch cannot authorize current
acceptance. New qualification requires a fresh authoritative receipt read;
the model assumes this read is possible for the original committed receipt.
Qualified consumer evidence availability remains an external premise,
not a fair or inevitable action. This models one qualification invalidation,
not arbitrary security revocation or actual authorization policy.

The primary configurations now use weak fairness only. For each epoch e,
committed with qualified evidence available leads to historical acceptance
of e OR explicit supersession by a higher epoch. This is not unconditional
success: supersession discharges the old obligation without declaring it
accepted. Monotonic qualification history and acceptance history are
separate temporal safety properties. The legacy presentation-overwrite
negative control retains a real weak-fairness lasso. Stale epoch acceptance
mutation must violate the exact current-qualification invariant. Four new
reachability probes preserve foreign presentation after acceptance,
historical acceptance after invalidation, requalification and untrusted
matching presentation without authority.

Pinned TLC enumerated 526/1048/1048/526 distinct states. Independent graph
enumeration matches these counts and checks 16089 labelled nonstuttering
edges, including 4128 presentation edges with unchanged authority and
acceptance enabledness. All 1260 qualified committed-open states have a
same-epoch path to acceptance. The temporal proof is conditional on weak
fairness of the exact receipt, consumer and acceptance actions. This is
not actual scheduler fairness, provider availability, a PG transaction
proof, a deployed consumer bridge or a full-system liveness claim.
