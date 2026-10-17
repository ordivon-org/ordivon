#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("convergence_plan.py")
SPEC = importlib.util.spec_from_file_location("convergence_plan", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class ConvergencePlanTests(unittest.TestCase):
    def test_runtime_change_expands_to_declared_workstation_component(self) -> None:
        plan = MODULE.build_plan(
            changed_files=["services/runtime/crates/ordivon-runtime-core/src/lib.rs"]
        )
        self.assertEqual(plan["directOwners"], ["runtime"])
        self.assertEqual(
            plan["verificationOwners"],
            ["artifact", "distribution", "game", "media", "runtime", "workstation"],
        )
        self.assertIn("runtime:verify", plan["verifyTasks"])
        self.assertIn("workstation:verify", plan["verifyTasks"])
        self.assertIn("runtime:verify", plan["queueVerifyTasks"])
        self.assertIn("workstation:ci", plan["queueVerifyTasks"])
        self.assertEqual(plan["queueClass"], "SCOPED")
        self.assertEqual(
            plan["scopeIds"],
            ["owner-component:artifact+distribution+game+media+runtime+workstation"],
        )
        self.assertEqual(
            plan["independenceClaim"],
            "NOT_ESTABLISHED_BY_THIS_PROJECTION",
        )

    def test_archived_next_tree_is_repository_only(self) -> None:
        plan = MODULE.build_plan(changed_files=["meta/next/README.md"])
        self.assertEqual(plan["directOwners"], [])
        self.assertEqual(plan["verificationOwners"], [])
        self.assertEqual(plan["verifyTasks"], [])
        self.assertEqual(plan["queueVerifyTasks"], [])
        self.assertEqual(plan["queueClass"], "REPOSITORY_ONLY")

    def test_media_change_expands_to_declared_interaction_component(self) -> None:
        plan = MODULE.build_plan(
            changed_files=["capabilities/media/src/ordivon_studio/agent_surface.py"]
        )
        self.assertEqual(plan["directOwners"], ["media"])
        self.assertEqual(
            plan["verificationOwners"],
            ["artifact", "distribution", "game", "media", "runtime", "workstation"],
        )
        self.assertEqual(len(plan["scopeIds"]), 1)
        self.assertIn("artifact:verify", plan["verifyTasks"])
        self.assertIn("artifact:queue", plan["queueVerifyTasks"])

    def test_negative_owner_boundary_assertion_does_not_create_a_dependency(self) -> None:
        graph = MODULE.load_dependency_graph()
        self.assertNotIn("network", graph["harness"])
        self.assertNotIn("harness", graph["network"])

    def test_security_change_expands_to_harness_and_web_component(self) -> None:
        plan = MODULE.build_plan(changed_files=["platform/security/README.md"])
        self.assertEqual(
            plan["verificationOwners"],
            ["agent-app", "capital", "composition", "harness", "security", "web"],
        )
        self.assertIn("harness:verify", plan["verifyTasks"])
        self.assertIn("harness:queue", plan["queueVerifyTasks"])

    def test_cross_cutting_change_requires_all_owner_verification(self) -> None:
        plan = MODULE.build_plan(
            changed_files=["tools/repo/dependency_contracts.toml"]
        )
        self.assertTrue(plan["crossCutting"])
        self.assertEqual(plan["queueClass"], "CROSS_CUTTING")
        self.assertEqual(
            plan["verificationOwners"],
            sorted(owner.name for owner in MODULE.affected_owners.OWNERS),
        )
        self.assertEqual(plan["scopeIds"], ["owner-component:ALL"])

    def test_living_projection_compiler_change_requires_all_owner_verification(self) -> None:
        for path in (
            "tools/repo/living_view.py",
            "tools/repo/information_census.py",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertTrue(plan["crossCutting"])
                self.assertEqual(plan["queueClass"], "CROSS_CUTTING")
                self.assertEqual(
                    plan["verificationOwners"],
                    sorted(owner.name for owner in MODULE.affected_owners.OWNERS),
                )
                self.assertEqual(plan["scopeIds"], ["owner-component:ALL"])

    def test_repository_only_change_does_not_invent_domain_impact(self) -> None:
        plan = MODULE.build_plan(changed_files=["docs/architecture/EXAMPLE.md"])
        self.assertEqual(plan["queueClass"], "REPOSITORY_ONLY")
        self.assertEqual(plan["directOwners"], [])
        self.assertEqual(plan["verificationOwners"], [])
        self.assertEqual(plan["scopeIds"], [])

    def test_unknown_protected_path_rejects_repository_only_false_green(self) -> None:
        for path in (
            "platform/unknown/new-high-privilege.yml",
            "services/new-provider/src/main.py",
            "apps/new-app/package.json",
        ):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(ValueError, "unregistered owner path"),
            ):
                MODULE.build_plan(changed_files=[path])

    def test_unknown_docs_path_remains_repository_only(self) -> None:
        plan = MODULE.build_plan(changed_files=["docs/architecture/CURRENT_ARCHITECTURE.md"])
        self.assertEqual(plan["queueClass"], "REPOSITORY_ONLY")

    def test_dependency_graph_rejects_unknown_owner(self) -> None:
        content = """schema_version = 1
kind = "ordivon.repo-owner-dependency-contracts"
truth_role = "repository-boundary-policy-not-domain-authority"
[[seams]]
from_owner = "runtime"
to_owner = "missing"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dependencies.toml"
            path.write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unknown owner"):
                MODULE.load_dependency_graph(path=path)


if __name__ == "__main__":
    unittest.main()
