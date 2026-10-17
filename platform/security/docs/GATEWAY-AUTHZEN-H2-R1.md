# Gateway AuthZEN H2 Principal Authorization R1

Status: SOURCE-INTEGRATED / DEFAULT-OFF REVERSIBLE WIRING; DEPLOYMENT ENABLEMENT REQUIRES QUALIFIED PDP + CREDENTIAL OWNER + POLICY
Date: 2026-09-28

## Decision

Gateway may use the OpenID AuthZEN Authorization API 1.0 Final as the PEP/PDP wire waist for the
H2 interactive-Principal profile. This does not replace Ordivon Agent Admission, Effect Admission,
or natural-owner effect truth.

The two admission profiles remain distinct:

```text
H2 interactive Principal
verified ingress Principal
  -> Gateway-derived capability + resource
  -> AuthZEN Evaluation API
  -> ALLOW / DENY
  -> natural owner

H3 delegated Agent
verified Agent/workload identity
  -> Principal delegation Grant
  -> exact Effect + optional effect-bound approval
  -> Security Agent Admission + Effect Admission
  -> natural-owner effect fence / receipt
```

An H2 AuthZEN ALLOW is capability permission for the already-authenticated Principal. It MUST NOT
be projected as Agent identity, Delegation Grant, effect admission, provider commit, Artifact-byte
truth, or domain success.

## Owner law

- Cloudflare Access / the selected external identity provider owns public authentication evidence.
- Gateway owns PEP composition, server-derived authorization target identity, routing, and
  correlation only.
- The selected AuthZEN-compatible PDP owns the authorization decision for the configured policy
  domain.
- Security owns Ordivon normalization and policy semantics where Ordivon-specific semantics are
  required.
- Delegation Grant, mutable budget, revocation, and effect-bound approval remain with their natural
  authority owner; Gateway MUST NOT persist them.
- Runtime/provider/domain owners remain authoritative for execution/effect/object truth.

## R1 transport contract

`AuthZenPrincipalAuthorizer` sends one standard Evaluation request containing only:

- verified ingress Principal as `subject`;
- Gateway-derived canonical `resource`;
- Gateway capability as `action`.

Caller-authored MCP identity or admission assertions are not copied into the AuthZEN request.

The adapter:

- requires HTTPS, except explicit loopback HTTP for bounded interoperability canaries;
- obtains bearer material through an injected credential provider rather than storing credentials;
- performs no automatic retry;
- requires HTTP 200, a Boolean `decision`, and exact `X-Request-ID` echo;
- fails closed on transport, binding, response-shape, or credential errors;
- emits an internal schema-v3 Gateway authorization decision whose evidence is explicitly
  `interactive-principal-authzen` and whose `authorityProjection` / `effectAdmission` are null.

The existing schema-v2 delegated-Agent decision remains unchanged and still requires admitted
`authorityProjection` plus `effectAdmission` before Gateway may call the natural owner.

### Qualified H2 resource targets

Gateway currently derives two H2 resources without trusting caller-authored policy assertions:

- `artifact.runtime` -> `ordivon.runtime.artifact`, keyed by exact Runtime operation + artifact;
- `host.message.post` -> `ordivon.host.actor`, keyed by the exact `authorActorRef` as
  `host-actor:v1:<base64url(actorRef)>` with identity contract
  `ordivon.host-actor-resource-key.v1`.

The second target answers only whether the verified Principal may act as that Host Actor for
`message.post`. The message body and any claimed scientific/value standing are deliberately not
sent to AuthZEN. Host still owns ActorRef/message semantics and the scientific/domain owner still
owns whether the message content is true or authoritative. The Host Actor target accepts only the
schema-v3 interactive-Principal AuthZEN profile; the schema-v2 delegated-Agent Artifact admission
contract cannot be reused as an actor-impersonation grant.

## Provider stance

The PEP contract is provider-neutral.

Keycloak 26.7.4 is useful as a same-version interoperability oracle because it exposes an AuthZEN
Evaluation API, but that Keycloak feature is explicitly experimental and MUST NOT be treated as the
production PDP solely because the existing Agent-native website lab already uses Keycloak for
OAuth/DPoP.

