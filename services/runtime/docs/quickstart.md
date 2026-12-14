---
schema_version: 1
id: runtime.quickstart
title: Runtime Quick Start
type: quickstart
profile: engineering
lifecycle: active
source_role: canonical
visibility: public
owners:
  - ordivon-runtime
audience:
  - user
  - builder
  - operator
updated: 2026-11-18
summary: Minimal path from a clean checkout to portable checks, real system acceptance, and receipted installation.
evidence_status: verified
readiness: READY
applies_to:
  - ordivon-runtime
related:
  - runtime.start
  - runtime.status
  - runtime.operations
  - runtime.data-privacy
---
<!-- cspell:words rustc clippy toplevel -->
# Runtime Quick Start

## Select the installed Runtime backend before operating it

The default Linux service uses the PostgreSQL-native `ordivon-runtime-pg` binary. Before operating an existing node, inspect its actual executable, backend, `runtime.describe`, and installed release receipt. Linux and native Windows have separate service management and qualification. The historical SQLite example and legacy release tooling are not PG installation instructions. Use the [operator guide](guides/operator-runtime.md) for backend-qualified actions. A packaged timer does not establish an installed or authorized retirement consumer.

## Goal

Use the portable path to inspect or contribute from a supported Linux development environment. Production installation and recovery require the separate native PG operator contract; legacy acceptance is not a prerequisite for a new PG installation.

## Prerequisites

```bash
git clone https://github.com/ordivon-org/ordivon.git
cd ordivon/services/runtime
git status --short --branch
rustc --version
python3 --version
```

The repository fixes Rust 1.99.1 through `rust-toolchain.toml`. Python operational scripts support Python 3.11 or newer.

## Steps

The source-development checks are separate from the production installation and recovery steps below.

## 2. Run portable development checks

Use the existing Runtime Owner verification task from the owner directory:

```bash
mise run verify
```

The task is a source-development contract, not a request to install or activate the service. It can retain explicit historical test obligations until their real consumers are retired.

## 3. Qualify the physical installation

On Linux, qualify the real PG Server, Runner, source/epoch, service and MCP consumer, including restart and database compatibility. Use the backend-qualified procedure in [operations.md](operations.md). The legacy transactional acceptance and SQLite Inspector do not establish PG production readiness.

## 4. Prepare the PostgreSQL installation

The default Linux Unit consumes `/etc/ordivon/ordivon-runtime-pg-only.env` and the stable PG Server and Runner paths. Use `packaging/systemd/ordivon-runtime-pg-only.env.example` as a list of configuration inputs, not as an automatically qualified configuration.

The existing independent operator must provision a dedicated private PostgreSQL schema and role, verify the actual source/epoch qualification and migrate any existing state before selecting the service. Keep tokens and DSN private. Do not use the legacy SQLite Registry example, or infer PG qualification from a successfully copied executable.

## 5. Deploy with a receipt

For an existing qualified PG service, follow the PG-native release procedure in [operations.md](operations.md) using the installed operator configuration and exact source identity. Do not invoke the default legacy artifact build or copy binaries into an existing production installation. The first-install/independent-recovery path must also validate database compatibility, exact installed files, service identity and native MCP consumers; a package installation alone is not an acceptance receipt.

## Verification

Verification combines the portable contract, the explicit real-system acceptance path, and the installed service checks below.

## 6. Verify the live service

```bash
scripts/ordivon-runtime-status --health --json
scripts/ordivon-runtime-status --dashboard \
  --source-repo "$(pwd -P)"
scripts/ordivon-runtime-status --diagnose --json \
  --expected-commit "$(git rev-parse HEAD)"
```

Health answers whether the current deployment is safe to operate. Dashboard is the fast human cockpit for release identity, capacity/recovery, Workspace inventory, and bounded Job freshness. Diagnose adds the slower maintenance, storage, Workspace Git, and protocol-compatibility evidence.

## 7. Use the public Tool surface

Connect an MCP client to the configured loopback or authenticated tunnel endpoint. Begin with:

```text
workspace.open
workspace.read
workspace.mutate
workspace.execPlan
job.observe
artifact.read
workspace.diff
workspace.close
```

Before calling `workspace.open`, choose and persist a unique stable `workspaceId` in the real Agent/Run; **it is required**. If the creation response is lost, call `workspace.get` with the same ID rather than creating a new Workspace. Existing Native OPENING-intent reconciliation accepts only an exact same-ID/source replay; a closed, missing, or mismatched physical carrier cannot be presumed safe from a lost Tool response.

The exact Tool names and descriptions are generated in [`reference/tools.md`](reference/tools.md). A complete executable client implementation is available in `scripts/mcp_e2e.py`.

## 8. Recover or remove

- Reconnect to existing work through `workspace.list`, `workspace.get`, `job.list`, and `job.observe`.
- For a **verified legacy SQLite-backed instance only**, observe one Workspace locally without reconciliation with `ordivon-runtime-inspect workspace --database /var/lib/ordivon/registry/registry.sqlite3 --store-root /var/lib/ordivon/runtime --workspace-id <workspace> --pretty`. This CLI path does **not** inspect a PostgreSQL Registry; for a PG instance use its native `workspace.get`, `job.get` and `job.list` projections.
- Back up and restore through `scripts/backup.py` and `scripts/restore.py`.
- Repair only through the documented doctor/repair sequence in [`recovery.md`](recovery.md).
- Release Workspaces through `workspace.close` or the receipted lifecycle tools, never by deleting directories directly.
- For instance retirement, export required state, stop the service, preserve any mandated evidence, then delete the operator-owned state roots described in [`data-and-privacy.md`](data-and-privacy.md).

## Run the bounded Runtime demonstration

The repository includes a small presentation-ready proof that targets the installed loopback service. It does not build or launch a second Runtime and it never prints the bearer token.

```bash
python3 scripts/demo_runtime_flow.py \
  --receipt /tmp/ordivon-runtime-demo.json
```

The demonstration creates a temporary Git source repository from `examples/runtime-demo`, opens an exact-revision Workspace, applies one digest-guarded synchronous `workspace.mutate`, admits a three-step `workspace.execPlan`, recreates the MCP client, replays the exact execution request, recovers the same Job through `job.list`, reads terminal evidence, reviews the structured diff, and compare-and-closes the reviewed `sourceStateDigest`.

Its terminal output is a compact projection of real Runtime responses. The receipt contains selected identities, statuses, timings and digests for media or documentation use; it excludes the bearer token, local source paths, Runtime state roots and unrelated Jobs.
