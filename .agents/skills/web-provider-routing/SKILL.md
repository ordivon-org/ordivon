---
name: web-provider-routing
description: "Choose the thinnest currently admitted web/browser/desktop provider, then verify the resulting provider/domain state."
---

# Web Provider Routing

Use this skill when a task may require a connector/API, public-web acquisition, browser automation, adaptive browser control, or desktop GUI interaction.

## Stable browser vocabulary (one engine, separate owners)

- **Browser Use CLI** (`browser-use` executable): locally the `browser-use` package
  0.13.10 delegates browser commands to **Browser Harness 0.1.13**. The CLI's
  reported version `0.1.13` is the Harness control version, not the high-level
  `browser-use` Python package version. Browser Harness owns the daemon, CDP
  connection, tab/page helpers and browser effects.
- **Browserless**: remote/isolated Chromium process, lifecycle, health and concurrency;
  it is **not** the Agent's browser reasoning engine and does not inherit cookies
  from the user's Windows Chrome. Ordivon's `browser-agent-22` is the generic cold
  lane; never confuse it with authenticated `chatgpt-carrier-11/12/13`.
- **Browser Use Python Agent** (`from browser_use import Agent, Browser`): an
  upstream LLM-driven autonomous loop, importable locally but **not** launched by
  current `browser_use_browserless.py`. The structured adapter is an Agent-directed
  `open/observe/act/reobserve/close` interface using the CLI/Harness beneath.
- **Windows Real Chrome**: the existing logged-in user's actual browser. Use the
  existing approved Browser Harness connection through `windows_runtime.active_user`
  when access to an authenticated X or other logged-in account is essential. Do
  not silently replace it with Browserless, re-export cookies, or start another
  competing Chrome debug connection.

Do not select based on the text `browser-use` alone. Choose the **session owner**
(first-party login vs isolated), then the **action interface** (HTTP, deterministic
Playwright, Harness/CLI, optional Python Agent) and verify the real domain outcome.
See `catalogs/capabilities/providers/browser-use.md` for the canonical relationship
and local proof.

## Selection law

Do not classify by keywords alone. Infer the task's actual interaction needs, then ask the local route profile for the thinnest admitted provider.

1. If an already-connected native connector/API/MCP tool directly satisfies the task, prefer it.
2. If the task only needs readable public content, prefer direct HTTP/fetch.
3. If the primary workload is web search/scrape/map/crawl/normalization at site scale, prefer Firecrawl **only when a real Firecrawl provider is currently available**.
4. If the task specifically requires an existing persistent user login/profile, prefer caller-proven `windows_real_chrome`; do not export, decrypt, or copy browser cookies into Browserless.
5. If browser interaction is required and the flow/selectors/assertions are known, prefer an admitted Playwright/deterministic browser adapter.
6. If current page state must determine the next action, let the calling Agent
   re-observe and select actions using Browser Use CLI/Harness on Browserless.
   This does not imply the separate Python Agent is running.
7. Use Computer Use only when required interaction crosses outside browser semantics.

Run the current local census before relying on a local provider:

```bash
python /root/projects/ordivon/.agents/skills/web-provider-routing/scripts/route.py --census
```

For a route decision, translate the task into explicit facts rather than passing natural language to a classifier. Examples:

```bash
# Public read-only page
python /root/projects/ordivon/.agents/skills/web-provider-routing/scripts/route.py

# Unknown/stateful browser UI
python /root/projects/ordivon/.agents/skills/web-provider-routing/scripts/route.py \
  --requires-interaction --adaptive-browser-reasoning

# Existing authenticated user profile; caller must freshly prove the Windows real-Chrome lane
python /root/projects/ordivon/.agents/skills/web-provider-routing/scripts/route.py \
  --requires-interaction --requires-existing-user-session \
  --caller-available windows_real_chrome

# Known deterministic browser flow; current-node Playwright availability is discovered from Workstation v2
python /root/projects/ordivon/.agents/skills/web-provider-routing/scripts/route.py \
  --requires-interaction --deterministic-browser-flow

# Desktop interaction only when the current carrier actually provides Computer Use
python /root/projects/ordivon/.agents/skills/web-provider-routing/scripts/route.py \
  --requires-interaction --requires-desktop-gui --caller-available computer_use
```

`caller-available` is evidence supplied by the current application/carrier. It cannot be used to invent local Browser Use or HTTP availability. For `windows_real_chrome`, caller proof must come from fresh Workstation/Windows Runtime observation of the active interactive-user browser lane; cookie-file presence alone is not session-validity proof.

When Agent Automation MCP is available, prefer its read-only `browser.route.plan` interface over manually collapsing browser-domain readiness into `--caller-available`. For a Windows active-user route, first obtain a fresh owner-native Windows Runtime observation, reduce it to this minimal effect-free receipt, and pass the receipt with the explicit route requirements:

```json
{
  "schemaVersion": 1,
  "kind": "ordivon.browser-route-readiness-receipt",
  "routeId": "browser-harness-windows-real-chrome-v1",
  "observerAuthority": "windows_runtime.active_user",
  "readiness": {
    "ready": false,
    "standing": "DEVTOOLS_DESCRIPTOR_STALE"
  },
  "browserEffectAttempted": false,
  "providerEffectAttempted": false
}
```

For Chrome 147+/155 default-profile auto-connect, do not require the legacy `/json/version` discovery endpoint. Treat a structurally valid `DevToolsActivePort` whose loopback port is currently owned by Chrome as the transport-readiness witness; keep the WebSocket path out of route receipts/logs. Per-connection Chrome approval remains a separate human/browser-control gate and is never implied by route selection.

