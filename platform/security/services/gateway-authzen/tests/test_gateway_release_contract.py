"""Bind the AuthZEN cross-release check to the reviewed Gateway inventory."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
AUTHZEN_SOURCE = Path("platform/security/services/gateway-authzen")
GATEWAY_INVENTORY = Path("services/gateway/enforcement-surface.json")

_SAMPLE = (
    b'{"tools":[{"name":"message.get","routeOwner":"host","operation":"read"},'
    b'{"name":"message.post","routeOwner":"host","operation":"write"},'
    b'{"name":"job.get","routeOwner":"runtime","operation":"read"}]}'
)
_SAMPLE_SHA256 = "43ecb1826f9152dbaf9f4bc184dd1439d434d82e3124bf5fcea2b50bbeb0ce6c"


def _read_gateway_host_tools(inventory: Path, expected_sha256: str | None) -> set[str]:
    try:
        contents = inventory.read_bytes()
    except FileNotFoundError as exc:
        raise ValueError("Gateway enforcement surface artifact is missing.") from exc
    if expected_sha256 is not None:
        if re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256) is None:
            raise ValueError("Gateway enforcement surface expected SHA-256 must be 64 hex digits.")
        if hashlib.sha256(contents).hexdigest() != expected_sha256.lower():
            raise ValueError("Gateway enforcement surface artifact SHA-256 mismatch.")
    entries = json.loads(contents)["tools"]
    return {
        item["name"]
        for item in entries
        if item["routeOwner"] == "host" and item["operation"] == "read"
    }


def _source_inventory() -> Path | None:
    """Preserve the ordinary Security test in its actual tracked checkout."""
    try:
        root = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--show-toplevel"],
            capture_output=True,
            check=True,
            text=True,
            timeout=5,
        )
        checkout = Path(root.stdout.removesuffix("\n"))
        if not checkout.is_absolute() or checkout / AUTHZEN_SOURCE != ROOT:
            return None
        subprocess.run(
            [
                "git",
                "-C",
                str(checkout),
                "ls-files",
                "--error-unmatch",
                "--",
                str(AUTHZEN_SOURCE / "pyproject.toml"),
                str(GATEWAY_INVENTORY),
            ],
            capture_output=True,
            check=True,
            timeout=5,
        )
    except OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired:
        return None
    return checkout / GATEWAY_INVENTORY


def _opa_value(opa: str, rule: str) -> object:
    result = subprocess.run(
        [
            opa,
            "eval",
            "--data",
            str(ROOT / "policies/gateway_artifact.rego"),
            "--format=json",
            f"data.ordivon.security.gateway_artifact.{rule}",
        ],
        text=True,
        capture_output=True,
        check=True,
        timeout=15,
    )
    return json.loads(result.stdout)["result"][0]["expressions"][0]["value"]


def test_security_read_selector_surface_matches_gateway_inventory(
    pytestconfig: pytest.Config,
) -> None:
    inventory = pytestconfig.getoption("--gateway-enforcement-surface")
    expected_sha256 = pytestconfig.getoption("--gateway-enforcement-surface-sha256")
    if (inventory is None) != (expected_sha256 is None):
        pytest.fail("Gateway enforcement surface path and expected SHA-256 are required together.")
    release_check = inventory is not None
    if inventory is None:
        inventory = _source_inventory()
        if inventory is None:
            pytest.fail(
                "Standalone AuthZEN validation requires --gateway-enforcement-surface "
                "and --gateway-enforcement-surface-sha256."
            )

    gateway_reads = _read_gateway_host_tools(inventory, expected_sha256)
    assert gateway_reads

    opa = shutil.which("opa")
    if opa is None:
        if release_check:
            pytest.fail("Standalone AuthZEN validation requires native OPA.")
        pytest.skip("requires native OPA")

    actual = _opa_value(opa, "host_read_selector_fields")
    assert isinstance(actual, dict)
    assert set(actual) == gateway_reads

    required = _opa_value(opa, "host_read_required_fields")
    assert isinstance(required, dict)
    assert all(set(fields).issubset(actual[tool]) for tool, fields in required.items())
    assert required["message.get"] == ["messageRef"]


def test_matching_inventory_yields_only_host_reads(tmp_path: Path) -> None:
    inventory = tmp_path / "enforcement-surface.json"
    inventory.write_bytes(_SAMPLE)
    assert _read_gateway_host_tools(inventory, _SAMPLE_SHA256) == {"message.get"}


def test_missing_inventory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="artifact is missing"):
        _read_gateway_host_tools(tmp_path / "enforcement-surface.json", _SAMPLE_SHA256)


def test_wrong_inventory_digest_is_rejected(tmp_path: Path) -> None:
    inventory = tmp_path / "enforcement-surface.json"
    inventory.write_bytes(_SAMPLE)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        _read_gateway_host_tools(inventory, "0" * 64)
