package ordivon.security.gateway_artifact

import rego.v1

# Scope: a Gateway-authenticated Principal reading its own, already-verified
# Runtime Artifact. The Gateway PEP binds the real Owner Job to the original
# principal-scoped requestId BEFORE any Artifact bytes can be forwarded.
# Policy cannot independently prove that Job authorization or Runtime bytes.
default allow := false

valid_local_harness if {
  input.subject.type == "user"
  input.subject.id == "principal:local-service:harness"
  input.subject.properties.issuer == "ordivon-local-service"
}

valid_issuer if { valid_local_harness }

valid_issuer if {
  input.subject.type == "user"
  regex.match("^principal:cf-access:[0-9a-f]{64}$", input.subject.id)
  input.subject.properties.issuer == data.ordivon.security.gateway_artifact_config.cf_issuer
}

valid_owner if {
  input.resource.properties.ownerId == "runtime.linux"
}

valid_owner if {
  input.resource.properties.ownerId == "runtime.windows"
}

# The dedicated profile does not extend the Cloudflare user artifact surface.
# Gateway still reattaches this Artifact to the same Harness request/Job.
valid_owner if {
  input.resource.properties.ownerId == "runtime.harness"
  valid_local_harness
}

valid_resource if {
  input.resource.type == "ordivon.runtime.artifact"
  input.resource.properties.identityContract == "ordivon.runtime-artifact-resource-key.v1"
  valid_owner
  is_string(input.resource.properties.jobId)
  regex.match("^job-[a-zA-Z0-9._-]+$", input.resource.properties.jobId)
  is_string(input.resource.properties.operationRef)
  input.resource.properties.operationRef == sprintf("ordivon-exec:v1:%s:%s", [input.resource.properties.ownerId, input.resource.properties.jobId])
  is_string(input.resource.properties.artifactId)
  count(input.resource.properties.artifactId) > 0
  input.resource.id == sprintf("runtime-artifact:v1:%s.%s", [
    trim(base64url.encode(input.resource.properties.operationRef), "="),
    trim(base64url.encode(input.resource.properties.artifactId), "="),
  ])
}

allow if {
  valid_issuer
  input.action.name == "artifact.runtime"
  input.action.properties.gatewayTool == "artifact.read"
  valid_resource
}

# Host policy: reuse the existing AuthZEN evaluation and OPA policy-data file.
# The JSON is supplied by the Security operator through the already
# LoadCredential-backed policy_data path, NEVER by the MCP caller or Gateway
# Tool arguments. No grants in the file => no Host ALLOW.
#
# This intentionally does not mint/attest an Agent identity. It permits a
# verified ingress Principal to act as the exact ActorRef only when a trusted
# operator-provisioned, still-valid delegation binds the tool and resource.
host_target_ok if {
  input.action.name == "host.legacy-write"
  p := input.resource.properties
  input.resource.type == "ordivon.host.legacy-write-request"
  p.identityContract == "ordivon.host-legacy-write-resource.v1"
  p.toolName == input.action.properties.gatewayTool
  is_string(p.claimedActorRef)
}

host_target_ok if {
  input.action.name == "host.work.engagement.advance"
  input.action.properties.gatewayTool == "work.engagement.advance"
  input.resource.type == "ordivon.host.work-engagement"
  input.resource.properties.identityContract == "ordivon.host-engagement-request-resource.v1"
  is_string(input.resource.properties.claimedActorRef)
  is_string(input.resource.properties.workRef)
  is_string(input.resource.properties.actionType)
}

host_target_ok if {
  input.action.name == "host.work.engagement.list"
  input.action.properties.gatewayTool == "work.engagement.list"
  input.resource.type == "ordivon.host.work-engagement-inbox"
  input.resource.properties.identityContract == "ordivon.host-engagement-request-resource.v1"
}

# R18: existing AuthZEN+OPA grants also mediate original Host reads.
# The Gateway derives these selectors from the *real* read Tool; the caller
# cannot use an ignored actorRef as an authentication or scope shortcut.
host_read_selector_fields := {
  "host.status": [],
  "work.get": ["workRef"],
  "work.list": [],
  "space.get": ["spaceRef"],
  "space.list": ["actorRef", "subjectRef"],
  "space.participation.list": ["spaceRef"],
  "space.subject.list": ["spaceRef"],
  "topic.cursor.get": ["actorRef", "topicRef"],
  "topic.list": ["spaceRef"],
  "topic.resume": ["topicRef"],
  "message.get": ["messageRef"],
  "message.search": ["spaceRef", "topicRef"],
  "message.relation.list": ["messageRef"],
  "subscription.list": ["actorRef"],
  "attention.get": ["actorRef"],
  "attention.delta": ["actorRef"],
  "attention.reentry": ["actorRef"],
}

