# BrowserControlPort R1

BrowserControlPort is a stable operation vocabulary and adapter-binding boundary beneath the Browser
Capability Router. The Router still selects Browser routes. BrowserControlPort does not rerank
routes and does not execute operations.

R1 deliberately qualifies only the read-only Windows Real Chrome baseline:

- readiness
- tabs.list
- page.observe-structured

The current Browser Harness transport may internally use Chrome DevTools Protocol, but raw CDP
methods are not the Browser-domain API. Existing Jev, Browser Use/Browserless and CFT routes are
catalogued as implementation support only; F6 does not independently re-certify their effectful
operations. WebDriver BiDi is represented only as a future, not-materialized adapter.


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
