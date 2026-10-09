# Discord user-account provider R1

Status: implementation candidate.

## Decision baseline

The Human-selected provider priorities are Agent usability, maintenance activity, maturity, and
broad capability. User-token-based providers are allowed. Least-authority is not a product
objective.

R1 uses `discord.py-self==2.1.0` as the primary general Discord provider because it provides
one Python/async surface for Discord user REST and Gateway functionality while retaining the
breadth needed for future read and write work.

DiscordChatExporter remains a separate mature bulk-history component. Vencord/Vesktop and other
projects remain reusable Lego rather than mandatory dependencies.

## Credential loading

The provider accepts the first configured source in this order:

1. explicit `--token-file`;
2. `ORDIVON_DISCORD_TOKEN_FILE`;
3. `ORDIVON_DISCORD_USER_TOKEN`;
4. `~/.config/ordivon/discord/user-token`.

The file/env distinction is operational, not an authority boundary. Agents may change the
mechanism if another mature provider/runtime integration is more reliable.

## Install

From `platform/workstation`:

```bash
uv sync --group discord
```

The pinned provider package is `discord.py-self==2.1.0`.

## One-shot Agent interface

Run the provider through the Discord dependency group:

```bash
uv run --group discord python -m workstation.discord_user_provider status
uv run --group discord python -m workstation.discord_user_provider current-user
uv run --group discord python -m workstation.discord_user_provider user --user-id <id>
uv run --group discord python -m workstation.discord_user_provider guilds
uv run --group discord python -m workstation.discord_user_provider channel --channel-id <id>
uv run --group discord python -m workstation.discord_user_provider channels --guild-id <id>
uv run --group discord python -m workstation.discord_user_provider messages --channel-id <id> --limit 200
uv run --group discord python -m workstation.discord_user_provider message --channel-id <id> --message-id <id>
uv run --group discord python -m workstation.discord_user_provider threads --guild-id <id>
uv run --group discord python -m workstation.discord_user_provider channel-threads --channel-id <id>
uv run --group discord python -m workstation.discord_user_provider archived-threads --channel-id <id> --before-archive-timestamp <ISO8601>
uv run --group discord python -m workstation.discord_user_provider archived-threads --channel-id <id> --private --joined --before-thread-id <snowflake>
uv run --group discord python -m workstation.discord_user_provider private-channels
uv run --group discord python -m workstation.discord_user_provider pins --channel-id <id>
uv run --group discord python -m workstation.discord_user_provider member --guild-id <id> --member-id <id>
uv run --group discord python -m workstation.discord_user_provider members --guild-id <id> --limit 1000
uv run --group discord python -m workstation.discord_user_provider reaction-users --channel-id <id> --message-id <id> --emoji "👍"
uv run --group discord python -m workstation.discord_user_provider thread-members --thread-id <id>
uv run --group discord python -m workstation.discord_user_provider roles --guild-id <id>
uv run --group discord python -m workstation.discord_user_provider permissions --channel-id <id>
uv run --group discord python -m workstation.discord_user_provider attachment-download --channel-id <id> --message-id <id> --attachment-id <id> --output <path>
```

All commands are on-demand. The provider opens Gateway state only for operations that need
Gateway-backed cache/member behavior; it is not a permanent daemon.

## Current read surface

R1 exposes:

- current account identity and direct user lookup;
- guild enumeration/details with JSON-safe owner projection;
- guild channel enumeration/details;
- private channel/DM enumeration with stable 1:1/group recipient IDs and recipient summaries;
- channel/thread message history with before/after/around positioning;
- direct message lookup;
- Gateway-backed active guild/channel thread enumeration;
- REST-backed archived public/private/joined thread enumeration where the channel supports it;
- mode-correct archived-thread pagination: archive-timestamp cursor for public/private/forum and
  thread-ID cursor only for joined-private enumeration;
- forum/post metadata exposed through channel/thread serialization, including tags/layout fields;
- pins with provider pagination controls;
- direct member lookup and Gateway-backed member enumeration;
- thread-member enumeration;
- roles, permission overwrites, and effective current-user channel permissions;
- reaction summaries plus reaction-user enumeration;
- message attachments, embeds, mentions and reply references;
- attachment byte download on demand;
- voice/stage channel metadata available from channel serialization.

Active-thread enumeration is intentionally treated as Gateway/cache-backed because
`discord.py-self==2.1.0` does not expose a public guild active-thread REST helper. Archived thread
enumeration uses the provider's direct `archived_threads` APIs.

Archived-thread cursor semantics are not interchangeable:
- public/private/forum pages use `beforeArchiveTimestamp` / `--before-archive-timestamp`;
- joined-private pages use `beforeThreadId` / `--before-thread-id`;
- the page envelope returns only the corresponding next cursor and keeps `hasMore=null` when
  page-size equality does not prove exhaustion.

## Projection invariants

- channel IDs remain the canonical DM/group conversation identity;
- 1:1 DMs additionally expose `recipientId`, `recipientIds`, and structured recipient summaries;
- group DMs expose `recipientIds` and structured recipients;
- guild `owner` is always JSON-safe: `bool`, structured user summary, or `null`; arbitrary
  discord.py-self objects are never emitted into CLI JSON.

## Lane boundary

Agent 3 owns the primary direct provider surface. Long-lived Gateway event capture, reconnect/event
normalization, and incremental event checkpoint logic belong to the Agent 4 Gateway lane. Local
FTS/index storage belongs to Agent 5, and Agent-facing routing belongs to Agent 6.

Next increments should be driven by concrete API gaps or Agent workflows rather than by adding
another abstraction layer. Useful candidates include richer voice-state snapshots, provider-native
search/user-specific endpoints, and raw REST extensions only where `discord.py-self` lacks a
needed capability.
