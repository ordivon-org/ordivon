"""Digital presence tracer bullet against the existing Harness ToolProgram kernel.

Everything external is simulated: no browser, phone, login, credentials or account
effects are touched. The simulator is a test fixture, not a second execution plane.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from anc_canonical import canonical_digest
from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.ordivon.model import AgentToolDefinition
from ordivon_harness.tool_program import (
    HarnessToolProgram,
    HarnessToolProgramAction,
    HarnessToolProgramStep,
    observation_ref,
)
from ordivon_harness.tool_program_recovery import (
    HarnessToolProgramActionExecutor,
    derive_tool_program_step_id,
    recover_tool_program_action,
)


AGENT = "agent:sim-alice"
ENVIRONMENT = "environment:simulated-reader-1"
ACCOUNT = "account:demo-alice"
TOOLS = tuple(
    AgentToolDefinition(name, "Simulated test-only capability.", {"type": "object"})
    for name in ("sim.observe", "sim.tap", "sim.verify", "sim.checkpoint")
)


class SimulatedEnvironment:
    """File-backed, deliberately tiny fake of a reader's device/profile."""

    catalog_digest = canonical_digest({"simulatedTools": [item.name for item in TOOLS]})

    def __init__(
        self,
        root: Path,
        *,
        noop_tap: bool = False,
        unknown_tap: bool = False,
    ) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.noop_tap = noop_tap
        self.unknown_tap = unknown_tap
        self.calls: list[str] = []
        self.binding = root / "binding.json"
        self.state = root / "device.json"
        self.experience = root / "experience.json"
        if not self.binding.exists():
            self._save(self.binding, {
                "agentId": AGENT,
                "environmentId": ENVIRONMENT,
                "accountRef": ACCOUNT,
            })
        if not self.state.exists():
            self._save(self.state, {"page": "home", "effectIds": []})

    @staticmethod
    def _save(path: Path, value: dict) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _read(path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8"))

    def execute(self, call, *, step_id: str) -> HarnessToolObservation:
        self.calls.append(call.name)
        arguments = call.arguments
        binding = self._read(self.binding)
        identity = (
            arguments.get("agentId") == binding["agentId"]
            and arguments.get("environmentId") == binding["environmentId"]
            and arguments.get("accountRef") == binding["accountRef"]
        )
        if not identity:
            return HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="rejected",
                structured_content={"reason": "binding identity mismatch"},
            )

        state = self._read(self.state)
        status = "observed"
        if call.name == "sim.observe":
            content = {
                "agentId": binding["agentId"],
                "environmentId": binding["environmentId"],
                "accountRef": binding["accountRef"],
                "page": state["page"],
                "stateDigest": canonical_digest(state),
                "visualEvidence": "synthetic-dom-only;not-a-real-screenshot",
            }
        elif call.name == "sim.tap":
            if arguments["target"] != "library":
                status = "rejected"
                content = {"reason": "unsupported simulated action"}
            elif self.unknown_tap:
                status = "unknown"
                content = {"reason": "ambiguous simulated delivery"}
            else:
                # This is an intentionally idempotent *simulated* effect by step_id;
                # actual external sends/taps must never inherit this assumption.
                if not self.noop_tap and step_id not in state["effectIds"]:
                    state["page"] = "library"
                    state["effectIds"].append(step_id)
                    self._save(self.state, state)
                content = {
                    "providerExit": 0,
                    "executionAttempted": True,
                    "effectReceiptRef": f"sim-receipt:{step_id}",
                }
        elif call.name == "sim.verify":
            changed = (
                arguments["beforePage"] == "home"
                and arguments["afterPage"] == "library"
            )
            status = "observed" if changed else "unknown"
            content = {
                "verdict": "PASS" if changed else "FAIL",
                "targetPredicate": "home-to-library-transition",
                "verifiedBy": "synthetic-postaction-state",
            }
        elif call.name == "sim.checkpoint":
            if arguments["verdict"] != "PASS" or arguments["page"] != "library":
                status = "rejected"
                content = {"reason": "semantic verification missing"}
            else:
                experience = {
                    "agentId": binding["agentId"],
                    "environmentId": binding["environmentId"],
                    "accountRef": binding["accountRef"],
                    "lastPage": arguments["page"],
                    "source": "simulated-verified-observation",
                }
                self._save(self.experience, experience)
                content = {
                    "experienceRef": "simulated-experience:alice-reader",
                    "experienceDigest": canonical_digest(experience),
                }
        else:
            raise AssertionError(f"Unadmitted simulator Tool: {call.name}")

        return HarnessToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status=status,
            structured_content=content,
        )


