"""Architecture regression: thoughts guide logic, logic contracts drive Owner adapters.

The tests guard *dependency direction*, not style/approval/identity policy.
"""

from __future__ import annotations

import ast
import asyncio
from importlib.util import resolve_name
from pathlib import Path
from typing import Any

import pytest

from ordivon_gateway.capabilities.host.dispatch import HostContinuityAdapter
from ordivon_gateway.logic.execution_refs import GatewayError
from ordivon_gateway.logic.host_tool_contracts import SOCIAL_WORK_HOST_TOOLS
from ordivon_gateway.logic.routing import default_routes

ROOT = Path(__file__).resolve().parents[1] / "src" / "ordivon_gateway"


def test_business_root_is_composition_and_public_schema_only() -> None:
    assert {p.name for p in ROOT.glob("*.py")} == {
        "__init__.py",
        "contracts.py",
        "mcp_server.py",
        "service.py",
    }
    assert (ROOT / "transport/http.py").exists()
    assert (ROOT / "transport/upstream.py").exists()


def _gateway_layers(source: str, package: str) -> set[str]:
    layers = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            paths = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            paths = [f"{base}.{item.name}" for item in node.names]
        else:
            continue
        for path in paths:
            root, _, layer = path.partition(".")
            if root == "ordivon_gateway":
                layers.add(layer.partition(".")[0])
                if layer.split(".")[:2] == ["security", "authzen_authorizer"]:
                    layers.add("security.authzen_authorizer")
    return layers


@pytest.mark.parametrize(
    ("directory", "forbidden"),
    [
        ("logic", {"capabilities", "transport", "security", "service", "mcp_server"}),
        ("capabilities", {"transport", "security.authzen_authorizer"}),
    ],
)
def test_dependency_direction_across_all_modules(directory: str, forbidden: set[str]) -> None:
    files = list((ROOT / directory).rglob("*.py"))
    assert files
    for file in files:
        package = ".".join(file.parent.relative_to(ROOT.parent).parts)
        layers = _gateway_layers(file.read_text(encoding="utf-8"), package)
        assert layers.isdisjoint(forbidden), (file, layers & forbidden)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from ... import security as adapter", {"security"}),
        ("import ordivon_gateway.transport.http as http", {"transport"}),
        ("from ordivon_gateway import capabilities as c", {"capabilities"}),
        ("from ...service import GatewayService", {"service"}),
        (
            "from ...security import authzen_authorizer as auth",
            {"security", "security.authzen_authorizer"},
        ),
        ("from .. import transport", {"logic"}),
        ("from third_party.security import verify", set()),
    ],
)
def test_dependency_check_resolves_package_relative_imports(source, expected):
    assert _gateway_layers(source, "ordivon_gateway.logic.nested") == expected


def test_route_table_is_an_exact_capability_to_natural_owner_mapping() -> None:
    routes = default_routes()
    assert all(key == route.capability for key, route in routes.items())
    assert routes["execution.linux"].owner_id == "runtime.linux"
    assert routes["execution.windows"].owner_id == "runtime.windows"
    assert routes["continuity.external"].owner_id == "host"
    assert routes["artifact.runtime"].owner_id == "runtime.dynamic"


def test_host_ability_forwards_exactly_one_owner_request_no_domain_claim() -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []

    class Caller:
        async def call_tool(
            self, owner_id: str, tool_name: str, arguments: dict[str, Any]
        ) -> dict[str, Any]:
            calls.append((owner_id, tool_name, arguments))
            return {"kind": "host-owner-response", "status": "unknown"}

    adapter = HostContinuityAdapter(Caller())  # type: ignore[arg-type]
    payload = {"workRef": "work:some:actual"}
    result = asyncio.run(adapter.call("work.get", payload))
    assert calls == [("host", "work.get", payload)]
    assert result == {"kind": "host-owner-response", "status": "unknown"}


def test_host_ability_rejects_unknown_tool_before_owner_effect() -> None:
    class NeverCalled:
        async def call_tool(self, *_args: Any) -> dict[str, Any]:
            raise AssertionError("unqualified Host tool must not reach the Owner")

    adapter = HostContinuityAdapter(NeverCalled())  # type: ignore[arg-type]
    assert "work.get" in SOCIAL_WORK_HOST_TOOLS
    with pytest.raises(GatewayError, match="unsupported Host Social Work tool"):
        asyncio.run(adapter.call("host.pool.stats", {}))
