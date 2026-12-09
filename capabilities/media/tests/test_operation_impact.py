from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ordivon_studio import operation_impact
from ordivon_studio.production_context import build_production_context

ROOT = Path(__file__).resolve().parents[1]


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def make_case(root: Path) -> tuple[Path, Path, Path]:
    intermediate = root / "render" / "source.wav"
    intermediate.parent.mkdir(parents=True)
    source = root / "generate.py"
    master = root / "render" / "master.wav"
    delivery = root / "render" / "delivery.ogg"
    source.write_bytes(b"v1 generator source")
    intermediate.write_bytes(b"v1 intermediate")
    master.write_bytes(b"v1 master")
    delivery.write_bytes(b"v1 delivery")
    production = {
        "id": "sample",
        "status": "review",
        "sourceBindings": [],
        "sources": {
            "claims": "claims.json",
            "scripts": ["generate.py"],
            "sourceDocuments": ["operation-lineage.json"],
        },
        "outputs": [
            {
                "id": "master",
                "kind": "audio",
                "status": "approved",
                "blobDigest": digest(master.read_bytes()),
                "outputCarrier": "render/master.wav",
            },
            {
                "id": "delivery",
                "kind": "audio",
                "status": "rendered",
                "blobDigest": digest(delivery.read_bytes()),
                "outputCarrier": "render/delivery.ogg",
            },
        ],
    }
    lineage = {
        "schemaVersion": 1,
        "kind": "ordivon.media.operation-lineage",
        "productionId": "sample",
        "operations": [
            {
                "id": "synthesize",
                "dependsOn": [],
                "toolFamily": "Python",
                "inputFiles": [{"path": "generate.py", "digest": digest(source.read_bytes())}],
                "retainedFile": {
                    "path": "render/source.wav",
                    "digest": digest(intermediate.read_bytes()),
                },
                "outputIds": [],
            },
            {
                "id": "mastering",
                "dependsOn": ["synthesize"],
                "toolFamily": "SoX",
                "inputFiles": [{"path": "render/source.wav", "digest": digest(intermediate.read_bytes())}],
                "outputIds": ["master"],
            },
            {
                "id": "deliver",
                "dependsOn": ["mastering"],
                "toolFamily": "unqualified",
                "inputFiles": [{"path": "render/master.wav", "digest": digest(master.read_bytes())}],
                "outputIds": ["delivery"],
            },
        ],
    }
    (root / "claims.json").write_text(json.dumps({"productionId": "sample", "claims": []}))
    (root / "production.json").write_text(json.dumps(production))
    (root / "operation-lineage.json").write_text(json.dumps(lineage))
    return source, intermediate, delivery


def impact(root: Path) -> dict:
    projection = build_production_context(root)["operationLineage"]
    assert projection is not None
    return projection


