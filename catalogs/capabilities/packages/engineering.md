# Package: Engineering

Last census: 2026-10-16
Audit hardening: 2026-10-18
Standing: **READY_FOR_REAL_WORK**

## Outcome scope

Turn requirements or a real defect/change request into a working, maintainable software or system result, including the necessary build, verification, integration, release, operation, maintenance, evolution or retirement work.

Engineering is a capability range, not a mandatory waterfall.

## Mature external knowledge owners

- ISO/IEC/IEEE 12207:2026 provides the common software life-cycle process framework.
- ISO/IEC/IEEE 15288:2023 provides the more general system life-cycle process framework and explicitly permits iterative, concurrent and recursive application rather than prescribing one lifecycle model or methodology.
- Domain/framework-specific engineering standards are selected when the entity of interest requires them.
- GitHub Spec Kit is used selectively as a source of proven agentic engineering practices; Ordivon does **not** depend on, fork, or reproduce its full CLI, workflow engine, templates, presets, extensions, bundles, integrations, feature numbering, task ledger, or artifact lifecycle.
- Superpowers is used selectively as a source of behavior-tested coding-agent disciplines such as fresh verification evidence, systematic root-cause debugging, context-isolated review/delegation and Skill behavior evaluation. Its mandatory brainstorming/TDD/task-review workflow is not adopted as a universal Ordivon lifecycle.
- Matt Skills are used selectively for tight bug feedback loops, tracker/spec flows and fixed-point Standards + Spec review.
- ECC is used selectively for eval-first engineering, AI-generated-code risk control, brownfield work, broad verification and stack/domain specialists.

Ordivon does not publish a competing engineering lifecycle specification.

## Task-local engineering method kernel

For agent-driven implementation work, use the smallest useful subset of the following heuristic:

`FRAME -> PLAN -> EXECUTE -> VERIFY`

- **FRAME** — state goal, scope, constraints, acceptance evidence and material assumptions.
- **PLAN** — record only consequential approach decisions, alternatives, touchpoints, risks and verification strategy.
- **EXECUTE** — use the best mature executor/tool available; decomposition and dependency graphs may be transient.
- **VERIFY** — compare current reality against acceptance using the strongest practical evidence; do not treat executor assertions or process success as semantic completion.

The sequence is risk-adaptive, not mandatory. Small low-risk work may use `FRAME -> EXECUTE -> VERIFY`; additional planning, clarification, review, rollback, observability or independent validation is activated only when risk, uncertainty or coordination cost warrants it.

Testing is conditional; **verification is mandatory**.

### Engineer operational invariants

These invariants are the cognitive floor for an Engineer regardless of which external Skill supplies the local procedure:

1. **Target before mutation.** Bind the current repository/system target, source cut and natural owner before changing it.
2. **Feedback before non-trivial repair.** Establish the tightest practical signal that distinguishes the defect/requirement from success before speculative changes. For bugs and regressions this should preserve the original failure signature whenever practical.
3. **One hypothesis, one minimal intervention.** Do not stack speculative fixes. Repeated failed independent hypotheses, expanding blast radius or cross-boundary coupling are evidence to revisit the representation/system boundary rather than add another guess.
4. **Baseline and after-state are distinct evidence.** When practical, compare the same or a stronger verifier before and after the candidate; a green after-state alone does not establish causal improvement.
5. **Testing is conditional; verification is mandatory.** TDD is a useful method when the target has an honest test seam, not a universal authority or lifecycle law.
6. **Verification is layered.** Mechanical qualification (build/type/lint/static/unit gates), behavioral verification (the real target behavior) and semantic/domain acceptance are distinct. `V1 PASS != V2 PASS != V3 PASS`.
7. **Review binds exact candidate content.** Bind the fixed base, candidate content identity (for example Git tree/blob set or artifact digest), carrier identity (commit/HEAD/workspace/ref), their diff, the current admitted requirement/spec and relevant evidence. A proven carrier-only change that preserves exact reviewed content does not invalidate a content verdict; content mutation does.
8. **Direct repair changes the role.** A reviewer may directly repair when authorized, but for the new bytes that reviewer is a producer. Strict producer-disjoint qualification of the repaired candidate requires another independent reviewer or acceptance owner.
9. **Authorities stay separate.** Repository mechanics, collaboration truth, Runtime execution truth, implementation write ownership, semantic acceptance and external merge/deploy/publish/effect authority are not interchangeable.

