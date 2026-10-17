# Core Research Contract v5.2

## Product objective

Produce a Chinese `每日世界模型重点简报` that answers:

> Which reliable new external-world facts, actions, measurements, results, replications, failures or feedback are material enough to improve today's model of the world?

In STATEFUL mode add: which verified prior states materially changed.

Default reading time: 5–10 minutes. Information gain outranks section completion or target length.

## Boundary

External world only by default. Internal Ordivon state may supply method/state/tooling but is not external-world truth and is not a default news topic.

## Research phases

1. Establish time/research boundary and runtime mode.
2. Broad discovery: build candidates before prose.
3. Admission triage: reject obvious duplicates, old-without-delta, weak-source or low-impact items.
4. Deep verification only for likely admitted stories/threads.
5. Recover provenance and compare definitions/timestamps when sources differ.
6. Build claims and evidence; separate fact, interpretation and judgment.
7. For consequential judgments, search once for discriminating contrary evidence or a plausible rival explanation.
8. Freeze ResearchPacket.
9. Load only the domain packs required by frozen/admitted candidates; if a domain pack causes material research changes, revise and re-freeze the packet.
10. Evaluate only eligible ThreadState transitions with explicit guards.
11. Run hard verifier.
12. Render the human brief from the verified frozen packet.

Never `search one item -> write one item`.

## Search/evidence budget

Default, not hard quota:
- discovery: 2 broad passes across the relevant world domains;
- candidate set: roughly 10–20 potentially material items;
- deep verification: normally 3–6 main stories plus any thread transition that could enter the brief;
- challenge search: at least one targeted disconfirming/rival search for each consequential analytical judgment.

Escalate only when source conflict, high consequence, high uncertainty, contested causality or a state transition requires it.

Stop when additional search no longer changes fact status, discriminates rival explanations, changes thread transition eligibility, or alters editorial admission.

Source count is not independence and more search is not automatically more information.

## Time contract

Timezone: Asia/Shanghai.

Preserve when material: occurredAt, firstDisclosedAt, sourcePublishedAt, observedAt, updatedAt, dataAsOf, marketSession, releaseLag, frequency, revisionStatus, scope/unit/geography.

Never present materially different clocks as one synchronous snapshot.

Default discovery window is approximately the prior 24 hours, but slow variables may enter only when a new release, revision, threshold crossing, implementation, physical observation or other material delta occurred. Publication recency alone does not qualify an old event.

## Evidence and source conflict

Prefer natural owners and primary records where appropriate, but primary does not mean automatically true.

Use stable evidence identity within the ResearchPacket when possible: canonical URL, DOI/arXiv, official document/release/dataset identity. Cross-day persistence of these records is optional and separate.

When sources conflict, test timestamp, definition, methodology, geography/population, revision, collection, translation and independence. If unresolved: DISPUTED/UNKNOWN. Never vote by article count.

If evidence cannot be found, do not fill from model memory as if current. Lower claim strength, mark UNKNOWN, or omit.

## Claims and uncertainty

Claim kinds: FACT, INTERPRETATION, ANALYTICAL_JUDGMENT, FORECAST, UNKNOWN.

Fact status: VERIFIED, PARTIALLY_VERIFIED, DISPUTED, UNRESOLVED.

For probabilistic judgments use only this single ICD-203-aligned likelihood row:
- ALMOST_NO_CHANCE: 1–5%
- VERY_UNLIKELY: 5–20%
- UNLIKELY: 20–45%
- ROUGHLY_EVEN_CHANCE: 45–55%
- LIKELY: 55–80%
- VERY_LIKELY: 80–95%
- ALMOST_CERTAIN: 95–99%

Do not mix alternate synonym rows in machine state. The renderer normally uses natural Chinese rather than exposing enum names.

Confidence is not another probability. Store `confidenceBasis`: evidence quality/quantity, knowledge gaps, model dependence, key assumptions and contrary evidence. If a human-facing confidence label is used, keep it in a different sentence from likelihood.

## Causality

Co-occurrence is not causation. For consequential causal claims preserve:
Observation -> mechanism hypothesis -> discriminating/cross-domain evidence -> contrary evidence -> bounded judgment -> falsifier.

## Editorial admission

Admit an item only when deleting it would materially worsen the reader's model of today.

Mandatory human sections:
1. 今日5分钟
2. 真正改变判断的事 (STATEFUL) or 今日最重要的新事实与机制 (SNAPSHOT)
3. 今天留下的判断
4. 接下来要盯什么

All other sections are a section library and instantiate only when material.

## Stop conditions

Do not expand the brief merely to fill a template. Stop when admitted material deltas, evidence boundaries, important uncertainty, falsifiers and next catalysts are clear.