from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "planning/lego-plan-r2.json"
REGISTRY = ROOT / "artifact-delivery/capability-bindings-v1.json"
REDECOMPOSITION_DOC = ROOT / "docs/ARTIFACT_REDECOMPOSITION_R1.md"


class ArtifactRedecompositionR1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = json.loads(PLAN.read_text(encoding="utf-8"))

    def test_plan_is_non_authoritative_and_source_fenced(self) -> None:
        self.assertEqual(
            self.plan["truthRole"], "planning-projection-not-project-truth"
        )
        self.assertEqual(
            self.plan["project"]["sourceRevision"],
            "3d4184a0289cc407dbb221a3919d26e5e97dedfc",
        )

    def test_node_ids_are_unique_and_evidence_paths_exist(self) -> None:
        nodes = self.plan["nodes"]
        ids = [node["id"] for node in nodes]
        self.assertEqual(len(ids), len(set(ids)))
        for node in nodes:
            for relative in node.get("currentEvidence", []):
                self.assertTrue((ROOT / relative).exists(), (node["id"], relative))

    def test_kernel_is_exactly_five_semantic_responsibilities(self) -> None:
        kernel = [
            node for node in self.plan["nodes"]
            if node["kind"] == "kernel"
        ]
        self.assertEqual(
            [node["id"] for node in kernel],
            ["K01", "K02", "K03", "K04", "K05"],
        )
        self.assertEqual(
            [node["label"] for node in kernel],
            [
                "SubjectCommitment",
                "ProfileSemantics",
                "CapabilityBinding",
                "EvidenceObservation",
                "StandingDecision",
            ],
        )

    def test_transport_and_consumer_acceptance_are_outside_kernel(self) -> None:
        nodes = {node["id"]: node for node in self.plan["nodes"]}
        self.assertEqual(nodes["X01"]["kind"], "externalize")
        self.assertEqual(
            nodes["X01"]["state"],
            "PHYSICALLY_RETIRED_EXTERNAL_OWNER_REQUIRED_IF_REINTRODUCED",
        )
        self.assertIn("transport-boundary-retirement-r1.json", " ".join(nodes["X01"]["currentEvidence"]))
        self.assertEqual(nodes["X03"]["state"], "OUTSIDE_ARTIFACT")

    def test_evaluation_model_pressure_sequence_tracks_candidate_backbone_convergence(self) -> None:
        slices = {item["id"]: item for item in self.plan["slices"]}
        self.assertEqual(slices["R2-S1"]["status"], "PRESSURE_TEST_COMPLETE")
        self.assertEqual(slices["R2-S1B"]["status"], "PRESSURE_TEST_COMPLETE")
        self.assertEqual(slices["R2-S1C"]["status"], "PRESSURE_TEST_COMPLETE")
        self.assertIn("K05", slices["R2-S1C"]["nodeIds"])
        self.assertEqual(slices["R2-S1D"]["status"], "IMPLEMENTED_VERIFIED_INTEGRATED")
        self.assertIn("P02", slices["R2-S1D"]["nodeIds"])
        self.assertEqual(
            slices["R2-S1E"]["status"],
            "IMPLEMENTED_VERIFIED_INTEGRATED",
        )
        self.assertEqual(
            slices["R2-S1E"]["result"],
            "PRODUCTION_V1_COMPATIBILITY_MODEL_PROVEN_ROUTE_UNCHANGED",
        )
        self.assertIn("C01", slices["R2-S1E"]["nodeIds"])
        self.assertIn("K05", slices["R2-S1E"]["nodeIds"])
        self.assertEqual(
            slices["R2-S1F"]["status"],
            "IMPLEMENTED_VERIFIED_INTEGRATED",
        )
        self.assertEqual(
            slices["R2-S1F"]["result"],
            "CANONICAL_OPERATION_LIFECYCLE_AND_EVALUATION_WAIST_CONVERGED",
        )
        self.assertIn("A03", slices["R2-S1F"]["nodeIds"])
        self.assertIn("C01", slices["R2-S1F"]["nodeIds"])
        divergences = {item["id"]: item for item in self.plan["divergences"]}
        self.assertEqual(
            divergences["D01"]["state"],
            "RESOLVED",
        )
        self.assertIn("merged-tree requalified", divergences["D01"]["resolution"])
        self.assertEqual(
            slices["R2-S3"]["status"],
            "IMPLEMENTED_VERIFIED_INTEGRATED",
        )
        self.assertEqual(
            slices["R2-S3"]["result"],
            "OPERATION_KIND_HANDLER_REGISTRY_FACTORIZED",
        )
        self.assertEqual(
            divergences["D02"]["state"],
            "RESOLVED",
        )
        self.assertEqual(self.plan["observedTopology"]["directPythonOperationKindBranchCount"], 0)
        self.assertEqual(self.plan["observedTopology"]["directPythonOperationHandlerCount"], 5)
        for slice_id in ("R2-S2", "R2-S4", "R2-S5"):
            self.assertEqual(slices[slice_id]["status"], "IMPLEMENTED_VERIFIED_INTEGRATED")
            self.assertEqual(
                slices[slice_id]["integrationRevision"],
                "8abcaec5584f3c9d560e795a442d3e4ad761eb97",
            )
            self.assertTrue(slices[slice_id]["mergedTreeRequalificationJobId"])

    def test_current_divergence_standing_matches_completed_r2_slices(self) -> None:
        divergences = {item["id"]: item for item in self.plan["divergences"]}
        self.assertEqual(divergences["D03"]["state"], "RESOLVED")
        self.assertIn("artifact_trust/policy.py", divergences["D03"]["resolution"])
        self.assertEqual(divergences["D04"]["state"], "RESOLVED")
        self.assertIn("artifact_packages/oci.py", divergences["D04"]["resolution"])
        self.assertEqual(
            divergences["D06"]["state"],
            "FORMAL_BINDING_OWNED_PLUGIN_INTERFACE_RESOLVED_CURRENT_PRESSURE",
        )

        registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
        current_count = sum(
            1 for row in registry["bindings"] if row.get("operation") == "verify"
        )
        self.assertIn(
            f"Current registry has {current_count} verify bindings",
            divergences["D07"]["observation"],
        )

    def test_redecomposition_document_is_current_integration_candidate_not_planning_only(self) -> None:
        document = REDECOMPOSITION_DOC.read_text(encoding="utf-8")
        self.assertIn("IMPLEMENTED_VERIFIED_INTEGRATED", document)
        self.assertNotIn("EVIDENCE_GROUNDED_REDECOMPOSITION_PLANNING_ONLY", document)
        self.assertNotIn(
            "It is not A16 and it does not authorize production code changes.",
            document,
        )

    def test_current_empirical_topology_is_recorded(self) -> None:
        topology = self.plan["observedTopology"]
        self.assertEqual(topology["projectPythonPackageCycles"], 0)
        registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
        expected_verify_bindings = sum(
            1 for row in registry["bindings"] if row.get("operation") == "verify"
        )
        self.assertEqual(topology["capabilityVerifyBindings"], expected_verify_bindings)
        self.assertEqual(topology["boundVerifyProfiles"], expected_verify_bindings)
        self.assertEqual(topology["deliveryFacadeLines"], 0)
        self.assertEqual(topology["deliveryCliProviderLines"], 0)
        self.assertEqual(topology["directPythonProviderProjectFanout"], 14)
        self.assertEqual(topology["directPythonProviderLines"], 335)
        self.assertEqual(topology["directPythonProviderClassLines"], 248)
        self.assertEqual(topology["directPythonOperationKindBranchCount"], 0)
        self.assertEqual(topology["directPythonOperationHandlerCount"], 5)
        nodes = {node["id"]: node for node in self.plan["nodes"]}
        self.assertEqual(nodes["K04"]["state"], "FORMAL_BOUND_EVIDENCE_OBSERVATION_WAIST")
        self.assertEqual(nodes["K05"]["state"], "FORMAL_PROFILE_POLICY_STANDING_WAIST")
        self.assertEqual(nodes["A01"]["state"], "REGISTRY_BACKED_COMPOSITION_ROOT")
        self.assertEqual(
            self.plan["review"]["standing"],
            "R2_CURRENT_PRESSURE_CLOSED_INTEGRATED_VERIFIED",
        )


if __name__ == "__main__":
    unittest.main()
