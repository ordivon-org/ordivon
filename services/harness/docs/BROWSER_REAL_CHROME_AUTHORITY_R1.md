# Windows Real Chrome Provider — Authority R1

## Purpose

This provider attaches Browser Harness to the operator's already-running Windows Google Chrome.
It reuses the existing user profile/session in place. It does not export cookies, clone the profile,
launch a substitute browser, or bypass browser/provider security controls.

## Natural owners

- Chrome owns the user profile, authenticated web state, and explicit remote-debugging consent.
- Workstation owns the pinned Browser Harness 0.1.13 realization; Windows Runtime admits PowerShell under active_user and the provider binding resolves the exact Workstation-managed Browser Harness path.
- Agent Automation owns the persistent connection carrier required to keep one exact local-Chrome Browser Harness client alive across materialize/observe/release jobs; the carrier source is shipped with the immutable Harness release and projected into Windows by the Agent Automation release owner.
- Windows Task Scheduler owns that carrier process lifetime under the logged-in Interactive/Limited user. The carrier consumes Workstation-realized Browser Harness bytes; it does not become a second package/materialization owner.
- Windows Runtime active_user owns physical Browser Harness execution.
- Browser Capability Router owns only pre-execution route selection.
- The caller/domain owner remains responsible for browser-control and external-effect authority.
- Runtime Job/Attempt evidence proves physical execution only.
- Provider/domain readback proves external outcome when an external effect is attempted.

## Authority separation

ChromeRemoteDebuggingConsent != BrowserControlAuthority != ProviderEffectAuthority.

Chrome consent permits an attached controller to exist. It does not authorize a task, click,
submission, message SEND, purchase, deletion, or other external effect.

A route plan is discovery/composition evidence only. It never grants BrowserControlAuthority or
ProviderEffectAuthority.

## Qualified bounded BrowserControl baseline

The installed Workstation-pinned Browser Harness 0.1.13 is not observation-only. A fresh
Windows Runtime active-user qualification on 2026-10-19 reused the already-approved persistent
daemon and an isolated background data: fixture tab to prove:

- page.navigate;
- page.click using an accessibility node's exact backend DOM identity and box center;
- page.text-entry using real key events with exact DOM/input-event readback;
- page.scroll with before/after scroll readback;
- page.back through browser navigation history.

Evidence: fresh final safe acceptance runtime-job:job-01a15404-f61d-7c32-8ae3-0218d4b7f6c5; earlier qualification runtime-job:job-01a153f0-d76f-7013-bc93-440250733dda.

Current-node implementation note: the pinned Browser Harness 0.1.13 wheel-style
`scroll(x,y,dy=...)` helper timed out waiting for the persistent daemon on Chrome 155
(runtime job job-01a15403-65fa-7a70-9e4b-3baefce228f5). The qualified
`page.scroll` binding therefore reuses the already-qualified Browser Use pattern
`js("window.scrollBy(...)")` plus before/after `window.scrollY` readback rather than
adding a new scrolling implementation or claiming the wheel helper is reliable.

This promotes the real-Chrome adapter only to QUALIFIED_BROWSER_CONTROL_BASELINE. It does not
qualify provider.commit, grant BrowserControlAuthority, grant ProviderEffectAuthority, authorize
SEND/POST/purchase/delete, or allow blind retries. Generic browser work continues to prefer the
isolated Browserless route; the real-Chrome route is ordered after Browserless and is selected when
the task requires or prefers authenticated-profile / existing-user-session semantics.

## Action classes

| class | examples | minimum authority / verifier |
| --- | --- | --- |
| observe | doctor, page_info, current_tab, list_tabs, accessibility-tree read | admitted read-only browser control; no external effect claim |
| local-control | switch attached tab, local deterministic test-page manipulation | explicit browser-control authority; verify exact local state transition |
| navigation | new tab, URL navigation, back, scroll that may trigger lazy network | browser-control authority plus target/network policy; verify destination/state |
| interaction | click, text entry, select | browser-control authority and task-specific policy; ambiguous completion remains UNKNOWN |
| commit | submit, send, purchase, delete, publish, irreversible account mutation | exact ProviderEffectAuthority + EffectIdentity + provider/domain readback + reconciliation |

A lower class never implies a higher class.

## Readiness

The route may report READY only when:

