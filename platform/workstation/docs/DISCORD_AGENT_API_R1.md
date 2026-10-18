# Discord Agent API / Routing R1

This module is the Agent-facing composition layer for the practical Discord provider wave.

It does **not** own Discord transport, credentials, historical export, Gateway state, or
SQLite/FTS internals. Those stay in their natural-owner lanes.

## Model

```
Agent
  |
  v
DiscordAgentAPI
  |----------------------|
  v                      v
DIRECT                  INDEXED
DiscordUserProvider     DiscordArchive / Agent 5 search
(discord.py-self)       (SQLite + FTS + structured filters)
```

Both routes are first-class. The router does not force live/current tasks through the
archive, and it does not force historical/search-heavy work through the provider.

## Route policy

- `current_user`, `guilds`, `guild`, `channels`, `dms`,
  `active_threads`, `pins`, `members`, `status` -> DIRECT.
- `search`, `message`, `context`, `thread`, `timeline`,
  `attachments`, `source`, `coverage`, `resolve`, `neighbors`
  -> INDEXED.
- `history` -> DIRECT by default; `freshness=HISTORICAL` -> INDEXED.

Agents may explicitly override with `route=DIRECT` or `route=INDEXED`.
An impossible override fails with `ROUTE_UNSUPPORTED`.

Fallback is never silent. For dual-route operations, the caller must set
`allow_fallback=True`. The response then marks `fallbackUsed=true`, the route used,
and the source route that failed.

## Compact result envelope

```json
{
  "schemaVersion": 1,
  "kind": "ordivon.discord-agent-api-result",
  "operation": "history",
  "routeRequested": "AUTO",
  "routeUsed": "DIRECT",
  "backend": {
    "id": "provider/discord/direct",
    "kind": "DIRECT_PROVIDER"
  },
  "freshness": {
    "requested": "FRESH",
    "standing": "LIVE_REQUEST"
  },
  "fallbackUsed": false,
  "data": []
}
```

The envelope intentionally says **where the answer came from**. A direct provider result
and a local index result are not silently merged into one freshness claim.

## Example Agent workflows

### Fresh recent messages

```python
await api.execute(
    "history",
    {"channelId": "1505183172474699827", "limit": 50},
    freshness="FRESH",
)
```

AUTO selects the direct discord.py-self provider.

### Historical lexical + structured search

```python
await api.execute(
    "search",
    {
        "query": "\"release blocker\"",
        "guildId": "1134557553011998840",
        "channelId": "1505183172474699827",
        "authorId": "123456789012345678",
        "sinceMs": 1790000000000,
        "hasAttachments": False,
        "limit": 50
    }
)
```

AUTO selects the local FTS/structured index.

### Historical channel timeline

```python
await api.execute(
    "history",
    {"channelId": "1505183172474699827", "limit": 200},
    freshness="HISTORICAL",
)
```

AUTO selects the local index without opening a Discord provider session.

### Explicit fallback

```python
await api.execute(
    "history",
    {"channelId": "1505183172474699827", "limit": 100},
    allow_fallback=True,
)
```

If the direct provider fails and the local index exists, the result is clearly marked as
an indexed fallback. Without `allow_fallback=True`, the direct failure is returned.

## Extension points

Agent 4 Gateway work does not need to be merged into this file. It can later become a
third backend or feed the local index while DIRECT remains the on-demand provider.

Agent 2 DCE work feeds the same local index/import path and therefore requires no special
Agent query vocabulary.

Agent 5 may replace/extend the concrete search engine as long as the indexed backend keeps
the small method contract consumed here.


## History argument compatibility

`history` is dual-route, but the two backends do not support identical pagination
vocabularies. R2 therefore classifies arguments instead of silently dropping them.

Common:
- `channelId`
- `limit`

DIRECT-only provider cursor controls:
- `before` / `beforeMessageId`
- `after` / `afterMessageId`
- `oldestFirst`

INDEXED-only structured history filters / continuation:
- `threadId`
- `authorId`
- `sinceMs`
- `untilMs`
- `cursor`

AUTO rules:
- DIRECT-only arguments select DIRECT.
- INDEXED-only arguments select INDEXED.
- `freshness=HISTORICAL` selects INDEXED when no DIRECT-only cursor is present.
- `freshness=FRESH` cannot be combined with INDEXED-only historical filters.
- Mixing DIRECT-only and INDEXED-only arguments fails with `INVALID_ARGUMENT`.

An explicit route rejects arguments it cannot preserve. Likewise, opt-in fallback only
occurs when the same request is semantically representable on the fallback route. This
prevents a provider failure from turning, for example, `before=<snowflake>` into an
unbounded local timeline query.


## Stable Agent message contract

Backend-native message objects are normalized at the Agent-facing boundary. The stable
core is identical whether a message came from the direct provider or the local index:

- `messageId`
- `guildId`
- `channelId`
- `authorId`
- `content`
- `createdAtMs`
- `editedAtMs`
- `messageType` = canonical Discord numeric message type when known
- `messageTypeName` = canonical type name when known
- `isDm` = stable DM discriminator, derived from `guildId` when absent upstream
- `source` = `DIRECT` | `INDEXED`
- `sourceFreshness` = `LIVE_REQUEST` | `LOCAL_INDEX`
- `observedAtMs` when the index has an observation timestamp

