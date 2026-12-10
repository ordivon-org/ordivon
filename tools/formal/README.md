# One formal verification tool group

Run from Ordivon repository root: mise run formal:verify

The directory declares the currently verified latest stable native GitHub
releases. Update them together when newer stable releases are published.
Keep precise resolved versions and test both valid and invalid obligations.
This is an optional mise tool group; normal repo:ci does not download
the large proof systems. No new mathematical kernel, graph authority,
package manager or agent is created.

For read-only incremental input impact before contemplating another
expensive Formal run, use the repository source
consumer in tools/repo/evidence_validity.py with --current-sha,
--prior-sha and --formal-source-delta. It compares this runner's
historical SOURCE_FILES declarations and Git mode/blob identities;
it DOES NOT run Lean/Z3, certify the current binary toolchain,
replay a proof or grant proofReuseAdmissible. The native formal:verify
producer already emits the required original proof probes, source
blobs, binaries and observed resources, and GitHub CI validates those
receipts; retain that owner evidence. No new proof database or
shadow tool runner is necessary for source-only delta questions.

Lean 4: kernel-checked relational/refinement lemmas. The Media native-processing
admission model is also proved by this existing runner and binds its current
Python producer to the Git source cut. This DOES NOT prove the producer's
Python control flow refines the Lean model; see
`../../capabilities/media/formal/README.md` for the scoped obligations.
Z3 and cvc5: independent SMT SAT/UNSAT. Z3 also checks Media's
IEEE-754 loudness parameter admission model (SAT historical counterexample,
UNSAT strengthened invalid admission, SAT valid nonvacuity); Python refinement
remains UNKNOWN and native QC acceptance remains consumer-owned.
Verus: Rust proof obligations, including deliberately false postconditions.
Dafny: contract verification with a negative counterexample.
Quint: type-checking only; the rust evaluator ran a bounded simulation.
Alloy 6: finite SAT analyzer. No effect/installed-domain claim is implied.
Kani 0.68.0 and TLA+/TLC 1.7.4 already have native owners and are reused.

Data Owner now has an opt-in Lean 4.35 abstract digest/product-admission
model plus CrossHair PEP 316 symbolic checking of the Python classifier.
Use `mise run data:formal:verify`, which reuses this tool group's Lean
version; Data retains its I/O and consumer acceptance tests. No full
Python-to-Lean implementation refinement is asserted.

The Quint Apalache backend v0.62.1 currently fails download in this
environment: do not label Quint simulation as MODEL_VERIFIED.
Rocq/Isabelle/other heavy proof ecosystems are separate options pending
a reproducible installation source and an actually distinguishable consumer.


## Historical Formal receipts for evidence-first Agents (2026-11-14)

The existing Formal verifier already emits a source-qualified PASS JSON report
with Git blobs, toolchain binary/resource hashes and model probe results.
GitHub CI validates this exact report and now publishes it AFTER successful
validation using its existing pinned official Artifact Action. Artifact name:
ordivon-core-formal-<GitHub SHA>-attempt-<native Run Attempt>, retained 30 days.
There is no new proof run. Legacy unversioned names remain readable only
under their narrower Attempt 1 contract.

The read-only existing repository evidence consumer can use the original
GitHub Check Run/Workflow Attempt and native Artifact-ID archive download
with SHA-256/size qualification when explicitly requested:
tools/repo/evidence_validity.py --prior-sha FULL_PROOF_ANCESTOR_SHA
--current-sha FULL_CURRENT_SHA --formal-source-delta
--fetch-historical-formal-report.

The source-bound report is not a proof that an unchanged Git blob implies
unchanged installed consumers, dynamic loader behavior or verifier toolchain
across time. Those facts remain UNKNOWN, and proofReuseAdmissible remains
false. An unselected, missing or expired report does not cause retries.


### CI PR Head versus executed Formal SourceCut

On pull_request, a GitHub Check Run points to PR Head but the actual
Formal JSON and Artifact refer to GitHub's synthetic merge commit.
The read-only evidence consumer resolves the original Artifact from
its GitHub Run and validates the two-parent Git commit relation. Its
executionInputsVsCandidate compares immutable declared source input
snapshots; it does not assert that the synthetic merge is an ancestor
of the PR Head or that a mathematical proof may be reused.

Native Artifact metadata alone does not establish which attempt produced
it. After the existing scoped verifier validates the report, the same
root-preflight job now captures the original GitHub event coordinates in
githubExecutionOrigin before upload. The attempt-specific artifact name,
exact Run/Suite/Attempt/Job, successful original publication step, immutable
Git parent/blob witnesses and archive bytes must agree. No full webhook or
secrets are retained. Reruns that did not publish a new artifact remain
UNKNOWN; do not use an older attempt's report as the current attempt.
If GitHub later drops the original PR Base association, the new captured
event is a bounded producer witness, distinct from a live provider Base
attestation. Old artifacts without this witness retain the partial binding.
When the original PR event base is a strict ancestor of the actual first
parent, the native execution cut can be independently qualified with the
same ordered head, complete Git ancestry and a unique event merge base.
The existing source selector still owns verification scope. Formal runs
all selected probes and publishes githubExecutionCutWitness instead of
githubExecutionOrigin. The historical exact-origin consumer remains
UNKNOWN for this distinct receipt; no original Base attestation or proof
reuse is inferred. Divergent bases and wrong heads fail closed.
Neither origin nor archive identity proves solver/toolchain equivalence,
mathematical applicability or installed consumer success.
