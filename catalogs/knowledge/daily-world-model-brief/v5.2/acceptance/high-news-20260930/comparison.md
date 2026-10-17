# High-News Comparative Replay — 2026-09-30

Standing: **NON-BLIND COMPARATIVE REPLAY PASS WITH MATERIAL v5.2 IMPROVEMENT**.

This is not the independent cold review required for promotion.

## Same-day v5.1 observed failure

The earlier v5.1 fallback run in the same acceptance day did not have a verified prior-edition/ThreadState owner, yet the rendered brief used cross-edition/state-change language such as `判断变化：STRENGTHENED` and described some conditions as further strengthening.

That is exactly the failure identified in the external review: method-level statefulness existed, but no runtime prior-state carrier had been proven.

## v5.2 behavior on the same high-news day

The v5.2 replay:
- admits `SNAPSHOT` because prior state is unavailable;
- preserves the high-value coverage themes: rates/equity tension, China PMI, persistent AI agents;
- keeps mechanism/falsifier reasoning;
- refuses to evaluate the equity-fracture ThreadState transition because its state owner is unavailable;
- emits no STRENGTHENED/REVISED/UNCHANGED language;
- passes the executable negative probe that mutates a SNAPSHOT judgment to `STRENGTHENED` and verifies rejection.

## Coverage comparison

v5.2 does not need twelve visible sections to retain the main world-model value. The four-section render preserves core facts, mechanisms, bounded judgments and next observations while removing QA/database vocabulary from the human product.

## Result

- False statefulness: **v5.1 observed failure -> v5.2 mechanically blocked**.
- Main-story coverage: **retained in this bounded replay**.
- Human readability: **improved structurally by shorter section library and hidden machine enums**.
- Independence: **NOT TESTED**; same context authored and assessed v5.2.

Promotion remains blocked on an independent/cold review and broader failure scenarios.