def program() -> HarnessToolProgramAction:
    common = {"agentId": AGENT, "environmentId": ENVIRONMENT, "accountRef": ACCOUNT}
    return HarnessToolProgramAction(
        action_call_id="action:simulated-reader-v1",
        program=HarnessToolProgram(
            steps=(
                HarnessToolProgramStep("before", "sim.observe", common),
                HarnessToolProgramStep("tap", "sim.tap", {**common, "target": "library"}),
                HarnessToolProgramStep("after", "sim.observe", common),
                HarnessToolProgramStep(
                    "verify",
                    "sim.verify",
                    {
                        **common,
                        "beforePage": observation_ref("before", "page"),
                        "afterPage": observation_ref("after", "page"),
                    },
                ),
                HarnessToolProgramStep(
                    "checkpoint",
                    "sim.checkpoint",
                    {
                        **common,
                        "page": observation_ref("after", "page"),
                        "verdict": observation_ref("verify", "verdict"),
                    },
                ),
            ),
            outputs={
                "verified": observation_ref("verify", "verdict"),
                "lastPage": observation_ref("after", "page"),
                "experienceRef": observation_ref("checkpoint", "experienceRef"),
            },
        ),
    )


def next_observation(action, prefix, device):
    projection = recover_tool_program_action(action, prefix)
    assert projection.next_call is not None
    call = projection.next_call
    step_id = derive_tool_program_step_id(action, len(prefix), step_prefix="simulated-life")
    return device.execute(call, step_id=step_id)


def save_observation_prefix(path: Path, observations: tuple[HarnessToolObservation, ...]) -> None:
    rows = [item.to_dict() for item in observations]
    path.write_text(
        json.dumps({"observations": rows, "digest": canonical_digest(rows)}),
        encoding="utf-8",
    )


def load_observation_prefix(path: Path) -> tuple[HarnessToolObservation, ...]:
    envelope = json.loads(path.read_text(encoding="utf-8"))
    if set(envelope) != {"observations", "digest"}:
        raise ValueError("simulation checkpoint envelope fields differ")
    if canonical_digest(envelope["observations"]) != envelope["digest"]:
        raise ValueError("simulation checkpoint digest mismatch")
    return tuple(HarnessToolObservation.from_dict(row) for row in envelope["observations"])


def test_simulated_full_journey_and_agent_restart(tmp_path: Path) -> None:
    """Recover *exactly* after a delivered tap, without tapping again."""
    device = SimulatedEnvironment(tmp_path)
    action = program()
    prefix = (next_observation(action, (), device),)
    prefix += (next_observation(action, prefix, device),)
    assert device._read(device.state)["page"] == "library"
    checkpoint = tmp_path / "durable-tool-observations.json"
    save_observation_prefix(checkpoint, prefix)

    # A simulated process restart: throw away all in-memory Agent/Bridge objects.
    del device, action, prefix
    device = SimulatedEnvironment(tmp_path)
    action = HarnessToolProgramAction.from_dict(program().to_dict())
    prefix = load_observation_prefix(checkpoint)
    resumed = recover_tool_program_action(action, prefix)
    assert resumed.next_call is not None
    assert resumed.next_call.name == "sim.observe"
    while not resumed.terminal:
        prefix += (next_observation(action, prefix, device),)
        resumed = recover_tool_program_action(action, prefix)
    assert resumed.terminal_result is not None
    assert resumed.terminal_result.status == "completed"
    assert resumed.terminal_result.output == {
        "verified": "PASS",
        "lastPage": "library",
        "experienceRef": "simulated-experience:alice-reader",
    }
    assert "sim.tap" not in device.calls
    assert device._read(device.state)["effectIds"] and len(device._read(device.state)["effectIds"]) == 1
    assert device._read(device.experience)["accountRef"] == ACCOUNT
    assert SimulatedEnvironment(tmp_path)._read(device.experience)["lastPage"] == "library"


