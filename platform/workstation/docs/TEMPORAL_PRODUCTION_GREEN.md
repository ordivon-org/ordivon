# Temporal production substrate — green cutover complete

Workstation owns the generic node-local lifecycle and PostgreSQL/pgBackRest realization for the production self-hosted Temporal substrate. Temporal owns durable workflow state and semantics; Workstation does not acquire workflow authority by operating the local service.

> Currentness: the historical Agent Automation dev cluster on `127.0.0.1:7233` is retired; current Agent Automation worker source targets the PostgreSQL-backed production cluster on `127.0.0.1:17233`. Live availability still requires current Temporal/systemd readback. See `TEMPORAL_BLUE_RETIREMENT.md`.

## Current cluster boundary

The historical Agent Automation dev cluster on `127.0.0.1:7233` is retired. New/current Agent Automation worker source targets `127.0.0.1:17233` with PostgreSQL persistence. The completed cutover did not fabricate or bulk-import old Workflow Event History; archived blue/dev history remains historical evidence only.

## Persistence

- server: Temporal 1.31.2;
- SQL plugin: `postgres12`;
- core DB: `temporal`, schema 1.19;
- visibility DB: `temporal_visibility`, schema 1.14;
- PostgreSQL substrate: Workstation-managed local PostgreSQL/pgBackRest;
- schema authority: the exact Temporal 1.31.2 `temporal-sql-tool` plus exact upstream schema directory.

## Ports

All endpoints are loopback-only during green acceptance:

- frontend gRPC `17233`;
- frontend HTTP `17243`;
- history `17234`;
- matching `17235`;
- internal worker `17239`;
- metrics `29092`;
- pprof `17936`.

No public ingress, TLS termination, or multi-node membership is claimed by this slice.

## Historical cutover gate

Before the completed blue→green cutover, new workflow admission was blocked until all of the following were independently true: schema versions exact, service stable, cluster health passes, namespace exists, real Workflow execution passes, PostgreSQL backup/recovery is proven, and the old cluster's active workflows have an explicit drain/bootstrap disposition.
