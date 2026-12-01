from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("change", "previous_epoch", "previous_version", "expected_error"),
    [
        ("schema", 2, "1.2.2", None),
        ("tools", 2, "1.2.2", None),
        ("schema", 3, "1.2.2", "without advancing surfaceEpoch"),
        ("tools", 3, "1.2.2", "without advancing surfaceEpoch"),
        ("schema", 2, "1.2.3", "without advancing packageVersion"),
        ("none", 2, "1.2.2", "surfaceEpoch changed even though"),
        ("none", 3, "1.2.2", None),
    ],
)
def test_release_guard_checks_actual_version_transition(
    tmp_path: Path, change: str, previous_epoch: int,
    previous_version: str, expected_error: str | None,
) -> None:
    # Independent fixtures: a normal release must never require updating this test.
    candidate = {
        "schemaVersion": 1, "kind": "ordivon.mcp-tool-surface",
        "service": "ordivon-host-v2", "packageVersion": "1.2.3",
        "surfaceEpoch": 3, "tools": ["fixture.get", "fixture.list"],
        "contractDigest": "sha256:" + "1" * 64,
    }
    current = dict(candidate, packageVersion=previous_version, surfaceEpoch=previous_epoch)
    if change == "schema":
        current["contractDigest"] = "sha256:" + "0" * 64
    elif change == "tools":
        current["tools"] = ["fixture.get"]
    candidate_path = tmp_path / "candidate.json"
    current_path = tmp_path / "current.json"
    project_path = tmp_path / "pyproject.toml"
    candidate_path.write_text(json.dumps(candidate), encoding="utf-8")
    current_path.write_text(json.dumps(current), encoding="utf-8")
    project_path.write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(ROOT / "packaging" / "verify_tool_surface.py"),
         str(candidate_path), str(project_path), str(current_path)],
        text=True, capture_output=True, check=False,
    )
    if expected_error is None:
        assert result.returncode == 0, result.stderr
        assert f"changed={str(change != 'none').lower()}" in result.stdout
    else:
        assert result.returncode != 0
        assert expected_error in result.stderr


def test_release_manifest_matches_native_mcp_schemas_not_just_names() -> None:
    import importlib.util

    verifier = ROOT / "packaging" / "verify_release.py"
    spec = importlib.util.spec_from_file_location("host_native_contract", verifier)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    asyncio.run(module.main())


def test_installed_sdk_verifier_rejects_schema_drift_even_with_same_names() -> None:
    import importlib.util

    import pytest

    verifier = ROOT / "packaging" / "verify_release.py"
    spec = importlib.util.spec_from_file_location("host_sdk_drift_negative", verifier)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.EXPECTED_CONTRACT_DIGEST = "sha256:" + "1" * 64
    with pytest.raises(BaseExceptionGroup) as error:
        asyncio.run(module.main())
    assert "Host native MCP input/output schema drift" in repr(error.value)


def test_linux_installer_verifies_frozen_host_schema_before_symlink_cutover() -> None:
    installer = (ROOT / "packaging" / "install_release.sh").read_text(encoding="utf-8")
    sdk_check = '"$RELEASE/.venv/bin/python" "$RELEASE/packaging/verify_release.py"'
    assert sdk_check in installer
    assert installer.index(sdk_check) < installer.index(
        'ln -sfn "releases/$COMMIT" "$PREFIX/current.next"'
    )
