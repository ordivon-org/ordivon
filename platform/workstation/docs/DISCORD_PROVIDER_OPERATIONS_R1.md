# Discord provider operations R1

Status: Agent 8 credential / operations candidate under Human Decision Baseline R2.

## Operational decision

The primary launch environment is the existing Linux/WSL Workstation Runtime.

Reasons:

- `discord.py-self==2.1.0` is already pinned and mechanically verified in the Linux Workstation environment;
- Ordivon Runtime already executes Workstation Python jobs there;
- a WSL-local credential file gives stable unattended Agent launches without requiring a Human prompt on every command;
- Windows-native provider execution remains optional until it has equal dependency/runtime evidence.

The default credential path is:

```text
~/.config/ordivon/discord/user-token
```

The file is the preferred automation mechanism. Direct environment input remains supported by the provider for interactive/legacy use.

## One-time bootstrap

From the repository root:

```bash
platform/workstation/scripts/discord-provider-bootstrap.sh
```

Bootstrap:

1. installs/synchronizes the pinned `discord` dependency group;
2. verifies `discord.py-self` and the provider module import;
3. creates the local Discord config directory;
4. reports whether a credential file is configured;
5. never prints credential contents.

Bootstrap succeeds even when no real token is present so implementation and CI do not depend on a live account.

## Install or replace the local token

The launcher expects a local file rather than a token value on its command line.

```bash
platform/workstation/scripts/discord-provider-install-token.sh --from /path/to/local/token-file
```

The installer copies the file atomically to the default provider location with mode `0600` and reports only path/metadata.

It can also read from stdin:

```bash
platform/workstation/scripts/discord-provider-install-token.sh --from -
```

No token text is printed.

A token initially staged on Windows can be copied once from its WSL-visible path with `--from`. The steady-state provider credential should stay in the WSL-local config path so Runtime launches do not depend on a Windows mount or interactive desktop session.

## Agent / Runtime launch

Use:

```bash
platform/workstation/scripts/discord-provider-run.sh status
platform/workstation/scripts/discord-provider-run.sh guilds
platform/workstation/scripts/discord-provider-run.sh channels --guild-id <id>
platform/workstation/scripts/discord-provider-run.sh messages --channel-id <id> --limit 200
```

The launcher:

- selects explicit `--token-file`, then `ORDIVON_DISCORD_TOKEN_FILE`, then the default file;
- verifies the selected file is readable and non-empty;
- best-effort normalizes its mode to `0600`;
- removes a stale `ORDIVON_DISCORD_USER_TOKEN` from the child environment when file mode is selected;
- invokes the pinned provider through `uv run --group discord`;
- does not use shell tracing or print credential contents.

For Agent automation, pass only the command and ordinary provider arguments. The token file can remain configured between runs, so no repeated Human interaction is required.

## Environment fallback

`ORDIVON_DISCORD_USER_TOKEN` remains supported because Human Decision Baseline R2 explicitly permits practical token-owning providers.

For generic Ordivon Runtime automation, the local file is preferable because Runtime can retain explicit execution environment values as operational evidence. A file path is sufficient for the launcher; credential bytes do not need to be placed in the Job proposal.

This is an operational preference, not a least-authority product gate.

## Windows versus WSL

Current recommendation:

| Placement | Standing | Use |
| --- | --- | --- |
| WSL local config | PRIMARY | Agent/Runtime one-shot provider |
| Windows local file | OPTIONAL STAGING | one-time import into WSL or future Windows-native provider |
| Environment variable | SUPPORTED FALLBACK | interactive/legacy use |
| Windows Credential Manager / DPAPI | HOLD | add only if operational need justifies it |

Windows-native execution can be added later if it becomes materially more reliable than the proven Linux Runtime path.

Current 2026-10-09 active-user Windows census found only Microsoft Store python/python3 aliases, no py, no uv, and no usable native Python version readback. This is why Windows-native is not the first operational target.

## Routine lifecycle

Install once, then reuse:

```text
bootstrap
  -> install/replace token file once
  -> discord-provider-run.sh <operation>
  -> repeat operations without Human re-entry
```

Replacing the token is the same installer command against a new source file.

## Failure behavior

The scripts fail with a short non-secret error when:

