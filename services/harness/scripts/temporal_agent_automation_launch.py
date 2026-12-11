#!/usr/bin/env python3
"""Start a durable Temporal Agent Automation workflow without waiting for its result."""

from __future__ import annotations

import argparse
import asyncio
import json
import uuid
from dataclasses import asdict
from pathlib import Path
from datetime import timedelta

from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy, WorkflowIDConflictPolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from campaign_materialization import CampaignLaunchSpec, compile_campaign
from standard_identifiers import require_uuid7
from github_merge_wait_contract import GITHUB_MERGE_WAIT_WORKFLOW, GitHubMergeWaitInput
from temporal_agent_automation import (
    MATERIALIZE_WORKFLOW,
    CAMPAIGN_MATERIALIZE_WORKFLOW,
    AGENT_RECONCILE_WORKFLOW,
    HUMAN_RESUME_UPDATE,
    AGENT_CONTINUE_WORKFLOW,
    MaterializationInput,
    AgentContinueInput,
)


def _materialization_for(spec: CampaignLaunchSpec, agent_id: str):
    try:
        return compile_campaign(spec)[agent_id]
    except KeyError as error:
        raise ValueError("agentId does not identify exactly one campaign request") from error


async def _require_existing_continue_input(
    client: Client, value, *, workflow_id: str, run_id: str | None,
    workflow_type: str | None = None, task_queue: str | None = None,
) -> None:
    """Read the immutable start event of the exact run; never infer input from ID."""
    expected_type = workflow_type or AGENT_CONTINUE_WORKFLOW
    if not run_id:
        raise ValueError("workflow identity cannot be verified without exact run ID")
    handle = client.get_workflow_handle(workflow_id, run_id=run_id)
    async for event in handle.fetch_history_events(page_size=1):
        if event.event_id != 1 or not event.HasField("workflow_execution_started_event_attributes"):
            break
        started = event.workflow_execution_started_event_attributes
        if started.workflow_type.name != expected_type:
            raise ValueError("continuation identity has different workflow type")
        if task_queue is not None and started.task_queue.name != task_queue:
            raise ValueError("workflow identity has different task queue")
        decoded = await client.data_converter.decode(started.input.payloads)
        if len(decoded) != 1 or not isinstance(decoded[0], dict):
            raise ValueError("continuation identity input is not a single record")
        original = dict(decoded[0])
        # Old dataclass encodings can omit the optional campaign reference.
        if workflow_type is None:
            original.setdefault("campaign_ref", None)
        if original != asdict(value):
            raise ValueError("continuation identity conflicts with existing run input")
        return
    raise ValueError("continuation identity start event is not available")


async def _admit_workflow(
    client: Client, workflow, value, *, workflow_id: str, task_queue: str,
    reuse_failed_only: bool = False, exact_input: bool = False,
) -> dict[str, str]:
    try:
        handle = await client.start_workflow(
            workflow,
            value,
            id=workflow_id,
            task_queue=task_queue,
            id_reuse_policy=(
                WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY
                if reuse_failed_only else WorkflowIDReusePolicy.REJECT_DUPLICATE
            ),
            id_conflict_policy=(
                WorkflowIDConflictPolicy.FAIL
                if exact_input or workflow == AGENT_CONTINUE_WORKFLOW
                else WorkflowIDConflictPolicy.USE_EXISTING
            ),
            **({"rpc_timeout": timedelta(seconds=10)} if exact_input else {}),
        )
    except WorkflowAlreadyStartedError as error:
        # REJECT_DUPLICATE intentionally prevents a completed deterministic effect identity
        # from being started again. That server-side rejection is positive replay evidence,
        # not an ambiguous admission failure: the exact Workflow ID already exists and no
        # provider effect was dispatched by this call. Preserve the original Run ID when
        # Temporal supplies it so acceptance can prove that replay did not mint a new run.
        if exact_input:
            await _require_existing_continue_input(
                client, value, workflow_id=workflow_id, run_id=error.run_id,
                workflow_type=workflow, task_queue=task_queue,
            )
        elif workflow == AGENT_CONTINUE_WORKFLOW:
            await _require_existing_continue_input(
                client, value, workflow_id=workflow_id, run_id=error.run_id
            )
        result = {"workflowId": workflow_id, "disposition": "existing"}
        if error.run_id:
            result["runId"] = error.run_id
        return result
    # For continuations, FAIL prevents an attached run from looking newly admitted.
    # Other existing workflow families retain their original policy.
    result = {"workflowId": handle.id, "disposition": "admitted"}
    if exact_input and handle.first_execution_run_id:
        result["runId"] = handle.first_execution_run_id
    return result