- Workstation reports an exact Browser Harness 0.1.13 realization and its managed Windows path exists;
- Windows Chrome is running;
- the human-owned `DevToolsActivePort` consent state is present and structurally valid;
- the descriptor's loopback port is currently owned by a running Chrome process.

Chrome 147+/155 default-profile auto-connect may intentionally leave the legacy `/json/version`
discovery endpoint unavailable. That endpoint is diagnostic only for this route; readiness must not
depend on it. The WebSocket path inside `DevToolsActivePort` is capability material and must not be
projected into route receipts or logs.

Fresh Windows session observation belongs to `windows_runtime.active_user`. If the local WSL
observer cannot resolve the active Windows user, the local probe reports
`WINDOWS_NATIVE_STATUS_REQUIRED`; it must not convert observer failure into provider absence.
A caller that already owns fresh Windows Runtime evidence may supply the existing Browser
Capability Router readiness override. That override is readiness evidence only: it grants
neither BrowserControlAuthority nor ProviderEffectAuthority.

A live Browser Harness daemon is current state, not a prerequisite for bootstrap readiness.


### Per-connection attach handoff

Bootstrap readiness and attach approval are distinct. For the default interactive Windows profile,
Browser Harness must run in its local-Chrome mode under `windows_runtime.active_user`; do not turn
that first-party path into explicit `BU_CDP_WS`/`BU_CDP_URL` remote mode merely because
`DevToolsActivePort` exposes a WebSocket descriptor.

Chrome may require a fresh **Allow remote debugging?** decision for each controller connection.
The pending Browser Harness local connection is the capability being approved: keep it alive while
the normal Chrome permission UI is satisfied in the same active-user session. Dropping that
connection and retrying creates a different approval attempt. The instance toggle, descriptor,
loopback listener, route readiness, and even one previous approval never imply that a later
connection is approved.

Read-only BrowserControl qualification may use helpers such as `list_tabs()` and `page_info()`
after that exact connection is ready. Output must remain task-bounded; the WebSocket capability,
cookies, saved credentials, and unrelated page contents stay unprojected.

## Recovery

Before an external effect, loss of Chrome, consent, Browser Harness daemon, Windows Runtime, or
current route binding is PRE_EFFECT_HOLD and requires reacquire/rebind/reverify.

After an ambiguous external effect, do not redispatch. Reconcile using the provider/domain natural
owner before retry.

## Existing-browser reuse

For ordinary user-directed browser work, reuse the already-running, user-owned Chrome
with the supported `new-window` policy by default. This is the production configuration
and the fallback at the driver, controller, carrier config and MCP projection. Do not
launch a substitute browser or require a separate Ordivon approval merely because
Chrome is already open. Before opening a new window into the shared Chrome process,
keep the existing root-process proxy/QUIC/WebRTC network-fence verification.
`refuse` remains an explicit operator choice when isolation is preferred. Chrome
remote-debugging consent, when requested by Chrome itself, is still handled by Chrome.
Routine browser navigation and observation do not need a second custom permission
workflow; external provider commits remain tied to the caller's concrete instruction
and provider read-back.

## Network binding

Browser network identity is orthogonal to browser control. VPN/split-tunnel policy belongs to the
Windows network/VPN owner, not Browser Harness. A VPN binding must be independently observed and
must not be inferred from Browser Harness readiness.

## Task-scoped execution (no duplicate approvals)

The operator's **admitted task** is the source of scope for ordinary browser work.
Once a concrete user request is admitted, its normal observation, navigation,
selection, text-entry, and specifically requested ChatGPT continuation can be
executed through the existing owners without **per-action reapproval** by Ordivon.
Reuse the existing caller/domain authorization and execution binding instead of
adding a second permission token, approval queue, or browser authority service.

This is not a change to the independent technical checks above:
ChromeRemoteDebuggingConsent is still honored by Chrome, BrowserControlAuthority
still binds browser actions to that task and target, and ProviderEffectAuthority
still binds an explicitly requested provider effect to that task. None is created
by a route plan. For a high-impact action outside the admitted task, obtain the
user's specific direction; never infer it from browser readiness.

An **ambiguous external effect** still requires same-identity provider/domain
readback and reconciliation before retrying. This is duplicate-effect prevention,
not a second approval requirement.