Task decomposition is semantic, not time-box ontology. Prefer a unit with one dominant engineering goal/risk, typed inputs/outputs, an independently observable done condition and a boundary that a reviewer can accept or reject without inheriting the implementer's private reasoning. Fixed minute counts, commit counts or ticket counts are executor-specific heuristics.



### LEGO-by-LEGO authority map

Use this as a task-conditioned map, not a new lifecycle or registry. A LEGO is healthy when it has one dominant responsibility, a visible owner, typed enough inputs/outputs to compose, an honest verifier, and no hidden authority.

| LEGO | One job | Natural owner | Minimum proof | Must not silently own |
|---|---|---|---|---|
| **E0 Problem Admission** | Decide that a real problem/change is worth engineering | domain/product/Work owner | admitted requirement, defect, incident or change request | Engineering must not invent product priority, scientific value or business authority |
| **E1 Frame / Acceptance** | Make the admitted problem testable | Engineer with the natural requirement owner | goal, scope, constraints and observable acceptance predicate | Engineer may clarify acceptance but must not redefine the owner's goal |
| **E2 Target / Authority Binding** | Bind the exact thing that may be changed | repository/system natural owner + current writer grant | current source/system identity, revision, write scope and owner | repository path ownership must not be promoted into domain/effect authority |
| **E3 Feedback / Baseline** | Build the smallest honest signal for the problem | Engineer / verifier author | reproduction, baseline, failure signature or measurable acceptance seam | a convenient proxy must not be promoted into the real requirement |
| **E4 Method Selection** | Choose the smallest useful procedure | Skills/method supply, selected by the Engineer | exact current method binding when method guidance materially helps | method activation grants no task truth, write permission or effect authority |
| **E5 Task / Interface Decomposition** | Split work only where independent composition/verification improves execution | task-local Engineer/controller composition | clear responsibility, inputs, outputs, dependency/interface and done signal | transient decomposition must not create a second durable task truth |
| **E6 Hypothesis / Plan** | Record only the causal/design decisions needed for the next intervention | Engineer | one active diagnostic hypothesis per minimal causal experiment, or a bounded implementation decision/plan | plan text must not become requirement authority; alternative design exploration is not forced into one-hypothesis debugging rules |
| **E7 Implementation / Repair** | Produce candidate bytes/configuration/state inside the granted write scope | current candidate writer | exact candidate identity and write set | writing a candidate grants no merge, release, publication or semantic-acceptance authority |
| **E8 Physical Execution** | Execute the bounded physical operation and retain execution evidence | Runtime or the selected mature execution provider | exact execution/Job/process/tool evidence | process/tool success must not become behavioral or semantic completion |
| **E9 Verification** | Compare the candidate/current reality with the claim at V1/V2/V3 | appropriate verifier / natural domain acceptance owner | fresh mechanical, behavioral and semantic evidence at the strongest practical seam | one evidence layer must not impersonate another |
| **E10 Fixed-Point Review / Direct Repair** | Challenge one exact candidate content state against explicit axes | reviewer; repaired bytes transfer producer role to the fixer | fixed base + content identity + carrier identity + diff/spec/evidence; requalification after content change | old PASS must not follow mutated content; carrier-only changes preserve it only with exact content-equivalence proof |
| **E11 Integration / Delivery / Operation** | Cross the real repository/provider/release boundary when authorized | target-specific integration/effect owner | native merge/release/deploy/publish receipt and read-back | implementation/test/review success must not mint external-effect authority |
| **E12 Runtime Feedback / Re-entry** | Observe what actually happened and reopen the smallest broken frontier when reality disagrees | natural runtime/domain owner feeding Engineering | fresh observation, incident, regression or counterexample bound to current state | an old PASS is not immortal; new current evidence may supersede it without rewriting unrelated history |

