# Daily World-Model Brief — Production Resolution

`CURRENT.json` is the sole production-currentness pointer for this protocol family.

At run start:
1. read and validate `CURRENT.json`;
2. verify the referenced package/entrypoint, package digest and package-source owner provenance;
3. use that package as the only method contract for the run;
4. resolve prior edition/thread state independently;
5. use the automation-embedded v5.1 fallback only when Runtime or CURRENT verification fails.

## Authority split

The v5.2 package provenance remains bound to its existing natural writer, `agent:chatgpt:daily-brief-v52-20260930`, and its terminal source Work. That terminal Work is provenance, not a claim that the old promotion queue is active.

Production currentness is source-owned by this directory: `CURRENT.json` records the selected package and a `selectionBasisRef` Git commit. The old v5.3 Work is retained only as `historicalDecisionContextRef`; because it is terminal, it is not a live owner or mutable currentness source.

`promotionMode=user-directed-production-baseline` means “use v5.2 in production now”; it does not mean v5.2 is globally optimal or that deferred v5.3 research questions are resolved.

The `v5.2/README.md` and `v5.2/ACCEPTANCE.md` retain their historical pre-promotion candidate wording so the validated package bytes remain unchanged. That wording is provenance, not currentness authority after the production-baseline decision recorded by `CURRENT.json`.

## Missing-owner behavior

Prior state and external-news persistence are separate from protocol currentness.

- No verified prior edition/ThreadState owner -> run in SNAPSHOT mode. Do not infer yesterday from chat memory, prose continuity or old News records.
- No verified current External News owner -> skip structured persistence. Do not restore retired `news.publish`, `news.read` or `news.list`.
- A future verified owner may be used after fresh discovery; absence is not hard-coded as permanent.

`CURRENT` therefore means selected production baseline only.