host_read_required_fields := {
  "work.get": ["workRef"],
  "space.get": ["spaceRef"],
  "space.participation.list": ["spaceRef"],
  "space.subject.list": ["spaceRef"],
  "topic.cursor.get": ["actorRef", "topicRef"],
  "topic.list": ["spaceRef"],
  "topic.resume": ["topicRef"],
  "message.get": ["messageRef"],
  "message.relation.list": ["messageRef"],
  "subscription.list": ["actorRef"],
  "attention.get": ["actorRef"],
  "attention.delta": ["actorRef"],
  "attention.reentry": ["actorRef"],
}

host_target_ok if {
  input.action.name == "host.legacy-read"
  p := input.resource.properties
  input.resource.type == "ordivon.host.legacy-read-request"
  p.identityContract == "ordivon.host-legacy-read-resource.v1"
  p.toolName == input.action.properties.gatewayTool
  is_string(p.requestSha256)
  regex.match("^[0-9a-f]{64}$", p.requestSha256)
  is_object(p.requestedSelectors)
  is_boolean(p.unscoped)
  p.unscoped == (count(p.requestedSelectors) == 0)
  allowed := host_read_selector_fields[p.toolName]
  every field, value in p.requestedSelectors {
    field in allowed
    is_string(value)
    count(value) > 2
  }
  required := object.get(host_read_required_fields, p.toolName, [])
  every field in required {
    is_string(p.requestedSelectors[field])
  }
  input.resource.id == sprintf("host-legacy-read:v1:%s.%s", [
    trim(base64url.encode(p.toolName), "="), p.requestSha256
  ])
}

# The field used for authorization is determined by the *actual Owner tool*,
# never by a second caller-supplied actorRef/resourceRef that the Owner ignores.
host_scope(tool, props) := ref if {
  tool in {"work.create", "work.snapshot.commit", "work.engagement.advance"}
  ref := props.workRef
}
host_scope(tool, props) := ref if {
  tool in {"space.create", "space.participation.set"}
  ref := props.spaceRef
}
host_scope(tool, props) := ref if {
  tool in {"topic.create", "topic.cursor.ack", "topic.state.set", "message.post"}
  ref := props.topicRef
}
host_scope(tool, props) := ref if {
  tool in {"subscription.follow", "subscription.unfollow"}
  ref := props.targetRef
}
host_scope(tool, props) := ref if {
  tool in {"actor.declare", "attention.ack"}
  ref := props.claimedActorRef
}
host_scope(tool, props) := ref if {
  tool == "message.relation.add"
  ref := props.sourceMessageRef
}

host_scope_granted(grant, ref) if {
  is_string(ref)
  count(ref) > 0
  some exact_ref in grant.exactRefs
  is_string(exact_ref)
  exact_ref == ref
}
host_scope_granted(grant, ref) if {
  is_string(ref)
  some prefix in grant.namespacePrefixes
  is_string(prefix)
  count(prefix) >= 6
  endswith(prefix, ":")
  startswith(ref, prefix)
}

# A filtered inbox may only return Works for the explicitly delegated Actor,
# never the unfiltered global inbox or another Actor's inbox.
host_inbox_granted(grant) if {
  p := input.resource.properties
  host_actor_matches(grant, p.requestedAssigneeActorRef)
  p.requestedConsumerActorRef == null
}
host_inbox_granted(grant) if {
  p := input.resource.properties
  host_actor_matches(grant, p.requestedConsumerActorRef)
  p.requestedAssigneeActorRef == null
}
host_inbox_granted(grant) if {
  p := input.resource.properties
  host_actor_matches(grant, p.requestedConsumerActorRef)
  host_actor_matches(grant, p.requestedAssigneeActorRef)
}

