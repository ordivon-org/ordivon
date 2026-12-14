"""Pure restoration and evidence helpers for durable Harness Tool batches."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from anc_canonical import JsonValue, canonical_digest

from ..agent_tool_observation import HarnessToolObservation
from ..protocol import HarnessToolStepIntent
from .model import AgentToolCall
from .run_contract import RunBudget


@dataclass(frozen=True, slots=True)
class _RecoveredToolBatch:
    intent: HarnessToolStepIntent
    calls: tuple[AgentToolCall, ...]
    pending_calls: tuple[AgentToolCall, ...]
    prior_observations: tuple[HarnessToolObservation, ...]
    active_call: AgentToolCall

def _observation_evidence_signature(observation: HarnessToolObservation) -> str:
    value: dict[str, JsonValue] = {
        "toolName": observation.tool_name,
        "status": observation.status,
        "structuredContent": observation.to_dict()["structuredContent"],
        "artifactRefs": [item.to_dict() for item in observation.artifact_refs],
    }
    # Two physical Jobs can report identical content. Bind the existing
    # native identity before using evidence equality as a progress signal.
    if observation.runtime_job_ref is not None:
        value["runtimeJobRef"] = observation.runtime_job_ref
    return canonical_digest(value)


def _progress_observations(
    observations: tuple[HarnessToolObservation, ...],
    retained_signatures: set[str],
) -> tuple[HarnessToolObservation, ...]:
    """Project progress only; the original Tool journal remains intact.

    A reconciled observation of an already known native Job, with exact
    identical evidence, is not a new action. Opaque actions and changed
    receipts retain their original semantics. Search has its own subsumption.
    """
    seen = set(retained_signatures)
    result = []
    for observation in observations:
        if observation.status == "observed" and observation.tool_name != "search_workspace":
            signature = _observation_evidence_signature(observation)
            if (
                observation.reconciled
                and observation.runtime_job_ref is not None
                and signature in seen
            ):
                continue
            seen.add(signature)
        result.append(observation)
    return tuple(result)


def _counts_observed_activity(observation: HarnessToolObservation) -> bool:
    """A committed command failure is evidence, not affirmative action progress.

    Do not infer absence of physical effects. Only the authenticated Runtime
    terminal contract can establish this negative progress classification.
    """
    if observation.status != "observed":
        return False
    if observation.tool_name not in {"run_check", "run_in_workspace"}:
        return True
    content = observation.to_dict()["structuredContent"]
    assert isinstance(content, dict)
    return not (
        observation.runtime_job_ref is not None
        and content.get("jobId") == observation.runtime_job_ref
        and content.get("executionTerminal") is True
        and content.get("executionDisposition") in ("failed", "timed_out")
        and content.get("deliveryDisposition") == "committed"
        and content.get("recoveryRequired") is False
        and content.get("resultAvailable") is True
    )


@dataclass(frozen=True, slots=True)
class _TurnEvidenceTransition:
    """Local observation state after one turn; no external effects."""

    observation_only: bool
    action_progress: bool
    new_evidence: bool
    evidence_signatures: set[str]
    search_evidence: dict[tuple[str, str], set[str]]


def _advance_turn_evidence(
    calls: tuple[AgentToolCall, ...],
    turn_observations: tuple[HarnessToolObservation, ...],
    observation_only_tool_names: frozenset[str],
    evidence_signatures: set[str],
    search_evidence: dict[tuple[str, str], set[str]],
) -> _TurnEvidenceTransition:
    """Evaluate evidence without mutating caller state or emitting effects.

    The Loop retains ownership of counters, trace emission and Provider/Tool
    admission. Search-subsumption and status distinctions stay identical to
    the original inline decision.
    """
    evidence_signatures = set(evidence_signatures)
    search_evidence = {
        key: set(values) for key, values in search_evidence.items()
    }
    turn_observations = _progress_observations(turn_observations, evidence_signatures)
    observed_tool_names = {
        observation.tool_name
        for observation in turn_observations
        if _counts_observed_activity(observation)
    }
    observation_only = bool(
        observed_tool_names
    ) and observed_tool_names.issubset(observation_only_tool_names)
    action_progress = bool(
        observed_tool_names - observation_only_tool_names
    )
    calls_by_id = {call.tool_call_id: call for call in calls}
    new_evidence = False
    for observation in turn_observations:
        if _retain_observation_evidence(
            observation, calls_by_id.get(observation.tool_call_id),
            evidence_signatures, search_evidence,
        ):
            new_evidence = True
    return _TurnEvidenceTransition(
        observation_only=observation_only,
        action_progress=action_progress,
        new_evidence=new_evidence,
        evidence_signatures=evidence_signatures,
        search_evidence=search_evidence,
    )


def _retain_observation_evidence(
    observation: HarnessToolObservation,
    call: AgentToolCall | None,
    signatures: set[str],
    search: dict[tuple[str, str], set[str]],
) -> bool:
    """Fold admitted evidence into a local Run projection, not domain truth.

    Both live and restored Runs use the same fold. Physical receipts remain
    in the original journal; only the read-only search projection can
    quotient transport identity under its exact observation contract.
    """
    if observation.status != "observed":
        return False
    if observation.tool_name == "search_workspace" and call is not None:
        novel = False
        for (query, path), matches in _search_evidence(call, observation):
            if not any(
                matches.issubset(retained)
                for (old_query, old_path), retained in search.items()
                if old_query == query and _path_subsumes(old_path, path)
            ):
                novel = True
            search.setdefault((query, path), set()).update(matches)
        return novel
    signature = _observation_evidence_signature(observation)
    novel = signature not in signatures
    signatures.add(signature)
    return novel


def _restore_evidence(
    observations: list[HarnessToolObservation],
    calls: dict[str, AgentToolCall],
    *,
    exclude_call_ids: frozenset[str] | set[str] = frozenset(),
) -> tuple[set[str], dict[tuple[str, str], set[str]]]:
    signatures: set[str] = set()
    search: dict[tuple[str, str], set[str]] = {}
    for observation in observations:
        if observation.tool_call_id not in exclude_call_ids:
            _retain_observation_evidence(
                observation, calls.get(observation.tool_call_id), signatures, search,
            )
    return signatures, search


@dataclass(frozen=True, slots=True)
class _TurnProgressDecision:
    """Side-effect-free Run progress and observation-gate decision."""

    evidence: _TurnEvidenceTransition
    observation_only_turns: int
    no_progress_turns: int
    gate_reason: str | None


def _decide_turn_progress(
    calls: tuple[AgentToolCall, ...],
    turn_observations: tuple[HarnessToolObservation, ...],
    observation_only_tool_names: frozenset[str],
    evidence_signatures: set[str],
    search_evidence: dict[tuple[str, str], set[str]],
    *,
    prior_observation_only_turns: int,
    prior_no_progress_turns: int,
    budget: RunBudget,
) -> _TurnProgressDecision:
    """Derive progress from immutable inputs; Loop alone applies the decision."""
    import os
    binary = os.environ.get("ORDIVON_HARNESS_NATIVE_PROGRESS_BIN")
    if binary is not None:
        return _native_turn_progress(
            binary, calls, turn_observations, observation_only_tool_names,
            evidence_signatures, search_evidence,
            prior_observation_only_turns, prior_no_progress_turns, budget,
        )
    evidence = _advance_turn_evidence(
        calls,
        turn_observations,
        observation_only_tool_names,
        evidence_signatures,
        search_evidence,
    )
    observation_only_turns = (
        prior_observation_only_turns + 1 if evidence.observation_only else 0
    )
    no_progress_turns = (
        0
        if evidence.action_progress or evidence.new_evidence
        else prior_no_progress_turns + 1
    )
    return _TurnProgressDecision(
        evidence=evidence,
        observation_only_turns=observation_only_turns,
        no_progress_turns=no_progress_turns,
        gate_reason=budget.observation_gate_reason(
            no_progress_turns=no_progress_turns,
            observation_only_turns=observation_only_turns,
        ),
    )


def _native_turn_progress(
    binary, calls, observations, names, signatures, search,
    prior_observation, prior_no_progress, budget,
) -> _TurnProgressDecision:
    """Project source evidence identities, then let Rust own the pure transition.

    This temporary selected transport never dispatches a Tool or retries via
    Python on native failure. Canonical evidence identity remains source-owned.
    """
    import json
    from pathlib import Path
    import subprocess

    if not Path(binary).is_absolute():
        raise RuntimeError("selected native turn progress unavailable: absolute executable required")

    def units(entries):
        return [{"query": q, "path": p, "matches": sorted(matches)}
                for (q, p), matches in sorted(entries)]

    calls_by_id = {call.tool_call_id: call for call in calls}
    projected = []
    for observation in _progress_observations(observations, signatures):
        if observation.status != "observed":
            continue
        call = calls_by_id.get(observation.tool_call_id)
        search_units = (
            units(_search_evidence(call, observation))
            if observation.tool_name == "search_workspace" and call is not None
            else None
        )
        projected.append({
            "name": observation.tool_name, "status": observation.status,
            "countsActivity": _counts_observed_activity(observation),
            "signature": _observation_evidence_signature(observation),
            "searchUnits": search_units,
        })
    request = {
        "signatures": sorted(signatures), "search": units(search.items()),
        "observations": projected, "observationOnlyNames": sorted(names),
        "observationOnlyTurns": prior_observation, "noProgressTurns": prior_no_progress,
        "maxObservationOnlyTurns": budget.max_observation_only_turns,
        "maxNoProgressTurns": budget.max_no_progress_turns,
    }
    try:
        result = subprocess.run(
            [binary, "--turn-progress"], input=json.dumps(request, ensure_ascii=True),
            text=True, capture_output=True, timeout=5, check=True, env={},
        )
        payload = json.loads(result.stdout)
        if payload.get("ok") is not True:
            raise ValueError("native progress unqualified")
        value = payload["value"]
        flags = [value[k] for k in ("observationOnly", "actionProgress", "newEvidence")]
        counts = [value[k] for k in ("observationOnlyTurns", "noProgressTurns")]
        if any(type(x) is not bool for x in flags) or any(type(x) is not int or x < 0 for x in counts):
            raise ValueError("invalid native progress decision")
        gate = value["gateReason"]
        if gate is not None and not isinstance(gate, str):
            raise ValueError("invalid native gate")
        evidence = _TurnEvidenceTransition(
            *flags, set(value["signatures"]),
            {(u["query"], u["path"]): set(u["matches"]) for u in value["search"]},
        )
        return _TurnProgressDecision(evidence, *counts, gate)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise RuntimeError("selected native turn progress unavailable or unqualified") from exc


def _retained_tool_calls(
    messages: list[dict[str, JsonValue]],
) -> dict[str, AgentToolCall]:
    retained: dict[str, AgentToolCall] = {}
    for message in messages:
        raw_calls = message.get("toolCalls")
        if not isinstance(raw_calls, list):
            continue
        for raw_call in raw_calls:
            if not isinstance(raw_call, dict):
                continue
            tool_call_id = raw_call.get("toolCallId")
            name = raw_call.get("name")
            arguments = raw_call.get("arguments")
            if (
                not isinstance(tool_call_id, str)
                or not isinstance(name, str)
                or not isinstance(arguments, dict)
            ):
                continue
            try:
                retained[tool_call_id] = AgentToolCall(
                    tool_call_id,
                    name,
                    dict(arguments),
                )
            except (TypeError, ValueError):
                continue
    return retained

def _recover_tool_batch(
    messages: list[dict[str, JsonValue]],
    observations: list[HarnessToolObservation],
    seen_tool_call_ids: set[str],
    intent: HarnessToolStepIntent,
) -> _RecoveredToolBatch:
    batches: list[tuple[AgentToolCall, ...]] = []
    all_call_ids: set[str] = set()
    for message in messages:
        raw_calls = message.get("toolCalls")
        if raw_calls is None:
            continue
        if (
            message.get("role") != "assistant"
            or not isinstance(raw_calls, list)
            or not raw_calls
            or any(not isinstance(item, dict) for item in raw_calls)
        ):
            raise ValueError("durable Tool batch message is invalid")
        calls = tuple(
            AgentToolCall.from_dict(dict(item))
            for item in raw_calls
            if isinstance(item, dict)
        )
        call_ids = [call.tool_call_id for call in calls]
        if (
            len(call_ids) != len(set(call_ids))
            or any(call_id in all_call_ids for call_id in call_ids)
        ):
            raise ValueError("durable Tool batch repeats a Tool Call identity")
        all_call_ids.update(call_ids)
        if intent.tool_call_id in call_ids:
            batches.append(calls)
    if len(batches) != 1:
        raise ValueError(
            "active Tool Step must identify exactly one durable assistant batch"
        )
    calls = batches[0]
    active_index = next(
        index
        for index, call in enumerate(calls)
        if call.tool_call_id == intent.tool_call_id
    )
    active_call = calls[active_index]
    if (
        active_call.name != intent.tool_name
        or active_call.digest != intent.tool_call_digest
    ):
        raise ValueError("active Tool Step differs from its durable assistant call")

    prefix = calls[: active_index + 1]
    pending = calls[active_index + 1 :]
    if any(call.tool_call_id not in seen_tool_call_ids for call in prefix) or any(
        call.tool_call_id in seen_tool_call_ids for call in pending
    ):
        raise ValueError("durable Tool batch cursor is not a contiguous seen prefix")

    observations_by_call: dict[str, HarnessToolObservation] = {}
    batch_call_ids = {call.tool_call_id for call in calls}
    for observation in observations:
        if observation.tool_call_id not in batch_call_ids:
            continue
        if observation.tool_call_id in observations_by_call:
            raise ValueError("durable Tool batch repeats a Tool Observation")
        observations_by_call[observation.tool_call_id] = observation
    prior_observations: list[HarnessToolObservation] = []
    for call in calls[:active_index]:
        observation = observations_by_call.get(call.tool_call_id)
        if observation is None or observation.tool_name != call.name:
            raise ValueError(
                "durable Tool batch is missing a preceding Tool Observation"
            )
        if observation.status in {"unknown", "cancel-requested", "cancelled"}:
            raise ValueError(
                "durable Tool batch advanced beyond a terminal Tool Observation"
            )
        prior_observations.append(observation)
    if any(
        call.tool_call_id in observations_by_call
        for call in calls[active_index:]
    ):
        raise ValueError(
            "durable Tool batch state contains an Observation beyond its cursor"
        )
    return _RecoveredToolBatch(
        intent=intent,
        calls=calls,
        pending_calls=pending,
        prior_observations=tuple(prior_observations),
        active_call=active_call,
    )

def _search_outcome_evidence(exit_code: JsonValue, status: JsonValue) -> str:
    # rg exit 0 = matched, 1 = no_hits, >= 2 = execution error.
    # The key already carries the query and path: keep this token independent
    # of those fields so a narrower search can be subsumed by a broader one.
    if type(exit_code) is int and exit_code >= 0:
        meaning = (
            "matched" if exit_code == 0 else "no_hits" if exit_code == 1 else "error"
        )
    else:
        meaning = status if isinstance(status, str) else "unqualified"
    return canonical_digest(
        {"kind": "search-execution-outcome", "meaning": meaning, "exitCode": exit_code}
    )


def _full_search_stdout(
    content: dict[str, JsonValue], runtime_job_ref: str | None,
) -> bool:
    """A verified stdout window, not proof the search or the user's task is complete."""
    attempt = content.get("attemptId")
    start, end, size = (
        content.get(k) for k in ("stdoutOffset", "stdoutNextOffset", "stdoutAvailableBytes")
    )
    if not (
        runtime_job_ref and content.get("jobId") == runtime_job_ref
        and isinstance(attempt, str) and attempt and content.get("executionTerminal") is True
        and type(start) is int and type(end) is int and type(size) is int
        and start == 0 and end == size and size >= 0 and content.get("stdoutEof") is True
        and (content.get("stdoutTruncated") is None or content.get("stdoutTruncated") is False)
    ):
        return False
    artifacts = content.get("artifacts")
    if not isinstance(artifacts, list):
        return False
    stdout = [item for item in artifacts if isinstance(item, dict)
              and item.get("kind") == "stdout" and item.get("attemptId") == attempt]
    if len(stdout) != 1:
        return False
    receipt = stdout[0]
    dropped = receipt.get("droppedBytes")
    if not (receipt.get("truncated") is False and type(receipt.get("retainedBytes")) is int
            and receipt["retainedBytes"] == size
            and (dropped is None or type(dropped) is int and dropped == 0)):
        return False
    value = content.get("stdoutTail", "" if size == 0 else None)
    if not isinstance(value, str):
        return False
    try:
        data = value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return len(data) == size and receipt.get("digest") == "sha256:" + sha256(data).hexdigest()


