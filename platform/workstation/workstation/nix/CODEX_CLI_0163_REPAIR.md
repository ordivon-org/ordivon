# Codex CLI 0.163.0 / Nix Home Manager & MCP Repair (2026-10-18)

## Objective / minimal LEGO

Keep one Home Manager-owned first-PATH Codex command, reuse the already verified
official npm binary package, preserve existing network VPN wrapper, and prevent
optional external Codex plugin MCP startup from delaying model tasks.

Do not create a second Codex wrapper, a second package-store manager, or an
extra Codex configuration service.

## Official artifact / installed dependency

The upstream Linux amd64 optional native CLI comes from
`@openai/codex@0.163.0-linux-x64`; it is installed as the optional
dependency of `@openai/codex@0.163.0` in a versioned npm prefix:

`/root/tools/share/codex-npm-0.163.0`.

Official registry binary tarball:
`https://registry.npmjs.org/@openai/codex/-/codex-0.163.0-linux-x64.tgz`.

Registry SHA-512 integrity:
`sha512-uwRaOsrYogLQhcxAM/GoeWrw0QIWEMRo7c9gM8sKAviVkZQHlu9kRLJ5PkufbV+ABGjyZgIwiFdJ0LCJ0N6e8w==`.

The npm package already carries the native binary and required resources.
Home Manager reuses its **existing** `mkOutOfStoreSymlink` pattern
(also used for mise pnpm) to provide:

`/root/tools/bin/codex` → official versioned npm bundle's `bin/codex.js`.

The older Nixpkgs `pkgs.codex` (0.146.0 in the locked Nixpkgs) is removed
from `home.packages` so the user profile cannot silently shadow the new CLI.

The versioned npm prefix is a **machine-local dependency**, not a hermetic Nix
closure. Do not delete that prefix. A fresh workstation must install the same
version before activating Home Manager. If completely reproducible Nix-only
packaging later becomes necessary, replace this with a hash-pinned upstream
Nix package rather than adding another wrapper. A first attempt to build a
new custom Nix derivation timed out after 215 s, so the simpler established
Home Manager native pattern was selected.

## Qualified model and plugin behavior

Native Codex 0.163.0 with existing `codex-vpn`, ChatGPT login,
`gpt-6.1-sol`, `model_reasoning_effort="low"`:
live model canary PASS before source integration.

Higgsfield remote MCP errors appeared in 0.163.0 with plugin loading
enabled, even with `--ignore-user-config`. Controlled diagnostics:
- disabling `apps` only: model PASS but three Higgsfield transport errors;
- disabling `apps` + `remote_plugin`: same external MCP errors;
- disabling `plugins` only: model PASS, no Higgsfield transport errors;
- disabling `apps` + `remote_plugin` + `plugins`: model PASS, no errors.

Therefore the narrowest measured repair is `plugins=false`.
The installed user `/root/.codex/config.toml` retains only the
`ordivonGateway` MCP stanza and sets `[features] plugins=false`.
The installed `/usr/local/bin/codex-vpn` passes `--disable plugins`
for ordinary, agent-readonly and agent-multi-readonly routes; this is required
because the agent routes use `--ignore-user-config`. The user Codex configuration now also defaults to `gpt-6.1-sol` with
`model_reasoning_effort="low"`. The `agent-readonly` and
`agent-multi-readonly` wrapper routes explicitly pass the same model and
effort because they use `--ignore-user-config`. A real
`codex-vpn agent-readonly` call completed with printed reasoning effort
`low` and zero Higgsfield/transport errors. These host-local changes are
not written into the repository as a second wrapper source.

Pre-change backups are in the same directories, with suffix
`.backup-20261018-codex01630-plugins`, and are chmod 0600. An additional pre-default-model snapshot uses suffix
`.backup-20261018-codex01630-pre-defaultlow`. These backups may contain
sensitive configuration: do not publish or copy their contents.

Ordivon native Skills (including Superpowers, Matt and ECC) remain available
through their separate Ordivon Skill service; this policy disables
**Codex plugin loading**, not Ordivon Skills or explicit `ordivonGateway` MCP.
The gateway's authenticated operations still need their own qualification;
presence in a config file alone is not proof of an authenticated connection.

## Mainline and readback requirements

1. `nix build 'path:<workstation-nix>#homeConfigurations.root.activationPackage'`
   must produce a valid activation package without replacing live profiles.
2. Integrate Home Manager source via the existing locked main migration script.
3. Activate the exact built generation; verify first-PATH `codex --version`
   and `codex-vpn --version` both report 0.163.0.
4. Verify `codex login status` still says logged in via ChatGPT, and
   `codex mcp list` still lists only `ordivonGateway`.
5. Run `gpt-6.1-sol` at low reasoning through installed `codex-vpn`;
   require model answer, exit 0, and **zero** external Higgsfield
   transport errors. Model visibility alone is not enough.
6. Keep previous source/home generation and configuration backups for
   the rollback path; no independent service restart required.
