from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def _version(value: str) -> tuple[int, int, int]:
    match = VERSION_RE.fullmatch(value)
    if match is None:
        raise SystemExit(f"packageVersion must be numeric semver: {value!r}")
    return tuple(int(part) for part in match.groups())


def _load_manifest(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schemaVersion") != 1 or data.get("kind") != "ordivon.mcp-tool-surface":
        raise SystemExit(f"invalid MCP surface manifest: {path}")
    tools = data.get("tools")
    if not isinstance(tools, list) or not tools or tools != sorted(set(tools)):
        raise SystemExit(f"tools must be a non-empty sorted unique list: {path}")
    if not isinstance(data.get("surfaceEpoch"), int) or data["surfaceEpoch"] < 1:
        raise SystemExit(f"surfaceEpoch must be a positive integer: {path}")
    _version(str(data.get("packageVersion", "")))
    digest = data.get("contractDigest")
    if digest is not None and (
        not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    ):
        raise SystemExit(f"invalid native MCP contractDigest: {path}")
    return data


def main() -> None:
    if sys.argv[1:] == ["--emit-native"]:
        import asyncio

        print(json.dumps(asyncio.run(_emit_native_contracts()), sort_keys=True))
        return
    if len(sys.argv) == 4 and sys.argv[1] == "--compare-native":
        old = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        new = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
        issues = compare_native_tool_contracts(old, new)
        print(json.dumps({"compatible": not issues, "incompatibilities": issues}, sort_keys=True))
        if issues:
            raise SystemExit(2)
        return
    if len(sys.argv) != 4:
        raise SystemExit(
            "usage: verify_tool_surface.py <candidate-manifest> <candidate-pyproject> <current-manifest>"
        )
    candidate_path = Path(sys.argv[1])
    pyproject_path = Path(sys.argv[2])
    current_path = Path(sys.argv[3])
    if not candidate_path.is_file():
        raise SystemExit(f"candidate release is missing {candidate_path.name}")
    candidate = _load_manifest(candidate_path)
    if "contractDigest" not in candidate:
        raise SystemExit("candidate must carry native MCP tools/list contractDigest")
    project = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))["project"]
    project_version = str(project["version"])
    if project_version != candidate["packageVersion"]:
        raise SystemExit(
            f"manifest packageVersion {candidate['packageVersion']} != pyproject version {project_version}"
        )
    if not current_path.is_file():
        print(
            f"surface_contract=bootstrap service={candidate['service']} epoch={candidate['surfaceEpoch']} version={project_version}"
        )
        return

    current = _load_manifest(current_path)
    if current["service"] != candidate["service"]:
        raise SystemExit("candidate/current MCP surface service identity differs")
    current_epoch = int(current["surfaceEpoch"])
    candidate_epoch = int(candidate["surfaceEpoch"])
    # The existing Tool names do not uniquely identify a protocol contract:
    # MCP defines inputSchema and optional outputSchema per discovered Tool.
    # Old releases lacking a digest are conservatively treated as changed.
    tools_changed = (
        current["tools"] != candidate["tools"]
        or current.get("contractDigest") != candidate["contractDigest"]
    )
    if tools_changed:
        if candidate_epoch <= current_epoch:
            raise SystemExit("tool surface changed without advancing surfaceEpoch")
        if _version(candidate["packageVersion"]) <= _version(current["packageVersion"]):
            raise SystemExit("tool surface changed without advancing packageVersion")
    elif candidate_epoch != current_epoch:
        raise SystemExit("surfaceEpoch changed even though the tool surface is unchanged")
    print(
        "surface_contract=pass "
        f"service={candidate['service']} epoch={candidate_epoch} version={project_version} changed={str(tools_changed).lower()}"
    )


def _semantic_schema(value: Any) -> Any:
    """Ignore prose but retain wire defaults, bounds, types and enum contracts."""
    if isinstance(value, dict):
        return {
            key: _semantic_schema(item)
            for key, item in value.items()
            if key not in {"title", "description", "examples"}
        }
    if isinstance(value, list):
        return [_semantic_schema(item) for item in value]
    return value


