# Ordivon Capital

Ordivon Capital is Ordivon's **financial-domain composition and control package**. It owns financial semantics that have no more natural external owner; it does not own generic task/workflow composition, transport, physical execution, provider truth, or settlement truth.

## Stable architecture

Capital has seven source-owner domains:

- Markets — public/provider observation, normalization, market sensors;
- Trading — private/provider reality, intent projection, feasibility, effect and execution reconciliation;
- Portfolio — caller-supplied counterfactual transformations;
- Risk — exposure, dependence/tail-risk measurement and registered risk-budget evaluation;
- Research — quantitative inventory, prospective validation, monitoring and evidence persistence;
- Governance — financial policy/admission and financial semantic lowering;
- Accounting — durable local reservation/post/void/idempotency mechanics.

The twelve functional LEGO roles are Observe, Normalize, Validate, Measure, Model, Counterfactual, Decide, Authorize, Reserve, Effect, Reconcile and Account. `Decide` now has a bounded external-model routing implementation for decision support; it remains non-autonomous and cannot infer owner risk appetite, generate orders, or grant execution authority.

## Finance Family Office — investment objective and controller loop

**Investment objective:** Discover, quantify, implement, and improve strategies with **positive expected net real economic return**, using market data, quantitative models, software, and comparative strategy selection. *Risk management supports that objective; it is not an automatic refusal or the research starting point.*

**Idle capital is not a neutral benchmark.** For every proposed strategy, include a comparable **cash / cash-equivalent alternative** with after-cost nominal return, expected inflation, real purchasing-power return, and opportunity cost. Persistent unproductive cash exposure is a potential real-return loss. Cash may also earn yield and retain option value: select allocation by expected net real outcome rather than either permanent-cash default or compulsory trading.

### Controller and agent production cycle

1. **Finance Controller:** Own global goals, portfolio thesis backlog, constraints, skills/tool selection, source authority, agent capacity, and work prioritization. Dispatch full evidence-rich work packages rather than doing each micro-task personally.
2. **Opportunity / thesis producer:** Search primary sources, gather and align prices/fundamentals, identify strategy candidates and rival explanations. Define measurable entry/exit triggers, horizons, catalysts and falsification conditions.
3. **Quant / engineering producer:** Build native-model experiments and owner-native software; calculate **net strategy expectancy** after spread, trading fees, financing/funding, slippage, taxes where relevant, and alternative cash real return. Analyze sensitivity, historical drawdown paths and out-of-sample/stability where material. Produce a complete artifact, not just an abstract recommendation.
4. **Independent reviewer / repairing agent:** Challenge assumptions, source look-ahead/selection errors and model robustness. **Repair correctable findings directly** in its own authorized workspace, rerun only the relevant checks, and deliver a decision-ready integrated candidate. Return to producer only when essential ownership/information is actually missing.
5. **Controller close-out:** Compare alternatives by net expected real value, evidence, capital efficiency and owner objectives; accept/merge/report, allocate next research/engineering work and repeat. The user remains owner of investment and capital-allocation decisions.

Working formula: `net_edge = E[gross_trading_outcome] - E[spread + fees + slippage + funding + other economically applicable costs]`; compare portfolio-level prospective **real** outcomes (after inflation), capital lock-up and path-dependent compounding with competing investments **including cash equivalents**. Positive past returns or one profitable backtest alone do not establish future positive expectancy.

**Order of analysis:** Opportunity → market/technical structure → quantitative thesis → competing models/positive-expectancy evidence → execution strategy → sizing/risk optimization → portfolio and household attribution → iterate. Position sizing, liquidation/funding and drawdown are controls to improve a selected opportunity, **not reasons to stop researching it**. Do not repeatedly demand verification or independent Agents for routine engineering steps. Only unresolved material uncertainty warrants independent scrutiny.

Follow Host `work:finance:family-office-soxl-r1:20261017` and the finance production plan; preserve natural owner boundaries: provider SDK and exchange own market/execution facts, Capital owns financial semantics, Runtime runs isolated work, and Host coordinates.

## R2 composition boundary

R2 separates financial meaning from generic composition mechanics:

```text
Financial Circuit Spec
        ↓
Capital financial semantic lowering
        ↓
Ordivon Cognitive Circuit / Authority Obligations
        ↓
owner-native Capital functions
        ↓
provider/local reality
        ↓
Capital reconciliation / accounting
```

`packages/composition` owns generic Cognitive Circuit DAG validation, composition gates, authority/verification obligation binding and interface compatibility/currentness mechanics. Capital retains financial registry standing, financial authority/effect taxonomy, use restrictions, Reserve/Effect/Reconcile/Account invariants, domain acceptance and financial truth boundaries.

## Truth and authority laws

- Provider/account/broker/custody reality is authoritative for external financial facts.
- Workflow success, tests, protocol acknowledgements and local accounting state cannot independently establish an external financial effect.
- A policy allow, Composition gate, Skill, Runtime success or authority-obligation binding does not mint provider/effect authority.
- External-effect ambiguity is reconciled rather than blindly replayed; `UNKNOWN` is no-mutation until authoritative evidence resolves it.
- Owner risk appetite is never inferred. An `UNSET` registered risk budget stays `UNSET`.
- Local accounting is not venue execution, settlement finality, legal ownership or withdrawability.

## Current state

`docs/CURRENT_STATE.md` and `generated/current-state-r2.json` are generated rebuildable projections. Run:

```bash
./scripts/build-current-state-r2
./scripts/build-current-state-r2 --check
```

Machine-readable authority files remain authoritative over projections. Historical progression remains under `docs/history/` and frozen `evidence/` / `fixtures/` surfaces.

## Circuits

Current declarative R2 circuit specifications are under `circuits/`:

- `public-market-observation-r2.json`
- `portfolio-risk-analysis-r2.json`
- `counterfactual-analysis-r2.json`
- `investment-decision-support-r2.json`
- `nonlive-effect-qualification-r2.json`

They are financial specifications, not workflow/scheduler state.

## External-owner policy

Prefer standards, mature implementations and provider-native reality. Current narrow owners are tracked by `config/external_owner_census.json`; candidates/challengers do not become canonical merely because they are installed. `config/capital_lego_registry.json` is the machine catalog of current Capital LEGO bindings and standing.

## Verification

Required CI is hermetic and authority-free:

```bash
mise run capital:verify
```

Provider/node-bound qualification remains separate:

```bash
mise run //domains/capital:verify:provider
```

The split does not turn hermetic tests into provider reality and does not widen private/demo/live/production authority.
