# SOXL cash ETF one-year candles and position risk management | 2026-10-17

Nasdaq ETF historical API through Ordivon existing network proxy, 2025-10-17 to 2026-10-16, 251 trading days each for SOXL, SOXX, SMH, QQQ, SPY.

| Instrument | One-year cash close change | Worst daily close change | Peak-to-trough close drawdown | Annualized daily vol |
|---|---:|---:|---:|---:|
| SOXL | +132.49% | -30.51% | -69.42% | 136.19% |
| SOXX | +71.21% | -10.44% | -29.01% | 46.10% |
| SMH | +57.45% | -9.22% | -24.62% | 39.69% |
| QQQ | +17.53% | -4.80% | -12.19% | 19.84% |
| SPY | +14.88% | -2.58% | -9.13% | 12.76% |

## Data trust and products

Nasdaq source 2026-04-20 SOXL volume N/A and close 94.68 differ from independent Yahoo-origin historical close 95.94. Preserve vendor row but exclude this date and neighboring return intervals from risk statistics. SOXL raw OHLC series 251 bars, 250 with numeric volume. All five ETF histories share 251 dates, with verified unique dates, price high/low and file hashes. Price adjustment and dividend total return are NOT confirmed.

SOXL aims at daily 3x performance of issuer NYSE Semiconductor benchmark; SOXX/SMH are only industry proxies. Binance SOXLUSDT perpetual available only since May 2026. Cash-market close and Binance weekend mark/index are not same-time prices.

## Capital sizing: choose a loss budget; do not ban a thesis

Historical prior snapshot (not refreshed during this public-data collection): pending SOXLUSDT GTC buy 4.18 at 90, filled not known here, account equity previously about 75.31 USDT. If fully filled at 90, theoretical notional 376.20 and notional/equity about 5.0x. Directional opinion can be correct and still need smaller exposure or larger collateral reserve.

| Hypothetical exit price below 90 | 10% loss budget | 20% loss budget | 30% loss budget |
|---|---:|---:|---:|
| -5.00% | 1.67 units | 3.34 units | 5.02 units |
| -10.00% | 0.83 units | 1.67 units | 2.51 units |
| -15.00% | 0.55 units | 1.11 units | 1.67 units |

At existing quantity 4.18, hypothetical -5% SOXLUSDT price move costs 18.81 USDT (~25% previous equity), -10% costs 37.62 (~50%), -15% costs 56.43 (~75%), before trading costs and possible earlier liquidation. A stop order helps manage exits but is not guaranteed to execute at a target price. Lower sizing lowers notional risk, adding collateral lowers effective leverage but expands the amount of capital contributed; position scenario should be chosen using the owner's true acceptable loss and time horizon.

Cash SOXL in this one-year sample had a -30.51% worst closing day and a -21.53% worst overnight gap (computed on vendor price records); so stop-distance budgeting alone is not a maximum loss proof. ETF daily price behavior differs from USD-M off-hours perpetual, and maintenance tiers/cross-collateral matter.

## Finance task adoption

F1 refresh actual Binance open orders and fills, balances and maintenance bracket with official SDK (read-only). F2 track cash SOXL, Binance perpetual mark/index, funding, FX and exchange-session timestamps separately. F3 evaluate both bullish and bearish semiconductor fundamentals against SOXX, SMH, QQQ, SPY. F4 use existing Capital exposure/risk circuit for actual positions, possible all-fill and partial-fill scenarios; risk capacity remains UNSET until owner selects. F5 keep household ledger transfers separate from trading returns.

Use locally captured original Nasdaq cash ETF OHLCV and previous Binance USDT-M K-line datasets. Source metadata, content SHA-256, as-of and quality notes in their manifests. No financial writes were made.
