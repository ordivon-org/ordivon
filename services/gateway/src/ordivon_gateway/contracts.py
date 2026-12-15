from __future__ import annotations

import re
from collections.abc import Callable
from typing import Annotated, Any, Literal, TypedDict, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

from .logic.execution_refs import (
    CONTROL_CHARACTER,
    EXECUTION_REF,
    format_execution_ref,
    parse_execution_ref,
    valid_artifact_id,
)
from .logic.routing import CapabilityRoute as CapabilityRoute
from .logic.routing import default_routes


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


_ORIGINAL = ("operationRef", "requestId", "capability")


class RoutingOperation(StrictModel):
    """Machine-readable scope of system.describe for MCP tools/list."""

    model_config = ConfigDict(frozen=True)
    version: Literal[1] = 1
    backend: Literal["gateway"] = "gateway"
    effects: tuple[Literal["read"]] = ("read",)
    verifiedHttpRequires: tuple[()] = ()
    ownerIdMeaning: Literal["routing_target"] = "routing_target"
    configuredMeans: Literal["transport_configured"] = "transport_configured"
    grantsAuthorization: Literal[False] = False
    verifiedHttpReattachment: tuple[str, ...] = _ORIGINAL
    localReattachment: Literal["original_capability_or_unique_route"] = (
        "original_capability_or_unique_route"
    )


class ReleaseReadback(StrictModel):
    """Recover the original Gateway release even when the apply response was lost."""

    model_config = ConfigDict(frozen=True)
    tool: Literal["runtime.release.get"] = "runtime.release.get"
    effects: tuple[Literal["read"]] = ("read",)
    originalTool: Literal["runtime.release.apply"] = "runtime.release.apply"
    originalInputs: tuple[Literal["requestId"]] = ("requestId",)
    verifiedHttpScope: Literal["same_issuer_and_principal"] = "same_issuer_and_principal"
    useNativeClientRequestId: Literal[False] = False


class ReleaseOperation(StrictModel):
    model_config = ConfigDict(frozen=True)
    version: Literal[1] = 1
    backend: Literal["gateway"] = "gateway"
    capability: Literal["runtime.release.linux"] = "runtime.release.linux"
    effects: tuple[Literal["read"]] | tuple[Literal["execute"]]
    readback: ReleaseReadback = ReleaseReadback()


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
    "inspection",
    "receipt",
    "artifact",
    "resource",
    "acceptance",
]

_CHECKS: dict[str, tuple[ReadinessPurpose, str, str | None]] = {
    "inspect_owner_configuration": ("configuration", "forward", "gateway.owner_endpoint_qualified"),
    "inspect_owner_write_configuration": (
        "configuration",
        "forward",
        "gateway.host_write_endpoint_qualified",
    ),
    "inspect_installed_tools_list": ("configuration", "reverse", "installed_gateway_release_tool"),
    "runtime.describe": ("status", "reverse", None),
    "host.status": ("status", "reverse", None),
    "inspect_current_security_decision": (
        "authorization",
        "reverse",
        "verified_principal_effect_permission",
    ),
    "workspace.exec": ("submission", "forward", "owner.physical_job_spawned"),
    "execution.resolve": ("inspection", "reverse", "owner.original_operation_resolved"),
    "execution.inspect": ("inspection", "reverse", "owner.job_snapshot_observed"),
    "execution.get": ("receipt", "reverse", "owner.physical_job_spawned"),
    "runtime.release.get": ("receipt", "reverse", "runtime_release_admission_and_receipt"),
    "artifact.read": ("artifact", "reverse", "artifact.bytes_retrievable"),
    "work.get": ("resource", "forward", "host.specific_work_read_authorized"),
}


def status_arguments(action: str) -> dict[str, Any]:
    if action == "runtime.describe":
        return {"schemaVersion": 1}
    if action == "host.status":
        return {"detail": "summary"}
    raise ValueError("not an Owner status read")


class RuntimeStatusArguments(TypedDict, closed=True):
    schemaVersion: Annotated[StrictInt, Field(ge=1, le=1)]


class HostStatusArguments(TypedDict, closed=True):
    detail: Literal["summary"]


