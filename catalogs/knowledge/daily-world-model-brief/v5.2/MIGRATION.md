# Migration from v5.1 to v5.2

## Keep from v5.1

- external-world product boundary;
- fact / interpretation / judgment separation;
- evidence provenance/currentness;
- structured challenge proportional to uncertainty/consequence;
- stateful thread concept;
- market distribution/balance-sheet/funding/transmission representation;
- visible corrections;
- optional persistence with no fake owner/success;
- editorial information-gain discipline.

## Move out of the core prompt

- Gulf Oil hard-coded thread -> `thread-specs/gulf-oil-risk-premium.json`;
- detailed markets framework -> `domain-packs/markets.md`;
- AI/agent/compute detail -> domain pack;
- macro/science/politics detail -> domain pack;
- 22 QA items -> eight hard gates;
- rendering taxonomy -> `renderer-contract.md`;
- machine structures -> JSON Schema.

## Change semantics

1. Prior state is not assumed. Runtime mode is explicit.
2. SNAPSHOT forbids cross-edition delta language.
3. Likelihood uses one ICD-203-aligned row with numeric ranges; confidence becomes a stated basis rather than a pseudo-probability.
4. Thread states require guarded transitions. Live ThreadState is not hard-coded into the protocol repository.
5. Human sections are mostly optional; four are mandatory by default.
6. Research freezes before rendering. Renderer cannot invent new facts/judgments.
7. Stable evidence identity is useful inside a packet even when cross-day persistence is unavailable; persistence is a separate concern.

## Promotion gate

Do not mark v5.2 current merely because files validate.

Required before promotion:
- schema/package validation PASS;
- same-day A/B replay against v5.1 on at least one high-news and one low-news/degraded scenario;
- explicit test that missing prior state does not generate false delta language;
- test that stale market clocks do not overwrite fresher observations;
- test that renderer does not add unpacketized claims;
- review of automation bootstrap to resolve current package rather than pinning a stale filename.