Rich fields remain available when the backend has them: `author`, `attachments`,
`embeds`, `reactions`, `reference`, mentions, state/version metadata and score.

`history` has one outer shape on both routes:

```json
{
  "messages": [],
  "page": {
    "hasMore": null,
    "nextCursor": null,
    "nextBeforeMessageId": null,
    "nextAfterMessageId": null
  },
  "coverage": null
}
```

For direct history the facade does not guess whether another page exists, so
`hasMore=null`. It does expose a deterministic Snowflake continuation anchor from the
last returned message: normally `nextBeforeMessageId`. It uses
`nextAfterMessageId` when the provider's effective order is oldest-first, including the
discord.py-self default produced by an `afterMessageId` request when `oldestFirst` is
omitted.

Indexed history/timeline and thread calls forward the opaque Agent5 `cursor`; a history
request carrying only `cursor` is classified as INDEXED so continuation cannot silently
fall back to the direct provider.

Pins do not expose a provider exhaustion proof. Their page therefore reports
`hasMore=null`, not a false terminal claim, and does not invent a continuation cursor.

Indexed search/timeline/thread/message/context results also normalize their message core,
while retaining index-specific coverage/version metadata.

## Historical bulk acquisition handoff

Agent 2's DCE historical lane is an acquisition path feeding the local index; it is not a
third Agent query route. Agent workflows remain:

```
large historical backfill -> DCE -> local index -> INDEXED queries
fresh/current request      -> discord.py-self -> DIRECT
```

Until the currently reported DCE multi-file CSV defects are closed, the Agent-facing
integration preference is:

- guild / multi-channel bulk: **Json**
- channel/thread bulk where stable message identity matters: **Json**
- Csv: compatibility/search-only single-context input, not the default acquisition format

This keeps the router independent from DCE's internal pagination and avoids treating
identity-lossy multi-channel CSV as a normal indexed truth source.


## Provider R2 E-level direct surface

R4 composes the exact Agent 3 Provider R2 contract and exposes its useful read operations
without requiring Agents to bypass the facade.

Additional DIRECT operations:

- `user(userId)`
- `channel(channelId)`
- `member(guildId, memberId)`
- `channel_threads(channelId)` — Gateway-backed active channel threads
- `archived_threads(channelId, limit, beforeArchiveTimestamp, beforeThreadId, private, joined)` — preserves Provider R4 typed page continuation
- `roles(guildId)`
- `channel_permissions(channelId)`
- `message_current(channelId, messageId)`
- `reaction_users(channelId, messageId, emoji, limit, afterUserId)`
- `thread_members(threadId)`
- `download_attachment(channelId, messageId, attachmentId, outputPath)`

Existing DIRECT operations remain:
`status/current_user/guilds/guild/channels/dms/active_threads/history/pins/members`.

`history` now also preserves the Provider R2 `aroundMessageId` cursor.
`pins` preserves `limit`, `beforeMessageId` and `oldestFirst`.

The capability response marks operations that require an on-demand Gateway-ready provider
instance:

- `active_threads`
- `channel_threads`
- `members`

The facade does not silently open or own the Gateway lifecycle; that remains the Provider /
Gateway owner responsibility. A launcher or higher-level composition may choose the
correct lifecycle based on these requirements.

`message_current` is normalized through the same stable Agent message schema as indexed
`message`. This gives Agents an explicit fresh exact-message path while keeping the
historical/indexed message operation available.


## Full Agent5 P1=C indexed search mapping

The Agent-facing search call forwards the full current Agent5 structured-filter surface:

- guildId
- channelId
- threadId
- parentChannelId
- authorId
- messageType
- hasAttachments
- mentionedUserId
- repliesToMessageId
- isDm
- sinceMs / untilMs
- state
- versionScope
- limit
- cursor

These are mapped deterministically to the index backend snake_case contract. The facade
does not silently omit filters that Agent5 supports.


## Provider R4 archived-thread page contract

The Agent-facing `archived_threads` operation consumes Provider R4's typed page API
when it is available:

`fetch_archived_threads_page(channelId, ...)`

Accepted typed continuation fields are:

- `beforeArchiveTimestamp` for public/private/forum archive-timestamp ordering;
- `beforeThreadId` for joined-private Snowflake ordering;
- legacy `before` only as the Provider R4 alias.

The Provider R4 result is preserved as one envelope:

```json
{
  "threads": [],
  "page": {
    "hasMore": null,
    "cursorKind": "ARCHIVE_TIMESTAMP",
    "nextBeforeArchiveTimestamp": null,
    "nextBeforeThreadId": null
  },
  "mode": "PUBLIC"
}
```

The facade does not translate one cursor kind into the other. Invalid mode/cursor
combinations are left to the typed Provider R4 validation and fail closed.

Compatibility rule: if an older provider lacks the page API, the facade may use
`list_archived_threads` for legacy `before` / `beforeThreadId` calls. It rejects
`beforeArchiveTimestamp` instead of silently discarding or reinterpreting it.
