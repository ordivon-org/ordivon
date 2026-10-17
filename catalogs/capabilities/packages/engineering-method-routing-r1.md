# Engineering Method Supply Routing — R1

Date: 2026-10-16
Audit hardening: 2026-10-18
Status: **CURRENT CENSUS / SELECTIVE ROUTING**

## Decision

Ordivon Engineer does not choose one framework as the engineering lifecycle. It keeps the existing FRAME -> PLAN -> EXECUTE -> VERIFY thin waist and selects the smallest useful external method set for each workload. Skills are procedural knowledge; Host/Runtime/repository-native owners retain durable state, execution and semantic authority.

The routing contract is **method-minimal**: activate a Skill only when it changes the engineering decision, feedback loop, implementation quality or evidence. Installed does not mean active.

## Canonical source families

| Source | Canonical count | Primary role | Default standing |
|---|---:|---|---|
| obra-superpowers | 14 | coding-agent discipline | Use fresh verification, root-cause debugging, review isolation and optional TDD/plan disciplines; never inherit its mandatory lifecycle globally. |
| matt-native | 38 | issue/spec/repository engineering workflow | Use diagnosis, tracker/spec/ticket and fixed-point Standards + Spec review when that carrier is natural. |
| spec-kit-native | 10 | formal specification artifact pipeline | Use only when a formal spec/plan/tasks artifact chain has decision value; do not impose on small fixes or routine maintenance. |
| ecc-native | 311 | broad engineering/domain method library plus cross-harness workflow patterns | Use eval-first/baseline, AI-code risk, brownfield, verification and stack/domain specialists selectively; do not activate the catalog wholesale. |
| project-ordivon-next | 30 | Ordivon-specific analysis methods and thin domain/collaboration routers | Invoke method-router only when method choice is materially uncertain; select the smallest specialist method set. |
| rea-native | 1 | shipped-artifact/runtime reverse engineering | Use for binaries, packaged apps, firmware, managed/browser/runtime evidence. Do not use for ordinary source-repository architecture analysis. |
| ordivon-native-tools | 2 | native capability navigation and read-only model/provider capacity discovery | Use navigator for exact source selection; use CC Switch only for capacity/quota/provider availability, never as engineering method or credential authority. |

The full 406-entry classification is in engineering-method-routing-r1.json. ECC classification preserves its own install-modules.json membership first; Matt preserves its source folder family; the other smaller suites are classified explicitly.

## Cross-method engineering contract

All routed methods remain below these Ordivon Engineer invariants:

- bind current target/source/owner before mutation;
- create the tightest practical feedback signal before non-trivial repair;
- prefer baseline/failure-signature -> candidate -> same-or-stronger verifier comparisons;
- use one hypothesis and one minimal intervention rather than speculative-fix stacking;
- keep testing conditional while verification remains mandatory;
- separate mechanical qualification, behavioral verification and semantic/domain acceptance;
- bind review to exact base + candidate content identity + carrier/head identity + diff + current admitted requirement/spec + evidence;
- treat a reviewer who changes candidate bytes as producer of the new candidate;
- keep repository, Host, Runtime, semantic acceptance and external-effect authorities separate.

Task units are defined by responsibility, interface and independent verifiability, not by a universal number of minutes, commits or tickets.

## Practical categories

| Class | Meaning | Engineer use |
|---|---|---|
| LIFECYCLE_METHOD | frame/plan/implement/test/debug/review/verify/deliver procedure | primary method supply |
| MULTI_AGENT_COORDINATION | decomposition, subagents, worktrees, teams, handoff | compose with Host/Harness/Runtime; never replace them |
| SYSTEM_ANALYSIS_METHOD | decomposition, contracts, causal/reliability/control/info-flow/search methods | only when the dominant uncertainty calls for it |
| STACK_SPECIALIST | language/framework/database/ML/Apple engineering | activate only for the actual stack |
| SECURITY_ASSURANCE | AppSec/compliance/safety/security review | activate from risk/surface triggers |
| DEVOPS_OPERATIONS | deployment, infra, operations | activate from delivery/runtime needs |
| PERFORMANCE_OPTIMIZATION | benchmark/latency/throughput/parallel optimization | evidence-driven only |
| RESEARCH_DISCOVERY | external research/search/benchmarking | use when an engineering unknown requires research |
| KNOWLEDGE_GOVERNANCE | skill/docs/context/memory governance | support plane, not implementation authority |
| TOOL_PROVIDER_BRIDGE | specific external executable/provider bridge | on-demand; provider truth stays external |
| RESOURCE_ROUTING | model/provider quota/capacity selection | resource planning only |
| DOMAIN_SUPPORT | business/media/supply-chain/prediction/document/etc. workflows | outside default Engineer route; compose when workload requires |
| NON_ENGINEERING_SUPPORT / ENGINEERING_UTILITY | productivity or narrow setup utility | explicit use only |

## Default phase routing

### FRAME / FEEDBACK
- Light/ordinary acceptance framing: ecc-native/intent-driven-development.
- Tracker-backed spec: matt-native/to-spec.
- Formal spec chain: Spec Kit specify -> clarify/checklist.
- Brownfield mapping: ECC brownfield-retrospective; repository onboarding may also use codex-user/acquire-codebase-knowledge.
- Hard bug/performance regression without a tight signal: matt-native/diagnosing-bugs or obra-superpowers/systematic-debugging; establish reproduction/failure signature before repair.
- Measured optimization: ECC benchmark-optimization-loop; baseline and correctness gate before candidate comparison.

