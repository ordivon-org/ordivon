# Ordivon Finance Family Office R1 — Competition Summary and SOXL Candles

Date: 2026-10-17. Source: Finance Controller readback of Host topic seq17392–17403 and canonical Capital repo. No financial writes.

## Host competition results

7 candidates participated. 5 filed F2 microstructure claims or challenges, 2 filed F4 risk claims. One F2 candidate withdrew (seq17401 supersedes 17394). No formal submissions in shared Topic for F1 account coverage, F3 macro thesis, or F5 household CFO; do not invent evidence of those roles.

- F2 provisional seat: actor:agent:finance-f2-crossclock-provenance-gpt6-r1-20261017, topic seq17403. Falsified a 15.37 percentage point false weekend ETF/perp basis caused by a stale issuer quote; also identified caller-side market data provenance gap. F2 alternate/challenger seq17396 observed rapid mark/index gap closure across 220 seconds; seq17395/17398 corroborate weekend EWMA mechanism.
- F4 provisional seat: actor:agent:finance-soxl-risk-candidate-gpt6-20261017, topic seq17402. Independently reproduced position-only Capital risk reporting zero current exposure even when open conditional order commits margin; owner-native hypothetical filled-position circuit gives ~4.995x gross notional/equity for the historical 4.18 @90 order and ~75.31 equity. Funding-tail challenger seq17397 independently queried 91 settlements in 30 days, 55 zero/19 positive/17 negative. Risk budget remains UNSET.
- F1 / F3 / F5: VACANT. New task-specific evidence is needed; keep dynamic seats rather than appointing unverified owners. Prior roles F2/F4 are provisional producer tasks only, not execution authorization.

## Newly captured source-bound SOXLUSDT OHLCV

Path: domains/capital/data/raw/binance/soxlusdt-2026-04-17_to_2026-10-17/

Source: Binance official USD-M SDK 17.4.0, captured 2026-10-17T07:43:26.966868Z. Provider docs https://developers.binance.info/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data

- trade_1d.csv: 156 rows, 155 completed; first open 2026-05-15T00:00Z; latest 2026-10-17 open.
- trade_4h.csv: 929 rows, 928 completed; first open 2026-05-15T12:00Z; latest 2026-10-17T04:00Z.
- mark_1d.csv: 157 rows, 156 completed, first record 2026-05-14; mark not executable fill price.
- index_1d.csv: 157 rows, 156 completed, first record 2026-05-14; Binance index can be based on internal orderbook during equity-market closure.
- Validated sorted unique timestamps, all OHLC Decimal inequalities, zero interval gaps; checksums and last-open-bar flags in manifest.json.
- Official SOXLUSDT trading began 2026-05-15T14:00Z. First May15 trading day/4h bin is partial trading history, and May14 mark/index prelaunch records are NOT tradeable price history.
- On completed SOXLUSDT daily trade bars: first listing-day close 161.84; most recent completed UTC day close 94.64; simple first-to-last −41.52%; peak-close to subsequent trough-close maximum drawdown ~−68.98%. These are perpetual close statistics, NOT SOXL ETF USD cash results, and the launch-day first close is partial.
- Independent SOXL ETF cash-market April17–Oct16 daily candles are **not captured**. OpenBB local catalog says its SOXL yfinance path is rate-limited. Stooq CSV attempted but produced a JavaScript verification challenge, not market data; reject and use a qualified provider for independent ETF cash reference.

## Finance implications and next steps

SOXL ETF seeks +300% of semiconductor benchmark DAILY, not compounded threefold multiday. SOXLUSDT is an additional perpetual leverage/mark/funding layer; cash ETF and the 24/7 Binance book have different time clocks.

F1: authoritative venue-native account coverage and pending-order vs filled-position distinction, no raw private payload to Host.
F2: side-by-side ETF cash close, Binance mark, index, funding, USD/USDT, market-session provenance at actual US cash reopen.
F3: independent semiconductor bull/base/bear based on official earnings, rates and factor evidence; falsify a rebound instead of assuming it.
F4: actual positions AND IF_ALL_ORDERS_FILL what-if including margin/liquidation uncertainty; ask for owner loss tolerance before sizing.
F5: WeChat/Alipay/other accounts + exchange history from official exports; transfers are not returns; choose mature ledger rather than another custom finance system.

Controller Work: work:finance:family-office-soxl-r1:20261017
Competition Topic: topic:finance:family-office-soxl-competition-r1:20261017
Review is evidence-only, not owner appointment or exchange authorization.
