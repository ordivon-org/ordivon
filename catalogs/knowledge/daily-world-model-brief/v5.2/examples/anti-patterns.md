# Negative Examples / Anti-Patterns

## A. False statefulness

Bad:
> “制造业进一步改善，强化了我们昨天的软着陆判断。”

Why bad: no verified prior edition/state binding.

SNAPSHOT repair:
> “最新制造业数据改善，但单次数据不足以建立持续趋势。”

## B. News aggregator

Bad:
> “A公司发布模型；B国公布PMI；油价下跌；某领导人讲话……”

Why bad: no admission logic, mechanism, evidence boundary or reader-model update.

Repair: admit only items whose removal would materially worsen today's model; group by mechanism where useful.

## C. QA theatre

Bad:
> “Temporal QA PASS, Evidence QA PASS, Causality QA PASS…” printed in the human brief.

Why bad: machine validation leaks into the reader product and a self-declared checklist is not independent evidence.

Repair: keep eight gate results in ResearchPacket/verifier artifacts; surface only consequential limitations.

## D. Historical-analogy overreach

Bad:
> “New lows exceeded new highs near an index high, which happened in 1929/2000, so a crash is likely.”

Why bad: tiny/clustered samples, definition mismatch, no transmission evidence.

Repair:
> “Extreme breadth divergence establishes internal fracture/representativeness risk. Evaluate convergence through breadth repair, leader reset, or propagation into credit/earnings/funding.”

## E. Stale slow-variable overwrite

Bad:
> “Financial conditions remain loose” using a weekly index measured before a large rate shock.

Repair: preserve dataAsOf; label current state partially observed rather than letting a stale aggregate overwrite newer market evidence.

## F. Enum leakage

Bad:
> “Lifecycle ACTIVE, EvidenceDirection STRENGTHENING, TransitionStatus IN_PROGRESS.”

Repair: render natural Chinese unless the enum itself is analytically necessary.