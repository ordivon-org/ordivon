# DiscordChatExporter Historical Bulk R3

Status: Agent 2 practical-CEX successor / fixture-green / no live credential required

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
2. successful export data is committed under
   `dce-jobs/<jobId>/export/`;
3. when `media=true` and the caller did not choose an external media directory, DCE is
   forced to a separate managed `dce-jobs/<jobId>/media/` root;
4. the receipt stores SHA-256 + size for every Json/Csv data file and every managed media file;
5. rerunning an identical job reuses it only if the committed files still match;
6. missing/tampered files force a real rerun.

Keeping media outside the export-data tree prevents downloaded attachments named
`*.json` or `*.csv` from being misclassified as historical export data.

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
The deterministic local `recordId=dce-csv:<sha256>` binds the source-file SHA-256,
guild/channel context, row ordinal and row content, so equal rows from distinct files do
not collide accidentally.

Do not invent a Discord message ID from CSV.

A single CSV file can use one context:

```bash
uv run python -m workstation.discord_dce_importer \
  --input tests/fixtures/discord_dce_historical_r2/channel.csv \
  --csv-context tests/fixtures/discord_dce_historical_r2/csv-context.json \
  --output /tmp/dce.csv.normalized.jsonl
```

A directory with multiple CSV exports cannot use one global channel context. It must use
`--csv-context-map`, whose keys are relative CSV paths and whose values are
`DceCsvContext` objects. Without that map, multi-file CSV fails instead of silently
attributing every row to one channel.

Directory imports also schema-filter extension-matching files, so downloaded media such
as `media/downloaded.json` is skipped rather than parsed as a DCE export.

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


## Practical falsification successor

Agent 7 independently falsified the frozen R2 candidate at
`git:55dc4707e5a1c5ba2570309b84877d90136cee53` and found three local defects:

1. downloaded media named `*.json` or `*.csv` could be mixed into data discovery;
2. a directory containing multiple CSV exports could be normalized through one global
   channel context;
3. identical rows in distinct CSV source files could receive the same fallback record ID.

The R3 successor closes all three without changing the accepted rich-JSON message contract:

- managed media is physically separated from data output and hashed independently;
- directory import schema-filters extension-matching media;
- multi-file CSV requires an explicit relative-path context map;
- CSV fallback record identity now includes source-file SHA-256.

Executable evidence:

- independent CEX packet:
  `message:discord-agent7-dce-historical-r2-practical-cex-r1:20261009`;
- local RED reproduction:
  `job-01a12151-8f0f-7931-9905-6e689a6aa228` (5/5 expected failures);
- focused successor GREEN:
  `job-01a12154-a42d-7b42-887f-85abb86d8749` (18/18 + Ruff);
- multi-file/media CLI regression:
  `job-01a12155-edd3-7190-9771-4c6b2741673c`;
- Workstation owner CI:
  `job-01a12156-279c-7853-9858-d33add88ef62` (248 pytest + 2 subtests,
  Cloudflare provider 29/29, policy/operations/build green).

Agent 5's existing rich-JSON canonical ingestion contract remains the primary historical
index path. CSV remains a lossy compatibility input and is not promoted to canonical Discord
message identity.


### External media-dir resume rule

A producer-side R3 falsification found one additional local edge case:

- managed media tamper correctly invalidated resume;
- multi-file/partition JSON remained stable;
- but a caller-managed external `mediaDir` could be deleted while the data receipt still
  reused successfully.

The successor deliberately does **not** scan or take ownership of arbitrary external media
directories. Instead, any job with `media=true` and an explicit external `mediaDir`
is non-reusable: rerunning the request executes DCE again.

Managed adapter-owned media continues to use file SHA-256 verification and may resume.

Evidence:

- producer falsification:
  `job-01a12158-cca4-7523-b13d-1278ada47a24`;
- focused RED:
  `job-01a12159-6233-7473-b555-b327360cc509`;
- focused + owner GREEN:
  `job-01a12159-e99b-7d11-b35e-378b5bfbee0e`
  (19/19 focused; 249 pytest + 2 subtests owner-wide; all provider/policy/build checks green).


## Historical direct-message support

Agent 7 raised a historical-DM gap using a synthetic `guildId=null` normalized record.
Exact DCE 2.48 source audit clarified the upstream shape before implementation:

- `ExportDirectMessagesCommand` is the native `exportdm` bulk command;
- DCE resolves DM channels through `Guild.DirectMessages.Id`;
- `Guild.DirectMessages` is a pseudo-guild with `Snowflake.Zero`, name
  `Direct Messages`;
- a Discord DM channel without `guild_id` is parsed with that pseudo-guild ID;
- JsonMessageWriter always serializes the export guild.

Therefore real DCE 2.48 DM JSON uses `guild.id = "0"`, not a null guild object.

Canonical normalization deliberately separates source representation from local query
semantics:

- DCE source evidence remains preserved through
  `export.dceGuildId="0"` and `export.dceGuildName="Direct Messages"`;
- `DirectTextChat` / `DirectGroupTextChat` records normalize to
  `guildId=null`, `guildName=null`, `isDm=true`;
- ordinary guild-channel records retain their real guild ID and `isDm=false`;
- inconsistent DCE shapes (pseudo-guild 0 on a non-DM channel, or a direct channel with a
  nonzero guild) fail import rather than being guessed.

The export adapter also supports:

```text
targetKind=direct_messages -> DiscordChatExporter.Cli exportdm
```

No target ID is used for `exportdm`.

Source audit:
`job-01a1215b-9516-7da0-b6fb-074a93facccb`

RED:
`job-01a1215d-7e6f-7230-8f69-ae9615972e55`

Producer GREEN / DM JSONL smoke:
`job-01a12161-8498-7300-b45a-012ea5119fbc`

The resulting fixture record has:

```json
{
  "guildId": null,
  "isDm": true,
  "channelType": "DirectTextChat",
  "export": {
    "dceGuildId": "0",
    "dceGuildName": "Direct Messages"
  }
}
```

Agent 5's current canonical search model already defines `is_dm=true` by nullable
`messages.guild_id`. Its historical admission therefore needs a narrow consumer-side
change to accept null `guildId` only when the normalized record is explicitly a direct
channel and `isDm=true`. That patch remains Agent 5-owned.


## Atomic normalized-output commit

Agent 7 exact review found that the previous JSONL writer could expose partial history at the
final output path when a later file in a multi-file normalization batch failed.

Independent CEX:
`message:discord-agent7-dce-r4-exact-review-r1:20261009`
`job-01a12167-1ce4-7710-bdba-def0a154b248`

The writer now follows a fail-closed commit sequence:

1. create a unique sibling temporary file;
2. fully consume the export iterator into that temporary file;
3. flush and `fsync` the temporary file;
4. commit with `os.replace(temp, final)` only after iteration finishes;
5. remove the temporary file on any exception.

Consequences:

- first failed normalization leaves no new final JSONL;
- failed rerun preserves an already-valid final artifact byte-for-byte;
- successful normalization still replaces the final path atomically and returns the final
  SHA-256/count.

This is an artifact-commit repair only. It does not alter the normalized historical record
schema, DCE source fidelity, DM normalization, or Agent 5 canonical ingestion contract.
