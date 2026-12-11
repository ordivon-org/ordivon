# Ordivon Gateway

Thin, non-authoritative northbound MCP adapter over Ordivon natural owners.

Gateway owns only:
- stable public action names;
- capability projection;
- owner routing;
- request/response compatibility;
- correlation/reference normalization.

**Formal Gateway authorization boundary (B02, source-model proof):** the
protected Security PEP decision path, originally modeled for `artifact.read`,
is abstracted by
[`formal/GatewayCapabilityAuthzR1.tla`](formal/GatewayCapabilityAuthzR1.tla).
Its assumptions apply to protected Host read/write and qualified Runtime
release targets only where the same exact Security decision path is used.
It enumerates target validity, verified ingress identity, exact PDP binding,
qualification, delegated v2 evidence and interactive AuthZEN v3 evidence,
including a **nonblank exact-echo AuthZEN request ID**.
Safe forwarding requires all matching evidence; a decision mismatch,
STEP_UP/DENY, unsupported version, or incomplete evidence cannot forward.
The model is a **finite Owner-local transition abstraction**, not proof of
Gateway Python implementation refinement, PDP correctness, live authentication,
artifact bytes or installed behavior. No global registry or second PEP exists.

- **Human:** from repository root, run `mise run gateway:formal:verify`
  with a digest-verified TLA+ JAR; use the preinstalled shared Runtime JAR via
  `ORDIVON_TLA_TOOLS_JAR=/absolute/path/to/tla2tools-v1.7.4.jar` when
  the Workspace has no local cache. Inspect the four TLC invariants and the
  two expected counterexamples. For physical behavior run `mise run gateway:verify`.
- **Agent:** first pin the Git SourceCut, inspect the original
  `src/ordivon_gateway/security/authorization_targets.py` for the pure requested
  Owner resource projection and `src/ordivon_gateway/security/capability_authz.py`
  for its independent fail-closed Security PEP, then use
  `tests/test_capability_authz_middleware.py` plus Host/Release and HTTP
  native consumers and invoke `gateway:formal:verify`.
  The safe model must complete exhaustive finite-state exploration; the
  reachability and deliberately unsafe model must each yield the **named**
  counterexample. Classify `MODEL_VERIFIED`, `SOURCE_CONSUMER_TESTED`,
  `IMPLEMENTATION_REFINEMENT_UNKNOWN`, and `INSTALLED_UNKNOWN`
  separately. Do not retire concrete auth tests until a real Python-to-model
  refinement proof exists.

R2.1 thought-LEGO B02 — SOURCE_CANDIDATE, not independently ADMITTED or CODE_REFINED:
`I` = protected-call tuple (Gateway-derived target, ingress evidence, PDP decision);
`O` = Forwarded | Rejected(reason), an abstract tagged result;
`S` = finite PEPPhase × target/ingress/binding/evidence flags;
`pre` = protected artifact.read call; Tool-supplied identity is nonauthoritative and PDP input may be invalid;
`post` = Forwarded implies exact qualified binding and either v2 admitted delegated evidence or v3 valid nondelegating AuthZEN proof;
`inv` = the four TLC safety properties;
`eff` = abstract downstream call_next transition; the Python implementation can perform external effects, unproved by this model;
`c` = UNKNOWN(real PDP/provider latency and cost; only finite TLC exploration measured);
`epsilon` = UNKNOWN(concrete Python-to-TLA abstraction/refinement error, PDP and installed effects);
`prov` = TLC v1.7.4 plus current Git and native Gateway consumer tests;
`unfold` = specification → TLC exploration/counterexamples → Python
implementation readset → live Gateway consumer qualification.

**Capability-routing LEGO (B01):** `routes=None` selects the default catalog,
whereas an explicitly supplied empty route map is an intentional no-capability
configuration. Every route entry must be a `CapabilityRoute` whose
`capability` exactly matches its map key. The adapter must reject mismatches,
rather than advertising one capability while dispatching another. Native
contract tests: `tests/test_gateway_service.py` route-identity and explicit
empty-routes cases. This is Gateway projection validation, not authorization to
execute any Runtime or Host effect.

Host read Tool names are derived from the *existing* Host authorization
selector map in `authorization_targets.py`; the native source-security test
also checks that its partition agrees with `enforcement-surface.json` and
the original Host Dispatcher. Do not add another manually maintained Host
read-name catalog. The target module constructs **requested** Host,
Runtime-release and Artifact resources, not a grant; `capability_authz.py`
only consumes the exact resource and validates the Security result. The
decision schema version must be a literal JSON integer 2/3, not a float with
equal Python numeric value. A v3 ALLOW with an empty/blank echoed request ID
fails closed before Owner forwarding.

Gateway never owns Runtime Job/Attempt truth, Host continuity truth, Harness run truth, OAuth/credential authority, Plugin/Skill semantics, or domain completion.


### Source boundaries

