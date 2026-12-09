# Runtime Test Surface R1

Status: audit tool + baseline. This document defines how test strength is
counted and which conversions are next. It is not a coverage claim.

## 1. Why classification, not a count

A repository can hold 969 example-based tests and still have no evidence for a
state machine's safety envelope. The audit therefore classifies each file by the
strongest verification it actually performs:

| Class | Evidence |
| --- | --- |
| `unit` | `#[test]` / pytest example |
| `property` | `proptest!`, `prop_assert`, Hypothesis |
| `formal` | `#[kani::proof]`, TLA+ model checked by TLC |
| `live` | requires an explicit PG DSN / `#[ignore]` opt-in |
| `text` | asserts repository text (`include_str!` of source, `read_text()` on scripts, `EXPLAIN QUERY PLAN` text) |

`text` is not a lower grade of behavior test; it is not a behavior test at all.

## 2. Baseline (post text-oracle deletion)

```
files                   135
example tests           969
property sites           41
Kani proofs               9
ignored tests           152
live-DSN references      97
TLA+ specifications      13
TLC configurations       52
text-oracle files         2
```

The two remaining `text` files are:

- `runtime/tests.rs` — planner assertions in the index test. The indexes are a
  real schema contract; the `EXPLAIN` half is performance text.
- `tests/test_systemd_liveness_contract.py` — the unit file is the shipped
  artifact, so its content is the contract.

## 3. Hotspots (many examples, no property or formal proof)

```
 88  core/src/universal/tests.rs
 62  mcp/src/server/tests.rs              (legacy SQLite server)
 43  core/src/runtime/integration_tests.rs
 40  mcp/tests/pg_vertical.rs
 29  core/src/runtime/windows.rs
 27  core/src/universal/workspace/close_recovery.rs
 23  core/src/pg_windows_evidence.rs
 21  core/src/runtime/platform/linux.rs
 18  core/src/runtime/pg_runtime/scheduling/scheduler_candidate_tests.rs
 14  core/src/bin/ordivon-runtime-windows-deploy.rs
```

A hotspot is a candidate, not a defect. Some files are tables of independent
cases where examples are the right tool.

## 4. Conversion ladder

1. **Text -> behavior.** Delete the assertion or replace it with a test that
   executes the artifact. Done for the Windows launcher/broker/acceptance
   surface; the native PowerShell preview is the only remaining executor.
2. **Examples -> properties.** Pick a pure function or a transition function and
   state its laws (idempotence, monotonicity, no-double-effect). Generate
   inputs instead of enumerating.
3. **Properties -> symbolic proof.** When the domain is finite, Kani proves the
   actual Rust implementation over all inputs. The release-dispatch decision
   core is the first converted module: `proof_release_dispatch_safety_envelope`
   covers 2^3 facts x 7 receipt standings.
4. **Protocol -> TLA+.** When the hazard is interleaving across processes, a
   bounded model checked by TLC is stronger than any example. 13 specs exist;
   new concurrency work starts there.
5. **Gap finding -> mutation.** `cargo mutants` answers a different question:
   which behavior can be deleted without a test failing. It complements the
   audit and belongs in the opt-in lane, not in every PR.

## 5. Lanes

| Lane | Contents | Trigger |
| --- | --- | --- |
| PR | `cargo nextest`, properties with a small case count | every change |
| Nightly / opt-in | `mise run formal:kani:verify`, `scripts/tla-formal`, deep proptest seeds | scheduled |
| Host acceptance | live PG DSN tests, Windows native preview | before release |

`SKIP`, `NOT_RUN` and `ENV_BLOCKED` are not PASS. The audit reports them as
separate counts for exactly this reason.

## 6. Known tool limitations

`cargo mutants` did not enumerate the MCP adapter's `#[path]`-included
`pg_server` modules in this tree (544 mutants listed, zero from `pg_server`).
The limitation is recorded rather than papered over. After the release-dispatch
module moved into `ordivon-runtime-core`, mutation runs can target a normal
module path; that is the first mutation lane candidate.

## 7. Running the audit

```
cd services/runtime
python3 scripts/test_surface_audit.py --json /tmp/test-surface.json
```

The audit is static and heuristic: it counts constructs, not executions. A file
marked `property` may still contain a property that never fails.
