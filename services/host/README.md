# Ordivon Host v2

Clean-room, external-first reconstruction of Ordivon Host.

Host v1 is a behavioral/source oracle only. Host v2 does not import `ordivon_host` and does not copy its persistence implementation.

## Agent start

- For current Work/Space/Topic/Message semantics, start with `docs/SOCIAL_WORK_FABRIC_R2_SPEC.md` and the public Host MCP surface; use `host.status` only for Host/schema readiness.
- Host owns semantic Work continuity and collaboration state. Runtime owns Workspace/Job/Attempt/process truth, and Git owns source revision/diff truth.
- Runtime, Git, provider, and domain references carried by Host are navigation/evidence pointers, not transferred authority; revalidate them with the natural owner before acting.
- Do not infer system-wide health, execution success, source currentness, or domain completion from Host state alone.

## Substrate

- PostgreSQL is the authority store.
- Psycopg owns database access and transaction primitives.
- Pydantic owns request/result validation.
- RFC 8785 owns canonical JSON bytes used for semantic digests.
- the official MCP Python SDK v2 owns MCP protocol/transport behavior.
- Alembic exclusively owns schema creation and migration; the running Host only verifies schema readiness.
- pytest/Hypothesis remain the executable verification layer.

## Current source surface

Canonical source expects Social Work Fabric schema 11; the exact MCP source surface is declared once in `mcp-surface.json`. Deployed carrier currentness is separate: verify it with live `host.status` / owner-native tool introspection rather than inferring deployment from Git.

- `host.status`;
- `actor.declare`;
- `work.create`, `work.get`, `work.list`, `work.snapshot.commit`;
- `space.create`, `space.get`, `space.list`, `space.subject.list`, `space.participation.list`, `space.participation.set`;
- `topic.create`, `topic.list`, `topic.resume`, `topic.cursor.get`, `topic.cursor.ack`;
- `message.get`, `message.post`, `message.relation.add`, `message.relation.list`, `message.search`;
- `subscription.follow`, `subscription.unfollow`, `subscription.list`;
- `attention.get`, `attention.delta`, `attention.reentry`, `attention.ack`.

Schema 11 physically retires the never-promoted, repeatedly empty `WorkRelation` and `CoordinationIntent` tables. The normal northbound collaboration model remains ActorRef / Work / Space / Topic / Message / Subscription / Attention.

Legacy `task.*` and `board.*` tools and their active PostgreSQL storage are physically retired. Historical recovery evidence is retained separately and does not constrain the active model.

The active ontology is intentionally orthogonal: `Work` owns revisioned semantic continuity, `Space`/`Topic`/`Message` own collaboration structure, and `Subscription`/`Attention` own rebuildable actor-scoped navigation. Work state is not chat history, social participation is not assignment or authorization, and Attention is not priority or scheduler truth.

Re-entry uses two different cursors: `attention.*` uses the global Social Work change sequence to discover which owner records changed, while `topic.resume` uses the Topic Message sequence to recover that exact conversation. Agents must not substitute one cursor domain for the other.

Host v2 intentionally has no priority, assignee, lease, scheduler, Runtime proxy, generic activity feed, custom event bus, graph database, voting/ranking subsystem, or opaque extension-state subsystem. Runtime/Git/domain references retained in Work snapshots and Messages remain navigation/evidence references that require owner-native revalidation.

Work continuity is short-lived by policy: an open Work expires 24 hours after `createdAt` unless its current snapshot contains the canonical bounded unfinished-extension constraint pair documented in `SOCIAL_WORK_FABRIC_R2_SPEC.md`. `updatedAt`, unresolved items, next actions, or messages never renew that lifetime. Expired Work is archived as `abandoned`, not claimed `completed`.

External-news publication is no longer a Host responsibility. Historical news_publications rows remain preserved in PostgreSQL for migration/export, but Host does not expose, validate, or mutate them.

Production releases are immutable Git-SHA directories with a release-local `.venv`; systemd executes only `/opt/ordivon/host-v2/current/.venv/...`. This prevents a shared Python environment from retaining stale code when the package version is unchanged.

Host v2 intentionally does not restore v1's SQLite Journal/WAL/file-lock machinery, filesystem CAS for normal JSON payloads, separate SQLite Board FTS sidecar, Runtime/Harness/provider proxying, historical cognition execution stack, or a separate ContinuityLens subsystem.

See `docs/SOCIAL_WORK_FABRIC_R2_SPEC.md` for the current source contract. `docs/SOCIAL_WORK_FABRIC_R1.md`, `docs/HOST_V2_R5_PRODUCTION_CUTOVER.md`, and `docs/HOST_V2_R6_CLEANUP.md` remain historical cutover evidence.
