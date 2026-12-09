"""Phase-1-only source-content classification, never execution or proof."""
from __future__ import annotations
import importlib.util
import json
import pathlib
import os
import subprocess
import tempfile
import unittest

ROOT=pathlib.Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location("source_content_facets",
                pathlib.Path(__file__).with_name("source_content_facets.py"))
assert spec and spec.loader
M=importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

class SourceContentFacetTests(unittest.TestCase):
    def test_json_kind_remains_a_claim_not_authority(self):
        v=M.content_probe("test.json","100644",48,b'{"kind":"claimed-owner","schemaVersion":1}')
        self.assertEqual(v["claimedFields"]["kind"],"claimed-owner")
        self.assertEqual(v["contentForm"],"JSON_OBJECT_DECLARATION")
        self.assertNotIn("semanticQualified",v)
    def test_syntax_failure_is_not_semantic_absence(self):
        v=M.content_probe("p.json","100644",7,b'{"x":')
        self.assertEqual(v["readStanding"],"PARSE_FAILURE")

    def test_json_probe_accepts_utf8_bom_like_bytes_consumer(self):
        raw=b'\xef\xbb\xbf{"kind":"claimed-owner","schemaVersion":1}'
        v=M.content_probe("bom.json","100644",len(raw),raw)
        self.assertEqual(v["readStanding"],"SYNTAX_PARSED")
        self.assertEqual(v["contentForm"],"JSON_OBJECT_DECLARATION")
        self.assertEqual(v["claimedFields"]["kind"],"claimed-owner")
    def test_python_ast_does_not_import_run_or_require_packages(self):
        v=M.content_probe("tests/test_effect.py","100644",59,
                          b"def test_effect():\n    import not_installed_or_safe_to_execute\n")
        self.assertEqual(v["contentForm"],"PYTHON_TEST_SOURCE")
        self.assertEqual(v["topSymbols"],["test_effect"])
    def test_binary_and_large_have_explicit_unknown(self):
        self.assertEqual(M.content_probe("asset.png","100644",3,None)["readStanding"],"SKIPPED_BINARY")
        self.assertEqual(M.content_probe("source.py","100644",100000,None)["readStanding"],"SKIPPED_SIZE_BOUND")
    def test_narrower_prefix_wins_navigation_only(self):
        z=[{"sourceRef":"region","sourcePrefix":".agents/skills/"},
           {"sourceRef":"foundation","sourcePrefix":".agents/skills/recursive-lego-calculus/"}]
        self.assertEqual(M.candidate_zone(".agents/skills/recursive-lego-calculus/SKILL.md",z),"foundation")
    def test_duplicate_specific_rules_rejected(self):
        z=[{"sourceRef":"x","sourcePrefix":"services/"},
           {"sourceRef":"y","sourcePrefix":"services/"}]
        with self.assertRaisesRegex(ValueError,"equally-specific"):
            M.candidate_zone("services/host/src.py",z)
    def test_unlisted_source_is_exposed(self):
        with self.assertRaisesRegex(ValueError,"Unclassified"):
            M.candidate_zone("unknown/source.py",[{"sourceRef":"runtime","sourcePrefix":"services/runtime/"}])
    def test_rootfiles_own_zone_only_if_no_slash(self):
        z=[{"sourceRef":"region/repository-root-config","sourcePrefix":""}]
        self.assertEqual(M.candidate_zone("AGENTS.md",z),"region/repository-root-config")
        with self.assertRaises(ValueError):M.candidate_zone("weird/AGENTS.md",z)
    def test_local_source_observation_does_not_hydrate_partial_clone(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            producer, reader = base / "producer", base / "reader"
            subprocess.run(["git", "init", "-q", str(producer)], check=True)
            (producer / "source.txt").write_text("unique local source\n")
            def native(repo, *args):
                return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
            native(producer, "add", ".")
            native(producer, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                   "commit", "-qm", "fixture")
            native(producer, "config", "uploadpack.allowFilter", "true")
            native(producer, "config", "uploadpack.allowAnySHA1InWant", "true")
            subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none",
                            producer.as_uri(), str(reader)], check=True)
            cut = native(producer, "rev-parse", "HEAD")
            oid = native(producer, "rev-parse", "HEAD:source.txt")
            self.assertEqual(M.exact_tree(reader, cut)[0]["blobOid"], oid)
            def snapshot():
                return {x.relative_to(reader).as_posix(): x.read_bytes()
                        for x in (reader / ".git" / "objects").rglob("*") if x.is_file()}
            before = snapshot()
            for call in (lambda: M.batch_sizes(reader, [oid]),
                         lambda: M.batch_contents(reader, [oid], {oid: 20}),
                         lambda: M.git("show", cut + ":source.txt", repo=reader)):
                with self.assertRaisesRegex(ValueError, "incomplete"):
                    call()
                self.assertEqual(snapshot(), before)
            # Explicit acquisition is a different effect, and replay succeeds.
            # Explicit fixture acquisition must finish before the snapshot.
            # Git may otherwise run detached automatic maintenance and change
            # the object store (including maintenance.lock) during observation.
            native(reader, "fetch", "--no-auto-maintenance", "--no-tags", "origin", oid)
            acquired = snapshot()
            sizes = M.batch_sizes(reader, [oid])
            self.assertEqual(M.batch_contents(reader, [oid], sizes)[oid], b"unique local source\n")
            self.assertEqual(M.git("show", cut + ":source.txt", repo=reader), b"unique local source\n")
            self.assertEqual(snapshot(), acquired)

    def test_batch_object_identity_and_size_are_qualified(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            oid = subprocess.check_output(["git", "-C", tmp, "hash-object", "-w", "--stdin"],
                                          input=b"real\n").decode().strip()
            with self.assertRaises(ValueError):
                M.batch_contents(repo, [oid], {oid: 1})
            with self.assertRaises(ValueError):
                M.batch_sizes(repo, [oid, oid])
            with self.assertRaises(ValueError):
                M.batch_sizes(repo, [oid + "\nHEAD"])
            self.assertEqual(M.batch_contents(repo, [oid], {oid: 5}), {oid: b"real\n"})

    def test_foreign_git_environment_cannot_redirect_local_observation(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            intended, foreign=root/"intended", root/"foreign"
            for repo, value in ((intended, b"intended"), (foreign, b"foreign")):
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                (repo/"source.txt").write_bytes(value)
                subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
                subprocess.run(["git", "-C", str(repo), "-c", "user.name=fixture",
                                "-c", "user.email=fixture@example.invalid",
                                "commit", "-qm", "fixture"], check=True)
            with patch.dict(os.environ, {"GIT_DIR":str(foreign/".git"),
                                         "GIT_WORK_TREE":str(foreign)}):
                self.assertEqual(M.git("show", "HEAD:source.txt", repo=intended), b"intended")

    def test_symbolic_sha_rejected(self):
        with self.assertRaisesRegex(ValueError,"exact"):
            M.exact_git_commit(ROOT,"HEAD")
    def test_specific_aliases_never_authorize_rename(self):
        seed=json.loads((ROOT / "docs/architecture/evidence/ORDIVON_PHASE1_NAME_SEEDS_20261027_R4.json").read_text())
        self.assertEqual(len(seed["specificPathDisplayAliases"]),26)
        self.assertEqual(len({v["candidateName"] for v in seed["specificPathDisplayAliases"]}),26)
        self.assertTrue(all(x["semanticQualification"]=="UNQUALIFIED"
                            and x["canRenamePhysicalPath"] is False
                            and x["consumerStanding"]=="UNKNOWN"
                            for x in seed["specificPathDisplayAliases"]))

    def test_content_grounded_names_do_not_override_legacy_paths(self):
        seed=json.loads((ROOT / "docs/architecture/evidence/ORDIVON_PHASE1_NAME_SEEDS_20261027_R4.json").read_text())
        cases=seed["contentObservedNameCounterexamples"]
        self.assertEqual(len(cases),12)
        self.assertEqual(len({c["sourcePrefix"] for c in cases}),12)
        self.assertTrue(all(c["mayRenamePhysicalPath"] is False
                            and c["consumerStanding"]=="UNKNOWN"
                            and len(c["baselineWitnessGitBlob"])==40
                            for c in cases))
        self.assertTrue(any(c["sourcePrefix"]=="domains/capital/destroyer/"
                            and "false-positive" in c["proposedDisplayName"]
                            for c in cases))

    def test_external_standards_records_are_not_runtime_authority(self):
        seed=json.loads((ROOT / "docs/architecture/evidence/ORDIVON_PHASE1_NAME_SEEDS_20261027_R4.json").read_text())
        original={x["sourcePrefix"]:x for x in seed["specificPathDisplayAliases"]}
        self.assertIn("external-standard",original["meta/next/authorities/records/"]["candidateName"])
        self.assertIn("observations",original["meta/next/authorities/observations/"]["candidateName"])
        self.assertNotEqual(original["meta/next/authorities/records/"]["candidateName"],
                            original["meta/next/authorities/observations/"]["candidateName"])

    def test_shebang_without_extension_is_observable(self):
        v=M.content_probe("scripts/check-provider","100755",26,b"#!/usr/bin/env bash\nexit 0\n")
        self.assertEqual(v["contentForm"],"SHEBANG_SCRIPT")


if __name__=="__main__":
    unittest.main()
