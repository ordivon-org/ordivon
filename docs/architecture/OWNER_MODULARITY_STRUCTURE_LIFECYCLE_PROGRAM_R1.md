# Ordivon 全仓存量现代化执行 Spec R5（2026-12-09）

> **当前执行范围**：重新核验本地源代码与远端主线，按实际责任对存量文件执行删除、合并、重命名、行为保持的内部重构和已知缺陷修补。**冻结无明确消费者的新增功能、重复测试/测试框架、新消费者线路及第二套治理/LEGO Registry/工作流；允许为已确认缺陷、迁移与关键不变量补足风险驱动验证。**此文件沿用唯一现有全仓 Program 入口，不新增独立框架。
>
> **历史 SourceCut（R3 基线，不是当前 main）**：本机 /root/projects/ordivon 的 main=93780417c71600873a0847f02c17d094f2416082（干净）；对照已 fetch origin/main=ef17d6879d12faa61fff3bb762b0d500d73c9113（2026-11-10），两者 **1 个本地独有提交 / 140 个远端新提交**。不得把本地主线误称远端权威、重置其独有改动或未经确认改其他 Agent 的工作树。实际代码 PR 以发起时最新远端 SourceCut 为准。
>
> **证据分级**：文件枚举/静态引用、代码行为、native verify、GitHub CI、MERGED、INSTALLED、CONSUMED 各有不同范围，UNKNOWN 不是 FALSE 也不是 PASS。

## 1. 目标和反目标

本项目只优化已经存在的系统：减少重复实现、过时配置/计划、无当前消费者的中间层、复杂且无必要的自研工具和错误的“当前权威”文本；保留能由真正自然 Owner/消费者说明必要性的责任。**不是**以删除行数、重命名数量或额外审计记录数量制造成绩。

形式化目标可以写成：在现有消费者可观察行为、权限与外部副作用不扩大约束下，最小化已有系统的维护复杂度、重复实现、跨边界变更和人/Agent 理解成本。没有测量的维护收益、性能变化、风险改善一律 UNKNOWN，不能凭主观编造百分比。

文件是审计单位，不是 LEGO。独立责任按 OL 选择实际性质所需的数学结构，不设置固定声明格式；没有证据时带来源/范围标明 UNKNOWN。历史回执、Git 存在、字面无引用分别都不能自动推出业务完成、当前部署或可删权限。

**正向允许**：DELETE / CONSOLIDATE / RENAME / MOVE / REFACTOR（行为保持）/ REPAIR 已知缺陷；优先复用既有测试与 Owner native verification；当已有测试不能区分真实反例与正确实现时，允许增加或替换最小充分的验证。**反向禁止**：无消费者的新能力、无根据扩大 API、重复测试/消费者链、新通用 Verifier、第二个源码/状态权威、没有真实收益的大爆炸重写。

## 2. 理论、工程与管理学基础

| 已成熟的范式 | 本次用途 | 不允许的外推 |
| --- | --- | --- |
| Parnas 信息隐藏、DDD bounded contexts、系统工程 | 以独立变化原因/职责/自然 Owner 划定模块，不按目录数拆分 | 相同路径前缀或大文件不是错误模块的证明 |
| Eppinger/Browning Design Structure Matrix | 由真实 import/call/config/readset 和共同变更形成稀疏图，定位循环/交叉耦合 | 相关性、同词/同名不当作消费者依赖 |
| Fowler Refactoring、代码异味 | 小步行为保持的内聚改进、消除 Middle Man/Speculative Generality/重复逻辑 | 仅根据行数、格式、命名或自动评分进行重写 |
| Nix GC Root、Git reachable objects | 真实根及当前可达依赖保留，消除可恢复且无消费者的临时载体 | 仅靠 git grep 零结果推断所有动态消费者不存在 |
| Lean Muda / Theory of Constraints / A3-PDCA | 从全系统维护瓶颈下手，停止无效任务循环和重复 PR | 自造审批流程、统一硬 WIP 数量或持续堆积计划 |
| Hoare/Assume-Guarantee/观察精化 | 现存公开契约和副作用不被新内部结构破坏 | DOC/MODEL 的结论升级为安装或领域业务证明 |

