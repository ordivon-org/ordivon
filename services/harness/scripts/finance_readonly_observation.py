#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from runtime_reattachment import (
    LossMode, ReattachmentError, RuntimeClient, SubmissionRef, original, submit_once,
)
from runtime_stdout import (
    PagePolicy, PinnedStdout, StdoutEvidenceError, StdoutGoal, StdoutRef,
    _OWNER_STDOUT_LIMIT_BYTES, _complete_owner_stdout, resume_stdout,
)

REVISION = "finance-readonly-observation-v2"


@dataclass(frozen=True, slots=True)
class OwnerCall:
    owner: str
    operation: str
    runtime_job_id: str
    runtime_attempt_id: str | None
    runtime_status: str
    envelope: dict[str, Any]
    stdout: StdoutRef | None = None
    submission: SubmissionRef | None = None


def _unique_fields(entries: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(entries)
    if len(obj) != len(entries):
        raise ValueError("duplicate submission field")
    return obj


def resume_cli(args: argparse.Namespace, policy: PagePolicy) -> int:
    try:
        if len(args.resume_stdout) > 8192:
            raise ValueError("oversized submission")
        submission = SubmissionRef.parse(json.loads(args.resume_stdout, object_pairs_hook=_unique_fields))
    except (ValueError, RecursionError):
        print(json.dumps({"kind": "ordivon.harness.invalid-submission", "field": "submission"}), file=sys.stderr)
        return 2
    client = _runtime_client(Path(args.runtime_scripts), Path(args.runtime_environment_file), args.runtime_endpoint)
    try:
        checked = resume_stdout(client, submission, policy)
    except (ReattachmentError, StdoutEvidenceError) as error:
        print(json.dumps(error.as_dict(), sort_keys=True), file=sys.stderr)
        return 2
    if not isinstance(checked.ref, PinnedStdout):
        raise RuntimeError("unbound stdout")
    print(json.dumps({
        "schemaVersion": 1, "kind": "ordivon.harness.verified-stdout",
        "submission": submission.as_dict(), "attemptId": checked.ref.attempt_id,
        "executionDisposition": checked.ref.outcome, "stdoutEvidence": checked.ref.evidence(),
        "submissionReplayed": False, "semanticCompletionEvaluated": False,
    }, sort_keys=True))
    return 0


def _domain_exec(
    client: RuntimeClient,
    *,
    owner: str,
    workspace_id: str,
    script: str,
    operation: str,
    arguments: dict[str, Any],
    client_request_id: str,
    env: dict[str, str] | None = None,
    page_policy: PagePolicy = PagePolicy(),
    on_response_loss: LossMode = "lookup",
) -> OwnerCall:
    result = submit_once(
        client,
        {
            "clientRequestId": client_request_id,
            "execution": {
                "workspaceId": workspace_id,
                "cwdRelative": ".",
                "executable": "/usr/bin/node",
                "args": [
                    script,
                    "call",
                    "--operation",
                    operation,
                    "--arguments-json",
                    json.dumps(arguments, sort_keys=True, separators=(",", ":")),
                ],
                "env": dict(env or {}),
                "timeoutMs": 30000,
                "stdoutLimitBytes": _OWNER_STDOUT_LIMIT_BYTES,
                "stderrLimitBytes": 16384,
            },
            "waitMs": 30000,
            "stdoutTailBytes": 65536,
            "stderrTailBytes": 16384,
        },
        owner=owner, operation=operation, on_response_loss=on_response_loss,
    )
    submission = original(workspace_id, client_request_id, result)
    try:
        stdout = _complete_owner_stdout(client, result, owner=owner, operation=operation, policy=page_policy)
    except StdoutEvidenceError as error:
        error.submission = submission
        raise
    try:
        envelope = json.loads(stdout.text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{owner} {operation} emitted non-JSON owner stdout") from error
    if not isinstance(envelope, dict):
        raise TypeError(f"{owner} {operation} owner envelope must be an object")
    if result["status"] == "failed" and envelope.get("ok") is not False:
        raise StdoutEvidenceError(owner, operation, "status", "MISMATCH")
    if envelope.get("operation") != operation:
        raise RuntimeError(f"{owner} {operation} owner envelope differs")
    return OwnerCall(
        owner=owner,
        operation=operation,
        runtime_job_id=stdout.ref.job_id,
        runtime_attempt_id=stdout.ref.attempt_id,
        runtime_status=result["status"],
        envelope=envelope,
        stdout=stdout.ref,
        submission=submission,
    )


def _finance_env(state_root: str, app_python: str | None) -> dict[str, str]:
    root = Path(state_root)
    env = {
        "ORDIVON_FINANCE_STATE_ROOT": str(root),
        "ORDIVON_FINANCE_STATE_DB": str(root / "control" / "finance.db"),
    }
    if app_python is not None:
        env["ORDIVON_FINANCE_APP_PYTHON"] = app_python
    return env


def _prepare_finance_project_environment(
    client: RuntimeClient,
    *,
    finance_workspace_id: str,
    client_request_id: str,
    on_response_loss: LossMode = "lookup",
) -> dict[str, Any]:
    """Realize the Finance Python lockfile from the already-local uv cache only.

    This is deterministic application plumbing for the current context/observe
    composition path, not a full-repository dependency install, an Agent Tool,
    or package-acquisition authority. `--locked --offline` fails closed instead
    of consulting the network or rewriting the lockfile.
    """
    result = submit_once(
        client,
        {
            "clientRequestId": client_request_id,
            "execution": {
                "workspaceId": finance_workspace_id,
                "cwdRelative": ".",
                "executable": "/bin/bash",
                "args": [
                    "-c",
                    'set -euo pipefail; selected=$(mise which uv); '
                    '[[ "$selected" = /* && -x "$selected" ]] || exit 69; '
                    'exec "$selected" sync --locked --offline',
                ],
                "env": {
                    "MISE_OFFLINE": "1",
                    "MISE_AUTO_INSTALL": "false",
                    "UV_OFFLINE": "1",
                },
                "timeoutMs": 30000,
                "stdoutLimitBytes": 65536,
                "stderrLimitBytes": 65536,
            },
            "waitMs": 30000,
            "stdoutTailBytes": 16384,
            "stderrTailBytes": 16384,
        },
        owner="ordivon-finance", operation="finance.project.prepare", on_response_loss=on_response_loss,
    )
    submission = original(finance_workspace_id, client_request_id, result)
    goal = StdoutGoal("ordivon-finance", "finance.project.prepare")
    try:
        job, attempt = goal.terminal_attempt(result)
        goal.require(result["status"] == "succeeded", "status", "REJECTED")
    except StdoutEvidenceError as error:
        error.submission = submission
        raise
    return {
        **({"submission": submission.as_dict()} if submission else {}),
        "schemaVersion": 1,
        "kind": "ordivon.first-interface.project-environment-preparation",
        "owner": "ordivon-finance",
        "workspaceId": finance_workspace_id,
        "mode": "finance-python-lock-offline",
        "provider": "mise:selected-owner-uv",
        "args": ["sync", "--locked", "--offline"],
        "runtimeJobId": job,
        "runtimeAttemptId": attempt,
        "networkAcquisitionAllowed": False,
        "lockfileMutationAllowed": False,
        "agentToolAuthorityGranted": False,
    }

def _owner_error_code(call: OwnerCall) -> str | None:
    if call.envelope.get("ok") is not False:
        return None
    if call.owner == "ordivon-finance":
        if (
            call.envelope.get("kind") != "ordivon.finance.runtime-domain-error"
            or call.envelope.get("externalFinancialWriteAttempted") is not False
        ):
            raise RuntimeError("Finance owner error violated its fail-closed contract")
    error = call.envelope.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    return str(code) if isinstance(code, str) and code else None


def _validate_finance_observation(call: OwnerCall) -> None:
    if call.owner != "ordivon-finance" or call.operation != "finance.observe":
        raise RuntimeError("Finance observation owner/operation binding differs")
    if (
        type(call.envelope.get("schemaVersion")) is not int
        or call.envelope.get("schemaVersion") != 1
        or call.envelope.get("kind") != "ordivon.finance.runtime-domain-result"
        or call.envelope.get("domain") != "finance"
        or call.envelope.get("operation") != "finance.observe"
        or call.envelope.get("ok") is not True
    ):
        raise RuntimeError("Finance observation owner envelope differs")
    effect = call.envelope.get("effectContract")
    if not isinstance(effect, dict):
        raise TypeError("Finance observation omitted effect contract")
    for key, value in {
        "schemaVersion": 1,
        "kind": "ordivon.semantic-effect-contract",
        "owner": "ordivon-finance",
        "effectClass": "CANONICAL_OBSERVATION",
        "credentialAccess": "read",
        "environmentMutation": False,
        "externalWorldRead": True,
        "externalFinancialWrite": False,
        "financialSubmission": False,
        "authorityMutation": False,
    }.items():
        if type(effect.get(key)) is not type(value) or effect[key] != value:
            raise RuntimeError(f"Finance observation violated {key}={value!r}")


def run_finance_readonly_observation(
    client: RuntimeClient,
    *,
    finance_workspace_id: str,
    finance_state_root: str,
    finance_app_python: str | None,
    request_prefix: str,
    page_policy: PagePolicy = PagePolicy(),
    on_response_loss: LossMode = "lookup",
    initial_finance_envelope: dict[str, Any] | None = None,
    initial_finance_runtime_job_id: str | None = None,
) -> dict[str, Any]:
    calls: list[OwnerCall] = []
    env = _finance_env(finance_state_root, finance_app_python)

    if initial_finance_envelope is None:
        finance = _domain_exec(
            client,
            owner="ordivon-finance",
            workspace_id=finance_workspace_id,
            script="scripts/finance-domain.mjs",
            operation="finance.observe",
            arguments={},
            client_request_id=f"{request_prefix}-finance-observe",
            env=env,
            page_policy=page_policy,
            on_response_loss=on_response_loss,
        )
    else:
        if initial_finance_runtime_job_id is None:
            raise ValueError("captured Finance standing requires its Runtime Job identity")
        finance = OwnerCall(
            owner="ordivon-finance",
            operation="finance.observe",
            runtime_job_id=initial_finance_runtime_job_id,
            runtime_attempt_id=None,
            runtime_status="captured",
            envelope=dict(initial_finance_envelope),
        )
    calls.append(finance)
    error_code = _owner_error_code(finance)
    if error_code is None:
        _validate_finance_observation(finance)
        return _receipt("completed", calls, finance)
    if error_code == "EGRESS_NOT_CURRENT":
        # Network currentness is Finance-owned. The former Workstation scoped-egress
        # observation could not repair this condition and is deliberately not consulted.
        return _receipt("blocked_network_authority", calls, finance)
    return _receipt("blocked_owner_error", calls, finance)


def _receipt(
    status: str,
    calls: list[OwnerCall],
    terminal: OwnerCall,
) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.finance-readonly-observation-receipt",
        "revision": REVISION,
        "status": status,
        "ownerCalls": [
            {
                **({"submission": call.submission.as_dict()} if call.submission else {}),
                "owner": call.owner,
                "operation": call.operation,
                "runtimeJobId": call.runtime_job_id,
                "runtimeAttemptId": call.runtime_attempt_id,
                "runtimeStatus": call.runtime_status,
                "stdoutEvidence": (
                    call.stdout.evidence() if call.stdout else {"kind": "captured"}
                ),
                "ownerOk": call.envelope.get("ok"),
                "ownerErrorCode": _owner_error_code(call),
            }
            for call in calls
        ],
        "terminalOwner": terminal.owner,
        "terminalOperation": terminal.operation,
        "invariants": {
            "environmentMutationAttempted": False,
            "externalFinancialWriteAttempted": False,
            "runtimeSemanticCompletionClaimed": False,
            "workstationNetworkAuthorityConsulted": False,
        },
    }


def _runtime_client(runtime_scripts: Path, environment_file: Path, endpoint: str) -> RuntimeClient:
    probe = runtime_scripts / "mcp_probe.py"
    spec = importlib.util.spec_from_file_location("ordivon_runtime_mcp_probe", probe)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load Runtime MCP client from {probe}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    environment = module.load_environment_file(environment_file)
    token = module.load_bearer_token(environment)
    return module.connect_compatible(
        endpoint,
        token,
        client_name="ordivon-first-interface-finance-readonly-observation",
        timeout=10.0,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--finance-workspace")
    parser.add_argument("--finance-state-root")
    parser.add_argument(
        "--finance-app-python",
        help="expert override for an already-admitted Finance interpreter; default prepares and uses the exact Finance Workspace .venv",
    )
    intent = parser.add_mutually_exclusive_group(required=True)
    intent.add_argument("--request-prefix")
    intent.add_argument("--resume-stdout")
    parser.add_argument("--on-response-loss", choices=("lookup", "stop"), default="lookup")
    parser.add_argument("--initial-finance-envelope", type=Path)
    parser.add_argument("--initial-finance-runtime-job-id")
    parser.add_argument("--runtime-endpoint", default="http://127.0.0.1:8897/mcp")
    parser.add_argument(
        "--runtime-environment-file", default="/etc/ordivon/ordivon-runtime.env"
    )
    parser.add_argument(
        "--runtime-scripts", default="/usr/local/libexec/ordivon"
    )
    PagePolicy.add_arguments(parser)
    args = parser.parse_args()
    try:
        policy = PagePolicy.from_args(args)
    except ValueError as error:
        parser.error(str(error))
    if args.resume_stdout is not None:
        return resume_cli(args, policy)
    if policy.max_reattachments:
        parser.error("--stdout-max-reattachments requires --resume-stdout")
    if not (args.finance_workspace and args.finance_state_root):
        parser.error("missing application binding")
    client = _runtime_client(
        Path(args.runtime_scripts), Path(args.runtime_environment_file), args.runtime_endpoint
    )
    initial_finance_envelope = None
    if args.initial_finance_envelope is not None:
        initial_finance_envelope = json.loads(
            args.initial_finance_envelope.read_text(encoding="utf-8")
        )
        if not isinstance(initial_finance_envelope, dict):
            raise TypeError("captured Finance standing must be one JSON object")
    project_environment = None
    if args.finance_app_python is None:
        project_environment = _prepare_finance_project_environment(
            client,
            finance_workspace_id=args.finance_workspace,
            client_request_id=f"{args.request_prefix}-finance-project-environment",
            on_response_loss=args.on_response_loss,
        )
    receipt = run_finance_readonly_observation(
        client,
        finance_workspace_id=args.finance_workspace,
        finance_state_root=args.finance_state_root,
        finance_app_python=args.finance_app_python,
        request_prefix=args.request_prefix,
        page_policy=policy,
        on_response_loss=args.on_response_loss,
        initial_finance_envelope=initial_finance_envelope,
        initial_finance_runtime_job_id=args.initial_finance_runtime_job_id,
    )
    if project_environment is not None:
        receipt["projectEnvironmentPreparation"] = project_environment
    print(json.dumps(receipt, indent=2, sort_keys=True))
    return 0 if receipt["status"] == "completed" else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ReattachmentError, StdoutEvidenceError) as error:
        print(json.dumps(error.as_dict(), sort_keys=True), file=sys.stderr)
        raise SystemExit(2) from None