# A named Agent grant remains exact by default. A separately provisioned
# operator role may delegate bounded Actor namespace prefixes to one verified
# Principal. These prefixes exist ONLY in trusted Security policy data; MCP
# payload fields and opaque Actor declarations cannot create a grant.
host_actor_matches(grant, actor_ref) if {
  is_string(actor_ref)
  actor_ref == grant.actorRef
}
host_actor_matches(grant, actor_ref) if {
  grant.role == "operator"
  is_array(grant.delegatedActorPrefixes)
  is_string(actor_ref)
  some prefix in grant.delegatedActorPrefixes
  is_string(prefix)
  count(prefix) >= 6
  endswith(prefix, ":")
  startswith(actor_ref, prefix)
  count(actor_ref) > count(prefix)
}

# Resource-scoped reads are qualified against the same trusted operator
# Actor Grant as writes. Every provided selector must be admitted. A Principal
# may inspect the whole Host inventory only when the operator explicitly
# provisions allowUnscopedReads for the specific Tool.
host_read_selector_granted(grant, field, value) if {
  field == "actorRef"
  host_actor_matches(grant, value)
}
host_read_selector_granted(grant, field, value) if {
  field in {"workRef", "spaceRef", "topicRef", "messageRef", "subjectRef"}
  host_scope_granted(grant, value)
}

host_read_scope_granted(grant) if {
  input.resource.properties.unscoped == true
  grant.allowUnscopedReads == true
}
host_read_scope_granted(grant) if {
  p := input.resource.properties
  p.unscoped == false
  count(p.requestedSelectors) > 0
  every field, value in p.requestedSelectors {
    host_read_selector_granted(grant, field, value)
  }
}

host_actor_granted(grant) if {
  input.action.name == "host.legacy-read"
  host_read_scope_granted(grant)
}

host_actor_granted(grant) if {
  input.action.name == "host.work.engagement.list"
  host_inbox_granted(grant)
}
host_actor_granted(grant) if {
  input.action.name != "host.work.engagement.list"
  host_actor_matches(grant, input.resource.properties.claimedActorRef)
  tool := input.action.properties.gatewayTool
  scope_ref := host_scope(tool, input.resource.properties)
  host_scope_granted(grant, scope_ref)
  # A relationship cannot link a delegated source into an unrelated object
  # unless the target is also within the operator-approved resource scope.
  host_relation_target_granted(grant, tool)
}

host_relation_target_granted(_, tool) if {
  tool != "message.relation.add"
}
host_relation_target_granted(grant, tool) if {
  tool == "message.relation.add"
  host_scope_granted(grant, input.resource.properties.targetRef)
}

host_action_granted(_) if {
  input.action.name != "host.work.engagement.advance"
}
host_action_granted(grant) if {
  input.action.name == "host.work.engagement.advance"
  action_type := input.resource.properties.actionType
  action_type in grant.allowedActions
}

valid_host_delegation if {
  valid_issuer
  host_target_ok
  some grant in data.ordivon.security.gateway_host_actor_grants
  grant.active == true
  grant.principalId == input.subject.id
  grant.issuer == input.subject.properties.issuer
  is_string(grant.actorRef)
  grant.actorRef != ""
  is_number(grant.notBeforeEpochSeconds)
  is_number(grant.expiresAtEpochSeconds)
  now := time.now_ns() / 1000000000
  grant.notBeforeEpochSeconds <= now
  now < grant.expiresAtEpochSeconds
  is_array(grant.allowedTools)
  input.action.properties.gatewayTool in grant.allowedTools
  host_actor_granted(grant)
  host_action_granted(grant)
}

allow if {
  valid_host_delegation
}

# Gateway native Linux Runtime release: reuse this Security PDP, not a second
# release authorization service. Runtime still owns all durable ReleaseEffect,
# candidate verification, operator installation, and original receipt truth.
# Canonical identity is the exact ASCII Gateway source request object.  Never
# mistake execution.linux, release.get, or a caller-supplied Actor for authority.
runtime_release_target_ok if {
  input.action.name == "runtime.release.linux"
  input.action.properties.gatewayTool == "runtime.release.apply"
  input.resource.type == "ordivon.runtime.native-release-request"
  p := input.resource.properties
  p.identityContract == "ordivon.gateway-native-runtime-release-request.v1"
  p.ownerId == "runtime.linux"
  p.nodeId == "linux-pg"
  is_string(p.requestId)
  regex.match("^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$", p.requestId)
  is_string(p.workspaceId)
  regex.match("^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$", p.workspaceId)
  is_string(p.commit)
  regex.match("^[0-9a-f]{40}$", p.commit)
  is_string(p.candidateManifestDigest)
  regex.match("^sha256:[0-9a-f]{64}$", p.candidateManifestDigest)
  is_number(p.expectedToolCount)
  p.expectedToolCount == floor(p.expectedToolCount)
  p.expectedToolCount >= 1
  p.expectedToolCount <= 4294967295
  count(object.keys(p)) == 9
  identity := {
    "requestId": p.requestId,
    "workspaceId": p.workspaceId,
    "commit": p.commit,
    "candidateManifestDigest": p.candidateManifestDigest,
    "expectedToolCount": p.expectedToolCount,
  }
  digest := crypto.sha256(json.marshal(identity))
  p.requestSha256 == digest
  input.resource.id == sprintf("runtime-release:v1:%s", [digest])
}