复用已有 Ordivon 思想型 Skills：recursive-lego-calculus（DELETE→REUSE→COMPOSE）、project-kernel-decomposition / systems-engineering（自然 Owner）、design-structure-matrix（结构耦合）、external-capability-evaluation（外部成熟替代）、compositional-contracts（仅真实形式化 seam）。执行按 Matt code-review **Standards×Spec** 两轴，ECC brownfield-retrospective / orch-refine-code 的逆向现状与行为保持，Superpowers writing-plans / verification-before-completion 的精确提交与当前命令。显式跳过这些外部模板中与存量优先和风险分级验证相冲突的选项。外部出处：martinfowler.com/books/refactoring.html、nixos.org/guides/nix-pills/11-garbage-collector.html、lean.org/lexicon-terms/theory-of-constraints/、docs.cloud.google.com/docs/cloud-approach-to-change。

## 3. 当前真实文件盘点及解释

在精确远端 SourceCut ef17d6879d12 上对 **全部 5,002 个 tracked paths** 做过机器清查：Python 1,460、JSON 1,315、Markdown 849、Rust 131、TypeScript 89、GDScript 86。主要 Owner 文件量：Harness 731，Media 553，Runtime 452，Artifact 425，Capital 399，Game 387，Workstation 265，Network 236，Security 162，Host 117，Gateway 107，Composition 86。

**事实边界**：已覆盖全部文件的 *机械枚举、类型、行数/大小、散列/精确重复候选*，不代表全部 5,002 个文件完成逐行语义审计，也没有证明所有动态消费者闭包。逐文件语义复核应从全仓批量语言原生分析与语义依赖图进入，按完整生命周期和依赖闭包切片；不设固定文件/行数批次。巨型文件按实际调用职责解剖，而非一看到行数就拆文件。全量明细可由 Git 重算，不要维护第二套 5,002 行注册表。

现有根源重点：
- C01 Git drift：本地 main 比远端少 140 个提交并多一个独有提交，必须先分清权威。
- C02 Distribution：30 个文件，现有 Workstation n8n 脚本确实消费 R7 fixture；**开放 PR #1950 已经覆盖其中 21 个旧文件**，复用它，绝不再开重叠 PR；其余可选外部探针需另判。
- C03 Harness research：research/README.md 是当前 owner research 恢复根，authority/CURRENT.json 有发布绑定；不能仅凭“Markdown 无 import”删整条历史链。
- C04 Harness run_continuity.py 3,186 行；Runtime runtime/tests.rs 10,788 行；Repo check_architecture_docs.py 2,524 行。三者都是高复杂度调查候选，**不是**已确认的代码缺陷或必须拆分的命令。
- C05 Harness browser-security 存在几组逐字节相同的历史 JSON；需辨别独立实验身份、冻结摘要和实际读集；未核实前不能仅靠哈希删除。
- C06 Media 大体积真实媒体资产有可能是用户交付或可复现素材，不以字节大为垃圾判断。
- C07 已有多个清理 PR（#1950、#1940、#1937、#1930 等），应先使用已提交的本地证明与自然 Owner，而不是按 Agent 数量复制代码。

## 4. 21 个自然 Owner（复用现有 owners.toml，不新建）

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

## 5. R5 目标架构：唯一事实、深模块和完整生产闭环（2026-12-09）

**当前用户优先级**：清偿早期不可达、非闭环、并行权威、旧架构和测试债务；本节取代此前按小文件批次推进的默认工作方式。只复用现有 Work、Owner、PG、MCP、CI、工具链和发布机制。以下是目标契约，不是已安装实现或新增运行时框架。

### 5.1 事实所有权及目标依赖结构

对每个事实 f、逻辑身份 k、代际 e 定义唯一可变事实权威 W(f,k,e)；它可以由同一事务契约下的多个进程/副本实现，但不能存在两个独立决定终态的写入者。静态来源、观测、授权和结果分别建模。

| 事实 | 目标权威 | 其他组件角色 |
| --- | --- | --- |
| Git source/candidate identity, merge | Git/GitHub native ref and merge transaction | Host/Gateway/CI projections bind exact cut |
| Principal, scoped capability grant, revocation | Existing Security/provider policy authority | Gateway/Runtime enforce actual authorization at effect boundary, no new grant registry |
| Workspace source identity, claims, Job, Attempt, reservation, Runtime Artifact, release intent | Runtime owning node/epoch, PG transaction and existing Workspace/Git authority | Gateway routes; Harness consumes exact observation; Host records semantic context |
| Process, filesystem, service effect | Native Linux/systemd or Windows/SCM/Job Object/Git provider with exact OS identity | Runtime reconciles physical evidence, not a second OS authority |
| Harness Run, provider call, tool step, continuity and domain progress | Harness PG and natural provider effect contract | Runtime execution evidence is input, not Harness domain completion |
| Work/Topic/Message/semantic continuity | Host PG | Other modules consume exact identity/revision, do not mirror writable Work |
| Release candidate, installed bytes, consumer acceptance | Git source/CI, native installer, actual domain consumer respectively | Retain distinct facts; no single PASS claims all of them |
| Domain outputs and business acceptance | Existing capability's natural consumer | Runtime success and Host acknowledgement do not substitute |

