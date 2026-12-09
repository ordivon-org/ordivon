from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ordivon_studio.agent_dependencies import dependency_proposal, dependency_status
from ordivon_studio.agent_productions import production_standing
from ordivon_studio.agent_surface import execute_surface_action, surface_projection


class AgentSurfaceTests(unittest.TestCase):
    def _root(self, directory: str) -> Path:
        root = Path(directory)
        (root / "node_modules/.bin").mkdir(parents=True)
        (root / "node_modules/.modules.yaml").write_text("ok\n", encoding="utf-8")
        (root / "node_modules/.bin/tsc").write_text("ok\n", encoding="utf-8")
        (root / ".venv/bin").mkdir(parents=True)
        (root / ".venv/bin/python").write_text("python\n", encoding="utf-8")
        for name, content in (
            ("pyproject.toml", "[project]\nname='x'\n"),
            ("uv.lock", "version = 1\n"),
            (".python-version", "3.12.13\n"),
        ):
            (root / name).write_text(content, encoding="utf-8")
        inputs = {
            name: "sha256:" + hashlib.sha256((root / name).read_bytes()).hexdigest()
            for name in ("pyproject.toml", "uv.lock", ".python-version")
        }
        (root / ".venv/.ordivon-materialization.json").write_text(
            json.dumps({
                "schemaVersion": 1,
                "kind": "ordivon.studio-python-materialization-receipt",
                "inputs": inputs,
                "python": "Python 3.12.13",
                "uv": "uv test",
            }),
            encoding="utf-8",
        )
        (root / "scripts").mkdir()
        (root / "scripts/require-python-deps.py").write_text("# fixture; gate mocked in unit tests\n")
        (root / "scripts/require-js-deps.mjs").write_text("// fixture; gate mocked in unit tests\n")
        return root

    def test_discovery_imports_contract_without_concrete_studio_providers(self) -> None:
        root = Path(__file__).resolve().parents[1]
        source = root / "src"
        code = (
            "import sys; "
            f"sys.path.insert(0, {str(source)!r}); "
            "from ordivon_studio.agent_surface_contracts import surface_projection; "
            "assert len(surface_projection()['tools']) == 10; "
            "assert not any(name.startswith(('ordivon_studio.equipment', "
            "'ordivon_studio.creative_index', 'ordivon_studio.production_context', "
            "'ordivon_studio.learning_context')) for name in sys.modules)"
        )
        result = subprocess.run(
            [sys.executable, "-S", "-c", code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        script = root / "scripts" / "studio-agent-surface.py"
        discovered = subprocess.run(
            [sys.executable, "-S", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(discovered.returncode, 0, discovered.stderr)
        self.assertEqual(
            [item["name"] for item in json.loads(discovered.stdout)["tools"]],
            [item["name"] for item in surface_projection()["tools"]],
        )

    def test_dependency_proposal_bootstraps_without_jsonschema(self) -> None:
        """The missing-dependency recovery action must not require that dependency."""
        root = Path(__file__).resolve().parents[1]
        source = root / "src"
        code = (
            "import sys; "
            "from pathlib import Path; "
            f"sys.path.insert(0, {str(source)!r}); "
            "from ordivon_studio.agent_surface import execute_surface_action; "
            "assert 'jsonschema' not in sys.modules; "
            "python = execute_surface_action('studio_dependencies_propose', {'target': 'python'}, root=Path(sys.argv[1])); "
            "assert python['kind'] == 'ordivon.studio-dependency-acquisition-proposal'; "
            "assert python['effectRequired'] and python['plan']['args'] == ['exec', '--', 'python3', 'scripts/materialize-python.py']; "
            "js = execute_surface_action('studio_dependencies_propose', {'target': 'js'}, root=Path(sys.argv[1])); "
            "assert js['effectRequired'] and js['plan']['args'] == ['exec', '--', 'pnpm', 'install', '--frozen-lockfile']; "
            "assert 'jsonschema' not in sys.modules"
        )
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-S", "-c", code, directory],
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_surface_is_small_domain_owned_and_transport_neutral(self) -> None:
        value = surface_projection()
        self.assertEqual(value["domainId"], "domain:ordivon-studio")
        self.assertFalse(value["mcpRequired"])
        self.assertTrue(value["harnessMayAdmitSubsetOnly"])
        self.assertEqual(
            [item["name"] for item in value["tools"]],
            [
                "studio_dependencies_status",
                "studio_dependencies_propose",
                "studio_production_standing",
                "studio_production_context",
                "studio_learning_context",
                "studio_creative_index_query",
                "studio_processing_profiles",
                "studio_processing_probe_plan",
                "studio_processing_receipt_qualify",
                "studio_equipment_propose",
            ],
        )

    def test_advertised_json_schema_rejects_unlisted_arguments_before_owner_work(self) -> None:
        # A tool definition is a contract, not a suggestion to its caller.
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            with mock.patch(
                "ordivon_studio.agent_productions.production_standing"
            ) as observe:
                with self.assertRaisesRegex(ValueError, "invalid arguments"):
                    execute_surface_action(
                        "studio_production_standing",
                        {"unexpected": "must-be-rejected"},
                        root=root,
                    )
                observe.assert_not_called()

            with mock.patch(
                "ordivon_studio.agent_dependencies.dependency_proposal"
            ) as propose:
                with self.assertRaisesRegex(ValueError, "invalid arguments"):
                    execute_surface_action(
                        "studio_dependencies_propose", {"target": "invalid-capability"}, root=root
                    )
                propose.assert_not_called()

            with mock.patch(
                "ordivon_studio.equipment.load_equipment_world"
            ) as equipment:
                with self.assertRaisesRegex(ValueError, "invalid arguments"):
                    execute_surface_action(
                        "studio_equipment_propose",
                        {"capability": "design.read", "parameters": {}, "extraneous": True},
                        root=root,
                    )
                equipment.assert_not_called()

            with self.assertRaisesRegex(ValueError, "invalid arguments"):
                execute_surface_action(
                    "studio_production_context", {"productionId": 17}, root=root
                )
            with self.assertRaisesRegex(ValueError, "unsupported Studio Agent surface action"):
                execute_surface_action("studio_not_declared", {}, root=root)

    def test_selected_action_imports_only_its_natural_implementation(self) -> None:
        """Independent Python process witnesses the real selected-action import boundary."""
        root = Path(__file__).resolve().parents[1]
        source = root / "src"
        code = (
            "import sys; "
            f"sys.path.insert(0, {str(source)!r}); "
            "from ordivon_studio.agent_surface import execute_surface_action; "
            "assert not any(name.startswith(('ordivon_studio.equipment', "
            "'ordivon_studio.creative_index', 'ordivon_studio.agent_processing', "
            "'ordivon_studio.production_context')) for name in sys.modules); "
            f"result=execute_surface_action('studio_production_standing', {{}}, root=__import__('pathlib').Path({str(root)!r})); "
            "assert result['kind'] == 'ordivon.studio-production-standing'; "
            "assert 'ordivon_studio.agent_productions' in sys.modules; "
            "assert not any(name.startswith(('ordivon_studio.equipment', "
            "'ordivon_studio.creative_index', 'ordivon_studio.agent_processing', "
            "'ordivon_studio.production_context')) for name in sys.modules)"
        )
        result = subprocess.run(
            [sys.executable, "-S", "-c", code],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_media_activation_boundary_precedes_studio_lowering(self) -> None:
        root = Path(__file__).resolve().parents[1]
        readme = (root / "README.md").read_text(encoding="utf-8")
        activation = readme.index("## Activation boundary")
        studio = readme.index("## Studio capability plane")
        self.assertLess(activation, studio)
        self.assertIn("Studio is an optional production capability", readme)
        self.assertIn("OMPC-v0.md", readme)
        self.assertIn("does **not** enter Media merely because", readme)

    def test_current_media_navigation_does_not_reuse_historical_operational_state(self) -> None:
        root = Path(__file__).resolve().parents[1]
        bridges = (root / "research/media/bridges/README.md").read_text(encoding="utf-8")
        self.assertIn("Interlocus (historical owner identity/name: `research-owner:network` / Network)", bridges)
        self.assertNotIn("- Network — transport, routing and reachability substrate.", bridges)
        authority = (root / "docs/authority.md").read_text(encoding="utf-8")
        self.assertIn("Repository source-integration currentness", authority)
        self.assertIn("canonical upstream repository `main`", authority)
        self.assertIn("after explicitly observing remote freshness", authority)
        self.assertIn("phantom outstanding-work", authority)
        self.assertIn("not automatically a live work queue", authority)
        self.assertIn("re-observe the relevant external owner", authority)

    @staticmethod
    def _owner_js_probe(result):
        def run(args, **kwargs):
            if args[1:2] == ["which"]:
                return mock.Mock(returncode=0, stdout=f"/fixture/{args[2]}\n")
            return result
        return run

    def test_dependency_observation_never_acquires_and_detects_exact_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            with mock.patch("ordivon_studio.agent_dependencies.subprocess.run", side_effect=self._owner_js_probe(mock.Mock(returncode=0, stdout="studio_js_dependencies=ready\n"))):
                state = dependency_status(root)
                self.assertTrue(state["js"]["ready"])
                self.assertTrue(state["js"]["resolverChecked"])
                self.assertTrue(state["python"]["ready"])
                self.assertTrue(state["python"]["environmentChecked"])
                self.assertNotIn("resolve", state)
                (root / "uv.lock").write_text("changed\n", encoding="utf-8")
                stale = dependency_status(root)
            self.assertEqual(stale["python"]["reason"], "PYTHON_RECEIPT_STALE")
            self.assertFalse(stale["python"]["ready"])

    def test_js_status_delegates_currentness_to_project_pinned_pnpm_resolver(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            with mock.patch("ordivon_studio.agent_dependencies.subprocess.run", side_effect=self._owner_js_probe(mock.Mock(returncode=2, stdout="studio_js_dependencies=not-ready\n"))) as probe:
                state = dependency_status(root)
            self.assertFalse(state["js"]["ready"])
            self.assertEqual(state["js"]["reason"], "JS_DEPENDENCIES_STALE_OR_UNAVAILABLE")
            self.assertTrue(state["js"]["resolverChecked"])
            self.assertEqual(probe.call_args_list[0].args[0], [shutil.which("mise"), "which", "pnpm"])
            self.assertEqual(probe.call_args_list[1].args[0], [shutil.which("mise"), "which", "node"])
            self.assertEqual(probe.call_args_list[2].args[0][:3], ["/fixture/pnpm", "exec", "/fixture/node"])
            for call in probe.call_args_list[:3]:
                self.assertEqual(call.kwargs["env"]["MISE_AUTO_INSTALL"], "false")
                self.assertEqual(call.kwargs["env"]["MISE_NOT_FOUND_AUTO_INSTALL"], "false")
                self.assertEqual(call.kwargs["env"]["MISE_OFFLINE"], "1")

    def test_js_gate_requires_typed_observation_and_never_acquires_for_invalid_contract(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            cases = (
                (0, "", "unknown", "JS_GATE_UNOBSERVED", None),
                (2, "resolver error", "unknown", "JS_GATE_UNOBSERVED", None),
                (3, "studio_js_dependencies=contract-invalid", "not-ready", "JS_CONTRACT_INVALID", None),
                (4, "studio_js_dependencies=unobserved", "unknown", "JS_GATE_UNOBSERVED", None),
                (0, "studio_js_dependencies=ready", "ready", "READY", False),
                (2, "studio_js_dependencies=not-ready", "not-ready", "JS_DEPENDENCIES_STALE_OR_UNAVAILABLE", True),
            )
            for code, stdout, standing, reason, effect in cases:
                with self.subTest(code=code, stdout=stdout):
                    with mock.patch("ordivon_studio.agent_dependencies.subprocess.run",
                                    side_effect=self._owner_js_probe(mock.Mock(returncode=code, stdout=stdout))) as probe:
                        state = dependency_proposal("js", root)
                    self.assertEqual(state["status"]["standing"], standing)
                    self.assertEqual(state["status"]["reason"], reason)
                    self.assertIs(state["effectRequired"], effect)
                    self.assertEqual(bool(state["plan"]), effect is True)
                    self.assertTrue(probe.call_args.args[0][-1].endswith("require-js-deps.mjs"))

    @unittest.skipUnless(shutil.which("node"), "native Node gate requires the JS toolchain")
    def test_native_js_gate_observes_installed_identity_not_only_metadata(self) -> None:
        real_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            gate = root / "scripts/require-js-deps.mjs"
            shutil.copyfile(real_root / "scripts/require-js-deps.mjs", gate)
            motion = root / "apps/motion-remotion"
            motion.mkdir(parents=True)
            manifest = motion / "package.json"
            declared = {"dependencies": {"remotion": "4.0.1"}, "devDependencies": {"@remotion/cli": "4.0.1"}}
            manifest.write_text(json.dumps(declared))
            for name in ("remotion", "@remotion/cli"):
                package = motion / "node_modules" / name / "package.json"
                package.parent.mkdir(parents=True)
                package.write_text(json.dumps({"name": name, "version": "4.0.1"}))

            def observe(code: int, standing: str) -> None:
                result = subprocess.run([shutil.which("node"), str(gate)], cwd=root,
                                        capture_output=True, text=True, check=False, timeout=10)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertEqual(result.stdout.strip(), f"studio_js_dependencies={standing}")

            observe(0, "ready")
            runtime = motion / "node_modules/remotion/package.json"
            runtime.unlink()
            observe(2, "not-ready")
            runtime.write_text(json.dumps({"name": "remotion", "version": "4.0.2"}))
            observe(2, "not-ready")
            runtime.write_text(json.dumps({"name": "remotion", "version": "4.0.1"}))
            declared["devDependencies"]["@remotion/cli"] = "^4.0.1"
            manifest.write_text(json.dumps(declared))
            observe(3, "contract-invalid")
            manifest.unlink()
            observe(4, "unobserved")

    def test_python_receipt_does_not_establish_current_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            with mock.patch("ordivon_studio.agent_dependencies.subprocess.run", return_value=mock.Mock(returncode=2)) as probe:
                state = dependency_proposal("python", root)
            self.assertFalse(state["ready"])
            self.assertTrue(state["effectRequired"])
            self.assertEqual(state["status"]["reason"], "PYTHON_ENV_STALE_OR_UNAVAILABLE")
            self.assertEqual(probe.call_count, 1)
            self.assertTrue(probe.call_args.args[0][-1].endswith("require-python-deps.py"))
            with mock.patch("ordivon_studio.agent_dependencies.subprocess.run", side_effect=subprocess.TimeoutExpired("gate", 45)):
                state = dependency_proposal("python", root)
            self.assertEqual(state["status"]["reason"], "PYTHON_GATE_UNOBSERVED")
            self.assertFalse(state["status"]["environmentChecked"])
            self.assertEqual(state["status"]["standing"], "unknown")
            self.assertIsNone(state["effectRequired"])
            self.assertIsNone(state["plan"])

    def test_malformed_receipt_and_missing_gate_do_not_admit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            (root / "scripts/require-python-deps.py").unlink()
            unavailable = dependency_proposal("python", root)
            self.assertEqual(unavailable["status"]["reason"], "PYTHON_GATE_UNAVAILABLE")
            self.assertEqual(unavailable["status"]["standing"], "unknown")
            self.assertIsNone(unavailable["effectRequired"])
            self.assertIsNone(unavailable["plan"])
            (root / ".venv/.ordivon-materialization.json").write_text("[]")
            self.assertEqual(dependency_proposal("python", root)["status"]["reason"], "PYTHON_RECEIPT_INVALID")

    def test_js_missing_pinned_tool_never_uses_ambient_resolver(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            for missing in ("pnpm", "node"):
                def run(args, **kwargs):
                    self.assertEqual(args[1], "which")
                    return mock.Mock(returncode=1, stdout="") if args[2] == missing else mock.Mock(
                        returncode=0, stdout=f"/fixture/{args[2]}\n")
                with self.subTest(missing=missing), mock.patch(
                    "ordivon_studio.agent_dependencies.subprocess.run", side_effect=run
                ) as probe:
                    state = dependency_proposal("js", root)
                    self.assertEqual(state["status"]["reason"], "JS_RESOLVER_UNAVAILABLE")
                    self.assertEqual(state["status"]["missingTool"], missing)
                    self.assertIsNone(state["plan"])
                    self.assertEqual(probe.call_count, 1 if missing == "pnpm" else 2)

    def test_js_unobserved_resolver_does_not_compile_acquisition(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            with mock.patch("ordivon_studio.agent_dependencies.subprocess.run", side_effect=subprocess.TimeoutExpired("pnpm", 10)):
                state = dependency_proposal("js", root)
            self.assertEqual(state["status"]["standing"], "unknown")
            self.assertEqual(state["status"]["reason"], "JS_RESOLVER_UNOBSERVED")
            self.assertIsNone(state["effectRequired"])
            self.assertIsNone(state["plan"])

    def test_missing_dependencies_compile_explicit_acquisition_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("pyproject.toml", "uv.lock", ".python-version"):
                (root / name).write_text("x\n", encoding="utf-8")
            js = dependency_proposal("js", root)
            python = dependency_proposal("python", root)
            self.assertTrue(js["effectRequired"])
            self.assertEqual(js["plan"]["executable"], shutil.which("mise"))
            self.assertEqual(js["plan"]["args"], ["exec", "--", "pnpm", "install", "--frozen-lockfile"])
            self.assertEqual(python["plan"]["executable"], shutil.which("mise"))
            self.assertEqual(python["plan"]["args"], ["exec", "--", "python3", "scripts/materialize-python.py"])
            with self.assertRaisesRegex(ValueError, "dependency target must be js or python"):
                dependency_proposal("resolve", root)

    def test_production_standing_enumerates_identity_without_inventing_current_intent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            for production_id, title in (("p1", "P1"), ("p2", "P2")):
                prod = root / "productions" / production_id
                prod.mkdir(parents=True)
                (prod / "production.json").write_text(
                    json.dumps(
                        {
                            "schemaVersion": 1,
                            "title": title,
                            "status": "review",
                            "intent": f"intent {production_id}",
                            "audiences": ["agent"],
                            "outputs": [
                                {
                                    "id": f"{production_id}-out",
                                    "kind": "article",
                                    "status": "planned",
                                    "profile": "writing",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
            value = production_standing(root)
            action = execute_surface_action("studio_production_standing", {}, root=root)
        self.assertEqual(value, action)
        self.assertIsNone(value["currentProductionId"])
        self.assertEqual(value["selectionStanding"], "OWNER_CURRENT_INTENT_NOT_ESTABLISHED")
        self.assertFalse(value["claims"]["ownerCurrentIntentEstablished"])
        self.assertFalse(value["claims"]["selectionPriorityInferred"])
        self.assertEqual([item["productionId"] for item in value["productions"]], ["p1", "p2"])
        self.assertEqual(value["nextWhenSelected"], "studio_production_context")

    def test_learning_and_production_context_are_owner_native_read_only_actions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            (root / "research/expression").mkdir(parents=True)
            (root / "research/expression/context.json").write_text(json.dumps({
                "creativeSystem": {
                    "learningPromotion": ["artifact-local"],
                    "twoSpeedLearning": {"boundary": "human typed"},
                    "culturalObservatory": {"creativeAlphaResearch": {
                        "authority": "r6",
                        "researchInstitutions": ["pristine-holdout"],
                        "oosDimensions": ["observer-class"],
                        "boundary": "typed",
                    }},
                }
            }), encoding="utf-8")
            prod = root / "productions/p1"
            prod.mkdir(parents=True)
            (prod / "production.json").write_text(json.dumps({
                "id": "p1", "title": "P1", "status": "review", "intent": "test", "audiences": ["agent"],
                "sourceBindings": [], "outputs": [], "sources": {"claims": "claims.json", "cognition": "cognition.md"}
            }), encoding="utf-8")
            (prod / "claims.json").write_text(json.dumps({"productionId": "p1", "claims": []}), encoding="utf-8")
            (prod / "cognition.md").write_text("# P1\n\n## LEARNING\n\nRetain exact evidence.\n", encoding="utf-8")
            production = execute_surface_action("studio_production_context", {"productionId": "p1"}, root=root)
            learning = execute_surface_action("studio_learning_context", {"currentProductionId": "p1"}, root=root)
        self.assertEqual(production["production"]["id"], "p1")
        self.assertEqual(learning["currentProductionId"], "p1")
        self.assertIn("Retain exact evidence", learning["retainedLearning"][0]["learning"] )

    def test_production_context_agent_explicit_output_bytes_use_advertised_schema(self) -> None:
        real_root = Path(__file__).resolve().parents[1]
        production = real_root / "productions/browser-perception-note"
        source_file = production / "story.mdx"
        result = execute_surface_action(
            "studio_production_context",
            {
                "productionId": "browser-perception-note",
                "outputFiles": {"browser-perception-article-en": str(source_file)},
            },
            root=real_root,
        )
        observed = result["outputByteIdentity"]["observations"][0]
        self.assertEqual(observed["relation"], "MATCHES_DECLARED_DIGEST")
        self.assertEqual(observed["sourceSelection"], "explicit-consumer-file")
        self.assertEqual(result["outputByteIdentity"]["publicationAuthorization"], "not-evaluated")
        for invalid_files in ({"browser-perception-article-en": 2}, {"browser-perception-article-en": ""}):
            with self.subTest(invalid=invalid_files):
                with self.assertRaisesRegex(ValueError, "invalid arguments"):
                    execute_surface_action(
                        "studio_production_context",
                        {"productionId": "browser-perception-note", "outputFiles": invalid_files},
                        root=real_root,
                    )

    def test_agent_context_consumes_bounded_real_sonic_impact_without_cache_claim(self) -> None:
        root = Path(__file__).resolve().parents[1]
        selected = execute_surface_action(
            "studio_production_context",
            {"productionId": "convergence-sonic-ident"},
            root=root,
        )
        self.assertEqual(selected["production"]["id"], "convergence-sonic-ident")
        lineage = selected["operationLineage"]
        self.assertEqual(lineage["productionId"], "convergence-sonic-ident")
        self.assertEqual(len(lineage["steps"]), 5)
        self.assertFalse(lineage["cacheReuseAuthorized"])
        self.assertFalse(lineage["executionOrPublicationAuthorized"])
        self.assertEqual(lineage["revalidateStepIds"], [])
        self.assertTrue(all(step["actionKey"] is None for step in lineage["steps"]))

    def test_creative_index_query_defaults_to_media_hosted_creative_library(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_index = {"nodes": [], "relations": []}
            expected = {"nodes": []}
            with mock.patch.dict("ordivon_studio.agent_surface.os.environ", {}, clear=True), mock.patch(
                "ordivon_studio.creative_index.build_creative_index", return_value=fake_index
            ) as build, mock.patch(
                "ordivon_studio.creative_index.query_creative_index", return_value=expected
            ):
                result = execute_surface_action(
                    "studio_creative_index_query", {"term": "needle"}, root=root
                )
        self.assertEqual(result, expected)
        self.assertEqual(build.call_args.kwargs["creative_library_root"], root)
        self.assertNotIn("workstation_root", build.call_args.kwargs)

    def test_equipment_surface_reuses_truthful_proposal_not_a_second_registry(self) -> None:
        fake = {"ready": False, "blockers": ["AUTH_REQUIRED"]}
        with mock.patch("ordivon_studio.equipment.load_equipment_world", return_value={"equipment": []}), mock.patch(
            "ordivon_studio.equipment.propose_operation", return_value=fake
        ) as propose:
            result = execute_surface_action(
                "studio_equipment_propose",
                {"capability": "design.node.read", "equipmentId": "figma", "parameters": {}},
                root=Path("."),
            )
        self.assertEqual(result, fake)
        self.assertEqual(propose.call_args.kwargs["equipment_id"], "figma")
        self.assertTrue(propose.call_args.kwargs["local"])


if __name__ == "__main__":
    unittest.main()