class StatusParams[Name, Arguments](StrictModel):
    name: Name
    arguments: Arguments


class OwnerStatusCall[Server, Name, Arguments](StrictModel):
    server: Server
    method: Literal["tools/call"]
    params: StatusParams[Name, Arguments]


RuntimeStatusServer = Literal["runtime.linux", "runtime.windows", "runtime.harness"]
RuntimeProbe = OwnerStatusCall[
    RuntimeStatusServer, Literal["runtime.describe"], RuntimeStatusArguments
]
HostProbe = OwnerStatusCall[
    Literal["host", "host.read"], Literal["host.status"], HostStatusArguments
]


class GatewayToolsList(StrictModel):
    server: Literal["gateway"] = "gateway"
    method: Literal["tools/list"] = "tools/list"
    params: dict[str, Any] = Field(default_factory=dict, max_length=0)


ReadInput = Literal["operationRef", "requestId", "capability", "artifactId"]
ReadEffect = Literal["read", "reconcile", "mayDispatch", "opaque"]


class ExecutionOperation(StrictModel):
    model_config = ConfigDict(frozen=True)
    version: Annotated[StrictInt, Field(ge=1, le=1)] = 1
    backend: Literal["gateway"] = "gateway"
    effects: tuple[ReadEffect, ...]
    verifiedHttpRequires: tuple[ReadInput, ...]


# The same immutable contracts feed both tools/list and capability.inquire.
EXECUTION_READS = {
    "execution.resolve": ExecutionOperation(
        effects=("read",), verifiedHttpRequires=("requestId", "capability")
    ),
    "execution.inspect": ExecutionOperation(effects=("read",), verifiedHttpRequires=_ORIGINAL),
    "execution.get": ExecutionOperation(
        effects=("read", "reconcile", "mayDispatch", "opaque"), verifiedHttpRequires=_ORIGINAL
    ),
    "artifact.read": ExecutionOperation(
        effects=("read",), verifiedHttpRequires=(*_ORIGINAL, "artifactId")
    ),
}


def _read_capabilities() -> dict[str, str]:
    """Project the fixed V1 wire schema from declared routes, never ID spelling."""
    routes = default_routes()
    endpoints = (*get_args(RuntimeStatusServer), "runtime.dynamic")
    result: dict[str, str] = {}
    for endpoint in endpoints:
        candidates = [
            r.capability
            for r in routes.values()
            if r.owner_id == endpoint and r.category in {"execution", "artifact"}
        ]
        if len(candidates) != 1:
            raise ValueError(f"V1 requires one read capability for {endpoint}")
        result[endpoint] = candidates[0]
    return result


_READ_CAPABILITIES = _read_capabilities()


def _check_fields(action: str) -> dict[str, Any]:
    purpose, direction, predicate = _CHECKS[action]
    effect = (
        "read_only"
        if purpose in {"configuration", "status", "inspection"}
        else "requires_authorized_context"
    )
    derived = {"purpose": purpose, "effect": effect, "direction": direction}
    if predicate is not None:
        derived["predicate"] = predicate
    return derived


def _check_schema(schema: dict[str, Any]) -> None:
    # Publish the same implications used by classify_proposal to SDK consumers.
    branches = []
    for action in _CHECKS:
        contract = EXECUTION_READS.get(action)
        fields = {
            "action": action,
            **_check_fields(action),
            "operation": contract.model_dump(mode="json") if contract else None,
        }
        props: dict[str, Any] = {k: {"const": v} for k, v in fields.items()}
        branch: dict[str, Any] = {"properties": props}
        if contract:
            branch["required"] = ["operation"]
            props["owner_id"] = {
                "enum": [
                    owner
                    for owner, cap in _READ_CAPABILITIES.items()
                    if cap.split(".")[0] == action.split(".")[0]
                ]
            }
        branches.append(branch)
    schema["oneOf"] = branches


_STATUS_BINDINGS = {
    **{owner: ((owner,), "runtime.describe") for owner in get_args(RuntimeStatusServer)},
    "host": (("host", "host.read"), "host.status"),
}