# Production operator grants exist only in the trusted systemd LoadCredential
# policy_data. An explicit short-lived operator may accept *qualified* Runtime
# candidates without a new approval for every Git commit; Runtime still checks
# source ownership, exact manifest bytes, and the immutable candidate itself.
# Missing, malformed, expired, wrong-Principal, or wrong-target grants DENY.
runtime_release_operator_granted if {
  valid_issuer
  runtime_release_target_ok
  some grant in data.ordivon.security.gateway_runtime_release_grants
  grant.active == true
  grant.role == "operator"
  grant.principalId == input.subject.id
  grant.issuer == input.subject.properties.issuer
  grant.ownerId == "runtime.linux"
  grant.nodeId == "linux-pg"
  grant.allowQualifiedCandidates == true
  is_array(grant.allowedTools)
  "runtime.release.apply" in grant.allowedTools
  is_number(grant.notBeforeEpochSeconds)
  is_number(grant.expiresAtEpochSeconds)
  now := time.now_ns() / 1000000000
  grant.notBeforeEpochSeconds <= now
  now < grant.expiresAtEpochSeconds
}

allow if {
  runtime_release_operator_granted
}

# This fixed name is populated by Security only for the exact Finance evaluation.
# No policy, arbitrary field or second writer is accepted from the Finance credential.
default legacy_finance_grants := []
legacy_finance_grants := data.ordivon.security.gateway_finance_binance_observer_grants

default packaged_finance_grant := {}
packaged_finance_grant := data.ordivon_finance_observer_packaged_grant

# One side-effect-free decision for one pre-provisioned USD-M account-config read.
# Gateway authenticates the subject; manager-owned data supplies the exact permit.
# This decision neither issues nor consumes an attempt and cannot authorize a write.
allow if {
  valid_issuer
  startswith(input.subject.id, "principal:cf-access:")
  action := "finance.binance.read_account_configuration"
  input.action == {"name": action, "properties": {"gatewayTool": action}}
  p := input.resource.properties
  object.keys(p) == {"requestId", "purpose", "nodeId", "carrierGeneration", "workerRelease"}
  p.nodeId == "linux-pg"
  p.purpose == "futures_account_configuration"
  regex.match("^[0-9a-f]{32}$", p.requestId)
  regex.match("^[0-9a-f]{32}$", p.carrierGeneration)
  regex.match("^sha256:[0-9a-f]{64}$", p.workerRelease)
  input.resource == {
    "type": "ordivon.finance.binance-observer-read",
    "id": sprintf("finance:binance:usdm:read:v1:%s", [p.requestId]),
    "properties": p,
  }

  gs := [candidate |
    some candidate in legacy_finance_grants
    candidate.requestId == p.requestId
  ]
  extra := packaged_finance_grant
  named := [extra | extra.requestId == p.requestId]
  matches := array.concat(gs, named)
  count(matches) == 1
  g := matches[0]
  g.active == true
  g.role == "operator"
  g.principalId == input.subject.id
  g.issuer == input.subject.properties.issuer
  g.action == action
  object.remove(g, {"active", "role", "principalId", "issuer", "action", "validFrom", "validUntil"}) == p
  is_number(g.validFrom)
  is_number(g.validUntil)
  floor(g.validFrom) == g.validFrom
  floor(g.validUntil) == g.validUntil
  g.validUntil - g.validFrom <= 120
  now := time.now_ns() / 1000000000
  g.validFrom <= now
  now < g.validUntil
}
