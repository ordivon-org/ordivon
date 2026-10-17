---
name: capital-risk
description: "Route Ordivon Capital portfolio exposure, descriptive risk, and explicit counterfactual analysis through registered read-only LEGO circuits. Preserve UNSET risk-budget state, model-use restrictions, and the distinction between measurement/scenario evidence and investment recommendation."
compatibility: Requires the Ordivon Capital registry, risk/portfolio owner implementations, and read-only circuit contracts.
metadata:
  source-authority: ordivon-capital-registered-lego-router
---

# Capital Risk

This Skill selects bounded analysis circuits; it does not infer the owner's risk tolerance or choose investments.

## Investment objective / place in the lifecycle

Capital Risk is a **sizing and portfolio optimization specialist downstream of opportunity/thesis/quantitative expectancy research**. Its default response is to compare feasible position size, price path, holding period, liquidity reserve, exits, funding and portfolio correlation **for a positive-expectancy candidate**, not refuse an investment because it can lose money.

- The benchmark includes cash or cash equivalents: expected nominal yield, expected inflation, opportunity cost, and prospective *real* purchasing power. Long-run idle cash is not cost-free.
- Provide **several explicit user-selectable exposure and risk-budget scenarios** (including current position and partial/full open-order fills); never invent an owner-approved absolute limit while a registered budget is `UNSET`.
- Rank scenarios when asked at the level of analytical evidence: after-cost expected real value, capital efficiency and downside paths. Keep controller/user selection and broker financial effects as distinct actions.
- Use relevant Risk/Counterfactual circuits after the research and model producer has delivered concrete quantitative scenarios. Do not add extra review agents or repeat checks for every normal analysis step.

## Procedure

1. For exposure/risk measurement use `PORTFOLIO_RISK_R1`.
2. For an explicit caller-supplied what-if action use `COUNTERFACTUAL_ANALYSIS_R1`.
3. Read `domains/capital/config/portfolio_risk_budget.json`. Preserve `UNSET` exactly; never synthesize limits from portfolio size, volatility, age, preferences, or model output.
4. Preserve model inventory/validation standing and prohibited-use restrictions from the Capital LEGO Registry.
5. Counterfactual scenarios must have explicit assumptions. Compare and rank scenarios analytically when useful; do not autonomously select/execute an order or convert an incomplete evidence gate into execution authorization.
6. Treat the circuit receipt as mechanical evidence only.

## Non-claims

- Risk measurement is not investment advice or authorization.
- Counterfactual improvement is not a recommendation.
- PASS/INCOMPLETE on an evidence gate is not production-write admission.

## Stop condition

Stop with the bounded report/counterfactual plus unresolved obligations; do not cross into Effect.
