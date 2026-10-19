# SOXLUSDT — closed-Kline review event R1

**Owner:** Capital Markets (observation and trigger) → Harness (review-only proposal). The existing Temporal `ordivon.agent.continue` is Browserless Agent Automation-owned, **not a qualified native Finance worker**. Native Finance Agent binding, dispatch and notification remain HOLD. **No live order effects.**

## Currentness / SEE

At 2026-10-18T11:02:59Z a provider-native Binance USD-M official Kline query confirmed:

- Last two **completed** 4h closes: 92.28 and 92.10 USDT; later in-progress 4h values are not final.
- Most recent eight completed 4h candles: high 95.26 / low 86.73 USDT.
- Most recent two completed 4h candles: local high 92.92 / low 91.09 USDT.
- Last completed UTC daily bar (2026-10-17): close 92.54, high 95.26, low 86.73 USDT.
- Values describe historical ranges only. None is an automatically approved buy/sell/stop order. SOXL cash ETF is a different instrument and market clock.

## One narrow LEGO chain

`Binance official Kline GET -> normalize last two completed bars -> closed-price crossing -> deterministic eventId -> review-only wake proposal -> existing Temporal AgentContinueWorkflow (after an exact campaign binding)`.

Market data and private account GET do not grant order execution authority. The wake proposal emits a deterministic UUIDv7 `turnRequestId` compatible with the existing Harness continuation contract. Temporal admission/agent birth and trading execution are deliberately **not** performed by the producer scripts.

### Plan schema

The operator supplies one frozen JSON plan (no example numerical trade threshold is implicitly admitted):

```json
{
  "planId": "soxl-review-overhead-r1",
  "symbol": "SOXLUSDT",
  "interval": "4h",
  "direction": "ABOVE",
  "level": "REPLACE_WITH_REVIEWED_PRICE",
  "action": "WAKE_REVIEW",
  "maxAgeMs": 600000
}
```

`direction` is `ABOVE` or `BELOW`. The level is positive decimal. `maxAgeMs` controls how long after a candle closes the event may be considered fresh. The example level string is intentionally invalid and must be replaced after a human-reviewed plan decision. A live sell/buy action is not part of this contract.

### Run one read-only observation

Run from `domains/capital`, after the existing Network-v2 Finance readiness check:

```bash
/usr/local/libexec/network-v2/finance-ready binance-usdm 30
PYTHONPATH=src /root/external/binance-sdk-usdm/17.4.0/.venv/bin/python \
  scripts/check-binance-usdm-price-plan-r1 --plan /path/to/frozen-plan.json
```

If `standing=NO_EVENT`, stop. If `standing=WAKE_REVIEW`, feed the JSON to the existing Harness bridge:

```bash
python3 services/harness/scripts/finance_price_plan_wakeup.py \
  --event-json /path/to/verified-event.json
```

Bridge output is **a proposal**, not a Temporal admission receipt. Existing `services/harness/scripts/temporal_agent_automation_launch.py --operation continue` is the natural consumer *after* validating an already materialized campaign agent, writing the frozen prompt into a stable handoff file, and using the emitted UUIDv7 as `--turn-request-id`. Never silently create a new Agent campaign or auto-submit orders in this bridge.

### CHECK, SHIP, LEARN

- RED→GREEN tests: `domains/capital/tests/test_price_plan_events_r1.py`; `services/harness/tests/test_finance_price_plan_wakeup_r1.py`.
- Official real GET smoke: one SOXLUSDT 4h plan using a **demonstration** threshold returned `NO_EVENT` without a financial effect.
- Production gaps: refreshable signed account reality when awoken; SOXLUSDT USD-M WebSocket **continuous reconnect and 24h unattended health** (2026-10-18 new `/market/ws/` and `/market/stream` routes DID return mark events in a bounded live read-only probe; old `/ws/` timed out); one durable Agent campaign/session binding; Temporal exactly-once wake admission; operator notification delivery; a live Finance Executor **not yet proven ready**. No service is declared SHIPPED until those pass.
- If the feed is stale, a candle is incomplete/noncontiguous, or provider/client truth conflicts, emit no wake / no order, surface UNKNOWN.
- Temporal's durable workflow ID plus the exchange's authoritative execution reconciliation must remain distinct. This read-only market event ID cannot serve as order authorization.


## R14 — exact frozen-plan review boundary (2026-10-19)

The Capital event carries the frozen `maxAgeMs`, and Harness independently verifies the canonical plan digest, exact event kind/schema, aligned closed 4h/1d bar, positive finite prior/current closing prices, actual directional crossing and expiration **against the owner's plan age**. Boolean JSON timestamps/ages are rejected. A stale or tampered event cannot become a review proposal by merely claiming `standing=WAKE_REVIEW`.

**Evidence:** Red counterexamples covered stale (but not yet 4h-old) events, changed direction/price/plan values, wrong event kind and boolean timestamps. Following repair, Capital full non-Provider regression, Harness 1240-test non-node suite, Ruff, Capital registry and source projection all passed. A synthetic cross-module smoke proved offline fixture rejection and returned `dispatchEligible=false` for a deliberately source-labelled shape; such a label does not itself authenticate the live Binance provider.

**Still required:** Exact source-attested event provenance, owner-bound Finance Temporal worker/campaign, reviewed frozen numeric plan, verified user notification destination/receipt and exchange-specific post-wake read must each qualify independently. Neither the WebSocket health timer nor this proposal can place, amend, cancel or close an order.
