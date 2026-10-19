---
name: finance-order-lifecycle-knowledge
description: Reference existing financial order lifecycle and FIX cancel/fill races without authorizing venue actions. Use for conceptual analysis and review; route real Binance USD-M state to capital-reconcile and official signed provider reads.
compatibility: Read-only financial domain knowledge; no broker access, scripts or external effects.
metadata:
  source-authority: JoelLewis/finance_skills@5c498eacf7057e31238c4c5a8012a1afe9ec7c8a
  intake-standing: verified-knowledge-only
---

# Financial Order Lifecycle — Reference Skill

Read the **exact pinned upstream** `references/order-lifecycle.md` and its worked `references/examples.md` for FIX order states, delayed acknowledgment, pending cancel/replace, partial fills and ClOrdID chains.

## Ordivon boundary

This is domain knowledge, **not** a live execution or an order-state truth source. Cross-check all general FIX terminology against the actual venue and user's exact instrument and account mode. The Binance USD-M exchange-specific regular orders, Algo orders, positionSide and fill reconciliation are owned by the official Binance SDK and existing Capital Trading / capital-reconcile circuits, not by these documents.

- Require exchange-confirmed effects; ambiguous submission, missing fills or cancel races stay UNKNOWN.
- Do not infer order cancellation from a pending-cancel instruction or a model decision.
- Do not submit, amend, cancel or close any live exchange order, discover credentials, or modify finance authorization.
- Source lock and MIT attribution are in `source.lock.json` and `LICENSE`.
- A no live exchange order rule applies throughout this package.
