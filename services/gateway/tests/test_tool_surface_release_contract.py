from __future__ import annotations

import asyncio
import json
from importlib.metadata import version
from pathlib import Path

import pytest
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
            digest = module.native_tool_contract_digest
            expected = manifest["contractDigest"]
            assert digest(listed.tools) == expected
            target = next(tool for tool in listed.tools if tool.name == "execution.inspect")
            without_hint = target.model_copy(update={"annotations": None})
            without_meta = target.model_copy(update={"meta": None})
            for mutation in (without_hint, without_meta):
                assert digest([mutation if t is target else t for t in listed.tools]) != expected

    asyncio.run(scenario())


def test_installed_sdk_verifier_fails_closed_when_live_tool_set_differs() -> None:
    # Real MCP SDK + real Gateway server, with a deliberately wrong expected
    # surface. A JSON manifest alone cannot detect this candidate drift.
    import importlib.util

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

    verifier = ROOT / "packaging" / "windows" / "verify_release.py"
    spec = importlib.util.spec_from_file_location("gateway_sdk_schema_consumer", verifier)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.EXPECTED_CONTRACT_DIGEST = "sha256:" + "0" * 64
    with pytest.raises(BaseExceptionGroup) as error:
        asyncio.run(module.main())
    assert "Gateway MCP tool input/output schema drift" in repr(error.value)


def test_gateway_qualified_reads_match_original_host_sdk_and_shipped_types():
    import subprocess

    root = ROOT.parents[1]
    source = root / "tools/repo/check_host_gateway_mcp_consumer_surface.py"

    def from_host(*args):
        return subprocess.check_output(
            [
                "uv",
                "run",
                "--isolated",
                "--locked",
                "--no-default-groups",
                "--project",
                str(ROOT.parent / "host"),
                "python",
                *args,
            ],
            cwd=root,
            text=True,
            timeout=120,
        )

    original = json.loads(from_host(str(source), "--emit", "host"))
    generated = from_host(str(ROOT / "packaging/project_host_reads.py"))
    shipped = ROOT / "src/ordivon_gateway/capabilities/host/read_outputs.py"
    assert shipped.read_text(encoding="utf-8") == generated

    async def compare():
        async with Client(build_server(), raise_exceptions=True) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            for name in ("work.list", "message.get"):
                assert tools[name].output_schema == original[name]["outputSchema"]
                assert tools[name].input_schema == original[name]["inputSchema"]

    asyncio.run(compare())
