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

The module is directly executable:

```bash
python -m workstation.discord_user_provider status
python -m workstation.discord_user_provider current-user
python -m workstation.discord_user_provider guilds
python -m workstation.discord_user_provider channels --guild-id <id>
python -m workstation.discord_user_provider messages --channel-id <id> --limit 200
python -m workstation.discord_user_provider threads --guild-id <id>
python -m workstation.discord_user_provider private-channels
python -m workstation.discord_user_provider pins --channel-id <id>
python -m workstation.discord_user_provider members --guild-id <id> --limit 1000
```

All commands are on-demand. A persistent Gateway/session service can be added when a task actually
benefits from it.

## Current read surface

R1 exposes:

- current account identity;
- guild enumeration;
- guild channel enumeration;
- private channel/DM enumeration;
- channel/thread message history;
- active threads;
- pins;
- member enumeration;
- message attachments, embeds, reactions, mentions and references in structured output.

Next increments should add provider-native structured search helpers, archived thread/forum
enumeration, richer permission/voice metadata, attachment fetch-on-demand, and on-demand Gateway
events. The existing F2 archive/FTS code is optional Lego for the P1=C local search surface.
