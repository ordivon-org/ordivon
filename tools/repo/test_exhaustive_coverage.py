"""Static Python and exact-Git cross-format consumer references."""

import json
import pathlib
import subprocess
import sys
import unittest

from tools.repo import exhaustive_coverage as M
from tools.repo.source_history_test_support import git

ROOT = pathlib.Path(__file__).resolve().parents[2]


class PythonStaticConsumerFrontierTests(unittest.TestCase):
    """Exact Git source import witnesses, not runtime/consumer qualification."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.source = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True,
        ).strip()
        cls.frontier, cls.empty_frontier = M._static_python_import_frontiers(
            ROOT, cls.source, ("services/harness/", "unused/static/no-such-source/"))

    def test_named_harness_plugin_test_has_actual_source_import_candidate(self) -> None:
        matching = [x for x in self.frontier["staticCandidateEdges"]
                    if x["consumerPath"] ==
                    "services/harness/tests/test_agent_plugin_composition.py"
                    and x["providerPath"] ==
                    "services/harness/src/ordivon_harness/agent_plugin.py"]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0]["moduleExpression"], "ordivon_harness.agent_plugin")
        self.assertEqual(matching[0]["runtimeConsumerStanding"], "UNKNOWN")
        self.assertEqual(matching[0]["agentQueryHandle"],
                         "python-module:ordivon_harness.agent_plugin")
        self.assertEqual(matching[0]["consumerSourceRole"],
                         "TEST_SOURCE_IMPORT_SYNTAX")

    def test_script_import_witness_and_current_risk_boundaries(self) -> None:
        actual = [x for x in self.frontier["staticCandidateEdges"] if x["consumerPath"] ==
                  "services/harness/scripts/agent_automation_mcp.py"]
        providers = {x["providerPath"] for x in actual}
        self.assertIn("services/harness/scripts/agent_automation_browserless.py", providers)
        self.assertIn("services/harness/scripts/agent_automation_registry.py", providers)
        self.assertIn("services/harness/scripts/standard_identifiers.py", providers)
        self.assertFalse(self.frontier["proofReuseAdmissible"])
        self.assertFalse(self.frontier["summary"]["zeroStaticEdgesProvesNoConsumers"])
        self.assertEqual(
            self.frontier["summary"]["gitPythonPaths"],
            self.frontier["summary"]["sourceModuleLayoutIndexed"] +
            self.frontier["summary"]["sourceModuleLayoutUnknown"])
        self.assertGreater(self.frontier["summary"]["allUnresolvedImportStatements"], 0)
        self.assertGreater(self.frontier["summary"]["allDynamicSyntaxSites"], 0)

    def test_source_path_lexical_module_is_never_installed_authority(self) -> None:
        self.assertEqual(
            M._python_module_path(
                "services/harness/src/ordivon_harness/agent_plugin.py"),
            ("ordivon_harness.agent_plugin", "services/harness/src/"))
        self.assertEqual(
            M._python_module_path(
                "services/harness/scripts/agent_automation_browserless.py"),
            ("agent_automation_browserless", "services/harness/scripts/"))
        self.assertIsNone(M._python_module_path("services/harness/evidence/claim.json"))

    def test_non_src_python_package_needs_real_init_files(self) -> None:
        module = "capabilities/artifact/artifact_capabilities/presentation/admission.py"
        inits = {
            "capabilities/artifact/artifact_capabilities/__init__.py",
            "capabilities/artifact/artifact_capabilities/presentation/__init__.py",
        }
        self.assertEqual(
            M._python_module_path(module, inits),
            ("artifact_capabilities.presentation.admission", "capabilities/artifact/"))
        self.assertIsNone(M._python_module_path(module, set()))
        self.assertEqual(
            M._python_module_path(
                "capabilities/artifact/artifact_capabilities/presentation/__init__.py",
                inits),
            ("artifact_capabilities.presentation", "capabilities/artifact/"))
        # Without the parent marker, the exact *candidate search root*
        # changes; neither variant guarantees runtime sys.path resolution.
        self.assertEqual(
            M._python_module_path(module, {
                "capabilities/artifact/artifact_capabilities/presentation/__init__.py"}),
            ("presentation.admission",
             "capabilities/artifact/artifact_capabilities/"))

    def test_exact_cut_required_and_invalid_prefix_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "exact"):
            M.static_python_import_frontier(ROOT, "HEAD")
        for path in ("", "/services/", "services/../harness/",
                     "services//harness/", "services/./harness/",
                     "services" + chr(92) + "harness/"):
            with self.assertRaisesRegex(ValueError, "canonical"):
                M.static_python_import_frontier(ROOT, self.source, focus_prefix=path)

    def test_import_frontier_remains_bounded_when_no_prefix_witness(self) -> None:
        output = self.empty_frontier
        self.assertEqual(output["summary"]["selectedEdges"], 0)
        self.assertFalse(output["summary"]["zeroStaticEdgesProvesNoConsumers"])
        self.assertEqual(output["sourceCut"], self.source)

    def test_nonregular_python_path_cannot_borrow_regular_blob_evidence(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git(repo, "init", "-q")
            package = repo / "tools/repo"
            package.mkdir(parents=True)
            (package / "provider.py").write_text("VALUE = 1\n", encoding="utf-8")
            (package / "regular.py").write_text("import provider; __import__('provider')", encoding="utf-8")
            (package / "consumer.py").write_text("import link, shared\n", encoding="utf-8")
            other = repo / "other/src"
            other.mkdir(parents=True)
            (other / "shared.py").write_text("VALUE = 2\n", encoding="utf-8")
            git(repo, "add", "-A")
            oid = git(repo, "rev-parse", ":tools/repo/regular.py")
            for name in ("link", "shared"):
                git(repo, "update-index", "--add", "--cacheinfo",
                    f"120000,{oid},tools/repo/{name}.py")
            git(repo, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                "commit", "-qm", "one blob with two file modes")
            cut = git(repo, "rev-parse", "HEAD")
            view = M.static_python_import_frontier(repo, cut)
            self.assertEqual(
                [(e["consumerPath"], e["providerPath"]) for e in view["staticCandidateEdges"]],
                [("tools/repo/consumer.py", "other/src/shared.py"),
                 ("tools/repo/regular.py", "tools/repo/provider.py")],
            )
            self.assertEqual(
                [r["path"] for r in view["skippedPaths"]],
                ["tools/repo/link.py", "tools/repo/shared.py"],
            )
            self.assertEqual(
                [r["consumerPath"] for r in view["dynamicSyntaxSites"]],
                ["tools/repo/regular.py"],
            )

    def test_ambiguous_module_name_fails_closed_without_preferred_owner(self) -> None:
        import tempfile

        # The production tree must be free to delete duplicate implementations.
        # Keep the fail-closed ambiguity contract deterministic in an isolated
        # exact-Git fixture instead of depending on an incidental repo duplicate.
        with tempfile.TemporaryDirectory(prefix="ordivon-ambiguous-import-") as tmp:
            repo = pathlib.Path(tmp)
            for args in (
                ("init", "-q"),
                ("config", "user.name", "Ambiguous import fixture"),
                ("config", "user.email", "ambiguous-import@example.invalid"),
            ):
                subprocess.run(["git", "-C", str(repo), *args], check=True)

            for root in ("first", "second"):
                package = repo / root / "src" / "example" / "accounting"
                package.mkdir(parents=True)
                (package / "__init__.py").write_text(
                    f'PROVIDER = "{root}"\n', encoding="utf-8")
            consumer = repo / "consumer.py"
            consumer.write_text("import example.accounting\n", encoding="utf-8")

            subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-qm", "ambiguous providers"],
                check=True,
            )
            source = subprocess.check_output(
                ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True,
            ).strip()

            out = M.static_python_import_frontier(
                repo, source, focus_prefix="consumer.py")
            unresolved = [
                x for x in out["unresolvedImportStatements"]
                if x["standing"] == "AMBIGUOUS_MODULE_CANDIDATES"
            ]
            self.assertTrue(any(
                x["expression"] == "example.accounting" for x in unresolved
            ))
            self.assertFalse(any(
                x["moduleExpression"] == "example.accounting"
                for x in out["staticCandidateEdges"]
            ))
            self.assertEqual(out["summary"]["ambiguousModuleNames"], 1)
            self.assertFalse(out["summary"]["zeroStaticEdgesProvesNoConsumers"])


class ExactGitCrossFormatReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cut = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            text=True,
        ).strip()

    def test_artifact_schema_has_json_and_code_lexical_witnesses(self) -> None:
        target = (
            "capabilities/artifact/artifact-delivery/shadow-contracts/"
            "audio-flac-contract-v1.schema.json"
        )
        result = M.exact_git_reference_hints(ROOT, self.cut, [target])
        self.assertEqual(result["sourceCut"], self.cut)
        self.assertFalse(result["proofReuseAdmissible"])
        query = result["queries"][0]
        self.assertTrue(query["basenameUniqueInSource"])
        hits = query["textualHits"]
        self.assertTrue(any(h["candidateConsumerPath"] ==
                            "capabilities/artifact/scripts/artifact_audio.py"
                            for h in hits))
        self.assertTrue(any(h["candidateConsumerPath"] ==
                            "capabilities/artifact/artifact-delivery/shadow-v2/examples/audio-flac-pcm16-r1-v2.json"
                            for h in hits))
        self.assertTrue(all(h["semanticConsumerStanding"] == "UNKNOWN"
                            for h in hits))
        self.assertTrue(all(h["installedConsumerStanding"] == "UNKNOWN"
                            for h in hits))
        self.assertTrue(all(h["sourceLine"] > 0 for h in hits))
        self.assertTrue(any(h["candidateConsumerCarrierRole"] ==
                            "JSON_DECLARATION_LITERAL_REFERENCE" for h in hits))
        self.assertTrue(any(h["candidateConsumerCarrierRole"] ==
                            "PYTHON_SOURCE_LITERAL_REFERENCE" for h in hits))
        self.assertFalse(query["zeroTextualHitsProvesNoConsumers"])

    def test_bounded_limit_does_not_exclude_evidence_without_disclosure(self) -> None:
        target = (
            "capabilities/artifact/artifact-delivery/shadow-contracts/"
            "audio-flac-contract-v1.schema.json"
        )
        query = M.exact_git_reference_hints(
            ROOT, self.cut, [target], per_path_limit=1,
        )["queries"][0]
        self.assertTrue(query["truncated"])
        self.assertGreater(query["totalTextualHits"], 1)
        self.assertEqual(len(query["textualHits"]), 1)

    def test_absent_path_and_ambiguous_common_basename_do_not_grant_edges(self) -> None:
        result = M.exact_git_reference_hints(
            ROOT, self.cut,
            ["nonexistent/no-such-source.json",
             "services/gateway/packaging/ordivon-control-plane/plugin.json"],
        )
        self.assertEqual(result["queries"][0]["standing"],
                         "NOT_IN_EXACT_GIT_SOURCE")
        self.assertFalse(result["queries"][1]["basenameUniqueInSource"])
        self.assertNotIn("plugin.json", result["queries"][1]["patternsUsed"])
        self.assertFalse(result["queries"][0]["zeroTextualHitsProvesNoConsumers"])

    def test_inverse_witness_census_uses_untruncated_distinct_carriers(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Inverse witness fixture")
            git(repo, "config", "user.email", "inverse@example.invalid")
            for name, content in {
                "target-resource.md": "target-resource.md self reference\n",
                "unreferenced-resource.md": "historical design intent\n",
                "only-document.md": "normative prose\n",
                "a.md": "target-resource.md\ntarget-resource.md\nonly-document.md\n",
                "z.py": "# target-resource.md lexical hint, not a call\n",
                "dynamic.py": 'name = "unreferenced" + "-resource.md"\n',
            }.items():
                (repo / name).write_text(content)
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "fixture")
            cut = git(repo, "rev-parse", "HEAD")
            queries = M.exact_git_reference_hints(
                repo, cut, ["target-resource.md", "unreferenced-resource.md",
                            "only-document.md", "missing-resource.md"],
                per_path_limit=1)["queries"]
            target, missing_witness, docs_only, absent = queries
            self.assertEqual(target["totalTextualHits"], 3)
            self.assertEqual(target["distinctExternalTextualCarriers"], 2)
            self.assertEqual(target["externalCarrierRoleCounts"], {
                "DOCUMENT_LITERAL_REFERENCE": 1,
                "PYTHON_SOURCE_LITERAL_REFERENCE": 1})
            self.assertEqual(target["inverseWitnessStanding"],
                             "NON_DOCUMENT_TEXTUAL_HINTS")
            self.assertTrue(target["truncated"])
            self.assertEqual(len(target["textualHits"]), 1)
            self.assertEqual(missing_witness["inverseWitnessStanding"],
                             "NO_EXTERNAL_TEXTUAL_WITNESS")
            self.assertEqual(docs_only["inverseWitnessStanding"],
                             "DOCUMENT_ONLY_TEXTUAL_HINTS")
            self.assertEqual(absent["inverseWitnessStanding"],
                             "NOT_EVALUATED_ABSENT_SOURCE")
            for query in queries:
                self.assertEqual(query["runtimeConsumerStanding"], "UNKNOWN")
                self.assertFalse(query["zeroTextualHitsProvesNoConsumers"])
                self.assertFalse(query["retirementAdmissible"])

    def test_inverse_reference_preserves_native_newline_consumer_identity(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Inverse witness fixture")
            git(repo, "config", "user.email", "inverse@example.invalid")
            (repo / "target-resource.md").write_text("target content\n")
            name = "native\nconsumer.py"
            (repo / name).write_text("# target-resource.md\n# target-resource.md\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "fixture")
            query = M.exact_git_reference_hints(
                repo, git(repo, "rev-parse", "HEAD"), ["target-resource.md"])["queries"][0]
            self.assertEqual(query["distinctExternalTextualCarriers"], 1)
            self.assertEqual([x["candidateConsumerPath"] for x in query["textualHits"]],
                             [name, name])
            self.assertEqual([x["sourceLine"] for x in query["textualHits"]], [1, 2])
            self.assertFalse(query["retirementAdmissible"])

    def test_inverse_scan_missing_local_blob_never_means_no_consumers(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Missing witness fixture")
            git(repo, "config", "user.email", "inverse@example.invalid")
            (repo / "target-resource.md").write_text("design purpose\n")
            (repo / "missing-consumer.py").write_text("# target-resource.md\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "fixture")
            cut = git(repo, "rev-parse", "HEAD")
            missing = git(repo, "rev-parse", "HEAD:missing-consumer.py")
            (repo / ".git" / "objects" / missing[:2] / missing[2:]).unlink()
            git(repo, "config", "remote.origin.promisor", "true")
            git(repo, "config", "remote.origin.partialclonefilter", "blob:none")
            git(repo, "config", "remote.origin.url", str(repo / "unavailable-remote"))
            with self.assertRaisesRegex(ValueError, "incomplete references"):
                M.exact_git_reference_hints(repo, cut, ["target-resource.md"])

    def test_inverse_multiline_locator_is_explicitly_unqualified(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Multiline locator fixture")
            git(repo, "config", "user.email", "inverse@example.invalid")
            name = "target\nresource.md"
            (repo / name).write_text("design purpose\n")
            (repo / "other.md").write_text("target\nresource.md\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "fixture")
            q = M.exact_git_reference_hints(repo, git(repo, "rev-parse", "HEAD"), [name])["queries"][0]
            self.assertEqual(q["inverseWitnessStanding"], "NOT_EVALUATED_MULTILINE_LOCATOR")
            self.assertIsNone(q["distinctExternalTextualCarriers"])
            self.assertFalse(q["retirementAdmissible"])

    def test_inverse_document_frontier_cli_pages_exact_native_membership(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Inverse frontier fixture")
            git(repo, "config", "user.email", "inverse@example.invalid")
            (repo / "docs").mkdir()
            (repo / "docs" / "a-design.md").write_text("independent design\n")
            (repo / "docs" / "b-live.md").write_text("b-live source\n")
            (repo / "docs" / "c-history.md").write_text("historical evidence\n")
            (repo / "docs" / "data.json").write_text("{}")
            (repo / "consumer.py").write_text("# docs/b-live.md\n")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "fixture")
            cut = git(repo, "rev-parse", "HEAD")
            # Change the checkout after fixing SourceCut; do not count it.
            (repo / "docs" / "later.md").write_text("not part of cut\n")
            command = [sys.executable, str(ROOT / "tools/repo/exhaustive_coverage.py"),
                       "--repo", str(repo), "--source-cut", cut,
                       "--inverse-doc-prefix", "docs/", "--inverse-doc-limit", "2",
                       "--summary"]
            first = json.loads(subprocess.check_output(command, text=True))
            self.assertEqual(first["sourceCut"], cut)
            self.assertEqual(first["documentPathsAtSourceCut"], 3)
            self.assertEqual(first["pageCount"], 2)
            self.assertEqual(first["remainingAfterPage"], 1)
            self.assertEqual(first["nextAfter"], "docs/b-live.md")
            self.assertEqual([x["queryPath"] for x in first["queries"]],
                             ["docs/a-design.md", "docs/b-live.md"])
            self.assertEqual(first["inverseWitnessCounts"], {
                "NO_EXTERNAL_TEXTUAL_WITNESS": 1, "NON_DOCUMENT_TEXTUAL_HINTS": 1})
            self.assertTrue(all("textualHits" not in x for x in first["queries"]))
            self.assertFalse(first["retirementAdmissible"])
            second = json.loads(subprocess.check_output(
                [*command, "--inverse-doc-after", first["nextAfter"]], text=True))
            self.assertEqual([x["queryPath"] for x in second["queries"]],
                             ["docs/c-history.md"])
            self.assertEqual(second["remainingAfterPage"], 0)
            self.assertIsNone(second["nextAfter"])
            self.assertFalse(second["retirementAdmissible"])
            with self.assertRaises(ValueError):
                M.inverse_document_frontier(repo, cut, "docs/", after="docs/later.md")

    def test_bad_cut_invalid_relative_path_and_bounds_fail_closed(self) -> None:
        target = "capabilities/artifact/scripts/artifact_audio.py"
        with self.assertRaises(ValueError):
            M.exact_git_reference_hints(ROOT, "HEAD", [target])
        for query in ("", "/etc/hosts", "foo/../bar", "foo//bar", "foo/./bar"):
            with self.assertRaises(ValueError):
                M.exact_git_reference_hints(ROOT, self.cut, [query])
        with self.assertRaises(ValueError):
            M.exact_git_reference_hints(ROOT, self.cut, [target] * 9)
        with self.assertRaises(ValueError):
            M.exact_git_reference_hints(ROOT, self.cut, [target], per_path_limit=0)
        with self.assertRaises(ValueError):
            M.exact_git_reference_hints(ROOT, self.cut, [target], per_path_limit=257)


class CrossScopeLexicalHintsTests(unittest.TestCase):
    def _git_cut(self, repo: pathlib.Path, name: str, text: str) -> str:
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / name).write_text(text)
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run([
            "git", "-C", str(repo),
            "-c", "user.name=Phase1", "-c", "user.email=phase1@example.invalid",
            "commit", "-qm", "fixture",
        ], check=True)
        return subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    def test_exact_pinned_git_blob_locator_is_a_hint_not_a_call(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            target = root / "research"
            main = root / "monorepo"
            data = root / "corpora"
            data.mkdir()
            sub_cut = self._git_cut(target, "info.txt", "not a consumer")
            cut = self._git_cut(
                main, "docs.txt",
                "documentation only: " + str(target) + "\n" +
                "dataset string: " + str(data) + "\n",
            )
            source = M.independent_scope_frontier(
                main, cut, external_git=[f"research={target}@{sub_cut}"],
                non_git_data=[f"corpora={data}"],
            )
            hints = M.cross_scope_exact_locator_hints(main, source)
            self.assertEqual(hints["summary"]["gitRootsScanned"], 2)
            self.assertEqual(hints["summary"]["pairsWithLiteralReferences"], 2)
            self.assertEqual(hints["summary"]["runtimeCallEdgesVerified"], 0)
            self.assertFalse(hints["proofReuseAdmissible"])
            self.assertFalse(hints["summary"]["zeroLexicalHitsProveNoConsumers"])
            self.assertTrue(all(x["runtimeCallStanding"] == "NOT_ESTABLISHED"
                                and x["consumerStanding"] == "UNKNOWN"
                                for x in hints["literalReferencePairsNotCalls"]))
            w = hints["literalReferencePairsNotCalls"][0]["witnesses"][0]
            self.assertEqual(w["readerSourceCut"], cut)
            self.assertEqual(w["readerPath"], "docs.txt")
            self.assertIn("blob:", w["readerSourceIdentity"])
            # The results depend on immutable Git, NOT working tree edits.
            (main / "docs.txt").write_text("changed uncommitted content")
            self.assertEqual(
                hints,
                M.cross_scope_exact_locator_hints(main, source),
            )

    def test_missing_local_cross_scope_blob_cannot_trigger_implicit_fetch(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            target = root / "external"
            producer = root / "producer"
            main = root / "main"
            sub_cut = self._git_cut(target, "info.txt", "data")
            cut = self._git_cut(producer, "consumer.txt", str(target) + "\n")
            def native(repo, *args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True).strip()
            native(producer, "config", "uploadpack.allowFilter", "true")
            native(producer, "config", "uploadpack.allowAnySHA1InWant", "true")
            subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none",
                            producer.as_uri(), str(main)], check=True)
            oid = native(producer, "rev-parse", cut + ":consumer.txt")
            census = M.independent_scope_frontier(
                main, cut, external_git=[f"external={target}@{sub_cut}"], non_git_data=[])
            before = {x.name for x in (main / ".git" / "objects" / "pack").iterdir()}
            with self.assertRaisesRegex(ValueError, "lexical survey failed closed"):
                M.cross_scope_exact_locator_hints(main, census)
            after = {x.name for x in (main / ".git" / "objects" / "pack").iterdir()}
            self.assertEqual(after, before)
            import os
            check = subprocess.run(["git", "-C", str(main), "cat-file", "--batch-check"],
                                   input=oid + "\n", text=True, capture_output=True,
                                   env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
            self.assertEqual(check.stdout.strip(), oid + " missing")

    def test_syntax_generated_path_does_not_prove_missing_consumers(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            target = root / "external"
            main = root / "main"
            sub_cut = self._git_cut(target, "info.txt", "data")
            cut = self._git_cut(
                main, "code.py",
                "import os\npath = os.path.join('/root', 'projects', "
                "'external')\n",
            )
            census = M.independent_scope_frontier(
                main, cut, external_git=[f"external={target}@{sub_cut}"],
                non_git_data=[],
            )
            result = M.cross_scope_exact_locator_hints(main, census)
            self.assertEqual(result["summary"]["pairsWithLiteralReferences"], 0)
            self.assertFalse(result["summary"]["zeroLexicalHitsProveNoConsumers"])
            self.assertEqual(result["summary"]["runtimeCallEdgesVerified"], 0)
            self.assertFalse(result["proofReuseAdmissible"])
            with self.assertRaisesRegex(ValueError, "limit"):
                M.cross_scope_exact_locator_hints(main, census, max_witnesses=0)
            with self.assertRaisesRegex(ValueError, "scope census"):
                M.cross_scope_exact_locator_hints(main, {"kind": "bad"})

    def test_cli_fails_closed_for_cross_mode_and_emits_bounded_summary(self) -> None:
        import tempfile
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            data = root / "corpora"
            data.mkdir()
            commit = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                text=True).strip()
            cmd = [
                "python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
                "--repo", str(ROOT), "--source-cut", commit,
                "--scope-census", "--scope-locator-hints", "--summary",
                "--non-git-root", f"corpora={data}",
            ]
            output = json.loads(subprocess.check_output(cmd, text=True))
            self.assertEqual(output["lexicalSourceHints"]["summary"]["gitRootsScanned"], 1)
            self.assertNotIn("literalReferencePairsNotCalls",
                             output["lexicalSourceHints"])
            self.assertEqual(output["summary"]["crossPlaneProblemRecords"], 1)
            p = subprocess.run(cmd + ["--problem-legos"], text=True, capture_output=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("separate", p.stderr)
            p = subprocess.run(cmd + ["--scope-witness-limit", "0"],
                               text=True, capture_output=True)
            self.assertNotEqual(p.returncode, 0)
