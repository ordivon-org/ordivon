from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "evidence" / "index.json"
SCRIPT = ROOT / "scripts" / "check_evidence.py"

spec = importlib.util.spec_from_file_location("harness_check_evidence", SCRIPT)
assert spec is not None and spec.loader is not None
check_evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_evidence)

EXPECTED = {
    "harness.research.campaign3-rich-effect-owner-capture-v1": (
        "harness-campaign3-rich-effect-owner-v1-capture.json",
        "historical",
        "786d64a7cfb21d52e9e541331c3db67a9edd4f29",
        "5695253f4148536178e7e579624762d27af68f541632121e3dd507f1d2a1f698",
    ),
    "harness.research.campaign3-rich-effect-owner-result-v1": (
        "harness-campaign3-rich-effect-owner-v1-result.json",
        "historical",
        "786d64a7cfb21d52e9e541331c3db67a9edd4f29",
        "bd251924d98b9cd25bb76fd0496bdfd51f485d86a878767ef45533a2aedc7c4d",
    ),
    "harness.research.campaign5-provider-route-preservation-v1": (
        "harness-campaign5-provider-route-preservation-v1-result.json",
        "historical",
        "a1a61430047dfa0c43fb2f32d1d2529d57c19018",
        "0693df87e7541a5589ba865e17937b46e79fb2f25bb7175b3856cae682ff0aa1",
    ),
    "harness.execution.current-no-tool-conclusion-control-repair-v1": (
        "harness-current-no-tool-conclusion-control-repair-v1.json",
        "historical",
        "8925fdba026cdef4f9d8969fae244ee3e5e46730",
        "d455cc726e6356e4463a6c7463d9573d3d2730c88b78723fa362129159b7b4ae",
    ),
    "harness.execution.first-interface-owner-composition-atlas-v1": (
        "harness-first-interface-owner-composition-atlas-v1.json",
        "historical",
        "792cd48cc9fbdddb7431462876d8e57d8f003643",
        "c14b0b932ed15a0f7483a69191a8b3c6f6cd1030377c2138e92d5c227363d329",
    ),
    "harness.execution.first-interface-owner-bridges-v2": (
        "harness-first-interface-owner-bridges-v2.json",
        "historical",
        "0cfed2338a28be428c11816668651463cd9ccb8b",
        "2e5590de07107d84718c3c903f151a64fd29764dd0ad8d930d67ed761f047083",
    ),
    "harness.execution.first-interface-owner-bridges-v3": (
        "harness-first-interface-owner-bridges-v3.json",
        "historical",
        "00edab4e4f6aeac395c9de3ab6a300162e56f6c1",
        "1f2abd65f175ddfff851dbdd6d568c89f422ee77e0c16d6f7908670e8f9dd66a",
    ),
    "harness.execution.first-interface-owner-bridges-v4": (
        "harness-first-interface-owner-bridges-v4.json",
        "historical",
        "f4b05bb38ef7bff10f889df69611de6aaff3a40c",
        "3a2bd1a860714b27672fa228dd25b6660bb318a75320deb18292c4461c49404d",
    ),
    "harness.execution.first-interface-owner-bridges-v5": (
        "harness-first-interface-owner-bridges-v5.json",
        "historical",
        "233bb6354f81eff070996cef898b91726857ca8e",
        "2a2c8eaf2f38af01e129d0a24cdcb1dc406e97a659f42d8cf1cb32f32dde634e",
    ),
    "harness.execution.source-reconciliation-structured-observation-v1": (
        "harness-source-reconciliation-structured-observation-v1.json",
        "historical",
        "e983c79f5582160b37ac56c1898efa80e486880d",
        "db9d22a113a1e7b5f4f4ea882d71e6aec91da2a6e61c16f5dc0abd8e821b28ea",
    ),
    "harness.execution.capability-environment-v1": (
        "harness-capability-environment-v1.json",
        "historical",
        "830dd160b1025928521204f4713cbe0e1bbbf589",
        "aa7d2c696268b218fd32ea09edaa27699d444da2632943b9824cd828a137209e",
    ),
    "harness.execution.current-affordance-compact-v2": (
        "harness-current-affordance-compact-v2.json",
        "historical",
        "17e8943edb16c0f586d5a8d022c63590755a7d6b",
        "e3a24628400842fcb9563969101b2ab7335326c2bb90128b14c51a2bf41c3598",
    ),
    "harness.recovery.unreachable-abandonment-retirement-v1": (
        "harness-unreachable-abandonment-retirement-v1.json",
        "historical",
        "46030ae7d5725cffcad4686707d391ba29fd7f01",
        "f0f415fe6677b2d1a8089510ac83c8a5b7a3f5a51a064aaf65e21ef0ffd3d6b1",
    ),
}


