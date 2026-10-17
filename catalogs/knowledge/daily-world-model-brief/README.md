# Daily World-Model Brief — Production Resolution

`CURRENT.json` is the sole production-currentness pointer for this protocol family.

At run start:
1. read and validate `CURRENT.json`;
2. verify the referenced package/entrypoint and package digest;
3. use that package as the only method contract for the run;
4. resolve prior edition/thread state independently;
5. use the automation-embedded v5.1 fallback only when Runtime or CURRENT verification fails.

The `v5.2/README.md` and `v5.2/ACCEPTANCE.md` retain their historical pre-promotion candidate wording so the validated v5.2 package bytes remain unchanged. That wording is provenance, not currentness authority after the owner-directed production-baseline decision recorded by `CURRENT.json`.

`CURRENT` means selected production baseline; it does not mean globally optimal, scientifically final, or that deferred v5.3 research questions have been resolved.