Fresh 2026-09-29 differential canaries prove Keycloak 26.7.4 discovery, client-credential token,
Evaluation ALLOW, `X-Request-ID` echo, `subject.properties`, and `resource.properties`. The same
experimental implementation rejects the AuthZEN-1.0-valid optional `action.properties` member with
HTTP 400. R1 therefore exports only the natural capability identity in `action.name`; Gateway tool
metadata is not authorization authority and is deliberately not copied into the PDP request. This
is deletion of unnecessary transport metadata, not a Keycloak-specific compatibility shim.

Cerbos direct Evaluation ALLOW/DENY canaries also pass, but the tested implementation does not echo
the exact `X-Request-ID`; treat it as a partial interoperability oracle rather than evidence of full
AuthZEN 1.0 transport conformance. The Gateway adapter keeps the standard request-ID binding and
fails closed rather than weakening that contract for a provider.

OPA/Rego remains valid for Ordivon Agent/Grant/Effect policy semantics; an AuthZEN adapter does not
require replacing Rego or turning Gateway into a policy server.

Interoperability evidence:

- Runtime Job `job-01a0eb9b-e4f4-7803-917c-11447df13034`: Keycloak discovery/token/Evaluation/echo
  wire PASS.
- Runtime Job `job-01a0eb9e-6c55-7bf3-ad94-ee9b4e5a3b83`: field differential isolates
  `action.properties` as the Keycloak 26.7.4 experimental parser gap.
- Runtime Job `job-01a0eba2-20cd-7822-8366-bb2da68c61cc`: patched canonical adapter Keycloak
  ALLOW/DENY PASS with exact request-ID correlation and no authority/effect-admission projection.
- Runtime Job `job-01a0e87c-7ba6-7b10-9fa6-b1a1aaf50abf`: Cerbos direct ALLOW/DENY PASS, exact
  request-ID echo absent.

## Reversible wiring contract

Gateway source may carry an opt-in H2 construction seam without enabling H2 in any deployment.
The seam is valid only when both `ORDIVON_GATEWAY_AUTHZEN_EVALUATION_ENDPOINT` and
`ORDIVON_GATEWAY_AUTHZEN_BEARER_TOKEN_FILE` are configured. The credential value is read through
the existing private credential-file validator at authorization time; bearer bytes are never stored
in Gateway configuration or copied into Agent/model context. Removing those two settings and
restarting Gateway is the immediate rollback and returns `build_server()` to its no-authorizer
default. Incomplete configuration fails closed. Loopback HTTP remains an explicit canary-only opt-in.

This wiring contract is deployment plumbing only. It does not select a production PDP or credential
owner and therefore does not satisfy the live gate below.

## Deployment enablement gate

Gateway source carries the reversible, default-off `main()` wiring. Do not enable that wiring in a deployment until all of these are true:

1. a natural credential owner is selected and Gateway receives only a bounded reference/provider,
   not credential persistence authority;
2. one AuthZEN-compatible PDP is production-qualified and at least one independent interoperability
   oracle passes the same request/decision fixtures;
3. every enabled H2 target has an explicit default-deny policy/resource binding; currently this means `artifact.runtime` and, when Host social writes are exposed through the protected ingress, `host.message.post`;
4. denied, malformed, unavailable, stale/mismatched identity and object-binding cases prove no
   natural-owner invocation, including a different `authorActorRef` for Host Actor authorization;
5. live enablement has an immediate configuration rollback that removes the authorizer without
   changing owner truth;
6. H3 delegated-Agent authorization remains separately gated on trusted Agent/Grant/approval
   evidence and cannot fall back to H2 merely because a Principal session exists.

## Non-goals

R1 does not create:

- an Ordivon OAuth authorization server;
- a Gateway IAM database or credential vault;
- a universal Grant registry;
- a replacement for WebAuthn, OAuth/DPoP, SPIFFE, or provider-native workload identity;
- a second policy engine beside Security;
- effect idempotency, replay reconciliation, or effect receipts inside AuthZEN.
