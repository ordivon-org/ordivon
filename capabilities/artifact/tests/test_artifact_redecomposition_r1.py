from __future__ import annotations

import copy
import json
import runpy
import tempfile
import unittest
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "planning/lego-plan-r2.json"
# Source-only verification dependency, not an Artifact runtime import.
GRAPH = runpy.run_path(str(ROOT.parents[1] / "tools/repo/owner_lego_graph_contract.py"))


def _require_owner_evidence_file(root: Path, relative: str) -> None:
    """A current evidence locator must be an owner-local regular source file."""
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise AssertionError("Artifact LEGO evidence path is not canonical")
    components = relative.split("/")
    if any(not component or component in {".", ".."} for component in components):
        raise AssertionError("Artifact LEGO evidence escapes Owner")
    candidate = Path(relative)
    if candidate.is_absolute() or candidate.as_posix() != relative:
        raise AssertionError("Artifact LEGO evidence path is not canonical")
    path = root
    for component in components:
        path = path / component
        if path.is_symlink():
            raise AssertionError("Artifact LEGO evidence symlink is forbidden")
    if not path.is_file() or not path.resolve().is_relative_to(root.resolve()):
        raise AssertionError("Artifact LEGO evidence must be an owner-local source file")


class ArtifactRedecompositionR1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = json.loads(PLAN.read_text(encoding="utf-8"))

    def test_plan_is_non_authoritative_and_revision_is_typed(self) -> None:
        self.assertEqual(
            self.plan["truthRole"], "planning-projection-not-project-truth"
        )
        revision = self.plan["project"]["sourceRevision"]
        self.assertIsInstance(revision, str)
        self.assertRegex(revision, r"\A[0-9a-f]{40}\Z")

    def test_owner_evidence_paths_exist(self) -> None:
        for node in self.plan["nodes"]:
            references = node.get("currentEvidence", [])
            self.assertEqual(len(references), len(set(references)), node["id"])
            for relative in references:
                _require_owner_evidence_file(ROOT, relative)
        # Project-level evidence is the same Owner-local source relation.
        for relative in self.plan["project"]["evidence"]:
            _require_owner_evidence_file(ROOT, relative)

    @settings(max_examples=32, deadline=None, derandomize=True)
    @given(st.data())
    def test_graph_closure_is_independent_of_record_order(self, data) -> None:
        changed = copy.deepcopy(self.plan)
        for key in ("nodes", "edges", "slices"):
            changed[key] = list(data.draw(st.permutations(changed[key])))
        GRAPH["validate_lego_graph_structure"](
            self.plan, relation_kinds=GRAPH["ARTIFACT_R2_RELATION_KINDS"]
        )
        GRAPH["validate_lego_graph_structure"](
            changed, relation_kinds=GRAPH["ARTIFACT_R2_RELATION_KINDS"]
        )

    def test_cross_owner_existing_path_must_not_count_as_artifact_evidence(self) -> None:
        # A real sibling source file cannot satisfy this Owner's evidence.
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            owner = base / "artifact"
            sibling = base / "media"
            owner.mkdir()
            sibling.mkdir()
            (sibling / "README.md").write_text("# other Owner", encoding="utf-8")
            foreign = "../media/README.md"
            self.assertTrue((owner / foreign).is_file())
            with self.assertRaisesRegex(AssertionError, "escapes Owner"):
                _require_owner_evidence_file(owner, foreign)

    def test_source_evidence_rejects_symlink_and_directory_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            owner = base / "artifact"
            owner.mkdir()
            (owner / "good.py").write_text("print('ok')", encoding="utf-8")
            (base / "outside.py").write_text("print('foreign')", encoding="utf-8")
            (owner / "alias.py").symlink_to(base / "outside.py")
            _require_owner_evidence_file(owner, "good.py")
            for invalid in ("alias.py", ".", "good.py/..", "../outside.py", "missing.py"):
                with self.subTest(reference=invalid), self.assertRaises(AssertionError):
                    _require_owner_evidence_file(owner, invalid)
            (owner / "folder").mkdir()
            with self.assertRaisesRegex(AssertionError, "source file"):
                _require_owner_evidence_file(owner, "folder")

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
        self.assertEqual(nodes["X01"]["state"], "DO_NOT_PROMOTE")
        self.assertEqual(nodes["X03"]["state"], "OUTSIDE_ARTIFACT")


if __name__ == "__main__":
    unittest.main()
