from pathlib import Path
from types import SimpleNamespace

import pytest

from ordivon_harness import independent_cli
from ordivon_harness.cli import build_parser


def test_gateway_run_requires_native_claim_before_opening_store(monkeypatch):
    monkeypatch.setattr(independent_cli, "_gateway_factory", lambda _: object())
    def unavailable_db():
        pytest.fail("opening Harness PostgreSQL before validating Claim transport")
    monkeypatch.setattr(independent_cli, "configured_postgres", unavailable_db)

    args = build_parser().parse_args(["run", "not-opened.json"])
    with pytest.raises(ValueError, match="--runtime-claim-url"):
        independent_cli.dispatch(args, clock_ms=lambda: 10)


@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1:2345/mcp",
    "https://127.0.0.1:2345/harness/mcp",
    "https://example.invalid/harness/mcp",
    "http://127.0.0.1:2345/harness/mcp?other=route",
])
def test_privileged_claim_client_refuses_other_destinations(endpoint):
    args = SimpleNamespace(
        runtime_claim_url=endpoint,
        runtime_claim_bearer_token_file=Path("/not-read"),
    )
    with pytest.raises(ValueError, match="loopback"):
        independent_cli._native_claim_client(args, object())


def test_native_claim_transport_uses_its_own_endpoint_and_bearer_file(tmp_path):
    f = tmp_path / "runtime-claim-bearer"
    args = build_parser().parse_args([
        "resume", "harness-run:exact",
        "--gateway-url", "http://127.0.0.1:8899/mcp",
        "--gateway-bearer-token-file", str(tmp_path / "gateway-bearer"),
        "--runtime-claim-url", "http://127.0.0.1:14550/harness/mcp",
        "--runtime-claim-bearer-token-file", str(f),
    ])
    client = independent_cli._native_claim_client(args, object())
    assert client.component.url == "http://127.0.0.1:14550/harness/mcp"
    assert client.bearer_token_file == f