def _inquiry_schema(schema: dict[str, Any]) -> None:
    schema["allOf"] = [
        {
            "if": {
                "properties": {
                    "inquiry": {
                        "properties": {
                            "next_checks": {
                                "contains": {
                                    "required": ["operation"],
                                    "properties": {
                                        "owner_id": {"const": owner},
                                        "operation": {"type": "object"},
                                    },
                                }
                            }
                        }
                    }
                }
            },
            "then": {"properties": {"owner_id": {"const": owner}, "capability": {"const": cap}}},
        }
        for owner, cap in _READ_CAPABILITIES.items()
    ]

    # Every selection record must refer to an operation declared by this inquiry.
    # ReadSelection already requires a concrete proposal to agree with its match.
    for action in EXECUTION_READS:
        schema["allOf"].append(
            {
                "if": {
                    "required": ["readSelection"],
                    "properties": {
                        "readSelection": {
                            "type": "object",
                            "anyOf": [
                                {
                                    "required": ["matches"],
                                    "properties": {"matches": {"contains": {"const": action}}},
                                },
                                {
                                    "required": ["blocked"],
                                    "properties": {
                                        "blocked": {
                                            "contains": {
                                                "properties": {"action": {"const": action}}
                                            }
                                        }
                                    },
                                },
                            ],
                        }
                    },
                },
                "then": {
                    "properties": {
                        "inquiry": {
                            "properties": {
                                "next_checks": {
                                    "contains": {
                                        "required": ["action", "operation"],
                                        "properties": {
                                            "action": {"const": action},
                                            "operation": {"type": "object"},
                                        },
                                    }
                                }
                            }
                        }
                    }
                },
            }
        )
    for owner in get_args(RuntimeStatusServer):
        cap = _READ_CAPABILITIES[owner]
        schema["allOf"].append(
            {
                "if": {"properties": {"owner_id": {"const": owner}}},
                "then": {
                    "properties": {
                        "readSelection": {
                            "properties": {
                                "proposal": {
                                    "properties": {
                                        "arguments": {"properties": {"capability": {"const": cap}}}
                                    }
                                }
                            }
                        }
                    }
                },
            }
        )

    # Apply one Owner constraint to both observations, never to a multi-Owner view.
    other = {"properties": {"scope": {"not": {"const": "owner_status"}}}}
    cases = [
        {
            "properties": {
                "inquiry": other,
                "verification": {"properties": {"initial_inquiry": other}},
            }
        }
    ]
    for owner, (servers, tool) in _STATUS_BINDINGS.items():
        identity = {"const": owner}
        method = {"const": tool}
        rows = {"items": {"properties": {"owner_id": identity}}}
        sample = {"owner_id": identity, "server": {"enum": list(servers)}, "tool_name": method}
        view = {
            "required": ["observations"],
            "properties": {
                "scope": {"const": "owner_status"},
                "observations": {"minItems": 1, "items": {"properties": sample}},
                "facts": rows,
                "next_checks": rows,
            },
        }
        receipt = {"properties": {"owner_id": identity, "action": method}}
        cases.append(
            {
                "properties": {
                    "owner_id": identity,
                    "inquiry": view,
                    "verification": {
                        "properties": {
                            "initial_inquiry": view,
                            "receipts": {"items": receipt},
                            "fact_changes": rows,
                        }
                    },
                }
            }
        )
    schema["oneOf"] = cases