class EvidenceIndexTypedIngestionTests(unittest.TestCase):
    def _entries(self) -> dict[str, dict[str, object]]:
        raw = json.loads(INDEX.read_text(encoding="utf-8"))
        return {entry["claimId"]: entry for entry in raw["entries"]}

    def test_expected_projection_entries_are_bound_without_rewriting_bytes(self) -> None:
        entries = self._entries()
        for claim_id, (filename, status, revision, digest) in EXPECTED.items():
            entry = entries[claim_id]
            self.assertEqual(entry["file"], filename)
            self.assertEqual(entry["status"], status)
            self.assertEqual(entry["implementationRevision"], revision)
            self.assertEqual(entry["revisionBinding"], "index-creation-lineage")
            actual = hashlib.sha256((ROOT / "evidence" / filename).read_bytes()).hexdigest()
            self.assertEqual(actual, digest)

    def test_ts11_stale_verified_receipt_is_historical(self) -> None:
        entry = self._entries()["harness.tool-surface.ts11-turn-working-set"]
        self.assertEqual(entry["status"], "historical")
        self.assertEqual(
            entry["implementationRevision"],
            "a57963c476d366aea0d73d96cddd223f3bd5dbaf",
        )

    def test_legacy_embedded_binding_stays_exact(self) -> None:
        entries = self._entries()
        entry = next(item for item in entries.values() if "revisionBinding" not in item)
        filename = str(entry["file"])
        revision = str(entry["implementationRevision"])
        receipt = json.loads((ROOT / "evidence" / filename).read_text(encoding="utf-8"))
        validator = check_evidence._validate_embedded_revision_binding
        self.assertEqual(validator(filename, receipt, revision), [])
        errors = validator(filename, receipt, "0" * 40)
        self.assertTrue(any("revision mismatch" in error for error in errors))

    def test_legacy_source_identity_stable_when_git_history_depth_changes(self) -> None:
        # The original source tree exists under src/ordivon_harness, not the
        # integrated services/harness/src/ordivon_harness path. Its standing
        # must not change if the same checkout exposes its earlier parents.
        import os
        from unittest.mock import patch

        source = "786d64a7cfb21d52e9e541331c3db67a9edd4f29"
        self.assertTrue(check_evidence._is_original_harness_source_revision(source))
        for name, override in (
            ("caller-history", {}),
            ("complete-history", {"GIT_SHALLOW_FILE": "/dev/null", "GIT_NO_LAZY_FETCH": "1"}),
        ):
            with self.subTest(graph=name), patch.dict(os.environ, override):
                self.assertTrue(check_evidence._is_original_harness_source_revision(source))
                current, evidence = check_evidence._verified_revision_is_current(source)
                self.assertFalse(current)
                self.assertEqual(evidence, [check_evidence._SOURCE_HISTORY_BOUNDARY_INVALIDATOR])
        self.assertFalse(check_evidence._is_original_harness_source_revision("HEAD"))

    def test_foreign_git_history_never_certifies_current_implementation(self) -> None:
        # After independent-repository import, the old Git objects are NOT
        # ancestors of monorepo HEAD. Their original source files may remain
        # archived, but they cannot certify current installation or behavior.
        revisions = {item[2] for item in EXPECTED.values()}
        revisions.add("a57963c476d366aea0d73d96cddd223f3bd5dbaf")
        for revision in sorted(revisions):
            with self.subTest(revision=revision):
                current, invalidating = check_evidence._verified_revision_is_current(revision)
                self.assertFalse(current)
                self.assertEqual(
                    invalidating,
                    [check_evidence._SOURCE_HISTORY_BOUNDARY_INVALIDATOR],
                )

    def test_full_git_log_legacy_creation_does_not_replace_canonical_import(self) -> None:
        """Imported archive bytes are tied to import cut in any Git history."""
        from unittest.mock import patch

        filename, _status, legacy_revision, _digest = EXPECTED[
            "harness.research.campaign3-rich-effect-owner-capture-v1"
        ]
        external_legacy_creation = "b5cc105a0edddc740c16528a3c68e53e0505e691"
        with patch.object(
            check_evidence,
            "_git_creation_revisions",
            return_value=[external_legacy_creation],
        ) as creation:
            self.assertEqual(
                check_evidence._validate_index_creation_lineage_binding(
                    filename, legacy_revision, historical=True
                ),
                [],
            )
            # For an explicitly indexed, pre-import archived source the
            # changing "git log --diff-filter=A" result is NOT the authority.
            creation.assert_not_called()
            self.assertTrue(
                check_evidence._validate_index_creation_lineage_binding(
                    filename, legacy_revision, historical=False
                )
            )
        with patch.object(check_evidence, "_git_file_bytes", return_value=b"tampered"):
            errors = check_evidence._validate_index_creation_lineage_binding(
                filename, legacy_revision, historical=True
            )
            self.assertTrue(any("bytes changed" in item for item in errors))

    def test_scoped_foreign_git_history_is_not_implementation_diff(self) -> None:
        source = "9d936e98d8c02772aa2becc924ba9006c71aa989"
        digest = "sha256:4cc6d831b89db3b09f716fff844601eb39196be13410c45ee1b12d3e7c27c829"
        for scope in (
            ("src/ordivon_harness/adaptive_edit.py",),
            ("src/ordivon_harness/lsp_workspace_edit.py",),
        ):
            current, invalidating = check_evidence._verified_revision_is_current(
                source,
                scope,
                runtime_dependency_closure_digest=digest,
            )
            self.assertFalse(current)
            self.assertEqual(
                invalidating,
                [check_evidence._SOURCE_HISTORY_BOUNDARY_INVALIDATOR],
            )

    def test_scoped_implementation_paths_are_validated_conservatively(self) -> None:
        normalize = check_evidence._normalize_implementation_paths
        accepted = normalize(
            [
                "src/ordivon_harness/adaptive_edit.py",
                "src/ordivon_harness/ordivon/",
            ]
        )
        self.assertEqual(
            accepted,
            (
                "src/ordivon_harness/adaptive_edit.py",
                "src/ordivon_harness/ordivon/",
            ),
        )
        for invalid in (
            [],
            ["docs/"],
            ["src/ordivon_harness/adaptive_edit.py", "pyproject.toml"],
            ["../src/"],
        ):
            with self.assertRaises(ValueError):
                normalize(invalid)

    def test_scoped_receipts_share_only_byte_identical_lock_derivations(self) -> None:
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from unittest.mock import patch

        groups = {}
        for row in self._entries().values():
            if row.get("runtimeDependencyClosureDigest") and row["status"] == "historical":
                lock = check_evidence._git_file_bytes(row["implementationRevision"], "uv.lock")
                groups.setdefault(lock, []).append(row)
        same = next(rows for rows in groups.values() if len(rows) >= 2)
        other = next(
            rows[0] for rows in groups.values()
            if rows[0]["runtimeDependencyClosureDigest"] != same[0]["runtimeDependencyClosureDigest"]
        )
        rows = [same[0], dict(same[1]), other]
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary)
            for row in rows:
                (evidence / row["file"]).write_bytes((ROOT / "evidence" / row["file"]).read_bytes())
            for forged in (False, True):
                if forged:
                    rows[1]["runtimeDependencyClosureDigest"] = other["runtimeDependencyClosureDigest"]
                (evidence / "index.json").write_text(json.dumps({
                    "kind": "ordivon.harness-evidence-index", "entries": rows,
                }), encoding="utf-8")
                output, errors = StringIO(), StringIO()
                with (
                    self.subTest(forged=forged),
                    patch.object(check_evidence, "EVIDENCE", evidence),
                    patch.object(check_evidence.tomllib, "loads", wraps=check_evidence.tomllib.loads) as parses,
                    redirect_stdout(output), redirect_stderr(errors),
                ):
                    self.assertEqual(check_evidence.main(), int(forged))
                    self.assertEqual(parses.call_count, 2)
                    if forged:
                        self.assertEqual(len(errors.getvalue().splitlines()), 1)
                        self.assertIn(rows[1]["claimId"], errors.getvalue())
                    else:
                        self.assertIn("historical_receipts=3 verified_receipts=0", output.getvalue())

    def test_scoped_historical_evidence_retains_digest_but_does_not_promote(self) -> None:
        entries = self._entries()
        old_digest = "sha256:4cc6d831b89db3b09f716fff844601eb39196be13410c45ee1b12d3e7c27c829"
        scoped = [
            entry
            for entry in entries.values()
            if "implementationPaths" in entry
            and entry.get("runtimeDependencyClosureDigest") == old_digest
        ]
        self.assertEqual(len(scoped), 9)
        for entry in scoped:
            self.assertEqual(entry.get("status"), "historical", entry.get("claimId"))
            self.assertNotIn("pyproject.toml", entry["implementationPaths"])
            self.assertNotIn("uv.lock", entry["implementationPaths"])
            current, invalidating = check_evidence._verified_revision_is_current(
                str(entry["implementationRevision"]),
                tuple(entry["implementationPaths"]),
                runtime_dependency_closure_digest=str(entry["runtimeDependencyClosureDigest"]),
            )
            self.assertFalse(current, entry.get("claimId"))
            self.assertEqual(
                invalidating,
                [check_evidence._SOURCE_HISTORY_BOUNDARY_INVALIDATOR],
                entry.get("claimId"),
            )
        current_digest = check_evidence._runtime_dependency_closure_digest("HEAD")
        self.assertRegex(current_digest, r"\Asha256:[0-9a-f]{64}\Z")
        self.assertNotEqual(current_digest, old_digest)

    def test_scoped_runtime_dependency_digest_fails_closed_on_same_repo_revision(self) -> None:
        scope = ("src/ordivon_harness/adaptive_edit.py",)
        with self.assertRaisesRegex(ValueError, "differs from its implementation revision"):
            check_evidence._verified_revision_is_current(
                "HEAD",
                scope,
                runtime_dependency_closure_digest="sha256:" + "0" * 64,
            )

    def test_index_creation_lineage_binding_accepts_exact_and_rejects_nonancestor(self) -> None:
        validator = check_evidence._validate_index_creation_lineage_binding
        for filename, status, revision, _digest in EXPECTED.values():
            self.assertEqual(status, "historical")
            self.assertEqual(validator(filename, revision, historical=True), [])
            self.assertTrue(
                validator(filename, revision, historical=False),
                "the same historical revision must NOT be admitted as current",
            )
        current_head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        ).stdout.strip()
        filename = "harness-campaign3-rich-effect-owner-v1-capture.json"
        from unittest.mock import patch

        # A shallow Workspace can treat HEAD as the creation commit. Test the
        # negative merge-base *decision* deterministically instead of assuming
        # the checkout contains the full upstream Git DAG. Historical positive
        # origin/byte binding above remains a real Git consumer.
        original_run = subprocess.run
        rejected_ancestry: list[list[str]] = []

        def nonancestor_git_witness(argv, **kwargs):
            if argv[:3] == ["git", "merge-base", "--is-ancestor"]:
                rejected_ancestry.append(argv)
                return subprocess.CompletedProcess(argv, returncode=1)
            return original_run(argv, **kwargs)

        with (
            patch.object(check_evidence, "_git_creation_revisions", return_value=[current_head]),
            patch.object(check_evidence.subprocess, "run", side_effect=nonancestor_git_witness),
        ):
            errors = validator(filename, current_head, historical=True)
        self.assertEqual(len(rejected_ancestry), 1)
        self.assertTrue(any("ancestor" in error for error in errors))

        # Only this one exact monorepo importer allows HISTORICAL retention.
        with patch.object(check_evidence, "_HARNESS_HISTORICAL_IMPORT", "0" * 40):
            self.assertTrue(
                validator(
                    filename,
                    EXPECTED["harness.research.campaign3-rich-effect-owner-capture-v1"][2],
                    historical=True,
                )
            )
        # Byte substitution must fail, even though historical retention has no
        # right to certify the original independent repository ancestry.
        with patch.object(check_evidence, "_git_file_bytes", return_value=b"tampered"):
            self.assertTrue(
                any(
                    "bytes changed" in error
                    for error in validator(
                        filename,
                        EXPECTED["harness.research.campaign3-rich-effect-owner-capture-v1"][2],
                        historical=True,
                    )
                )
            )
        # Source identity is NOT just a forty-character string. The original
        # independent Git DAG must certify the referenced creation ancestry.
        self.assertTrue(validator(filename, "0" * 40, historical=True))
        # A syntactically valid REAL old-source commit from AFTER this receipt
        # was created still cannot impersonate its implementation predecessor.
        self.assertTrue(
            any(
                "original-repository ancestor" in error
                for error in validator(
                    filename,
                    check_evidence._HARNESS_ORIGINAL_SOURCE_CUT,
                    historical=True,
                )
            )
        )
        with patch.object(
            check_evidence, "_historical_source_checkout", side_effect=OSError("source unavailable")
        ):
            self.assertTrue(
                any(
                    "cannot qualify pinned original independent Harness source" in error
                    for error in validator(
                        filename,
                        EXPECTED["harness.research.campaign3-rich-effect-owner-capture-v1"][2],
                        historical=True,
                    )
                )
            )
        with patch.object(check_evidence, "_HARNESS_ORIGINAL_SOURCE_CUT", "0" * 40):
            self.assertTrue(
                validator(
                    filename,
                    EXPECTED["harness.research.campaign3-rich-effect-owner-capture-v1"][2],
                    historical=True,
                )
            )

    def test_environment_and_h1_profiles_are_historical_after_plugin_h2(self) -> None:
        entries = self._entries()
        foreign = check_evidence._SOURCE_HISTORY_BOUNDARY_INVALIDATOR

        def assert_historical(entry: dict, expected_paths: tuple[str, ...]) -> None:
            self.assertEqual(entry["status"], "historical")
            scoped = entry.get("implementationPaths")
            digest = entry.get("runtimeDependencyClosureDigest")
            current, invalidating = check_evidence._verified_revision_is_current(
                str(entry["implementationRevision"]),
                tuple(scoped) if isinstance(scoped, list) else None,
                runtime_dependency_closure_digest=digest if isinstance(digest, str) else None,
            )
            self.assertFalse(current)
            if foreign in invalidating:
                # Original standalone Git history is NOT monorepo ancestry.
                # Never fabricate an old->new implementation diff.
                self.assertEqual(invalidating, [foreign])
            else:
                for path in expected_paths:
                    self.assertIn(path, invalidating)

        assert_historical(
            entries["harness.environment.python-3.14.7-upgrade"],
            ("pyproject.toml",),
        )
        assert_historical(
            entries["harness.environment.post-skills-extraction-python-3.14.7"],
            ("src/ordivon_harness/agent_plugin.py",),
        )

        h1 = entries["harness.composition.agent-plugin-h1"]
        h1_receipt = json.loads(
            (ROOT / "evidence" / "harness-agent-plugin-h1-acceptance-20260922.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(h1_receipt["composition"]["pluginStandard"], "Agent Plugins v1")
        self.assertFalse(h1_receipt["composition"]["effectfulToolsAdmitted"])
        assert_historical(
            h1,
            ("src/ordivon_harness/agent_run.py", "src/ordivon_harness/plugin_gateway_effect.py"),
        )

        h2 = entries["harness.composition.agent-plugin-h2-durable-gateway-effects"]
        h2_receipt = json.loads(
            (
                ROOT / "evidence" / "harness-agent-plugin-h2-durable-gateway-effects-20260922.json"
            ).read_text(encoding="utf-8")
        )
        self.assertTrue(h2_receipt["composition"]["durablePreDispatchIntent"])
        self.assertFalse(h2_receipt["composition"]["blindEffectRedispatchOnResponseLoss"])
        assert_historical(
            h2,
            (
                "src/ordivon_harness/ordivon/sqlite_runtime_bridge.py",
                "src/ordivon_harness/plugin_gateway_effect.py",
            ),
        )

        h2b = entries["harness.composition.agent-plugin-h2b-cooperative-cancellation"]
        self.assertIn("NOT current Harness qualification", h2b["scope"])
        self.assertEqual(
            h2b["implementationRevision"],
            "5c70231dcf118a338bc851c2a47eeee4e93b9f0e",
        )
        receipt = json.loads(
            (
                ROOT
                / "evidence"
                / "harness-agent-plugin-h2b-cooperative-cancellation-20260922.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(receipt["composition"]["controlTool"], "execution.cancel")
        self.assertFalse(receipt["composition"]["cancelAcknowledgementIsTerminalProof"])
        self.assertEqual(receipt["composition"]["nonTerminalReceiptStatus"], "cancel-requested")
        self.assertEqual(receipt["composition"]["runStopCodeUntilTerminalProof"], "cancel_unknown")
        self.assertEqual(
            receipt["runtimeDependencyClosureDigest"],
            "sha256:c24519d0fdfbbaf56233fb25568428ff6fbdf3dac962ea62e2b95590e1a2d7d5",
        )
        self.assertEqual(
            h2b["implementationPaths"],
            [
                "src/ordivon_harness/ordivon/sqlite_runtime_bridge.py",
                "src/ordivon_harness/plugin_gateway_effect.py",
            ],
        )
        self.assertEqual(
            h2b["runtimeDependencyClosureDigest"],
            receipt["runtimeDependencyClosureDigest"],
        )
        assert_historical(
            h2b,
            ("@runtime-dependency-closure",),
        )

    def test_owner_relative_git_paths_survive_identity_preserving_monorepo_import(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "source"
            target = base / "target"
            subprocess.run(["git", "init", "-q", "-b", "main", str(source)], check=True)
            subprocess.run(["git", "-C", str(source), "config", "user.name", "test"], check=True)
            subprocess.run(
                ["git", "-C", str(source), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            (source / "src").mkdir()
            (source / "scripts").mkdir()
            (source / "evidence").mkdir()
            (source / "src" / "a.py").write_text("VALUE = 1\n", encoding="utf-8")
            (source / "pyproject.toml").write_text("[project]\nname='probe'\n", encoding="utf-8")
            (source / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            (source / "scripts" / "harness_p0_scale_acceptance.py").write_text(
                "print('probe')\n", encoding="utf-8"
            )
            subprocess.run(["git", "-C", str(source), "add", "."], check=True)
            subprocess.run(
                ["git", "-C", str(source), "commit", "-q", "-m", "implementation"], check=True
            )
            implementation = subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
            ).strip()

            receipt_bytes = b'{"kind":"probe"}\n'
            (source / "evidence" / "receipt.json").write_bytes(receipt_bytes)
            subprocess.run(["git", "-C", str(source), "add", "evidence/receipt.json"], check=True)
            subprocess.run(["git", "-C", str(source), "commit", "-q", "-m", "evidence"], check=True)
            source_head = subprocess.check_output(
                ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
            ).strip()

            subprocess.run(["git", "init", "-q", "-b", "main", str(target)], check=True)
            subprocess.run(["git", "-C", str(target), "config", "user.name", "test"], check=True)
            subprocess.run(
                ["git", "-C", str(target), "config", "user.email", "test@example.invalid"],
                check=True,
            )
            (target / "README.md").write_text("# target\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(target), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(target), "commit", "-q", "-m", "root"], check=True)
            before = subprocess.check_output(
                ["git", "-C", str(target), "rev-parse", "HEAD"], text=True
            ).strip()
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(target),
                    "fetch",
                    "-q",
                    str(source),
                    f"{source_head}:refs/ordivon/import-sources/harness",
                ],
                check=True,
            )
            subprocess.run(["git", "-C", str(target), "read-tree", "--reset", before], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(target),
                    "read-tree",
                    "--prefix=services/harness/",
                    f"{source_head}^{{tree}}",
                ],
                check=True,
            )
            merge_tree = subprocess.check_output(
                ["git", "-C", str(target), "write-tree"], text=True
            ).strip()
            merge = subprocess.run(
                [
                    "git",
                    "-C",
                    str(target),
                    "commit-tree",
                    merge_tree,
                    "-p",
                    before,
                    "-p",
                    source_head,
                ],
                input="import harness\n",
                text=True,
                check=True,
                stdout=subprocess.PIPE,
            ).stdout.strip()
            subprocess.run(["git", "-C", str(target), "reset", "--hard", "-q", merge], check=True)

            owner_root = target / "services" / "harness"
            previous_root = check_evidence.ROOT
            previous_evidence = check_evidence.EVIDENCE
            check_evidence.ROOT = owner_root
            check_evidence.EVIDENCE = owner_root / "evidence"
            try:
                self.assertEqual(
                    check_evidence._git_file_bytes(implementation, "uv.lock"),
                    b"version = 1\n",
                )
                self.assertEqual(
                    check_evidence._git_file_bytes("HEAD", "uv.lock"),
                    b"version = 1\n",
                )
                self.assertEqual(
                    check_evidence._invalidating_paths(source_head, "HEAD"),
                    [],
                )
                self.assertEqual(
                    check_evidence._validate_index_creation_lineage_binding(
                        "receipt.json", implementation
                    ),
                    [],
                )

                (owner_root / "src" / "a.py").write_text("VALUE = 2\n", encoding="utf-8")
                subprocess.run(
                    ["git", "-C", str(target), "add", "services/harness/src/a.py"],
                    check=True,
                )
                subprocess.run(
                    ["git", "-C", str(target), "commit", "-q", "-m", "change owner source"],
                    check=True,
                )
                self.assertEqual(
                    check_evidence._invalidating_paths(source_head, "HEAD"),
                    ["src/a.py"],
                )
            finally:
                check_evidence.ROOT = previous_root
                check_evidence.EVIDENCE = previous_evidence

    def test_pinned_original_source_can_be_qualified_without_network_from_complete_git_graph(
        self,
    ) -> None:
        """Original pinned Git DAG is the trust anchor; no mutable remote HEAD."""
        from unittest.mock import patch

        source_cut = check_evidence._HARNESS_ORIGINAL_SOURCE_CUT
        locally_available = (
            subprocess.run(
                ["git", "--no-replace-objects", "cat-file", "-e", f"{source_cut}^{{tree}}"],
                cwd=ROOT,
                env={**check_evidence._original_source_git_environment(), "GIT_NO_LAZY_FETCH": "1"},
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )
        if not locally_available:
            self.skipTest("exact original Git object tree is not present locally")
        # No network access is permitted. Old clone-from-remote implementation
        # is RED here; a fully materialized content-addressed original DAG
        # is allowed only with exact pinned cut and independent Git object DB.
        check_evidence._historical_source_checkout.cache_clear()
        try:
            with patch.object(
                check_evidence,
                "_HARNESS_ORIGINAL_SOURCE_REPO",
                "file:///definitely-not-an-original-repository",
            ):
                repository = check_evidence._historical_source_checkout()
                self.assertEqual(
                    subprocess.check_output(
                        ["git", "--no-replace-objects", "rev-parse", "HEAD"],
                        cwd=repository,
                        text=True,
                    ).strip(),
                    source_cut,
                )
                self.assertFalse((repository / "objects/info/alternates").exists())
                actual = check_evidence._validate_original_historical_source(
                    "harness-campaign3-rich-effect-owner-v1-capture.json",
                    EXPECTED["harness.research.campaign3-rich-effect-owner-capture-v1"][2],
                    (
                        ROOT / "evidence/harness-campaign3-rich-effect-owner-v1-capture.json"
                    ).read_bytes(),
                )
                self.assertEqual(actual, [])
        finally:
            check_evidence._historical_source_checkout.cache_clear()

    def test_cold_fetch_selects_pinned_source_instead_of_remote_head(self) -> None:
        from unittest.mock import patch

        # Neither a local copy of the historical graph nor network is required.
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "carrier"
            subprocess.run(["git", "init", "-q", str(source)], check=True)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                    cwd=source, text=True,
                ).strip()

            package = source / "src/ordivon_harness"
            package.mkdir(parents=True)
            (package / "__init__.py").touch()
            git("add", "src")
            git("commit", "-qm", "source")
            cut = git("rev-parse", "HEAD")
            git("commit", "--allow-empty", "-qm", "unrelated tip")
            destination = Path(tmp) / "cold"
            with (
                patch.object(check_evidence, "_HARNESS_ORIGINAL_SOURCE_REPO", str(source)),
                patch.object(check_evidence, "_HARNESS_ORIGINAL_SOURCE_CUT", cut),
            ):
                self.assertTrue(check_evidence._pinned_original_source_graph(destination, remote=True))
            self.assertEqual(git("-C", str(destination), "rev-parse", "HEAD"), cut)

    def test_unrelated_monorepo_git_cut_cannot_impersonate_original_source_offline(self) -> None:
        from unittest.mock import patch

        current_cut = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            text=True,
        ).strip()
        self.assertNotEqual(current_cut, check_evidence._HARNESS_ORIGINAL_SOURCE_CUT)
        check_evidence._historical_source_checkout.cache_clear()
        try:
            with (
                patch.object(check_evidence, "_HARNESS_ORIGINAL_SOURCE_CUT", current_cut),
                patch.object(
                    check_evidence,
                    "_HARNESS_ORIGINAL_SOURCE_REPO",
                    "file:///definitely-not-an-original-repository",
                ),
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    check_evidence._historical_source_checkout()
        finally:
            check_evidence._historical_source_checkout.cache_clear()

    def test_original_git_graph_rejects_shallow_boundary_even_when_native_fsck_succeeds(
        self,
    ) -> None:
        """Git fsck honors shallow roots; a truncated DAG cannot prove ancestry."""
        from unittest.mock import patch

        original_run = subprocess.run
        inserted = []

        def inject_shallow_boundary(*args, **kwargs):
            command = args[0]
            if isinstance(command, list) and command[:3] == ["git", "--no-replace-objects", "fsck"]:
                dest = Path(kwargs["cwd"])
                (dest / "shallow").write_text(
                    check_evidence._HARNESS_ORIGINAL_SOURCE_CUT + "\n",
                    encoding="ascii",
                )
                inserted.append(dest)
            return original_run(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "original-bare"
            with patch.object(
                check_evidence.subprocess, "run", side_effect=inject_shallow_boundary
            ):
                accepted = check_evidence._pinned_original_source_graph(destination)
            self.assertEqual(inserted, [destination])
            self.assertFalse(accepted, "shallow original graph cannot prove its full ancestors")

    def test_complete_evidence_contract_is_green(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("evidence contract: valid", completed.stdout)


if __name__ == "__main__":
    unittest.main()
