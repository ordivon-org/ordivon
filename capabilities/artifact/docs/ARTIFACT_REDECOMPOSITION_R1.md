# Artifact Redecomposition R1 — From Delivery Pipeline to Standing Kernel

## Standing

IMPLEMENTED_VERIFIED_INTEGRATED

This document began as an evidence-grounded redecomposition at historical source revision 10d0f076c32621f50f7c60ef6f847e19ea2cc9ec. It now also records the executed R2 repairs and their current integration-candidate standing; `planning/lego-plan-r2.json` is the current machine-readable projection.

The document itself is not an execution, release, Runtime, or domain-acceptance authority. Implementation and integration standing come from the natural owners' source, tests, and recorded verification evidence.

The purpose is to stop optimizing historical file boundaries and ask a more fundamental question:

What is the smallest Artifact-specific semantic system that explains both current build/delivery behavior and the newer cross-family verification service without absorbing Runtime, transport, native tool, consumer-domain, or human-preference authority?

## 1. What changed after A1–A15

A1–A15 succeeded at directional decomposition.

Current package-level import analysis finds:

- no strongly connected component with more than one project Python module;
- artifact_core.contracts is the dominant low-level dependency with 29 package-module importers;
- DirectPythonOperationProvider is the largest composition fan-out node with 17 project-module dependencies;
- production Python imports of artifact_delivery are zero;
- scripts/artifact_delivery.py is now 750 lines and primarily compatibility/CLI surface rather than runtime backbone.

Therefore the next architectural risk is no longer the historical Delivery monolith.

The new risks are semantic duplication, orchestration concentration, and boundary drift.

## 2. Intent versus current reality

### 2.1 Repository intent

README.md states that Ordivon should retain thin contracts, format-specific orchestration, evidence binding, trust gates, and durable-workflow integration while mature native formats/tools remain replaceable.

docs/artifact-build-delivery-e2e-v1.md explicitly rejects ownership of generic transport, storage, scheduler, browser, Office, PDF, font, accessibility, provenance standards, and native format semantics.

docs/ARTIFACT_VERIFICATION_SERVICE_R1.md defines a second narrow service: verify exact existing bytes against one exact Artifact profile through one already-live capability binding.

### 2.2 Current reality

Historical R1 evidence exposed two Artifact verification backbones; since R2-S1F they retain distinct provider implementations but enter one canonical `ArtifactOperation` lifecycle and one `EvaluationProjection` semantic waist.

Backbone A — Build/Delivery:

request-v1 → DirectPython operation provider → build / verify / trust / package → optional Temporal durability.

Its production Office/Web lineage still uses production profile-v1 semantics plus verification-stage orchestration.

Backbone B — Verification Service:

profile-v2 canonical/shadow record + exact subject commitment + optional object contract + capability-bindings-v1.json → scripts/artifact_verify.py → one family-specific verifier.

Current capability-binding registry contains 19 verify bindings, all requiring LOCAL_LIVE_PROVEN.

The remaining distinction is provider/profile compatibility, not a second canonical evaluation abstraction.

## 3. New kernel hypothesis

The smallest common Artifact semantic kernel is not a build pipeline.

It is an Artifact Standing Kernel:

Bind exact subject bytes to one declared profile, resolve one admitted capability, preserve exact evidence observations, and derive only the bounded standing justified by those observations.

The kernel has five irreducible semantic responsibilities.

### K1 — Subject Commitment

Question: Which exact bytes are being discussed?

Authority examples:

- SHA-256;
- file size;
- exact file/path binding where local execution requires it;
- optional exact object-contract bytes.

Current evidence:

- artifact_core/contracts.py;
- artifact_operations/contract.py.

It must not own transport, storage, download, upload, or producer process identity.

### K2 — Profile Semantics

Question: What claims are allowed to be evaluated for these bytes?

Current evidence:

- artifact_core/profiles.py;
- artifact_core/profile_v1.py;
- profile-v2 canonical/shadow records.

A profile is a claim/evidence boundary, not a workflow script.

