# Ordivon 全仓存量现代化执行 Spec R5 — Architecture Convergence & Debt Extinction

> Current design target, not a claim of deployment. Replaces the R4 execution strategy in this existing program, not the natural Owner contracts. Frozen design input: main 8dc7b18dee8ef814c3f8af1c426ffe542efc88c2; Host #42388, #42569, #42592, #42603, #42606, #42622, #42626. Live Git and installed state must be re-observed when acting. Previous checkpoint prose remains in Git. No new authority, registry, approval, gate, framework or permanent parallel task list.

## 1. Objective, constraints and acceptance

Finish the intended existing capabilities; delete duplicated implementations and obsolete control-plane SQLite; reduce coupling and verification cost. Preserve consumer-required behavior, identity, authorization, recoverability, data and independently accepted effects. Fix missing lawful transitions rather than treating their absence as a permanent denial. Missing interface/configuration is implementation work. Use already authorized native maintenance/bootstrap scope; capability availability is not a new grant. No self-grant or bypass. Do not add speculative features or require universal proofs for unrelated releases.

Optimize a vector, not LOC or test count: active independent writers per identity, unreachable required outcomes, unresolvable held states, redundant implementation/test obligations, dependency change amplification, CI compute/wait, native consumer success. Measure on matched source/environment; report unknown separately. A debt category is closed only when its actual relevant consumers have migrated, old authority is removed or explicitly bounded read-only, required native effects/recovery work, and production/readback match the candidate. Source, model, CI, merge, installed and consumer evidence are different observations.

## 2. Architecture: authority and deep modules

Authority is scoped by (fact/effect kind, owner/node, principal, stable identity, epoch); one durable writer for a given key and generation, not one global process or one global database. PG is the sole control-plane persistence substrate for active Runtime/Harness/Host state, with independent owner schemas/transactions. Linux and Windows share logical execution semantics and may have distinct physical managers. Git owns source revision; OS owns physical path resolution, process/manager facts, service installation; domain recipients own acceptance. Distinct facts must not be collapsed into one generic success boolean.

| Owner | Owns | Must not own |
| --- | --- | --- |
| Harness | original Run, cognition, provider/tool intent, recovery and semantic conclusion | second Job execution engine, duplicate physical paths, self-certified delivery |
| Gateway | authenticated route, transport adaptation, rebuildable capability view | Job writer, duplicate dispatch/recovery state, invented availability |
| Runtime | Workspace pin, Job/Attempt, reservation, dispatch intent, evidence, release effect | domain conclusion, independent recipient acceptance |
| Host | durable collaboration, messages and Work CAS | workflow executor, Runtime Job truth |
| Security | existing delegation/policy contracts and authorization decisions | execution or business success |
| Workstation / native managers | actual installation, process/cgroup/JobObject, rollback effects | duplicate durable Job/Run registry |
| Artifact / Distribution / Domain | content identity, destination receipt, domain acceptance respectively | substitution of process exit for delivery |

Deep module boundary means small public contract hiding cohesive implementation, not many pass-through files or giant shared fixtures. Candidate Runtime seams: identity/admission, transition/PG transaction, native launcher and stop evidence, Workspace source/path and claim, Artifact, operator release. Candidate Harness seams: Run journal/lease, provider lifecycle, Tool intent/effect adapter, cognition projection, recovery/finalization. Gateway route/adaptation vs capability projection; Host Work CAS vs Social/Attention. Reuse existing owner modules; preserve public imports/CLI/wire contracts unless all consumers migrate together. Keep one writer through internal decomposition. No arbitrary file size target.

Path contract: typed logical Workspace-relative path, source revision, owner/node, native absolute path and resolved handle are distinct; one implementation per equivalent operation (normalization, resolution, mutation, readback). Use OS-native resolution/identity for platform effects, with explicit boundary and lifecycle; canonical textual identity is not proof of physical resolution. Trace actual callers and platform differences before deleting duplicate validators; no generic string-path authority or cross-platform semantic flattening.

