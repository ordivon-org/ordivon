from __future__ import annotations

import unittest

from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.tool_program import (
    HarnessToolProgram,
    HarnessToolProgramAction,
    HarnessToolProgramStep,
    observation_ref,
)
from ordivon_harness.tool_program_recovery import (
    HarnessToolProgramActionExecutor,
    derive_tool_program_inner_call,
    derive_tool_program_step_id,
    recover_tool_program_action,
)

from tests.tool_program_fixtures import Bridge, READ, WRITE, dependent_program


def observed(call, content):
    return HarnessToolObservation(
        tool_call_id=call.tool_call_id,
        tool_name=call.name,
        status="observed",
        structured_content=content,
    )


class ToolProgramRecoveryP2Tests(unittest.TestCase):
    def action(self, suffix: str = "a") -> HarnessToolProgramAction:
        return HarnessToolProgramAction(
            action_call_id=f"program-action:p2:{suffix}",
            program=dependent_program(),
        )

    def test_action_executor_uses_one_validated_snapshot_across_effects(self) -> None:
        action = HarnessToolProgramAction(
            action_call_id="program-action:p2:recovery-snapshot",
            program=HarnessToolProgram(
                steps=(
                    HarnessToolProgramStep("read", "read_value", {"key": "source"}),
                    HarnessToolProgramStep("write", "write_value", {"value": "authorized"}),
                ),
                outputs={"written": observation_ref("write", "written")},
            ),
        )
        original = action.program.digest

        class MutatingBridge(Bridge):
            def execute(self, call, *, step_id):
                observation = super().execute(call, step_id=step_id)
                if call.name == "read_value":
                    action.program.steps[1].arguments["value"] = "tampered"
                    action.program.outputs["invalid"] = observation_ref("missing", "written")
                return observation

        bridge = MutatingBridge()
        result = HarnessToolProgramActionExecutor(bridge, (READ, WRITE)).execute(
            action, remaining_tool_calls=2, step_prefix="recovery-snapshot"
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(bridge.calls[-1][0].arguments["value"], "authorized")
        self.assertEqual(result.program_digest, original)
        self.assertEqual(result.output, {"written": "authorized"})

    def test_public_action_serialization_cannot_mutate_admitted_wire(self) -> None:
        action = self.action("serialized")
        original_digest = action.digest
        wire = action.to_dict()
        wire["program"]["steps"][0]["arguments"]["key"] = "forged"
        self.assertEqual(action.digest, original_digest)
        self.assertEqual(action.to_dict()["program"]["steps"][0]["arguments"]["key"], "source")

    def test_valid_nested_mutation_after_admission_fails_before_tool_effect(self) -> None:
        # A schema-valid mutation still changes physical Tool arguments and
        # the derived idempotency identity, so it must be rejected.
        action = self.action("sealed")
        original_digest = action.digest
        action.program.steps[0].arguments["key"] = "forged"
        self.assertNotEqual(original_digest, action.program.digest)
        bridge = Bridge()
        for operation in (
            lambda: action.digest,
            lambda: action.to_dict(),
            lambda: derive_tool_program_inner_call(action, 0, ()),
            lambda: derive_tool_program_step_id(action, 0, step_prefix="sealed"),
            lambda: recover_tool_program_action(action, ()),
            lambda: HarnessToolProgramActionExecutor(bridge, (READ,)).execute(
                action, remaining_tool_calls=2, step_prefix="sealed"
            ),
        ):
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(ValueError, "changed after admission"):
                    operation()
        self.assertEqual(bridge.calls, [])

    def test_mutation_of_caller_owned_nested_json_is_not_admission_authority(self) -> None:
        params = {"key": {"path": ["original"]}}
        program = HarnessToolProgram(
            steps=(HarnessToolProgramStep("read", "read_value", params),), outputs={}
        )
        action = HarnessToolProgramAction(
            action_call_id="program-action:p2:caller-alias", program=program
        )
        params["key"]["path"].append("forged")
        with self.assertRaisesRegex(ValueError, "changed after admission"):
            recover_tool_program_action(action, ())

    def test_recovery_rejects_invalid_mutated_action_before_next_call(self) -> None:
        action = HarnessToolProgramAction(
            action_call_id="program-action:p2:recovery-validation",
            program=HarnessToolProgram(
                steps=(HarnessToolProgramStep("write", "write_value", {"value": "protected"}),),
                outputs={},
            ),
        )
        action.program.outputs["unsafe"] = observation_ref("missing", "written")
        with self.assertRaisesRegex(ValueError, "changed after admission"):
            recover_tool_program_action(action, ())
        bridge = Bridge()
        with self.assertRaisesRegex(ValueError, "changed after admission"):
            HarnessToolProgramActionExecutor(bridge, (WRITE,)).execute(
                action, remaining_tool_calls=1, step_prefix="recover-before-effect"
            )
        self.assertEqual(bridge.calls, [])

    def test_empty_restart_projection_derives_first_exact_inner_call(self) -> None:
        action = self.action()
        progress = recover_tool_program_action(action, ())
        self.assertFalse(progress.terminal)
        assert progress.next_call is not None
        self.assertEqual(progress.next_call.name, "read_value")
        self.assertEqual(progress.next_call.arguments, {"key": "source"})
        self.assertEqual(progress.action_digest, action.digest)

    def test_observed_prefix_deterministically_derives_data_dependent_next_call(self) -> None:
        action = self.action()
        first = derive_tool_program_inner_call(action, 0, ())
        first_observation = observed(
            first,
            {"value": "needle", "digest": "sha256:" + "a" * 64},
        )
        progress = recover_tool_program_action(action, (first_observation,))
        self.assertFalse(progress.terminal)
        assert progress.next_call is not None
        self.assertEqual(progress.next_call.name, "lookup_value")
        self.assertEqual(progress.next_call.arguments, {"query": "needle"})
        self.assertEqual(
            progress.next_call,
            derive_tool_program_inner_call(action, 1, (first_observation,)),
        )

    def test_complete_observed_prefix_reconstructs_compact_terminal_output(self) -> None:
        action = self.action()
        first = derive_tool_program_inner_call(action, 0, ())
        first_observation = observed(
            first,
            {"value": "needle", "digest": "sha256:" + "a" * 64},
        )
        second = derive_tool_program_inner_call(action, 1, (first_observation,))
        second_observation = observed(
            second,
            {"query": "needle", "matches": ["m1", "m2"]},
        )
        progress = recover_tool_program_action(
            action,
            (first_observation, second_observation),
        )
        self.assertTrue(progress.terminal)
        assert progress.terminal_result is not None
        self.assertEqual(progress.terminal_result.status, "completed")
        self.assertEqual(
            progress.terminal_result.output,
            {
                "query": "needle",
                "matches": ["m1", "m2"],
                "sourceDigest": "sha256:" + "a" * 64,
            },
        )

    def test_same_program_with_different_outer_action_identity_has_distinct_inner_calls(
        self,
    ) -> None:
        first = derive_tool_program_inner_call(self.action("a"), 0, ())
        second = derive_tool_program_inner_call(self.action("b"), 0, ())
        self.assertNotEqual(first.tool_call_id, second.tool_call_id)
        self.assertEqual(first.name, second.name)
        self.assertEqual(first.arguments, second.arguments)

    def test_forged_reordered_or_skipped_durable_prefix_fails_closed(self) -> None:
        action = self.action()
        first = derive_tool_program_inner_call(action, 0, ())
        forged = HarnessToolObservation(
            tool_call_id=first.tool_call_id + ":forged",
            tool_name=first.name,
            status="observed",
            structured_content={"value": "needle", "digest": "sha256:" + "a" * 64},
        )
        with self.assertRaisesRegex(ValueError, "differs from derived inner Tool Call"):
            recover_tool_program_action(action, (forged,))

        with self.assertRaisesRegex(ValueError, "prior observation count differs"):
            derive_tool_program_inner_call(action, 1, ())

    def test_unknown_inner_outcome_is_terminal_and_evidence_cannot_continue_after_it(self) -> None:
        action = self.action()
        first = derive_tool_program_inner_call(action, 0, ())
        unknown = HarnessToolObservation(
            tool_call_id=first.tool_call_id,
            tool_name=first.name,
            status="unknown",
            structured_content={"reason": "ambiguous delivery"},
            reconciled=True,
        )
        progress = recover_tool_program_action(action, (unknown,))
        self.assertTrue(progress.terminal)
        assert progress.terminal_result is not None
        self.assertEqual(progress.terminal_result.status, "unknown")
        self.assertEqual(progress.terminal_result.output, {})

        fake_second = HarnessToolObservation(
            tool_call_id="tool-call:forged:after-unknown",
            tool_name="lookup_value",
            status="observed",
            structured_content={"query": "needle"},
        )
        with self.assertRaisesRegex(ValueError, "continues after terminal"):
            recover_tool_program_action(action, (unknown, fake_second))

    def test_step_identity_is_deterministic_and_outer_action_bound(self) -> None:
        a = derive_tool_program_step_id(self.action("a"), 0, step_prefix="turn:p2")
        again = derive_tool_program_step_id(self.action("a"), 0, step_prefix="turn:p2")
        b = derive_tool_program_step_id(self.action("b"), 0, step_prefix="turn:p2")
        self.assertEqual(a, again)
        self.assertNotEqual(a, b)


if __name__ == "__main__":
    unittest.main()
