import ast
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def imports_retired_delivery(source: str, filename: str = "<fixture>") -> bool:
    for node in ast.walk(ast.parse(source, filename=filename)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        if any(name.split(".", 1)[0] == "artifact_delivery" for name in names):
            return True
    return False


class ArtifactVerificationDecompositionA5Tests(unittest.TestCase):
    def test_verification_package_has_stage_and_evidence_owners(self):
        for relative in (
            "artifact_verification/__init__.py",
            "artifact_verification/evidence.py",
            "artifact_verification/stage.py",
        ):
            with self.subTest(relative=relative):
                self.assertTrue((ROOT / relative).is_file(), relative)

    def test_verification_package_does_not_import_delivery_monolith(self):
        for relative in (
            "artifact_verification/evidence.py",
            "artifact_verification/stage.py",
            "artifact_verifiers/presentation/inspection.py",
            "artifact_verifiers/presentation/semantics.py",
            "artifact_verifiers/presentation/gate.py",
            "artifact_verifiers/document/semantics.py",
            "artifact_verifiers/document/dependencies.py",
            "artifact_verifiers/pdf/structural.py",
            "artifact_verifiers/pdf/conformance.py",
            "artifact_verifiers/pdf/toolchain.py",
            "artifact_verifiers/openxml/validator.py",
            "artifact_verifiers/openxml/toolchain.py",
        ):
            with self.subTest(relative=relative):
                source = (ROOT / relative).read_text(encoding="utf-8")
                self.assertFalse(imports_retired_delivery(source, relative), relative)

    def test_retired_delivery_import_oracle_distinguishes_static_imports_from_text(self):
        cases = (
            ("import artifact_delivery", True),
            ("import artifact_delivery as delivery", True),
            ("import os, artifact_delivery", True),
            ("import artifact_delivery.submodule", True),
            ("from artifact_delivery import build", True),
            ("from artifact_delivery.submodule import build", True),
            ("import artifact_delivery_helper", False),
            ("from artifact_delivery_helper import build", False),
            ("# import artifact_delivery", False),
            ('"from artifact_delivery import build"', False),
            ("from .artifact_delivery import build", False),
            ("import json", False),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                self.assertEqual(imports_retired_delivery(source), expected)

    def test_gate_receipt_writes_and_validates_local_vsa(self):
        from artifact_trust.vsa import LOCAL_VSA_VERIFIER_ID
        from artifact_verification.evidence import write_gate_receipt

        profile = ROOT / "artifact-delivery/examples/pdu-sdu-presentation-r1.json"
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            subject = root / "subject.pptx"
            subject.write_bytes(b"not-a-real-pptx-but-digest-bound")
            receipt = write_gate_receipt(
                root / "evidence",
                "profileSchema",
                subject,
                profile,
                {
                    "status": "PASS",
                    "boundary": "unit evidence only",
                },
                LOCAL_VSA_VERIFIER_ID,
                {"unit": "1"},
            )
            self.assertEqual(receipt["status"], "PASS", receipt)
            self.assertEqual(receipt["verificationResult"], "PASSED")
            self.assertTrue((root / "evidence/profileSchema.raw.json").is_file())
            self.assertTrue((root / "evidence/profileSchema.vsa.json").is_file())
            self.assertEqual(receipt["vsaValidation"]["status"], "PASS")

    def test_stage_public_api_is_owned_by_verification_package(self):
        from artifact_verification import VerificationStageHooks, execute_verify_stage
        self.assertTrue(callable(execute_verify_stage))
        self.assertTrue(hasattr(VerificationStageHooks, "__dataclass_fields__"))


if __name__ == "__main__":
    unittest.main()