async def _admit_failed_continue_retry(
    client: Client, value: AgentContinueInput, *, logical_workflow_id: str, task_queue: str
) -> dict[str, str]:
    prior = await client.get_workflow_handle(logical_workflow_id).describe()
    await _require_existing_continue_input(
        client, value, workflow_id=logical_workflow_id, run_id=prior.run_id
    )
    if prior.status != WorkflowExecutionStatus.FAILED:
        return {
            "workflowId": logical_workflow_id,
            "disposition": "existing",
            "retryStanding": f"not-admitted-prior-{prior.status.name.lower()}",
            "priorRunId": prior.run_id,
        }
    # Temporal itself arbitrates retry runs of this ONE logical Workflow ID.
    # Random retry Workflow IDs allow two Agents to fork a failed operation.
    # FAILED_ONLY permits a new run after failure; FAIL exposes concurrent
    # starts as conflicts whose exact input must be checked. The PG effect fence remains
    # the separate authority for the actual provider SEND.
    admission = await _admit_workflow(
        client,
        AGENT_CONTINUE_WORKFLOW,
        value,
        workflow_id=logical_workflow_id,
        task_queue=task_queue,
        reuse_failed_only=True,
    )
    return {
        **admission,
        "retryStanding": (
            "admitted-after-failed"
            if admission["disposition"] == "admitted"
            else "not-admitted-existing"
        ),
        "logicalWorkflowId": logical_workflow_id,
        "priorRunId": prior.run_id,
    }


