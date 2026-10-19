# BrowserControlPort R1

BrowserControlPort is a stable operation vocabulary and adapter-binding boundary beneath the Browser
Capability Router. The Router still selects Browser routes. BrowserControlPort does not rerank
routes and does not execute operations.

Windows Real Chrome now has a bounded BrowserControl qualification baseline over the existing
Browser Harness 0.1.13 carrier:

- readiness
- tabs.list
- page.observe-structured
- page.navigate
- page.click
- page.text-entry
- page.scroll
- page.back

The qualification is grounded in a fresh Windows Runtime safe-fixture journey on the already-running
persistent Browser Harness daemon (fresh final acceptance job-01a15404-f61d-7c32-8ae3-0218d4b7f6c5; earlier qualification job-01a153f0-d76f-7013-bc93-440250733dda): an isolated
background data: tab proved accessibility-targeted click with causal DOM readback, real key-event
text entry with input-event readback, scroll position transition, navigation, and navigation-history
back; the temporary tab was closed and tab count returned to its pre-test value. No provider SEND,
account mutation, credential access, foreground tab activation, or external site effect occurred.

The current Browser Harness transport may internally use Chrome DevTools Protocol, but raw CDP
methods are not the Browser-domain API. Qualification reuses Browser Harness's mature helper surface
rather than introducing a second click/type/navigation implementation. WebDriver BiDi is represented
only as a future, not-materialized adapter.


Browser Use / Browserless now also has a bounded BrowserControl qualification baseline for:

- tabs.list
- page.observe-structured
- page.navigate
- page.click
- page.text-entry
- page.scroll
- page.back

The qualification uses observe-before-effect affordance identity (index + role + accessible name) and live read-back evidence. `page.scroll` is qualified by fresh live evidence that reads back `scrollYBefore=0`, `scrollYAfter=850`, and a subsequent independent page observation at `sy=850`. `provider.commit` remains outside BrowserControl qualification entirely. Qualification still grants no BrowserControlAuthority or ProviderEffectAuthority. A negative live falsifier also proved that a mismatched accessible name is rejected before click and leaves the page state unchanged. Off-viewport targets are scrolled into view by exact backend DOM identity and their box is recomputed before the browser effect; a live Example Domain link at y≈699 with a 600px viewport navigated successfully only after this repair.


CFT human-session remains a **human-handoff surface**, not a programmatic BrowserControl adapter. Its noVNC/headful session lets a human navigate and interact, but the session authority exposes only lifecycle/readiness operations; BrowserControl therefore does not claim click/text-entry/scroll/tabs automation for that route.

Operation support, operation qualification and authority are independent:

implementation support != qualification != BrowserControlAuthority != ProviderEffectAuthority.

A QUALIFIED_OPERATION projection therefore still has authorityGranted=false,
browserEffectAuthorized=false, providerEffectAuthorized=false and executionDispatched=false.

## Task-scoped operations

Qualification describes which operations an adapter can perform; it is not
another user-approval ceremony. The caller supplies an already-admitted task
and target for routine navigation, observation, click and text entry. When the
user specifically requests a provider submission, its effect identity and
outcome reconciliation belong to the existing domain owner rather than a new
BrowserControl approval workflow. Qualification alone does not expand scope.