Logical Runtime semantics are shared; per-node physical execution and storage are legitimate partitions of authority, not competing authorities. Do not move all domain state into Runtime, merge all databases, flatten platform security, or create a central orchestrator. Gateway remains a projection/router, not a Job owner. Harness and Host retain genuinely different responsibilities. Use current owners.toml and dependency_contracts.toml, not a second owner map.

Path identity is not a bare string or host-wide global root. Reuse current Workspace/Universal path operations, existing typed ExecutionTarget/AuthorityContract and native Git/OS identity. Every path-related operation binds purpose, owner/node/epoch, allowed root, logical relative path and native object identity as required. Distinguish source path, target execution path, immutable artifact, host input and credential reference; no silent string rewrite or fallback to another root. Symlink/reparse/alias/volume and lifecycle races handled at native access boundary, not by independent duplicated predicates. Authorized path resolution is a partial operation with typed reason and lawful recovery; OS capability is not authorization. Parallel platform adapters may differ physically, but refine the same supported consumer contract.

### 5.2 Mathematical semantic kernel (reuse existing types and proofs)

Use typed transition systems per operation, not a new universal state enum. Model S as a constrained product of the actual domains (desired state, admission/commit, attempt, physical effect, delivery, recovery, reservation/claim, observed evidence); illegal combinations are excluded by invariants. Existing Runtime JobDesiredState, AttemptState, JobResolution, ReservationState, RuntimeReleaseDisposition and Harness Run/Provider/Tool types are the starting carriers. Replace misleading booleans internally with existing sum types or minimal domain types where necessary; keep wire compatibility only for actual consumers, derive projections from one source. A capability flag false means one concrete cause (unsupported, disabled by explicit policy, unconfigured, not installed, unavailable, unauthorized, not observed, or implementation missing) and never by itself a terminal workflow result. Unknown stays honest; carry partial evidence, identity, missing premise and existing lawful reconciliation action.

Category-theoretic interpretation: operations are typed morphisms between lawful states; identity/replay preserves exact logical identity, composition preserves contract preconditions and results. Use partial/relational transitions for failures and nondeterminism rather than pretending all effects are total functions. Adapter refinement maps from concrete Linux/Windows behaviors into common abstract traces must preserve each supported operation and observable outcome. Compare the two routes via commuting diagrams under explicit environmental assumptions; never infer correctness merely from a diagram. Domain ownership and interface composition preserve local information hiding; no category-theory runtime library required.

Type-theoretic interpretation: use sum types for alternatives, product types for genuinely independent facts, refinement/newtypes for identity and generation, exhaustive matches for required operations. Represent proof/evidence obligations where already supported by the language and owner; invalid state combinations should be unrepresentable or rejected at the canonical transaction. Do not create unbounded typestate generic frameworks, or duplicate DB constraints in arbitrary layers. Homotopy/type-equivalence inspiration: internal implementations may differ but should be interchangeable under specified observable trace equivalence. Use actual simulation/bisimulation or contextual refinement as appropriate, not claim a mathematical homotopy equivalence without a constructed proof. For intended bug repair, preserve behavior outside the corrected contract, not the old bug.

### 5.3 Full-repository analysis and dependency matrix

Every architecture iteration starts from one exact Git source cut, current installed capabilities and open PR/write sets. Full tracked-file inventory is a batch operation, not a manual 15-file/2,000-line cap. Parse all supported language/config files with installed native tools and report unsupported/generated/binary/history separately. Maintain no new persistent scanner/registry; reuse existing tools/repo inventories, Owner/CI maps, AST/native compiler/index outputs, Git history and Runtime/Host receipts.

