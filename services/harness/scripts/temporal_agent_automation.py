#!/usr/bin/env python3
"""Temporal workflows and activities for Browserless-backed Agent Automation.

Temporal owns durable workflow execution, child-workflow fan-out, retries, timers and worker
recovery. Browserless owns browser lifecycle. The Browserless adapter's effect ledger remains the
narrow fence for ChatGPT Web's non-idempotent SEND boundary.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from temporalio import activity, workflow
from temporalio.common import RetryPolicy, WorkflowIDReusePolicy
from temporalio.client import Client
from temporalio.exceptions import ApplicationError, ChildWorkflowError, WorkflowAlreadyStartedError
from temporalio.worker import Worker

with workflow.unsafe.imports_passed_through():
    from agent_automation_browserless import (
        BrowserlessAutomationConfig,
        BrowserlessAutomationHold,
        BrowserlessAutomationService,
        diagnose_provider_preflight,
        _carrier_lease,
        _conversation_session_lease,
        _user_browser_carrier_lease,
        _read_json,
    )
    from agent_automation_browserless_effects import BrowserlessEffectAdapter
    from campaign_materialization import campaign_census


MATERIALIZE_ACTIVITY = "ordivon.browserless.materialize"
RECONCILE_ACTIVITY = "ordivon.browserless.reconcile"
HUMAN_RESUME_ACTIVITY = "ordivon.browserless.human-resume"
CONTINUE_ACTIVITY = "ordivon.browserless.continue"
MATERIALIZE_WORKFLOW = "ordivon.materialize"
CAMPAIGN_MATERIALIZE_WORKFLOW = "ordivon.campaign.materialize"
AGENT_RECONCILE_WORKFLOW = "ordivon.agent.reconcile"
HUMAN_RESUME_UPDATE = "ordivon.materialization.human-resume"
AGENT_CONTINUE_WORKFLOW = "ordivon.agent.continue"


@dataclass(frozen=True)
class MaterializationInput:
    spec_path: str
    agent_id: str
    effect_id: str
    carrier: str = "browserless"

    def __post_init__(self) -> None:
        if self.carrier not in {"browserless", "windows-user-browser"}:
            raise ValueError("materialization carrier must be browserless or windows-user-browser")


@dataclass(frozen=True)
class AgentContinueInput:
    spec_path: str
    agent_id: str
    turn_request_id: str
    prompt: str
    campaign_ref: str | None = None


class BrowserlessActivities:
    def __init__(self, config_path: Path) -> None:
        # Worker lifetime is deliberately longer than Browserless/network carrier generations.
        # Retain only the config authority path; never retain endpoint identities or exec prefixes
        # across activities. Every provider-effect activity re-enters the current config bytes.
        self.config_path = config_path.resolve()
        startup_config = self._current_config()
        self.provider_concurrency = max(1, len(startup_config.browserless_pool.endpoints))
        self._endpoint_locks_guard = threading.Lock()
        self._endpoint_locks: dict[str, threading.Lock] = {}

    def _current_config(self) -> BrowserlessAutomationConfig:
        return BrowserlessAutomationConfig.from_dict(_read_json(self.config_path))

    def _effects(
        self, config: BrowserlessAutomationConfig | None = None
    ) -> BrowserlessEffectAdapter:
        return BrowserlessEffectAdapter(self._current_config() if config is None else config)

    def _endpoint_lock(self, endpoint_id: str) -> threading.Lock:
        with self._endpoint_locks_guard:
            lock = self._endpoint_locks.get(endpoint_id)
            if lock is None:
                lock = threading.Lock()
                self._endpoint_locks[endpoint_id] = lock
            return lock

    @staticmethod
    def _materialization_endpoint_id(config: BrowserlessAutomationConfig, value: MaterializationInput) -> str:
        context = BrowserlessAutomationService(config)
        spec = context.load_spec(Path(value.spec_path))
        materialization = context._materialization(spec, value.agent_id)
        if materialization.request_id != value.effect_id:
            raise RuntimeError("Temporal materialization input effect identity differs from registered campaign bytes")
        census = campaign_census(spec, config.ledger)
        row = next(item for item in census["materializations"] if item["agentId"] == value.agent_id)
        standing = row.get("materializationStanding")
        # Once SEND may have happened, reconciliation must stay on the exact bound carrier. A
        # proven PRE_EFFECT_FAILED attempt is different: no SEND occurred, so stale binding bytes
        # must not be validated before current deterministic routing is selected again.
        if standing in {"unknown", "submit-observed"}:
            binding, _ = context._reconciliation_binding(materialization)
            if binding is not None:
                return str(binding["endpointId"])
            return None
        if standing == "human-required":
            binding = context._current_binding(materialization)
            if binding is not None:
                return str(binding["endpointId"])
        return config.browserless_pool.select(materialization.request_id).endpoint_id

    @staticmethod
    def _continue_endpoint_id(
        config: BrowserlessAutomationConfig, value: AgentContinueInput
    ) -> str | None:
        context = BrowserlessAutomationService(config)
        spec = context.load_spec(Path(value.spec_path))
        census = campaign_census(spec, config.ledger)
        row = next(item for item in census["materializations"] if item["agentId"] == value.agent_id)
        if row.get("materializationStanding") != "bound" or not row.get("providerResource"):
            return None
        materialization = context._materialization(spec, value.agent_id)
        binding = context._current_binding(materialization)
        return str(binding["endpointId"]) if binding is not None else None

    def _run_serialized(self, value, endpoint_resolver, effect_call):
        # Hash routing can place several concurrent Temporal activities on one Browserless profile.
        # Browserless health is pool-wide, but the profile itself is a single UI authority surface.
        # Lock per endpoint so different carriers remain parallel while one profile never receives
        # overlapping provider effects. Re-read config after acquiring the lock so waiting cannot
        # resurrect stale endpoint identity/exec-prefix state.
        for _ in range(8):
            candidate = self._current_config()
            endpoint_id = endpoint_resolver(candidate, value)
            if endpoint_id is None:
                return effect_call(self._effects(candidate))
            with self._endpoint_lock(endpoint_id):
                # Cross-process lease also excludes CLI/MCP provider diagnostics from this same
                # persistent profile while the provider effect is in flight.
                with _carrier_lease(candidate, endpoint_id, blocking=True):
                    current = self._current_config()
                    if endpoint_resolver(current, value) != endpoint_id:
                        continue
                    return effect_call(self._effects(current))
        raise RuntimeError(
            "Browserless carrier routing changed repeatedly while waiting for endpoint serialization"
        )

    def _run_materialization_failover(self, value: MaterializationInput) -> dict:
        if value.carrier == "windows-user-browser":
            candidate = self._current_config()
            if candidate.windows_user_browser is None:
                raise BrowserlessAutomationHold("Windows user-browser carrier is not configured")
            context = BrowserlessAutomationService(candidate)
            spec = context.load_spec(Path(value.spec_path))
            request = context._materialization(spec, value.agent_id)
            if request.request_id != value.effect_id:
                raise RuntimeError(
                    "Temporal user-browser input effect identity differs from registered campaign bytes"
                )
            with self._endpoint_lock("windows-user-browser"):
                with _user_browser_carrier_lease(candidate, blocking=True):
                    current = self._current_config()
                    if current.windows_user_browser is None:
                        raise BrowserlessAutomationHold(
                            "Windows user-browser carrier was disabled while waiting for serialization"
                        )
                    current_context = BrowserlessAutomationService(current)
                    current_spec = current_context.load_spec(Path(value.spec_path))
                    current_request = current_context._materialization(current_spec, value.agent_id)
                    if current_request.request_id != value.effect_id:
                        raise RuntimeError(
                            "Temporal user-browser effect identity changed while waiting for serialization"
                        )
                    return self._effects(current).materialize_user_browser(
                        Path(value.spec_path), value.agent_id
                    )
        # New/proven-pre-effect Browserless Materializations may move only across physically/provider-unavailable carriers.
        # Every provider preflight and the subsequent binding/SEND attempt happen under the same
        # cross-process carrier lease. Once an effect has a post-SEND/ambiguous standing, normal
        # bound-carrier reconciliation is used instead and failover is forbidden.
        for _ in range(8):
            candidate = self._current_config()
            context = BrowserlessAutomationService(candidate)
            spec = context.load_spec(Path(value.spec_path))
            materialization = context._materialization(spec, value.agent_id)
            if materialization.request_id != value.effect_id:
                raise RuntimeError("Temporal materialization input effect identity differs from registered campaign bytes")
            census = campaign_census(spec, candidate.ledger)
            row = next(item for item in census["materializations"] if item["agentId"] == value.agent_id)
            standing = row.get("materializationStanding")
            if standing in {
                "unknown",
                "submit-observed",
                "human-required",
                "bound",
                "ready-confirmed",
            }:
                return self._run_serialized(
                    value,
                    self._materialization_endpoint_id,
                    lambda effects: effects.materialize(
                        Path(value.spec_path), value.agent_id
                    ),
                )
            saw_current_candidate = False
            rejected: list[str] = []
            for endpoint in candidate.browserless_pool.candidates(materialization.request_id):
                endpoint_id = endpoint.endpoint_id
                with self._endpoint_lock(endpoint_id):
                    with _carrier_lease(candidate, endpoint_id, blocking=True):
                        current = self._current_config()
                        current_context = BrowserlessAutomationService(current)
                        current_spec = current_context.load_spec(Path(value.spec_path))
                        current_request = current_context._materialization(current_spec, value.agent_id)
                        if current_request.request_id != value.effect_id:
                            raise RuntimeError(
                                "Temporal materialization input effect identity differs after config re-entry"
                            )
                        current_ids = [
                            row.endpoint_id
                            for row in current.browserless_pool.candidates(current_request.request_id)
                        ]
                        if endpoint_id not in current_ids:
                            continue
                        saw_current_candidate = True
                        observation = current_context._provider_preflight_under_carrier_lease(
                            endpoint_id
                        )
                        diagnosis = diagnose_provider_preflight(observation)
                        if diagnosis["carrierRouting"] == "FAILOVER_ALLOWED":
                            rejected.append(f"{endpoint_id}:{observation.get('standing')}")
                            continue
                        repair = None
                        if diagnosis.get("providerAction") == "SESSION_CONTINUITY_REPAIR":
                            repair = current_context._session_continuity_repair_under_carrier_lease(
                                endpoint_id, initial_preflight=observation
                            )
                            if repair.get("standing") != "READY":
                                return {
                                    "schemaVersion": 1,
                                    "kind": "ordivon.browserless-materialization",
                                    "action": "session-continuity-repair-not-ready",
                                    "agentId": value.agent_id,
                                    "effectId": value.effect_id,
                                    "endpointId": endpoint_id,
                                    "providerPreflight": observation,
                                    "providerBoundaryDiagnosis": diagnosis,
                                    "sessionContinuityRepair": repair,
                                    "providerEffectAttempted": False,
                                    "sendAttempted": False,
                                }
                            observation = repair.get("after")
                            if not isinstance(observation, dict):
                                raise RuntimeError("READY session continuity repair lacks final preflight")
                            diagnosis = diagnose_provider_preflight(observation)
                            if diagnosis.get("providerAction") != "CONTINUE_MATERIALIZATION":
                                raise RuntimeError("session continuity repair claimed READY without admissible final preflight")
                        result = self._effects(current).materialize(
                            Path(value.spec_path),
                            value.agent_id,
                            endpoint_id=endpoint_id,
                            provider_preflight=observation,
                        )
                        if repair is not None and isinstance(result, dict):
                            result = dict(result)
                            result["sessionContinuityRepair"] = repair
                        return result
            if saw_current_candidate:
                raise BrowserlessAutomationHold(
                    "provider materialization HOLD: every candidate carrier was unavailable/busy before SEND: "
                    + ", ".join(rejected)
                )
        raise RuntimeError(
            "Browserless materialization carrier set changed repeatedly while waiting for serialization"
        )

    @staticmethod
    def _pre_effect_auto_retryable(detail: str | None) -> bool:
        # PRE_EFFECT_FAILED proves SEND was not crossed, but that is only a safety fact: it does not
        # mean an immediate retry is operationally wise. Auto-retry only narrow transport/navigation
        # timeouts. Provider/UI/profile-state blockers stay durably PRE_EFFECT_FAILED for a future
        # fresh re-entry after the relevant condition has changed.
        value = (detail or "").lower()
        return any(
            marker in value
            for marker in (
                "browserless-connect:timeouterror",
                "provider-navigation:timeouterror",
            )
        )

    @activity.defn(name=MATERIALIZE_ACTIVITY)
    def materialize(self, value: MaterializationInput) -> dict:
        result = self._run_materialization_failover(value)
        receipt = result.get("receipt") if isinstance(result, dict) else None
        if isinstance(receipt, dict) and receipt.get("standing") == "pre-effect-failed":
            # The durable receipt proves SEND was not crossed. Transport/navigation failures may
            # use Temporal's bounded retry, but explicit provider pressure must not create a
            # thundering herd. It remains safely re-enterable through a later fresh preflight.
            detail = receipt.get("detail")
            if self._pre_effect_auto_retryable(detail):
                raise RuntimeError(
                    f"retryable provider pre-effect failure: {detail or 'unspecified'}"
                )
        return result

    @activity.defn(name=RECONCILE_ACTIVITY)
    def reconcile(self, value: MaterializationInput) -> dict:
        if value.carrier == "windows-user-browser":
            candidate = self._current_config()
            with self._endpoint_lock("windows-user-browser"):
                with _user_browser_carrier_lease(candidate, blocking=True):
                    current = self._current_config()
                    return self._effects(current).reconcile_user_browser(
                        Path(value.spec_path), value.agent_id
                    )
        return self._run_serialized(
            value,
            self._materialization_endpoint_id,
            lambda effects: effects.reconcile(Path(value.spec_path), value.agent_id),
        )

    @activity.defn(name=HUMAN_RESUME_ACTIVITY)
    def human_resume(self, value: MaterializationInput) -> dict:
        if value.carrier == "windows-user-browser":
            raise BrowserlessAutomationHold(
                "Windows user-browser carrier does not implement blind human resume"
            )
        return self._run_serialized(
            value,
            self._materialization_endpoint_id,
            lambda effects: effects.resume_after_human(Path(value.spec_path), value.agent_id),
        )

    @activity.defn(name=CONTINUE_ACTIVITY)
    def continue_turn(self, value: AgentContinueInput) -> dict:
        if value.campaign_ref is not None:
            candidate = self._current_config()
            context = BrowserlessAutomationService(candidate)
            affinity = context.conversation_affinity(
                Path(value.spec_path), value.campaign_ref, value.agent_id
            )
            if affinity.get("affinityKind") == "DURABLE_CFT_SESSION":
                if affinity.get("standing") != "READY":
                    raise BrowserlessAutomationHold(
                        "durable CfT conversation affinity is not READY"
                    )
                session_id = affinity.get("sessionId")
                if not isinstance(session_id, str):
                    raise RuntimeError("durable CfT affinity lacks session identity")
                with self._endpoint_lock("cft:" + session_id):
                    with _conversation_session_lease(candidate, session_id, blocking=True):
                        current = self._current_config()
                        current_affinity = BrowserlessAutomationService(
                            current
                        ).conversation_affinity(
                            Path(value.spec_path), value.campaign_ref, value.agent_id
                        )
                        if (
                            current_affinity.get("standing") != "READY"
                            or current_affinity.get("affinityKind")
                            != "DURABLE_CFT_SESSION"
                            or current_affinity.get("sessionId") != session_id
                            or current_affinity.get("providerResource")
                            != affinity.get("providerResource")
                        ):
                            raise BrowserlessAutomationHold(
                                "durable CfT conversation affinity changed while waiting for serialization"
                            )
                        return self._effects(current).send_adopted_turn(
                            Path(value.spec_path),
                            value.campaign_ref,
                            value.agent_id,
                            turn_request_id=value.turn_request_id,
                            prompt=value.prompt,
                        )
            if affinity.get("affinityKind") != "BROWSERLESS_MATERIALIZATION":
                raise BrowserlessAutomationHold(
                    "conversation continuation has no usable provider affinity"
                )
        return self._run_serialized(
            value,
            self._continue_endpoint_id,
            lambda effects: effects.send_turn(
                Path(value.spec_path),
                value.agent_id,
                turn_request_id=value.turn_request_id,
                prompt=value.prompt,
            ),
        )


EFFECT_FENCED_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=10),
    maximum_attempts=3,
)


@workflow.defn(name=MATERIALIZE_WORKFLOW)
class MaterializeWorkflow:
    def __init__(self) -> None:
        self._expected_handoff_digest: str | None = None
        self._resume_accepted = False

    @workflow.update(name=HUMAN_RESUME_UPDATE)
    async def human_resume(self, handoff_digest: str) -> dict:
        if (
            not isinstance(handoff_digest, str)
            or not handoff_digest.startswith("sha256:")
            or len(handoff_digest) != 71
            or any(ch not in "0123456789abcdef" for ch in handoff_digest[7:])
        ):
            raise ValueError("human resume requires one canonical SHA-256 handoff digest")
        if self._expected_handoff_digest is None:
            raise ValueError("human handoff is not ready for resume")
        if handoff_digest != self._expected_handoff_digest:
            raise ValueError("human resume handoff digest does not match current durable handoff")
        self._resume_accepted = True
        return {
            "schemaVersion": 1,
            "kind": "ordivon.materialization-human-resume-update",
            "handoffDigest": handoff_digest,
            "standing": "ACCEPTED",
        }

    @workflow.run
    async def run(self, value: MaterializationInput) -> dict:
        # Activity retry is safe only because the adapter durably claims the exact materialization request identity
        # before SEND. A retry re-enters/reconciles that same effect identity; it cannot blind-send.
        result = await workflow.execute_activity(
            MATERIALIZE_ACTIVITY,
            value,
            result_type=dict,
            start_to_close_timeout=timedelta(minutes=10),
            retry_policy=EFFECT_FENCED_RETRY,
        )
        receipt = result.get("receipt") if isinstance(result, dict) else None
        if not isinstance(receipt, dict) or receipt.get("standing") != "human-required":
            return result
        handoff = result.get("humanHandoff")
        if not isinstance(handoff, dict):
            raise RuntimeError("HUMAN_REQUIRED materialization lacks durable handoff receipt")
        digest = handoff.get("handoffDigest")
        if not isinstance(digest, str):
            raise RuntimeError("HUMAN_REQUIRED materialization lacks durable handoff digest")
        self._expected_handoff_digest = digest
        self._resume_accepted = False
        await workflow.wait_condition(lambda: self._resume_accepted)
        resumed = await workflow.execute_activity(
            HUMAN_RESUME_ACTIVITY,
            value,
            result_type=dict,
            start_to_close_timeout=timedelta(minutes=10),
            retry_policy=EFFECT_FENCED_RETRY,
        )
        return {
            "schemaVersion": 1,
            "kind": "ordivon.durable-human-materialization-result",
            "effectId": value.effect_id,
            "handoffDigest": digest,
            "initialHumanRequired": result,
            "resume": resumed,
        }


@workflow.defn(name=CAMPAIGN_MATERIALIZE_WORKFLOW)
class CampaignMaterializeWorkflow:
    @workflow.run
    async def run(self, values: list[MaterializationInput]) -> dict:
        # Native patch marker keeps already recorded child-start histories replayable.
        # New campaigns validate the whole fan-out before issuing any child effect.
        independent = workflow.patched("campaign-independent-children-v1")
        if independent:
            if not values or len({value.effect_id for value in values}) != len(values):
                raise ApplicationError(
                    "campaign requires a nonempty set of unique child effect identities",
                    non_retryable=True,
                )
        if not values:
            raise ValueError("campaign materialization requires at least one child effect")
        seen: set[str] = set()
        handles = []
        failures: list[BaseException] = []
        for value in values:
            if value.effect_id in seen:
                raise ValueError("campaign materialization contains duplicate effect identity")
            seen.add(value.effect_id)
            try:
                handle = await workflow.start_child_workflow(
                    MaterializeWorkflow.run,
                    value,
                    id=value.effect_id,
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                )
            except (ChildWorkflowError, WorkflowAlreadyStartedError) as error:
                if not independent:
                    raise
                # A child admission conflict is not a license to resend it.
                # Preserve the failure while attempting unrelated child identities.
                failures.append(error)
                continue
            handles.append((value, handle))
        results = await asyncio.gather(
            *(handle for _, handle in handles), return_exceptions=independent
        )
        if independent:
            failures.extend(result for result in results if isinstance(result, BaseException))
            if failures:
                # Parent failure is still failure; only its propagation is delayed
                # until the admitted siblings have settled. Do not infer domain success.
                raise failures[0]
        return {
            "requested": len(values),
            "effects": [
                {
                    "agentId": value.agent_id,
                    "effectId": value.effect_id,
                    "result": result,
                }
                for (value, _), result in zip(handles, results, strict=True)
            ],
        }


@workflow.defn(name=AGENT_RECONCILE_WORKFLOW)
class AgentReconcileWorkflow:
    @workflow.run
    async def run(self, value: MaterializationInput) -> dict:
        # Reconcile observes the same already-claimed materialization effect. It may update standing/evidence,
        # but it never authorizes a new provider SEND or increments effect generation.
        return await workflow.execute_activity(
            RECONCILE_ACTIVITY,
            value,
            result_type=dict,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=EFFECT_FENCED_RETRY,
        )


@workflow.defn(name=AGENT_CONTINUE_WORKFLOW)
class AgentContinueWorkflow:
    @workflow.run
    async def run(self, value: AgentContinueInput) -> dict:
        # turnRequestId is durably claimed by the continuation ledger immediately before SEND.
        # Activity retry therefore re-enters the same turn effect identity rather than duplicating it.
        return await workflow.execute_activity(
            CONTINUE_ACTIVITY,
            value,
            result_type=dict,
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=EFFECT_FENCED_RETRY,
        )


async def run_worker(
    *, temporal_address: str, namespace: str, task_queue: str, config_path: Path
) -> None:
    client = await Client.connect(temporal_address, namespace=namespace)
    activities = BrowserlessActivities(config_path)
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=activities.provider_concurrency
    ) as activity_executor:
        worker = Worker(
            client,
            task_queue=task_queue,
            workflows=[
                CampaignMaterializeWorkflow,
                MaterializeWorkflow,
                AgentReconcileWorkflow,
                AgentContinueWorkflow,
            ],
            activities=[
                activities.materialize,
                activities.reconcile,
                activities.human_resume,
                activities.continue_turn,
            ],
            activity_executor=activity_executor,
            max_concurrent_activities=activities.provider_concurrency,
        )
        await worker.run()
