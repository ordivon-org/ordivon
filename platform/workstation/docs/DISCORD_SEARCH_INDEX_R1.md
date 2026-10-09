# Discord Local Search / Index R1

Governing product decision: Human Baseline R2, P1=C.

This lane provides practical local **FTS + structured filters** for Agent tasks. It is optional alongside direct provider reads; Agents do not need to round-trip every request through the archive.

## API

Primary storage/search object:

`workstation.discord_archive.DiscordArchive`

Import/index operations:

- `import_dce_text(...)`
- `import_dce_file(...)`
- `archive_attachment_bytes(...)`
- incremental delete/checkpoint operations already present in F2

Search:

```python
archive.search(
    query='"release gate"',
    guild_id='...',
    channel_id='...',
    thread_id='...',
    parent_channel_id='...',
    author_id='...',
    message_type='Reply',
    has_attachments=True,
    mentioned_user_id='...',
    replies_to_message_id='...',
    is_dm=False,
    since_ms=...,
    until_ms=...,
    state='PRESENT',
    version_scope='CURRENT',
    limit=50,
    cursor=None,
)
```

`query` is SQLite FTS5 syntax. Phrase and prefix queries are supported, for example:

- `"release gate"`
- `releas*`
- `foo AND bar`

Structured filters compose with FTS.

## Filter semantics

- `guild_id`: exact guild.
- `channel_id`: exact channel.
- `thread_id`: exact thread channel.
- `parent_channel_id`: messages whose current channel has that parent container; useful for thread/forum-parent queries.
- `author_id`: exact author.
- `message_type`: Discord numeric message type or a known DCE name such as `Default` or `Reply`.
- `has_attachments`: current attachment relation exists / does not exist.
- `mentioned_user_id`: user mention relation.
- `replies_to_message_id`: reply target.
- `is_dm`: `guild_id IS NULL` / `IS NOT NULL`.
- `since_ms`, `until_ms`: created-time bounds.
- `state`: PRESENT / DELETED / ANY.
- `version_scope`: CURRENT / ALL_OBSERVED.

The result echoes normalized filters and reports FTS strategy/ranking so Agent routers do not have to infer query behavior.

## Message type normalization

DCE names are normalized to Discord numeric message types where known. Existing raw type remains retained in normalized message JSON. Unknown names are not silently accepted as a search filter.

## Attachment integrity

A verified local blob relation is durable across ordinary message edits.

For the same attachment ID:

- equal known size: preserve ARCHIVED relation;
- unknown incoming size: preserve existing verified size/blob relation;
- known incompatible size: fail the import transaction with `AttachmentIdentityConflict`;
- zero-byte size is a real known size and remains `0`, never treated as missing;
- removed attachment becomes historical/non-current rather than deleting archived evidence.

This prevents a current projection from claiming ARCHIVED bytes that contradict the known current attachment size.

## Pagination

Search cursors remain opaque and bind:

- normalized query/filter fingerprint;
- archive high-water;
- FTS/index high-water;
- internal next position.

Changing a structured filter invalidates the cursor. Archive/index mutation returns `CURSOR_STALE`.

## Coverage

Coverage/provenance data remains available as useful metadata. It is not required before an Agent may run or use a search result under Human Baseline R2.

## Smoke benchmark

Run from `platform/workstation`:

```bash
uv run python -m scripts.discord_search_smoke --messages 2000
```

The smoke benchmark has no fragile latency threshold. It reports deterministic result counts plus import/FTS/structured query timings for local comparison.
