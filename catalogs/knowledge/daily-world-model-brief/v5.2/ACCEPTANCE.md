# v5.2 Acceptance / Promotion Gate

Current standing: **READY_FOR_INDEPENDENT_COLD_REVIEW — NOT CURRENT**.

## Mechanically/comparatively completed

- JSON Schema Draft 2020-12 schemas validate.
- ResearchPacket example validates.
- SNAPSHOT negative semantic probe rejects invented cross-edition `STRENGTHENED` state.
- Eight hard-gate set is exact and unique.
- ThreadSpec state/transition references are closed over declared states.
- Every ThreadSpec transition has at least one guard.
- Gulf thread is no longer hard-coded in the core contract.
- v5.1 long reference + market appendix + v5.2 package replay cleanly on the then-current canonical main base.
- **High-news non-blind replay:** retains rates/equity, China PMI and persistent-agent coverage while blocking the v5.1 false-statefulness behavior observed on the same day.
- **Low-news synthetic replay:** zero admitted stories/judgments is valid; optional sections are not manufactured.
- **Stale-clock replay:** newer shock prevents an older slow aggregate from being asserted as current truth; packet degrades to partial/unknown.
- **Source-conflict replay:** unresolved disagreement remains DISPUTED/UNKNOWN; no source-count voting or unjustified averaging.
- **RenderReceipt:** rendered output is structurally bound to IDs from the frozen ResearchPacket with `newResearchPerformed=false` and `unpacketizedAssertions=0`.

## Still required before promotion to CURRENT

1. **Independent/cold review:** at least one context that did not author the package must inspect the produced high-news and low-news briefs, packet/render receipts and failure behavior. Do not call a same-context self-check “blind”.
2. **Renderer prose fidelity:** RenderReceipt narrows the authority seam but cannot by itself prove every sentence contains no semantic assertion beyond the packet. Cold review must sample this explicitly.
3. **Automation bootstrap migration:** only after v5.2 is marked current should automation resolve the current package rather than pinning v5.1.
4. **Final currentness fence:** re-read canonical main immediately before promotion; replay the candidate if main moved.

## Promotion rule

Schema PASS is necessary, not sufficient. Promotion requires independent review to confirm that v5.2 reduces false statefulness and prompt/QA ritual without materially losing high-value coverage or introducing renderer drift.
