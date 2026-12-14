#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("check_owner_boundaries.py")
SPEC = importlib.util.spec_from_file_location("check_owner_boundaries", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

OWNERS = MODULE.verification_projects()
SEAMS = MODULE.load_policy()


class RegistrationTests(unittest.TestCase):
    def test_only_committed_mise_source_elements_are_verification_metadata(self):
        from dataclasses import replace

        consumer = MODULE.Owner("//apps/a", "apps/a/", "//apps/a:verify", "//apps/a:verify",
                                task_source="apps/a/mise.toml", queue_source="apps/a/mise.toml",
                                sources=("services/b/input",))
        provider = MODULE.Owner("//services/b", "services/b/", "b:verify", "b:verify")
        path = "apps/a/mise.toml"
        item = '  "../../services/b/input",\n'
        header = '[tasks.verify]\nsources = [\n'
        declared = header + item + ']\n'
        def edges(text, owner=consumer):
            return [row.line for row in MODULE.findings_for_text(path, text, (owner, provider))]

        self.assertEqual(edges(declared), [])
        self.assertEqual(edges(declared, replace(consumer, sources=())), [3])
        self.assertEqual(edges(declared.replace("input", "other")), [3])
        self.assertEqual(edges(declared.replace("verify", "publish")), [3])
        self.assertEqual(edges(declared + 'run = """\n' + item + '"""\n'), [6])
        self.assertEqual(edges(declared.replace("sources", "run")), [3])

    def test_native_project_is_classified_and_checked_for_cross_project_references(self):
        import tempfile
        from unittest.mock import patch
        from exhaustive_coverage import read_policy
        from source_content_facets import add_current_owner_source_zones
        from source_history_legos import owners
        from source_history_test_support import git

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "tools/repo/owners.toml"
            manifest.parent.mkdir(parents=True)
            manifest.write_bytes(MODULE.MANIFEST_PATH.read_bytes())
            (root / "mise.toml").write_text(
                'monorepo_root=true\n[monorepo]\nconfig_roots=["packages/*"]\n'
            )
            path = "packages/probe/source.py"
            source = root / path
            source.parent.mkdir(parents=True)
            source.write_text("value = 1\n")
            project = source.parent / "mise.toml"
            provider = root / "packages/provider/mise.toml"
            provider.parent.mkdir()
            provider.write_text('[tasks.verify]\nrun="exit 98"\n')
            git(root, "init", "-q")
            cuts = []
            for task in ("inspect", "verify"):
                project.write_text(f'[tasks.{task}]\nrun="exit 97"\n')
                git(root, "add", "-A")
                git(root, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", task)
                cuts.append(git(root, "rev-parse", "HEAD"))

            for cut, enabled in zip(cuts, (False, True), strict=True):
                with self.subTest(cut=cut):
                    policy = read_policy(root, cut)
                    self.assertEqual(bool(MODULE.registration_gaps((path,), policy)), not enabled)
                    zones = []
                    add_current_owner_source_zones(zones, policy, {path})
                    self.assertEqual([z["sourceRef"] for z in zones],
                                     ["zone/packages/probe"] if enabled else [])
                    self.assertEqual(("packages/probe/", "//packages/probe") in owners(root, cut),
                                     enabled)
            with (patch.object(MODULE, "ROOT", root), patch.object(MODULE, "MANIFEST_PATH", manifest),
                  patch.object(MODULE, "load_policy", return_value=())):
                self.assertEqual(MODULE.main(), 0)
                source.write_text('other = "packages/provider"\n')
                with self.assertRaisesRegex(AssertionError, "//packages/probe->//packages/provider"):
                    MODULE.main()

    def test_unknown_and_ambiguous_paths_have_distinct_structured_errors(self):
        policy = {
            "owners": [{"name": "repo", "root": "pkg/"}],
            "source_regions": [
                {"name": "test", "paths": ["tests/"]},
                {"name": "test-data", "paths": ["tests/data/"]},
            ],
        }
        actual = MODULE.registration_gaps(
            ("pkg/lib.py", "tests/example.py", "tests/data/a.csv", "new/path.md"), policy
        )
        self.assertEqual(actual, [
            {"path": "tests/data/a.csv", "standing": "AMBIGUOUS",
             "matches": ["REGION:test", "REGION:test-data"]},
            {"path": "new/path.md", "standing": "UNASSIGNED", "matches": []},
        ])


class OwnerBoundaryTests(unittest.TestCase):
    def finding(self, source_path: str, line: str):
        findings = MODULE.findings_for_text(source_path, line, OWNERS)
        self.assertEqual(len(findings), 1)
        return findings[0]

    def test_tracked_active_owner_paths_are_native_git_byte_records(self) -> None:
        """A quoted newline filename cannot hide an active cross-owner seam."""
        import os
        import subprocess
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["git", "init", "-q", "-b", "main", folder], check=True)
            paths = ["apps/web/src/newline\nsource.ts"]
            if os.name != "nt":
                paths.append(os.fsdecode(b"apps/web/src/nonutf8-\xff.ts"))
            for name in paths:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text('const source = "platform/security";\n', encoding="utf-8")
            subprocess.run(["git", "-C", folder, "add", "--all"], check=True)
            with patch.object(MODULE, "ROOT", root):
                actual = set(filter(MODULE.is_active_path, MODULE.tracked_files()))
                self.assertEqual(actual, set(paths))
                for name in paths:
                    source = (root / name).read_text(encoding="utf-8")
                    observed = MODULE.findings_for_text(name, source, OWNERS)
                    self.assertEqual(len(observed), 1)
                    self.assertEqual(
                        (observed[0].from_owner, observed[0].to_owner),
                        ("//apps/web", "//platform/security"),
                    )

    def test_identical_cross_owner_seam_is_rejected(self) -> None:
        """A repeated source/consumer relation is one LEGO, never two grants."""
        import tempfile

        original = MODULE.POLICY.read_text(encoding="utf-8")
        block = original.split("[[seams]]", 2)[1]
        with tempfile.TemporaryDirectory() as folder:
            policy = Path(folder) / "duplicate-seam.toml"
            policy.write_text(original + "\n[[seams]]" + block, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate dependency seam"):
                MODULE.load_policy(policy)

    def test_unused_exception_is_not_rescued_by_unrelated_literal_on_same_path(self) -> None:
        """Source/Owner/path coincidence is NOT a witness for this exception."""
        real = next(
            seam for seam in SEAMS
            if seam.source_glob == "apps/web/src/security-agent-verifier.ts"
        )
        broken = MODULE.Seam(
            real.from_owner, real.to_owner, real.source_glob,
            "platform/security/retired-private-api/", real.kind, real.contract_ref,
        )
        observed = self.finding(
            real.source_glob,
            'from "../../../platform/security/contracts/agent-request-verifier-v1/src/index.ts";',
        )
        with self.assertRaisesRegex(AssertionError, "stale dependency seam declarations"):
            MODULE.validate_consumed_seams((broken,), (observed,))

    def test_ambiguous_policy_exceptions_cannot_double_authorize_one_literal(self) -> None:
        """Two grants over one literal would hide a redundant permission."""
        real = next(
            seam for seam in SEAMS
            if seam.source_glob == "apps/web/src/security-agent-verifier.ts"
        )
        alias = MODULE.Seam(
            real.from_owner, real.to_owner, real.source_glob,
            "platform/security/contracts", real.kind, real.contract_ref,
        )
        observed = self.finding(
            real.source_glob,
            'from "../../../platform/security/contracts/agent-request-verifier-v1/src/index.ts";',
        )
        with self.assertRaisesRegex(AssertionError, "ambiguous dependency seam"):
            MODULE.validate_consumed_seams((real, alias), (observed,))

    def test_strict_validation_preserves_failure_precedence_and_negative_control(self) -> None:
        from itertools import permutations

        real = next(s for s in SEAMS if s.source_glob == "apps/web/src/security-agent-verifier.ts")
        allowed = self.finding(real.source_glob, real.allowed_fragment)
        missing = self.finding(real.source_glob, "platform/security/retired-private-api/")
        alias = MODULE.Seam(
            real.from_owner, real.to_owner, real.source_glob,
            "platform/security/contracts", real.kind, real.contract_ref,
        )
        # The legacy selective witness API still ignores unrelated findings.
        self.assertEqual(set(MODULE.validate_consumed_seams((real,), (allowed, missing))), {real})
        # The production gate never loses unregistered errors, even when a
        # separate finding is ambiguous and observation order changes.
        for findings in permutations((allowed, missing)):
            with self.subTest(findings=findings):
                with self.assertRaisesRegex(AssertionError, "undeclared active cross-owner"):
                    MODULE.validate_consumed_seams((real, alias), findings, reject_unregistered=True)
        with self.assertRaisesRegex(AssertionError, "ambiguous dependency seam"):
            MODULE.validate_consumed_seams((real, alias), (allowed,), reject_unregistered=True)
        with self.assertRaisesRegex(AssertionError, "stale dependency seam"):
            MODULE.validate_consumed_seams((real,), (), reject_unregistered=True)

    def test_sibling_prefix_does_not_create_cross_owner_dependency(self) -> None:
        source = "platform/security/mise.toml"
        for path in (
            "services/gateway-authzen",
            "services/gateway_extra",
            "services/gateway2",
            "prefixservices/gateway-src",
        ):
            with self.subTest(path=path):
                self.assertEqual(
                    MODULE.findings_for_text(source, f'run = "{path}"', OWNERS),
                    (),
                )

    def test_file_prefilter_preserves_exact_order_and_boundaries(self) -> None:
        source = "platform/security/mise.toml"
        text = (
            "services/gateway-authzen\n"
            "services/runtime/src\n"
            "platform/security/src\n"
            "services/gateway/src services/runtime/src\n"
            "prefixservices/runtime-src\n"
        )
        actual = MODULE.findings_for_text(source, text, OWNERS)
        expected = [(2, "//services/runtime")] + [
            (4, owner.name) for owner in OWNERS
            if owner.root in {"services/gateway/", "services/runtime/"}
        ]
        self.assertEqual([(f.line, f.to_owner) for f in actual], expected)

    def test_real_gateway_path_still_requires_cross_owner_contract(self) -> None:
        observed = MODULE.findings_for_text(
            "platform/security/mise.toml",
            'command = "services/gateway/src/ordivon_gateway/mcp_server.py"',
            OWNERS,
        )
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].to_owner, "//services/gateway")

    def test_native_harness_issuer_behavior_follows_module_move_but_never_grants_directory(self) -> None:
        """Real one-test consumer, not a source-file-name or directory permission."""
        import tempfile
        from unittest.mock import patch

        seams = tuple(
            s for s in SEAMS
            if s.source_glob == MODULE.pg_issuer_consumer.RUNTIME_PG_CORE_ROOT
        )
        self.assertEqual(len(seams), 3)
        code = chr(10).join((
            '#[test]',
            '#[ignore = "requires isolated PG18"]',
            'fn pg18_original_harness_store_real_issuer_same_job_late_revoke() {',
            'let fixture = root.join("services/harness/tests/original_pg_issuer_native_fixture.py");',
            'let source = root.join("services/harness/src");',
            'let project = root.join("services/harness");',
            '}',
        )) + chr(10)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pg = root / MODULE.pg_issuer_consumer.RUNTIME_PG_CORE_ROOT
            pg.mkdir(parents=True)
            first = pg / "issuer_original.rs"
            first.write_text(code, encoding="utf-8")

            def observed(path: Path):
                relative = path.relative_to(root).as_posix()
                return MODULE.findings_for_text(
                    relative, path.read_text(encoding="utf-8"), OWNERS
                )

            with patch.object(MODULE, "ROOT", root):
                known = observed(first)
                self.assertEqual(len(known), 3)
                from dataclasses import replace
                for edge in seams:
                    for invalid in (replace(edge, from_owner="runtime"),
                                    replace(edge, to_owner="//services/host")):
                        self.assertFalse(MODULE._source_matches_registered_consumer(
                            known[0], invalid, lambda: known[0].source_path
                        ))
                # The mandatory production CLI scans all active files and
                # rejects stale, ambiguous and unregistered seams. Exercise
                # the independent lookup-amortization obligation here instead
                # of scanning that same mutable checkout a second time.
                with patch.object(
                    MODULE.pg_issuer_consumer, "locate_original_harness_issuer_source",
                    wraps=MODULE.pg_issuer_consumer.locate_original_harness_issuer_source,
                ) as locate:
                    witnessed = MODULE.validate_consumed_seams(seams, known)
                self.assertEqual(locate.call_count, 1)
                self.assertEqual(set(witnessed), set(seams))
                self.assertTrue(all(witnessed.values()))
                # No blanket permission for unrelated Runtime files, even
                # when those files textually import this Harness provider.
                foreign = pg / "unrelated_production.rs"
                foreign.write_text(
                    'let dep = root.join("services/harness/src");',
                    encoding="utf-8",
                )
                self.assertFalse(
                    any(MODULE._allowed(row, seams) for row in observed(foreign))
                )

                # Refactor the actual executable test into a deeper module.
                moved = pg / "issuer" / "new_runtime_contract.rs"
                moved.parent.mkdir()
                first.rename(moved)
                moved_evidence = observed(moved)
                self.assertEqual(
                    len(MODULE.validate_consumed_seams(seams, moved_evidence)), 3
                )
                self.assertFalse(
                    any(MODULE._allowed(row, seams) for row in known),
                    "the superseded source location is not a consumer",
                )

                # A duplicated source test is an invalid, ambiguous witness.
                duplicate = pg / "issuer_copy.rs"
                duplicate.write_text(code, encoding="utf-8")
                with self.assertRaisesRegex(AssertionError, "stale dependency"):
                    MODULE.validate_consumed_seams(seams, moved_evidence)
                duplicate.unlink()

                # Without its actual Harness publisher/source references,
                # a test name and #[test] annotation grant nothing.
                moved.write_text(
                    code.replace('root.join("services/harness/src")', '"not-the-provider"'),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(AssertionError, "stale dependency"):
                    MODULE.validate_consumed_seams(seams, observed(moved))
                moved.write_text(code, encoding="utf-8")

                # A symlink into another directory is not a native owned test.
                moved.unlink()
                external = root / "foreign.rs"
                external.write_text(code, encoding="utf-8")
                moved.symlink_to(external)
                with self.assertRaisesRegex(AssertionError, "stale dependency"):
                    MODULE.validate_consumed_seams(
                        seams, MODULE.findings_for_text(
                            moved.relative_to(root).as_posix(), code, OWNERS,
                        ),
                    )

    def test_public_security_contract_is_allowed(self) -> None:
        finding = self.finding(
            "apps/web/src/security-agent-verifier.ts",
            'from "../../../platform/security/contracts/agent-request-verifier-v1/src/index.ts";',
        )
        self.assertTrue(MODULE._allowed(finding, SEAMS))

    def test_security_internal_source_is_not_covered_by_public_contract(self) -> None:
        finding = self.finding(
            "apps/web/src/security-agent-verifier.ts",
            'from "../../../platform/security/src/ordivon_security_v2/evidence.py";',
        )
        self.assertFalse(MODULE._allowed(finding, SEAMS))

    def test_source_glob_grants_only_one_path_segment(self) -> None:
        same_directory = self.finding(
            "services/harness/scripts/browser_security_probe.py",
            'source = "platform/security"',
        )
        nested_directory = self.finding(
            "services/harness/scripts/browser_security_probe/escape.py",
            'source = "platform/security"',
        )
        self.assertTrue(MODULE._allowed(same_directory, SEAMS))
        self.assertFalse(
            MODULE._allowed(nested_directory, SEAMS),
            "a single '*' in a source_glob must not authorize a different directory",
        )

    def test_source_glob_matches_git_names_without_path_normalization(self) -> None:
        for pattern, path, expected in (
            ("lib/*.py", "lib/.hidden.py", True),
            ("lib/*.py", "lib/line\nbreak.py", True),
            ("lib/*.py", "lib/\udcff.py", True),
            ("lib/*.py", r"lib/a\b.py", True),
            ("lib/*.py", "lib/Foo.PY", False),
            ("lib/*/x", "lib/.config/x", True),
            ("lib/**/x", "lib/a/x", True),
            ("lib/**/x", "lib/x", False),
            ("lib/**/x", "lib/a/b/x", False),
            ("lib/a?b", "lib/a/b", False),
            ("lib/a[!x]b", "lib/ayb", True),
            ("lib/a[!x]b", "lib/a/b", False),
            ("lib/a[.-0]b", "lib/a/b", False),
            ("lib/a[/]b", "lib/a/b", False),
            ("lib/[[]x]", "lib/[x]", True),
            ("lib//x", "lib/x", False),
            ("lib/./x", "lib/x", False),
            ("lib/x/", "lib/x", False),
        ):
            with self.subTest(pattern=pattern, path=path):
                self.assertEqual(MODULE._matches_source_glob(path, pattern), expected)

    def test_web_cold_ci_consumes_security_owner_lock_once(self) -> None:
        """Direct pnpm ci and mise verify must reach one Security lock authority."""
        import json
        import tomllib

        root = Path(__file__).resolve().parents[2]
        pkg = json.loads((root / "apps/web/package.json").read_text(encoding="utf-8"))
        mise = tomllib.loads((root / "apps/web/mise.toml").read_text(encoding="utf-8"))
        install = (
            "pnpm --dir ../../platform/security/contracts/"
            "agent-request-verifier-v1 install --frozen-lockfile"
        )
        self.assertIn(install, pkg["scripts"]["ci"])
        self.assertNotIn(install, mise["tasks"]["verify"]["run"])
        self.assertIn("pnpm run ci", mise["tasks"]["verify"]["run"])
        actual = self.finding(
            "apps/web/package.json",
            '"ci": "' + install + ' && pnpm typecheck && pnpm test"',
        )
        self.assertTrue(MODULE._allowed(actual, SEAMS))
        stale = self.finding("apps/web/mise.toml", install)
        self.assertFalse(MODULE._allowed(stale, SEAMS))

    def test_unrelated_web_file_cannot_gain_security_contract_by_owner_pair(self) -> None:
        finding = self.finding(
            "apps/web/src/store.ts",
            'const root = "../../../platform/security/contracts/agent-request-verifier-v1/";',
        )
        self.assertFalse(MODULE._allowed(finding, SEAMS))

    def test_authority_project_dependency_is_checked_independently_of_records(self) -> None:
        manifest = "catalogs/authorities/pyproject.toml"
        self.assertTrue(MODULE.is_active_path(manifest))
        edge, = MODULE.findings_for_text(manifest, (MODULE.ROOT / manifest).read_text(), OWNERS)
        self.assertEqual((edge.from_owner, edge.to_owner), ("//catalogs/authorities", "//packages/composition"))
        self.assertTrue(MODULE._allowed(edge, SEAMS))
        other = self.finding(manifest, 'other = {path="../../packages/data"}')
        self.assertFalse(MODULE._allowed(other, SEAMS))

    def test_external_authority_records_are_navigation_not_runtime_edges(self) -> None:
        self.assertFalse(MODULE.is_active_path(
            "catalogs/authorities/records/iso/iso-28500-2017.json"
        ))

    def test_meta_next_domain_knowledge_is_navigation_not_runtime_edges(self) -> None:
        self.assertFalse(MODULE.is_active_path(
            "profiles/domains/game/game-autonomous-interest-protocol-r7.json"
        ))

    def test_python_owner_packages_derive_from_source_roots(self) -> None:
        paths = (
            "services/host/src/ordivon_host_v2/__init__.py",
            "services/harness/src/ordivon_harness/__init__.py",
            "services/harness/src/ordivon_harness/internal/__init__.py",
        )
        self.assertEqual(
            MODULE.python_package_owners(paths, OWNERS),
            {"ordivon_host_v2": "//services/host", "ordivon_harness": "//services/harness"},
        )

    def test_internal_npm_dependency_cannot_hide_behind_package_name(self) -> None:
        import json
        from itertools import permutations

        # Exercise both an unscoped and a scoped NPM provider from real manifests.
        for consumer, provider in permutations(("apps/web", "capabilities/media")):
            with self.subTest(consumer=consumer, provider=provider):
                npm, cargo = MODULE.package_manifest_owners((f"{provider}/package.json",), OWNERS)
                (package,) = npm
                source = json.dumps({"dependencies": {package: "workspace:*"}})
                findings = MODULE.package_dependency_findings_for_text(
                    f"{consumer}/package.json", source, OWNERS, npm, cargo
                )
                self.assertEqual(len(findings), 1)
                self.assertEqual(
                    (findings[0].from_owner, findings[0].to_owner),
                    (f"//{consumer}", f"//{provider}"),
                )
                self.assertIn(package, findings[0].text)
                self.assertFalse(MODULE._allowed(findings[0], SEAMS))

    def test_internal_cargo_dependency_cannot_hide_behind_crate_name(self) -> None:
        path = "services/runtime/Cargo.toml"
        source = '''[package]
name = "runtime-probe"

[target.'cfg(unix)'.dev-dependencies]
harness = { package = "ordivon-harness-core", version = "0.1" }
'''
        findings = MODULE.package_dependency_findings_for_text(
            path, source, OWNERS, {}, {"ordivon-harness-core": "//services/harness"}
        )
        self.assertEqual(len(findings), 1)
        self.assertEqual(
            (findings[0].from_owner, findings[0].to_owner), ("//services/runtime", "//services/harness")
        )
        self.assertIn("ordivon-harness-core", findings[0].text)
        self.assertFalse(MODULE._allowed(findings[0], SEAMS))

    def test_manifest_package_owner_names_are_single_source(self) -> None:
        import json
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first = root / "apps/web/package.json"
            second = root / "capabilities/media/package.json"
            first.parent.mkdir(parents=True)
            second.parent.mkdir(parents=True)
            payload = {"name": "@ordivon/shared"}
            first.write_text(json.dumps(payload), encoding="utf-8")
            second.write_text(json.dumps(payload), encoding="utf-8")
            with patch.object(MODULE, "ROOT", root):
                with self.assertRaisesRegex(
                    AssertionError, "ambiguous NPM package owner"
                ):
                    MODULE.package_manifest_owners(
                        (
                            "apps/web/package.json",
                            "capabilities/media/package.json",
                        ),
                        OWNERS,
                    )

    def test_ast_catches_cross_owner_import_without_path_literal(self) -> None:
        path = "services/harness/src/ordivon_harness/foreign_effect.py"
        text = "from ordivon_host_v2.work_store import WorkStore"
        namespaces = {"ordivon_host_v2": "//services/host"}
        self.assertEqual(MODULE.findings_for_text(path, text, OWNERS), ())
        findings = MODULE.python_import_findings_for_text(
            path, text, OWNERS, namespaces
        )
        self.assertEqual(len(findings), 1)
        self.assertEqual((findings[0].from_owner, findings[0].to_owner), ("//services/harness", "//services/host"))
        self.assertFalse(MODULE._allowed(findings[0], SEAMS))

    def test_import_alias_and_own_package_do_not_depend_on_model_wording(self) -> None:
        path = "services/harness/src/ordivon_harness/foreign_effect.py"
        namespaces = {"ordivon_host_v2": "//services/host", "ordivon_harness": "//services/harness"}
        foreign = MODULE.python_import_findings_for_text(
            path, "import ordivon_host_v2.work_store as storage", OWNERS, namespaces
        )
        self.assertEqual(len(foreign), 1)
        self.assertEqual(foreign[0].import_module, "ordivon_host_v2.work_store")
        self.assertEqual(MODULE.python_import_findings_for_text(
            path, "import ordivon_harness.run_continuity", OWNERS, namespaces
        ), ())

    def test_public_python_import_needs_source_and_contract_bound_seam(self) -> None:
        path = "services/harness/src/ordivon_harness/public_bridge.py"
        namespaces = {"ordivon_host_v2": "//services/host"}
        seam = MODULE.Seam(
            "//services/harness", "//services/host", path, "ordivon_host_v2.public_api",
            "PUBLIC_PACKAGE_DEPENDENCY", "services/host/README.md",
        )
        def inspect(source_path: str, text: str):
            return MODULE.python_import_findings_for_text(
                source_path, text, OWNERS, namespaces
            )[0]
        self.assertTrue(MODULE._allowed(
            inspect(path, "from ordivon_host_v2.public_api import PublicReceipt"), (seam,)
        ))
        self.assertFalse(MODULE._allowed(
            inspect("services/harness/src/ordivon_harness/other.py",
                    "from ordivon_host_v2.public_api import PublicReceipt"), (seam,)
        ))
        self.assertFalse(MODULE._allowed(
            inspect(path, "from ordivon_host_v2.work_store import WorkStore"), (seam,)
        ))
        self.assertFalse(MODULE._allowed(
            inspect(path, "from ordivon_host_v2.public_api_private import Leaked"), (seam,)
        ))
        self.assertFalse(MODULE._allowed(
            inspect(path, "from ordivon_host_v2.work_store import WorkStore # ordivon_host_v2.public_api"), (seam,)
        ))

    def test_real_web_source_is_scanned(self) -> None:
        self.assertTrue(MODULE.is_active_path("apps/web/src/security-agent-verifier.ts"))


if __name__ == "__main__":
    unittest.main()