async def run(a) -> None:
    if a.operation == "github-merge-wait":
        if (a.spec or a.agent_id or a.prompt_file or a.turn_request_id or a.resume_id
                or a.campaign_ref or a.campaign_agent_id or a.carrier != "browserless"):
            raise ValueError("github-merge-wait does not accept campaign arguments")
        if not a.wait_request_id or a.pr_number is None or not a.head_sha:
            raise ValueError("github-merge-wait requires --wait-request-id --pr-number --head-sha")
        request_id = require_uuid7(a.wait_request_id, "waitRequestId")
        value = GitHubMergeWaitInput(
            "ordivon-org/ordivon", a.pr_number, a.head_sha,
            a.wait_timeout_seconds, a.wait_interval_seconds,
        )
        client = await asyncio.wait_for(
            Client.connect(a.address, namespace=a.namespace), timeout=10
        )
        admission = await asyncio.wait_for(
            _admit_workflow(
                client, GITHUB_MERGE_WAIT_WORKFLOW, value,
                workflow_id="github-wait:" + request_id, task_queue=a.task_queue, exact_input=True,
            ), timeout=20,
        )
        print(json.dumps({
            **admission, "workflowType": GITHUB_MERGE_WAIT_WORKFLOW,
            "waitRequestId": request_id, "input": asdict(value),
        }, sort_keys=True))
        return
    if a.spec is None:
        raise ValueError("campaign operations require --spec")
    if (a.wait_request_id or a.pr_number is not None or a.head_sha
            or a.wait_timeout_seconds != 3600 or a.wait_interval_seconds != 30):
        raise ValueError("PR wait arguments require github-merge-wait")
    raw = json.loads(a.spec.read_text(encoding="utf-8"))
    spec = CampaignLaunchSpec.from_dict(raw)
    client = await Client.connect(a.address, namespace=a.namespace)

    if a.operation == "campaign-materialize":
        if a.agent_id or a.prompt_file or a.turn_request_id or a.resume_id:
            raise ValueError("campaign-materialize does not accept agent/turn/resume arguments")
        if not a.campaign_ref or not a.campaign_ref.startswith("sha256:") or len(a.campaign_ref) != 71:
            raise ValueError("campaign-materialize requires one sha256 campaignRef")
        if not a.campaign_agent_id:
            raise ValueError("campaign-materialize requires at least one admitted campaign agent")
        materializations = compile_campaign(spec)
        requested_ids = list(a.campaign_agent_id)
        if len(requested_ids) != len(set(requested_ids)):
            raise ValueError("campaign-materialize agent subset contains duplicates")
        missing = [agent_id for agent_id in requested_ids if agent_id not in materializations]
        if missing:
            raise ValueError(f"campaign-materialize agent subset is not in campaign roster: {missing}")
        values = [
            MaterializationInput(
                spec_path=str(a.spec.resolve()),
                agent_id=agent_id,
                effect_id=materializations[agent_id].request_id,
                carrier=a.carrier,
            )
            for agent_id in requested_ids
        ]
        parent_id = "campaign:" + a.campaign_ref.removeprefix("sha256:")
        admission = await _admit_workflow(
            client,
            CAMPAIGN_MATERIALIZE_WORKFLOW,
            values,
            workflow_id=parent_id,
            task_queue=a.task_queue,
        )
        out = {
            **admission,
            "kind": "temporal-campaign-materialization-admission",
            "workflowType": CAMPAIGN_MATERIALIZE_WORKFLOW,
            "campaignId": spec.campaign_id,
            "campaignRef": a.campaign_ref,
            "requested": len(values),
            "effects": [
                {"agentId": value.agent_id, "effectId": value.effect_id}
                for value in values
            ],
        }
    elif a.operation == "materialize":
        if not a.agent_id or a.prompt_file or a.turn_request_id or a.resume_id:
            raise ValueError("materialize requires exactly --agent-id")
        materialization = _materialization_for(spec, a.agent_id)
        workflow_id = materialization.request_id
        admission = await _admit_workflow(
            client,
            MATERIALIZE_WORKFLOW,
            MaterializationInput(
                spec_path=str(a.spec.resolve()),
                agent_id=a.agent_id,
                effect_id=materialization.request_id,
                carrier=a.carrier,
            ),
            workflow_id=workflow_id,
            task_queue=a.task_queue,
        )
        out = {
            **admission,
            "workflowType": MATERIALIZE_WORKFLOW,
            "campaignId": spec.campaign_id,
            "agentId": a.agent_id,
            "effectId": materialization.request_id,
        }
    elif a.operation == "pre-effect-retry":
        if not a.agent_id or a.prompt_file or a.turn_request_id or a.resume_id:
            raise ValueError("pre-effect-retry requires exactly --agent-id")
        materialization = _materialization_for(spec, a.agent_id)
        retry_id = str(uuid.uuid7())
        admission = await _admit_workflow(
            client,
            MATERIALIZE_WORKFLOW,
            MaterializationInput(
                spec_path=str(a.spec.resolve()),
                agent_id=a.agent_id,
                effect_id=materialization.request_id,
                carrier=a.carrier,
            ),
            workflow_id=retry_id,
            task_queue=a.task_queue,
        )
        out = {
            **admission,
            "workflowType": MATERIALIZE_WORKFLOW,
            "campaignId": spec.campaign_id,
            "agentId": a.agent_id,
            "effectId": materialization.request_id,
            "retryId": retry_id,
        }
    elif a.operation == "reconcile":
        if not a.agent_id or a.prompt_file or a.turn_request_id or a.resume_id:
            raise ValueError("reconcile requires exactly --agent-id")
        materialization = _materialization_for(spec, a.agent_id)
        # Reconciliation is a repeatable observation of one existing materialization effect, not a new effect.
        # Each observation gets a generic UUIDv7 execution identity while the compiled effect digest remains
        # the stable provider-effect identity being observed.
        observation_id = str(uuid.uuid7())
        workflow_id = observation_id
        admission = await _admit_workflow(
            client,
            AGENT_RECONCILE_WORKFLOW,
            MaterializationInput(
                spec_path=str(a.spec.resolve()),
                agent_id=a.agent_id,
                effect_id=materialization.request_id,
                carrier=a.carrier,
            ),
            workflow_id=workflow_id,
            task_queue=a.task_queue,
        )
        out = {
            **admission,
            "workflowType": AGENT_RECONCILE_WORKFLOW,
            "campaignId": spec.campaign_id,
            "agentId": a.agent_id,
            "effectId": materialization.request_id,
            "observationId": observation_id,
        }
    elif a.operation == "human-resume":
        if not a.agent_id or a.prompt_file or a.turn_request_id or not a.resume_id:
            raise ValueError("human-resume requires --agent-id and --resume-id")
        materialization = _materialization_for(spec, a.agent_id)
        resume_id = a.resume_id
        if not (
            resume_id.startswith("sha256:")
            and len(resume_id) == 71
            and all(ch in "0123456789abcdef" for ch in resume_id[7:])
        ):
            raise ValueError("resumeId must be one full SHA-256 digest")
        handle = client.get_workflow_handle(materialization.request_id)
        update_result = await handle.execute_update(
            HUMAN_RESUME_UPDATE,
            resume_id,
            id=resume_id,
            result_type=dict,
        )
        out = {
            "workflowId": materialization.request_id,
            "workflowType": MATERIALIZE_WORKFLOW,
            "disposition": "updated",
            "campaignId": spec.campaign_id,
            "agentId": a.agent_id,
            "effectId": materialization.request_id,
            "resumeId": resume_id,
            "updateName": HUMAN_RESUME_UPDATE,
            "updateResult": update_result,
        }
    else:
        if not a.agent_id or a.prompt_file is None or not a.turn_request_id or a.resume_id:
            raise ValueError(
                "continue/continue-retry requires --agent-id --prompt-file --turn-request-id"
            )
        _materialization_for(spec, a.agent_id)
        prompt = a.prompt_file.read_text(encoding="utf-8")
        if not prompt or prompt != prompt.strip():
            raise ValueError("continuation prompt must be non-empty and trimmed")
        if len(prompt.encode("utf-8")) > 32768:
            raise ValueError("continuation prompt exceeds 32768 UTF-8 bytes")
        turn_request_id = require_uuid7(a.turn_request_id, "turnRequestId")
        workflow_id = turn_request_id
        value = AgentContinueInput(
            spec_path=str(a.spec.resolve()),
            agent_id=a.agent_id,
            turn_request_id=turn_request_id,
            prompt=prompt,
            campaign_ref=a.campaign_ref,
        )
        if a.operation == "continue-retry":
            admission = await _admit_failed_continue_retry(
                client,
                value,
                logical_workflow_id=turn_request_id,
                task_queue=a.task_queue,
            )
        else:
            admission = await _admit_workflow(
                client,
                AGENT_CONTINUE_WORKFLOW,
                value,
                workflow_id=workflow_id,
                task_queue=a.task_queue,
            )
        out = {
            **admission,
            "workflowType": AGENT_CONTINUE_WORKFLOW,
            "campaignId": spec.campaign_id,
            "agentId": a.agent_id,
            "turnRequestId": turn_request_id,
        }
    print(json.dumps(out, sort_keys=True))


p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--spec", type=Path)
p.add_argument(
    "--operation",
    choices=(
        "campaign-materialize",
        "materialize",
        "pre-effect-retry",
        "reconcile",
        "human-resume",
        "continue",
        "continue-retry",
        "github-merge-wait",
    ),
    default="campaign-materialize",
)
p.add_argument("--agent-id")
p.add_argument(
    "--carrier",
    choices=("browserless", "windows-user-browser"),
    default="browserless",
)
p.add_argument("--campaign-ref")
p.add_argument("--campaign-agent-id", action="append", default=[])
p.add_argument("--prompt-file", type=Path)
p.add_argument("--turn-request-id")
p.add_argument("--resume-id")
p.add_argument("--wait-request-id", help="Stable UUIDv7 of one bounded observation request")
p.add_argument("--pr-number", type=int)
p.add_argument("--head-sha")
p.add_argument("--wait-timeout-seconds", type=int, default=3600)
p.add_argument("--wait-interval-seconds", type=int, default=30)
p.add_argument("--address", default="127.0.0.1:17233")
p.add_argument("--namespace", default="default")
p.add_argument("--task-queue", default="ordivon-agent-automation")
a = p.parse_args()
asyncio.run(run(a))