# Supported numeric fragment only. Unsupported predicates remain unknown;
# the caller retains the conservative structural comparison in those cases.
_ANNOTATIONS = {"title", "description", "examples"}


def _integer_interval(schema: Any) -> tuple[int | None, int | None, bool] | None:
    if not isinstance(schema, dict):
        return None
    nullable = "anyOf" in schema
    if nullable:
        if schema.keys() - (_ANNOTATIONS | {"anyOf", "default"}):
            return None
        branches = schema["anyOf"]
        if not isinstance(branches, list) or len(branches) != 2:
            return None
        integers = [b for b in branches if isinstance(b, dict) and b.get("type") == "integer"]
        nulls = [
            b
            for b in branches
            if isinstance(b, dict)
            and b.get("type") == "null"
            and not b.keys() - (_ANNOTATIONS | {"type"})
        ]
        if len(integers) != 1 or len(nulls) != 1 or "default" in integers[0]:
            return None
        value = integers[0]
    else:
        value = schema
    if value.get("type") != "integer" or value.keys() - (
        _ANNOTATIONS | {"type", "minimum", "maximum", "default"}
    ):
        return None
    low, high = value.get("minimum"), value.get("maximum")
    if any(k in value and type(value[k]) is not int for k in ("minimum", "maximum")):
        return None
    if low is not None and high is not None and low > high:
        return None
    if "default" in schema:
        default = schema["default"]
        if not (
            (default is None and nullable)
            or (
                type(default) is int
                and (low is None or low <= default)
                and (high is None or default <= high)
            )
        ):
            return None
    return low, high, nullable


def _difference_witness(
    a: tuple[int | None, int | None, bool], b: tuple[int | None, int | None, bool]
) -> tuple[bool, int | None]:
    lo, hi, nullable = a
    other_lo, other_hi, other_nullable = b
    if nullable and not other_nullable:
        return True, None
    if other_lo is not None and (lo is None or lo < other_lo):
        return True, min(other_lo - 1, hi) if hi is not None else other_lo - 1
    if other_hi is not None and (hi is None or hi > other_hi):
        return True, max(other_hi + 1, lo) if lo is not None else other_hi + 1
    return False, None


def compare_integer_input(host: Any, gateway: Any) -> dict[str, Any]:
    a, b = _integer_interval(host), _integer_interval(gateway)
    if a is None or b is None:
        return {
            "relation": "UNKNOWN",
            "defaultRelation": "UNKNOWN",
            "hasHostOnlyWitness": None,
            "hostOnlyWitness": None,
            "hasGatewayOnlyWitness": None,
            "gatewayOnlyWitness": None,
        }
    left, x = _difference_witness(a, b)
    right, y = _difference_witness(b, a)
    relation = (
        "INCOMPARABLE"
        if left and right
        else "GATEWAY_STRICTER"
        if left
        else "GATEWAY_WIDER"
        if right
        else "EQUAL"
    )
    same_default = ("default" in host) == ("default" in gateway) and (
        host.get("default") == gateway.get("default")
    )
    return {
        "relation": relation,
        "defaultRelation": "EQUAL" if same_default else "DIFFERENT",
        "hasHostOnlyWitness": left,
        "hostOnlyWitness": x,
        "hasGatewayOnlyWitness": right,
        "gatewayOnlyWitness": y,
    }


def _integer_change_proven_compatible(previous: Any, candidate: Any, *, input_side: bool) -> bool:
    comparison = compare_integer_input(previous, candidate)
    if comparison["defaultRelation"] != "EQUAL":
        return False
    key = "hasHostOnlyWitness" if input_side else "hasGatewayOnlyWitness"
    return comparison[key] is False


