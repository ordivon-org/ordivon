# Discord Canonical Archive R1

Status: WAVE 1 SOURCE CANDIDATE / SYNTHETIC-ONLY / NO LIVE CREDENTIAL EFFECT

Canonical Work: `work:ordivon:discord-user-read-projection-r1:20261009`

## Purpose

This is the smallest local canonical archive for the Discord User Read Projection:

```text
historical/incremental ingress
  -> immutable acquisition evidence
  -> append-only observed message versions
  -> normalized current projection
  -> derived SQLite FTS5
  -> coverage-aware conversation reads
```

It is not a Discord transport, credential owner, n8n workflow, vector database, or remote multi-user service.

The natural owner is Workstation because the archive is local workstation state and the existing Discord provider boundary already lives under `platform/workstation`. Host and Harness keep their existing authority boundaries; no new service is introduced.

## Truth model

The storage layers are intentionally different.

- `raw_events`: immutable acquisition evidence. DCE JSON is labeled `DCE_EXPORT_JSON`, not raw Discord API truth.
- `message_versions`: append-only semantic observations. An identical semantic observation reuses the version and adds provenance; an edit creates a new version.
- `messages`: mutable current projection pointing to one observed version.
- `coverage` / `coverage_gaps` / `checkpoints`: epistemic and acquisition facts.
- `message_versions_fts`: disposable derived FTS5 index. It is never canonical truth.
- `blobs`: content-addressed attachment bytes outside SQLite; attachment rows only relate metadata to verified local content.

A DCE snapshot that no longer contains a previously observed message is not delete evidence. Only an explicit delete event or a separately qualified reconciliation rule may create a tombstone.

## Snowflake identity and ordering

All Discord IDs are persisted and projected as decimal `TEXT`. This avoids JavaScript/double precision loss and keeps round trips exact.

Plain lexical Snowflake ordering is forbidden. The archive derives a local zero-padded 20-character decimal order key for numeric ordering while retaining the original ID unchanged.

## FTS5

There is one external-content FTS5 table over append-only `message_versions.content`.

```text
CURRENT
  FTS -> version -> message
  WHERE messages.current_version_pk = version.version_pk

ALL_OBSERVED
  FTS -> every observed version
```

This gives current and historical lexical retrieval without maintaining two indexes or deleting old lexical evidence after edits/deletes.

The index is checked with FTS5 external-content `integrity-check` using rank=1. A missing/stale/inconsistent index blocks trusted negative claims. Rebuild is derived from canonical `message_versions`.

Wave 1 uses `unicode61`. It does not claim exhaustive arbitrary substring/CJK behavior beyond that tokenizer contract.

## DCE importer boundary

The importer retains the exact DCE export text as a root raw event and records a digest/source identity. Per-message evidence is linked to that root.

DCE fields are normalized conservatively:

- guild/channel/message/user IDs remain exact decimal strings;
- `channel.categoryId` is preserved semantically as `parent_container_id`, not assumed to be a Discord category;
- DCE thread types additionally populate `threads(parent_channel_id)`;
- `messageCount` is an observed export count, never a completeness oracle;
- `dateRange`/filters/content representation are provenance, not completeness proof;
- a reference edge is created only when `reference.messageId` is explicit;
- attachments default to `METADATA_ONLY`;
- raw exporter feature fidelity can remain PARTIAL/UNKNOWN independently of message pagination.

## Attachment store

Normalized attachment rows do not depend on volatile signed Discord CDN query strings. Public projection strips query/fragment capability material.

Bytes are stored under:

```text
<blob-root>/sha256/<aa>/<bb>/<full-sha256>
```

Admission is:

1. verify expected size when known;
2. hash bytes;
3. write a temporary file;
4. fsync;
5. atomically rename to the digest path;
6. verify/reuse an existing digest-addressed blob;
7. update attachment relation and coverage fact in one SQLite transaction.

Filename is metadata, not filesystem identity. Duplicate content shares one blob.

## Checkpoint law

Checkpoint advancement never precedes durable event/data state.

For the incremental delete prototype, raw event, tombstone and checkpoint are written in one SQLite transaction. If checkpoint handling fails, the whole transaction rolls back.

Checkpoints carry exact oldest/newest Snowflakes plus numeric-safe order keys. A cursor answers “where to continue”; it is not completeness proof.

## Coverage law

The public standing vocabulary is:

- `SNAPSHOT_COMPLETE`
- `TEMPORALLY_COMPLETE`
- `PARTIAL`
- `UNKNOWN`