class ProductionOperationImpactTests(unittest.TestCase):
    def test_real_sonic_five_step_cut_is_observed_but_not_cache_authorized(self) -> None:
        projected = impact(ROOT / "productions/convergence-sonic-ident")
        self.assertEqual(len(projected["steps"]), 5)
        self.assertEqual(projected["revalidateStepIds"], [])
        self.assertEqual(projected["unresolvedStepIds"], [])
        self.assertEqual(
            {row["stepId"] for row in projected["steps"]},
            {"generate-source", "master-audio", "encode-flac", "encode-ogg", "render-waveform"},
        )
        for step in projected["steps"]:
            self.assertEqual(step["directByteStanding"], "MATCHES_DECLARED_BYTES")
            self.assertEqual(step["impactStanding"], "NO_BYTE_DRIFT_OBSERVED")
            self.assertIsNone(step["actionKey"])
            self.assertFalse(step["cacheReuseAuthorized"])
            self.assertEqual(step["unresolvedByteEvidence"], [])
            self.assertEqual(step["unresolvedByteEvidenceStepIds"], [])
        self.assertIn("tool-and-environment-identity", projected["qualificationScope"]["notEvaluated"])
        self.assertIn("complete-recipe-identity", projected["qualificationScope"]["notEvaluated"])
        self.assertFalse(projected["executionOrPublicationAuthorized"])

    def test_local_input_change_only_invalidates_dependent_closure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, intermediate, delivery = make_case(root)
            self.assertEqual(impact(root)["revalidateStepIds"], [])
            source.write_bytes(b"changed generator")
            changed = impact(root)
            self.assertEqual(changed["revalidateStepIds"], ["synthesize", "mastering", "deliver"])
            self.assertEqual(changed["unresolvedStepIds"], [])
            self.assertEqual(changed["steps"][0]["directByteStanding"], "BYTE_DRIFT_OBSERVED")
            self.assertEqual(changed["steps"][1]["directByteStanding"], "MATCHES_DECLARED_BYTES")

            source.write_bytes(b"v1 generator source")
            intermediate.write_bytes(b"changed intermediate")
            changed = impact(root)
            self.assertEqual(changed["revalidateStepIds"], ["synthesize", "mastering", "deliver"])

            intermediate.write_bytes(b"v1 intermediate")
            delivery.write_bytes(b"mutated delivery")
            changed = impact(root)
            self.assertEqual(changed["revalidateStepIds"], ["deliver"])
            self.assertEqual(changed["steps"][1]["impactStanding"], "NO_BYTE_DRIFT_OBSERVED")

    def test_dependency_edges_require_exact_predecessor_carrier_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_case(root)
            path = root / "operation-lineage.json"
            original = json.loads(path.read_text())
            projection = impact(root)
            master = next(x for x in projection["steps"] if x["stepId"] == "mastering")
            self.assertEqual(len(master["dependencyByteLinks"]), 1)
            edge = master["dependencyByteLinks"][0]
            self.assertEqual(edge["fromStep"], "synthesize")
            self.assertEqual(edge["path"], "render/source.wav")
            self.assertEqual(edge["observedRelation"], "MATCHES_DECLARED_DIGEST")
            self.assertFalse(edge["historicalExecutionUseProven"])
            self.assertEqual(master["dependencyStanding"], "DECLARED_CARRIER_MATCH_ONLY")

            wrong_digest = json.loads(json.dumps(original))
            wrong_digest["operations"][1]["inputFiles"][0]["digest"] = digest(b"forged")
            path.write_text(json.dumps(wrong_digest))
            with self.assertRaisesRegex(ValueError, "no matching input artifact carrier/digest"):
                impact(root)

            false_path = json.loads(json.dumps(original))
            false_path["operations"][1]["inputFiles"] = [
                {"path": "generate.py", "digest": original["operations"][0]["inputFiles"][0]["digest"]}
            ]
            path.write_text(json.dumps(false_path))
            with self.assertRaisesRegex(ValueError, "no matching input artifact carrier/digest"):
                impact(root)

            duplicated_path = json.loads(json.dumps(original))
            duplicated_path["operations"][1]["inputFiles"] *= 2
            path.write_text(json.dumps(duplicated_path))
            with self.assertRaisesRegex(ValueError, "repeats an input path"):
                impact(root)

            path.write_text(json.dumps(original))
            self.assertEqual(impact(root)["revalidateStepIds"], [])

    def test_missing_input_is_unknown_and_does_not_assert_rebuild(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, _, _ = make_case(root)
            source.unlink()
            projection = impact(root)
            self.assertEqual(projection["revalidateStepIds"], [])
            self.assertEqual(
                projection["unresolvedStepIds"], ["synthesize", "mastering", "deliver"]
            )
            self.assertTrue(
                all(row["impactStanding"] == "UNKNOWN_UPSTREAM" for row in projection["steps"])
            )

    def test_invalid_cycle_unknown_step_duplicate_output_and_path_escape_fail(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_case(root)
            path = root / "operation-lineage.json"
            original = json.loads(path.read_text())
            cycle = json.loads(json.dumps(original))
            cycle["operations"][0]["dependsOn"] = ["deliver"]
            path.write_text(json.dumps(cycle))
            with self.assertRaisesRegex(ValueError, "dependency cycle"):
                impact(root)

            missing_dep = json.loads(json.dumps(original))
            missing_dep["operations"][0]["dependsOn"] = ["does-not-exist"]
            path.write_text(json.dumps(missing_dep))
            with self.assertRaisesRegex(ValueError, "unknown step"):
                impact(root)

            duplicate = json.loads(json.dumps(original))
            duplicate["operations"][2]["outputIds"] = ["master"]
            path.write_text(json.dumps(duplicate))
            with self.assertRaisesRegex(ValueError, "claims output twice"):
                impact(root)

            escaped = json.loads(json.dumps(original))
            escaped["operations"][0]["inputFiles"][0]["path"] = "../outside.py"
            path.write_text(json.dumps(escaped))
            with self.assertRaisesRegex(ValueError, "safely relative"):
                impact(root)

            path.write_text(json.dumps(original))
            self.assertEqual(impact(root)["revalidateStepIds"], [])

    def test_invalid_carrier_binding_is_unknown_not_observed_byte_drift(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_case(root)
            manifest_path = root / "production.json"
            manifest = json.loads(manifest_path.read_text())
            manifest["outputs"][0]["sourceCarrier"] = "render/master.wav"
            manifest_path.write_text(json.dumps(manifest))
            projection = impact(root)
            by_id = {row["stepId"]: row for row in projection["steps"]}
            self.assertEqual(
                by_id["mastering"]["directByteStanding"],
                "UNKNOWN_INVALID_BYTE_BINDING",
            )
            self.assertEqual(projection["revalidateStepIds"], [])
            self.assertEqual(projection["unresolvedStepIds"], ["mastering", "deliver"])

    def test_known_drift_is_not_hidden_by_an_invalid_binding(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, intermediate, _ = make_case(root)
            manifest = root / "production.json"
            data = json.loads(manifest.read_text())
            data["outputs"][0]["sourceCarrier"] = "render/master.wav"
            manifest.write_text(json.dumps(data))
            # A second independent input changes while the output binding is invalid.
            extra = root / "extra.txt"
            extra.write_bytes(b"changed")
            lineage = root / "operation-lineage.json"
            graph = json.loads(lineage.read_text())
            graph["operations"][1]["inputFiles"].append(
                {"path": "extra.txt", "digest": digest(b"original")}
            )
            lineage.write_text(json.dumps(graph))
            result = impact(root)
            self.assertEqual(result["revalidateStepIds"], ["mastering", "deliver"])
            self.assertEqual(result["unresolvedStepIds"], ["mastering", "deliver"])
            by_id = {row["stepId"]: row for row in result["steps"]}
            self.assertEqual(by_id["deliver"]["unresolvedByteEvidenceStepIds"], ["mastering"])
            self.assertEqual(by_id["mastering"]["unresolvedByteEvidence"], [{
                "outputId": "master", "relation": "INVALID_MULTIPLE_CARRIERS",
                "nextObservation": "repair-declared-carrier-binding-and-reobserve",
            }])
            self.assertEqual(intermediate.read_bytes(), b"v1 intermediate")

    def test_mixed_drift_and_missing_evidence_remain_independent(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, _, delivery = make_case(root)
            source.unlink()
            delivery.write_bytes(b"changed delivery")
            result = impact(root)
            self.assertEqual(result["revalidateStepIds"], ["deliver"])
            self.assertEqual(result["unresolvedStepIds"], ["synthesize", "mastering", "deliver"])
            by_id = {row["stepId"]: row for row in result["steps"]}
            self.assertEqual(by_id["deliver"]["unresolvedByteEvidenceStepIds"], ["synthesize"])
            self.assertEqual(by_id["synthesize"]["unresolvedByteEvidence"], [{
                "path": "generate.py", "relation": "UNKNOWN_FILE_UNAVAILABLE",
                "nextObservation": "restore-or-select-readable-declared-file-and-reobserve",
            }])
            source.write_bytes(b"v1 generator source")
            result = impact(root)
            self.assertEqual(result["unresolvedStepIds"], [])
            self.assertEqual(result["revalidateStepIds"], ["deliver"])

    def test_each_local_carrier_is_read_once_per_projection_not_across_calls(self) -> None:
        root = ROOT / "productions/convergence-sonic-ident"
        with patch.object(operation_impact, "hash_file", wraps=operation_impact.hash_file) as probe:
            first = impact(root)
            counts = [call.args[0] for call in probe.call_args_list]
            self.assertEqual(len(counts), len(set(counts)))
            self.assertEqual(len(counts), 3)
            probe.reset_mock()
            self.assertEqual(impact(root), first)
            self.assertEqual(probe.call_count, 3)

    def test_unstable_hash_is_unknown_and_not_a_revalidation_assertion(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_case(root)
            with patch.object(operation_impact, "hash_file", side_effect=operation_impact.UnstableBlobError("source changed")):
                result = impact(root)
            self.assertEqual(result["revalidateStepIds"], [])
            self.assertEqual(result["unresolvedStepIds"], ["synthesize", "mastering", "deliver"])

    def test_unrelated_hasher_failure_remains_visible(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_case(root)
            with patch.object(operation_impact, "hash_file", side_effect=RuntimeError("unexpected")):
                with self.assertRaisesRegex(RuntimeError, "unexpected"):
                    impact(root)

    def test_noncanonical_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_case(root)
            lineage = root / "operation-lineage.json"
            data = json.loads(lineage.read_text())
            for path in (".", "./generate.py", "render//source.wav"):
                with self.subTest(path=path):
                    data["operations"][0]["inputFiles"][0]["path"] = path
                    lineage.write_text(json.dumps(data))
                    with self.assertRaisesRegex(ValueError, "safely relative"):
                        impact(root)

    def test_nondeclared_graph_never_auto_activates(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            make_case(root)
            manifest_path = root / "production.json"
            manifest = json.loads(manifest_path.read_text())
            del manifest["sources"]["sourceDocuments"]
            manifest_path.write_text(json.dumps(manifest))
            self.assertIsNone(build_production_context(root)["operationLineage"])


if __name__ == "__main__":
    unittest.main()
