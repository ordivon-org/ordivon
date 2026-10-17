from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_oci_cli_delegates_to_package_plugin() -> None:
    import artifact_packages.oci as oci

    spec = importlib.util.spec_from_file_location(
        "artifact_oci_package_cli", ROOT / "scripts/artifact_oci_package.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)

    assert module.execute_oci_package_stage is oci.execute_oci_package_stage
    assert module.run_oras is oci.run_oras
    assert module.evaluate_release_policy is oci.evaluate_release_policy


def test_oci_package_plugin_has_explicit_admission_staging_layout_and_release_nodes() -> None:
    path = ROOT / "artifact_packages/oci.py"
    source = path.read_text(encoding="utf-8")
    for name in (
        "_admit_package_inputs",
        "_stage_package_inputs",
        "_write_oci_layout",
        "_decide_release",
    ):
        assert f"def {name}(" in source

    tree = ast.parse(source)
    execute = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "execute_oci_package_stage"
    )
    assert execute.end_lineno is not None
    assert execute.end_lineno - execute.lineno + 1 <= 120


def test_oci_cli_does_not_reimplement_package_stage() -> None:
    source = (ROOT / "scripts/artifact_oci_package.py").read_text(encoding="utf-8")
    assert "def execute_oci_package_stage(" not in source
