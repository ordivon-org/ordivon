from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


@dataclass(frozen=True)
class CapabilityRoute:
    capability: str
    owner_id: str
    category: str
    owner_tool: str | None
    context_mode: str
    truth_boundary: str
    description: str
    tags: tuple[str, ...] = ()
    execution_target: str | None = None
    default_context: str | None = None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OwnerDescriptor(StrictModel):
    owner_id: str
    role: str
    configured: bool


class ReadinessFact(StrictModel):
    owner_id: str
    predicate: str
    state: Literal["supported", "refuted", "unobserved", "invalid", "contradictory"]
    source: str


ReadinessPurpose = Literal[
    "configuration",
    "status",
    "authorization",
    "binding",
    "submission",
    "receipt",
    "artifact",
    "resource",
    "acceptance",
]

_CHECK_PURPOSE: dict[str, ReadinessPurpose] = {
    "inspect_owner_configuration": "configuration",
    "inspect_owner_write_configuration": "configuration",
    "inspect_installed_tools_list": "configuration",
    "runtime.describe": "status",
    "host.status": "status",
    "inspect_current_security_decision": "authorization",
    "capability.resolve": "binding",
    "workspace.exec": "submission",
    "execution.get": "receipt",
    "runtime.release.get": "receipt",
    "artifact.read": "artifact",
    "work.get": "resource",
    "verify_domain_evidence": "acceptance",
}