Build a sparse directed multi-relation DSM on existing file/module/symbol/operation/consumer identities. Distinct edge classes: import/reference, call/data flow, durable write/read, path resolution, configuration/feature, build/release, test fixture/verification, physical effect/evidence, authorization, wait/recovery. Matrix A[i,j] means i requires j for the specified relation; never merge weak lexical hints into proven semantic edges. Retain source location and analysis scope. Use SCC condensation, forward and reverse reachability, dependency closures, fan-in/out, co-change, interface exposure, dominators/cuts and change amplification to find complete repair slices. Static import SCC is only a candidate; wait-for SCC without an enabled lawful exit is a lifecycle defect under the relevant assumptions. Cross-language/dynamic/external edges remain explicit gaps until native index or actual consumer trace qualifies them. No '100% semantic' claim from syntax roots, regex or file counts.

For each required supported operation model transition relation T, initial set I, legal success G, settled failure/denial F, outstanding obligations O, prohibited effects B and environmental premises E. Compute R=Reach_T(I), C=Reach_T^reverse(G union F), trap=R\C; inspect closed SCCs. Check existence of legitimate positive success separately from ability to fail. For each legitimate request class under E require a path to its success and recovery from applicable outstanding states to a correctly settled outcome. A legal rejection is not a positive success witness. Conditional liveness under stated fairness must rule out infinite no-progress cycles; EF terminal is not AF terminal. Unavailable external inputs are not promised to materialize: classify the missing premise, use bounded observation/reconciliation, then an honest failure/unsupported or externally pending outcome with a real recovery route. Do not conflate missing evidence, solver timeout and UNSAT. Safety prohibits B, duplicate effects, stale-generation completion and resource release before exact quiescence/never-dispatched evidence. Crash/restart/lost-response/partial-commit/cancel races must preserve durable identity and recovery. Use model checking plus source refinement/native witnesses; no claim all arbitrary programs decidable.

Complex systems view: use coupled feedback loops and causal cut sets rather than counting isolated symptoms. Fix the causal producer of bad state, not each consumer's flag. A complete cut includes writer, durable transaction, provider, projection, all real consumers, error/recovery paths and old version retirement. Changes to independent cuts may run concurrently; mutually coupled SCCs are one integration unit, not independent competing PRs.

### 5.4 Core lifecycle contracts and decomposition targets

| Lifecycle | Required end-to-end behavior | Candidate module boundaries (within existing owner) |
| --- | --- | --- |
| Workspace | open/identity/read/mutate/admit/claim/release/close; lost-response and crash recovery; no orphaned owner or stale path | identity/path; Git IO; claim/lease transaction; close/recovery; native filesystem adapter |
| Job/Attempt | admit -> dispatch -> observe -> settle; cancellation pre/post-dispatch, no-future-spawn/OS stop, lost result, reservation release | request/identity; admission/scheduler; native runner; reconciliation; terminal/delivery projection |
| Release | exact build artifact/manifest -> authorized install -> service startup -> native consumer readback -> durable deployed/rollback/not-committed/reconciliation | release intent/replay; candidate qualification; native installer; receipt/reconciliation; read-only projection |
| Harness | Run birth -> provider/tool claim -> effect -> observation -> progress/terminal -> claim release; recovery by exact identity | Run contract/transition; provider/tool continuity; durable store; Runtime port; consumer/projection |
| Gateway | authenticated routing/discovery -> owner call -> response or typed uncertainty -> correct owner readback | route/auth mapping; transport; owner observation; wire projection; no duplicate effect authority |
| Host | stable Work/Topic/Message identity -> transactional append/update -> resume/reconnect/ACK -> coherent consumer readback | domain transaction; cursor/read model; receipt/identity; external continuity |
| Agent task / domain delivery | Host continuity -> original Harness Run -> native Tool/Provider intent and observation -> independent domain acceptance -> Host durable readback; preserve identity across reconnect | existing Host/Harness/domain ports, no second workflow executor |
| Claim | reserve -> held -> original Run terminal and required independently received output plus all-issued native no-future-spawn evidence -> authenticated finalization -> release; lost response reconciles original Claim | existing Claim transaction, original recipient and native evidence producers |
| Artifact | produce -> bind digest/source -> validate -> deliver -> actual consumer acceptance -> retain/restore or retire | content identity, delivery receipt and retention, not Job exit as delivery |
| Git/CI | exact source -> applicable native checks -> existing protected merge queue -> merged source -> install if required; cancellation request is not terminal | existing Git/CI provider, no separate release authority |
| Resource reclamation | admit/hold -> native effect -> settle -> reclaim when consumer and retention conditions qualify -> read back physical effect | existing scheduler, lifecycle and native filesystem manager |