## 3. Lifecycle algebra and required reachability

For each capability c and legal environment e, define M(c,e)=(S,I,T,F) from actual code and configuration. Label edges with actor, required authority, effect, evidence, recovery; terminal resolution distinguishes succeeded, failed, cancelled, lost/unknown execution and delivery. Unknown delivery is not business success. A wait must have a named external event or recoverable owner action, not an unexplained false. Disabled optional capability is absent with real enablement if supported, or retired; required supported capability must have a positive route. Do not weaken authorization or synthesize evidence to make a graph reachable.

| Lifecycle | Required path and failure/recovery exits |
| --- | --- |
| Job/Attempt | admit exact request -> queue -> dispatch once -> native run -> terminal evidence -> settlement -> release reservation; cancel before dispatch -> terminal without spawn; cancel issued -> native stop/reconcile; response loss -> same identity observation, no duplicate dispatch |
| Workspace | open -> pin/consume -> consumer release + settle Jobs/Claims -> close; dirty/held -> precise owner recovery or retained output; crash -> reconcile original close; source-clean not equal close-safe |
| Claim | reserve -> held -> original Run terminal + independently received required output + all-issued native no-future-spawn proof -> authenticated finalization -> release -> close eligible; missing/foreign evidence retains pin with recoverable reason; lost receipt -> original Claim readback |
| Harness | original Run birth -> provider/tool intents -> exact durable observations -> semantic terminal -> independent delivery/finalization; unknown provider/tool -> recover same identity or explicit resolved failure; cancellation/revocation -> no new effects and native settle |
| Release | exact qualified candidate -> independent native operator -> install/probe -> deployed receipt; failure -> rollback or explicit recoverable failed state; lost response -> release.get; old version can bootstrap via existing authorized independent native maintenance without requiring future self-release interface |
| Gateway | resolve authorized owner -> forward once -> owner receipt -> map readback; unsupported/denied/unavailable/unknown distinct; no alternative writer |
| Host / Artifact | CAS original Work identity -> committed or conflict/retry from latest; artifact/delivery -> digest-bound actual recipient readback or explicit unresolved disposition |

Use forward/reverse Boolean closure A* and SCC/condensation on finite abstractions; check every required terminal reachable from legal initials and reachable nonterminals can reach resolution or a concrete environmental wait. Existential reachability is not liveness: check universal eventual resolution under stated fairness/resource/provider assumptions, with explicit counterexamples if assumptions fail. Model check existing TLA+/TLC profiles, Kani for bounded actual Rust transitions, SMT/Lean for relevant invariants; extend existing models only where real uncovered transition requires it. Source-to-model-to-native evidence must be mapped, not asserted by names or comments.

Types: represent states as sum types with state-specific payloads, exact identities and evidence as product types; no freely mutable booleans that encode incompatible states. Partial transitions return typed errors or explicit wait/unknown; terminal transitions absorb stale events. Cross-owner composition uses explicit contracts, not a global transaction or fake atomicity. Category theory: model operations as typed arrows, legal composition and observable commuting diagrams; require projected native implementation and abstract contract agree on common observations, including recovery. Refinement can change internal path/count without changing required behavior. Homotopy perspective: alternative execution/recovery paths with same required observable effect may be identified only after observational equivalence, including intermediate externally visible effects; no claim of formal homotopy equivalence without a defined path relation. Use these as design methods, not a new category framework.

## 4. Whole-repository machine representation and dependency matrix

Reuse Git, existing owners.toml/dependency_contracts.toml/check_owner_boundaries.py, compiler/analyzer outputs, ast-grep, language-native ASTs, package managers and Graphviz. Enumerate all paths, classify code/config/generated/data/history; parse all supported source languages in batch with explicit unsupported/error sets. Use rust-analyzer/Cargo compiler semantic analysis (features, targets, macro expansion), Python resolved import/type analysis with dynamic edges marked unknown, TS compiler symbols, SQL schema/queries, shell/PowerShell and native configuration/CI consumers. Preserve unresolved dynamic edges rather than inventing complete call graphs. Do not build a new parser or persistent mirror registry.

