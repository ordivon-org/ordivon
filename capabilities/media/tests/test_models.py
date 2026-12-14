from __future__ import annotations

import copy
import json
import unittest
from functools import partial
from pathlib import Path

from ordivon_studio.models import (
    _validate_cognition_record,
    _validate_runtime_receipt,
    _validator,
    validate_repository,
)
from ordivon_studio.models import _validate_production_semantics as _validate_semantics

ROOT = Path(__file__).resolve().parents[1]
_validate_production_semantics = partial(_validate_semantics, media_root=ROOT)
RECEIPT = json.loads(
    (ROOT / "productions/runtime-introduction/evidence/runtime-demo.receipt.json").read_text(encoding="utf-8")
)


class ModelTests(unittest.TestCase):
    def test_existing_writing_productions_verify_declared_exact_source_carriers(self) -> None:
        # Reuse the owner validator on multiple real output shapes, not a story-only checker.
        for name in ("fishing-fable-lego-study-r1", "browser-perception-note",
                     "mhs-hardware-boundary", "ordivon-book-v0"):
            with self.subTest(production=name):
                root = ROOT / "productions" / name
                path = root / "production.json"
                production = json.loads(path.read_text(encoding="utf-8"))
                claims = json.loads((root / "claims.json").read_text(encoding="utf-8"))
                self.assertEqual(_validate_production_semantics(path, production, claims, None), [])
                self.assertEqual(
                    len([out for out in production["outputs"] if "sourceCarrier" in out]),
                    9 if name == "ordivon-book-v0" else 1,
                )

    def test_book_chapters_are_exact_source_carriers(self) -> None:
        root = ROOT / "productions/ordivon-book-v0"
        path = root / "production.json"
        production = json.loads(path.read_text(encoding="utf-8"))
        claims = json.loads((root / "claims.json").read_text(encoding="utf-8"))
        chapters = [
            output for output in production["outputs"]
            if output["id"].startswith("ordivon-book-v0-chapter-")
        ]
        self.assertEqual(len(chapters), 7)
        self.assertEqual(
            {o["sourceCarrier"] for o in chapters},
            {"story.mdx", *{f"chapter-{n:02d}.mdx" for n in range(2, 8)}},
        )
        self.assertEqual(_validate_production_semantics(path, production, claims, None), [])
        corrupted = copy.deepcopy(production)
        next(o for o in corrupted["outputs"] if o["id"] == "ordivon-book-v0-chapter-7-zh")["blobDigest"] = "sha256:" + "0" * 64
        self.assertTrue(any("digest mismatch" in error for error in _validate_production_semantics(path, corrupted, claims, None)))

    def test_future_horizon_output_is_bound_to_real_repository_bytes(self) -> None:
        root = ROOT / "productions/ordivon-book-v0"
        path = root / "production.json"
        production = json.loads(path.read_text(encoding="utf-8"))
        claims = json.loads((root / "claims.json").read_text(encoding="utf-8"))
        output = next(row for row in production["outputs"] if row["id"] == "ordivon-book-v0-future-horizon-laboratory-zh")
        self.assertEqual(output["sourceCarrier"], "future-horizon-laboratory.mdx")
        self.assertEqual(_validate_production_semantics(path, production, claims, None), [])
        incorrect = copy.deepcopy(production)
        next(row for row in incorrect["outputs"] if row["id"] == output["id"])["blobDigest"] = "sha256:" + "0" * 64
        self.assertTrue(any("digest mismatch" in reason for reason in _validate_production_semantics(path, incorrect, claims, None)))

    def test_exact_source_carrier_refines_schema_only_check(self) -> None:
        root = ROOT / "productions/fishing-fable-lego-study-r1"
        path = root / "production.json"
        production = json.loads(path.read_text(encoding="utf-8"))
        claims = json.loads((root / "claims.json").read_text(encoding="utf-8"))
        self.assertIn("reconstructed", production["sourceBindings"][0]["role"])

        # A0: a forged, syntactically valid digest passes the generic JSON Schema.
        corrupted = copy.deepcopy(production)
        corrupted["outputs"][0]["blobDigest"] = "sha256:" + "0" * 64
        self.assertEqual(list(_validator("production.schema.json").iter_errors(corrupted)), [])
        # A1: the owner-native exact-byte verifier rejects this concrete counterexample.
        self.assertTrue(any("digest mismatch" in e
                            for e in _validate_production_semantics(path, corrupted, claims, None)))

        unbound_carrier = copy.deepcopy(production)
        unbound_carrier["outputs"][0]["sourceCarrier"] = "unlisted-source.md"
        self.assertTrue(any("not a declared source" in e
                            for e in _validate_production_semantics(path, unbound_carrier, claims, None)))

        missing_digest = copy.deepcopy(production)
        del missing_digest["outputs"][0]["blobDigest"]
        self.assertTrue(list(_validator("production.schema.json").iter_errors(missing_digest)))
        self.assertTrue(any("requires blobDigest" in e
                            for e in _validate_production_semantics(path, missing_digest, claims, None)))

        unbound_claim = copy.deepcopy(claims)
        unbound_claim["claims"][0]["source"]["binding"] = "undeclared-owner"
        self.assertTrue(any("unknown binding" in e
                            for e in _validate_production_semantics(path, production, unbound_claim, None)))

    def test_output_carrier_schema_and_consumer_byte_falsification(self) -> None:
        import tempfile
        from pathlib import Path

        base = ROOT / "productions/studio-expression-card"
        original = json.loads((base / "production.json").read_text(encoding="utf-8"))
        claims = json.loads((base / "claims.json").read_text(encoding="utf-8"))
        self.assertEqual(list(_validator("production.schema.json").iter_errors(original)), [])
        self.assertEqual(_validate_production_semantics(base / "production.json", original, claims, None), [])
        with tempfile.TemporaryDirectory() as directory:
            # A real consumer under the selected Production root, independent
            # of JSON schema's purely structural checks.
            from unittest import mock

            test_root = Path(directory)
            (test_root / "out").mkdir()
            (test_root / "out/card.png").write_bytes(b"forged output")
            counterfeit = copy.deepcopy(original)
            counterfeit["outputs"][0]["outputCarrier"] = "out/card.png"
            fake_production_path = test_root / "production.json"
            with mock.patch("ordivon_studio.production_validation.ROOT", test_root):
                self.assertEqual(
                    list(_validator("production.schema.json").iter_errors(counterfeit)), []
                )
                errors = _validate_production_semantics(
                    fake_production_path, counterfeit, claims, None, media_root=test_root
                )
                self.assertTrue(any("outputCarrier digest mismatch" in e for e in errors), errors)

                escaped = copy.deepcopy(counterfeit)
                escaped["outputs"][0]["outputCarrier"] = "../outside.png"
                errors = _validate_production_semantics(
                    fake_production_path, escaped, claims, None, media_root=test_root
                )
                self.assertTrue(any("invalid outputCarrier path" in e for e in errors))

            double_carrier = copy.deepcopy(original)
            double_carrier["outputs"][0]["sourceCarrier"] = "story.mdx"
            self.assertTrue(list(_validator("production.schema.json").iter_errors(double_carrier)))

    def test_local_claims_require_exact_historical_git_witness(self) -> None:
        production_root = ROOT / "productions/fishing-fable-lego-study-r1"
        production_path = production_root / "production.json"
        production = json.loads(production_path.read_text(encoding="utf-8"))
        claims = json.loads((production_root / "claims.json").read_text(encoding="utf-8"))
        self.assertEqual(_validate_production_semantics(production_path, production, claims, None), [])

        # Missing SHA is a FAIL for a local binding, not a quiet test skip.
        stale = copy.deepcopy(production)
        stale["sourceBindings"][0]["revision"] = "0" * 40
        errors = _validate_production_semantics(production_path, stale, claims, None)
        self.assertTrue(any("local source revision unavailable" in e for e in errors))

        # The current worktree contains this file, but the frozen prior
        # source revision did not. Historical existence cannot be inferred.
        false_history = copy.deepcopy(claims)
        false_history["claims"][0]["source"]["path"] = (
            "capabilities/media/productions/fishing-fable-lego-study-r1/"
            "formal-writing-contracts-r1.md"
        )
        errors = _validate_production_semantics(production_path, production, false_history, None)
        self.assertTrue(any("historical source missing" in e for e in errors))

    def test_repository_models_are_valid(self) -> None:
        with self.subTest(contract="assetless writing witness"):
            production_root = ROOT / "productions/browser-perception-note"
            production = json.loads((production_root / "production.json").read_text(encoding="utf-8"))
            self.assertNotIn("assets", production["sources"])
            self.assertFalse((production_root / "assets.json").exists())
        with self.subTest(contract="native repository validation"):
            self.assertEqual(validate_repository(ROOT), [])

    def test_missing_explicit_source_tree_is_not_a_valid_repository(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            self.assertTrue(any("production source directory is missing" in e
                                for e in validate_repository(Path(directory))))

    def test_production_cognition_uses_protocol_sections_without_second_manifest(self) -> None:
        path = ROOT / "productions/runtime-introduction/cognition.md"
        self.assertEqual(_validate_cognition_record(path), [])
        production = json.loads((ROOT / "productions/runtime-introduction/production.json").read_text(encoding="utf-8"))
        self.assertEqual(production["sources"]["cognition"], "cognition.md")

    def test_working_profile_does_not_force_video_shape_on_writing(self) -> None:
        production = json.loads((ROOT / "productions/runtime-introduction/production.json").read_text(encoding="utf-8"))
        production["workingProfile"] = {}
        errors = list(_validator("production.schema.json").iter_errors(production))
        self.assertEqual(errors, [])

    def test_cognition_rejects_missing_protocol_stage(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cognition.md"
            path.write_text("## FRAME\n\n## BIND\n", encoding="utf-8")
            errors = _validate_cognition_record(path)
            self.assertTrue(any("missing cognition section EXPRESS" in error for error in errors))


    def test_receipt_references_are_only_enveloped_records(self) -> None:
        production = json.loads((ROOT / "productions/archive-archipelago-001/production.json").read_text(encoding="utf-8"))
        self.assertIn("evidence", production["sources"])
        self.assertGreater(len(production["sources"]["evidence"]), 0)
        for relative_path in production["sources"]["receipts"]:
            receipt = json.loads((ROOT / "productions/archive-archipelago-001" / relative_path).read_text(encoding="utf-8"))
            self.assertEqual(receipt.get("schemaVersion"), 1, relative_path)
            self.assertIsInstance(receipt.get("kind"), str, relative_path)
            self.assertTrue(receipt["kind"], relative_path)

    def test_source_documents_do_not_claim_asset_manifest_semantics(self) -> None:
        for production_id in ["live-relay-001", "ordivon-system-constellation-atlas"]:
            production = json.loads((ROOT / "productions" / production_id / "production.json").read_text(encoding="utf-8"))
            self.assertNotIn("assets", production["sources"])
            self.assertGreater(len(production["sources"]["sourceDocuments"]), 0)
            for relative_path in production["sources"]["sourceDocuments"]:
                self.assertTrue((ROOT / "productions" / production_id / relative_path).is_file())

    def test_current_claim_contract_replaces_legacy_boundary_shape(self) -> None:
        validator = _validator("claims.schema.json")
        for production_id in ["convergence-object-001", "ordivon-system-constellation-atlas"]:
            claims = json.loads((ROOT / "productions" / production_id / "claims.json").read_text(encoding="utf-8"))
            self.assertEqual(list(validator.iter_errors(claims)), [])
            self.assertEqual(claims["productionId"], production_id)
            for claim in claims["claims"]:
                self.assertNotIn("allowedMeaning", claim)
                self.assertNotIn("boundary", claim)

    def test_declared_media_assets_still_fail_schema_when_invalid(self) -> None:
        assets = json.loads((ROOT / "productions/runtime-introduction/assets.json").read_text(encoding="utf-8"))
        assets["assets"][0].pop("rights")
        errors = list(_validator("asset.schema.json").iter_errors(assets))
        self.assertTrue(any("rights" in error.message for error in errors))

    def test_active_cognition_is_bounded_frontier_with_historical_link(self) -> None:
        active = ROOT / "productions/runtime-introduction/cognition.md"
        history = ROOT / "productions/runtime-introduction/history/cognition-through-p4.md"
        self.assertEqual(_validate_cognition_record(active), [])
        self.assertTrue(history.is_file())
        self.assertLess(len(active.read_text(encoding="utf-8").split()), 700)
        self.assertGreater(len(history.read_text(encoding="utf-8").split()), len(active.read_text(encoding="utf-8").split()) * 2)

    def test_receipt_rejects_identity_drift(self) -> None:
        receipt = copy.deepcopy(RECEIPT)
        receipt["evidence"]["jobId"] = "job-different"
        errors = _validate_runtime_receipt(Path("receipt.json"), receipt)
        self.assertTrue(any("jobId does not match" in error for error in errors))

    def test_runtime_receipt_rejects_structurally_valid_trace_contradictions(self) -> None:
        cases = (
            ("foreign attempt", lambda r: r["execution"]["observations"][0].update(attemptId="attempt-foreign")),
            ("unknown status", lambda r: r["execution"]["observations"][0].update(status="invented")),
            ("no terminal observation", lambda r: r["execution"]["observations"][-1].update(status="working")),
            ("premature terminal observation", lambda r: r["execution"]["observations"][0].update(status="succeeded")),
            ("backward progress", lambda r: r["execution"]["observations"][2].update(completedSteps=0)),
            ("backward revision", lambda r: r["execution"]["observations"][2].update(progressRevision=1)),
            ("backward time", lambda r: r["execution"]["observations"][2].update(elapsedMs=1)),
            ("inconsistent total", lambda r: r["execution"]["observations"][1].update(totalSteps=4)),
            ("terminal incomplete", lambda r: r["execution"]["observations"][-1].update(completedSteps=2)),
            ("terminal exit mismatch", lambda r: r["execution"]["observations"][-1].update(exitCode=1)),
            ("terminal elapsed mismatch", lambda r: r["execution"]["observations"][-1].update(elapsedMs=9999)),
            ("foreign terminal artifact", lambda r: r["evidence"]["terminalArtifactIds"].__setitem__(0, "attempt-foreign.stdout")),
            ("current step outside plan", lambda r: r["execution"]["observations"][0].update(currentStepIndex=3)),
            ("artifact digest mismatch", lambda r: r["evidence"].update(digest="sha256:" + "0" * 64)),
            ("missing terminal carrier", lambda r: r["evidence"]["terminalArtifactIds"].pop()),
            ("unclean process tree", lambda r: r["evidence"].update(processTreeDisposition="unknown")),
            ("evidence failure", lambda r: r["evidence"].update(executionDisposition="failed")),
            ("uncommitted delivery", lambda r: r["evidence"].update(deliveryDisposition="pending")),
        )
        self.assertEqual(_validate_runtime_receipt(Path("receipt.json"), RECEIPT), [])
        for label, mutate in cases:
            with self.subTest(label=label):
                receipt = copy.deepcopy(RECEIPT)
                mutate(receipt)
                self.assertEqual(list(_validator("runtime-demo-receipt.schema.json").iter_errors(receipt)), [])
                self.assertTrue(_validate_runtime_receipt(Path("receipt.json"), receipt), label)

    def test_repository_reports_malformed_receipt_without_semantic_crash(self) -> None:
        from unittest.mock import patch

        from ordivon_studio import models

        read_bytes = Path.read_bytes
        for field, invalid in (("execution", []), ("presentation", None), ("diff", {"changedPaths": [{}]})):
            with self.subTest(field=field):
                receipt = copy.deepcopy(RECEIPT)
                receipt[field] = invalid

                def selected_read(path: Path):
                    return (json.dumps(receipt).encode() if path.name == "runtime-demo.receipt.json"
                            else read_bytes(path))

                with patch.object(Path, "read_bytes", selected_read):
                    errors = models.validate_repository(ROOT)
                self.assertTrue(any("runtime-demo.receipt.json" in error for error in errors), errors)

    def test_receipt_rejects_private_paths(self) -> None:
        receipt = copy.deepcopy(RECEIPT)
        receipt["presentation"][0]["detail"] = "/root/private/source"
        errors = _validate_runtime_receipt(Path("receipt.json"), receipt)
        self.assertTrue(any("private material" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