These boundaries are hypotheses to validate against existing source and real interfaces, not a demand to create a new class or file for each row. Deep module = small stable public interface hides cohesive complexity, internal details local, no cross-module reach into private state, independently testable contract. Prefer reuse of existing domain modules, private helpers and typed ports; remove pass-through layers with no independent responsibility. Split giant suites and production units by contract, lifecycle phase, shared fixture lifetime and change reason. No arbitrary LOC target; measure public surface, dependency edges/SCCs, affected tests, co-change and conceptual load, and actual line/complexity reduction when deleting old code.

### 5.5 SQLite retirement and independent native bootstrap

The retirement target is the obsolete Runtime/Harness **control-plane** SQLite authority, not GeoPackage, external application databases or archived user data. Freeze all new features and ordinary maintenance on the legacy execution/writer stack. Before retirement, trace all remaining actual imports, Rust features, packaging, service entrypoints, CLI consumers, fixtures, test selectors, backup/restore and migration readers; do not retain an old stack solely because its own historical tests reference it.

Order: (a) complete the PG native lifecycle and replacement tools, particularly Windows PG-to-PG upgrade/rollback independent of the new in-service release interface; use existing authorized elevated maintenance capability and actual operator/provider path where applicable, never self-grant or bypass; (b) migrate production consumers and neutral contracts/fixtures to PG/shared domain types; (c) verify data-preserving migration, fencing of old writers, actual consumer and rollback/restore; (d) detach legacy-only archived conversion/readers from normal PG execution/build/CI/release, retaining only demonstrably necessary isolated migration functionality; (e) delete retired control-plane writer/runner/features, obsolete adapters/tests/CI/docs after no remaining legitimate dependency and qualified recovery; preserve durable archive and Git history. Do not fix obsolete test failures merely to keep the obsolete runtime alive; do fix still-used migration or current behavior. Old/new dual authority is not a steady-state solution. An independent operator bootstrap must not require the yet-uninstalled release API. After bootstrap, qualify the existing native release.apply/get consumer and rollback path, rather than retain a second installer authority. Recover original held jobs and claims by exact identity without replaying an uncertain effect. Missing implementation/configuration with an authorized route is engineering debt; genuine missing authorization remains a scoped external premise, not a workaround.

### 5.6 Testing as an evolvable architecture

Tests are consumer contracts and discriminating oracles, not an alternative specification of internal implementation. Split Runtime runtime/tests.rs, MCP pg_vertical.rs, deploy_reclaim.py, universal/tests.rs, integration_tests.rs and oversized Harness/Composition/CI suites along actual lifecycle/contract boundaries using existing fixtures and native discovery; prioritize current PG paths, not reorganization of soon-to-be-deleted legacy-only suites. Move storage-neutral fixtures out of legacy test modules; test modules must not supply hidden production authority or be cross-suite dependency roots. Keep native PG/OS and fault witnesses independent from the model. Separate pure properties, state machine, native integration, external/deployed acceptance; share fixtures only for the same contract/lifetime.

For every retained or new test identify property, consumer and distinct failure oracle. Replace manually enumerated cases with mature generator/property/model-based testing where it expresses the same property: Hypothesis RuleBasedStateMachine, Rust proptest, existing TLC/Quint/Kani/CrossHair as appropriate. Keep minimal human-authored counterexamples and indispensable boundary/fault tests; don't handwrite hundreds of cases for an automatic generator. Test both invariance to semantics-preserving changes (rename, reorder where order irrelevant, comments, internal replacement) and rejection of actual semantic faults. Use cargo-mutants with Nextest where applicable; report tested/killed/survived/unviable/timeout separately, never confuse generated candidates or equivalent mutants with coverage. Preserve test identity or explicitly map retired/combined obligations; prove semantic coverage, not arbitrary original test-count equality. Do not assert source string, fixed internal symbol/order/count, exact implementation layout or historical PASS unless it is itself a real public/compatibility contract. Use native parser/compiler, generated contract or runtime behavior instead. Type/schema constraint tests must validate actual consumer and legitimate acceptance, not deny-all. Remove redundant tests when same property and failure oracle are covered; retain independent physical witnesses. No new custom test DSL, generic fixture registry or test-runner layer.