- the source credential file is missing or empty;
- the configured provider token file is unreadable or empty;
- no credential source exists;
- dependency/import bootstrap fails.

They intentionally do not print the token while diagnosing these cases.

## Integration handoff

Agent 3 owns the provider core. Agent 8 owns these operational files.

Primary launch checkpoint is complete when:

1. Agent 1 confirms the upstream/library identity;
2. Agent 3 exact provider candidate is green;
3. this bootstrap/launcher suite passes with synthetic credentials;
4. one locally configured real token is eventually present for an authenticated smoke.

No live token is required to freeze this operations candidate.


## DiscordChatExporter historical bulk operations

Agent 2's historical adapter uses DiscordChatExporter 2.48 and accepts an alternate executable path.
Agent 8 provides a pinned executable bootstrap plus a credential wrapper for that seam.

Install or verify the pinned DCE CLI:

\`\`\`bash
platform/workstation/scripts/discord-dce-bootstrap.sh
\`\`\`

The bootstrap selects the Linux asset for the current architecture, verifies the official 2.48
SHA-256 before extraction, verifies the executable reports \`v2.48.0\`, and installs it under:

\`\`\`text
~/.local/share/ordivon/discord-chat-exporter/2.48/
\`\`\`

with a convenience symlink at:

\`\`\`text
~/.local/bin/DiscordChatExporter.Cli
\`\`\`

For planning/CI without network:

\`\`\`bash
platform/workstation/scripts/discord-dce-bootstrap.sh --print-plan
\`\`\`

Run DCE through the shared Ordivon credential file:

\`\`\`bash
platform/workstation/scripts/discord-dce-run.sh export ...
\`\`\`

The wrapper maps the configured Ordivon token source to DCE's native \`DISCORD_TOKEN\` child
environment and then execs the pinned CLI. It never adds the token to DCE argv.

Credential precedence for DCE execution:

1. \`ORDIVON_DISCORD_TOKEN_FILE\`;
2. the default \`~/.config/ordivon/discord/user-token\` file;
3. \`ORDIVON_DISCORD_USER_TOKEN\`;
4. an already configured native \`DISCORD_TOKEN\`.

When Agent 2's Python adapter is composed, pass the wrapper as its executable:

\`\`\`bash
python -m workstation.discord_dce_adapter export \
  --request request.json \
  --state-dir state \
  --executable /path/to/platform/workstation/scripts/discord-dce-run.sh
\`\`\`

That keeps Agent 2's command/receipt contract unchanged while giving DCE the credential it expects.


## One-command authenticated smoke

Agent 3 owns the live-read semantics; Agent 8 provides an unattended orchestration wrapper:

```bash
platform/workstation/scripts/discord-provider-live-smoke.sh
```

Default validation target:

- guild `1134557553011998840`
- channel `1505183172474699827`
- at most 20 recent messages

The smoke runs:

1. current-user;
2. guild enumeration and exact target-guild check;
3. exact target-channel resolve, including exact target guild binding;
4. bounded recent history;
5. one exact-message round trip when a recent message exists;
6. one Gateway-required operation (`channel-threads`, falling back to bounded `members`).

Machine-readable final statuses include:

- `PENDING_CREDENTIAL`
- `AUTH_FAILED`
- `ACCESS_FAILED`
- `DIRECT_READ_FAILED`
- `GATEWAY_FAILED`
- `PARTIAL_NO_MESSAGE_FOR_ROUNDTRIP`
- `PASS_AUTHENTICATED_SMOKE`

When no configured credential exists, the script performs zero provider calls and returns
`PENDING_CREDENTIAL`. An empty recent-history page is transport-valid but cannot satisfy the
exact-message round-trip requirement, so it returns a partial status rather than a false PASS.

Override the target only when another validation scope is explicitly desired:

```bash
platform/workstation/scripts/discord-provider-live-smoke.sh \
  --guild-id <id> \
  --channel-id <id> \
  --limit 20
```

## Network transport

The operational launcher defaults Discord REST and Gateway traffic to the scoped Network v2 Discord consumer at `http://127.0.0.1:19981`. `ORDIVON_DISCORD_PROXY` may override that scoped proxy for an explicitly qualified equivalent. The launcher does not silently fall back to direct WSL egress. Network owns only transport; Discord credentials remain under the existing Workstation credential boundary.