class ReadinessCheck(StrictModel):
    model_config = ConfigDict(json_schema_extra=_check_schema)
    direction: Literal["forward", "reverse"]
    owner_id: str
    action: str
    predicate: str = Field(min_length=1)
    expected_evidence: str = ""
    purpose: ReadinessPurpose
    effect: Literal["read_only", "requires_authorized_context"]
    execution_state: Literal["proposed_not_executed"] = "proposed_not_executed"
    request: dict[str, StrictInt | StrictStr] | None = None
    probe: RuntimeProbe | HostProbe | GatewayToolsList | None
    operation: ExecutionOperation | None = None

    @model_validator(mode="before")
    @classmethod
    def classify_proposal(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        action = data.get("action")
        if not isinstance(action, str) or action not in _CHECKS:
            raise ValueError("unclassified readiness action")
        derived = _check_fields(action)
        if any(data.get(k, v) != v for k, v in derived.items()):
            raise ValueError("readiness proposal conflicts with action")
        if derived["purpose"] != "status":
            derived["probe"] = (
                GatewayToolsList() if action == "inspect_installed_tools_list" else None
            )
        return {**derived, **data}

    @model_validator(mode="after")
    def validate_binding(self) -> ReadinessCheck:
        if self.operation != EXECUTION_READS.get(self.action):
            raise ValueError("operation contract does not match the proposed check")
        if self.purpose == "status":
            if not (
                isinstance(self.probe, OwnerStatusCall)
                and ("host" if self.probe.server == "host.read" else self.probe.server)
                == self.owner_id
                and self.probe.params.name == self.action
                and self.probe.params.arguments == self.request == status_arguments(self.action)
            ):
                raise ValueError("unbound status request")
        elif self.request is not None or self.probe != (
            GatewayToolsList() if self.action == "inspect_installed_tools_list" else None
        ):
            raise ValueError("unexpected readiness request")
        return self


class ReadinessOwnerStatusWitness(StrictModel):
    """Digest of actual Owner status JSON; not Owner-signed truth."""

    owner_id: str
    server: Literal["host", "host.read"] | RuntimeStatusServer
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

    @model_validator(mode="after")
    def validate_proposals(self) -> ReadinessInquiry:
        gaps = {(f.owner_id, f.predicate, f.source) for f in self.facts if f.state != "supported"}
        subjects = {(owner, predicate) for owner, predicate, _ in gaps}
        observed = {
            (w.owner_id, w.tool_name, w.server)
            for w in self.observations
            if w.disposition != "skipped_unconfigured"
        }
        for check in self.next_checks:
            key = check.owner_id, check.predicate
            if key not in subjects:
                raise ValueError("check lacks an open fact for its Owner")
            if isinstance(check.probe, OwnerStatusCall) and (
                (*key, check.action) not in gaps
                or (check.owner_id, check.action, check.probe.server) not in observed
            ):
                raise ValueError("status recheck lacks a matching Owner observation")
        return self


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


class _ReadConstraints(StrictModel):
    expectedRouteDigest: Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None
    predicate: Annotated[StrictStr, Field(min_length=1, max_length=160)] | None = None
    visibleActions: Annotated[
        tuple[Annotated[StrictStr, Field(min_length=1, max_length=160)], ...], Field(max_length=512)
    ]
    effectBudget: Annotated[tuple[ReadEffect, ...], Field(max_length=4)]


class ReadQuery(_ReadConstraints):
    availableInputKeys: Annotated[tuple[ReadInput, ...], Field(max_length=4)]


ReadArgument = Literal[ReadInput, "waitMs", "eventLimit", "offset", "maxBytes"]


class ReadArgumentQuery(_ReadConstraints):
    # Only public call inputs. The selector returns names of fields, never their values.
    arguments: dict[ReadArgument, StrictStr | StrictInt | StrictBool | None]


ReadAction = Annotated[StrictStr, Field(json_schema_extra={"enum": sorted(EXECUTION_READS)})]


BindingIssue = Literal["absent", "ambiguous", "incomplete", "empty"]


def _artifact_id(value: str) -> str:
    if not valid_artifact_id(value):
        raise ValueError("invalid artifact identifier")
    return value


ArtifactId = Annotated[
    StrictStr,
    Field(
        max_length=256,
        pattern=r"\S",
        json_schema_extra={"not": {"pattern": CONTROL_CHARACTER.pattern}},
    ),
    AfterValidator(_artifact_id),
]


class InspectionArguments(StrictModel):
    operationRef: str = Field(pattern=EXECUTION_REF.pattern)
    requestId: str = Field(pattern=r"\S")
    capability: str
    model_config = ConfigDict(
        json_schema_extra={
            "oneOf": [
                {
                    "properties": {
                        "capability": {"const": _READ_CAPABILITIES[owner]},
                        "operationRef": {
                            "pattern": "^" + re.escape(format_execution_ref(owner, ""))
                        },
                    }
                }
                for owner in get_args(RuntimeStatusServer)
            ]
        }
    )

    @model_validator(mode="after")
    def same_runtime(self):
        if _READ_CAPABILITIES[parse_execution_ref(self.operationRef)[0]] != self.capability:
            raise ValueError("proposal crosses execution routes")
        return self


class ArtifactArguments(InspectionArguments):
    artifactId: ArtifactId


class InspectionProposal(StrictModel):
    name: Literal["execution.inspect"]
    arguments: InspectionArguments


class ArtifactProposal(StrictModel):
    name: Literal["artifact.read"]
    arguments: ArtifactArguments


class BlockedRead(StrictModel):
    bindingIssue: BindingIssue | None = Field(default=None, exclude_if=lambda v: v is None)
    action: ReadAction
    visibility: Literal["present", "absent"]
    missingInputs: tuple[ReadInput, ...]
    excessEffects: tuple[ReadEffect, ...]
    invalidInputs: tuple[ReadArgument, ...] = Field(
        default=(), exclude_if=lambda fields: not fields
    )


# Bounds are (minimum matches, maximum matches, minimum blocked, maximum blocked).
_N = len(EXECUTION_READS)
_PARTITIONS = {
    "route_changed": (0, 0, 0, 0),
    "no_match": (0, 0, 0, 0),
    "blocked": (0, 0, 1, _N),
    "unique": (1, 1, 0, _N - 1),
    "ambiguous": (2, _N, 0, _N - 2),
}


def _selection_schema(schema: dict[str, Any]) -> None:
    schema["oneOf"] = [
        {
            "properties": {
                "standing": {"const": state},
                "matches": {"minItems": lo, "maxItems": hi, "uniqueItems": True},
                "blocked": {"minItems": bmin, "maxItems": bmax, "uniqueItems": True},
            }
        }
        for state, (lo, hi, bmin, bmax) in _PARTITIONS.items()
    ]
    schema["allOf"] = [
        {
            "properties": {
                "blocked": {
                    "contains": {"properties": {"action": {"const": action}}},
                    "minContains": 0,
                    "maxContains": 1,
                }
            },
            "if": {"properties": {"matches": {"contains": {"const": action}}}},
            "then": {
                "properties": {
                    "blocked": {"not": {"contains": {"properties": {"action": {"const": action}}}}}
                }
            },
        }
        for action in EXECUTION_READS
    ]
    schema["allOf"].append(
        {
            "if": {
                "required": ["scope"],
                "properties": {
                    "standing": {"const": "unique"},
                    "scope": {"const": "receipt_arguments_only"},
                },
            },
            "then": {"required": ["proposal"], "properties": {"proposal": {"type": "object"}}},
        }
    )
    schema["allOf"].append(
        {
            "if": {"required": ["proposal"], "properties": {"proposal": {"type": "object"}}},
            "then": {
                "properties": {
                    "standing": {"const": "unique"},
                    "scope": {"const": "receipt_arguments_only"},
                },
                "required": ["scope"],
            },
        }
    )
    for action in ("execution.inspect", "artifact.read"):
        schema["allOf"].append(
            {
                "if": {
                    "required": ["proposal"],
                    "properties": {
                        "proposal": {"type": "object", "properties": {"name": {"const": action}}}
                    },
                },
                "then": {"properties": {"matches": {"const": [action]}}},
            }
        )


class ReadSelection(StrictModel):
    model_config = ConfigDict(json_schema_extra=_selection_schema)
    scope: Literal[
        "verified_http_shape_only", "verified_http_arguments_only", "receipt_arguments_only"
    ] = "verified_http_shape_only"
    standing: Literal["route_changed", "no_match", "blocked", "unique", "ambiguous"]
    matches: list[ReadAction]
    blocked: list[BlockedRead]
    proposal: InspectionProposal | ArtifactProposal | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def validate_partition(self) -> ReadSelection:
        lo, hi, bmin, bmax = _PARTITIONS[self.standing]
        if (self.proposal is not None) != (
            self.scope == "receipt_arguments_only" and self.standing == "unique"
        ) or (self.proposal is not None and self.matches != [self.proposal.name]):
            raise ValueError("proposal must match a unique value-checked read")
        names = [*self.matches, *(r.action for r in self.blocked)]
        if not (
            lo <= len(self.matches) <= hi
            and bmin <= len(self.blocked) <= bmax
            and len(set(names)) == len(names)
            and set(names) <= EXECUTION_READS.keys()
        ):
            raise ValueError("inconsistent read selection")
        return self

    @classmethod
    def select(
        cls,
        projection: CapabilityInquiryProjection,
        query: ReadQuery | ReadArgumentQuery | ReadReceiptQuery,
        validate: Callable[[str, dict], tuple[str, ...]] | None = None,
    ) -> ReadSelection:
        scope = "verified_http_shape_only"
        args = None
        issues = set()
        issue = None
        if isinstance(query, (ReadArgumentQuery, ReadReceiptQuery)):
            if validate is None:
                raise ValueError("argument validation is unavailable")
            scope = "verified_http_arguments_only"
            if isinstance(query, ReadReceiptQuery):
                scope = "receipt_arguments_only"
                args, issues, issue = query.bind()
            else:
                args = query.arguments
            known = args.keys()
        else:
            known = query.availableInputKeys
        if (
            query.expectedRouteDigest is not None
            and query.expectedRouteDigest != projection.route_digest
        ):
            return cls(scope=scope, standing="route_changed", matches=[], blocked=[])
        matches: list[str] = []
        blocked: list[BlockedRead] = []
        visible = set(query.visibleActions)
        for check in projection.inquiry.next_checks:
            op = check.operation
            if op is None or (query.predicate is not None and query.predicate != check.predicate):
                continue
            missing = tuple(k for k in op.verifiedHttpRequires if k not in known)
            excess = tuple(e for e in op.effects if e not in query.effectBudget)
            invalid = ()
            if args is not None:
                invalid = tuple(sorted(issues.union(validate(check.action, args))))
            if check.action in visible and not missing and not excess and not invalid and not issue:
                matches.append(check.action)
            else:
                blocked.append(
                    BlockedRead(
                        action=check.action,
                        visibility="present" if check.action in visible else "absent",
                        missingInputs=missing,
                        invalidInputs=invalid,
                        bindingIssue=issue,
                        excessEffects=excess,
                    )
                )
        if not matches:
            return cls(
                scope=scope,
                standing="blocked" if blocked else "no_match",
                matches=[],
                blocked=blocked,
            )
        proposal = None
        if isinstance(query, ReadReceiptQuery) and len(matches) == 1:
            name = matches[0]
            proposal = {"name": name, "arguments": args}
        return cls(
            proposal=proposal,
            scope=scope,
            standing="unique" if len(matches) == 1 else "ambiguous",
            matches=matches,
            blocked=blocked,
        )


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
    readSelection: ReadSelection | None = None
    model_config = ConfigDict(json_schema_extra=_inquiry_schema)

    @model_validator(mode="after")
    def validate_operation_scope(self) -> CapabilityInquiryProjection:
        if self.readSelection is not None:
            selection = self.readSelection
            declared = {c.action for c in self.inquiry.next_checks if c.operation is not None}
            selected = set(selection.matches) | {row.action for row in selection.blocked}
            if not selected <= declared:
                raise ValueError("read selection conflicts with inquiry operations")
            if (
                (call := selection.proposal) is not None
                and call.name == "execution.inspect"
                and call.arguments.capability != self.capability
            ):
                raise ValueError("proposed call conflicts with inquiry route")
        views = [self.inquiry]
        if self.verification:
            views.append(self.verification.initial_inquiry)
        if any(v.scope == "owner_status" for v in views):
            binding = _STATUS_BINDINGS.get(self.owner_id)
            if binding is None or any(
                v.scope != "owner_status" or not v.observations for v in views
            ):
                raise ValueError("missing single Owner status witness")
            servers, tool = binding
            if any(
                row.owner_id != self.owner_id for v in views for row in (*v.facts, *v.next_checks)
            ) or (
                self.verification
                and any(row.owner_id != self.owner_id for row in self.verification.fact_changes)
            ):
                raise ValueError("readiness fact or proposal conflicts with inquiry Owner")
            if any(
                w.owner_id != self.owner_id or w.server not in servers or w.tool_name != tool
                for v in views
                for w in v.observations
            ) or (
                self.verification
                and any(
                    r.owner_id != self.owner_id or r.action != tool
                    for r in self.verification.receipts
                )
            ):
                raise ValueError("status observation conflicts with inquiry Owner")
        for check in self.inquiry.next_checks:
            if check.operation is not None and (
                check.owner_id != self.owner_id
                or _READ_CAPABILITIES.get(self.owner_id) != self.capability
                or check.action.split(".")[0] != self.capability.split(".")[0]
            ):
                raise ValueError("operation conflicts with inquiry route")
        return self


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
    model_config = ConfigDict(strict=True)
    request_id: StrictStr | None = Field(default=None, exclude_if=lambda v: v is None)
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
    model_config = ConfigDict(strict=True)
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


class InspectedAttempt(StrictModel):
    model_config = ConfigDict(strict=True)
    attempt_id: str = Field(pattern=r"\S")
    state: str = Field(pattern=r"\S")
    reservation_state: str = Field(pattern=r"\S")
    result_available: bool
    exit_code: int | None = None


class ExecutionInspection(StrictModel):
    """Runtime job.get snapshot. Summary counts do not identify Artifact members."""

    model_config = ConfigDict(strict=True)
    schema_version: Literal[1] = 1
    kind: Literal["ordivon.gateway-execution-inspection"] = "ordivon.gateway-execution-inspection"
    operation_ref: str
    owner_id: str
    native_id: str
    workspace_id: str
    generated_at_ms: int = Field(ge=0)
    desired_state: str = Field(pattern=r"\S")
    resolution: str | None = Field(default=None, pattern=r"\S")
    mechanically_converged: bool
    semantic_completion_evaluated: Literal[False]
    attempts: list[InspectedAttempt]
    attempts_truncated: bool
    artifact_count: int = Field(ge=0)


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


class ReadReceiptQuery(_ReadConstraints):
    predicate: Literal["owner.job_snapshot_observed", "artifact.bytes_retrievable"]
    receipt: ExecutionResolution | ExecutionObservation | ExecutionReceipt = Field(
        discriminator="kind", json_schema_extra={"required": ["kind", "schema_version"]}
    )
    artifactId: StrictStr | None = None

    @model_validator(mode="before")
    @classmethod
    def check_source(cls, data):
        if isinstance(data, dict):
            receipt = data.get("receipt")
            if isinstance(receipt, dict) and type(receipt.get("schema_version")) is not int:
                raise ValueError("explicit integer receipt version required")
        return data

    def bind(self) -> tuple[dict[str, str], set[str], BindingIssue | None]:
        source = self.receipt
        args = {"capability": source.capability}
        invalid = set()
        if source.request_id is not None:
            args["requestId"] = source.request_id
        if isinstance(source, ExecutionResolution) and source.resolution != "found":
            return args, invalid, source.resolution
        if (
            source.operation_ref is None
            or not source.native_id
            or source.operation_ref != format_execution_ref(source.owner_id, source.native_id)
        ):
            invalid.add("operationRef")
        if source.operation_ref is not None:
            args["operationRef"] = source.operation_ref
        if self.predicate != "artifact.bytes_retrievable":
            if self.artifactId is not None:
                invalid.add("artifactId")
            return args, invalid, None
        if not isinstance(source, ExecutionObservation):
            return args, invalid, "incomplete"
        ids = source.artifact_ids
        if (
            source.artifact_projection_complete is not True
            or source.artifact_count != len(ids)
            or len(set(ids)) != len(ids)
            or source.artifacts_available is not bool(ids)
        ):
            return args, invalid, "incomplete"
        if not ids:
            return args, invalid, "empty"
        if len(ids) > 1 and not all(valid_artifact_id(x) for x in ids):
            return args, {"artifactId", *invalid}, "incomplete"
        if self.artifactId is not None:
            if self.artifactId not in ids:
                invalid.add("artifactId")
            args["artifactId"] = self.artifactId
        elif len(ids) == 1:
            args["artifactId"] = ids[0]
        else:
            return args, invalid, "ambiguous"
        return args, invalid, None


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
