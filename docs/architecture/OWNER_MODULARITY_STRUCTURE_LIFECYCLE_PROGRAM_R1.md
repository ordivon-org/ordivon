# Ordivon 全仓架构债务清算与语义收敛 Spec R5（2026-12-09）

**Standing：目标架构和迁移验收规范，不是当前部署事实。** 唯一既有全仓 Program 入口；继承 Composition Architecture、Owner Dependency Boundary、Testing Upstream Adoption、AGENTS.md 和现有 Host Work。R5 优先于下方 R4 历史执行约束中可能阻止修复真实缺失接口、恢复、正向验证、旧实现退役的措辞。无消费者的新功能与治理扩张仍冻结。用户要求先整体设计再实施；禁止逐缺陷复制中间层、审批器、发布器、测试框架或第二注册表。当前 source anchor 8dc7b18dee8ef814c3f8af1c426ffe542efc88c2；基线与安装证据分开。

## R5.1 系统的目标语义和深模块

保留 Host、Harness、Runtime 三核心；Gateway 是默认公共协议腰部、路由及可重建投影。自然 Owner 不等于排他执行人或审批权威。Host 拥有 Work/Topic/Message、协作和连续性；Harness 拥有 Run/模型/Tool 意图与结果、认知状态；Runtime 拥有 Workspace/Job/Attempt/资源预留、物理执行证据和 Runtime Artifact；Platform 拥有节点、安装、网络和原生维护效果；Domain/Study 拥有实际业务/科研完成；Gateway、日志、CI、目录与缓存不得反向发明这些事实。GitHub 拥有检查/合并事实，原生 OS/DB/Provider 拥有物理/外部事实，现有 Security 拥有授权决策。对每个事实身份及 epoch 仅有一个有效写入权威，多个观察者和平台适配器不构成多个业务权威。独立 PG schema/数据库与 Owner lockfile 保持，不为统一而合库。

控制面持久化目标 PG-only，SQLite 历史控制面在消费者迁移完成后从现役源码、正常构建、发布、恢复和测试退役；GeoPackage 等独立文件格式不在此范围。Linux/Windows 共享 Job/Attempt/Workspace/Artifact 生命周期和合法迁移契约、同一语义内核与 PG 模型；差异限于原生启动、停止、文件身份/权限、资源、安装和恢复适配。禁止 legacy 或平台适配另写同一状态。Harness Rust/Python 迁移按 Run 身份、epoch、明确写者切换及真实读者精化完成，不能双写，不能仅以 probe crate 成功宣称主实现切换。路径身份由所属节点/Workspace/版本的 native 文件系统和源权威解析；路径展示、别名、缓存不具有另一个写入权威。跨节点传输使用既有 Artifact/内容身份，禁止将字符串路径或历史 locator 当当前同一对象。

深模块不是按行数制造薄包装：每模块一个稳定行为边界，隐藏内部状态、事务、重试、解析和平台差异，公共接口只暴露必要能力。Runtime 按 admission/identity、workspace/source、job-attempt/runner、cancel/reconcile、artifact/delivery、resource/claim、release/restore 分解；Harness 按 run/continuity、provider、tool、cognition、settlement/recovery 分解；Host 按 work、conversation、attention、relations、持久化/恢复；Gateway 按 discovery、route、delegation、transport/projection；其他现有21 Owner 见 R4 表并服从相同规律。候选是语义责任不是强制新增目录；先复用已经存在的深模块，删除转发层，只有实际切口才提取。优先拆大型测试和巨型高耦合函数，迁移 fixtures 至真正共享的最小行为边界，禁止测试套件间导入实现专用 fixture 或用遗留实现当新产品 oracle。保持真实消费者的 public contract，不固定内部文件名、数量、顺序、历史工具版本或任意 LOC 上限。

## R5.2 形式语义：状态、类型、范畴、等价与依赖

对每个核心身份定义状态空间 S、合法初态 I、带守卫且带效果的关系 T、待履行义务 O、合格终态 G、环境 E 和真实观察者 c。所有可达未结义务状态必须具有合法退出路径：Reach_T(I) ∩ O ⊆ Pre*_T(G)。有限图中用可达性、逆向可达性、SCC、封闭底部 SCC 及反例检验；存在路径不等于所有公平路径最终完成。对承诺进度的真实环境进一步验证 O leads-to G（明确公平性、有限故障、外部响应等假设），重试/等待必须有可观察退出、取消或确切恢复动作。持久不确定性用明确证据、重连读取和后续退出而非盲重放；外部不可控永久失败允许安全失败终态，义务仍未结不得冒充完成。

