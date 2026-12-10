## What and why

<!-- Actual consumer outcome and why this is the smallest adequate change. For recurring debt, name the producer changed and the old path removed or still required by a real consumer. Link existing evidence; no separate report. -->

## Owner

<!-- Natural owner directory, for example services/runtime. Cross-owner changes: name each owner and the contract used. -->

## Change type

- [ ] Semantic change
- [ ] Source relocation only (no semantic change)
- [ ] Repository mechanics (`tools/`, `.github/`, root files)
- [ ] Documentation

## Verification

<!-- Exact commands and results. Use PASS, FAIL, SKIP, NOT_RUN or ENV_BLOCKED; only PASS counts as verified. -->

| Command | Result |
| --- | --- |
|  |  |

## Material engineering risks

<!-- Include only affected contracts and unresolved risks: behavior/data, performance/resources, recovery/observability, dependency/security, formal refinement, cross-owner boundaries, or installed consumer acceptance. Link existing native evidence above rather than restating it. No N/A rows, extra checklist or new gate. Preserve all applicable checks and the independent audit below. -->

## Independent Agent audit (required process gate before merge)

<!-- For EVERY PR: one real other Agent must review the exact CURRENT full HEAD commit SHA, consumer path, counterexample, and unresolved risks. Record evidence in PR review/comment or durable Space. The author, CI success, an old-HEAD review, or a fictional owner cannot sign off. ANY new source commit invalidates the previous approval until a different Agent re-reviews the new HEAD. This Markdown checklist is NOT a machine-enforced GitHub branch rule; do not claim native enforcement without separate ruleset evidence. -->

- [ ] Another real Agent explicitly returned **PASS** for the current full HEAD **after independently verifying every material blocker is resolved**; PENDING / CHANGES_REQUESTED / UNKNOWN mean DO NOT MERGE
- Current PR HEAD (full SHA, checked before merge):
- Independent reviewer (actual Agent identity, distinct from author):
- Exact reviewed HEAD SHA (must equal current HEAD):
- Review evidence (GitHub review/comment or durable Space reference):
- Independent reviewer verdict (**PASS** on current HEAD required; PENDING / CHANGES_REQUESTED / UNKNOWN block merge), falsification and verified blocker resolution: **PENDING**

## Checklist

- [ ] No secrets, credentials or large binaries added
- [ ] No imports of another owner's internals
- [ ] Relocation and semantic changes are not mixed