### 5.7 Reuse native tools and simplify CI

| Obligation | First choice (existing/native) | Actual closure |
| --- | --- | --- |
| Full source syntax / structure | Git batch, native Python AST, rust-analyzer, ast-grep/Tree-sitter, PowerShell Parser, native JSON/TOML/YAML/SQL tools | exact coverage and diagnostics; unresolved formats explicit |
| Symbols/types/import/call graph | rust-analyzer/SCIP, Ruff graph, existing Python/TS compiler/indexers and Cargo feature graph, existing owner map | resolved edges versus dynamic/unresolved; no hand-maintained all-repo graph |
| Type/contract | compiler/Clippy, current schemas, existing PG constraint/transaction | actual positive/negative consumer |
| Properties/mutation | Hypothesis/proptest, cargo-mutants, pytest/Nextest | generated reproducible cases and real outcomes, not tool installation |
| Reachability/refinement | TLC/Kani/Lean/Z3/CrossHair/Verus as current owner supports | explicit assumptions, counterexample, implementation witness |
| CI/build | actionlint/ShellCheck, native mise/uv/Cargo/Nextest/GitHub checks | current exact candidate and actual workflow invocation |
| Native effect | existing PG scratch fixture, OS-native runner/installer, real consumer | physical and semantic receipt, safe cleanup |

Do not require every tool on every change. Preserve Cargo doctest coverage, native ignored-test profiles, and required platform-specific witnesses when replacing ordinary test runners. Reuse installed version/lock and existing authoritative owner task; if tool not connected, replace the overlapping custom check or plug into the relevant existing task, not create a parallel gate. Use native test discovery/sharding/artifact reuse, no custom scheduling duplication. Normal PG CI should validate actual supported PG feature/OS closure; legacy-only migration checks must not block unrelated PG releases once disconnected. Use affected-owner dependency closure (including reverse dependencies of shared contracts) and full baseline at appropriate integration/merge cut; dedup same command/readset on same identity, retain distinct OS, feature and physical consumer obligations. Reuse existing merge queue, don't bypass required checks; optimize real queue/build duplication by measurement, not disabling protections. Existing GitHub CI, local runtime verification and production native readback are separate evidence. Eliminate stale historical checks and self-referential readiness after actual consumer qualification.

## 6. Execution DAG and release acceptance (replace checklist ceremony)

| Wave | Real work | Exit criterion |
| --- | --- | --- |
| W0 — integrated baseline | Freeze exact main; reuse full source graph/owner map and peer candidates; classify current deployed roots, active/writable authorities, paths, state transitions, tests and CI. | Every tracked path classified or explicit unsupported/unknown; complete selected lifecycle cuts, existing write-set reconciliation. No separate registry. |
| W1 — P0 production closure | Windows independent native PG upgrade/rollback, stuck cancel/close/claim recovery; Linux/Windows release receipt/observation; finish legal path not merely report capability false. | actual authorized platform success, crash/cancel/rollback/recovery and consumer readback; no duplicate effects or unsafe release. |
| W2 — one authority | Complete per-fact owner/path/execution contracts; converge redundant control-plane implementations and projections; integrate PG consumer fixture migration. | native consumer equivalence, one authority per identity/epoch, no stale path/terminal decisions, no new parallel registry. |
| W3 — retire | Move only required historical read/migration out of normal PG path, cut obsolete feature/build/service/test edges, remove legacy source after data/rollback/consumer witness. | old control-plane writer absent from supported runtime/build/release; no current consumer dependence; archive/restore qualified. |
| W4 — deepen modules/test architecture | Refactor giant current suites and implementation modules by contract/SCC, use generated property/model tests and native mutation; replace brittle text/fixed incidental oracles, remove duplicates. | public contract preserved (except intended fix), dependency/coupling reduction and appropriate consumer+mutation evidence; actual reduction of obsolete complexity. |
| W5 — CI convergence | Native runners and installed mature tools replace custom/double checks, resolve actual queue/release loops. | exact required CI and consumer coverage with measured less duplicate work, no unrelated historical gates. |
| W6 — integrated production | compose qualified branches, verify cross-owner core product traces and exact installed versions, finish outstanding existing work. | current main/CI, native install and domain consumer evidence, closed or explicitly non-supported/externally pending obligations; no new P0 regression. |