类型论用于实现：Tagged sum/enum 代替互相矛盾的布尔值；principal、Run/Job/Attempt、epoch、source identity、receipt 等在所属边界保持类型区分；特定构造器和事务只从合法前态产生下一态。独立的 effect disposition / execution resolution / resource reservation / domain acceptance 不合成一个 success。权限区分真实 Denied、Disabled、Unsupported、NotConfigured、TemporarilyBlocked、Unknown、Ready；每个承诺支持的核心功能存在已授权成功路径和恢复路径；不是将拒绝条件改为 true。用现有类型、Schema、PG 唯一键、CAS、事务和原生 fence 建立不变量，避免第二套验证器。

范畴论仅作为可验证的组合约束：对象为契约化状态/接口，态射为合法操作及效果；组合需满足前后条件，identity/replay 与组合在约定观察等价下成立。平台/存储/传输实现到公共语义的精化映射 F 应保留合法迁移、终态、资源义务和可观测效果；跨 Owner 的方形图（直接 owner 操作→owner 观察 与 Gateway 调用→Gateway 投影）应在同一身份/权限/epoch 上交换，失败及未知也要保持。并非所有真实操作都可逆；同伦论/HoTT 的等价思想用于受限重构与路径等价，允许不同内部执行轨迹在指定观察者下等价，不能从名称相似推出等价、不能把不可逆外部效果假设为路径逆。分别证明行为保持切片的 Obs_c(Traces(P'))=Obs_c(Traces(P)) 与缺陷修复切片的目标契约精化/正向反例消除。仅在可验证的局部定理使用 Lean/SMT 等，不新建范畴或类型理论运行时。

构造多关系 DSM M_k[i,j]：import/type、call、build、config/path、read/write、effect、deployment、test/evidence、historical 分开；边附 source cut、真实 locator、方向、作用和证据级别，未知单列，不把所有边合成无类型图。用布尔乘法/传递闭包定位影响域，Graphviz SCC/原生依赖图识别循环，反向消费者闭包确定退休条件；模块内部循环与跨权威循环区别处理。通过割边/接口收敛、迁移消费者、事务唯一化消除有害 SCC；不是见循环即删除。源分析全仓一次可重算，语言原生解析/类型/Cargo/TS/Python import 与调用数据、配置/脚本、动态加载、实际运行时观察交叉核对；未解析、宏、生成代码、动态/外部调用保持未知，不宣称完整语义。现有 owners.toml、dependency_contracts.toml、check_owner_boundaries.py、Git、Ruff、ast-grep、Tree-sitter、rust-analyzer 等为来源，不新建持久图数据库。

复杂系统方法：分析正反馈（重复缺陷→重复防御→更长 CI→更多过期候选→更多兼容层）及真实瓶颈，先断开产生债务的因果链，再处理余债。以同一完整生命周期/权威为迁移单元，相关改变共同验证；独立闭环并行推进。不按固定文件数、报告数或测试数分配任务。控制在途相互冲突的变更，减少未集成 donor 和过期 CI；保留正常原生队列，不复制调度器。用反例集、变更影响域、独立消费者、实际资源及待结义务检验进化，不编造复杂度下降百分比。

## R5.3 必须闭合的跨组件生命周期（规范，不是现役状态枚举）

| 生命周期 | 合法主路径/恢复 | 真实退出条件 |
| --- | --- | --- |
| Agent 任务 | Host continuity → Harness Run → 原生 Tool/Provider 意图与回执 → Domain 接受 → Host 持久化；断线恢复原身份 | 真实 Domain acceptance、Host 可回读；Run 完成不等于任务完成 |
| Job/Attempt | admit → dispatch fence → native handoff → observe/reconcile → terminal → resource settle；未派发取消禁止未来派发，已派发等待真实终止；未知结果独立 | 同一 Job/Attempt 的 native terminal、无重复派发、合法 reservation 结算 |
| Workspace/Claim | open → claim/reserve → 使用 → Domain/全部已发行 Attempt 与未来派发封闭 → release → close；丢响应按原身份恢复 | Claim 原生事务 readback、无持有者和未结义务、符合保留/消费者契约 |
| Provider/Tool | durable intent → admit → observed effect/unknown → reconcile → settle/replay | 真实外部回执或合格失败；禁止以传输失败重放未知副作用 |
| Artifact | produce → bind digest/source → validate → deliver → consumer accept → retention/restore | 内容与交付证据独立可读；退出不靠 Job success |
| 发布 | exact source/build → native authorized install → loaded version/health/consumer → receipt；失败恢复/回滚并回读 | 安装 bytes/版本、真实消费者、可恢复；断线查原 release identity |
| Windows 引导升级 | 现有独立授权维护入口 → PG-to-PG native installer/rollback → release.apply/get 接通 → 历史挂起 Job 恢复 | 不以待安装的 API 为前置；无绕过授权；真实原生升级及回滚和 reservation 释放 |
| 备份/迁移/退休 | 源封闭、身份和消费者迁移 → 真实可恢复备份 → 切换单写者 → 撤除旧入口/构建/测试 | 现役路径仅 PG；历史唯一数据可恢复；不维护双活 |
| Git/CI | exact candidate → affected native verification → existing checks/merge queue → merged → install（如需要） | 同 SHA 及 merge group 实际完成；取消请求不等于取消终态 |
| 资源回收 | demand/admit/hold → physical effect → settle → reclaim → native readback | 实际物理收益和消费者仍可用；不能以标记或报告替代 |

真正授权不足由真实 principal/OS/DB 边界决定；已有授权的提升/维护入口可用于原本职责，缺少实现须补必要接口，不依赖新增接口来引导首次安装。不要将工具声明或 Host 身份视为授权，不绕过原生安全约束。真实拒绝、故障、资源不足不需要虚假消灭，但每个受控阻塞都应具有明确原因与支持的恢复/终止出口。

## R5.4 验证架构：按契约重构测试而不是保护现状

现有 Testing Upstream Adoption 指南继续适用。先删除无独特消费者/风险价值的重复或旧实现测试，再迁移、拆解并用成熟原生工具替代手写重复枚举。稳定协议常量、精确数学结果和冻结历史快照可以固定断言；现役工具集、路径、实现结构和历史状态不可被任意锁死。用语义正例、反例、合法演进正例、变异与故障恢复检验 oracle，不能只证明拒绝。将例子抽象为属性、状态机、差分、变形及真实消费者验收；属性生成不替代最少真实集成测试。禁止自制测试发现器、全套通用矩阵引擎和用测试数量当成绩。

Rust 按生命周期/责任拆 runtime/tests.rs、pg_vertical.rs 等，复用现有模块测试、fixture、proptest、Nextest 的发现/筛选/并行/隔离、Kani；PG/native OS 需要真实集成和受控故障，非默认真实平台不得冒充验证。Python 拆巨型 Harness、repo、Composition suites，复用 pytest fixtures/parametrize、Hypothesis RuleBasedStateMachine、CrossHair、Ruff；TypeScript 复用原生 tsc、既有 runner、fast-check/Playwright（仅对应消费者）。用 cargo-mutants 等成熟变异器在有意义的核心契约上执行，存活变异按等价、未覆盖、弱 oracle 分类，不追求虚假100%。TLC/Quint/SMT/Lean 对实际状态/组合性质；保留反例、模型边界和实现精化。CI 使用已有 Owner task 与 GitHub DAG，去除实际重复验证、无效旧栈和无消费历史检测；相同读集/工具/环境的证据才可复用，保留当前安全和必要 merge_group 检查；不另建 gate 或人工签字链。

## R5.5 迁移顺序与验收（真实依赖，不是全部串行）

A：固定当前 Git source/installed/consumer 三视图，复用全量解析、DSM、现有 Owner 与 PR 证据；本 Spec 给出目标及优先依赖，图按真实代码重算，不因本 Spec 未合并暂停已合格修复。

B：P0 闭合 Runtime PG 原生 release/restore/backup/cancel/claim，Windows bootstrap 及真实旧任务恢复；同时 Host/Harness/Gateway 的跨边界恢复和真实授权成功路径。不先删仍在提供独特职责的旧组件，也不永久保留；缺口修补为删除旧栈的必要迁移成本。

C：迁移真实旧控制面消费者、Harness 测试公共 fixture/行为到 PG、Rust/Python 每身份唯一写者；PG 原生 operator 替代旧 SQLite operator-tools 后，关闭旧二进制、features、写路径及正常 verify/release 的 legacy 依赖。用实际 Git/Cargo/CI/安装/消费者证明旧入口不再必要，旧历史可在 Git/合格档案恢复；无须在现役源码继续维护遗留执行器和测试。旧数据不因源代码退休被直接销毁。

D：按 DSM 与行为切口分解巨型实现/测试、消除循环权威与重复语义；独立切片可与 B/C 并行，不能改变同一在途 PR 写集；优先合并已验证 donor 到现有主线，正常 CI 及原生 release 合格即上线。减少手写检查，接入已装上游测试工具，淘汰重复/历史固定断言。

E：回读当前 main、PG-only 构建、原生 Linux/Windows 安装、消费者端到端及故障回放；全仓重算剩余可达性、依赖、写者、旧栈入口与测试发现。所有承诺核心成功路径拥有正向见证、合法失败/恢复、已结义务；不能用局部补丁/测试数替代全链路。任何新增回归归入同一完整生命周期的根因，而不是新建独立框架。退出是实际债务闭合，不是清单全部打勾。当前缺失的实现/外部证据必须显式记录而非终止整个计划。

## R5.6 当前已证据化基线及后续复算

- Host #42614/#42626/#42630 与 Work rev54：约6075–6076 跟踪路径（各自精确 source cut），Python AST 1923/1923 或1924/1924，Ruff/ast-grep 原生解析和 Rust 分析已实际运行。不同版本/筛选统计不可直接比较。
- 本席 job-01a25ac4-cfa2-71ab-87e7-6d02b268b999 在 c7a79fb3ae72f1ac07ead53544d3c26bccb52ecc 上：Ruff native Python graph 1925 vertices / 3294 internal import edges / 20 cross path-root edges / 9 root pairs；Graphviz sccmap 2 nontrivial SCC。job-01a25ac6-46b1-70d2-8614-af077aa26529 定位 Capital 两文件循环及 Game research 两文件循环，未证明有害，未完成跨语言调用图。
- Cargo metadata native 成功：Runtime legacy-runtime → transactional-runtime → rusqlite，operator-tools 亦依赖旧引擎，PG 为 default；Harness Rust core/pg/b-loop-probe 三 crate。#42606 当前 normal release verify 仍执行旧引擎测试；#42630 PR3291 已实际快进到 c7a79fb3，PG 33 PASS/2 subtests/2明确skip，未合并，未完整退休。测试分解 donor c8c459e3 297收集身份/152函数AST一致、91/91迁移前后通过，尚待集成。
- 形式示例（非代码证明）：同一 job-01a25ac6... Z3 对 7 状态人工抽象、有界6步逆向存在性检查，broken StopRequested/Blocked 不能通向 Released；target StopRequested/DeliveryUnknown 能通向 Released，Blocked 从目标合法初态不可达。不能推断安装 Runtime 已满足此模型，真实合法阻塞需单独建模且包含合格退出。
- 仍欠：完整跨语言类型/调用/动态效果图、真实全链路模型与实现精化、PG-only 旧执行及测试删除、Windows native install/rollback 与悬挂取消、Claim 终结、所有 CI/部署回读。由已有 Work/Owner 接续，无新任务注册表。证据应存现有 Host/Git/Runtime Artifact；旧 R4 的历史数据保留为历史而非新的阻塞条件。

---

## R4 历史执行背景（2026-11-26；与 R5 冲突时以 R5 为准）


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

**事实边界**：已覆盖全部文件的 *机械枚举、类型、行数/大小、散列/精确重复候选*，不代表全部 5,002 个文件完成逐行语义审计，也没有证明所有动态消费者闭包。逐文件语义复核应当在有限切片中深入开展，通常约 15 个文件或 2,000 行一组；巨型文件按实际调用职责解剖，而非一看到行数就拆文件。全量明细可由 Git 重算，不要维护第二套 5,002 行注册表。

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

## 5. 完整执行 DAG（存量专用）

| Task | 既有入口和动作 | 退出条件 |
| --- | --- | --- |
| T0 固定权威 | Git root / origin/main / owners.toml / AGENTS.md / GitHub PR 文件清单 / 当前 Host Space | 0 次无依据覆盖本地独有提交，0 次触碰他人 Worktree；对开放 PR 逐路径避碰 |
| T1 逐文件机械审计 | git ls-files -z，文件类型、大小、哈希、符号链接、生成/历史分类、显式/动态入口风险 | 全部当前跟踪文件枚举，可重算；不建持久第二数据库 |
| T2 语义切片深审 | 根入口→真实责任→现有代码/配置/CLI/Service/验证→自然 Owner；使用 DSM/Parnas/Fowler | 改动候选给出明确职责与代码/证据路径，不以名称/大小猜测死代码 |
| T3 Space 交叉审计 | 使用既有 Whole-System Optimization Space，Matt Standards×Spec、ECC brownfield 及 Superpowers 当前验证 | 每个实质候选明确理论、保守性、表面化、表征、成熟替代、真实引用、SourceCut 与反例；Space 不是审批权威 |
| T4 存量执行 | 只对不与活跃 PR 重叠的切片进行 DELETE/MERGE/REFACTOR/修补，尽量利用语言、Git、现有成熟工具 | 无无依据增量或重复验证；必要的回归/属性验证进入现有 Owner gate，旧实现实物退出而不是只写新 README |
| T5 原生验证 | 直接运行已有 owner:verify、必要的风险驱动验证、编译/格式检查、受影响 repo:ci 与 Git 差量检查 | 限定实际测试/命令退出码，任何未运行状态明确 UNKNOWN |
| T6 真实发布与退役 | GitHub PR、原生必需检查/merge queue、Git Main 读回、必要时 Owner 安装态核对 | SOURCE/CI/MERGED/INSTALLED/CONSUMED 分级，临时工作树和审计本身不永久扩张 |

T1 已完成上述 R3 历史 SourceCut 的机械清单；T2 后续按 Owner 分片并行，T3 不得成为所有模块必须同步等待的中央委员会。已有成熟提交直接复用并按需独立审计；缺少一项边界证据只阻断该项相关删除，不能自动冻结全部工作。

### T4–T6 的风险分级验证（GCA R1/R2）

| 风险或义务 | 逻辑验证单元 | 既有能力及验收 |
| --- | --- | --- |
| 模块依赖、Schema、类型和权威边界 | Architecture fitness function | 既有 Owner 边界、类型及 Schema 检查；不以文件数代替职责 |
| 纯算子、转换、代数性质 | Property / differential / metamorphic | 复用 proptest、fast-check、Hypothesis 或已有原生测试；证明反例、等价或不变量，不重复示例 |
| 状态、并发、取消与恢复 | Model / stateful / fault injection | 现有状态机和 PG/OS/Owner 原生夹具；关键错误必须可被观测，模型结论不替代实现精化 |
| 跨 Owner 迁移、发布、真实消费者 | Contract / native integration / consumer acceptance | 实际受影响的原生 gate、精确 Git SHA 和 merge_group 必需检查；真实安装与消费者验收另行绑定 |

新增或替换测试须说明独特风险、当前缺口和反例或负控制；已有等价覆盖则复用或归并。保留必要的回归证据和有意义的冗余。优先把历史故障转化为属性、状态约束或可执行架构规则，而不是扩大无信息价值的测试集。定向 mutation 可以检验重要测试是否真的区分错误实现，但不得冒充全局 mutation score。依赖采用 Owner 现有生态、兼容范围及必要 lockfile；验证当前稳定版本和迁移兼容性，不为追新引入第二套框架。

证据复用以原有 evidence-validity、实际读集、SourceCut、环境和消费者约束为边界；变更只使受影响证据失效。没有有效证据的义务保持 UNKNOWN；不得用旧 CI、其他 Agent 的完成声明或部分测试通过替代真实验收。受保护发布仍需当前 merge_group 的真实必需检查，不因复用旧证明而跳过。

外部机制参考：[Evolutionary Architecture fitness functions](https://evolutionaryarchitecture.com/precis.html)、[Hypothesis stateful testing](https://hypothesis.readthedocs.io/en/latest/stateful.html)、[GitHub merge queue](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/configuring-pull-request-merges/managing-a-merge-queue)。不要求所有 Owner 引入所有候选工具。

## 6. 每个候选必经的十维交叉核验

1. **真实目标**：所删/改的责任对人类或产品究竟产生什么既有价值？
2. **理论严格性**：Hoare、A/G、观察精化、可达性等所援引定理的假设是否满足？
3. **R2.1 合法性**：是否将文件、Job 或测试冒充独立 LEGO，是否将 UNKNOWN 伪装成 FALSE？
4. **Matt/ECC/Superpowers**：双轴审查、基线重建和新鲜验证是执行过还是只被引用？
5. **过度保守**：是否因抽象“可能有人用”永久保留垃圾，是否自造多余门禁？
6. **表面工作**：是否只修改名字、字数、行数，而未减少真正的重复权威或维护成本？
7. **问题表征**：此对象是现役代码、研究记录、生成缓存、可复现资产、依赖关系还是无价值桥接？
8. **成熟替代**：语言生态、Git、OS、PG、当前 Owner 或外部顶级项目有没有现成方案？
9. **消费者和避碰**：是否真实引用、动态加载或外部消费？有没有现存 PR、并行 Agent、唯一不可恢复字节？
10. **动作与反例**：精确 source path、单一可执行下一步、已有 native command、负面证据和 GO/REVISE/NO-GO 是什么？

裁决类别：KEEP、DELETE、MERGE、REFACTOR、REPAIR、HOLD(reason,scope,evidence)。历史 Git 证据留在 Git；无需每个文件单独写一份十一坐标证明或建立计划数据库。

## 7. 当前协作及真实执行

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