def _tool_contract_map(contracts: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(contracts, list):
        raise ValueError("native MCP contracts must be a list")
    values: dict[str, dict[str, Any]] = {}
    for item in contracts:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError("invalid native MCP tool row")
        name = item["name"]
        if not name or name in values or not isinstance(item.get("inputSchema"), dict):
            raise ValueError(f"duplicate/invalid native MCP input tool: {name}")
        if (
            "outputSchema" in item
            and item["outputSchema"] is not None
            and not isinstance(item["outputSchema"], dict)
        ):
            raise ValueError(f"invalid native MCP output schema: {name}")
        values[name] = item
    return values


def _compare_object_schema(
    name: str, field: str, previous: Any, candidate: Any, *, input_side: bool
) -> list[str]:
    issues: list[str] = []
    if previous is None:
        return issues
    if not isinstance(previous, dict) or not isinstance(candidate, dict):
        return [f"{field} removed schema {name}"]
    previous_props = previous.get("properties", {})
    next_props = candidate.get("properties", {})
    previous_defs = previous.get("$defs", {})
    next_defs = candidate.get("$defs", {})
    if not all(
        isinstance(value, dict) for value in (previous_props, next_props, previous_defs, next_defs)
    ):
        return [f"{field} malformed schema {name}"]

    old_required = set(previous.get("required", []))
    new_required = set(candidate.get("required", []))
    required_delta = new_required - old_required if input_side else old_required - new_required
    for prop in sorted(required_delta):
        issues.append(f"{field} {'new' if input_side else 'lost'} required {name}.{prop}")
    for prop in sorted(previous_props.keys() - next_props.keys()):
        issues.append(f"{field} removed field {name}.{prop}")
    for prop in sorted(previous_props.keys() & next_props.keys()):
        if _semantic_schema(previous_props[prop]) != _semantic_schema(
            next_props[prop]
        ) and not _integer_change_proven_compatible(
            previous_props[prop], next_props[prop], input_side=input_side
        ):
            issues.append(f"{field} changed field {name}.{prop}")
    for definition in sorted(previous_defs.keys() - next_defs.keys()):
        issues.append(f"{field} removed definition {name}.{definition}")
    for definition in sorted(previous_defs.keys() & next_defs.keys()):
        if _semantic_schema(previous_defs[definition]) != _semantic_schema(next_defs[definition]):
            issues.append(f"{field} changed definition {name}.{definition}")
    # The outer object constraints matter too: additionalProperties=false,
    # oneOf/anyOf, maxProperties and new closed-world clauses can break callers.
    ignored = {"properties", "required", "$defs", "title", "description", "examples"}
    old_outer = {k: v for k, v in previous.items() if k not in ignored}
    new_outer = {k: v for k, v in candidate.items() if k not in ignored}
    if _semantic_schema(old_outer) != _semantic_schema(new_outer):
        issues.append(f"{field} changed object constraints {name}")
    return issues


def compare_native_tool_contracts(previous: Any, candidate: Any) -> list[str]:
    """Conservative schema check with proved integer interval variance.

    This is NOT a claim of behavioral, authorization, or deployed Agent
    compatibility. A reported change requires owner-qualified consumer
    evidence or a versioned ABI, not a guessed waiver.
    """
    old = _tool_contract_map(previous)
    new = _tool_contract_map(candidate)
    issues = [f"removed tool {name}" for name in sorted(old.keys() - new.keys())]
    for name in sorted(old.keys() & new.keys()):
        issues.extend(
            _compare_object_schema(
                name,
                "input",
                old[name]["inputSchema"],
                new[name]["inputSchema"],
                input_side=True,
            )
        )
        issues.extend(
            _compare_object_schema(
                name,
                "output",
                old[name].get("outputSchema"),
                new[name].get("outputSchema"),
                input_side=False,
            )
        )
    return issues


async def _emit_native_contracts() -> list[dict[str, Any]]:
    # Use the venv's ORIGINAL installed mcp package and Gateway implementation.
    # No copied registry, Host PG connection, or production effects.
    from mcp import Client

    from ordivon_gateway.mcp_server import build_server

    async with Client(build_server(), raise_exceptions=True) as client:
        tools = (await client.list_tools()).tools
    return [
        {
            "name": row["name"],
            "inputSchema": row["inputSchema"],
            "outputSchema": row.get("outputSchema"),
        }
        for row in (
            tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools
        )
    ]


if __name__ == "__main__":
    main()
