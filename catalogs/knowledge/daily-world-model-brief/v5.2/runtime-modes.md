# Runtime Modes

Exactly one mode is admitted before research rendering.

## STATEFUL

Admission:
- current protocol verified or valid fallback loaded;
- prior edition/thread state required for any claimed delta is verified;
- external research is sufficiently current for the intended claims.

Allowed cross-edition terms: NEW, UNCHANGED, STRENGTHENED, WEAKENED, REVISED, REVERSED, WITHDRAWN, but only when each change claim binds to a prior state.

## SNAPSHOT

Admission:
- protocol available;
- prior state unavailable, partial, stale beyond usefulness, or unverifiable.

Hard rule: describe current facts, current uncertainty and present-tense judgments only.

Forbidden without a bound prior state:
- “进一步/继续增强/继续恶化/转为/修正此前判断”;
- STRENGTHENED, WEAKENED, REVISED, REVERSED, UNCHANGED;
- claims about what “yesterday” or “the previous edition” believed.

A source article saying something “continued” does not create a Daily Brief prior state.

## DEGRADED

Admission:
- material currentness gaps, source conflicts, insufficient access, key tool/search failure, or evidence coverage too weak for normal analytical claims.

Rules:
- retain directly verified facts;
- widen UNKNOWN/DISPUTED;
- omit unsupported causal or probabilistic judgments;
- omit optional sections rather than filling them with weak material;
- identify the consequential gap outside or inside the brief only when it changes interpretation.

DEGRADED may coexist with either verified or unavailable prior state, but it overrides claim strength.

## Mode is not a quality score

STATEFUL is not automatically better than SNAPSHOT. A truthful snapshot is preferable to fabricated continuity.