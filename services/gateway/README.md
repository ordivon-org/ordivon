# Ordivon Gateway

Thin, non-authoritative northbound MCP adapter over Ordivon natural owners.

Gateway owns only:
- stable public action names;
- capability projection;
- owner routing;
- request/response compatibility;
- correlation/reference normalization.

Gateway never owns Runtime Job/Attempt truth, Host continuity truth, Harness run truth, OAuth/credential authority, Plugin/Skill semantics, or domain completion.

B01 is intentionally small. The public schema avoids fast-moving closed enums such as Runtime execution-context values. Provider-owned context data stays opaque at the Gateway boundary; Gateway only lowers the generic envelope into the owner field and leaves semantic validation to the owner.

For `execution.windows`, Gateway accepts either the legacy provider-defined string context or a provider-defined JSON object. A string is forwarded as Runtime `windowsAuthority`; an object is forwarded unchanged as Runtime `windowsContext`. Capability projection prefers Runtime `windowsContexts` when the owner advertises them, so identity/privilege composition remains Runtime-owned rather than duplicated in Gateway.

Windows release dependencies are materialized with uv `--link-mode copy` so each release owns its file ACLs independently of the shared package cache. Carrier activation must preserve the existing Service SID, credential-file, and Cloudflare Access boundaries; this release-isolation rule does not authorize a public cutover.


## Host northbound boundary

The default external Plugin connects only to Gateway. Gateway exposes normal Host continuity and collaboration actions through stable northbound names while Host remains the semantic owner.

- continuity get/list/observe and adopt/checkpoint/attention (compatibility)
- continuity find/changes (preferred discovery/change vocabulary; mechanical recency only)
- collaboration list/search/post (compatibility)
- collaboration publish (preferred write vocabulary; explicit global or continuity scope)

Gateway exposes host.status as a read-only northbound projection of Host status while Host remains the semantic owner. Owner administration and Doctor/recovery actions remain direct-owner concerns.

Checkpoint payloads are opaque objects at the Gateway boundary. Host validates the current WorkingCheckpoint schema; Gateway does not maintain a second Host checkpoint ontology.

## External pull workers (candidate R3)

Gateway can optionally enable the provider-neutral external pull-worker transport by setting
ORDIVON_GATEWAY_EXTERNAL_WORKER_DB to a durable SQLite path. When enabled, enrolled workers
contribute their current operator-bounded capabilities to the normal Gateway capability
projection and execution.submit/get/cancel plus artifact.read remain the northbound API.

Worker HTTP routes live under /v1/workers/* and /v1/operations/*. Runtime requests are
Ed25519 signed and replay-fenced. Enrollment is disabled unless
ORDIVON_GATEWAY_WORKER_ENROLLMENT_TOKEN_FILE is configured.

This transport is execution-delivery mechanics only. It does not close Admission Fabric
AF-S2 capability authorization, does not establish domain EffectAuthority, and does not
grant shell workers browser authority.


## Interactive Principal authorization boundary

When the optional AuthZEN authorizer is configured, Gateway acts only as the policy-enforcement
point for server-derived resources. Verified ingress identity comes from the trusted HTTP ingress
middleware; caller Tool arguments and MCP metadata are never Principal proof.

Two H2 targets are currently qualified in Gateway source:

- `artifact.runtime` -> the exact Runtime Artifact resource derived from `operationRef + artifactId`;
- `host.message.post` -> the exact Host Actor resource derived from `authorActorRef`.

The Host Actor resource uses:

```text
type = ordivon.host.actor
id = host-actor:v1:<base64url(actorRef)>
identityContract = ordivon.host-actor-resource-key.v1
```

For `message.post`, AuthZEN answers only whether the verified interactive Principal may act as the
named Host Actor. The message body, claimed scientific standing, and other caller-authored semantic
content are not exported to the PDP and are not authorized by this decision. Host remains the
message/ActorRef semantic owner; the applicable domain remains authoritative for the truth of the
message. A successful Principal-to-Actor authorization therefore does not turn a Host message into
scientific acceptance or external-effect authority.

Host Actor authorization accepts only the H2 interactive-Principal AuthZEN decision shape
(schema v3). The H3 delegated-Agent Artifact contract is not silently reused for actor
impersonation. AuthZEN enablement remains default-off and reversible through Gateway configuration.