Generate sparse typed DSM D[i,j] for import/call/type, state read/write, source/path ownership, configuration, test fixture, CI/deployment and measured co-change as separate edge classes. Use actual owner/module identities; distinguish observed from inferred edges. For each layer compute SCC, fan-in/out, cross-owner edge sets and change blast radius; cycles are candidates, not automatic defects. Identify actual duplicate writers via the shared authority key and competing commit points, not name similarity. For state graphs use reverse reachability and counterexamples, and for removal use consumer roots plus actual dynamic/package/deployment observations. Whole-graph discovery then batch coherent repairs; local slices only for adjudicating a concrete dependency or proof. Keep temporary derived indexes in existing Job/Artifact output; regenerate from exact Git when needed.

## 5. Existing natural Owners (reuse, no new registry)（复用现有 owners.toml，不新建）

本表提供待调查的语义切分候选，不代表未经代码与消费者验证就要新建每个子目录。

| ID | Owner 与根目录 | 候选高内聚单元 | 核心验证 |
|---|---|---|---|
| O01 | Runtime — services/runtime | Job admission/identity；Attempt 执行/重试；Workspace 源码与隔离；Artifact 引用；恢复、租约与 PG 持久化；Linux/Windows Provider | Job/Attempt 状态机精化、单写入者、故障恢复、实际客户端、SQLite 活动写路径清退 |
| O02 | Host — services/host | Actor；Work Graph；Space/Topic/Message；Attention/Subscription；Social 读写；PG Receipt；Alembic | 事务/幂等、真实 MCP/网关消费者、分页、关系完整性、重放 |
| O03 | Harness — services/harness | Agent 生命周期；模型适配；计划/Tool 调度；Observation/Trace；Recovery；Browser Harness | 工具轨迹/失败重放、取消恢复、执行接口；不复制 Runtime Job 或 Network 路由 |
| O04 | Gateway — services/gateway | 能力发现与路由；授权委托；传输映射；错误/流式协议 | 实际北向 API/Host/Runtime 路由和拒绝语义 |
| O05 | Network — platform/network | DNS；VPN；代理；路由；连接状态；出口策略；故障恢复；OS 适配 | NS2 实际 DNS/出口/策略/故障注入，配置与物理出口一致 |
| O06 | Security — platform/security | Principal/Capability；策略决策；凭据权威；执行适配；审计 | 无隐式权限升级；决策与效果分离；原生系统凭据管理 |
| O07 | Skills — extensions/chatgpt-skills-mcp | Discover/Bind/Resolve/Read/Verify；Skill currentness；供应方适配 | 精确绑定、版本/来源、真实 Skill 使用者；无第二注册表 |
| O08 | Workstation — platform/workstation | OS/WSL 环境；清单；部署；systemd；版本安装；回滚；维护 | 已安装实例与 SourceCut；系统级真实恢复与幂等 |
| O09 | Artifact — capabilities/artifact | 内容类型/转换；来源；生命周期；存储/验证 | 产物摘要、转换损耗声明、发布/媒体消费者 |
| O10 | Distribution — capabilities/distribution | 打包、分发目的地、传输、发布回执 | 原生目的地确认；不接管 Artifact 内容权威 |
| O11 | Media — capabilities/media | Provider、摄取、素材、编码/渲染、导出、缓存 | 真实媒体输出、资产/来源与可复现性 |
| O12 | Preservation — capabilities/preservation | 保留策略、完整性、归档、恢复、介质适配 | 恢复演练及实际保留义务，删除多余归档层 |
| O13 | Game — domains/game | ECS、规则、AI Agent 操作、关卡/UI、素材、存档、回放 | Bevy/Godot 原生消费者与可运行游戏；冻结 R7 消费 |
| O14 | Capital — domains/capital | 数据采集标准化、因子、组合、回测、仿真、风险、交易适配 | look-ahead 约束、可重放研究，仿真与实盘权威隔离 |
| O15 | Web — apps/web | 页面/路由、客户端状态、API 适配、构建部署 | 浏览器端 E2E 与真实 API，不复制业务模型 |
| O16 | Control Plugin — extensions/ordivon-control-plane | Plugin Manifest、Tool 桥接、可用性投影 | 原生控制接口消费者；薄适配，删除无用外壳 |
| O17 | Composition — packages/composition | 类型化 Port/绑定、代数/约束、验证器、等价/精化 | 成熟 SMT/SHACL/约束组合；不建第二 Owner 注册表 |
| O18 | Authority Catalog — catalogs/authorities | 权威来源、观察、证据、currentness | 验证路径和可观测来源、原生 Catalog 验证 |
| O19 | Capability Catalog — catalogs/capabilities | Provider 能力、发现、组合绑定、路由元数据 | 真实 Provider 解析与调用边界；不冒充执行权威 |
| O20 | Chaoxing — apps/chaoxing-autosign | 课程/会话发现；签到操作；交互适配；状态回放 | Windows Chrome 真消费者、真实动作与干跑语义 |
| O21 | Data — packages/data | 跨 Owner 数据产品发现与数据源契约、ODPS/DCAT 产品投影和验证证据 | `data:verify` 与源级互操作契约，不能接管自然 Producer 的数据真值 |

