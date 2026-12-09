from __future__ import annotations

import ast
import re
import runpy
import sys
import time
from pathlib import Path
import unittest
from runtime_test_git_fixtures import REPO


class ReleaseReadinessTests(unittest.TestCase):
    def test_runtime_binds_before_background_maintenance_reconciliation(self) -> None:
        source = (REPO / "crates/ordivon-runtime-mcp/src/main.rs").read_text(encoding="utf-8")
        bind = source.index("tokio::net::TcpListener::bind(app.bind).await?")
        maintenance = source.index("runtime.reconcile_maintenance_batch(reconcile_batch_size)")
        self.assertLess(bind, maintenance)
        self.assertNotIn("reconcile_all()", source[:bind])

    def test_deploy_wait_policy_has_no_legacy_five_minute_ceiling(self) -> None:
        module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        self.assertEqual(module["positive_float"]("301"), 301.0)
        self.assertEqual(module["positive_float"]("3600"), 3600.0)
        for invalid in ("0", "-1", "inf", "nan"):
            with self.assertRaises(Exception):
                module["positive_float"](invalid)

    def test_operations_tool_count_tracks_executable_e2e_catalog(self) -> None:
        source = ast.parse((REPO / "scripts/mcp_e2e.py").read_text(encoding="utf-8"))
        expected_tools = None
        for node in source.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(isinstance(target, ast.Name) and target.id == "EXPECTED_TOOLS" for target in node.targets):
                continue
            self.assertIsInstance(node.value, ast.Set)
            expected_tools = {
                element.value
                for element in node.value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            }
            break
        self.assertIsNotNone(expected_tools)
        count = len(expected_tools)
        operations = (REPO / "docs/operations.md").read_text(encoding="utf-8")
        documented_counts = {
            int(value)
            for value in re.findall(r"--expected-tool-count\s+(\d+)", operations)
        }
        self.assertEqual(documented_counts, {count})
        self.assertIn(f"expected {count}-Tool catalog", operations)

    def test_deploy_readiness_default_is_sixty_seconds(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        self.assertEqual(module["DEFAULT_READINESS_WAIT_SECONDS"], 60.0)

    def test_deploy_readiness_tolerates_delayed_mcp_while_service_stays_active(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        attempts = {"probe": 0}
        function_globals = module["wait_for_service_mcp_ready"].__globals__
        function_globals["service_active"] = lambda _systemctl, _service: True

        def delayed_probe(*_args, **_kwargs):
            attempts["probe"] += 1
            if attempts["probe"] < 3:
                raise RuntimeError("connection refused")
            return {"lifecycle": "modern", "toolCount": 2}

        function_globals["probe_mcp"] = delayed_probe
        result = module["wait_for_service_mcp_ready"](
            Path("/usr/bin/true"),
            "ordivon-runtime.service",
            Path("/tmp/runtime.env"),
            expected_tool_count=2,
            required=("workspace.get",),
            wait_seconds=0.5,
            require_modern=True,
            allow_legacy_fallback=False,
        )
        self.assertEqual(result["lifecycle"], "modern")
        self.assertEqual(attempts["probe"], 3)

    def test_deploy_readiness_fails_early_if_service_dies_after_active(self) -> None:
        scripts_path = str(REPO / "scripts")
        sys.path.insert(0, scripts_path)
        try:
            module = runpy.run_path(str(REPO / "scripts/ordivon-runtime-deploy"))
        finally:
            sys.path.remove(scripts_path)
        states = iter((True, True, False))
        function_globals = module["wait_for_service_mcp_ready"].__globals__
        function_globals["service_active"] = lambda _systemctl, _service: next(states, False)
        function_globals["probe_mcp"] = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("connection refused"))
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "service stopped before MCP readiness"):
            module["wait_for_service_mcp_ready"](
                Path("/usr/bin/true"),
                "ordivon-runtime.service",
                Path("/tmp/runtime.env"),
                expected_tool_count=2,
                required=("workspace.get",),
                wait_seconds=2.0,
                require_modern=True,
                allow_legacy_fallback=False,
            )
        self.assertLess(time.monotonic() - started, 0.5)


if __name__ == "__main__":
    unittest.main()