- **Linux deployment:** use the existing systemd service and an exact Git
  source cut. Validate the currently affected MCP client calls, not a
  universal compatibility comparison with the previous version. See
  [Linux deployment and rollback](#linux-deployment-and-rollback).

- **Trusted Cloudflare Access operator (explicit opt-in)**:
  ORDIVON_GATEWAY_TRUSTED_CF_OPERATOR=true selects the already verified
  Cloudflare Access app as the operator trust boundary, removing duplicate
  AuthZEN denial for that principal. Missing/invalid JWT and local Harness
  service identities keep their prior restrictions. See
  docs/TRUSTED_CF_OPERATOR_R34_LIVE_REPAIR.md.
- **Semantic evidence refinement**:
  capability.inquire separates actual readiness predicate changes from raw
  Owner response changes not yet classified. Every unobserved/invalid
  proposition stays visible as a question. Execution, Artifact and Inquiry
  share strict v1 Runtime status validation.
  See docs/READINESS_SEMANTIC_EVIDENCE_R35.md.
- **Explicit read-only evidence confirmation**:
  capability.inquire(capability, verifyReadOnly=true) performs one additional
  bounded Owner status observation, then returns original and latest facts,
  raw status digests, exact read-only receipts and changed predicates.
  It does not execute business effects. See docs/READINESS_CONFIRMATION_R34.md.
- **Evidence-guided capability inquiry** (capability.inquire):
  verified-Principal-only, exact-capability inspection of bounded status
  observations. Returns separate facts, contradictory records, unresolved
  predicates, competing hypotheses, and proposed forward/reverse checks.
  It never secretly retries an effect; original capability.describe/search
  response schemas are unchanged. See
  docs/READINESS_INQUIRY_AND_HOST_ROUTING_R33.md.
- **Optional Host read transport**: set ORDIVON_GATEWAY_HOST_READ_URL and
  ORDIVON_GATEWAY_HOST_READ_BEARER_TOKEN_FILE when a separate protected Host
  reader is actually available. Writes use the original Host URL and reads
  never silently fall back after a protected-read failure.

- **Capability Catalog** (src/ordivon_gateway/capabilities/discovery.py):
  read-only system description, capability description, search and resolution.
  Observes natural owners; never executes effects or claims domain completion.
  Reuses the canonical capability_projection.project_execution_capability operator.
- **Ingress identity contract** (src/ordivon_gateway/security/ingress_identity.py):
  all HTTP Guard, AuthZEN PEP, audit, and MCP execution-Context readers
  agree on the complete non-blank Principal/Issuer request-state pair.
  This is a projection of already verified Access state, not an authenticator,
  token issuer, Actor grant, or alternate Security policy.
- **Authorization resource projection** (src/ordivon_gateway/security/authorization_targets.py):
  derive Host read/write, Runtime release and Artifact request targets from the
  original Gateway Tool/Owner inputs; no Principal authentication or Security
  decision is issued here. A single existing Host dispatcher remains authoritative.
- **Gateway Security PEP** (src/ordivon_gateway/security/capability_authz.py):
  only resolves a target via the original projection, reads verified ingress,
  binds PDP response, validates versioned decision/evidence, and forwards or
  denies. No second Owner or Policy engine.
- **Gateway application facade** (src/ordivon_gateway/service.py):
  stable public signatures, execution dispatch, artifact reads and Host delegation.
  Its discovery methods delegate rather than duplicating catalog rules.
- **Explicit Execution composition** (src/ordivon_gateway/capabilities/execution/commands.py,
  src/ordivon_gateway/capabilities/execution/observations.py):
  GatewayService injects the same validated Owner caller/route dependencies
  into existing command and observation modules for submit, resolve, observe,
  cancel and Artifact forwarding. No independent Job state or terminal truth.
- **Owner protocol** (src/ordivon_gateway/logic/owner_protocol.py):
  owner response validation and configuration probes. The canonical execution
  reference grammar stays in execution_refs.py; the service.py compatibility
  import of parse_execution_ref remains available.

The actual `GatewayService` composition root imports
`capabilities.discovery.CapabilityCatalog`,
`capabilities.execution.commands.ExecutionCommandMethods`,
`capabilities.execution.observations.ExecutionObservationMethods`,
`capabilities.execution.release.RuntimeReleaseProxy`, and
`capabilities.host.dispatch.HostContinuityAdapter`.
The execution adapters use `logic/owner_protocol.py` to validate Owner
responses and `logic/execution_refs.py` for the public operation-reference
grammar; no capability adapter imports the service facade. Discovery receives
the Owner caller, a copied validated route map and a probe timeout. These
extractions preserve the declared route and JSON contracts, but source tests
alone do not prove installed business behavior or universal semantic
equivalence.

**Execution cancellation identity contract (Gateway B01 / Runtime owner):** the
`execution.cancel` adapter forwards the exact Runtime Job identity from the
northbound operation reference. Before returning an `ExecutionReceipt`, it
must reject a `job.cancel` response identifying any different Job. The same
rule applies to the Linux and Windows Runtime owners; see
`tests/test_gateway_service.py::test_execution_cancel_rejects_mismatched_runtime_job_identity`.
This validates result correlation, not physical process termination or a new
cancellation authority.

**Native execution receipt text type (R5, 2026-11-14):** Gateway's
`execution.submit` and `execution.cancel` must preserve Owner-supplied
`status`/`attemptState` and optional `deliveryDisposition` only when
they are nonempty JSON strings. Python `str(True)`, `str(None)`, or
`str({})` manufactures a state that the Runtime never declared.
Absent status is `unknown`, absent disposition remains `None`, and
valid future string variants remain opaque Owner vocabulary rather
than being forced into a local enum. This is Agent-facing wire
fidelity, not proof of physical effects, and does not supersede the
Owner's `resultAvailable`/domain-effect boundary. Regression consumers:
`tests/test_execution_receipt_types.py`.

B01 is intentionally small. The public schema avoids fast-moving closed enums such as Runtime execution-context values. Provider-owned context data stays opaque at the Gateway boundary; Gateway only lowers the generic envelope into the owner field and leaves semantic validation to the owner.

For `execution.windows`, Gateway accepts either the legacy provider-defined string context or a provider-defined JSON object. A string is forwarded as Runtime `windowsAuthority`; an object is forwarded unchanged as Runtime `windowsContext`. Capability projection prefers Runtime `windowsContexts` when the owner advertises them, so identity/privilege composition remains Runtime-owned rather than duplicated in Gateway.


## Cloudflare Access machine identities

Gateway continues to validate the Cloudflare Access application JWT using
the configured issuer, audience, RS256 signature, trusted JWKS key and expiry.
Interactive Access JWTs retain the original v1 non-empty-sub Principal mapping,
so existing human grants do not change.

Official Cloudflare service-token application JWTs instead use an empty sub
and the signed common_name Client ID. Gateway now projects these through
a separate domain-separated SHA-256 input into the same existing AuthZEN
Principal format. Neither an empty anonymous subject, an unrelated org
token, nor a malformed Client ID qualifies; failed signature/issuer/audience
verification always denies. Service-token identity remains stable across
secret rotations that preserve its Client ID. Cloudflare documentation:
https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/application-token/

**Identity is not delegation.** A verified Cloudflare service token still
requires a trusted explicit Security AuthZEN Principal-to-Actor/tool/resource
grant. Multiple autonomous Agents using the same Client ID cannot be
independently distinguished by this mechanism; use separate Cloudflare
service-token credentials per workload before assigning separate Actors.
The existing shared local Harness Bearer similarly proves only one
machine Principal, not the identity of each calling Agent.

Owner endpoint declarations distinguish absent, incomplete and configured
references. If a credential-file reference is present without its endpoint URL,
the route stays declared but fails readiness and dispatch with the missing
URL environment variable named. A blank credential-file reference likewise
fails before transport. These checks do not authenticate credentials; a
configured route must still pass the native Owner observation. In particular,
an incomplete optional Host read route is not a request to fall back to Host.
Gateway public request IDs and native Runtime request IDs are different
namespaces: recover through the original interface and identity.

## HTTP Artifact Policy Enforcement — source contract, 2026-11-08

The normal CLI `main()` previously called `build_server(gateway)` without
installing the existing Security capability middleware even on authenticated
HTTP ingress. Merely having `AuthZenPrincipalAuthorizer` and unit tests did
**not** mean the actual CLI served a protected artifact PEP. The HTTP path now
sets `protect_artifact_reads=True` and installs
`GatewayCapabilityAuthorizationMiddleware` before protected Tool forwarding.

Set both optional environment keys for a live AuthZEN PDP:

- `ORDIVON_GATEWAY_AUTHZEN_EVALUATION_ENDPOINT` — a complete HTTPS
  `/access/v1/evaluation` endpoint (validated by the existing AuthZEN adapter)
- `ORDIVON_GATEWAY_AUTHZEN_BEARER_TOKEN_FILE` — absolute private
  credential-file path; the existing Owner private-file helper reads and checks
  its permissions per decision. No secret is logged or included in Tool output.

If both are absent, HTTP starts without a PDP but denies **qualified
`artifact.read`** with `CAPABILITY_AUTHZ_UNAVAILABLE` rather than silently
calling its owner. An incomplete pair fails at startup. An unverified ingress
identity fails before PDP; target validation and principal/resource binding
remain server-derived. The accepted v3 AuthZEN decision is not an Agent Grant
or proof of physical bytes. The existing stdio lane has a different local OS
trust boundary and is **not** claimed to use HTTP ingress/PDP authentication.

**Original Host read/write PEP (compatibility release):** Reuses the same
Security AuthZEN middleware for the 17 original Host read and 13 original
Host write tools on verified HTTP ingress, with canonical request binding,
actual Owner selectors and an explicit global-read distinction. For
message.post, the real author is authorActorRef; an ignored caller actorRef
never becomes writer authority. Without an installed Security PDP, all
qualified Host reads/writes DENY. A service bearer is not a grant to any
claimed Actor. Source coverage is checked against the real MCP SDK tool
surface. This release deliberately does not register Rust-only
work.engagement tools. They remain in the separate Rust Host draft PR.
The independent installed Security AuthZEN/OPA policy must provide
operator-provisioned Principal-to-Actor grants with exact tool/resource
scope before Gateway rollout, and actual allow/deny consumers must pass.
The native source checker also checks the actual GatewayService Host dispatch
allowlist, not only the public Host/Gateway MCP Tool names. Its
`sourceEndToEndSourceQualified` closes this source-level dispatcher gap without
a new registry; source input/output Schema differences, installed authorization,
connected ChatGPT Plugins and real Host migration remain separately UNKNOWN.

**Candidate version 0.10.10, Surface Epoch 11 (source-only):** message.get is a
single newly promoted Host read to preserve exact messageRef /
expectedDigest evidence readback when an authenticated Agent migrates off a
direct Host connector. It forwards to Host without persisting or reinterpreting
the message and uses the existing host.legacy-read AuthZEN selector plus
full-request binding. Release preflight now also inventories active peer Gateway services that
route to the very same Host Owner. A peer with no declared Host upstream
Bearer blocks promotion; migrating only the primary Gateway is insufficient
when a live legacy Gateway still consumes the old anonymous Host endpoint.
This is bounded systemd config evidence, not proof of all external Agent
connectors or actual successful bearer authentication.

This is **not** an authorization grant or an installed
migration, and host.pool.stats remains an operator-local diagnostic rather
than a new Gateway surface. A source/PDP test cannot substitute for the
actual trusted Principal, Security Grant, Host Bearer pairing, and native
positive/negative Agent consumer before deployment.

This is **not a global Gateway security gate**. Execution submit/cancel,
Skills and other Owner capabilities remain separately qualified; STDIO
uses the existing local OS trust boundary rather than HTTP Principal/PDP.
The installed Gateway SourceCut and downstream Owner authorization remain
separate acceptance obligations. Native consumers include the original
capability middleware tests, scoped Host read tests, source-surface coverage
and real TCP ingress tests. The Gateway finite-state model is not a proof
of Python implementation or installed production behavior.

## HTTP execution identity cannot downgrade to STDIO (2026-11-08)

The normal HTTP CLI server sets `require_http_execution_identity=True`
for `execution.submit`, `execution.resolve`, `execution.get`,
`execution.cancel` and `artifact.read`. Each of those tools now requires
verified ingress Principal and issuer from the trusted HTTP request state
**before** calling Runtime. Missing or malformed MCP `Context` must not
downgrade a public HTTP operation into legacy, unscoped `requestId`
or skip operation-reference qualification.

This composes two already-existing facts, without another authorization
registry: Gateway derives a Principal-bound owner request ID; for observe,
cancel and Artifact bytes it also resolves the exact operationRef using
that same original requestId and capability. The Runtime Owner remains
responsible for admission, Job/Attempt and physical effects. This does
**not** prove that every authenticated Principal may run an arbitrary
workspace/capability: those scopes and actual Grant/PEP coverage still
require natural Owner evidence.

STDIO is an explicitly separate local OS trust boundary. Its legacy
unqualified request IDs remain supported for local callers; they are not
proof of remote authenticated identity. Native consumer regression:
`tests/test_execution_principal_request_namespace.py`, plus the actual
HTTP `main()` wiring check. Inspect the installed Gateway and Owner
readback before claiming this source refinement is deployed.

**Execution observation is not read-only:** Gateway `execution.get`
currently calls the native Runtime `job.observe` even at `waitMs=0`.
Runtime may dispatch an accepted Job while reconciling, so authorized
Agent/Harness callers must treat this as an effect-qualified operation.
The existing native `job.get` is the pure Runtime inspection path, but
substituting it for Gateway `execution.get` would lose the complete
Artifact identity/replay contract consumed by
`services/harness/src/ordivon_harness/plugin_gateway_effect.py`.
Keep the current public Tool semantics until Runtime/Harness owners have
independently verified a compatible no-dispatch consumer path
(original Host #28845).

## Host northbound boundary

The default external Plugin connects only to Gateway. Gateway exposes normal Host continuity and collaboration actions through stable northbound names while Host remains the semantic owner.

- continuity get/list/observe and adopt/checkpoint/attention (compatibility)
- continuity find/changes (preferred discovery/change vocabulary; mechanical recency only)
- collaboration list/search/post (compatibility)
- collaboration publish (preferred write vocabulary; explicit global or continuity scope)

Gateway currently exposes `host.status` as a delegated, read-only Host status/integrity observation compatibility Tool. Host owns the returned status and evidence; Gateway does not become Host administration or Doctor/recovery authority. The released `mcp-surface.json` and installed MCP SDK surface determine current Tool availability; source registration alone does not prove deployment.

Checkpoint payloads are opaque objects at the Gateway boundary. Host validates the current WorkingCheckpoint schema; Gateway does not maintain a second Host checkpoint ontology.

## Retired external pull workers

The pre-PG external pull worker and its SQLite persistence are deleted.
Gateway startup rejects `ORDIVON_GATEWAY_EXTERNAL_WORKER_DB`; Runtime owns
Job/Attempt/Artifact and Host owns Work/Social continuity. No historical
worker data are imported, migrated or retained by this source retirement.

## Capability observation lifecycle

Independent read-only Runtime and Host capability observations run concurrently, once per required owner per request. Projection ordering stays deterministic, and observations are not cached across requests. A failed or timed-out owner observation remains UNKNOWN through the existing observation error; healthy owners remain visible.

Runtime execution capability discovery requires a list-valued target inventory and an
unambiguous match for the routed execution target. A duplicate target identity,
non-list target inventory, or explicitly malformed context list is UNKNOWN with
an observation error, never a positive availability claim or a Python exception
that aborts discovery of other healthy owners. This reuses the existing
`capability_projection.py` path; the native release-discovery route already
requires exactly one matching Linux target. Source-level regression consumers:
`tests/test_capability_projection.py` and `tests/test_runtime_release_discovery.py`.
This is not installed-state or execution-authorization evidence. The original
GatewayOwnerObservationR1 model now also covers inventory container shape,
exactly-one target matches and explicitly supplied context-list types.
formal/check_owner_status_contract.py independently executes the current
Python projection and service on 100 status pairs and 9 target/context
observations. A finite abstraction and its bounded source witness do not
prove all Python executions or an installed Runtime's availability.

The default per-probe cooperative cancellation budget is five seconds. Cancellation waits for transport cleanup: legacy MCP session DELETE cleanup may extend that budget, so it is not a hard end-to-end latency deadline. Cancellation of the enclosing request drains its child probes. Gateway does not parallelize effects or retry upstream effects.

### Windows local service identity

The Windows candidate can optionally bind `LocalServiceBearerTokenFile` while preserving
`TrustCfAccess`. Keep the candidate stopped, materialize all configured owner credentials
together with `CreateLocalServiceBearer`, and activate using the resulting receipt.
The generated local identity is separate from upstream Runtime credentials, protected
for SYSTEM, Administrators and the Gateway service SID, and accepted only on loopback.
Never print token contents or credential receipt digests. Existing profiles without the
optional field retain their activation contract. This local acceptance lane does not
qualify the public Cloudflare principal, Linux/Skills bindings or public promotion.

Native Windows identity tests require an installed, stopped
`OrdivonGatewayCandidateR5` service so its service SID can be resolved. Linux runs
skip these Windows-only checks; those skips are not native Windows qualification.

Windows release dependencies use uv `--link-mode copy`: each release owns its file ACLs independently of the shared package cache. Existing releases are not rewritten by reinstall; repair a qualified stopped release separately and retain its recovery backup.

## Gateway B01 routing verification and evidence

Specification: forwarded requests must preserve exact map key, route capability
and owner identity. The finite TLA+ model is formal/GatewayRoutingR1.tla
(safe, reachable, deliberately unsafe configs). The bounded source checker is
formal/check_routing_conformance.py; it compares finite route-map proposals with
the actual GatewayService constructor and reference parser.

Evidence classes must remain separate: SPECIFIED, MODEL_VERIFIED,
BOUNDED_IMPLEMENTATION_CHECKED, SOURCE_CONSUMER_TESTED, INSTALLED_VERIFIED.
General Python-to-TLA refinement, PDP correctness, service identity and physical
effects remain UNKNOWN until independently established. See AGENTS.md and
.agents/skills/gateway-formal-routing/SKILL.md for Human/Agent procedures.

### Owner RPC transport lifecycle
Gateway pools HTTP connections by natural Owner using the upstream MCP SDK's
`httpx2.AsyncClient`; MCP SDK Client protocol sessions remain call-local.
The Gateway server lifespan closes owned HTTP pools. Credentials are resolved
and checked for every HTTP request instead of being frozen at pool creation.
No Gateway Job store, Owner effect retry or MCP protocol reimplementation is
introduced. On deadline cancellation, distinguish `sdk_client_call_cancelled`
from `session_close` in the read-only phase diagnostic: entering a Python
`finally` is not evidence that the SDK finished tools/call or started a
normal close. An interrupted call can still spend time unwinding the SDK
transport, so a Gateway timeout does not prove Owner failure.
An SDK Client.call_tool may issue a **second** tools/list HTTP request
after receiving the tools/call response for output-schema validation:
the SDK-call phase does not identify which underlying wire request timed out.
An isolated real-HTTP counterexample exercises a completed Owner tool followed
by a delayed schema listing (MCP Python SDK issue #3513). Keep the SDK's
validation and modern HEADER_MISMATCH recovery; use upstream OpenTelemetry
httpx2 instrumentation to attribute wire subrequests before changing pooling.
Run Gateway source tests plus native loopback and installed-Owner
readback to distinguish transport correctness from deployed availability.

The Gateway-owned audit correlation and optional trace-context injection are
best-effort diagnostics, not authorization or Owner result evidence. Ordinary
projection failures cannot suppress the Owner invocation or replace its result;
a partial injected metadata carrier is discarded. Cancellation remains
cancellation even when its diagnostic warning fails. The normal PEP, verified
identity and Owner error contracts are unchanged. Diagnostic warnings omit
exception payloads and may themselves be lost. This does not qualify the outer
MCP SDK middleware, exporter latency/backpressure or a deployed telemetry sink.

### Verified Owner protocol pin (opt-in; MCP SDK native)

With upstream MCP Python SDK v2, `Client(mode="auto")` probes
`server/discover` and falls back to a legacy initialize handshake. For
**a specifically verified** Windows Runtime that supports the 2026-07-28
stateless MCP protocol, set `ORDIVON_GATEWAY_WINDOWS_RUNTIME_MCP_MODE=2026-07-28`
on the Gateway service. The SDK then sends the tool request directly,
without the per-call discovery round trip. The default remains `auto`
for every Owner, including Windows, and `legacy` remains available if
a confirmed Owner depends on handshake-era features. Invalid values
fail closed during Owner endpoint construction.

This is only an SDK connection-mode selection. It changes neither
access credentials, per-request Authorization headers, Endpoint identity,
Owner execution/admission authority, cancellation, nor HTTP connection
pooling. Version pinning must be tested with real Owner `runtime.describe`
under the Gateway service identity, including an unsupported-version
negative control. A future incompatible Owner upgrade must remove or
change the pin before deployment; the fixed modern mode does not silently
fall back to an older protocol. The upstream Client may perform the
spec-defined one-time re-list and resend after a `HEADER_MISMATCH` rejection,
which a conforming server rejects before dispatch; Gateway adds no
application-level retries. Validate that the actual Owner enforces the
header/body boundary, especially for effectful Tools, and preserves
idempotent request IDs. Avoid enabling the pin solely from the SDK
package version. Gateway cancellation warnings remain bounded by the
existing observation deadline. See the Gateway Owner R04/R05 guidance.

## MCP SDK typed Windows Runtime status read (0.10.7 candidate)

The verified Windows-only `2026-07-28` protocol opt-in has one narrow
read-only optimization: an exact `runtime.describe({"schemaVersion":1})`
uses the official SDK `ClientSession.send_request` with its typed MCP
`CallToolRequest`/`CallToolResult`. The SDK `Client.call_tool` driver
otherwise makes a `tools/list` request after each call to discover the
output schema in a fresh session. The typed path avoids that extra network
read but preserves SDK-managed transport, request headers and result typing.
The adapter checks the status response's literal schemaVersion=1, node identity
and targets-list envelope without claiming full output-schema equivalence.
The existing strict B03 projection validates the Runtime's configured and
available booleans; malformed values remain UNKNOWN.

This exception is **not** a general faster tools/call facility. It does
not implement automatic MRTR, output schema refresh, or HEADER_MISMATCH retry,
so its gate is one non-interactive, schema-versioned Owner observation
under an explicitly pinned modern Windows connection only. All other
Owner calls—including Runtime Job effects—continue through the high-level
SDK Client with its full validation and recovery behavior. No new cache,
persistent session, credential identity or effect retry is introduced.
On cancellation, `typed_readonly_call_cancelled` attributes only the SDK
request boundary, not the Runtime's physical availability. Measure
installed-service identity and live Owner observation independently before
enabling protocol opt-in on production.

## Contextual readiness projection (not a tool registry)

Each Gateway CapabilityDescriptor includes the computed `readiness_state`:
`ready` for observed positive provider readiness, `not_ready` for a
negative observation without diagnostic uncertainty, and `unknown` when an
Owner cannot be observed or returns invalid status. Local Gateway
`configured` is a separate fact and never implies Owner readiness. The
legacy `available` boolean remains for existing clients; consuming it alone
loses the critical unknown distinction. The discriminator is computed from
the existing fields and is **not** a second truth database or an admission
decision. In particular, an observation of execution-target readiness does
not prove that an individual Runtime workspace API or domain consumer can
perform a given operation. The Runtime's Job/Attempt and domain consumer own
those respective proofs. For an uncertainty, use direct Owner observation
under the actual intended execution identity; do not permanently blacklist
the capability based on a Gateway timeout.

## Search observation isolation and immutable route identity (0.10.3)

`capability.search` first matches capability names, descriptions and tags against the
in-process route table. Only matching routes may cause read-only Owner observations.
A Research-only query or unknown capability has zero Owner RPCs; querying
`execution.linux` does not preflight the Windows Runtime. This is an optimization
of *discovery*, not a bypass of the existing Owner authorization/admission checks.
The `includeUnavailable` filter is applied **after** matched Owner observations,
so unknown readiness is still returned under the existing compatibility rule.

`route_digest` is the canonical SHA-256 of the **entire immutable in-process**
route table, including identity, mappings and public descriptive metadata but
excluding credentials, endpoint addresses, and all live observations. It remains
stable when an Owner changes readiness. It is not a signed source/installed-release
attestation and says nothing about whether an operation is authorized or executable.
`system.describe`, `capability.describe`, and `capability.search` expose this
independent route identity. The pre-existing `projection_digest` remains a
**dynamic observation-content digest**. On a search, it now covers all metadata
matched candidates (before `includeUnavailable` and `limit` filtering), not
the entire catalog; it may change when an Owner status or timeout message changes.
Call `capability.describe` for an explicit live readiness observation, and use
`system.describe` for the fastest route-inventory read.

This follows MCP's deterministic discovery / cache hint semantics rather than
adding a Gateway cache, database, queue, or authority. The route map stays
process-scoped and must pass the standard SDK surface/SourceCut release gates.

## Agent tool exposure and transient owner observations

Gateway `capability.describe` is a bounded, *read-only current observation* of
the natural owner; it is not an installed-software inventory or a stable
readiness certificate. An `available=false` response accompanied by an
`observation_error` such as `TimeoutError` means the projection **failed to
observe owner availability**, not that Windows Runtime execution was proven
unavailable. Do not confuse it with `configured=false` or treat it as permission.

For a Windows mismatch: compare `execution.windows` via Gateway
`capability.describe` with direct Windows Runtime `runtime.describe`,
the service's listening socket and authenticated `runtime.describe` from
the Gateway service identity. Retry the read-only observation only when it
can change the selection; preserve failed observations rather than fabricating
an `available=true` cache. The Runtime owner remains the authority for Job,
Workspace, Target, executable and Windows execution context.

For tools installed on a node, see the [Workstation live inventory]
(../../platform/workstation/inventory/README.md). For procedure selection
use the [Capability Catalog](../../catalogs/capabilities/README.md) and
relevant Agent Skill. None changes Gateway routing or execution authority.

Research route discovery differs from executable provider discovery: its
configured=true means that the local composition resolver exists, while
available=false and an UNKNOWN observation explicitly mean that no live
scientific tool/provider readiness has been proved. Research remains queryable
through default capability.search and resolvable via capability.resolve;
includeUnavailable=false must not treat advisory routes as live-ready tools.
The existing search contract deliberately retains entries with an observation
error (UNKNOWN) even under includeUnavailable=false; consumers MUST inspect
each returned descriptor's available and observation_error fields rather than
assuming that search filtering proves a ready provider.

## Linux deployment and rollback

Gateway is a stateless adapter. Use Git, the locked Python environment, and
the existing systemd unit; there is no Gateway-specific Linux publisher or
pre-promotion classifier. Do not change the unit, ingress, Owner configuration
or permissions as part of a code-only upgrade.

1. Prepare the exact intended Git commit in a new directory under
   `/opt/ordivon/gateway/releases/<full-sha>` using
   `git archive <full-sha> services/gateway | tar --strip-components=2 -x -C <new-directory>`.
   Run `uv sync --locked --no-dev --python <service-accessible-pinned-python> --project <new-directory>`.
   Build the virtual environment in its final location; its entrypoint shebangs
   use absolute paths. Keep release contents root-owned, and verify the existing
   Gateway identity can execute the candidate interpreter and OpenTelemetry
   launcher. Do not install the interpreter under a systemd-protected home.
2. Run the candidate SDK tools/list check and the tests for the changed route.
   Establish a positive baseline using the connected authenticated client and
   confirm unauthenticated ingress is denied. If the release intentionally changes
   an interface, identify the affected current clients and refresh or update them
   together. An old schema with no consumer is not a deployment requirement.
3. Save the current symlink target and MainPID. Using the existing deployment
   access, make a sibling symlink to the candidate and replace `current` with
   `mv -Tf` on the same filesystem, then restart only
   `ordivon-gateway.service`. Run `packaging/check_running_release.py` against the
   expected SHA and old PID to wait for the new process, HTTP health and local denial.
4. Through the actual authenticated MCP client, refresh tools and exercise the
   affected Owner operations. Check actual business results (and that disallowed
   operations do not reach the Owner). If readiness or the consumer checks fail,
   atomically restore the previous target, restart Gateway, and confirm the old
   version works. Keep that directory intact.

Request authorization stays in Gateway/Host/Security at runtime. For a real
identity, route or policy migration, validate the affected consumers through
the existing Owner and Security interfaces. Do not read another service's
private credential store. No extra deployment role or policy engine is needed.

**Optional offline check of two already-authorized policy observations.** The normal
post-restart check above is unchanged. If your authorized acceptance client already
observed one expected permit and one expected refusal using the PDP's
`X-Ordivon-Policy-Standing: v1`, pipe their captures (allow first) to:

```sh
python3 packaging/check_running_release.py --check-policy-pair \
  "$EXPECTED_REGO_SHA256" "$EXPECTED_ALLOW_INPUT_SHA256" "$EXPECTED_DENY_INPUT_SHA256" "$MAX_AGE_SECONDS"
```

Supply the three `sha256:<hex>` expectations from the reviewed policy and intended
canary wire bytes, independently of the captures. Standard input is a JSON array
of two records, each with exactly `requestId`, `requestBodyB64` (the actual sent
UTF-8 JSON bytes, **not** reserialized JSON), `responseStatus`, `responseRequestId`
(the echoed HTTP header) and `responseBody` (the returned JSON object). Do not pass
HTTP headers, tokens or private policy data. The check does not contact the PDP,
issue a permit or attest capture origin. Exit 0 means only that the supplied
observations match the declared canaries and age window, in one instance with one
policy and data commitment. Exit 3 means the pair was not established, not that an
operator was denied. Neither outcome changes the ordinary release-readiness result.


## Linux PG Runtime business delivery (official MCP SDK)

Gateway forwards real Linux Runtime Job and Artifact operations through the full
upstream MCP SDK `Client.call_tool`. The former six-tool special case for
`workspace.exec`, `job.list`, `job.observe`, `job.get`, `job.cancel`
and `artifact.read` has been retired from Gateway source: the natural Owner
supports high-level SDK output-schema validation for these tools.

This removal follows **actual installed Owner consumer proof**, not merely
merged source. On 2026-11-16 the connected PostgreSQL Runtime v1 was queried
using high-level MCP Client calls for all six tools. A real one-shot
`workspace.exec` returned a native Job; `job.list` matched the request ID,
`job.get` and `job.observe` returned terminal physical receipts, and
`artifact.read` returned exact UTF-8 stdout with a source digest. A separate
bounded `sleep` Job was physically cancelled with high-level `job.cancel`,
then observed as cancelled. The first attempt to cancel an *already completed*
Job returned the natural Runtime's typed `RECONCILIATION_REQUIRED` error;
that is a distinct Owner semantic issue, not an SDK schema failure.

Earlier installed Runtime instances had an incomplete outputSchema for Job
responses and forced Gateway to bypass high-level SDK validation after a
completed physical effect. That observation is historical, not an ongoing
justification for maintaining a parallel adapter. The current source returns
to the mature SDK driver with no second HTTP client, retry, Job store or
effect authority. Preserve public Gateway Tool names and Owner identity
bindings unchanged.

**Currentness boundary:** historical source versions and past incident PIDs
do not identify the currently running Gateway. Verify `systemctl` MainPID,
`/proc/<PID>/cwd`, `/opt/ordivon/gateway/current`, and the exact immutable
release before interpreting any source or CI result. The original installed
`packaging/check_running_release.py` proves local readiness only; an
authenticated connected Agent must separately read the actual Host/Runtime
Tool result and original Artifact bytes. Runtime Owner fixes are independently
qualified by Runtime, not by Gateway source. UNKNOWN consumer delivery stays
UNKNOWN.

Proof of business delivery requires the original owner Job identity, terminal
evidence, source-qualified output bytes, and an independently verified Artifact
digest. Gateway route readiness and HTTP /health alone do not prove it.


## Runtime result fidelity

Runtime Job state, output and Artifact identity come from the Runtime Owner.
Gateway must not turn string `"false"` into end-of-file, accept ill-typed or
out-of-range chunk offsets, or infer inventory completeness from missing or
malformed Owner data. Job exit code is an integer, not a JSON boolean.
A terminal Job does not establish domain success. Native result-projection
tests and the connected consumer verify these boundaries independently.

## Linux Runtime native release via Gateway (candidate R11)

Gateway `runtime.release.apply` routes to Runtime Owner's existing `release.apply`
on the verified `runtime.linux` node `linux-pg`; it does **not** call a shell
installer or expose installation paths, tokens, or PG credentials. Input:
`requestId`, `workspaceId`, exact Runtime-owner `commit`,
`candidateManifestDigest`, `expectedToolCount`. After a lost Gateway/Runtime
response, call **only** `runtime.release.get` with the same `requestId`, same
authenticated Principal and issuer. No new request key and no command retry.

Release authority remains in Runtime's qualified PG ReleaseEffect, existing
operator service, and digest-bound installation receipt. A deployed receipt,
not a successful Gateway process exit, establishes successful release. The
Gateway requires both trusted HTTP ingress identity and an exact Security
AuthZEN `runtime.release.linux` ALLOW before any apply; without an installed
PDP grant it fails closed. Runtime's Owner service credential is not a substitute
for the caller's authorization. The original `execution.linux` capability
remains for ordinary bounded Jobs and is **not** a self-release path.

### Availability and deployment gate

Historical Tool counts, README version strings, source tests and a healthy
Gateway route do not establish the running capabilities. Read each candidate's
`mcp-surface.json` and `pyproject.toml`, then verify the installed native MCP
SDK contract and true systemd PID/cwd plus a connected authenticated Agent.
The Gateway may expose `runtime.release.apply` while a particular Principal
still lacks the independent Security AuthZEN `runtime.release.linux` ALLOW.
Owner-native PostgreSQL ReleaseEffect and its immutable receipt, exact Tool
action and actual Artifact bytes remain separate consumer obligations.
Never replace them with an `execution.submit` or manual binary copy.

## Agent discovery of native Linux Runtime release (R13)

A future installed Gateway package may answer capability.search with query
runtime.release.linux or release, optionally category=release, to discover
the fixed Linux Runtime release route and its truth boundary. This reuses
the established route catalog, rather than a second capability registry.

The discovered route does not confer authority. configured=true requires
the exact native Runtime node linux-pg, valid local Linux target status,
and its structured release configured flag. Even then, available=false
and readiness UNKNOWN because Owner metadata alone cannot prove which
Gateway tool is actually installed, who has a live Security AuthZEN grant,
or whether a candidate ReleaseEffect will be admitted. Explicit source
structuredReleaseConfigured=false means NOT_READY, while malformed fields
remain UNKNOWN. It is forbidden to satisfy a requested release by sending
a generic execution.linux shell installer. R13 only changes SourceCut,
package version and routeDigest, NOT the MCP tool schema or Surface Epoch 12.

### Stable Skills consumer ABI

`skills.call(operation, arguments)` forwards read-only Skills operations to
the existing configured Skills Owner. Use operation `describe` with an empty
argument object to inspect the live Owner tool contracts. Operations `list`,
`search`, `resolve`, and `read` forward their arguments without mirroring the
backend parameter schema; backend validation and snapshot/package fences remain
authoritative. A new backend argument does not change the Gateway ABI.
The Gateway HTTP ingress still requires its existing verified Principal, and
the Skills Owner enforces its existing content visibility. No arbitrary Owner,
URL, executable, or write operation is selectable through this interface.
The additive Gateway tool requires one initial client tool-surface refresh;
subsequent changes to supported Skills operation schemas do not.

### Native Harness execution profile

Use the Runtime and Gateway Harness systemd examples together. The dedicated
`/harness/mcp` route shares the existing Runtime process and database but uses
a distinct bearer and Runtime principal. Verify the existing Harness issuer
function is in the same database before enabling; the ordinary `/mcp` route
must continue to accept its existing callers unchanged.

The verified local Harness MCP client presents the exact `request:harness:`
key already committed in its Run Journal; the dedicated Runtime checks the
original intent, plan and current fence. Gateway keeps its usual per-principal
key isolation for every other ingress. Use the original request ID for
resolve, observe and artifact read; a missing or invalid fence cannot issue
a new Job. Keep credentials in systemd credential files, not in Git or logs.