### PLAN
- Normal multi-step code work: obra-superpowers/writing-plans **only when plan detail has decision value**.
- Multi-PR / multi-session DAG: ecc-native/blueprint.
- Tracker ticket graph: matt-native/to-tickets / wayfinder.
- Formal Spec Kit workload: speckit-plan -> speckit-tasks.
- Only when analysis-method choice matters: project-ordivon-next/method-router.
- Do not import universal 2–5 minute, 15-minute, one-ticket or one-commit task sizes into Ordivon semantics.

### EXECUTE
- Independent planned tasks: obra-superpowers/subagent-driven-development plus Ordivon Harness/Runtime when that decomposition pays for itself.
- Matt-owned spec/tickets: matt-native/implement-spec.
- Spec Kit-owned tasks.md: spec-kit-native/speckit-implement.
- Stack-specific implementation: select one ECC specialist skill, not the ECC catalog wholesale.
- Shipped/binary/runtime reverse engineering: REA only.
- AI-generated changes require stronger attention to invariants, edge cases, interface integration, failure handling and regression evidence; formatting/style automation is not a substitute.

### VERIFY / REVIEW
- Universal completion discipline: obra-superpowers/verification-before-completion.
- TDD: use when an honest behavioral seam exists and test-first reduces uncertainty; it is not a universal Ordivon lifecycle requirement. Matt/ECC/Superpowers are alternate carriers.
- Hard bugs: obra-superpowers/systematic-debugging or matt-native/diagnosing-bugs; verify the original symptom, not only the new test suite.
- Fixed-point Standards + Spec diff review: matt-native/code-review; bind exact base/candidate and current admitted spec.
- Review request/feedback discipline and isolated reviewer context: Superpowers review skills.
- Broad build/type/lint/test/security/diff qualification: ecc-native/verification-loop. This is mechanical qualification unless a justified bridge connects it to behavioral/semantic acceptance.
- Spec Kit analyze/converge verifies its artifact chain, not real-world semantic completion.
- If an authorized reviewer directly repairs candidate bytes, that reviewer is producer of the repaired candidate; strict producer-disjoint qualification must be re-established for the new candidate.
- `spec-kit-native/speckit-taskstoissues` is currently marked Deprecated upstream; retain only for explicit compatibility, never default routing.

### DELIVER / OPERATE
- Branch integration decision: obra-superpowers/finishing-a-development-branch.
- PR body: matt-native/pr.
- Commit/workflow mechanics: ECC git-workflow / conventional-commit-review.
- Provider capacity: CC Switch is resource routing only.
- Merge/deploy/publish/send remains with the target-specific effect owner; method or test success never grants that authority.

## Verification ladder

Do not collapse the following:

- **V1 Mechanical qualification** — build/type/lint/static/unit/tool gates.
- **V2 Behavioral verification** — original defect no longer reproduces or requested behavior is observed at the strongest practical seam.
- **V3 Semantic/domain acceptance** — owner-native evidence justifies that V2 satisfies the admitted requirement.

`V1 PASS != V2 PASS != V3 PASS`. Runtime Job success is physical execution evidence, not any of these by itself.

## Review identity

Default non-trivial review package:

`R = (current admitted requirement/spec, base B, candidate content K, carrier/head C, diff Δ(B,K), evidence E, review axes A)`

Default axes are **Spec/Intent** and **Engineering Quality/Standards**. Add Security/Performance/Safety/Operations only from workload triggers.

Candidate **content identity K** and **carrier identity C** are separate. A commit/ref/workspace transition `C -> C'` may preserve the content verdict only when exact equality of reviewed content `K` is proved (for example equal Git tree/artifact digest). If content changes `K -> K'`, verdicts over `K` do not silently transfer to `K'`. Re-run the warranted qualification; for strict independence use a producer-disjoint reviewer/acceptance owner for `K'`.

## Overlap decisions

1. TDD is not triplicated at runtime and is not mandatory globally. Choose the local carrier already natural to the task.
2. Planning is risk-, size- and carrier-dependent. Planning detail is not a professionalism metric.
3. Verification layers are not substitutes. verification-before-completion is a claim discipline; ECC verification-loop is a broad qualification gate; owner-native behavioral/semantic evidence remains separate.
4. Multi-agent methods do not own durability. ECC/Superpowers describe decomposition and isolation; Ordivon Host owns durable collaboration state and Runtime owns Workspace/Job/Attempt truth.
5. Ordivon analysis methods never become mandatory ceremony. method-router selects the smallest method set only when the reasoning method can change a decision.
6. REA and CC Switch are executable/specialist bridges, not engineering lifecycles.
7. Matt tracker/spec state does not become a second Ordivon task database unless that tracker is already the natural project authority.
8. Direct reviewer repair is an efficiency optimization, not an exemption from candidate identity or independence rules.

## Invocation/currentness note

The installed canonical Native Six census is 14 Superpowers, 38 Matt, 311 ECC, 10 Spec Kit, 1 REA and 2 native-tool Skills. skills.list in implicit mode intentionally exposes a smaller safe/model-visible subset; exact source-qualified IDs can still resolve in explicit mode. Therefore implicit catalog size must not be mistaken for installation drift. The `standing` field in the JSON is routing guidance only; Skills MCP remains authoritative for trust, eligibility, invocation mode and exact current binding.

## Verification

- Source roots and exact counts were checked against the Ordivon native-six regression.
- ECC: all 311 skills are covered by ECC-owned install-module categories; zero unmapped.
- This classification does not grant tool, credential, provider, merge, publication or domain authority.
- The Engineer invariants are regression-tested in `tests/catalogs/test_engineering_method_routing_catalog.py`.
