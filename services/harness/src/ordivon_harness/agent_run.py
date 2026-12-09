from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Protocol, TypeAlias

from anc_canonical import JsonValue, validate_json_value

from .completion import structured_completion_contract_digest
from .core_contracts import HarnessRunContract
from .execution_binding import HarnessExecutionBinding
from .ordivon.model import AgentTurnAdapter
from .ordivon.agent_bridge import (
    NO_TOOL_AGENT_GRANT_DIGEST,
    NO_TOOL_AGENT_SURFACE_DIGEST,
    HarnessAgentBridge,
)
from .ordivon.run_store_port import HarnessRunContinuityStore
from .ordivon.run_continuity import EventSourcedRunContinuity
from .ordivon.runtime_bridge import (
    INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST,
    INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST,
    HarnessRuntimeBridge,
)
from .runtime_port import HarnessRuntimeClient, HarnessWorkspaceAdmissionUnavailable
from .workspace_claim import NativeWorkspaceClaimClient, WorkspaceRunClaim
from .postgres_store import PostgresHarnessStore
from .standalone import (
    HarnessAgentExecution,
    HarnessCognitionProfile,
    HarnessCognitionSeed,
    HarnessCognitionSeedSource,
    StandaloneHarnessRunner,
)
from .store import HarnessRunStatus, HarnessStore
from .ordivon.loop import CancellationToken, RunBudget
from .ordivon.tool_bridge import ToolBridge


HarnessAgentAdapterFactory: TypeAlias = Callable[[HarnessRunContract], AgentTurnAdapter]


class HarnessToolBridgeFactory(Protocol):
    catalog_digest: str
    grant_digest: str

    def build(
        self,
        contract: HarnessRunContract,
        continuity: HarnessRunContinuityStore,
        *,
        provider_source=None,
    ) -> ToolBridge: ...


class HarnessAgentRunCompositionError(ValueError):
    """The exact Run Contract cannot be composed by this supported surface."""


