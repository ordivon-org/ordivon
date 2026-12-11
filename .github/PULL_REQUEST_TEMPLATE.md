## What and why

<!-- Actual consumer outcome and why this is the smallest adequate change. For recurring debt, name the producer changed and the old path removed or still required by a real consumer. Link existing evidence; no separate report. -->

## Affected components and contracts

<!-- Name the affected directories and consumer contracts; component responsibility is not Agent approval authority. -->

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

<!-- Include only affected contracts and unresolved risks: behavior/data, performance/resources, recovery/observability, dependency/security, formal refinement, cross-owner boundaries, or installed consumer acceptance. Link existing native evidence above rather than restating it. No N/A rows, extra checklist or new gate. Preserve all applicable checks and independent evidence. -->

## Independent evidence (when material to the affected contract)

<!-- Link applicable independent tests, falsification, consumer observations, or review. Bind evidence to the actual source and assumptions; revalidate affected evidence when those inputs change. Changes to verification, authorization, irreversible effects or other material risks require appropriate independent evidence and all existing native protection/authorization rules. Unresolved material blockers remain blockers. Do not require a particular Agent identity, a redundant PASS signature, or an extra handoff for an otherwise qualified change. -->

## Checklist

- [ ] No secrets, credentials or large binaries added
- [ ] No imports of another owner's internals
- [ ] Relocation and semantic changes are not mixed