正式源码区域另外包括 profiles/、studies/、tools/repo/、docs/architecture/；它们不自动成为新的业务 Owner。Meta/Next 已经通过 PR #1539 退役，不再恢复新的总控目录。语言优先 Rust、TypeScript、Python；TS 使用 pnpm、锁文件，依赖升级以当前自然 Owner 为权威。

## 6. PostgreSQL-only migration and bootstrap order

1. Trace active SQLite feature/dependency/package/deployment/test roots; distinguish historical archive readers and unrelated domain SQLite file formats (e.g. GeoPackage) from control-plane writers.
2. First cut Windows upgrade's dependency on legacy registry using existing native independent installer/operator, PG-to-PG upgrade/rollback and subsequent release capability; reuse signed candidate when qualified. Recover original held Jobs, reservations and Workspaces through native reconciliation. Do not require a future interface for initial bootstrap or fabricate finality.
3. Migrate Harness's real remaining active conversation/wake/store consumers to the existing PG owner; migrate remaining shared behavioral test fixtures in batches to real PG. Delete backend-specific tests for removed implementation, not required behavioral obligations. Verify actual reopen/replay and migration integrity. Keep any necessary archive import/read-only tool isolated from live admission and normal PG release.
4. Remove legacy executable, feature and SQLite writer dependencies from active build/install/CI when consumers are cut over; remove dead compatibility routes/tests and obsolete verification together. No parallel live writer or fallback. Preserve historical data/recovery using established archive mechanisms. Verify normal PG release does not require legacy suite and installed process uses only the intended epoch.
5. Complete Claim evidence producers and Harness recovery in their existing owners; reuse original Run/recipient identity and native OS proof, no constant-true release. Positive and negative native witnesses. Gateway actual route and consumer readback after installation.

## 7. Test architecture and CI

Test modules follow consumer obligations, with independent fixture lifetime and limited dependency surface. Split Runtime pg_vertical.rs by admission/identity, dispatch and observation, cancellation/recovery, Workspace/Claim, Artifact and release (actual source test groups determine exact placement); split deploy_reclaim by deploy/rollback, lifecycle/reclamation, and real operator acceptance; split Harness PG store by journal/lease, provider/tool, cognition and finalization; split Gateway giant native E2E into bounded journeys plus retain a small full-chain smoke. Use existing native test module conventions and shared minimal helpers. Preserve externally consumed test selectors/formal links or migrate their callers together; no mega shared setup, no new fixture framework. A split is useful only when local changes no longer cascade into unrelated contracts and expensive setup is not duplicated unnecessarily.

