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
