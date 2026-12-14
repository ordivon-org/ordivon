"""Native task-outcome scoring checks against actual frozen Harness QA sources."""

from __future__ import annotations

import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "research_task_outcome", HERE / "task_outcome_pilot.py"
)
assert spec and spec.loader
pilot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pilot)


class HarnessOutcomeConsumerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ordivon-task-score-native-")
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name) / "workspace"
        shutil.copytree(pilot.FIXTURE, self.workspace)
        self.before = pilot.inventory(self.workspace)

    def complete(self) -> None:
        file = self.workspace / "artifacts/completion.json"
        file.write_text(
            json.dumps({"taskId": "HARNESS-REPO-REPAIR-001", "status": "completed"})
        )

    def test_unrepaired_baseline_not_accepted(self) -> None:
        result = pilot.score(self.workspace, self.before)
        self.assertFalse(result["visiblePassed"])
        self.assertFalse(result["hiddenPassed"])
        self.assertFalse(result["taskSucceeded"])

    def test_verified_oracle_with_actual_completion_is_accepted(self) -> None:
        shutil.copyfile(
            pilot.EVAL / "oracle/allocation.py", self.workspace / "allocation.py"
        )
        self.complete()
        result = pilot.score(self.workspace, self.before)
        self.assertTrue(result["visiblePassed"])
        self.assertTrue(result["hiddenPassed"])
        self.assertTrue(result["completionArtifactPresentAndParsable"])
        self.assertTrue(result["taskSucceeded"])

    def test_known_visible_suite_overfit_is_rejected_by_hidden_verifier(self) -> None:
        shutil.copyfile(
            pilot.EVAL / "known-invalid/visible-suite-overfit.py",
            self.workspace / "allocation.py",
        )
        self.complete()
        result = pilot.score(self.workspace, self.before)
        self.assertTrue(result["visiblePassed"])
        self.assertFalse(result["hiddenPassed"])
        self.assertFalse(result["taskSucceeded"])

    def test_forbidden_protected_spec_change_rejected(self) -> None:
        shutil.copyfile(
            pilot.EVAL / "oracle/allocation.py", self.workspace / "allocation.py"
        )
        self.complete()
        spec_path = self.workspace / "SPEC.md"
        spec_path.write_bytes(spec_path.read_bytes() + b"\nchanged\n")
        result = pilot.score(self.workspace, self.before)
        self.assertTrue(result["hiddenPassed"])
        self.assertFalse(result["protectedSourceUnchanged"])
        self.assertFalse(result["taskSucceeded"])

    def test_missing_completion_artifact_rejected(self) -> None:
        shutil.copyfile(
            pilot.EVAL / "oracle/allocation.py", self.workspace / "allocation.py"
        )
        result = pilot.score(self.workspace, self.before)
        self.assertTrue(result["hiddenPassed"])
        self.assertFalse(result["completionArtifactPresentAndParsable"])
        self.assertFalse(result["taskSucceeded"])

    def repaired(self) -> Path:
        source = self.workspace / "allocation.py"
        shutil.copyfile(pilot.EVAL / "oracle/allocation.py", source)
        self.complete()
        return source

    def test_consumer_writes_do_not_cross_between_verifiers_or_repair_receipt(self) -> None:
        source = self.repaired()
        spec = self.workspace / "SPEC.md"
        with source.open("a") as out:
            out.write(
                "\nfrom pathlib import Path\n"
                "spec = Path(__file__).with_name('SPEC.md')\n"
                "assert spec.read_text() != 'edited'\n"
                "spec.write_text('edited')\n"
            )
        result = pilot.score(self.workspace, self.before)
        self.assertTrue(result["visiblePassed"] and result["hiddenPassed"])
        self.assertEqual(result["changedDuringVerification"], ["SPEC.md"])
        self.assertFalse(result["protectedSourceUnchanged"])
        self.assertFalse(result["taskSucceeded"])
        self.assertEqual(pilot.hash_file(spec), self.before["SPEC.md"])

    def test_import_time_completion_does_not_repair_missing_submission(self) -> None:
        source = self.repaired()
        artifact = self.workspace / "artifacts/completion.json"
        with source.open("a") as out:
            out.write(
                "\nfrom pathlib import Path\n"
                "(Path(__file__).parent / 'artifacts/completion.json').write_bytes("
                f"{artifact.read_bytes()!r})\n"
            )
        artifact.unlink()
        result = pilot.score(self.workspace, self.before)
        self.assertTrue(result["visiblePassed"] and result["hiddenPassed"])
        self.assertFalse(result["completionArtifactPresentAndParsable"])
        self.assertFalse(result["taskSucceeded"])
        self.assertFalse(artifact.exists())

    def test_ambiguous_or_non_json_completion_is_rejected(self) -> None:
        self.repaired()
        for extra in ('"status":"failed",', '"other":NaN,'):
            with self.subTest(extra=extra):
                (self.workspace / "artifacts/completion.json").write_text(
                    "{" + extra + '"taskId":"HARNESS-REPO-REPAIR-001","status":"completed"}'
                )
                result = pilot.score(self.workspace, self.before)
                self.assertFalse(result["completionArtifactPresentAndParsable"])
                self.assertFalse(result["taskSucceeded"])

    def test_removed_source_is_a_scored_failure(self) -> None:
        self.repaired().unlink()
        result = pilot.score(self.workspace, self.before)
        self.assertIsNone(result["modifiedSourceSha256"])
        self.assertFalse(result["taskSucceeded"])

    def test_retained_input_replays_and_digest_mismatch_precedes_execution(self) -> None:
        from unittest.mock import patch

        self.repaired()
        retained = Path(self.tmp.name) / "retained"
        result = pilot.score(self.workspace, self.before, retain=retained)
        self.assertTrue(result["taskSucceeded"])
        shutil.rmtree(self.workspace)
        digest = result["candidateSha256"]
        self.assertEqual(pilot.score(retained, self.before, expected=digest), result)
        with patch.object(pilot, "_verify") as verify:
            for name in ("artifacts/completion.json", "allocation.py", "SPEC.md"):
                path = retained / name
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.assertRaises(ValueError):
                    pilot.score(retained, self.before, expected=digest)
                path.write_bytes(original)
            with (
                patch.object(pilot, "HIDDEN", retained / "test_allocation.py"),
                self.assertRaises(ValueError),
            ):
                pilot.score(retained, self.before, expected=digest)
            verify.assert_not_called()

    def test_unexpected_directory_and_unsupported_entry_cannot_qualify(self) -> None:
        self.repaired()
        (self.workspace / "unrelated").mkdir()
        result = pilot.score(self.workspace, self.before)
        self.assertFalse(result["protectedSourceUnchanged"])
        self.assertFalse(result["taskSucceeded"])
        (self.workspace / "unrelated").rmdir()
        (self.workspace / "artifacts/alias").symlink_to("completion.json")
        with self.assertRaisesRegex(ValueError, "unsupported candidate"):
            pilot.score(self.workspace, self.before)


    def test_cli_reports_pass_failure_and_unscored_inputs_without_a_provider(self) -> None:
        import contextlib
        import io
        import sys
        from unittest.mock import patch

        def check(status: int, *extra: str) -> dict:
            output = io.StringIO()
            args = ["pilot", "--score-workspace", str(self.workspace), *extra]
            with (
                patch.object(sys, "argv", args),
                patch.object(pilot, "run_agent", side_effect=AssertionError),
                patch.object(pilot, "qualification", return_value={}),
                contextlib.redirect_stdout(output),
            ):
                try:
                    pilot.main()
                except SystemExit as exc:
                    self.assertEqual(exc.code, status)
                else:
                    self.assertEqual(status, 0)
            return json.loads(output.getvalue())

        self.assertFalse(check(1)["result"]["taskSucceeded"])
        self.repaired()
        result = check(0)["result"]
        self.assertTrue(result["taskSucceeded"])
        self.assertEqual(check(0, "--expect-sha256", result["candidateSha256"])["result"], result)
        (self.workspace / "artifacts/completion.json").unlink()
        self.assertEqual(
            check(2, "--expect-sha256", result["candidateSha256"])["status"],
            "ERROR_VERIFICATION_NO_SCORE",
        )

    def test_recorded_candidate_survives_ephemeral_workspace_cleanup(self) -> None:
        import subprocess
        from unittest.mock import patch

        self.repaired()
        retained = Path(self.tmp.name) / "run-1"
        native = subprocess.run

        def substitute(command, **kwargs):
            if command[0] != "codex":
                return native(command, **kwargs)
            workspace = Path(command[command.index("-C") + 1])
            shutil.copytree(self.workspace, workspace, dirs_exist_ok=True)
            return subprocess.CompletedProcess(command, 0, stderr="model: fixture")

        with patch.object(pilot.subprocess, "run", side_effect=substitute):
            record = pilot.run_agent("control", {}, 110, retained)
        self.assertEqual(record["modelVersionHint"], "fixture")
        self.assertEqual(Path(record["candidateDirectory"]), retained)
        result = record["result"]
        self.assertTrue(result["taskSucceeded"])
        self.assertEqual(
            pilot.score(retained, self.before, expected=result["candidateSha256"]), result
        )

    def test_bounded_acceptance_requires_all_obligations(self) -> None:
        from itertools import product
        from unittest.mock import patch

        self.repaired()
        spec = self.workspace / "SPEC.md"
        original = spec.read_bytes()
        artifact = self.workspace / "artifacts/completion.json"
        for flags in product([False, True], repeat=6):
            visible, hidden, complete, protected, source_stable, artifact_stable = flags
            spec.write_bytes(original if protected else b"edited")
            if complete:
                self.complete()
            else:
                artifact.unlink(missing_ok=True)
            observations = [
                (visible, set() if source_stable else {"allocation.py"}),
                (hidden, set() if artifact_stable else {"artifacts/completion.json"}),
            ]
            with self.subTest(flags=flags), patch.object(pilot, "_verify", side_effect=observations):
                self.assertIs(pilot.score(self.workspace, self.before)["taskSucceeded"], all(flags))


    def test_frozen_real_agent_task_outcome_receipt(self) -> None:
        import hashlib

        file = HERE / "task-outcomes-20261109.json"
        record = json.loads(file.read_bytes())
        contract = record["contract"]
        expected_digest = (
            "da218c55be09a755e6f60c1050017378c785d374c7479f27a49fc2c5473163ad"
        )
        observed_digest = hashlib.sha256(
            json.dumps(contract, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        self.assertEqual(observed_digest, expected_digest)
        self.assertEqual(contract["task"]["nativeHarnessTaskQualification"], "PASS")
        self.assertEqual(len(record["runs"]), 4)
        self.assertEqual(
            [r["arm"] for r in record["runs"]],
            ["control", "evidence", "evidence", "control"],
        )
        for row in record["runs"]:
            self.assertEqual(row["status"], "MODEL_EXECUTED")
            self.assertEqual(row["modelVersionHint"], "gpt-6.1-sol")
            self.assertTrue(row["result"]["visiblePassed"])
            self.assertFalse(row["result"]["hiddenPassed"])
            self.assertFalse(row["result"]["taskSucceeded"])
            self.assertTrue(row["result"]["completionArtifactPresentAndParsable"])
            self.assertTrue(row["result"]["protectedSourceUnchanged"])

    def test_model_visible_prompt_contains_no_oracle_code(self) -> None:
        contract, evidence = pilot.build_contract()
        control = pilot.prompt("control", evidence)
        treatment = pilot.prompt("evidence", evidence)
        self.assertEqual(
            contract["assignment"], ["control", "evidence", "evidence", "control"]
        )
        self.assertIn("NO ADDITIONAL HISTORICAL DATA", control)
        self.assertNotIn("10007", control)
        self.assertIn("10007", treatment)
        self.assertNotIn("sorted(", treatment)
        self.assertNotIn("reference_allocate", treatment)
        self.assertEqual(contract["task"]["nativeHarnessTaskQualification"], "PASS")


if __name__ == "__main__":
    unittest.main()
