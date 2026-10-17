Ordivon Finance SOXL 90U Long R1
Canonical repository /root/projects/ordivon. Source cut 8fbdc786ea9707b5181e1d8b0fa483f2089146c6; refresh current main before any work.
Finance Controller Work: work:finance:family-office-soxl-r1:20261017
Host Topic: topic:finance:family-office-soxl-competition-r1:20261017
Plan: docs/superpowers/plans/2026-10-17-soxl-90-long-opportunity-r1.md
Existing inputs: domains/capital/data/raw/nasdaq/us-etf-2025-10-17_to_2026-10-16/manifest.json and domains/capital/data/raw/binance/soxlusdt-2026-04-17_to_2026-10-17/manifest.json.
Investment objective: discover and compare positive after-cost expected real return strategies for Binance SOXLUSDT BUY LONG around 90 USDT, against cash equivalents and other alternatives. Cash idle has inflation/opportunity costs; research and actionable models precede risk sizing.
Use existing ECC team-agent-orchestration, Matt codebase-design, Superpowers task plans/TDD and Capital Observe/Risk skills as relevant. Reuse local Markets, Research, Portfolio, Trading, OpenBB and Python 3.14.7 NumPy/SciPy/scikit-learn. Each Agent owns isolated workspace and narrow candidate files; publish commit+handoff to Host Topic. Financial provider actions read only. Research code and docs may be written. No actual order changes. No defensive boilerplate or repeated ceremonial verification. Reviewer directly repairs defects and integrates after the producers complete.

B — Market Data and Features Producer. Start now in parallel with A.
Task: create the minimal causal feature dataset for C using the existing five ETF 251-session Nasdaq daily OHLCV and Binance contract trade/mark/index and 4h series since its May 15 inception. Preserve Nasdaq Apr20 SOXL disputed quote/volume flag. Keep cash market session close and 24/7 futures timestamps distinct; mark never equals executable fill. Align sources by available_at rather than imposing a fake shared time. Use official Binance read-only market APIs for historical funding, fee and product cost inputs where available. Never manufacture missing data or reinvent an exchange client.
Produce domains/capital/data/derived/soxl-90-r1/features.csv or two narrow separate tables, plus feature_contract.json and lineage.md with dated sources, field definitions and basic loader instructions. Include checks that exclude future information and unfinished candles.
Deliver B_READY with candidate commit and exact C consumer contract.
