from __future__ import annotations

import asyncio
import json
from importlib.metadata import version
from pathlib import Path

from mcp import Client

from ordivon_gateway.mcp_server import build_server

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "mcp-surface.json"


def test_release_manifest_matches_exact_mcp_surface_and_package_identity() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    async def scenario() -> None:
        async with Client(build_server(), raise_exceptions=True) as client:
            listed = await client.list_tools()
            names = sorted(tool.name for tool in listed.tools)
            assert names == manifest["tools"]
            assert version("ordivon-gateway") == manifest["packageVersion"]
            assert client.server_info is not None
            assert client.server_info.version == manifest["packageVersion"]
            import importlib.util

            verifier = ROOT / "packaging" / "windows" / "verify_release.py"
            spec = importlib.util.spec_from_file_location(
                "gateway_native_contract_digest", verifier
            )
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            assert module.native_tool_contract_digest(listed.tools) == manifest["contractDigest"]

    asyncio.run(scenario())


def test_release_guard_rejects_surface_change_without_epoch_advance(tmp_path: Path) -> None:
    import subprocess

    candidate = json.loads(MANIFEST.read_text(encoding="utf-8"))
    current = dict(candidate)
    current["packageVersion"] = "0.4.0"
    current["tools"] = candidate["tools"][:-1]
    current_path = tmp_path / "current.json"
    current_path.write_text(json.dumps(current), encoding="utf-8")
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "packaging" / "verify_tool_surface.py"),
            str(MANIFEST),
            str(ROOT / "pyproject.toml"),
            str(current_path),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert "without advancing surfaceEpoch" in result.stderr

    # The same genuine schema change is admissible with a new epoch and
    # version; the actual release CLI, not a pinned epoch literal, decides.
    current["surfaceEpoch"] = candidate["surfaceEpoch"] - 1
    current_path.write_text(json.dumps(current), encoding="utf-8")
    result = subprocess.run(result.args, text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stderr
    assert "changed=true" in result.stdout


def test_release_guard_detects_schema_drift_with_unchanged_tool_names(tmp_path: Path) -> None:
    """Changing MCP inputs with the same names must advance release identity."""
    import subprocess

    candidate = json.loads(MANIFEST.read_text(encoding="utf-8"))
    candidate["contractDigest"] = "sha256:" + "1" * 64
    current = dict(candidate)
    current["contractDigest"] = "sha256:" + "0" * 64
    candidate_path = tmp_path / "candidate.json"
    current_path = tmp_path / "current.json"
    candidate_path.write_text(json.dumps(candidate), encoding="utf-8")
    current_path.write_text(json.dumps(current), encoding="utf-8")
    result = subprocess.run(
        [
            "python3",
            str(ROOT / "packaging" / "verify_tool_surface.py"),
            str(candidate_path),
            str(ROOT / "pyproject.toml"),
            str(current_path),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert "without advancing surfaceEpoch" in result.stderr


def test_linux_release_promotion_requires_actual_installed_sdk_surface() -> None:
    # Static source manifest checks do not prove what the installed MCP SDK
    # and owner server really expose after the frozen environment is created.
    installer = (ROOT / "packaging" / "install_release.sh").read_text(encoding="utf-8")
    sdk_check = '"$RELEASE/.venv/bin/python" "$RELEASE/packaging/windows/verify_release.py"'
    assert sdk_check in installer
    assert installer.index(sdk_check) < installer.index(
        'ln -sfn "releases/$COMMIT" "$PREFIX/current.next"'
    )


def test_installed_sdk_verifier_fails_closed_when_live_tool_set_differs() -> None:
    # Real MCP SDK + real Gateway server, with a deliberately wrong expected
    # surface. A JSON manifest alone cannot detect this candidate drift.
    import importlib.util

    import pytest

    verifier = ROOT / "packaging" / "windows" / "verify_release.py"
    spec = importlib.util.spec_from_file_location("gateway_sdk_release_consumer", verifier)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.EXPECTED = module.EXPECTED[:-1]
    with pytest.raises(BaseExceptionGroup) as error:
        asyncio.run(module.main())
    assert "Gateway MCP surface drift" in repr(error.value)


def test_installed_sdk_verifier_rejects_schema_drift_even_when_tools_unchanged() -> None:
    """Official SDK tools/list schema matters, even if all names remain."""
    import importlib.util

    import pytest

    verifier = ROOT / "packaging" / "windows" / "verify_release.py"
    spec = importlib.util.spec_from_file_location("gateway_sdk_schema_consumer", verifier)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.EXPECTED_CONTRACT_DIGEST = "sha256:" + "0" * 64
    with pytest.raises(BaseExceptionGroup) as error:
        asyncio.run(module.main())
    assert "Gateway MCP tool input/output schema drift" in repr(error.value)


def test_linux_release_installer_enforces_surface_manifest() -> None:
    installer = (ROOT / "packaging" / "install_release.sh").read_text(encoding="utf-8")
    assert "verify_tool_surface.py" in installer
    assert '"$RELEASE/mcp-surface.json"' in installer


def _native_abi_verifier():
    """Reuse the existing release verifier, never introduce another tool registry."""
    import importlib.util

    verifier = ROOT / "packaging" / "verify_tool_surface.py"
    spec = importlib.util.spec_from_file_location("gateway_native_public_abi", verifier)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _old_client_contract() -> list[dict]:
    return [
        {
            "name": "topic.list",
            "inputSchema": {
                "type": "object",
                "properties": {"spaceRef": {"type": "string"}},
                "required": ["spaceRef"],
            },
            "outputSchema": {
                "type": "object",
                "properties": {"topics": {"type": "array"}},
                "required": ["topics"],
            },
        }
    ]


def test_native_public_abi_preserves_old_clients_after_optional_addition() -> None:
    from copy import deepcopy

    old = _old_client_contract()
    candidate = deepcopy(old)
    candidate[0]["inputSchema"]["properties"]["includeArchived"] = {
        "type": "boolean",
        "default": False,
        "title": "Includearchived",
    }
    candidate.append(
        {"name": "capability.search", "inputSchema": {"type": "object"}, "outputSchema": None}
    )
    assert _native_abi_verifier().compare_native_tool_contracts(old, candidate) == []


def test_native_public_abi_detects_deleted_tool_and_argument() -> None:
    from copy import deepcopy

    old = _old_client_contract()
    assert any(
        "removed tool topic.list" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, [])
    )
    candidate = deepcopy(old)
    del candidate[0]["inputSchema"]["properties"]["spaceRef"]
    assert any(
        "input removed field topic.list.spaceRef" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, candidate)
    )


def test_native_public_abi_detects_new_required_and_tightened_input() -> None:
    from copy import deepcopy

    old = _old_client_contract()
    candidate = deepcopy(old)
    candidate[0]["inputSchema"]["properties"]["includeArchived"] = {"type": "boolean"}
    candidate[0]["inputSchema"]["required"].append("includeArchived")
    assert any(
        "input new required topic.list.includeArchived" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, candidate)
    )

    candidate = deepcopy(old)
    candidate[0]["inputSchema"]["properties"]["spaceRef"] = {"type": "string", "minLength": 100}
    assert any(
        "input changed field topic.list.spaceRef" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, candidate)
    )


