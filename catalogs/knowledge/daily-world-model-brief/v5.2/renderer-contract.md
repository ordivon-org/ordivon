# Human Renderer Contract v5.2

Input: one frozen ResearchPacket that passed the hard verifier or is explicitly marked DEGRADED.

## Authority boundary

The renderer may compress, order, explain and translate the packet into natural Chinese.

It MUST NOT add:
- a new factual claim;
- a new source;
- a new current number;
- a new causal explanation;
- a new ThreadState transition;
- a new forecast/likelihood;
- a prior-state comparison absent from the packet.

A material addition requires ResearchPacket revision and re-verification.

After rendering, retain a machine-only `RenderReceipt` that binds the output to the ResearchPacket edition and enumerates the evidence/claim/judgment/news IDs actually used. `newResearchPerformed` must be false and `unpacketizedAssertions` must be zero for a normal PASS. The receipt narrows the authority seam; it does not replace cold review of prose fidelity.

## Default shape

### 01 今日5分钟
5–7 compact items, readable in about 60–90 seconds.

### 02 Core
STATEFUL: `今天真正改变判断的3–5件事`.
SNAPSHOT: `今天最重要的3–5个新事实与机制`.
DEGRADED: only what evidence supports; fewer items is acceptable.

### 03 今天留下的3–5个判断
Specific, bounded, conditional and falsifiable. Omit likelihood where no calibrated probabilistic assertion is needed.

### 04 接下来要盯什么
Only future catalysts/measurements capable of changing a judgment; use Asia/Shanghai time when concrete schedules are relevant.

## Optional section library

Instantiate only when admitted information gain exists:
- 世界雷达
- AI/Agent
- 研究
- 产业链/约束迁移
- 市场在交易什么
- 慢变量
- 异常信号
- 仍待确认

## Human label whitelist

Default labels allowed in prose:
- 【已确认】
- 【部分确认】
- 【存在争议】
- 【未知】

Internal enums such as `STRENGTHENING`, `PARTIALLY_OBSERVED`, lifecycle values and schema field names normally remain hidden.

## Style

High-quality international newsroom + rigorous research memo + personal briefing.
Natural Chinese, short paragraphs, clear numbers/times, compact tables only when they reduce cognitive load.
Avoid audit-log feel, database dumps, jargon stacking, sensationalism and repeated caveat boilerplate.

If no material change exists, say so briefly rather than manufacturing sections.