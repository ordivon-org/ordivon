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

INDEXED-only structured history filters:
- `threadId`
- `authorId`
- `sinceMs`
- `untilMs`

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