def _verified_raw_search_evidence(
    call: AgentToolCall,
    observation: HarnessToolObservation,
    content: dict[str, JsonValue],
    relative_path: str,
) -> tuple[tuple[tuple[str, str], set[str]], ...] | None:
    """Quotient a complete, successful native scalar search receipt only."""
    if (
        call.name == observation.tool_name == "search_workspace"
        and call.tool_call_id == observation.tool_call_id
        and call.argument_error is None
        and observation.status == "observed"
        and content.get("executionDisposition") == "succeeded"
        and content.get("deliveryDisposition") == "committed"
        and content.get("recoveryRequired") is False
        and content.get("resultAvailable") is True
        and type(content.get("exitCode")) is int
        and content.get("exitCode") == 0
        and type(content.get("stderrAvailableBytes")) is int
        and content.get("stderrAvailableBytes") == 0
        and content.get("stderrTail", "") == ""
        and _full_search_stdout(content, observation.runtime_job_ref)
    ):
        raw = content.get("stdoutTail", "")
        assert isinstance(raw, str)
        subject = canonical_digest({
            "kind": "native-search-request",
            "arguments": call.arguments,
        })
        evidence = canonical_digest({
            "kind": "native-search-retained-result",
            "stdoutDigest": "sha256:" + sha256(raw.encode("utf-8")).hexdigest(),
            "outcome": _search_outcome_evidence(
                content.get("exitCode"), content.get("executionDisposition"),
            ),
            "deliveryDisposition": content.get("deliveryDisposition"),
            "recoveryRequired": content.get("recoveryRequired"),
        })
        return (((subject, relative_path), {evidence}),)
    return None


