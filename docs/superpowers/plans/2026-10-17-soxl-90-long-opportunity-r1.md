# SOXL 90U Long — Opportunity Strategy Production Plan R1

Controller: work:finance:family-office-soxl-r1:20261017
Host topic: topic:finance:family-office-soxl-competition-r1:20261017
Canonical Git main at plan drafting: 8fbdc786ea9707b5181e1d8b0fa483f2089146c6. Refresh on entry.

## Objective
Evaluate whether a 90 USDT Binance SOXLUSDT long can have positive conditional NET REAL expected return after fees, slippage, funding and opportunity costs; compare support-bounce, right-side confirmation, staged entries, and cash-equivalent alternative. Research and strategy production before position/capital optimization.

## Already owned components
Capital seven owner domains. Use Markets/Research/Trading/Portfolio/Risk, not a new framework. Nasdaq SOXL/SOXX/SMH/QQQ/SPY 251 days from Oct 17 2025 to Oct 16 2026 in domains/capital/data/raw/nasdaq/us-etf-2025-10-17_to_2026-10-16. Binance SOXLUSDT public trade daily/4h and mark/index daily since May 2026 in domains/capital/data/raw/binance/soxlusdt-2026-04-17_to_2026-10-17. Apr20 SOXL Nasdaq vendor discrepancy retained. Python3.14.7 + NumPy/SciPy/scikit-learn already available. Related skill entries .agents/skills/capital-observe and capital-risk.

## Five Agent execution graph (Controller is separate)
A opportunity researcher + B data/features producer (parallel)
 -> C quantitative strategy implementer -> D execution economics and capital optimizer -> E independent Reviewer who directly repairs + integrates candidate -> Controller final disposition and next iteration.
D can examine Binance venue rules in parallel initially. E can prepare reference inputs, but not issue fictitious approval before upstream deliverables.
Each agent gets own prompt at docs/superpowers/prompts/finance-soxl-90-r1. Use the same Host Topic for source-linked handoff messages A_READY, B_READY, C_READY, D_READY, E_READY with exact inputs, candidate HEAD, output file paths and how to consume.
Write boundaries: A research/hypothesis docs; B features/lineage data; C strategy model/code/results; D execution decision/optimizer economics; E independent review and direct repair of complete integration. No overlapping writes to shared main.
Financial exchange reads only; source code/experiment artifacts may be written to isolated Runtime Workspaces and committed as candidates. No live order edits, cancels, submits or transfers in this assignment.
Controller only needs substantive results and cost/edge comparison, not ceremonial test passes. Reviewer directly repairs problems and does not bounce routine fixes to Producer.
