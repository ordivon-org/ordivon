# Daily World-Model Brief v5.2 — Executable Protocol Package

Status: CANDIDATE
Date: 2026-09-30
Supersedes for execution: `catalogs/knowledge/lessons/daily-world-model-brief-protocol-v5.1.md`

v5.1 remains a method/reference specification. v5.2 turns that specification into a bounded execution package instead of one monolithic prompt.

## Architecture

1. `bootstrap-contract.md` — discover the current protocol and state owner; fail over honestly.
2. `core-contract.md` — small invariant research contract.
3. `runtime-modes.md` — STATEFUL / SNAPSHOT / DEGRADED admission and forbidden claims.
4. `schemas/research-packet.schema.json` — machine research intermediate.
5. `schemas/thread-state.schema.json` — stateful thread carrier.
6. `domain-packs/` — load only when the day's candidates require them.
7. `thread-specs/` — durable thread definitions and guarded transitions; no live state is hard-coded here.
8. `hard-verifier.md` — eight auditable gates, not a 22-item self-attestation ritual.
9. `renderer-contract.md` — human brief generated only from the frozen ResearchPacket.
10. `examples/` — positive and negative rendering anchors.
11. `validate_packet.py` — reusable schema + semantic ResearchPacket validator; rejects false SNAPSHOT deltas.
12. `ACCEPTANCE.md` — explicit promotion matrix; schema PASS alone cannot promote the protocol.

## Execution graph

`Bootstrap -> Mode Admission -> Discovery -> Candidate Set -> Evidence/Claims -> ResearchPacket Freeze -> Relevant Domain Packs -> Thread Transition Evaluation -> Hard Verifier -> Human Renderer -> Optional Persistence`

The renderer MUST NOT silently add new facts, sources, causal claims, state changes or forecasts after ResearchPacket freeze. A material research change requires a new packet/revision and re-verification.

## Authority

- External-world truth comes from external evidence, not Ordivon internals.
- Protocol source/currentness comes from the local current protocol owner when available.
- Prior state comes only from a verified prior edition/thread-state owner.
- No prior state -> no cross-edition delta language.
- Persistence is optional and cannot be treated as truth.

## External standards adopted

- ODNI ICD 203: distinguish information, assumptions and judgments; express uncertainty consistently; use one likelihood term row rather than custom mixed vocabulary.
- JSON Schema Draft 2020-12: structural contract for ResearchPacket and ThreadState.
- State-machine discipline inspired by W3C SCXML: transitions require explicit source, target and guards; a state label without guarded transition semantics is not a state machine.

## Compatibility

The v5.1 candidate is intentionally not deleted. It is the migration source and long-form rationale. v5.2 should become current only after same-day replay/blind comparison and failure-mode acceptance.