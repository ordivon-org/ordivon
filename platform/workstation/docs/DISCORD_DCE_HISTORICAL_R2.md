# DiscordChatExporter Historical Bulk R2

Status: Agent 2 implementation candidate / fixture-green / no live credential required

Canonical Work: `work:ordivon:discord-user-read-projection-r1:20261009@rev12`

## Purpose

This lane makes DiscordChatExporter a practical historical bulk component rather than a
completeness oracle.

```text
DiscordChatExporter
  -> Json/Csv export files
  -> discord_dce_importer
  -> ordivon.discord.historical.message.r1 JSONL/records
  -> Agent 5 search/index
  -> Agent 6 direct+indexed API
```

The adapter is deliberately separate from the primary discord.py-self provider and from
the search/index implementation.

## Exact upstream binding

Current audit on 2026-10-09:

- latest release: **2.48**
- release tag commit: `905489b01b5523719082275c34c232fc47f827c6`
- current `prime` head: `6cfcae57356a9d8f50e2d5397802c16826afec75`

Release 2.48 is the execution compatibility baseline. The current prime commit is retained
as currentness evidence; the adapter does not silently bind to unreleased prime behavior.

Source-currentness Runtime receipt:

- `job-01a12117-a124-72d1-9640-8a87ed1267c5`
- `job-01a12118-37a9-74f3-980c-3f488f6c589b`

The audited 2.48 CLI provides:

- `export --channel <snowflake>` for a channel or thread;
- `exportguild --guild <snowflake>` for server-wide bulk;
- `--after` / `--before`;
- `--include-threads None|Active|All`;
- `--parallel`;
- `--partition`;
- `--reverse`;
- `--markdown`;
- `--media`, `--reuse-media`, `--media-dir`;
- `--utc`;
- `DISCORD_TOKEN` as the native token environment variable.

## Source files

- `workstation/discord_dce_adapter.py`
- `workstation/discord_dce_importer.py`
- `tests/test_discord_dce_historical.py`
- `tests/fixtures/discord_dce_historical_r2/`

No Agent 3 provider file or Agent 5 search/index file is modified.

## Export adapter

A job is represented by `DceExportRequest`.

Supported target kinds:

- `channel`
- `thread`
- `guild`

A thread is exported with DCE's normal `export --channel <thread-id>`; recursive
thread inclusion is disabled for a thread target.

Guild jobs use `exportguild` and may request `includeThreads=All`.

Example command contract:

```bash
uv run python -m workstation.discord_dce_adapter command \
  --request tests/fixtures/discord_dce_historical_r2/request-channel.json \
  --output-dir /tmp/dce-output
```

Actual execution:

```bash
# Credential bootstrap is Agent 8's lane. DCE 2.48 reads DISCORD_TOKEN natively.
uv run python -m workstation.discord_dce_adapter export \
  --request request-channel.json \
  --state-dir /path/to/state \
  --executable /path/to/DiscordChatExporter.Cli
```

The generated argv does not need `--token`; the DCE process inherits its configured
environment.

### Practical resume

Resume is intentionally job-granular:

1. request fields + the 2.48 execution identity are hashed;
2. successful export files are committed under
   `dce-jobs/<jobId>/export/`;
3. the receipt stores SHA-256 + size for every Json/Csv data file;
4. rerunning an identical job reuses it only if all files still match;
5. missing/tampered files force a real rerun.

This avoids reimplementing DCE's internal paginator while making normal Agent bulk jobs
restartable.

## Importer / Agent 5 handoff

### JSON is the primary path

DCE Json retains message IDs and rich metadata. Each message maps to:

`kind = ordivon.discord.historical.message.r1`

Important normalized fields:

- `recordId`
- `messageId`
- `guildId`, `channelId`, `threadId`, `parentId`
- `channelType`
- `authorId`, `authorName`, `author`
- `timestamp`, `editedTimestamp`
- `messageType`, `isPinned`
- `content`
- `hasAttachments`, `attachmentCount`, `attachments`
- `embeds`, `stickers`, `reactions`, `mentions`
- `reference`
- `forwardedMessage`, `interaction`, `inlineEmojis`
- `rawMessage`
- export source path, source-file SHA-256, ordinal and DCE source identity.

`rawMessage` is the exact message object from the DCE Json projection. It is not claimed
to be an untouched raw Discord API object.

### CSV is deliberately lossy

DCE 2.48 CSV columns are exactly:

`AuthorID,Author,Date,Content,Attachments,Reactions`

It does **not** contain:

- message ID;
- guild/channel identity;
- reply/reference identity;
- structured mention/embed/sticker metadata.

Therefore CSV import requires explicit `DceCsvContext` and emits
`fidelity=DCE_CSV_LOSSY_NO_MESSAGE_ID` with `messageId=null`.
A deterministic local `recordId=dce-csv:<sha256>` is generated for indexing.

Do not invent a Discord message ID from CSV.

Example:

```bash
uv run python -m workstation.discord_dce_importer \
  --input tests/fixtures/discord_dce_historical_r2/channel.csv \
  --csv-context tests/fixtures/discord_dce_historical_r2/csv-context.json \
  --output /tmp/dce.csv.normalized.jsonl
```

## Agent 5 mapping recommendation

The normalized record is intentionally backend-neutral.

Recommended structured index fields:

- exact IDs: guild/channel/thread/message/author;
- timestamps: current + edited;
- message type/pinned;
- attachment presence/count;
- reply target from `reference`;
- mention IDs;
- content to FTS;
- raw DCE projection retained as optional evidence.

For JSON, the stable natural key is `(channelId, messageId)`.

For CSV, use `recordId`; it is text-search compatibility data, not canonical Discord
message identity.

## Agent 6 routing recommendation

Use DCE historical bulk when:

- a user asks for large historical backfill;
- a server/channel/thread needs one-time indexing;
- bulk export is cheaper than repeated direct provider calls.

Use Agent 3 direct provider for current/fresh reads and data DCE does not expose well.

The Agent-facing router should not make callers reason about DCE pagination.

## Current limits

- DCE Json is a transformed exporter projection, not raw Discord API truth.
- CSV is search-oriented and identity-lossy.
- Guild Json is preferred over guild CSV because each Json file carries guild/channel IDs.
- DCE's user-thread search semantics remain upstream behavior; this R2 adapter does not
  recreate or certify them.
- Resume is per export job, not per internal Discord page.
- Installing and credentialing the DCE executable belongs to Agent 8.
- Index schema/storage internals belong to Agent 5.

## Verification

Focused TDD:

- RED: `job-01a1211a-cdbd-7251-a049-ba04c4f0e639`
- GREEN: `job-01a1211d-2804-7d70-b1d7-9c6442d3128f`

The focused suite covers command generation, channel/thread/guild targets, resume/tamper,
failure behavior, Json rich mapping, thread identity, CSV lossiness, directory import,
JSONL output, and input validation.