| Obligation | Native existing tool/approach |
| --- | --- |
| Value/type laws and malformed inputs | compiler types, Hypothesis, Proptest, mature validators |
| Transition histories and replay | stateful generated sequences, existing TLA+/Kani, native PG fixture |
| Equivalent backend/adapter behavior | differential/metamorphic tests on public observable results |
| Oracle quality | cargo-mutants, existing mutation controls; measure killed/survived/equivalent within scope |
| Rust test discovery/execution | existing pinned Nextest, including relevant ordinary verification instead of parallel custom runner; preserve doctest/ignored/native scope explicitly |
| Static/CI checks | Ruff, existing compiler checks, actionlint; use native analyzers not lexical implementation assertions |
| Physical and domain effect | small native integration and deployment smoke; actual external acceptance where required |

Replace hardcoded incidental tool counts and implementation text assertions with set/delta, typed interface, state invariants or native effect; exact wire enums, stable identity and independently bound release manifest still legitimate constants. Preserve valid authorization negatives while adding legal positives. Prove old/new obligation equivalence and discriminatory mutant behavior where applicable before removing redundant oracles; do not reward test count. Stop hand-maintaining huge enumerations when generators cover same contract; retain focused historical bug examples when they improve diagnosability.

CI: existing affected-owner resolver and protected merge queue only. Determine impacted obligations from actual dependency/read sets; use native runners/caches and exact tool identities; consolidate duplicate tests, separate fast local properties and native integration from required release checks; no universal full test invocation for unrelated changes, no new gate. Never skip necessary current protected checks. Actionlint warnings, repeated SQLite checks, Nextest and mutation integration use current Repo/Runtime Owner lanes. Measure queue wait and execution separately, full source and actual consumer coverage rather than count of steps.

## 8. Source classification is not Owner authority

The existing E01 decision remains binding: source regions classify real placement and verification routes, not semantic authority. Add or change a region only with current placement and consumer evidence. Do not grant a new Owner to Skills or knowledge catalogs, mechanically clear UNASSIGNED, or invent a catch-all region. UNKNOWN is preferable to an invented classification. Git preserves the original 2026-11-28 checkpoint.

## 9. Execution order, integration and exit

Work tracked in existing Host Work and Git/PR; no additional planning registry. Parallelize independent coherent debt categories, coordinate shared interfaces and merge against exact current main; if overlap, compose into existing owner candidate instead of competing PR. Stop nonessential expansion. Sequence: (A) whole-graph representation and baseline; (B) Windows bootstrap/Claim/Harness missing lawful terminal edges and single-writer cutover; (C) PG-only consumer migration and remove obsolete execution/path authorities; (D) test decomposition and upstream CI convergence may proceed independently where contracts stable; (E) verify source and deployed native effects then remove old routes and obsolete checks. Existing in-flight candidates reusable; no duplicate build/PR, no dependency on a central review meeting.

Acceptance per affected capability: required positive path + meaningful negative + relevant crash/replay/rollback witness, current protected CI, normal merge, actual installation if production changed, independent consumer observation; formal failures for affected core contract must be repaired and rerun, not bypassed. Test-only changes land normally without service restart. Explicit unknowns remain attached to exact scope, not universal blockers. Close the architecture debt program only after each required supported lifecycle is reachable and recoverable under its stated assumptions, legacy active control-plane writer retired, duplicate verified authorities removed, tests decomposed by consumer responsibilities, and actual relevant CI/production readback demonstrates improvements. Report actual reductions and remaining exceptions. No global new release gate, arbitrary line thresholds, or report-count metric.