The receipt deliberately carries only `ready` and `standing`; keep detailed Windows observations in Runtime evidence rather than turning Browser Router into a general data transport. `browser.route.plan` validates the route/authority shape, rejects duplicate or effectful receipts, and returns `authorityGranted=false` plus `executionDispatched=false`. Its output marks externally supplied evidence with `receiptProvenanceVerified=false`: route planning may consume the observation, but it does not certify the caller's provenance and it never grants BrowserControl or ProviderEffect authority.

Use the local route CLI as the thin fallback when the Harness MCP planning surface is unavailable.

## Existing authenticated user-session path

Use `windows_real_chrome` only when the task must reuse the interactive Windows user's persistent browser profile. Keep authentication inside that profile: do not decrypt, export, duplicate, or materialize its cookies into Browserless or a generic credential store. Network transport remains the dedicated Windows Real Chrome projection; authenticated domain acceptance must still be verified from the target page. A `browser.route.plan` SELECTED result proves route readiness only; it does not prove site login, task success, or permission for a write effect.


### Windows Real Chrome attach handoff

For the default Windows user profile, execute the Workstation-pinned Browser Harness through
`windows_runtime.active_user` and let Browser Harness use its **local** Chrome discovery path.
Keep `BU_CDP_WS` and `BU_CDP_URL` unset for this first-party path: supplying either variable
reclassifies the connection as explicit/remote CDP and loses the local patient-handshake semantics
that keep Chrome's per-connection approval request alive.

Chrome's instance-level remote-debugging toggle and a live Chrome-owned `DevToolsActivePort`
listener make the route bootstrap-ready; they do **not** prove that the current controller has been
approved. If Browser Harness reports that Chrome is asking to allow remote debugging, keep that
exact connection pending and satisfy the normal Chrome permission UI in the same interactive
Windows session. Do not retry the connection before approval, do not edit Chrome preference files,
and do not treat an approval as BrowserControlAuthority or ProviderEffectAuthority.

For an admitted task that actually requires the existing authenticated user session, reuse the
Workstation-pinned Browser Harness helper surface through `windows_runtime.active_user`; do not
invent a second click/type/navigation implementation. Start from a fresh `list_tabs()` /
`page_info()` or accessibility observation, bind the exact target before effect, then use the
smallest native helper that matches the task:

- `goto_url(...)` for bounded navigation;
- accessibility/backend-DOM identity plus `click_at_xy(...)` for click;
- focus the exact observed textbox then `type_text(...)` for text entry;
- the existing Browser Use pattern `js("window.scrollBy(...)")` with before/after
  `window.scrollY` readback for scrolling; do not prefer the raw wheel `scroll(x,y,...)`
  helper on the current pinned Browser Harness/Chrome pair because that path has timed out;
- browser navigation history for the BrowserControlPort `page.back` operation.

Re-observe after every meaningful state change and verify the resulting page/domain state. These
helpers are qualified BrowserControl mechanics only: they are **not** `provider.commit` and do
not by themselves authorize SEND, POST, purchase, delete, publish, or another consequential
provider effect. A specifically requested provider commit must keep its existing effect identity,
domain/provider readback, and UNKNOWN/no-blind-retry semantics.

Keep Browser Harness in local-Chrome mode against the already-approved persistent daemon. Do not
publish a raw-CDP interface to the Agent, and do not print or persist the `DevToolsActivePort`
WebSocket path, cookies, saved credentials, or unrelated tab contents.

## Local Playwright path

When the decision selects `playwright`, do not invent a custom runner. Materialize the current upstream CLI config from Workstation v2:

```bash
/root/tools/bin/playwright-cli-binding materialize --output /tmp/ordivon-playwright-cli.json
```

Read the returned `commandPrefix` and `environment`, then invoke Microsoft `@playwright/cli` directly. The `open` command receives `--config /tmp/ordivon-playwright-cli.json`; subsequent commands use the same `-s=<session>` and upstream commands such as `snapshot`, `click`, `fill`, `find`, `screenshot`, `requests`, and `close`. Do not hard-code the browser executable or CLI version; the binding owns those node-local facts.

Playwright is the default for **known deterministic browser flows**. It is not the adaptive browser-reasoning provider; if the next action genuinely depends on interpreting unknown/changing UI state, route to Browser Use instead.

## Local Browser Use path

When the decision selects `browser_use` on this node, use the structured isolated adapter rather than arbitrary Browser Use Python. This route invokes the **Browser Use CLI / Browser Harness**, not the autonomous Python Agent, and does not possess existing Windows Chrome logins:

```text
/opt/ordivon/agent-automation/current/scripts/browser_use_browserless.py
```

Keep one stable `--session-id` for the bounded task. Use `open -> observe -> click/input/scroll/back/tabs -> observe -> close`. Bind click/input to the observed index plus role and accessible name. Re-observe after meaningful state changes. `browser-agent-*` is the generic pool; never consume `chatgpt-carrier-11/12/13` for ordinary web tasks.

## Completion boundary

Provider success is narrow evidence only. After an action, verify the strongest relevant state available from the external provider/domain. Never convert a browser click, HTTP 200, crawl completion, Playwright assertion, or Computer Use action into domain completion without the task's actual acceptance evidence.

For a consequential ambiguous external effect, do not automatically try another provider or resend. Reconcile with owner-native idempotency/receipt/read-back semantics first.