def test_fake_provider_success_does_not_promote_experience(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path, noop_tap=True)
    result = HarnessToolProgramActionExecutor(device, TOOLS).execute(
        program(), remaining_tool_calls=5, step_prefix="simulated-life"
    )
    assert result.status == "unknown"
    assert len(result.observations) == 4
    assert result.observations[1].structured_content["providerExit"] == 0
    assert result.observations[-1].structured_content["verdict"] == "FAIL"
    assert not device.experience.exists()
    assert "sim.checkpoint" not in device.calls


def test_unknown_delivery_does_not_repeat_tap_or_continue(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path, unknown_tap=True)
    action = program()
    prefix = (next_observation(action, (), device),)
    prefix += (next_observation(action, prefix, device),)
    result = recover_tool_program_action(action, prefix)
    assert result.terminal
    assert result.terminal_result is not None
    assert result.terminal_result.status == "unknown"
    assert device.calls.count("sim.tap") == 1
    assert "sim.verify" not in device.calls
    assert not device.experience.exists()
    with pytest.raises(ValueError, match="terminal inner outcome"):
        recover_tool_program_action(
            action,
            prefix + (next_observation(action, (prefix[0],), device),),
        )


def test_identity_swap_fails_closed_before_any_effect(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path)
    action = program()
    prefix = (next_observation(action, (), device),)
    swapped = device._read(device.binding)
    swapped["accountRef"] = "account:demo-bob"
    device._save(device.binding, swapped)
    prefix += (next_observation(action, prefix, device),)
    state = recover_tool_program_action(action, prefix)
    assert state.terminal
    assert state.terminal_result is not None
    assert state.terminal_result.status == "rejected"
    assert device._read(device.state)["page"] == "home"
    assert not device.experience.exists()


def test_durable_observation_identity_forgery_is_rejected(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path)
    action = program()
    observation = next_observation(action, (), device)
    altered = observation.to_dict()
    altered["toolCallId"] = "tool-call:forged"
    with pytest.raises(ValueError, match="differs from derived inner Tool Call"):
        recover_tool_program_action(action, (HarnessToolObservation.from_dict(altered),))


def test_unadmitted_effect_is_blocked_before_dispatch(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path)
    with pytest.raises(ValueError, match="not admitted on the exact turn"):
        HarnessToolProgramActionExecutor(device, (TOOLS[0],)).execute(
            program(), remaining_tool_calls=5, step_prefix="simulated-life"
        )
    assert device.calls == []


def test_checkpoint_digest_rejects_tampered_observation(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path)
    action = program()
    prefix = (next_observation(action, (), device),)
    path = tmp_path / "checkpoint.json"
    save_observation_prefix(path, prefix)
    content = json.loads(path.read_text(encoding="utf-8"))
    content["observations"][0]["structuredContent"]["page"] = "library"
    path.write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(ValueError, match="checkpoint digest mismatch"):
        load_observation_prefix(path)


def test_account_swap_after_verification_cannot_checkpoint(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path)
    action = program()
    prefix: tuple[HarnessToolObservation, ...] = ()
    for _ in range(4):
        prefix += (next_observation(action, prefix, device),)
    assert prefix[-1].structured_content["verdict"] == "PASS"
    bound = device._read(device.binding)
    bound["accountRef"] = "account:demo-bob"
    device._save(device.binding, bound)
    prefix += (next_observation(action, prefix, device),)
    recovery = recover_tool_program_action(action, prefix)
    assert recovery.terminal_result is not None
    assert recovery.terminal_result.status == "rejected"
    assert not device.experience.exists()


def test_exact_simulated_effect_retry_is_idempotent(tmp_path: Path) -> None:
    device = SimulatedEnvironment(tmp_path)
    action = program()
    first = (next_observation(action, (), device),)
    projection = recover_tool_program_action(action, first)
    assert projection.next_call is not None
    call = projection.next_call
    step_id = derive_tool_program_step_id(action, 1, step_prefix="simulated-life")
    a = device.execute(call, step_id=step_id)
    b = device.execute(call, step_id=step_id)
    assert a.structured_content == b.structured_content
    assert device._read(device.state)["effectIds"] == [step_id]