The wave DAG is dependency ordering, not a serial committee: independent qualified cuts, including W4/W5 repairs that unblock W1–W3, proceed immediately. Reuse current Owner tasks/PRs, choose one write set for overlapping SCCs, no peer votes or new global gate. No duplicate architecture documentation/test framework. Do not wait for full-repo theoretical completeness to land an independent fully qualified improvement.

Acceptance for each affected legitimate supported operation: (1) one authoritative fact/identity and actual entry/consumer; (2) positive reachability, correct negative safety, crash/loss/cancel/recovery closure, no new unresolved required path; (3) source-grounded model/refinement or real counterexample/implementation regression appropriate to risk; (4) native consumer and relevant existing CI pass on exact candidate; (5) normal merge and, for product changes, actual installed version and independent consumer readback; (6) deletion/retirement removes obsolete dependency and physical writers without losing legitimate data/consumer. Proven unreachable required behavior blocks affected candidate until fixed; unobserved coverage remains scoped UNKNOWN, not PASS and not a global blocker. Do not add approval steps. Metrics are evidence, not gate quotas: required-operation closure, reachable traps, unresolved authority conflicts, old writer/build/test edges, interface/DSM coupling, redundant checks, native execution/queue cost and actual consumer completion. Test count, reports, PR count and formal statements alone are not success.

R5 baseline evidence is stored in the existing Host Work work:ordivon:anti-ceremony-state-machine-repair:20261209 and Git. Host #42599, #42614, #42618, #42624, #42626, #42629 and subsequent Owner updates are observations, not permanent test constants. The 7b1b0da4 cut has 6,076 paths, 1,924 Python AST and 435 Rust parse witnesses; Ruff graph 3,302 edges; cargo-mutants 8,216 generated candidates. Peer #42626 has native Rust type analysis with remaining unknowns. These are partial semantic coverage, not whole-system proof. Current PR3291 is the existing Harness fixture/PG migration integration path; use latest head and native consumer results, not a duplicate donor PR. Current Windows release remains incomplete in actual observed deployment. This Spec sets target structure and executable acceptance obligations; all production migrations and complete semantic graph remain work, not accomplished facts.

## 7. 历史协作及真实执行（R4 及以前）

已在现有 Space 的 Continuous Maintenance Topic 发布全仓工作避碰请求（seq25886）和 Distribution 30 文件专项交叉审核（seq25908）；同行有效反例必须依据当下 Git SHA 与自然 Owner 读集，不得以自述 PASS 代替。已执行 Distribution 原生 mise run verify：退出 0（Runtime Job job-01a1c172-0787-70ed-b16f-1caf4910f7ec）。

**下一批具体任务**：1）自然 Repo Owner 收敛本地与远端 SourceCut 边界；2）优先审查已开放 #1950/#1940 等减法 PR，避免重复实施；3）Distribution 剩余无生产消费的探针及其唯一内部依赖评审，必要时删现役树；4）Harness 对 run_continuity.py 和已发布 research 根做维护切片；5）Runtime/Repo 对大聚合实现先查误置责任再做内部重构；6）停止增加与现有 Owner、Build/CI/Runtime/Host 重复的自研层。

**本 Spec 退出条件**：本轮存量切片由原生源码和 GitHub PR 承担后，本文件只保留当前的 Owner 导航与必要工程约束，历史逐波次叙事仍可从 Git 历史恢复。不能永久维持一个与 Host Work、Git、Runtime 平行的维护看板。

## 8. 2026-11-28 architecture entropy execution checkpoint

**Truth role:** this section is a bounded execution journal and task projection, not a second source/Owner/runtime authority. The 2026-11-10 SourceCut above remains the historical starting checkpoint. This slice started from remote `main=f582de27d72eadbb9656f4810815c7a1dfd2ab5c`; the slice started from `f582de27d72eadbb9656f4810815c7a1dfd2ab5c` and was replay-qualified onto `7d785552786a75bc5fdcfaf61b3d2110f4b3ba83`; the source candidate immediately before this checkpoint record is `b59eec5b6bf2be8b2747d9dede0765fa4125f191`. Exact Git, `tools/repo/owners.toml`, real consumers and native verification remain authoritative for their respective claims.

The current user goal explicitly requires behavior baselines and machine-enforceable anti-regression checks. That supersedes the 2026-11-10 blanket freeze on adding tests only where an existing architecture invariant otherwise has no canonical gate coverage; it does **not** admit a new test framework, registry or consumer line.