def test_native_public_abi_detects_output_contract_loss() -> None:
    from copy import deepcopy

    old = _old_client_contract()
    candidate = deepcopy(old)
    candidate[0]["outputSchema"]["properties"].pop("topics")
    assert any(
        "output removed field topic.list.topics" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, candidate)
    )


def test_native_public_abi_ignores_descriptions_but_not_defaults() -> None:
    from copy import deepcopy

    old = _old_client_contract()
    old[0]["inputSchema"]["properties"]["spaceRef"]["description"] = "Original"
    candidate = deepcopy(old)
    candidate[0]["inputSchema"]["properties"]["spaceRef"]["description"] = "Updated"
    assert _native_abi_verifier().compare_native_tool_contracts(old, candidate) == []
    candidate[0]["inputSchema"]["properties"]["spaceRef"]["default"] = "unexpected"
    assert any(
        "input changed field topic.list.spaceRef" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, candidate)
    )


def test_release_native_public_abi_gate_is_before_atomic_promotion() -> None:
    """A changed digest/epoch alone cannot authorize breaking older Agents."""
    installer = (ROOT / "packaging" / "install_release.sh").read_text(encoding="utf-8")
    assert '"$PREFIX/current/.venv/bin/python"' in installer
    assert "--emit-native" in installer
    assert "--compare-native" in installer
    assert "native_public_abi=INCOMPATIBLE" in installer
    assert installer.index("--compare-native") < installer.index('ln -sfn "releases/$COMMIT"')
    # Preparations can preserve a precise incompatibility report, while
    # promotion MUST fail before changing the existing current symlink.
    assert 'if [ "$PREPARE_ONLY" != true ]; then' in installer


def test_native_public_abi_detects_lost_required_output_and_schema_definition() -> None:
    from copy import deepcopy

    old = _old_client_contract()
    new = deepcopy(old)
    new[0]["outputSchema"]["required"] = []
    assert any(
        "output lost required topic.list.topics" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, new)
    )
    old[0]["inputSchema"]["$defs"] = {"Custom": {"type": "string"}}
    new = deepcopy(old)
    new[0]["inputSchema"]["$defs"]["Custom"] = {"type": "integer"}
    assert any(
        "input changed definition topic.list.Custom" in e
        for e in _native_abi_verifier().compare_native_tool_contracts(old, new)
    )


def test_native_public_abi_distinguishes_integer_variance() -> None:
    from copy import deepcopy

    narrow = {"type": "integer", "minimum": 1, "maximum": 100}
    wide = {"type": "integer", "minimum": 0, "maximum": 200}
    compare = _native_abi_verifier().compare_native_tool_contracts
    old = _old_client_contract()
    old[0]["inputSchema"]["properties"]["n"] = narrow
    old[0]["outputSchema"]["properties"]["n"] = wide
    new = deepcopy(old)
    new[0]["inputSchema"]["properties"]["n"] = wide
    new[0]["outputSchema"]["properties"]["n"] = narrow
    assert compare(old, new) == []
    assert len(compare(new, old)) == 2

    # Default and unsupported predicates are not proved compatible.
    changed = deepcopy(new)
    changed[0]["inputSchema"]["properties"]["n"]["default"] = 1
    assert compare(old, changed)
    changed = deepcopy(new)
    changed[0]["inputSchema"]["properties"]["n"]["multipleOf"] = 2
    assert compare(old, changed)