def _search_evidence(
    call: AgentToolCall,
    observation: HarnessToolObservation,
) -> tuple[tuple[tuple[str, str], set[str]], ...]:
    content = observation.to_dict()["structuredContent"]
    assert isinstance(content, dict)  # The admitted observation seal is an object.
    coverage = ({canonical_digest({"kind": "full-retained-search-stdout"})}
                if _full_search_stdout(content, observation.runtime_job_ref) else set())
    query = call.arguments.get("query")
    raw_queries = call.arguments.get("queries")
    relative_path = call.arguments.get("relativePath", ".")
    if not isinstance(relative_path, str):
        return (((call.digest, "."), {_observation_evidence_signature(observation)}),)
    if isinstance(query, str) and raw_queries is None:
        raw_matches = content.get("matches")
        if not isinstance(raw_matches, list):
            verified = _verified_raw_search_evidence(call, observation, content, relative_path)
            if verified is not None:
                return verified
        matches = (
            {
                canonical_digest(match)
                for match in raw_matches
                if isinstance(match, dict)
            }
            if isinstance(raw_matches, list)
            else {_observation_evidence_signature(observation)}
        )
        if isinstance(raw_matches, list):
            # Both content and execution outcome are evidence: an rg failure
            # may emit the same partial matches as a successful search.
            matches.add(
                _search_outcome_evidence(
                    content.get("exitCode"),
                    content.get("executionDisposition"),
                )
            )
        return (((query, relative_path), matches | coverage),)
    if (
        isinstance(raw_queries, list)
        and raw_queries
        and all(isinstance(item, str) for item in raw_queries)
    ):
        raw_results = content.get("queryResults")
        if isinstance(raw_results, list) and len(raw_results) == len(raw_queries):
            units: list[tuple[tuple[str, str], set[str]]] = []
            for expected_query, result in zip(raw_queries, raw_results):
                if not isinstance(result, dict) or result.get("query") != expected_query:
                    break
                raw_matches = result.get("matches")
                matches = (
                    {
                        canonical_digest(match)
                        for match in raw_matches
                        if isinstance(match, dict)
                    }
                    if isinstance(raw_matches, list)
                    else {_observation_evidence_signature(observation)}
                )
                # Same outcome identity as a single search; failures with
                # partial matches must not collapse into successful matches.
                matches.add(
                    _search_outcome_evidence(
                        result.get("exitCode"),
                        result.get("status"),
                    )
                )
                units.append(((expected_query, relative_path), matches | coverage))
            if len(units) == len(raw_queries):
                return tuple(units)
    return (((call.digest, relative_path), {_observation_evidence_signature(observation)}),)

def _path_subsumes(parent: str, child: str) -> bool:
    normalized_parent = parent.rstrip("/")
    normalized_child = child.rstrip("/")
    return (
        normalized_parent in {"", "."}
        or normalized_child == normalized_parent
        or normalized_child.startswith(normalized_parent + "/")
    )