### Progress

- Exact source census on the current line: 5,909 tracked paths. Before this slice, exhaustive source classification reported 385 unassigned paths. The stacked candidate reports 248: 63 canonical project Skill paths and 74 knowledge-catalog paths now have source-only classifications without gaining Owner/proof/execution authority.
- `486ea9c0cab` classifies canonical `.agents/skills/` source while preserving the normative `recursive-lego-calculus` boundary; existing `affected_owners.py` still routes project-Skill changes to the real `skills` verifier.
- `2306afa5f3e` replaces a stale ambiguity test that depended on an incidental production duplicate with an isolated exact-Git fixture. Clean `f582de2` reproduced the old test failure, so this is a main-baseline repair rather than a regression caused by the source-map change.
- `b0f9c48cb7a` adds the existing `PythonStaticConsumerFrontierTests` class to canonical `repo:ci`; 20 selected exhaustive-coverage tests passed in the local gate slice.
- `b59eec5b6bf` classifies the S5-deployed `catalogs/knowledge/` placement as non-authoritative source; all 74 paths move out of UNASSIGNED while the existing `composition` consumer remains the affected-owner verifier.
- Focused acceptance: `FullCoverageTests` 14/14 PASS, `test_affected_owners` 46/46 PASS, full `test_exhaustive_coverage` 85/85 PASS before the knowledge-map commit, and exact-cut classification assertions PASS. Full root `mise run repo:ci` is separately required on the final landing candidate.

### Bounded decision E01 — source classification is not Owner authority

**Decision:** use `[[source_regions]]` only when current source placement and a real consumer/verification route are independently established, while keeping semantic Owner authority unchanged. Preserve distinct regions when semantics differ materially (for example normative Recursive LEGO calculus versus advisory/domain Skill content).

**Rejected alternatives:** registering `.agents/skills/` or `catalogs/knowledge/` as new Owners would create false authority; one catch-all repository region would erase meaningful semantic boundaries; mechanically classifying every UNASSIGNED path would optimize a metric instead of architecture. A historical branch containing broader source-region proposals was independently checked and is **not an ancestor of current main**, so it is not acceptance evidence.

**Consumers/falsifiers:** `.agents/skills/` changes are consumed by the current Skills verifier; `catalogs/knowledge/` is consumed by the current Composition projection. Reclassify or remove a region if current placement, consumer routing or semantic role changes. `UNKNOWN`/UNASSIGNED remains preferable to an invented classification.

### Current optimization task pool

| Priority | Candidate | Current evidence / next action | Standing |
| --- | --- | --- | --- |
| P0 | Publish this closed repo-mechanics slice | Rebase/read back latest remote main, run final `mise run repo:ci`, independent diff review, then use existing GitHub PR/Merge Queue | EXECUTING |
| P1 | Remaining 248 unassigned source paths | 114 `docs/`, 89 `studies/`, 17 `profiles/`, 12 `.github/`, 5 `catalogs/data-products/`, 2 `tests/`, and root mechanics. Determine current semantic/source ownership from real consumers before any classification; do not bulk-clear the metric | OPEN / EVIDENCE REQUIRED |
| P1 | Dense physical cells | Existing exhaustive scan flags 38 dense cells; highest include Harness tests/evidence/scripts, Capital tests, Artifact tests and Host/Gateway tests. Inspect responsibility/call graph before any split; LOC/file count alone is not a defect | OPEN / REVIEW |
| P1 | Plan declaration gaps | Existing scan flags 8 cells across Media, Artifact, Gateway, Runtime, Harness, Network, Security and Game. Resolve only against current natural Owner plan/consumer contracts | OPEN / REVIEW |
| P1 | Repo mechanics overlap | Open PR #2997 overlaps `mise.toml` / `test_exhaustive_coverage.py` while consolidating SQL/integration lanes, and #3018 overlaps `mise.toml` for TLA toolchain selection; semantic review found distinct responsibilities. #3015 remained file-disjoint. Re-fetch all before landing | OPEN / RECHECK |
| P2 | Existing R04–R12 owner-local debts above | Continue the already-listed natural-Owner backlog instead of creating a second task registry | REUSE EXISTING TASKS |

This checkpoint should be updated or retired as the exact source changes. It must not become a permanent parallel maintenance database; Git commits, current Owner contracts, native verification and provider read-back remain the durable execution facts.