@dataclass(slots=True)
class HarnessAgentRun:
    """One caller-bound Agent Run over current independent Harness authority.

    This supported surface hides mechanical Store/Continuity/Bridge/Runner wiring.
    It does not author Contracts, choose Providers, infer Runtime bindings, discover
    cognition, rank sources, or admit caller/domain completion truth.
    """

    contract: HarnessRunContract
    adapter: AgentTurnAdapter
    clock_ms: Callable[[], int]
    monotonic_ms: Callable[[], int]
    store_factory: Callable[[], HarnessStore]
    cognition_profile: HarnessCognitionProfile | None = None
    execution_binding: HarnessExecutionBinding | None = None
    runtime: HarnessRuntimeClient | None = None
    tool_bridge: ToolBridge | None = None
    tool_bridge_factory: HarnessToolBridgeFactory | None = None
    workspace_claim: WorkspaceRunClaim | None = None

    @classmethod
    def create(
        cls,
        dsn: str,
        schema: str,
        contract: HarnessRunContract,
        adapter_factory: HarnessAgentAdapterFactory,
        *,
        cognition_profile: HarnessCognitionProfile | None = None,
        execution_binding: HarnessExecutionBinding | None = None,
        runtime: HarnessRuntimeClient | None = None,
        tool_bridge: ToolBridge | None = None,
        tool_bridge_factory: HarnessToolBridgeFactory | None = None,
        workspace_claim_client: NativeWorkspaceClaimClient | None = None,
        workspace_claim_workspace_id: str | None = None,
        clock_ms: Callable[[], int] | None = None,
        monotonic_ms: Callable[[], int] | None = None,
    ) -> HarnessAgentRun:
        """Create a caller-bound Run in existing PostgreSQL authority only.

        No SQLite state root, implicit schema creation, or dual writes.
        """
        cls._validate_structure(
            contract, cognition_profile=cognition_profile,
            execution_binding=execution_binding, runtime=runtime,
            tool_bridge=tool_bridge, tool_bridge_factory=tool_bridge_factory,
        )
        adapter = cls._resolve_adapter(contract, adapter_factory)
        def factory() -> PostgresHarnessStore:
            return PostgresHarnessStore(dsn, schema=schema)

        # Source authority may predate this process. Reject a conflicting
        # original Run BEFORE any native reservation with caller-selected
        # workspace input.
        with factory() as store:
            try:
                projection = store.load_run(contract.harness_run_id)
            except KeyError:
                projection = None
            else:
                if (
                    projection.contract_digest != contract.digest
                    or projection.caller_id != contract.caller_id
                    or projection.caller_run_ref != contract.caller_run_ref
                ):
                    raise HarnessAgentRunCompositionError(
                        "existing Harness PG Run differs from supplied Contract"
                    )

        claim = cls._select_workspace_claim(
            contract,
            execution_binding=execution_binding,
            tool_bridge=tool_bridge,
            tool_bridge_factory=tool_bridge_factory,
            workspace_claim_workspace_id=workspace_claim_workspace_id,
            workspace_claim_client=workspace_claim_client,
        )

        if projection is None:
            # Physical pin FIRST, PG Run birth SECOND. A native outage cannot
            # leave a newly created PG Run that has never been protected by a
            # Workspace Claim. A lost native reserve reply is recovered with
            # its original idempotency key before any PG Run is committed.
            if claim is not None:
                claim.reserve_or_recover()
            with factory() as store:
                store.create_run(contract)
            if claim is not None:
                claim.require_held()
        elif claim is not None and not projection.status.terminal:
            # An existing Run has no trustworthy historical Workspace
            # origin in a mutable caller ExecutionBinding. It may only
            # re-enter with a previously issued, exact native HELD Claim.
            claim.require_held()
        return cls._bind(
            contract, adapter, cognition_profile=cognition_profile,
            execution_binding=execution_binding, runtime=runtime,
            tool_bridge=tool_bridge, tool_bridge_factory=tool_bridge_factory,
            workspace_claim=claim,
            clock_ms=clock_ms, monotonic_ms=monotonic_ms,
            store_factory=factory,
        )

    @classmethod
    def open(
        cls,
        dsn: str,
        schema: str,
        harness_run_id: str,
        adapter_factory: HarnessAgentAdapterFactory,
        *,
        cognition_profile: HarnessCognitionProfile | None = None,
        execution_binding: HarnessExecutionBinding | None = None,
        runtime: HarnessRuntimeClient | None = None,
        tool_bridge: ToolBridge | None = None,
        tool_bridge_factory: HarnessToolBridgeFactory | None = None,
        workspace_claim_client: NativeWorkspaceClaimClient | None = None,
        workspace_claim_workspace_id: str | None = None,
        clock_ms: Callable[[], int] | None = None,
        monotonic_ms: Callable[[], int] | None = None,
    ) -> HarnessAgentRun:
        """Reopen an existing PostgreSQL Run only under its original native Claim.

        Legacy unclaimed Workspace-bearing Runs need independently verified
        native adoption before reentry; this public method cannot infer their
        physical Workspace provenance from a caller's supplied reference.
        """
        def factory() -> PostgresHarnessStore:
            return PostgresHarnessStore(dsn, schema=schema)
        with factory() as store:
            contract = EventSourcedRunContinuity.open(
                store, harness_run_id, clock_ms=clock_ms
            ).contract
            projection_status_terminal = store.load_run(harness_run_id).status.terminal
        cls._validate_structure(
            contract, cognition_profile=cognition_profile,
            execution_binding=execution_binding, runtime=runtime,
            tool_bridge=tool_bridge, tool_bridge_factory=tool_bridge_factory,
        )
        adapter = cls._resolve_adapter(contract, adapter_factory)
        claim = cls._select_workspace_claim(
            contract,
            execution_binding=execution_binding,
            tool_bridge=tool_bridge,
            tool_bridge_factory=tool_bridge_factory,
            workspace_claim_workspace_id=workspace_claim_workspace_id,
            workspace_claim_client=workspace_claim_client,
        )
        if claim is not None and not projection_status_terminal:
            # The immutable PG Run predates this process. Only a native
            # HELD Claim for its original Run+Workspace may authorize reentry;
            # never create a new pin from the caller's mutable binding.
            claim.require_held()
        return cls._bind(
            contract, adapter, cognition_profile=cognition_profile,
            execution_binding=execution_binding, runtime=runtime,
            tool_bridge=tool_bridge, tool_bridge_factory=tool_bridge_factory,
            workspace_claim=claim,
            clock_ms=clock_ms, monotonic_ms=monotonic_ms,
            store_factory=factory,
        )

    @classmethod
    def _bind(
        cls,
        contract: HarnessRunContract,
        adapter: AgentTurnAdapter,
        *,
        cognition_profile: HarnessCognitionProfile | None,
        execution_binding: HarnessExecutionBinding | None,
        runtime: HarnessRuntimeClient | None,
        tool_bridge: ToolBridge | None,
        tool_bridge_factory: HarnessToolBridgeFactory | None,
        workspace_claim: WorkspaceRunClaim | None,
        clock_ms: Callable[[], int] | None,
        monotonic_ms: Callable[[], int] | None,
        store_factory: Callable[[], HarnessStore],
    ) -> HarnessAgentRun:
        wall_clock = clock_ms or (lambda: time.time_ns() // 1_000_000)
        mono_clock = monotonic_ms or (lambda: time.monotonic_ns() // 1_000_000)
        value = cls(
            contract=contract,
            adapter=adapter,
            clock_ms=wall_clock,
            monotonic_ms=mono_clock,
            cognition_profile=cognition_profile,
            execution_binding=execution_binding,
            runtime=runtime,
            tool_bridge=tool_bridge,
            tool_bridge_factory=tool_bridge_factory,
            workspace_claim=workspace_claim,
            store_factory=store_factory,
        )
        return value

    def release_workspace_after_delivery(
        self,
        *,
        recipient_ack: dict[str, JsonValue],
        verify_delivered_and_drained: Callable[[dict[str, JsonValue], dict[str, JsonValue]], bool],
    ) -> dict[str, JsonValue] | None:
        """Fail closed: caller ACK/callback is not an independent release authority.

        Kept for compatibility only. An ordinary Run cannot decide the fate
        of its unique Workspace bytes, even when it is COMPLETED. The real
        trusted Finalizer must verify a natural Domain receiver and native
        OS no-future-spawn under a separate authority, then release the
        original Claim itself. Neither authority is currently provided here.
        """
        if self.workspace_claim is None:
            return None
        raise HarnessWorkspaceAdmissionUnavailable(
            "original Workspace Claim remains HELD: caller-supplied recipient "
            "ACK/verifier cannot qualify independent Domain and native OS drain"
        )

    @staticmethod
    def _select_workspace_claim(
        contract: HarnessRunContract,
        *,
        execution_binding: HarnessExecutionBinding | None,
        tool_bridge: ToolBridge | None,
        tool_bridge_factory: HarnessToolBridgeFactory | None,
        workspace_claim_workspace_id: str | None,
        workspace_claim_client: NativeWorkspaceClaimClient | None,
    ) -> WorkspaceRunClaim | None:
        """Select the exact Workspace from the supported Run's frozen Tool source.

        Native Claims require an authenticated Runtime MCP client distinct from
        Gateway's execution-only client. Pure model and workspace-free custom
        tools remain unchanged; custom Workspace tools declare their ID.
        """
        candidates: list[str] = []
        if execution_binding is not None:
            candidates.append(execution_binding.workspace_ref)
        for source, field in ((tool_bridge_factory, "execution_grant"),
                              (tool_bridge, "gateway_grant")):
            grant = getattr(source, field, None)
            workspace_id = getattr(grant, "workspace_id", None)
            if workspace_id is not None:
                candidates.append(workspace_id)
        if workspace_claim_workspace_id is not None:
            candidates.append(workspace_claim_workspace_id)
        if not candidates:
            return None
        if any(not isinstance(item, str) or not item for item in candidates):
            raise HarnessAgentRunCompositionError("Run Workspace identity is invalid")
        if len(set(candidates)) != 1:
            raise HarnessAgentRunCompositionError("Run Workspace references conflict")
        if workspace_claim_client is None:
            raise HarnessWorkspaceAdmissionUnavailable(
                "Workspace-bearing Run requires authenticated native Runtime Claim client"
            )
        return WorkspaceRunClaim(contract, candidates[0], workspace_claim_client)

    @property
    def harness_run_id(self) -> str:
        return self.contract.harness_run_id

    def status(self) -> dict[str, JsonValue]:
        with self._open_store() as store:
            return store.load_run(self.harness_run_id).to_dict()

    def inspect_unsettled_tool_sources(self) -> dict[str, JsonValue]:
        """Read every unsettled original Tool identity from authoritative PG.

        This consumer only exposes C's exact read-only source projection. It
        cannot reconcile, redispatch, sign Runtime HELD, or permit Workspace
        release; the natural physical Owner must check the original Job.
        """
        with self._open_store() as store:
            return self._continuity(store).inspect_unsettled_tool_sources()

    def inspect_issued_tool_sources(self) -> dict[str, JsonValue]:
        """Read ALL original Run issued Tool identities through the PG Run API.

        Source-only evidence: each frozen clientRequestId still requires an
        independently qualified Runtime Job/Attempt/OS drain and no-redispatch
        fence before any NoFutureSpawn ACK or Workspace Claim release.
        """
        with self._open_store() as store:
            return self._continuity(store).inspect_issued_tool_sources()

    def inspect_finalization_source(self) -> dict[str, JsonValue]:
        """Read PG-only finalization blockers, not an external delivery ACK.

        The revision in this projection is a read coordinate, not a stable
        certificate: original PG CAS and Native Runtime issuer remain owners
        of all subsequent physical release decisions. An active Run's empty
        unsettled Provider/Tool lists are not a computed no-pending proof;
        sourceStanding=blocked must never be upgraded to source-settled.
        """
        from .store_errors import HarnessRevisionConflict

        with self._open_store() as store:
            continuity = self._continuity(store)
            assessment = continuity.inspect_finalization_source()
            issued = continuity.inspect_issued_tool_sources()
            if any(assessment[key] != issued[key] for key in (
                "harnessRunId", "contractDigest", "toolGrantDigest", "runRevision"
            )):
                raise HarnessRevisionConflict("Run changed during finalization source handoff")
            return {**assessment, "issuedToolSources": issued}

    def explain(self) -> dict[str, JsonValue]:
        """Project the validated in-process Harness composition."""

        if self.cognition_profile is None:
            cognition: dict[str, JsonValue] = {
                "supplied": False,
                "mechanisms": [],
                "proofRole": "process-local",
            }
        else:
            mechanisms: list[str] = []
            if self.cognition_profile.working_set_transitions:
                mechanisms.append("working-set-transition")
            if self.cognition_profile.caller_ingress_promotions:
                mechanisms.append("caller-ingress-promotion")
            if self.cognition_profile.working_set_history:
                mechanisms.append("working-set-history")
            cognition = {
                "supplied": True,
                "mechanisms": mechanisms,
                "profile": {
                    "workingSetTransitions": self.cognition_profile.working_set_transitions,
                    "callerIngressPromotions": self.cognition_profile.caller_ingress_promotions,
                    "workingSetHistory": self.cognition_profile.working_set_history,
                },
                "proofRole": "process-local",
            }

        if self.execution_binding is None:
            binding: dict[str, JsonValue] = {
                "supplied": False,
                "proofRole": "process-local",
            }
        else:
            binding = {
                "supplied": True,
                "proofRole": "process-local-and-contract-checked",
                "bindingDigest": self.execution_binding.digest,
                "runtimeReferenceCount": len(self.execution_binding.runtime_references),
            }

        value: dict[str, JsonValue] = {
            "schemaVersion": 1,
            "kind": "ordivon.harness-process-composition-projection",
            "truthRole": "derived-read-only-composition-projection",
            "run": {
                "harnessRunId": self.contract.harness_run_id,
                "contractDigest": self.contract.digest,
                "providerId": self.contract.provider_id,
                "adapterId": self.contract.adapter_id,
                "requestedModelId": self.contract.requested_model_id,
                "toolCatalogDigest": self.contract.tool_catalog_digest,
                "toolGrantDigest": self.contract.tool_grant_digest,
                "privacy": self.contract.privacy.to_dict(),
                "budget": dict(self.contract.budget),
            },
            "processLocal": {
                "adapter": {
                    "supplied": True,
                    "proofRole": "process-local-and-contract-checked",
                    "adapterId": getattr(self.adapter, "adapter_id", "unknown"),
                    "modelId": getattr(self.adapter, "model_id", "unknown"),
                    "liveness": "not-probed",
                },
                "cognition": cognition,
                "executionBinding": binding,
                "runtimeClient": {
                    "supplied": self.runtime is not None,
                    "proofRole": "process-local",
                    "liveness": "not-probed",
                },
                "customToolBridge": {
                    "supplied": self.tool_bridge is not None
                    or self.tool_bridge_factory is not None,
                    "proofRole": "process-local-and-contract-checked",
                    "catalogDigest": (
                        self.tool_bridge.catalog_digest
                        if self.tool_bridge is not None
                        else (
                            None
                            if self.tool_bridge_factory is None
                            else self.tool_bridge_factory.catalog_digest
                        )
                    ),
                    "grantDigest": (
                        None
                        if self.tool_bridge is None and self.tool_bridge_factory is None
                        else (
                            getattr(self.tool_bridge, "grant_digest", None)
                            if self.tool_bridge is not None
                            else self.tool_bridge_factory.grant_digest
                        )
                    ),
                },
            },
            "proofBoundary": (
                "process-local objects are reported as supplied/validated only; this projection "
                "does not grant authority or prove Provider/Runtime liveness"
            ),
            "durableRun": self.status(),
        }
        validate_json_value(value)
        return value

    def run(
        self,
        initial_messages: tuple[dict[str, JsonValue], ...],
        *,
        cancellation: CancellationToken | None = None,
        cognition_seed: HarnessCognitionSeed | None = None,
    ) -> HarnessAgentExecution:
        if self.workspace_claim is not None:
            self.workspace_claim.require_held()
        with self._open_store() as store:
            projection = store.load_run(self.harness_run_id)
            if projection.status is HarnessRunStatus.PAUSED:
                raise RuntimeError("paused Harness Agent Run requires resume")
            return self._runner(store, provider_source=None).run(
                initial_messages,
                cancellation=cancellation,
                cognition_seed=cognition_seed,
            )

    def resume(
        self,
        *,
        additional_messages: tuple[dict[str, JsonValue], ...] = (),
        cancellation: CancellationToken | None = None,
    ) -> HarnessAgentExecution:
        if self.workspace_claim is not None:
            self.workspace_claim.require_held()
        with self._open_store() as store:
            continuity = self._continuity(store)
            retained = continuity.load_current_snapshot()
            provider_source = continuity.snapshot_provider_source(retained)
            return self._runner(
                store, continuity=continuity, provider_source=provider_source
            ).resume(
                additional_messages=additional_messages,
                cancellation=cancellation,
            )

    def inspect_terminal(self):
        with self._open_store() as store:
            return self._runner(store, provider_source=None).inspect_terminal()

    def doctor(self) -> dict[str, JsonValue]:
        with self._open_store() as store:
            projection = store.load_run(self.harness_run_id)
            provider_source = None
            if projection.status is HarnessRunStatus.PAUSED:
                continuity = self._continuity(store)
                retained = continuity.load_current_snapshot()
                provider_source = continuity.snapshot_provider_source(retained)
                return self._runner(
                    store, continuity=continuity, provider_source=provider_source
                ).doctor()
            return self._runner(store, provider_source=None).doctor()

    def _open_store(self) -> HarnessStore:
        return self.store_factory()

    def _continuity(self, store: HarnessStore) -> EventSourcedRunContinuity:
        return EventSourcedRunContinuity.open(
            store, self.harness_run_id, clock_ms=self.clock_ms
        )

    def _runner(
        self,
        store: HarnessStore,
        *,
        continuity: EventSourcedRunContinuity | None = None,
        provider_source=None,
    ) -> StandaloneHarnessRunner:
        active = continuity or self._continuity(store)
        bridge = self._bridge(active, provider_source=provider_source)
        return StandaloneHarnessRunner(
            self.contract,
            active,
            self.adapter,
            bridge,
            budget=RunBudget.from_contract_dict(self.contract.budget),
            clock_ms=self.clock_ms,
            monotonic_ms=self.monotonic_ms,
            cognition_profile=self.cognition_profile,
        )

    def _bridge(
        self,
        continuity: EventSourcedRunContinuity,
        *,
        provider_source=None,
    ) -> ToolBridge:
        if self._no_tool_surface:
            return HarnessAgentBridge(
                self.contract, continuity, provider_source=provider_source
            )
        if self.tool_bridge_factory is not None:
            return self.tool_bridge_factory.build(
                self.contract,
                continuity,
                provider_source=provider_source,
            )
        if self.tool_bridge is not None:
            return self.tool_bridge
        assert self.execution_binding is not None
        assert self.runtime is not None
        return HarnessRuntimeBridge(
            self.contract,
            continuity,
            self.execution_binding,
            self.runtime,
            provider_source=provider_source,
        )

    @property
    def _no_tool_surface(self) -> bool:
        return (
            self.contract.tool_catalog_digest == NO_TOOL_AGENT_SURFACE_DIGEST
            and self.contract.tool_grant_digest == NO_TOOL_AGENT_GRANT_DIGEST
        )

    @property
    def _runtime_search_surface(self) -> bool:
        return (
            self.contract.tool_catalog_digest == INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST
            and self.contract.tool_grant_digest == INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST
        )

    @staticmethod
    def _resolve_adapter(
        contract: HarnessRunContract,
        adapter_factory: HarnessAgentAdapterFactory,
    ) -> AgentTurnAdapter:
        adapter = adapter_factory(contract)
        if adapter.adapter_id != contract.adapter_id:
            raise HarnessAgentRunCompositionError(
                "Harness Agent Run Adapter differs from its Contract"
            )
        if adapter.model_id != contract.requested_model_id:
            raise HarnessAgentRunCompositionError(
                "Harness Agent Run requested model differs from its Contract"
            )
        expected_completion_digest = structured_completion_contract_digest(
            contract.completion_contract
        )
        if (
            expected_completion_digest is not None
            and getattr(adapter, "structured_completion_contract_digest", None)
            != expected_completion_digest
        ):
            raise HarnessAgentRunCompositionError(
                "Harness Agent Run structured completion differs from its Contract"
            )
        return adapter

    @staticmethod
    def _validate_structure(
        contract: HarnessRunContract,
        *,
        cognition_profile: HarnessCognitionProfile | None,
        execution_binding: HarnessExecutionBinding | None,
        runtime: HarnessRuntimeClient | None,
        tool_bridge: ToolBridge | None,
        tool_bridge_factory: HarnessToolBridgeFactory | None,
    ) -> None:
        """Admit every supported composition fact provable before state creation.

        This does not probe Provider or Runtime availability. It only rejects exact
        caller inputs that cannot lawfully compose the persisted Contract.
        """

        RunBudget.from_contract_dict(contract.budget)
        if cognition_profile is not None:
            if not contract.privacy.allow_model_content:
                raise HarnessAgentRunCompositionError(
                    "Harness cognition requires Contract permission to retain model content"
                )
            if cognition_profile.working_set_history and not contract.privacy.allow_tool_content:
                raise HarnessAgentRunCompositionError(
                    "Harness cognition history requires Tool-content authority"
                )

        if tool_bridge is not None and tool_bridge_factory is not None:
            raise HarnessAgentRunCompositionError(
                "Harness Agent Run accepts either a Tool bridge or a Tool bridge factory, not both"
            )
        custom_bridge = tool_bridge if tool_bridge is not None else tool_bridge_factory

        no_tool = (
            contract.tool_catalog_digest == NO_TOOL_AGENT_SURFACE_DIGEST
            and contract.tool_grant_digest == NO_TOOL_AGENT_GRANT_DIGEST
        )
        runtime_search = (
            contract.tool_catalog_digest == INDEPENDENT_SEARCH_TOOL_SURFACE_DIGEST
            and contract.tool_grant_digest == INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST
        )
        if no_tool:
            if execution_binding is not None or runtime is not None or custom_bridge is not None:
                raise HarnessAgentRunCompositionError(
                    "no-Tool Harness Agent Run must not receive Tool or Runtime authority"
                )
            return
        if runtime_search:
            if custom_bridge is not None:
                raise HarnessAgentRunCompositionError(
                    "built-in Runtime Tool surface must not be replaced by a custom Tool bridge"
                )
            if execution_binding is None or runtime is None:
                raise HarnessAgentRunCompositionError(
                    "Runtime Tool Harness Agent Run requires exact execution binding and Runtime client"
                )
            HarnessAgentRun._validate_execution_binding(contract, execution_binding)
            return
        if execution_binding is not None or runtime is not None:
            raise HarnessAgentRunCompositionError(
                "custom Tool bridge surface must not receive Runtime execution binding"
            )
        if custom_bridge is None:
            raise HarnessAgentRunCompositionError(
                "Harness Agent Run does not implement this exact Tool surface without an explicit custom Tool bridge"
            )
        if custom_bridge.catalog_digest != contract.tool_catalog_digest:
            raise HarnessAgentRunCompositionError(
                "custom Tool bridge catalog differs from the Run Contract"
            )
        bridge_grant_digest = getattr(custom_bridge, "grant_digest", None)
        if bridge_grant_digest != contract.tool_grant_digest:
            raise HarnessAgentRunCompositionError(
                "custom Tool bridge grant differs from the Run Contract"
            )
        return

    @staticmethod
    def _validate_execution_binding(
        contract: HarnessRunContract,
        execution_binding: HarnessExecutionBinding,
    ) -> None:
        if execution_binding.harness_run_id != contract.harness_run_id:
            raise HarnessAgentRunCompositionError(
                "Harness Execution Binding differs from the independent Run binding"
            )
        references = execution_binding.runtime_references
        if not references:
            raise HarnessAgentRunCompositionError(
                "independent Runtime execution requires foreign references"
            )
        if any(reference["namespace"] != "ordivon.harness" for reference in references):
            raise HarnessAgentRunCompositionError(
                "independent Runtime execution may reference only ordivon.harness authority"
            )
        run_refs = [reference for reference in references if reference["type"] == "harness_run"]
        if len(run_refs) != 1 or run_refs[0]["id"] != contract.harness_run_id:
            raise HarnessAgentRunCompositionError("Harness Execution Binding Run reference differs")
        contract_refs = [
            reference for reference in references if reference["type"] == "run_contract"
        ]
        if len(contract_refs) != 1 or contract_refs[0].get("digest") != contract.digest:
            raise HarnessAgentRunCompositionError(
                "Harness Execution Binding Contract reference differs"
            )
        grant_refs = [reference for reference in references if reference["type"] == "tool_grant"]
        if (
            len(grant_refs) != 1
            or grant_refs[0].get("digest") != INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST
            or contract.tool_grant_digest != INDEPENDENT_SEARCH_TOOL_GRANT_DIGEST
        ):
            raise HarnessAgentRunCompositionError(
                "Harness Execution Binding Tool Grant reference differs"
            )


__all__ = [
    "HarnessAgentAdapterFactory",
    "HarnessAgentExecution",
    "HarnessAgentRun",
    "HarnessAgentRunCompositionError",
    "HarnessToolBridgeFactory",
    "HarnessCognitionProfile",
    "HarnessCognitionSeed",
    "HarnessCognitionSeedSource",
]