**Atomicity check:** if one supposed LEGO both decides the goal, owns durable collaboration/task truth, mutates source, executes effects and certifies semantic completion, it is not one LEGO. Split only the conflicting responsibility/authority boundary; do not automatically create a new service.

**Child-simple repair rule:** repair the first broken LEGO that explains the evidence. Do not redesign downstream healthy LEGO pieces merely because they are nearby.

### Evidence ladder

Use the strongest practical evidence that actually bridges to the claim:

1. observed target/live behavior;
2. end-to-end or integration behavior;
3. automated behavioral/regression tests;
4. build/static/formal/tool qualification;
5. source/config inspection;
6. executor/agent assertion.

A lower rung may be sufficient for a narrow claim, but it must not be silently promoted into a stronger semantic claim.

### Review package

For non-trivial review, pass the reviewer the work product rather than the implementer's private reasoning:

`(current admitted requirement/spec, base revision, candidate content identity, carrier/head revision, diff, relevant evidence, review axes)`

**Content identity and carrier identity are different.** Git commit/branch/workspace/ref is a carrier for reviewed content; the content itself should be bound by the strongest exact identity available, such as Git tree/blob set, patch digest, artifact digest or equivalent. If only commit metadata/ref changes and exact content equivalence is proved, the prior content review remains applicable. If reviewed bytes/data/artifact content changes, the new content is a new candidate for review purposes.

Default review axes are **Spec/Intent** and **Engineering Quality/Standards**. Add Security, Performance, Safety, Operations or other axes only when the workload triggers them. Reviewer context isolation is preferred when independence has decision value.

Detailed rules and provenance are recorded in `catalogs/knowledge/lessons/spec-kit-engineering-kernel.md`; complementary coding-agent discipline lessons are recorded in `catalogs/knowledge/lessons/superpowers-engineering-discipline-kernel.md`.

### Current engineering method supply

The current external/native method supply is classified in `engineering-method-routing-r1.md` with a machine-readable 406-Skill census in `engineering-method-routing-r1.json`. The routing standing is intentionally selective: Superpowers supplies coding-agent disciplines, Matt Skills supplies tracker/spec/diagnosis/review flows, Spec Kit is an on-demand formal spec artifact chain, ECC is the broad specialist/multi-harness method library, project-scoped Ordivon Skills supply bounded system-analysis methods, REA owns shipped-artifact reverse engineering, and CC Switch is resource/capacity routing only.

This map is discovery/routing guidance, not another workflow engine or authority layer. Exact Skill trust, eligibility and invocation mode remain owned by Skills MCP.

No Skill activation grants repository, Runtime, credential, provider, merge, release, publication or semantic-acceptance authority.

## Observed local capability

- Codex and repository-scale codebase acquisition/review Skills;
- Graphify is available as an on-demand candidate for large-repository multi-hop structural context; it is not installed or required by default, and grep/LSP/search remain preferable for simpler questions;
- Git + GitHub CLI;
- Python/uv, Node/npm/pnpm, Java and common build tools including Make/CMake/Ninja;
- Docker and Podman;
- Runtime execution;
- Playwright skill for browser verification;
- n8n, Ansible and OpenTofu as available automation/configuration capabilities;
- Security, Artifact, Distribution, Network and Operations providers can be composed when the real engineering task requires them.

## Concrete current gaps

No generic Engineering gap is currently proven.

A missing language toolchain, test framework, simulator, compiler, SDK, cloud provider adapter, CI integration or specialist analysis tool becomes a gap only when the next real engineering workload requires it.

Do **not** create an Engineering OS, global Engineering Controller, Engineering Registry, second task database or mandatory universal lifecycle merely to centralize these methods.

## Acceptance workload

The next real software/system change is the acceptance test:

`requirement/defect -> current target/authority binding -> feedback/baseline -> applicable engineering knowledge -> FRAME/PLAN as needed -> implementation -> mechanical + behavioral + semantic VERIFY -> fixed-candidate review when warranted -> target-specific integration/release evidence -> observed target behavior`

Success is the real target outcome plus evidence, not conformance to an Ordivon-authored process sequence.