class ReadinessCheck(StrictModel):
    direction: Literal["forward", "reverse"]
    owner_id: str
    action: str
    expected_evidence: str
    purpose: ReadinessPurpose
    effect: Literal["read_only", "requires_authorized_context"]
    execution_state: Literal["proposed_not_executed"] = "proposed_not_executed"
    request: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def classify_proposal(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        action = data.get("action")
        if not isinstance(action, str) or action not in _CHECK_PURPOSE:
            raise ValueError("unclassified readiness action")
        purpose = _CHECK_PURPOSE[action]
        effect = (
            "read_only" if purpose in {"configuration", "status"} else "requires_authorized_context"
        )
        if data.get("purpose", purpose) != purpose or data.get("effect", effect) != effect:
            raise ValueError("readiness proposal conflicts with action")
        return {**data, "purpose": purpose, "effect": effect}


class ReadinessOwnerStatusWitness(StrictModel):
    """Digest of actual Owner status JSON; not Owner-signed truth."""

    owner_id: str
    tool_name: Literal["runtime.describe", "host.status"]
    disposition: Literal["response_received", "no_result", "skipped_unconfigured"]
    payload_digest: str | None = None
    payload_bytes: int | None = None


class ReadinessInquiry(StrictModel):
    """Evidence and falsifiable checks, not permission to perform a side effect."""

    scope: Literal["owner_status", "multi_owner_status", "route_metadata"]
    observations: list[ReadinessOwnerStatusWitness] = Field(default_factory=list)
    facts: list[ReadinessFact] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    possible_explanations: list[str] = Field(default_factory=list)
    next_checks: list[ReadinessCheck] = Field(default_factory=list)


class CapabilityDescriptor(StrictModel):
    capability: str
    owner_id: str
    category: str
    configured: bool
    available: bool
    context_mode: Literal["none", "provider-defined-string", "provider-defined-json"]
    contexts: list[Any] = Field(default_factory=list)
    owner_node_id: str | None = None
    owner_node_ids: list[str] = Field(default_factory=list)
    observation_error: str | None = None
    truth_boundary: str
    description: str = ""
    tags: list[str] = Field(default_factory=list)

    readiness_state: Literal["ready", "not_ready", "unknown"] = "unknown"

    @model_validator(mode="after")
    def derive_readiness_state(self) -> CapabilityDescriptor:
        """Single truth rule, represented as a normal MCP-schema field.

        MCP's tool response validation uses the validation-mode JSON Schema.
        Pydantic computed fields appear only in the serialization schema and
        would be rejected by MCP as extra output: derive a declared field here.
        """
        if self.available:
            self.readiness_state = "ready"
        elif self.observation_error is not None:
            # Configuration is a distinct fact. A failed observation does not
            # establish the natural Owner's operational readiness either way.
            self.readiness_state = "unknown"
        else:
            self.readiness_state = "not_ready"
        return self


class ReadinessFactChange(StrictModel):
    owner_id: str
    predicate: str
    source: str
    previous_states: list[str]
    current_states: list[str]


class ReadinessProbeReceipt(StrictModel):
    owner_id: str
    action: Literal["runtime.describe", "host.status"]
    request: dict[str, Any]
    outcome: Literal["result_observed", "no_result", "invalid_result", "skipped_unconfigured"]
    execution_state: Literal["attempted_read_only", "not_executed"]
    evidence_source: Literal["same_owner_status_second_observation"]
    first_payload_digest: str | None = None
    latest_payload_digest: str | None = None


class ReadinessVerification(StrictModel):
    """A second status observation, not a cryptographic Owner attestation."""

    method: Literal["one_explicit_bounded_reobservation"]
    initial_readiness_state: Literal["ready", "not_ready", "unknown"]
    initial_projection_digest: str
    latest_projection_digest: str
    initial_inquiry: ReadinessInquiry
    receipts: list[ReadinessProbeReceipt]
    fact_changes: list[ReadinessFactChange]
    verdict: Literal[
        "same_owner_observation_stable",
        "changed_observation",
        "still_unresolved",
        "no_qualified_probe",
    ]


class CapabilityInquiryProjection(StrictModel):
    """Explicit investigation endpoint, keeping capability.describe ABI unchanged."""

    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-capability-inquiry"] = "ordivon.gateway-capability-inquiry"
    truth_role: Literal["read-only-owner-evidence-not-authority"] = (
        "read-only-owner-evidence-not-authority"
    )
    capability: str
    owner_id: str
    readiness_state: Literal["ready", "not_ready", "unknown"]
    route_digest: str | None = None
    projection_digest: str
    inquiry: ReadinessInquiry
    verification: ReadinessVerification | None = None


MatchKind = Literal["exact", "prefix", "token", "substring"]


class CapabilitySearchMatch(StrictModel):
    match_kind: MatchKind
    capability: CapabilityDescriptor


class CapabilitySearchProjection(StrictModel):
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-capability-search"] = "ordivon.gateway-capability-search"
    truth_role: Literal["rebuildable-non-authoritative-discovery-projection"] = (
        "rebuildable-non-authoritative-discovery-projection"
    )
    query: str
    projection_digest: str
    route_digest: str | None = None
    total_matches: int
    matches: list[CapabilitySearchMatch]


class SystemDescription(StrictModel):
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-system-description"] = "ordivon.gateway-system-description"
    gateway_version: str
    route_digest: str | None = None
    truth_role: Literal["non-authoritative-routing-projection"] = (
        "non-authoritative-routing-projection"
    )
    owners: list[OwnerDescriptor]
    capabilities: list[str]


class CapabilityProjection(StrictModel):
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-capability-projection"] = "ordivon.gateway-capability-projection"
    truth_role: Literal["rebuildable-non-authoritative-projection"] = (
        "rebuildable-non-authoritative-projection"
    )
    projection_digest: str
    route_digest: str | None = None
    capabilities: list[CapabilityDescriptor]


class RuntimeReleaseProjection(StrictModel):
    """Natural Runtime receipt projection, not Gateway effect authority."""

    model_config = ConfigDict(extra="forbid", strict=True)
    contract: Literal["runtime_release_v1"]
    effect_id: str = Field(alias="effectId")
    client_request_id: str = Field(alias="clientRequestId")
    job_id: str = Field(alias="jobId")
    workspace_id: str = Field(alias="workspaceId")
    commit: str
    candidate_manifest_digest: str = Field(alias="candidateManifestDigest")
    expected_tool_count: int = Field(alias="expectedToolCount", ge=1, le=2**32 - 1)
    effect_disposition: Literal[
        "admitted",
        "in_progress",
        "deployed",
        "not_committed",
        "rolled_back",
        "reconciliation_required",
    ] = Field(alias="effectDisposition")
    effect_terminal: bool = Field(alias="effectTerminal")
    receipt_available: bool = Field(alias="receiptAvailable")
    receipt_digest: str | None = Field(default=None, alias="receiptDigest")
    deployed_tool_count: int | None = Field(default=None, alias="deployedToolCount")
    tool_catalog_digest: str | None = Field(default=None, alias="toolCatalogDigest")
    rollback_status: str | None = Field(default=None, alias="rollbackStatus")
    reconciliation_issue: str | None = Field(default=None, alias="reconciliationIssue")
    attempt_state: str | None = Field(default=None, alias="attemptState")
    execution_terminal: bool = Field(alias="executionTerminal")
    execution_disposition: str | None = Field(default=None, alias="executionDisposition")
    delivery_disposition: str = Field(alias="deliveryDisposition")
    recovery_required: bool = Field(alias="recoveryRequired")
    semantic_completion_evaluated: Literal[False] = Field(alias="semanticCompletionEvaluated")


class RuntimeReleaseAdmission(StrictModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    replayed: bool
    release: RuntimeReleaseProjection


class ExecutionReceipt(StrictModel):
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-execution-receipt"] = "ordivon.gateway-execution-receipt"
    operation_ref: str
    capability: str
    owner_id: str
    native_id: str
    state: str
    terminal: bool
    delivery_disposition: str | None = None


class ExecutionResolution(StrictModel):
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-execution-resolution"] = "ordivon.gateway-execution-resolution"
    request_id: str
    capability: str
    owner_id: str
    resolution: Literal["found", "absent", "ambiguous"]
    operation_ref: str | None = None
    native_id: str | None = None
    # Exact Runtime job.list workspace identity. None means unqualified legacy
    # resolution, not proof that the caller's requested workspace matches.
    workspace_id: str | None = None


class ExecutionObservation(ExecutionReceipt):
    kind: Literal["ordivon.gateway-execution-observation"] = "ordivon.gateway-execution-observation"
    execution_disposition: str | None = None
    # Exact optional Owner witnesses, not inferred from state or exit code.
    attempt_id: str | None = None
    attempt_state: str | None = None
    termination_intent: str | None = None
    execution_reason_code: str | None = None
    # Owner-native scheduling evidence. Gateway does not reclassify blockers
    # or infer current placement from a historical observation.
    scheduling: dict[str, Any] | None = None
    exit_code: int | None = None
    recovery_required: bool | None = None
    artifacts_available: bool | None = None
    artifact_count: int | None = None
    artifact_ids: list[str] = Field(default_factory=list)
    artifact_projection_complete: bool | None = None


class ArtifactChunk(StrictModel):
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-artifact-chunk"] = "ordivon.gateway-artifact-chunk"
    operation_ref: str
    owner_id: str
    native_id: str
    artifact_id: str
    offset: int
    next_offset: int
    eof: bool
    digest: str
    content: str


class CapabilityInvocationRecipe(StrictModel):
    recipe_id: str
    kind: Literal["skill", "mise-task", "owner-cli"]
    owner_id: str
    command: list[str] = Field(default_factory=list)
    note: str = ""


class CapabilitySkillBinding(StrictModel):
    ref: str
    skill_id: str
    name: str
    instruction_digest: str
    package_revision: str
    snapshot_revision: str
    instruction_authority: str


class CapabilityResolution(StrictModel):
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-capability-resolution"] = "ordivon.gateway-capability-resolution"
    truth_role: Literal["non-authoritative-composition-route"] = (
        "non-authoritative-composition-route"
    )
    capability: str
    semantic_owner: str
    completion_owner: str
    execution_capability: str | None = None
    study_types: list[str] = Field(default_factory=list)
    skill_candidates: list[str] = Field(default_factory=list)
    selected_skill: CapabilitySkillBinding | None = None
    invocation_recipes: list[CapabilityInvocationRecipe] = Field(default_factory=list)
    source_refs: list[str] = Field(default_factory=list)
    observation_errors: list[str] = Field(default_factory=list)
    non_claims: list[str] = Field(default_factory=list)
    resolution_digest: str
