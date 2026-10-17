# Finance Family Office R1: SOXL Fluid-Hat Competition Plan

> Controller work: \`work:finance:family-office-soxl-r1:20261017\`  
> Host space: \`space:finance:family-office-soxl-r1:20261017\`  
> Competition topic: \`topic:finance:family-office-soxl-competition-r1:20261017\`  
> Source cut for this audit: \`d471f8502d4663289a87b7531cbbe1144250fa42\` (refresh \`main\` before work).

**Goal:** Use existing Ordivon and mature financial software to operate a real **read-only** personal financial office. Its first investment dossier must independently challenge the user's prospective **SOXLUSDT LONG** thesis rather than simply support it.

**Architecture:** Binance/official provider and cash ETF source -> existing Capital observation/risk/decision modules -> independently falsified investment memorandum and whole-household balance sheet. Host holds coordination, Runtime holds isolated execution, source owners hold provider and accounting truth. No new generic agent system, OMS, exchange client, permission middleware, or duplicate accounting framework.

## Finance Controller R2 — positive-expectancy production loop (2026-10-17 user directive)

**Primary objective: sustained positive expected *net real* economic returns and improvement of investment opportunities via mathematics, quantitative models, programming and strategy selection.** "Cash is not free" is the default opportunity-cost perspective: include inflation erosion, foregone alternatives, interest earned on idle cash and purchasing-power outcomes. Do not treat holding cash as a costless win, nor claim every cash allocation is necessarily a loss.

**Standard workflow:** Controller decomposes and dispatches complete lifecycle work packets → research/data Agents gather sources and opportunities → engineering/quant Agents implement reproducible experiments and models → independent Reviewer independently falsifies and **repairs findings directly** where owner/authority permits → Controller integrates the best candidate and new evidence → repeat.

**Candidate strategy pipeline:** Data and price structure → entry/exit/holding-horizon hypothesis → expected after-cost returns and evidence over competing market regimes → implementation and actual execution mechanics → sizing/portfolio optimization → monitoring/attribution and evolution. The benchmark set always includes available cash/cash-equivalent real yield; this is *comparison*, not a default rejection.

**Clear Agent responsibility:** Controller coordinates cross-domain direction and resource allocation. Producers do substantive downstream work. Reviewer consumes the producer's complete work package and repairs it, rather than forwarding a cosmetic report back to the same producer. Controller does not repeatedly review routine engineering or count a one-time test pass as future-proof financial evidence.

**SOXL current focus:** Compare cash ETF OHLCV (Nasdaq one-year source), SOXLUSDT perpetual history from May 2026, semiconductor peers and fundamentals; research bounce versus reversal with explicit price/technical evidence, create quantitative candidate strategies and evidence of positive after-cost expectation, THEN express the chosen exposure through several user-comparable entry, collateral, stop, scaling and risk-budget scenarios. Preserve account snapshot date and cash-market/perpetual clock boundaries.

This is the operating priority for Finance; earlier sections defining read-only operations and private-data handling describe the **current workflow's authority**, not a universal strategic preference for staying out of markets.

## Audited current state and source authorities

- Canonical: \`/root/projects/ordivon/domains/capital/README.md\` and \`docs/CURRENT_STATE.md\`; seven subdomains Markets, Trading, Portfolio, Risk, Research, Governance, Accounting.
- Direct decision circuits: \`domains/capital/circuits/{public-market-observation,portfolio-risk-analysis,counterfactual-analysis,investment-decision-support}-r2.json\`.
- Existing skill entry points: \`.agents/skills/capital-observe/SKILL.md\`, \`capital-risk\`, \`capital-reconcile\`; existing Harness finance scripts under \`services/harness/scripts/finance_*.py\`.
- Financial risk budget: \`domains/capital/config/portfolio_risk_budget.json\` is \`UNSET\`, must not be inferred from user balance. Trading order mutations forbidden; only the user can decide. Read-only Capital official provider flow verified independently in previous session.
- \`domains/capital/src/ordivon_capital/accounting/sqlite_ledger.py\` is a bounded local reservation/effect ledger, **not** already a complete household income/expense balance sheet. No verified WeChat/Alipay statements ingestion.
- \`domains/capital/config/investment_model_atlas.json\` lists 13 conceptual decision models (including two \`CONTESTED_CONDITIONAL\`); \`config/research_data_aggregators.json\` admits OpenBB but lists SOXL yfinance source as rate-limited. Do not promote modeled alpha without qualified data/PIT/rights.
- Current Finance Host predecessor \`work:capital:finance-trading-reanchoring-r1:20261008\` is history/context, not today's permission or a separate project to revive.
- Official issuer: SOXL seeks +300% of the NYSE Semiconductor Index **per day**, not cumulative 3x across multi-day holding periods: https://www.direxion.com/product/daily-semiconductor-bull-bear-3x-etfs .
- Binance official May 2026 contract announcement: SOXLUSDT is a USDT-margined, 24/7 perpetual tracking SOXL, max 20x exchange leverage, 8-hour funding, multi-asset margin: https://www.binance.com/en-AE/support/announcement/detail/a2bce2686fc64a61b44c4335facafe7f .
- Previous as-of private sample: SOXLUSDT BUY LONG limit 4.18 @90, filled 0, order GTC, one open, zero current positions, ~75 USDT equivalent collateral; **refresh before any conclusion**. Treat raw account payloads and credentials as private, do not write to Host or source control.
- Latest public Binance snapshot at audit: contract mark ~94.73, funding +0.093076%/8h. Refresh with public official API and preserve exact timestamp.

## Mandate and acceptance

### F1 — Provider account coverage and truth
Read Binance USD-M, Spot, Funding/Earn/other relevant products with **official SDK only**; table by venue/account/asset/authority/timestamp/coverage, double-count prevention. Carry forward a current-order vs current-position distinction. Missing access != zero. Deliver coverage/holdings evidence with sensitive data redacted for Host.

### F2 — Instrument and market microstructure
Confirm SOXL fund/benchmark identity, SOXLUSDT perpetual tracking and basis, mark/index/ETF price clocks, leverage tiers, funding rate, weekend cash-market closure vs 24/7 perpetual liquidity, liquidation/fill/fee scenarios. Native official instrument authority required; use no unofficial proxy as the cash ETF ground truth.

### F3 — Semiconductors and macro scenario research
Use official Treasury/FRED/EIA, benchmark issuer/ICE, company filings and source-eligible market data to test a falsifiable bull/base/bear SOXL thesis. Explicit rival explanations and disconfirming observations; never translate dated research into live alpha.

### F4 — Independent position risk and thesis falsifier
At order 4.18 x 90, notional 376.20 USDT. At ~75.31 equivalent equity, simple contract notional/equity is ~5x **if filled at same size and capital**; SOXL embeds ~3x **daily** sector beta, giving a rough 15x *one-day* sector sensitivity before tracking, liquidation, compounding and funding. Test −5%, −10%, −20% SOXL moves with actual wallet equity and liquidation mechanics; use Capital native risk circuit; report risk budget \`UNSET\`, ask owner to specify true acceptable loss before sizing. Independently challenge F3.

### F5 — Household CFO / attribution / decision record
Separate external transfers from realized PnL, funding fees, trading fees, mark-to-market PnL and monthly household spending. Compare mature Beancount/Fava or Actual Budget import capacity before writing a homegrown book. An integrated daily briefing must show what changed, account-coverage gaps, risks, red flags, confirmed vs hypothesis, and proposed *user-only* decisions.

## Competition structure

- **Seven candidates**, **five active Fluid-Hat seats**, **one controller** (this chat). Remaining two candidates release after admission and only re-enter for concrete challenger work. No permanent entitlement or automatic owner from actor name.
- Each candidate has the **same prompt**, reads Work and Topic, then proposes at most two seats and submits **one independently demonstrated result** on the most valuable open gap. First selection round is \`WRITE SET=0\` except posting non-sensitive Host claim/evidence and permitted isolated no-commit scratch.
- Score on **source truth (35)**, **credible falsification (25)**, **native reuse (15)**, **independent verification and reproducibility (15)**, **user-value with low complexity (10)**. Controller adjudicates the 5 best *complementary* candidates by seat, not simply 5 highest duplicates.
- A reviewer is added only for disputed economics, crucial data coverage, liquidation, risk assumptions or hard-to-reverse code. No redundant audit of routine engineering.
- Each seat may be challenged when its claim is stale, contradicted, a higher-value candidate appears, or its current Work is idle. Follow existing Flow Governance R1 release principles instead of writing a new scheduler.
- Each candidate must give an explicit \`CLAIM_SEAT | CHALLENGE_SEAT | RELEASE\`; justify capability through file:line, official documents, real provider evidence and a falsification attempt.
- Private personal account data must never be published to shared Host/competitive packets. First wave may inspect **only redacted summaries**, code and public owner sources; selected authorized data seat handles raw records through existing Runtime/Capital trusted path only.

## Staged deliverables and gates

**Wave 0 — Position competition:** seven short read-only reports; controller assigns five Fluid-Hats and releases two. Acceptance: independent evidence, current sources and no duplicate overlapping seats.

**Wave 1 — Baseline balance sheet + product dossier:** F1 coverage matrix, F2 contract-vs-underlying sheet, F4 risk snapshots, F5 transaction categories. Acceptance: provider identity/time scope, missing-vs-zero, reconciliation, no statements invented.

**Wave 2 — Actual thesis opposition:** F3 source-backed bull/base/bear; F4 falsifies F3 and models existing order/risk; F2 supplies fees/basis/funding. Acceptance: invalidation triggers and implications, not an unearned buy/hold decision.

**Wave 3 — Personal-office usable output:** daily/weekly family financial report and evidence-backed decision dossier. Prefer native tools and mature ledgers, no infrastructure detour. Acceptance: current coverage table, PnL excluding transfers, action owner, no financial writes.

**Wave 4 — Conditional implementation:** Only if a concrete consumer exposes a verified missing capability: local spec -> owner-native plan -> TDD -> existing \`mise run capital:verify\` -> integration. No generic platform work without consumer.

## One prompt for all contestants

Use the following **identical prompt** for every prospective Agent; the controller selects seats after real work. See conversation for the user-visible copy.

> You are an independently competing candidate for Ordivon Finance Family Office R1. Read Host Work \`work:finance:family-office-soxl-r1:20261017\` and Topic \`topic:finance:family-office-soxl-competition-r1:20261017\`, and read the canonical repo source at \`/root/projects/ordivon\` with fresh Git state. Read ECC brownfield-retrospective/team-agent-orchestration, Matt codebase-design, Superpowers verification-before-completion and applicable Capital skills by exact resolve/read. There are five possible seats F1 Provider Truth, F2 Instrument/Microstructure, F3 Macro/Thesis, F4 Independent Risk/Falsifier, F5 Household CFO/Attribution. Claim or challenge at most two; none are reserved. In this first round WRITE SET=0, all live financial writes and credential mutations prohibited. Prove one useful claim with file paths, official sources, a falsifier, latest as-of and an exact read-only verification receipt. Do not trust historical Host summaries as current. Keep sensitive personal data in authorized runtime only, publish redacted Host evidence. Submit CLAIM_SEAT/CHALLENGE_SEAT/RELEASE, evidence and immediate next producer work. Prefer mature provider SDKs and Capital existing modules; do not create wrappers, broad abstractions, or a second coordination system. Remain independent from the user's bullish view, and explicitly say why the bullish thesis can fail.
