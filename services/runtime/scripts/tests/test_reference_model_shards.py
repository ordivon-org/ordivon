"""Native Runtime extended-property shard planner and independent result oracle."""

import os
import sys
import tempfile
from unittest.mock import patch
from types import SimpleNamespace
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_reference_model_shards import PROPERTY, build_test_binary, plan_shards, qualifies_result, select_test_executable


class ReferenceModelShardContract(unittest.TestCase):
    def test_exactly_512_distinct_seeded_cases_are_allocated(self):
        plan = plan_shards(8)
        self.assertEqual(len(plan), 8)
        self.assertEqual(sum(item["cases"] for item in plan), 512)
        self.assertEqual(len({item["seed"] for item in plan}), 8)
        self.assertEqual([item["index"] for item in plan], list(range(8)))

    def test_disallow_partial_or_zero_shards(self):
        for total in (0, 1, 3, 5, 7, 9, 513):
            with self.subTest(total=total), self.assertRaises(ValueError):
                plan_shards(total)

    def test_binary_selection_is_exact_and_requires_one_test_artifact(self):
        import json
        good = json.dumps({
            "reason": "compiler-artifact",
            "target": {"name": "ordivon_runtime_core", "kind": ["lib"]},
            "profile": {"test": True},
            "executable": "/tmp/owner-target/debug/deps/ordivon_runtime_core-proof",
        })
        self.assertEqual(
            select_test_executable(good, "/tmp/owner-target"),
            "/tmp/owner-target/debug/deps/ordivon_runtime_core-proof",
        )
        with self.assertRaises(ValueError):
            select_test_executable("", "/tmp/owner-target")
        with self.assertRaises(ValueError):
            select_test_executable(good, "/tmp/other-target")

    def test_historical_property_build_explicitly_selects_its_test_feature(self):
        import json
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "core-test"
            binary.write_text("")
            binary.chmod(0o700)
            artifact = json.dumps({
                "reason": "compiler-artifact",
                "target": {"name": "ordivon_runtime_core", "kind": ["lib"]},
                "profile": {"test": True},
                "executable": str(binary),
            })
            with patch.dict(os.environ, {"CARGO_TARGET_DIR": root}), patch(
                "verify_reference_model_shards.subprocess.run",
                side_effect=[
                    SimpleNamespace(returncode=0, stdout=artifact, stderr=""),
                    SimpleNamespace(returncode=0, stdout=f"{PROPERTY}: test", stderr=""),
                ],
            ) as run:
                self.assertEqual(build_test_binary(30), str(binary))
                cmd = run.call_args_list[0].args[0]
                self.assertIn("--no-default-features", cmd)
                self.assertEqual(cmd[cmd.index("--features") + 1], "transactional-runtime")

    def test_qualifier_requires_one_executed_passing_test(self):
        good = "running 1 test\n...\ntest result: ok. 1 passed; 0 failed; 0 ignored\n"
        self.assertTrue(qualifies_result(0, good))
        self.assertFalse(qualifies_result(0, "running 0 tests\ntest result: ok. 0 passed; 0 failed\n"))
        self.assertFalse(qualifies_result(1, good))
        self.assertFalse(qualifies_result(0, "test result: FAILED. 0 passed; 1 failed\n"))


if __name__ == "__main__":
    unittest.main()