Storage keeps dimensional evidence instead of only the enum: scope discovery, requested/observed boundaries, thread counts, bounded failures, pagination terminal proof, filter/content representation, raw evidence/fidelity, attachments, continuity, high-water marks and typed gaps.

Strict aggregation:

- an unbounded/unknown discovery gap forces `UNKNOWN`;
- `PARTIAL` is allowed only for bounded identified omissions;
- a complete standing requires discovery plus lower/upper/pagination proofs and no relevant gap;
- attachment-byte completeness is separate from text/message completeness;
- temporal completeness additionally requires proven continuity.

A zero-hit lexical query supports an absence claim only when the relevant scope is complete for that predicate, FTS is current/integrity-green, the stored representation matches the predicate, no filter excluded content, and no relevant gap exists.

## Local conversation projection

The Python candidate exposes the semantic surface expected by Retrieval/MCP without starting another service:

- `resolve`
- `search`
- `message`
- `context`
- `thread`
- `timeline`
- `attachments`
- `coverage`
- `source`
- `neighbors`

Normal source/attachment responses return evidence references, hashes, local blob identity and redacted locators. They do not return raw evidence payloads, Authorization material, cookies, tokens, or signed CDN query parameters.

## Migration strategy

Migrations are forward-only numbered SQL files. Before a future destructive/copy-style migration of a real archive:

1. take a separate backup;
2. apply the numbered migration transactionally where SQLite permits;
3. run `PRAGMA foreign_key_check`;
4. run `PRAGMA integrity_check`;
5. run FTS external-content integrity verification;
6. rebuild/compare the derived FTS when its schema/tokenization changed;
7. run deterministic import/query/replay fixtures.

Large table rewrites require explicit disk-headroom planning; row-count equality alone is not projection equivalence.

## PostgreSQL hold / migration trigger

Message count or database size alone does not earn PostgreSQL.

Revisit PostgreSQL only after measured pressure demonstrates at least one of:

- independent concurrent writers cannot be serialized through the local writer without violating latency/SLO;
- the archive becomes a multi-machine/shared service rather than local state;
- sustained `SQLITE_BUSY`/write-queue/checkpoint starvation is operationally material;
- backup/restore/migration windows for the single-file archive exceed an explicit operational bound;
- server-side multi-user authorization/connection pooling/HA/replication is required;
- concrete query workloads need PostgreSQL-specific indexing/JSON/aggregation capabilities that SQLite cannot meet acceptably.

Vector search remains an optional derived fuzzy entry point and cannot become archive truth.

## Wave 1 boundaries

- Synthetic/public fixtures only.
- No Discord credential is required or accepted.
- No live Discord call is performed by this candidate.
- No merge, publication, provider effect or protected-branch authority is implied by an isolated candidate commit.
- PostgreSQL and vector storage remain HOLD.


## Wave 3 F2 successor laws

The Wave 3 narrow successor adds a forward migration rather than rewriting migration 001.

### Stable pagination

A search continuation is an opaque local cursor bound to the complete query fingerprint,
the archive high-water sequence, the FTS index high-water sequence, and the next
position. The archive fetches one extra row to prove `hasMore`. A cursor is rejected
as `CURSOR_STALE` after a relevant archive/index mutation and as `INVALID_CURSOR`
when reused for a different query/filter/scope/page-size contract. No public caller is
asked to manage SQLite OFFSET state.

### Durable attachment relations

Attachments have an explicit current/historical projection. Re-projecting an edited
message does not delete attachment rows. The same attachment ID is upserted while an
existing verified CAS digest/blob relation remains authoritative. If a later message
version omits an attachment, its relation becomes non-current but remains auditable
with historical attachment projection.

Canonical `coverage.attachment_stored` is derived from current F2 attachment rows
whose bytes are actually `ARCHIVED`; an upstream acquisition copy count cannot
upgrade F2 CAS truth.

### Coverage proof identity

DCE artifact bytes and coverage proof are distinct evidence identities. Each normalized
coverage manifest receives an immutable manifest digest, and the combination of source
artifact digest + scope + manifest digest receives a `coverageProofDigest`.
`coverage.current_proof_digest` points to the exact proof currently governing that
scope.

Therefore:

- same artifact + same proof may be idempotent;
- same artifact + changed proof is a new canonical evidence observation;
- a UNKNOWN/PARTIAL -> COMPLETE transition advances archive high-water and cannot be
  reported as an idempotent artifact replay;
- negative-search support reads the currently bound durable proof identity.
