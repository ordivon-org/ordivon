# SOXLUSDT — reuse GitHub trading components, not a new bot (R1, 2026-10-18)

**CURRENTNESS.** This is a live observation-and-integration qualification at the current Ordivon source cut. Market prices/positions are time-bound observations, not durable product specifications. No live trading, authenticated user-stream subscription, permission change, or provider order has occurred.

**OBJECTIVE.** Compose a minimal existing chain for `BINANCE/USD-M/SOXLUSDT` (`TRADIFI_PERPETUAL`, underlying type `EQUITY`):

`Official Binance market WS + REST fallback → existing Capital closed-Kline plan → immutable event → existing Temporal → Harness/DeepSeek → actual account/order GET → existing qualified execution owner (FUTURE)`.

No independent generic trading scheduler, private Binance REST SDK wrapper, model-every-tick agent, or original WebSocket bot is justified. Framework reuse precedes new bot code.

## SEE — upstream owner selection

| Candidate | Actual upstream capability | Decision |
| --- | --- | --- |
| [NautilusTrader](https://github.com/nautechsystems/nautilus_trader) | Event-driven data/backtesting/execution, USD-M and explicitly equity/TradFi perpetual contract mapping, order/position reconciliation, simulated execution. Local **v2.0.0rc4** is already materialized at `/root/external/nautilus-trader/2.0.0rc4`, with Ordivon source-owned qualification scripts. Official [Binance integration](https://nautilustrader.io/docs/latest/integrations/binance/). | **REUSE** as the single preferred *future broker/strategy-adapter candidate*. Existing pinned candidate remains `SHADOW_QUALIFICATION_ONLY`; its availability does not grant broker connectivity, secret access, or execution. |
| [Cryptofeed](https://github.com/bmoscon/cryptofeed) | Independent public exchange market-data subscriptions, Binance Futures and candles; current project drops REST execution functionality in its 3.x stream. | HOLD as optional drop-in **public feed** if Binance official SDK plus existing Network-v2 cannot sustain events; do not deploy a second observer by default. |
| [Hummingbot](https://github.com/hummingbot/hummingbot) | Binance perpetual connector and paper trading, but significantly more strategy/bot scaffolding than one pre-agreed position plan. Its [issue #8213](https://github.com/hummingbot/hummingbot/issues/8213) isolated the retired Futures WS URL in 2026. | **NOT ADMITTED** for this small bounded Finance task; use its public bug evidence, not an unnecessary second trading engine. |
| [Freqtrade](https://github.com/freqtrade/freqtrade) | Futures/dry-run/strategies, general crypto symbols; needs independent verification for TradFi equity perpetual and its native product mapping. | NOT ADMITTED before upstream compatibility proof; avoid duplication. |

The existing Nautilus `v2.0.0rc4` is older than the official [v2.0.0rc7, 2026-10-15](https://nautilustrader.io/open-source/). Do **not** overwrite the pinned source-qualified rc4 environment or guess rc7 feature compatibility. A new source cut must be qualified independently if upgrading.

## F1 — Binance USD-M post-April-2026 WebSocket correction

Official Binance [2026-03-06 announcement](https://www.binance.com/en/support/announcement/detail/ebf9b0aa9eca4ff3804eef6fb09ba32a) confirms the legacy `wss://fstream.binance.com/ws/...` family was retired **2026-04-23**.

Live diagnostic via Ordivon Network-v2 Finance `http://127.0.0.1:19289` and the existing `NetworkV2ProxyClientConnection`, captured **2026-10-18 13:03:55 UTC**:

| Path under `fstream.binance.com` | Observation |
| --- | --- |
| `/ws/soxlusdt@markPrice@1s` | Established but **no message** within bounded timeout |
| `/market/ws/soxlusdt@markPrice@1s` | **PASS** event `markPriceUpdate`, `SOXLUSDT`, mark `92.30000000` |
| `/market/stream?streams=soxlusdt@markPrice@1s` | **PASS** same symbol and mark in combined-stream envelope |
| `/market/ws/btcusdt@markPrice@1s` | **PASS** BTCUSDT control |

These results prove one real new-endpoint receipt, **NOT** 24/7 reconnect, settled account stream, or actual permanent Bot delivery. Config `domains/capital/config/binance_usdm_equity_perp_provider.json.networkV2` now records the correct raw/combined base endpoints and marks the old root forbidden. REST remains the fallback if stale.

Binance USD-M exchangeInfo query found `SOXLUSDT` `TRADING`, `TRADIFI_PERPETUAL`, `underlyingType=EQUITY`, margin asset `USDT`, tick `0.01000`, lot step `0.01`, minimum notional 5 USDT. These values must be refreshed for order sizing; venue trading rules, not user-assumed equity ETF trading schedule, are authoritative.

## F2 — existing Nautilus nonlive qualification (no new bot)

Existing qualification `domains/capital/tools/nautilus_rc4/check-candidate` verified pinned release `2.0.0rc4` against the local lock file and SHA-256 commitment; `brokerConnectivityAllowed=false`, `brokerCredentialsAllowed=false`, `externalFinancialWritesAllowed=false`.

Existing `check-crypto-execution-lane` proved only original Binance and OKX **SPOT** public data; it was not evidence for SOXLUSDT. Extended existing `check-demo-execution-configs` to **construct without network or API keys**:

- `BinanceInstrumentProviderConfig(load_all=False, load_ids=["SOXLUSDT-PERP.BINANCE"])`;
- `BinanceDataClientConfig(product_type=USD_M, environment=LIVE, ...)` purely as a data configuration;
- `BinanceExecutionClientConfig(product_type=USD_M, environment=DEMO, ...)` as a **candidate**, not a deployed execution client.

These constructor checks prove only the configured schema and library API accept the product selection. They **do not** prove that locally pinned rc4 has loaded the real `TRADIFI_PERPETUAL` equity instrument from exchangeInfo or that its live order integration supports the venue's new Algo semantics. A live production claim still needs separate owner-native market-data and reconciling order qualifications.

## CHECK / qualifying frontier

- Provider tests: closed-loop RED → GREEN for required new WS bases and existing Nautilus USD-M/TradFi non-live candidate outputs.
- Existing official USD-M SDK public Kline GET, old vs new WebSocket differential, and read-only Binance exchangeInfo are separately observed.
- No vendor credentials passed to Nautilus, no bot or new daemon started, and no Finance Executor service started. Current installed `ordivon-finance-executor` is **OKX REST-backed** (`OkxRestExecutor`), not an admitted Binance USD-M executor. It remains inactive. Do not redirect Binance orders to it.
- Any older Host Work marked `abandoned` stays archived under the one-day lifecycle policy. Work can continue as a bounded source qualification without creating another long-lived coordination controller.

## NEXT / minimal remaining work

1. **Public feed owner:** use Binance's verified new endpoint in a provider-supported Nautilus feed or existing Network-v2 ingress. Confirm a 24-hour bounded run, reconnect, ping/pong, stale-data alert and REST fallback. Do not write a second general Bot.
2. **Instrument owner:** qualify the real SOXLUSDT `TRADIFI_PERPETUAL` instrument mapping in a source-checked Nautilus version. Promote its adapter only when the exact actual venue product is supported; update rc4 → newer qualified release in a **separate isolated candidate** if required.
3. **Harness/Temporal owner:** join the already-validated event ID to a persistent existing Agent campaign, with exact session binding, one wake per candle and a real notice delivery receipt. Existing transient Temporal→Harness→DeepSeek no-effect smoke has passed, but is not a deployed Worker.
4. **Execution owner:** implement/expose one actual **Binance USD-M** order execution and authoritative reconciliation capability through mature Nautilus/official SDK, qualify Demo first, then frozen order identity and a live non-matching *test only when separately admitted*. Do not mark the existing OKX-only executor as Binance-capable. Binance native conditional/algo orders are a different endpoint and must be read separately.
5. **Independent reviewer:** falsify stale/closed candle and double-event assumptions; verify no double exchange effect after lost response, actual live position/standard+Algo order readbacks, margin mode/leverage, and currency precision. An Agent's decision is never itself an order-admission proof.

**CURRENT STANDING:** New Binance USD-M public WS route **PASS one-shot**; Nautilus existing nonlive candidate **PASS construction**, no live bot installed; recurring monitor, account reconciliation-at-wake and automated order execution **UNQUALIFIED**.


---

## R2 independent LEGO audit / PRE-SELECTION REPORT — 2026-10-18

**Status: NO BOT SELECTED.** The R1 table's “Nautilus preferred” was an exploratory candidate preference, **not** an admission, recommendation to change account settings, or authorization to deploy. The final selection explicitly requires owner discussion after this report. Freqtrade, Hummingbot, NautilusTrader and a minimal official-SDK-only composition remain comparison options.

### Problem framing (Ordivon Recursive LEGO / Matt / ECC)

One existing real Binance **USD-M SOXLUSDT TRADIFI_PERPETUAL** position, one simple closed-4h-candle trading plan, no continuous model calls, and no duplicate execution. Current account state and venue semantics are the authority, not the Bot's default assumptions. Prefer `DELETE-CUSTOM → REUSE → COMPOSE`, with independent counterexamples and no new perpetual Controller/Work.

| LEGO | Input → output | Current local/fresh standing |
| --- | --- | --- |
| Instrument | Binance official `exchangeInfo` → exact SOXLUSDT Equity Perpetual + trading filters | **PASS provider native + Nautilus rc4 real public load**: one `PerpetualContract` named `SOXLUSDT-PERP.BINANCE`, asset class `EQUITY`, size precision 2, price precision 5. Owner-native Runtime job `job-01a14fb2-0c7f-7011-b2e3-c4223efc635e`; no secrets or orders. |
| Account | Signed GET current position mode/multi-assets/position | **PASS, current private read** job `job-01a14fb4-58b6-7ff1-bf29-6983a86ce0ed`: `dualSidePosition=true` (HEDGE), `multiAssetsMode=true`, existing `SOXLUSDT LONG 4.18 @90`; observed mark 90.32380158, liq reference 72.60267618; standard open orders zero **at snapshot**. `externalFinancialWriteAttempted=false`. This snapshot does not establish current Algo conditional-order state. |
| Futures candidate conditions | Provider/account mode → admissibility | **Freqtrade account mode BLOCKED FOR THIS ACCOUNT**: official Binance Futures instructions require One-way position mode; single-asset except specified BNFCR multi-asset setup, which still requires One-way. Changing the owner's account mode to fit a Bot is **not** an approved repair. |
| HEDGE support in existing candidate | Pinned NautilusTrader 2.0.0rc4 → nonlive config | **PASS constructor only**: `BinanceExecutionClientConfig(product_type=USD_M, environment=DEMO, oms_type=HEDGING, use_position_ids=True)`, no API keys, no network. RED/GREEN added to existing `check-demo-execution-configs` + test. This does **not** qualify live position or conditional-order reconciliation. |
| Hummingbot upstream code | Binance futures connector → product/position capability | **PARTIAL SOURCE**: Hummingbot master `binance_perpetual_derivative.py` recognizes HEDGE `positionSide` in regular order actions and user `ACCOUNT_UPDATE`. Its candles feed WSS_URL is now `.../market/stream`; issue #8213 was **closed June 2, 2026**, so R1's bug finding is historical, not a current disqualification. No verified SOXL TradFi contract/admission or live order reconciliation. |
| Exchange public streams | Binance new `/market/ws` or `/market/stream` → SOXL marks | **PASS ONE-SHOT** prior Runtime job `job-01a14f1c-36fa-7771-9fec-b934d94e77de`. Need unattended reconnect/stale detection and Binance private order stream before auto-execution claims. |
| Network-v2 composition | Both Binance REST and WS via one external Bot config | **BROKEN ASSUMPTION**: separate local proxies `:19287` (REST) and `:19289` (WS) work only for their own authorities. Cross-route probe job `job-01a14fb3-68a5-76c1-b81b-a425ab980ca2` returned curl exit 35 on foreign host. Pinned Nautilus data config exposes one `proxy_url` for both protocols; therefore a full single-client data feed has **not** been qualified. Reuse the already-working separated Ordivon official SDK + Network-v2 adapters for comparison; do not add a new proxy service before selection. |
| Closed-candle signal | Official Binance Kline → deterministic plan event | **PASS** source R1, no real order effect. |
| Wake/Agent | Event → Temporal workflow → no-tool Harness/DeepSeek | **PASS temporary smoke**, not permanent worker/notification. Previous Host evidence documents single historical Temporal-to-Harness run and dedup behavior. |
| External order execution | Reviewed plan → real venue order/receipt | **NOT QUALIFIED**: current `production-authorization.json` remains `BLOCK_NOT_GRANTED` with `externalFinancialWriteAllowed=false`; installed Finance Executor is OKX-oriented and inactive. No actual Binance SOXL order attempted. |

### Cross-candidate pre-selection table

| Candidate | Real SOXL public instrument loaded | Works with current HEDGE + multi-assets account | New futures WS verified | Existing manual LONG + native Algo order reconciliation | Integration cost / selection status |
| --- | --- | --- | --- | --- | --- |
| **NautilusTrader 2.0.0rc4** | **PASS** real provider read | HEDGE config **PASS**, multiassets & live existing-position reconciliation **UNKNOWN** | Binance native WS+single proxy **UNKNOWN** (local split route is a seam) | **UNKNOWN**, inspect rc4 actual behavior; newer upstream docs mention specialized Algo endpoints but do not prove pinned rc4 | Already installed, can reuse; **NOT SELECTED** |
| **Freqtrade** | Official generic Binance Futures support; exact SOXL classification **UNKNOWN** | **FAIL against current HEDGE** in official documented setup (even BNFCR requires One-way) | Current Freqtrade executable **NOT locally tested** | **UNKNOWN**, Freqtrade has an exclusive-account ownership assumption for leverage | Full Bot, but would require a different account mode/sandbox; **NOT SELECTED** |
| **Hummingbot** | Exact SOXL `TRADIFI_PERPETUAL` **UNKNOWN** | Hedge field behavior supported in connector source, existing live position takeover **UNKNOWN** | Current master changed to new Binance endpoint, **SOURCE PASS**, local runtime not tested | **UNKNOWN**; no assurance of Binance new Algo order family on this contract | Complete CEX connector/executor stack, potentially duplicates Ordivon controls; **NOT SELECTED** |
| **Official Binance SDK + existing Ordivon** | **PASS** actual public and signed private reads | **PASS actual account read**, execution with Hedge semantics yet **UNQUALIFIED** | **PASS** in local split Network-v2 market path | Standard+Algo GET independently available; full future execution/idempotence **UNQUALIFIED** | Fewest new components, but exchange-native order effect and recovery still require qualification; **NOT SELECTED** |

**Hard stop before selection / deployment:** proof of actual current Hedge/multi-assets configuration, correct instrument, historical manual order reconciliation including **both standard and Algo** lists, event-source freshness/reconnect, Temporal duplicate/restart identity, real alert receipt, nonlive order simulation, exact order authority and ambiguous Binance 503 reconciliation. No account mode mutation to satisfy a Bot. No unreviewed numerical order plan. Missing evidence = `UNKNOWN`, not PASS.

**Selection criteria after presenting to owner:** least number of new moving parts; product fidelity (TradFi Equity Perpetual); existing-position/HEDGE/multiassets compatibility; reliable regular+Algo reconciliation; Network-v2 fit; confirmed heartbeat/alert; community/source health; and cost. GitHub Stars are discovery signals, not execution correctness.

**Sources:** [Binance official USD-M WebSocket migration](https://www.binance.com/en-NG/support/announcement/detail/ebf9b0aa9eca4ff3804eef6fb09ba32a); [Freqtrade Binance Futures modes](https://github.com/freqtrade/freqtrade/blob/develop/docs/exchanges.md); [NautilusTrader Binance product/HEDGE/Algo docs](https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/integrations/binance.md); [Hummingbot Binance candles current code](https://github.com/hummingbot/hummingbot/blob/master/hummingbot/data_feed/candles_feed/binance_perpetual_candles/constants.py); [Hummingbot historical #8213, now closed](https://github.com/hummingbot/hummingbot/issues/8213); [Hummingbot Binance connector](https://github.com/hummingbot/hummingbot/blob/master/hummingbot/connector/derivative/binance_perpetual/binance_perpetual_derivative.py).

---

## R3 minimal composition — ordinary + Algo order truth and bounded WebSocket reconnect

**2026-10-18 16:31 UTC, source currentness: next qualified Main integration pending. No new Bot selected.**

1. **One old SDK; one missing GET.** Extended existing `ordivon_capital.trading.binance_usdm_private_capture` rather than creating a second Binance client. Current Binance USD-M SDK method `current_all_algo_open_orders` is read-only GET `/fapi/v1/openAlgoOrders`, independent of regular `current_all_open_orders`. A successful regular-order read now cannot claim entire open-order coverage if the Algo read is missing, unavailable, malformed or errors. `qualification_summary()` includes `algoOrdersObserved` and `algoOpenOrderCount` without emitting private prices/client IDs. The existing normalized private reality carries a distinct `algoOpenOrders` array and separate regular/Algo coverage truth. No broker write call added.
2. **Real signed read-only test** through existing USD-M Network-v2 REST proxy and existing credential authority returned `READ_ONLY_PRIVATE_REALITY_CAPTURED`, 0 ordinary open orders and 0 current open Algo orders at probe time, no call errors, `externalFinancialWriteAttempted=false`. This does **not** mean that protection remains absent indefinitely; re-read before acting. Runtime job `job-01a14fd6-acf8-7ee3-88cf-3e99b591dbe9`. Raw account details/credentials not persisted in this report.
3. **No new watcher framework.** Qualified existing `websockets` library + existing Network-v2 `NetworkV2ProxyClientConnection` + Binance `wss://fstream.binance.com/market/ws/soxlusdt@markPrice@1s`. TWO new public socket sessions each delivered 3 fresh, chronologically ordered SOXLUSDT `markPriceUpdate` events; bounded total 11.49 s. Test manually closes session 1, then connects session 2. **PASS bounded reconnect and freshness; UNKNOWN unattended 24h heartbeat/recovery and notification delivery**. Runtime job `job-01a14fda-1345-7363-bd0d-3725ddbe3f32`. No daemon/schedule/production bot installed.
4. **TDD + verification**: two new tests first RED on missing Algo coverage, then GREEN; existing Capital whole non-provider tests, Ruff and current-state projection PASS, Runtime job `job-01a14fd9-5f26-7613-8c29-9774df4eb53e`. No trade/transfer/withdraw/margin mutation.
5. **Remaining F-1**: durable consumer for one event identity and heartbeat (reuse Temporal Worker), actual notification delivery receipt, REST fallback on stale feed, and crash/restart demonstration; unqualified.
6. **Remaining F-2**: qualified Binance USD-M order execution owner and exact exchange reconciliation including Binance Algo family, hedge/multi-asset compatible; production order authorization remains blocked. No model may turn `WAKE_REVIEW` directly into an exchange effect.

**Operator choice remains open:** direct Binance SDK + existing Ordivon remains the minimum component set for a single position. Nautilus/Hummingbot/Freqtrade still not selected; this R3 patch is provider-neutral and can be reused regardless of choice.


## R4 — Binance USD-M verified-read reconciliation adapter (2026-10-19)

- **Minimal broken LEGO:** Existing reconcile_fix_intent() accepted only READ_ONLY_VERIFIED permission, while Binance's official signed USD-M observer emitted USER_DATA_GET_VERIFIED. A complete USD-M snapshot could carry authoritative order facts but still be wrongly classified UNKNOWN.
- **REUSE / COMPOSE:** The existing FIX reconciliation engine now additionally recognizes venue BINANCE + product USDⓈ-M_FUTURES + sourceStatus READ_ONLY_PRIVATE_REALITY_CAPTURED + permissionStanding USER_DATA_GET_VERIFIED. A partial snapshot or wrong product stays UNKNOWN / NO_MUTATION.
- **TDD evidence:** Two additional tests reproduced the old false UNKNOWN and defended the negative paths; after minimal implementation, eight reconciliation tests and Ruff passed.
- **Boundary:** This is a fact-interpretation fix, not live order admission. It does not add trades, cancellation, capital transfers or leverage/account changes. Exact order IDs, uncertain HTTP 503 and exchange reconciliation after dispatch remain to be qualified.


### R5 — Strict order identity and amount gate (2026-10-19)

- The existing FIX reconciler matched clientOrderId but not instrumentId. It now requires both to identify an exchange order; exact provider negative lookup also requires the same instrument.
- Previously an order with status CANCELED and missing originalQty or executedQty could be treated as a terminal zero-fill. Missing, nonfinite, negative or inconsistent amounts now yield UNKNOWN with NO_MUTATION, not false release of the pending order-effect reservation.
- Both defects were reproduced by RED tests. The repaired reconciler passes all ten focused tests and Ruff; the change has no exchange order, margin or account write effect.
- This does not qualify real Binance order submission or unattended event monitoring.


### R6 — nonlive adapter compatibility after strict order matching

The complete Capital suite exposed missing instrumentId in simulated DENY exact lookup and a Nautilus .BINANCE name versus the FIX exchange symbol. Neither warranted weakening identity checks. The existing simulated-effect envelope now binds exact Symbol; the Nautilus adapter converts validated Binance venue instrument identifiers, including SOXLUSDT-PERP.BINANCE, at the adapter boundary. A new SOXL nonlive fill test and the full Capital non-provider suite pass. No production execution authorization was changed.


### R7 — Minimum read-only mark-health LEGO and true Temporal owner fence (2026-10-19)

**CHOICE: no new complete trading Bot; no actual Finance Agent workflow admitted.**

- Source component: existing Capital Markets package, `ordivon_capital.markets.binance_usdm_mark_watch`. It reuses pinned `websockets` + the current Network-v2 WebSocket proxy lifecycle, targets only official `/market/ws/soxlusdt@markPrice@1s`, uses no private credential and provides a **bounded** CLI health probe. This is not another market strategy engine, server, timer, alerting process or order producer.
- Acceptance checks: strict market event kind and instrument; positive finite decimal; event source timestamp within 15 seconds and no more than 1 second future; replayed timestamps ignored across connections; timestamp regression blocked; WebSocket timeout/reconnect bounded; incomplete stream returns `BLOCK_INCOMPLETE_MARK_FEED` with `financialActionsAllowed=false`. It emits market-health facts only, never a candle-close or reviewed-plan trigger.
- Offline test-first RED for missing component, then GREEN unit cases including stale/invalid data, reconnect replay and incomplete stream, followed by Ruff. Real public authenticated-by-source **not signed** Binance stream read-only probe returned `PASS_PUBLIC_MARK_HEALTH`, 3 unique SOXLUSDT markPriceUpdate events in one live connection; no provider secrets or financial effects. Evidence: Runtime job `job-01a15138-40cb-7e73-99d4-b30a5fa0481e`. Short live probe does **not** prove 24-hour restart, exchange downtime handling or actual notification.
- The actual `ordivon.agent.continue` Temporal workflow belongs to **Browserless Agent Automation**, not a generic native Finance Agent Run. Existing `finance_price_plan_wakeup.py` was only a deterministic proposal; R7 adds explicit `workflowOwner=BROWSERLESS_AGENT_AUTOMATION_ONLY`, `financeDispatchStanding=HOLD_OWNER_AGENT_BINDING_UNQUALIFIED`, `dispatchEligible=false`. We retain its historical workflow type as descriptive rather than secretly repointing to an unqualified finance Worker. The Harness test also proves that market-health source data cannot masquerade as an official **closed Kline** review event.
- No owner-selected persistent Finance Agent identity, no 24-hour market sensor deployment, no notification receipt and no Binance USD-M execution admission. Production policy retains `BLOCK_NOT_GRANTED`, `externalFinancialWriteAllowed=false`. Deployment must wait for exact owner-bound native Harness/Temporal adapter, durable event ID, accepted alert destination, restart and anti-duplicate proof.

**Next smallest LEGO:** integrate the existing official REST closed-candle evaluator into the existing Temporal workflow admission after qualifying a native Harness Agent binding; use Binance WS for freshness only; independently prove notification and read-only account + standard and Algo order GET at wake. Do not request order effects from the finance mark-health sensor.


## R8 cold-entry LEGO / Skill-and-Tool reuse audit — 2026-10-19

**Objective:** A fresh Agent must solve three actual Finance tasks without inventing a Bot, another owner/router, credential access, or a workflow authority it does not have.

| Actual task | Search outcome / natural owner | Smallest working LEGO / verification | Remaining boundary |
| --- | --- | --- | --- |
| Locate SOXL mark-health and ship R7 | Git Main / pinned R7 commit; Capital Markets owner | `project-ordivon-next/capital-observe` + Runtime isolated Workspace + Git `merge-base` / overlap check + Capital native tests | Source candidate is not Main while primary checkout contains other Agent's staged browser changes; do not reset index |
| Verify a Kline review can awaken an Agent | Harness + Temporal, not the public mark-price socket | Existing `finance_price_plan_wakeup.py` + exact closed Kline provenance, `services/harness/tests/test_finance_price_plan_wakeup_r1.py` | `ordivon.agent.continue` is Browserless Agent Automation; Finance Agent/session/notification binding remains unqualified |
| Verify Binance existing Hedge position, ordinary/Algo order reality | Venue-native official Binance SDK / Capital `binance_usdm_private_capture.py` | `project-ordivon-next/capital-observe` and current private-policy admission; existing two GET families, normalization/reconciliation test | Reading positions/orders is not an order effect or a permanent watcher; no new live trades authorized |

### Minimal method routing (do not activate all Skills by default)

1. **Find first:** `ecc-native/search-first` + scoped Ordivon Git/registry/owner search; if known, directly `skills.resolve` / `skills.read` the canonical Skill. `skills.list` is paginated (100 default), and a broad `skills.search` can rank irrelevant ECC entries before the exact project Skill. Do not infer absence from the first page.
2. **Problem representation only if needed:** `project-ordivon-next/recursive-lego-calculus` and `method-router` choose the *smallest* relevant model; for public observation use `capital-observe`, not a bespoke method engine.
3. **Bug feedback:** `user-agents/diagnosing-bugs`, then one TDD owner: **Matt `user-agents/tdd` OR Superpowers `obra-superpowers/test-driven-development`**. Both implement the same RED→GREEN discipline, not two independent obligations.
4. **Audit:** `ecc-native/automation-audit-ops` checks configured vs live vs qualified vs missing; `obra-superpowers/verification-before-completion` enforces fresh native test, Git diff and actual state.
5. **REA rule:** `rea-native/reverse-engineer-anything` is for shipped binaries/packages, not an already-available complete Python source checkout. Local `rea --version` reports 6.5.0, but no REA analysis or MCP provider is required/qualified for this source-only task.

**Real tool census:** Ordivon Skill tool exact resolve/read works for project and vendor Skills; Runtime provides isolated Git Workspaces, jobs and native tests; Host preserves durable Topic handoff; Git/uv/REA CLI are installed; Temporal service and Agent Temporal Worker were active at audit, while Finance Executor was inactive. Temporal service process being active does not qualify a Finance-specific Workflow or notify the user. Finance executable trade effect remains explicitly `BLOCK_NOT_GRANTED` and `externalFinancialWriteAllowed=false`.

**Current source verification:** The R7 pinned `fe8b253dde1c0713ed0c463416edc3199dec8a99` had no overlapping files with Main changes since base `1b8b4cd6a8d01efdbf398f31c136270e52d19016`; it merged cleanly *in an isolated candidate* at `b6a7b3d226502b51419be90504964993225290e5`. Full Capital non-provider tests, Ruff, lock and source projection + registry PASS; Harness Finance wake 3 tests/7 subtests PASS. This does **not** bypass the failed natural owner primary-index gate or claim Main integration.

**Cut:** No additional bot platform, supervisor, data cache, package install, duplicate Skill, new Host Work, source-rewrite or production financial effect. Promote to Main only through owner-native `check-primary-main.sh` and `integrate-main.sh`, after staged unrelated source is resolved naturally.


## R9 — reuse systemd for read-only SOXL public feed health (2026-10-19)

The existing read-only market health command is now available as systemd desired-state service and timer in `domains/capital/infra/systemd`. A oneshot service uses the registered Network-v2 finance readiness check and existing Python environment to sample 3 fresh mark events in up to 2 WebSocket connections. A timer repeats the bounded check 5 minutes after each completed run. No new Bot, database, workflow, credential, order, trading authority or custom daemon is introduced.

Status is recorded via systemd/journald. This is **periodic public feed health sampling**, not a continuous subscription, user-delivered notification, price-triggered order, closed 4h Kline trading signal or native Finance Temporal workflow. The service/timer source passing tests does not prove it is installed and active; check deployment separately. Failed checks return nonzero without financial effects. Existing production trading authorization remains BLOCK_NOT_GRANTED.

TDD: tests for missing unit files first failed; after adding two unit files, 6 unit+watcher tests and `systemd-analyze verify` passed. Maintain these checks with Capital owner regression suite.


---

## R10 — Finance knowledge Skill gap and GitHub reuse candidates (2026-10-19)

**User-facing discovery only; no external Skill installed or assigned external account authority.** GitHub Stars are approximate observations, not correctness/admission evidence. Upstream sources must be pinned, read as untrusted content and individually vetted before any install.

### What actually exists on this node

Exact Ordivon Skill registry and on-disk `.agents/skills` show three domain-specific Capital skills: `capital-observe` (read-only provider truth), `capital-risk` (risk analysis/counterfactuals with user budget UNSET), and `capital-reconcile` (known effect identity and fail-closed order recovery). ECC `llm-trading-agent-security` covers transaction-authority boundaries and `market-research` covers sourced industry/financial due diligence. Matt `research` is general primary-source research. This is **not** a broad domain curriculum covering financial statements, valuation, fixed income, portfolio theory, asset classes, derivatives mathematics, tax and compliance. Do not conflate existing executable finance mechanics with general financial knowledge.

### Candidate shortlist — open source

| Repo | Stars approximate Oct 2026 | Best fit | Not an execution owner |
| --- | ---: | --- | --- |
| [himself65/finance-skills](https://github.com/himself65/finance-skills) | ~3.4k | Independently installable market skills: valuation, earnings, analyst estimates, ETF NAV, liquidity, correlation, options payoff, and SEPA. Highest-star **finance-specific Skill collection** found. | Many workflows use unofficial yfinance or provider-specific tools; never replace Binance USD-M venue data. |
| [JoelLewis/finance_skills](https://github.com/JoelLewis/finance_skills) | ~211 | Broad financial-domain knowledge in core, wealth-management, trading-operations, data-integration, compliance. README 91 vs GitHub subtitle 81; count individual skill directories before importing. | Reference/guidance + Python math; not credentials, broker, or licensed investment advice. |
| [himself65/trade-skills](https://github.com/himself65/trade-skills) | ~457 | Specialized options pitfalls, case studies, regime/structure selection. | Not required for present Binance SOXL equity perpetual; do not load by default. |
| [GAJETOso/financeskills](https://github.com/GAJETOso/financeskills) | ~31 | Accounting/audit/compliance; lower-priority alternative. | IFRS/GAAP assertions still require authoritative references and date-specific verification. |
| [notEhEnG/finance-skills](https://github.com/notEhEnG/finance-skills) | ~2 | Explicit fail-closed financial metrics, deterministic calculation, structured source periods and missing-data rules. **Interesting architecture despite low Stars.** | Uses yfinance and file-writing/cache behavior; require provenance and sandbox review before local invocation. |

### Adjacent high-star platforms — **NOT Skill packs or direct installs**

- [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents) ~109k: multi-agent investment reasoning; overlaps Ordivon Harness and has no proof of Binance SOXL live order authority.
- [OpenBB-finance/OpenBB](https://github.com/OpenBB-finance/OpenBB) ~73.7k: financial data platform, potentially useful as a provider, not a knowledge-Skill corpus.
- [virattt/ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) ~64k: educational/simulated AI investment team; README explicitly **does not actually make trades**.
- [microsoft/qlib](https://github.com/microsoft/qlib) ~49k: ML quant research and backtesting platform; would duplicate existing research architecture.
- [AI4Finance-Foundation/FinGPT](https://github.com/AI4Finance-Foundation/FinGPT) ~21.3k: financial NLP/LLM research.
- [AI4Finance-Foundation/FinRL](https://github.com/AI4Finance-Foundation/FinRL) ~16.4k: reinforcement-learning quant research.
- [AI4Finance-Foundation/FinRobot](https://github.com/AI4Finance-Foundation/FinRobot) ~8.2k: a financial agent framework, another complete control plane.

### Minimal next action; no premature vendor choice

1. **KEEP** current Capital official Binance SDK, risk math, fixed Kline plan, execution reconciliation as sole domain/effect authorities.
2. **EVALUATE BEFORE ANY INSTALL:** one `return-calculations` / `financial-statements` skill from JoelLewis and one `company-valuation` / `stock-liquidity` skill from himself65, each with exact Git revision, license/dependencies, SKILL.md instructions, script effects, primary-data authority, determinism, missing-data cases, and a non-live task-level comparison to existing registered LEGO. The `notEhEnG` fail-closed numerical/evidence rule is a useful comparator.
3. **ADOPT INDIVIDUAL SKILLS ONLY when nonduplicative**; do not run GitHub installation shell scripts, import entire marketplaces, add another Finance Bot, or enable outbound authentication/trading permissions in the discovery step.
4. **Future Finance execution work remains independent:** true owner-bound native Temporal/Harness event routing, actual notification receipt and exchange effect are not proven by a finance Skill being present.

Sources: first-party GitHub repositories linked in the tables; local Ordivon Skill Registry `skills.search/read`; R9 source and Host acceptance. This is a **research/selection report**, not a vetted installation.


## R11 — exact local financial-knowledge discovery and individual upstream Skill admission (2026-10-19)

### Existing truth; no new finance framework

All pages of the live Ordivon Skill registry were inspected, not just the first search hit. The local *Capital-specific* Skills are only `capital-observe`, `capital-risk`, `capital-reconcile`, alongside general ECC `market-research` and `llm-trading-agent-security` and Matt `research`. Native `domains/capital/src/ordivon_capital/risk/portfolio_risk.py` already provides validated historical log returns, portfolio risk and expected shortfall. However a general reusable knowledge Skill for portfolio TWR/MWR, corporate DCF, time-value-of-money, and bond duration was not found in those local Skill roots. Do not confuse absent `SKILL.md` coverage with an absence of math libraries on the machine or a mandate to write new algorithms.

The existing public SOXL health systemd timer was still `active`, its latest service had `Result=success` and `ExecMainStatus=0`. This proves public transport health only, not continuous threshold monitoring, a Finance-native Agent wake or financial effect. Production contract remains `state=BLOCK_NOT_GRANTED / externalFinancialWriteAllowed=false`.

### Direct first-party upstream inspection and decisions

| Candidate single Skill | Exact inspected upstream path | Valuable reusable content | Admission standing and reason |
| --- | --- | --- | --- |
| JoelLewis `return-calculations` | [SKILL.md](https://github.com/JoelLewis/finance_skills/blob/main/plugins/core/skills/return-calculations/SKILL.md), [Python script](https://github.com/JoelLewis/finance_skills/blob/main/plugins/core/skills/return-calculations/scripts/return_calculations.py) | TWR vs MWR, holding-period and geometric returns, Modified Dietz, CAGR, annualization; worked 2-year deposit example | **REFERENCE_ONLY / SCRIPT HOLD**: PEP 723 `uv run` auto-resolves NumPy; Newton-only IRR has no cash-flow sign/uniqueness/bracket/convergence safeguard. No exact upstream Git commit/SHA-256 or static package review currently bound. Do not auto-install/run code from README. |
| JoelLewis `order-lifecycle` | [SKILL.md](https://github.com/JoelLewis/finance_skills/blob/main/plugins/trading-operations/skills/order-lifecycle/SKILL.md) | FIX 4.4 concepts, pending cancel/replace, ClOrdID chain, late fills, missing acknowledgments | **REFERENCE_ONLY**: generic broker-dealer / US equity examples do not specify Binance USD-M TradFi `positionSide`, Algo order endpoints or exact venue rejection codes. The user's existing Capital reconciler and official Binance GET remain authoritative. |
| himself65 `company-valuation` and `stock-liquidity` | [finance-skills project](https://github.com/himself65/finance-skills) | DCF/business analysis; Amihud, spreads, price impact and liquidity ideas | **REFERENCE_ONLY**: repo has 24 skills spread over 6 plugin groups; 11 in market analysis alone. Some skills bootstrap or use `yfinance` and optional providers. Their outputs are non-authoritative for Binance SOXLUSDT actual perp orders. The external package/commit was not fetched as immutable local bytes, so no safe-install claim. |
| Other public finance platforms (OpenBB, Qlib, TradingAgents, FinRL, FinGPT, FinRobot) | Official upstream repositories in R10 section | Full data platform, ML/backtest or Agent architecture | **DO_NOT_INSTALL_FOR_KNOWLEDGE_SKILL**: large implementation cost, redundant control surface, not direct one-Skill reusable knowledge. |

### Two independent numerical falsifiers before adopting IRR as a calculation authority

1. `cashflows = [-100, +230, -132]` at `t=0,1,2` yields **two** mathematically valid rates `r=10%` and `r=20%` (because `-100(1+r)^2+230(1+r)-132=0`). A calculator choosing one Newton root from its guess cannot justify one unique investor return. Must return `MULTIPLE_IRR / NEEDS_CONVENTION` or report all roots.
2. Empty subperiod returns, negative/zero beginning portfolio value, zero/negative period counts, non-finite amounts, and all-one-sign cash flows must not silently produce a valid return. Require `INVALID_INPUT`, `NO_IRR`, or `UNKNOWN`, not plausible percentages. In particular the upstream Python `time_weighted_return([])` uses NumPy's empty product, which evaluates to zero cumulative TWR despite *no* performance evidence.

The normal worked example still makes a useful, entirely offline benchmark: `+20%, -10%` produces cumulative TWR `+8%` over two years, whereas investor cash flows `-100000, -100000, +198000` imply MWR about `-0.668%` annualized. These are **synthetic** figures, not actual SOXL account returns.

### Minimum remaining work / hard gates

- Adopt only an **exact pinned upstream Skill package** when it adds a missing subject, and record immutable Git commit, license, manifest (including scripts and symlinks), SHA-256, tool/credential/installer implications, source-instruction review and a genuinely independent negative-case calculation test. Use existing `project-ordivon-next/skill-supply-chain-audit` and `ecc-native/skill-scout`; avoid custom marketplaces and blanket `npx skills add`.
- When a candidate's numerical script is optional or unsafe, prefer **reference-only** finance concepts using the existing verified Capital math, with primary provider data. Never import external Skill authority into Finance execution.
- **NO ADOPTION MADE in R11:** GitHub source was fetched as web-cleaned Markdown, not verified byte-exact package material, and isolated network `git ls-remote` failed to establish a remote revision. Passing a source audit is not an install or effect authorization.
- The R10 comparison plus this R11 evidence must pass natural owner Git/Main integration before claiming release. Existing Finance code, WS health, Host/Temporal and production-write configuration are untouched.

## R12 — End-to-end admission of two *knowledge-only* financial Skills (2026-10-19)

Broken frontier resolved in **source candidate**: financial GitHub Skill choices were described in R10/R11, but not locally version-bound, admitted, installed or tested through exact source bytes. Do not treat a high-star platform as the solution to this narrow gap.

### Exact upstream evidence, complete manifest and decisions

Using the existing authenticated GitHub **read-only API**, pinned `JoelLewis/finance_skills` at Git commit `5c498eacf7057e31238c4c5a8012a1afe9ec7c8a`. Each downloaded file's Git blob SHA-1 was independently recomputed over its bytes and compared with the GitHub content response. All copied references have immutable SHA-256 in their own `source.lock.json`; original MIT license is included.

| New registered Skill source | Exact copied upstream files | Classification | Native owner / effects |
| --- | --- | --- | --- |
| `.agents/skills/finance-order-lifecycle-knowledge/` | `plugins/trading-operations/skills/order-lifecycle/SKILL.md`, `references/examples.md` | **PASS: reference-only, no executable package**. Old FIX states, ClOrdID identity and pending cancel/fill races, explicitly subordinate to Capital venue truth | Existing Finance/Capital use, no order command, no credential or write admission |
| `.agents/skills/finance-returns-foundations/` | `plugins/core/skills/return-calculations/SKILL.md` | **PASS: reference-only with numerical falsifiers**. Upstream Python/NumPy script deliberately **not** installed, executed or treated as result authority | Existing Capital read-only analytical authority; no model-calculated execution |

The only new code-like changes are lightweight, human-readable `SKILL.md` adapters, immutable copied reference documents, source lock manifests and one TDD test file. The Skill wrappers are purposefully explicit that no broker effects, Binance account credentials or automatic software installation are authorized.

Source package static audit: exact tree had two regular Markdown files for order lifecycle and no symlinks; copied reference files were verified. `himself65/finance-skills` was also pinned to `cedadc4b9f0f25c072576331a151863c8632a2d6` for comparative audit, but its `company-valuation/SKILL.md` includes inline shell commands and on-demand `pip install yfinance numpy pandas`; **HOLD, not installed**. NVIDIA SkillSpector was **not available**, so no claim of a third-party scanner PASS. Local static checks excluded executables and installer commands in the new Skill entrypoints.

TDD public seams: `domains/capital/tests/test_finance_knowledge_skills.py` checks immutable copied references, source lock SHA-256, MIT attribution, absence of scripts and installers in entrypoints, existing venue-specific read-only authority boundaries, and independent Decimal numerical falsifier: signed cash flows `[-100,+230,-132]` at t=(0,1,2) admit two valid IRRs 10% and 20%. TDD RED on missing Skill directories and GREEN after package copies and precise bug fixes. Upstream original script is **not** part of installed package. For current transactions use the exact existing `capital-reconcile` Skill and Binance signed read, not these two educational references.

### Authority / integration boundaries

- Source complete in isolated Ordivon Runtime Workspace and awaiting owner-native Main integration qualification; candidate source is not deployed merely by its existence under detached Git Workspace.
- When in Main, verify `skills.resolve/read` from Ordivon project scope and native Capital full tests; if source is not visible to the catalog, repair its **existing** source indexing instead of creating a duplicate Skill router.
- Retain true Finance-specific Temporal/Harness workflow, alert delivery and Binance trade execution as separate proof obligations. Public market-health timer success never implies a price-based order signal or trading authorization. Existing production contract `BLOCK_NOT_GRANTED / externalFinancialWriteAllowed=false` is unchanged.

## R13 — one pinned, knowledge-only company valuation LEGO (2026-10-19)

**Observed broken frontier:** Capital already owns market/venue observations, portfolio risk, order reconciliation, and general return/order reference Skills, but no financial statement/DCF/WACC/relative valuation curriculum. Upstream `himself65/finance-skills` is useful but its original valuation `SKILL.md` contains shell commands and optional automatic package installation. No evidence supports installing the entire plugin or converting upstream teaching code into a Capital executable computation.

**Reuse:** Exact upstream Git commit `cedadc4b9f0f25c072576331a151863c8632a2d6`, MIT license; copied only four reference Markdown files from `plugins/market-analysis/skills/company-valuation/references/`: `dcf.md`, `relative_valuation.md`, `sotp.md`, `wacc_erp_rates.md`. Every file's GitHub SHA-1 blob was recomputed and verified before copying. Local SHA-256 and upstream revision recorded in `.agents/skills/finance-company-valuation-knowledge/source.lock.json`; `SKILL.md` is a small first-party passive routing wrapper. Upstream automatic installation code, Python scripts, external datasets and credentials are excluded.

**Math and provenance fences:** If `g >= WACC`, the perpetual growth terminal-value formula has an invalid/nonpositive denominator; return `INVALID_INPUT` instead of an invented price. If cash flows, filing dates, net debt, dilution, WACC, growth assumptions or units are missing, return `UNKNOWN`. The Skill must distinguish EV/equity value and primary filings from unofficial estimates, and has **no live exchange order** or Binance USD-M effect authority. A known-answer synthetic example `FCF=100, WACC=10%, g=0` yields a terminal value of 1000 before discounting and other EV-to-equity adjustments; not an SOXLUSDT price or investment recommendation.

**Proof:** RED on missing package; GREEN after exact-copy admission; six finance knowledge tests and Ruff passed. Full Capital non-provider regression, source/registry projection and actual Ordivon Skill resolve/read must pass before shipping, as independent release gates. No new finance Bot, calculation service, work item, credential, or live financial write.