### K3 — Capability Binding

Question: Which admitted implementation may evaluate or produce the requested claim?

Current evidence:

- artifact_core/bindings.py;
- artifact_core/build_bindings.py;
- artifact-delivery/capability-bindings-v1.json;
- artifact-delivery/build-capability-bindings-v1.json.

Capability binding should identify an implementation and standing without making that implementation part of Core ontology.

### K4 — Evidence Observation

Question: What was actually observed, by which bounded method, over which exact bytes?

Current evidence:

- artifact_evidence/*;
- verifier outputs;
- VSA raw/evidence receipts;
- target-render and readback receipts.

Evidence must remain valid as an observation even before signature/trust overlay.

### K5 — Standing Decision

Question: Given the profile and admitted observations, what bounded claims can be made?

Historical standing evidence was split across:

- artifact_verification/stage.py;
- family-specific verifier result contracts;
- trust gate aggregation;
- package/release policy.

R2 now makes standing an explicit profile/policy-owned semantic object through `artifact_core.standing` and the common EvaluationProjection path.

## 4. Everything else becomes a replaceable shell around the kernel

### P1 — Build Provider

Produce candidate bytes from admitted source/material commitments.

A build PASS creates candidate bytes. It does not imply Artifact standing.

### P2 — Verifier Plugin

Produce bounded evidence observations about exact candidate/existing bytes.

Current family verifier surface already behaves like a plugin ecosystem:

- 19 capability bindings;
- 17 verifier modules;
- data-driven entrypoint module/callable selection;
- per-binding required standing;
- optional object-contract requirement.

The current scripts should be treated as plugin implementations, not future Core modules.

### P3 — Trust Overlay

Authenticate or authorize evidence statements and standing.

Historical baseline `artifact_trust/vsa.py` contained four separable responsibility clusters:

1. VSA statement semantics;
2. trust-policy semantics;
3. Cosign/Sigstore toolchain and signature effects;
4. multi-gate aggregation.

Trust should overlay evidence/standing. Verification should not require cryptographic trust to exist as an observation.

### P4 — Package/Release Assembler

Assemble already-identified artifact/evidence/trust material into a release/package representation.

Historical baseline `execute_oci_package_stage` was a 362-line orchestration function with about 30 branches. R2-S4 now places that packaging concern behind the `artifact_packages.oci` package plugin; OCI semantics remain outside the kernel.

### A1 — Operation Adapter

Map a generic requested operation to kernel/services and providers.

Historical post-D01 DirectPythonOperationProvider had 17 project-module dependencies. After R2-S3 it remains intentionally a composition root with five explicit operation handlers, zero operation-kind branch forest, and reduced project fan-out.

Its high fan-out is acceptable only if it remains wiring. Its 513-line class should not become a new semantic owner.

### A2 — Durable Runtime Adapter

Make an operation durable/replay-safe.

Temporal belongs here. Runtime process truth remains outside Artifact standing truth.

### A3 — CLI / Human Adapter

Expose stable command surfaces and diagnostics.

artifact_delivery.py, Toolchain Doctor, and Agent Surface belong here.

### X1 — Transport / Mailbox

Move exact bytes or grant bounded transport capabilities.

Historical R1 observation: the Artifact repository contained `scripts/artifact_r2_mailbox.py`, while the donor document already classified the R2 mailbox transport implementation as `DO_NOT_PROMOTE`.

2026-09-26 execution update: that live mailbox/provider implementation, its Artifact-owned operator config, route schema, and self-test were physically retired. Frozen donor/provenance evidence remains. Any future generic external transport must acquire a separate provider/distribution owner rather than re-enter Artifact Kernel.

This is not a kernel component.

### X2 — Toolchain Environment / Doctoring

Probe/install/check external execution substrates.

2026-10-18 resolution: split by natural owner rather than by filename. Artifact retains exact
toolchain locks/specifications and Artifact-specific diagnostic checks. Workstation owns the
node-local Python/OpenXML carrier generation, stable-current publication, and materialization
readback under `workstation.providers.artifact_toolchain`. Historical
`artifact_*_environment.py` paths remain only as thin compatibility CLIs.

Toolchain Doctor remains in Artifact as a diagnostic adapter because it evaluates Artifact-specific
tool/profile capability readiness; it does not install or publish carriers. Its Trust probe now
reads the public `trust_contract_fact()` instead of scanning implementation source text.

The node-local Zot registry doctor follows the same natural-owner split: Artifact retains the exact
Zot/OCI source specification, while Workstation owns materialization readback plus systemd, Podman,
loopback listener, and local OCI Distribution/referrer observation. The historical
`scripts/artifact_registry_doctor.py` path is a compatibility CLI only.

This is operational infrastructure and diagnostic evidence, not Artifact semantic authority.

## 5. The new canonical flow is not one pipeline

A key change is to stop forcing every artifact through one universal sequence.

The donor evidence explicitly records sequencing = NOT_ENCODED_DO_NOT_INFER.

Therefore R2 models a graph of optional transitions.

external/source bytes
→ optional Build Provider
→ SubjectCommitment
→ Profile + CapabilityBinding
→ Verifier Plugin
→ EvidenceObservation
→ StandingDecision
→ optional Trust Overlay
→ optional Package Assembler
→ optional Transport/Publication

No arrow above implies that a downstream step upgrades an upstream claim unless a profile/policy explicitly says so.

## 6. Major current divergences exposed by R1

### D1 — Two evaluation models

Historical R1 observation: Office/Web production verification was centered on `artifact_verification.stage.execute_verify_stage`, while standards-first families selected profile-v2/capability-binding verifier routing through a separate canonical entry surface.

2026-09-27 resolution: both now enter the canonical `ArtifactOperation → DirectPythonOperationProvider → VerifyOperationHandler` lifecycle. Production-v1 retains its existing verifier implementation and authority; registered-v2 resolves `CapabilityBinding → VerifierPlugin`. Both preserve their native results and project into one `EvaluationRequest → EvidenceObservation[] → ClaimResults → StandingDecision` semantic waist. The compatibility `scripts/artifact_verify.py` facade no longer constitutes a second canonical lifecycle.

Profile-v1 is not retired and profile-v2 is not promoted by this convergence.

### D2 — DirectPython provider is a composition root at risk of becoming a second monolith

Historical post-D01 census: `direct_python.py` was 575 source lines, the provider class was 480 lines with 17 methods and fan-out to 17 project modules.

2026-09-27 R2-S3 standing: integrated and merged-tree requalified. Operation-kind routing is registry-backed. `prepare`, `build`, `verify`, `verify-trust`, and `package` each have an explicit handler owner; `DirectPythonOperationProvider` remains the composition root but no longer contains an operation-kind branch forest. Candidate census is 335 source lines, 248 provider-class lines, 17 methods, fan-out 14, and zero operation-kind branches. Trust and OCI package internals are deliberately unchanged; D03 and D04 remain separate audits.

Target direction:

Keep one composition root, but make operation handlers individually replaceable and prevent provider methods from becoming domain authorities.

### D3 — Trust is internally multi-responsibility

Historical baseline: `artifact_trust/vsa.py` was 808 lines and mixed unsigned VSA semantics,
policy validation, Sigstore/Cosign effects, signed verification, and gate aggregation.

2026-10-18 standing: implemented, integrated and merged-tree requalified. Unsigned VSA semantics now live in
`artifact_evidence/vsa.py`; trust policy in `artifact_trust/policy.py`; Sigstore bundle-shape
semantics in `artifact_trust/sigstore.py`; Cosign/tool effects in `artifact_trust/cosign.py`;
and `artifact_trust/vsa.py` is a 225-line compatibility/orchestration module. Evidence no longer
depends on the Trust implementation. The public `artifact_trust.vsa` call surface remains
compatible.

Target direction is therefore satisfied for the current trust mode without inventing a generic
trust-provider framework. New trust modes still require fresh consumer pressure.

### D4 — OCI package stage is another orchestration concentration

Historical baseline: `execute_oci_package_stage` was a 362-line orchestration function.

2026-10-18 standing: implemented, integrated and merged-tree requalified. `scripts/artifact_oci_package.py`
is now a 124-line CLI adapter over `artifact_packages/oci.py`. The package plugin has explicit
`_admit_package_inputs`, `_stage_package_inputs`, `_write_oci_layout`, and
`_decide_release` nodes; the top-level `execute_oci_package_stage` is 118 lines. Existing
ORAS OCI 1.1 subject/referrer mechanics and OPA release-policy behavior are preserved by the
integration tests.

OCI-specific layout semantics remain package-plugin internals and are not promoted into the
Artifact Kernel.

### D5 — Transport implementation is present despite explicit non-ownership

Historical implementation `scripts/artifact_r2_mailbox.py` owned Cloudflare R2 credentials, SigV4 presigning, provider inventory, and transfer-effect reconciliation.

Existing donor evidence already said this belonged to delivery infrastructure rather than Artifact classification/validation knowledge.

2026-09-26 resolution: the implementation and its live Artifact-owned config/schema/test closure were physically retired instead of quarantined. D05 is therefore resolved for the current tree. A future transport capability requires an external natural owner and fresh consumer pressure.

### D6 — Family verifier plugin boundary

Historical R1 described the family verifiers as "plugins in practice" and counted twenty bound
profiles.

2026-10-18 current standing: KEEP / RESOLVED FOR CURRENT PRESSURE. The current registry has
19 verify bindings. Every current binding resolves through the formal
`artifact_verification.plugins.VerifierPlugin` interface, which is selected by
`CapabilityBinding`, preserves the family-native verifier implementation/result, and projects
through the common EvaluationProjection without merging family semantics.

No new plugin package manager, lifecycle service, SDK hierarchy, or universal verifier framework is
admitted. Those would be speculative generality until a real second lifecycle/packaging need
appears.

## 7. New LEGO decomposition

Kernel:

- K1 SubjectCommitment
- K2 ProfileSemantics
- K3 CapabilityBinding
- K4 EvidenceObservation
- K5 StandingDecision

Provider/plugin shell:

- P1 BuildProvider
- P2 VerifierPlugin
- P3 TrustOverlay
- P4 PackageAssembler

Execution/adapters:

- A1 OperationAdapter
- A2 DurableRuntimeAdapter
- A3 CLIAdapter

Compatibility/migration:

- C1 ProfileV1Adapter
- C2 DeliveryCompatibilityFacade

Explicitly external/quarantine:

- X1 TransportCapability
- X2 ToolchainEnvironment
- X3 ConsumerDomainAcceptance
- X4 HumanPreferenceAuthority

## 8. Historical pressure-test questions and current standing

### Q1 — Can one EvaluationRequest represent both verification backbones?

Current standing: **RESOLVED by R2-S1F** through the shared EvaluationProjection waist while preserving provider-native results.

Pressure test:

- one Office presentation profile;
- one Document profile;
- one standards-first family with object contract;
- one family without object contract.

Success means no loss of existing gate semantics and no forced workflow sequence.

### Q2 — What is the minimal EvidenceObservation schema?

Current standing: **RESOLVED for current pressure** by the exact subject/capability-bound observation schema used by production-v1 compatibility and registered-v2 projection.

It must express exact subject identity, evaluator/capability identity, method/tool identity where relevant, bounded claim result, evidence references, non-claims, and optional target/environment identity.

It must not become a universal artifact AST.

### Q3 — Is StandingDecision profile-owned or verifier-owned?

Current standing: **RESOLVED for current pressure**: native verifiers report bounded claim results/observations; profile/policy-owned `artifact_core.standing` derives standing.

The verifier should report observations. The profile/policy should determine what those observations justify.

Current family result contracts sometimes combine both. This boundary needs pressure testing before implementation.

### Q4 — Can Trust be completely downstream of untrusted evidence?

Current standing: **RESOLVED by R2-S2 candidate**: unsigned VSA semantics live under Artifact Evidence and Trust consumes them downstream.

Desired property:

The same evidence observation can exist locally unsigned, then later receive an authenticated assertion without rerunning the verifier.

### Q5 — Can v1 Office/Web verification become a verifier plugin without promoting profile-v2 prematurely?

Current standing: **RESOLVED by compatibility rather than fabrication**: production-v1 remains its explicit compatibility/provider route and converges at EvaluationProjection without pretending to be a registered-v2 binding.

A compatibility adapter may be required.

### Q6 — What should happen to R2 mailbox?

Resolved for the current tree on 2026-09-26: physically retire the unconsumed Artifact-owned R2 mailbox implementation while retaining frozen historical evidence. No replacement provider is invented. If future consumer pressure requires generic external transport, it must be admitted under a separate provider/distribution owner with explicit destination, effect, receipt, and reconciliation authority.

It must not be treated as Artifact Kernel.

### Q7 — What is the lifecycle of compatibility surfaces?

Current standing: **OPEN / pressure-dependent**. Compatibility surfaces are retained while real callers depend on them; retirement requires current consumer evidence.

Thirty Delivery wrappers and the legacy CLI provider should have explicit compatibility/version policy rather than indefinite accidental permanence.

## 9. R2 execution slices and standing

Do not begin by splitting files.

### R2-S1 — Evaluation Model Pressure Test

Build an in-memory/provisional EvaluationRequest / EvidenceObservation / StandingDecision model and map four real existing profiles into it without changing production routing.

### R2-S1E — Production-v1 Evaluation Compatibility Pressure Test

Pressure-test the production Office/Web profile-v1 verification lineage through a compatibility adapter into the common EvaluationRequest / EvidenceObservation / StandingDecision model. Preserve current production routing and exact gate semantics; fail closed on any semantic or standing mismatch. This slice does not retire profile-v1 or promote profile-v2.

2026-09-27 execution standing: implemented, owner-verified, integrated and requalified. Current Presentation, Document and Web profile-v1 gate/output/target semantics are exact compatibility matches for their canonical v2 shadow semantics. A pure compatibility adapter binds both profile byte identities plus subject identity, projects legacy gate receipts into explicit claim-local observations, and delegates bounded standing to the Artifact kernel. Native verify-stage results round-trip under a canonical digest fence. Production `execute_verify_stage` routing is unchanged; profile-v1 is not retired, profile-v2 is not promoted, and D01 remains open as a physical dual-backbone divergence.

### R2-S1F — Canonical Verify Lifecycle / Evaluation Waist Convergence

2026-09-27 standing: implemented, integrated and merged-tree requalified. Agent verification intent now compiles to the canonical `ArtifactOperation` contract instead of selecting the standards-first verifier CLI. `DirectPythonOperationProvider` delegates verification to a replaceable `VerifyOperationHandler`: registered production-v1 Office/Web bytes retain the existing `execute_verify_stage` implementation, while native-v2 family profiles resolve an explicit `CapabilityBinding` into a formal `VerifierPlugin`. Both routes preserve native results and project into one `artifact-evaluation-projection` carrying exact subject/capability-bound evidence observations, exact claim results and profile/policy-owned `StandingDecision`. The existing `scripts/artifact_verify.py` service remains a compatibility facade and emits the same registered-v2 projection semantics. This does not retire profile-v1, promote profile-v2, merge family verification algorithms, or combine trust/release/consumer acceptance with verification.

### R2-S2 — Trust Separation Audit

Map every artifact_trust/vsa.py function to statement, policy, sigstore-effect, or aggregation; prove whether those groups can be separated without circular dependencies.

2026-10-18 standing: IMPLEMENTED_VERIFIED_INTEGRATED. The groups are separated into
Evidence VSA semantics, Trust policy, Sigstore bundle semantics, Cosign effects, and a compatibility
VSA orchestration façade with no circular dependency. Full Artifact verification:
`job-01a14b95-ec97-7aa3-8379-1a85245d1060`.

### R2-S3 — Operation Composition Audit

Map DirectPythonOperationProvider.prepare_operation() and produce() branches into independent operation handlers and measure whether the provider can become a registry-backed composition root.

2026-09-27 standing: implemented, integrated and merged-tree requalified. Five explicit handlers now own prepare/build/verify/verify-trust/package routing behind one DirectPython composition root. This slice does not claim trust-internal or OCI-package-internal decomposition.

### R2-S4 — Package Plugin Audit

Decompose OCI packaging into package-plan/admission/staging/layout/release-decision nodes without modifying output bytes.

2026-10-18 standing: IMPLEMENTED_VERIFIED_INTEGRATED. OCI packaging is now a package
plugin with explicit admission, staging, layout/referrer, release-decision, and top-level
orchestration nodes behind a thin CLI adapter. Existing local-unsigned and signed-VSA package
integration tests pass, and full Artifact verification passed under
`job-01a14b95-ec97-7aa3-8379-1a85245d1060`.

### R2-S5 — Externalization Audit

Classify R2 mailbox, toolchain doctor, environment setup, and publication/transport code into retain/quarantine/externalize.

2026-10-18 standing: IMPLEMENTED_VERIFIED_INTEGRATED.

- generic R2 mailbox/transport: **externalized by physical retirement**; no replacement invented;
- Python/OpenXML node-local environment materialization: **externalized to Workstation**;
- Zot node-local registry carrier observation: **externalized to Workstation** while Zot/OCI source
  specification remains in Artifact;
- Artifact toolchain/registry lock and specification: **retained in Artifact**;
- Toolchain Doctor: **retained as Artifact diagnostic adapter**, with no materialization authority;
- Publication carrier/perceptual/provider adapters: **retained as Artifact capability-local
  verification**, not generic transport. Current scripts delegate into
  `artifact_capabilities.publication` and do not own Cloudflare/R2/SigV4/presigned transfer
  semantics.

The remaining boundary is therefore explicit rather than quarantined.

Merged-tree integration evidence on 2026-10-18:

- main integration revision: `8abcaec5584f3c9d560e795a442d3e4ad761eb97`;
- Artifact owner requalification: `job-01a14dfd-2a62-7cb3-b855-1aea4b97b835` — 436 passed, 3 skipped, 40 deselected, 107 subtests;
- Workstation owner requalification: `job-01a14e00-2790-7330-b6fa-c00b9ef89d7f` — 232 passed, 11 subtests plus Cloudflare provider CI/dry-run;
- Gateway owner requalification: `job-01a14e01-a916-7412-85ab-4d76caa05a11` (lock/sync/Ruff gates: `job-01a14e01-25e8-7231-b829-2d9fcfe1ef8e`, `job-01a14e01-8638-7013-b0b2-29eb52cf2afb`, `job-01a14e01-989f-7541-8cd7-0022cc080dfe`).

Candidate closure evidence on 2026-10-18:

- Artifact owner full verify: `job-01a14dc3-37f5-7fa3-9920-1f023e3fd432` — whole-script Ruff gate plus 434 passed, 3 skipped, 40 deselected, 107 subtests.
- Workstation owner full verify: `job-01a14dc7-1834-7812-9aa7-88cbffa61e64` — Workstation Python suite, Cloudflare provider CI/dry-run, shell checks, and consequence verification passed.

This closes the R2 decomposition frontier at current pressure. The implementation is integrated on main and owner-native merged-tree requalified; production profile-v1 compatibility remains intentionally active and no deployment/restart is implied.

## 10. Non-goals

R1 explicitly does not:

- rename the repository;
- promote profile-v2 to production;
- delete legacy profile-v1;
- replace mature native validators;
- invent a universal execution sequence;
- merge all family verifiers into one implementation;
- move Runtime/Temporal authority into Artifact;
- make transport or consumer acceptance part of Artifact standing;
- make this document itself an implementation, release, Runtime, or domain-acceptance authority.

R1 supplied the problem decomposition; R2 executed bounded repairs against that decomposition. Further refactoring requires new evidence/pressure rather than extending the wave by default.
