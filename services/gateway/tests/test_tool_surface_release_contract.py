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


def test_real_installer_qualifies_sdk_and_abi_before_pointer_switch(tmp_path: Path) -> None:
    """Real shell + manifest/ABI comparator; only dependency install/SDK is a double."""
    import os
    import shutil
    import subprocess
    import sys

    repo = tmp_path / "repo"
    service = repo / "services/gateway"
    package = service / "packaging"
    package.mkdir(parents=True)
    shutil.copyfile(ROOT / "packaging/verify_tool_surface.py", package / "verify_tool_surface.py")
    (package / "windows").mkdir()
    (package / "windows/verify_release.py").write_text("# fixture SDK entrypoint")
    pin = sys.version.split()[0]
    (service / ".python-version").write_text(pin)
    prefix = tmp_path / "installed"
    fake_uv = tmp_path / "uv"
    fake_uv.write_text("""#!/bin/sh
set -eu
test "$1" = sync
test "$2" = --locked
for arg in "$@"; do project="$arg"; done
mkdir -p "$project/.venv/bin"
cat > "$project/.venv/bin/python" <<'SDK'
#!/bin/sh
set -eu
if [ "${2:-}" = --emit-native ]; then
    cat "$(dirname "$0")/../../native-fixture.json"
else
    test -f "$1"
    if [ "${FIXTURE_SDK_REJECT:-0}" = 1 ]; then exit 73; fi
fi
SDK
chmod +x "$project/.venv/bin/python"
""")
    fake_uv.chmod(0o755)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    git("init", "-q")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.invalid")

    def release(epoch, maximum):
        version = f"1.0.{epoch}"
        manifest = {
            "schemaVersion": 1,
            "kind": "ordivon.mcp-tool-surface",
            "service": "ordivon-gateway",
            "packageVersion": version,
            "surfaceEpoch": epoch,
            "tools": ["fixture.read"],
            "contractDigest": "sha256:" + str(epoch) * 64,
        }
        (service / "mcp-surface.json").write_text(json.dumps(manifest))
        (service / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
        contract = [
            {
                "name": "fixture.read",
                "inputSchema": {
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "maximum": maximum}},
                },
                "outputSchema": None,
            }
        ]
        (service / "native-fixture.json").write_text(json.dumps(contract))
        git("add", ".")
        git("commit", "-qm", version)
        return git("rev-parse", "HEAD")

    def install(commit, *flags, reject=False):
        env = {
            **os.environ,
            "ORDIVON_GATEWAY_RELEASE_UV": str(fake_uv),
            "ORDIVON_GATEWAY_RELEASE_PYTHON": str(Path(sys.executable).resolve()),
            "ORDIVON_GATEWAY_RELEASE_SERVICE_USER": "",
            "FIXTURE_SDK_REJECT": str(int(reject)),
        }
        return subprocess.run(
            [str(ROOT / "packaging/install_release.sh"), str(repo), commit, str(prefix), *flags],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    old = release(1, 100)
    installed = install(old)
    assert installed.returncode == 0, installed.stderr
    baseline = (prefix / "current").resolve()
    assert baseline == prefix / "releases" / old

    incompatible = release(2, 50)
    sdk_rejected = install(incompatible, reject=True)
    assert sdk_rejected.returncode == 73, sdk_rejected.stderr
    assert (prefix / "current").resolve() == baseline
    refused = install(incompatible)
    assert refused.returncode == 2, refused.stderr
    assert "native_public_abi=INCOMPATIBLE" in refused.stderr
    assert (prefix / "current").resolve() == baseline
    staged = install(incompatible, "--prepare-only")
    assert staged.returncode == 0, staged.stderr
    assert "activation=NOT_PERFORMED" in staged.stdout
    assert (prefix / "current").resolve() == baseline

    compatible = release(3, 200)
    promoted = install(compatible)
    assert promoted.returncode == 0, promoted.stderr
    assert "native_public_abi=COMPATIBLE" in promoted.stdout
    assert (prefix / "current").resolve() == prefix / "releases" / compatible
    assert not (prefix / "current.next").exists()

    before = (prefix / "current").resolve()
    (service / ".python-version").write_text("0.0.0")
    mismatched = release(4, 200)
    wrong_python = install(mismatched)
    assert wrong_python.returncode != 0
    assert "Gateway release Python mismatch" in wrong_python.stderr
    assert (prefix / "current").resolve() == before

    (service / ".python-version").write_text(pin)
    (service / "pyproject.toml").write_text('[project]\nversion = "0.0.0"\n')
    git("add", ".")
    git("commit", "-qm", "wrong manifest identity")
    wrong_manifest = install(git("rev-parse", "HEAD"))
    assert wrong_manifest.returncode != 0
    assert "manifest packageVersion" in wrong_manifest.stderr
    assert (prefix / "current").resolve() == before
