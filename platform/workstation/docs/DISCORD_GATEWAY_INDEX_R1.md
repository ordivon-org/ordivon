# Discord Gateway -> Canonical Index R1

This document describes the Agent 5 consumer for Agent 4 normalized Gateway events.

## Contract

Input records use:

`kind = ordivon.discord.gateway-event`

The storage layer consumes the data contract only. It does not import or depend on the
Agent 4 Gateway implementation module.

Public method:

```python
archive.import_gateway_events(events)
```

A batch is transactional. Event identity is `eventId`; replay of an identical event is
idempotent. Rebinding the same event ID to different bytes raises
`GatewayEventIdentityConflict`.

## Materialized event families

### Messages

`message.create`

- creates/updates guild/channel shells as needed;
- enters canonical `messages` / `message_versions`;
- updates attachments, reactions, mentions and reply edges;
- is indexed immediately through the existing FTS triggers.

`message.update`

- merges a partial raw Gateway edit into the current indexed version;
- preserves relation fields that are absent from the partial edit;
- creates another observed message version when semantic state changes;
- returns `refreshRequired` rather than inventing state when the target message is not
  indexed.

`message.delete` / `message.bulk_delete`

- write durable message tombstones;
- mark known canonical messages DELETED;
- retain delete truth even when the historical message has not been imported yet.

A later DCE backfill of a message that already has a Gateway tombstone retains the
historical content/version but does not revive PRESENT state.

### Reactions

Reaction add/remove/clear/clear-emoji updates the aggregate reaction projection when the
message is already indexed. Unknown-message reaction events remain raw evidence and
request refresh/reconciliation.

### Threads

Thread create/update/join/remove may refresh thread metadata when the event carries a
current thread payload. Thread delete is retained as evidence and requests refresh because
the current canonical thread schema does not yet model a distinct deleted state.

### Evidence-only events

Gateway lifecycle events, raw diagnostic dispatches, and thread-member events are retained
as raw evidence but are not promoted into unrelated query truth.

## Provenance

Each admitted event is retained as:

- event kind derived from the normalized event type;
- `evidenceKind = GATEWAY_EVENT_ENVELOPE`.

Message create/update also emit a child message observation:

- `GATEWAY_MESSAGE_SERIALIZED` for create;
- `GATEWAY_MESSAGE_PARTIAL_MERGE` for partial update.

`conversation.source(messageId)` returns both version-linked evidence and root
message-addressed events, so an Agent can inspect the direct event envelope that caused a
projection change.

## High-water and coverage

A newly admitted Gateway event advances archive/index high-water. Existing historical
coverage rows are not rewritten or promoted. If an older coverage proof no longer matches
current high-water, search reports it as stale and continues to return ordinary results.

Gateway ingestion is therefore a practical incremental update path, not a completeness
claim.

## Refresh law

The return envelope includes `refreshRequired`.

A refresh request means the event is valuable evidence but does not contain enough
information to safely reconstruct the canonical projection. Integration may use the direct
provider or a historical fetch to reconcile it.

No event is silently guessed into a stronger state than its payload supports.

## Gateway checkpoint freshness / gap signal

Agent 5 can also consume Agent 4 checkpoint snapshots:

```python
archive.observe_gateway_checkpoint(checkpoint)
archive.gateway_freshness()
```

Accepted checkpoint kind:

`ordivon.discord.gateway-checkpoint`

The latest checkpoint is projected into `search(...).retrieval.gatewayLive`.

Standing values:

- `UNKNOWN`: no checkpoint has been observed;
- `OBSERVED_NO_GAP`: the observed checkpoint reports `dropped_event_count == 0`;
- `GAP_DETECTED`: the observed checkpoint reports one or more dropped queue events.

The projection includes:

- dropped event count;
- last Gateway sequence;
- session digest;
- last event ID/type/time;
- ready standing;
- local observation time.

This is deliberately **not** a completeness proof. A zero drop count only means the
observed local Gateway queue did not report drops in that checkpoint lineage. Other
acquisition gaps may still exist.

Checkpoint/freshness updates do not advance message-corpus archive/index high-water. They
therefore do not invalidate search pagination or historical coverage merely because runtime
freshness metadata changed.

## Gateway batch ordering identity

`import_gateway_events()` treats caller order as part of batch identity.

For events with both a non-null `sessionDigest` and `gatewaySequence`, sequence values
must be monotonic non-decreasing within that session for the batch. A backwards move is
rejected before an ingest run or raw event is written.

Equal sequence values are allowed because one Gateway dispatch may yield more than one
distinct normalized semantic event.

For message create/update observations in one admitted batch, a later qualified observation
may override regressing `observedAt` only when the previous current observation for that
message was also established in the batch under the same non-null `sessionDigest` /
`gatewaySequence` domain. In that qualified lineage, validated Gateway order controls the
current projection and `observedAt` remains evidence-time metadata.

A different session, a new ingest batch, or an event without sequence qualification does
not inherit that authority. Those cases fall back to the ordinary evidence-time/state
currentness rule.

When sequence is unavailable, Agent 5 does not invent an order. The exact caller order is
bound into the batch source digest, so two differently ordered batches cannot share one
ingest identity while producing different canonical outcomes.

This is a batch-local ordering invariant. It does not claim a persisted cross-process,
cross-batch, or cross-session Gateway sequence authority.
