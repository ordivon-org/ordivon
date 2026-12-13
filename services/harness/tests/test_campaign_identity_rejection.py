from __future__ import annotations

import asyncio
import hashlib
import json
from unittest.mock import patch

import pytest
import rfc8785

from agent_automation_registry import AgentAutomationRegistryError, CampaignRegistry
from agent_automation_mcp import McpSettings, build_server
from test_agent_automation_mcp import config


def current_spec():
    return {
        "campaignId": "campaign:fixture",
        "sharedPrompt": "private-fixture-body",
        "roster": [{"agentId": "A01", "roleCard": "fixture"}],
    }


def fixture_registry(tmp_path):
    cp = tmp_path / "config.json"
    cp.write_text(json.dumps(config(tmp_path)))
    token = tmp_path / "token"
    token.write_text("x" * 48)
    token.chmod(0o600)
    server = build_server(McpSettings(config_file=cp, token_file=token))
    tools = {t.name: t for t in server._tool_manager.list_tools()}
    return CampaignRegistry(tmp_path / "state"), tools


@pytest.mark.parametrize("retired_fields", [
    {"sharedAttachments": []},
    {"workBinding": {"workRef": "work:fixture", "workRevision": 1,
                     "workSnapshotDigest": "sha256:" + "b" * 64}},
    {"sharedAttachments": [], "workBinding": {}},
    {"unknownField": True},
])
def test_verified_noncurrent_identity_is_evidence_not_execution(tmp_path, retired_fields):
    registry, tools = fixture_registry(tmp_path)
    value = {**current_spec(), **retired_fields}
    raw = rfc8785.dumps(value)
    ref = "sha256:" + hashlib.sha256(raw).hexdigest()
    blob = registry.blob_root / ref[7:]
    blob.write_bytes(raw)

    with (
        patch("agent_automation_mcp.BrowserlessAutomationService",
              side_effect=AssertionError("inspection must not construct execution service")),
        patch.object(registry, "register", side_effect=AssertionError("must not register")),
    ):
        response = asyncio.run(tools["campaign.inspect"].fn(campaignRef=ref))
    assert response.is_error
    evidence = response.structured_content["registryReadback"]
    assert evidence == {
        "kind": "verified_content_rejected",
        "campaignRef": ref,
        "descriptor": {"mediaType": "application/vnd.ordivon.agent-campaign.v2+json",
                       "digest": ref, "size": len(raw)},
        "currentSpec": "rejected",
        "admissionEvaluated": False,
    }
    assert "private-fixture-body" not in json.dumps(response.structured_content)
    census = registry.list_registered()
    assert census["registered"] == 0
    assert census["issues"][0]["registryReadback"] == evidence
    with pytest.raises(AgentAutomationRegistryError):
        registry.resolve(ref)
    with pytest.raises(AgentAutomationRegistryError):
        registry.register(value)
    assert blob.read_bytes() == raw
    assert list(registry.blob_root.iterdir()) == [blob]


@pytest.mark.parametrize("failure", ["wrong_digest", "noncanonical", "missing", "symlink"])
def test_unverified_content_never_receives_verified_identity(tmp_path, failure):
    registry, tools = fixture_registry(tmp_path)
    raw = rfc8785.dumps({**current_spec(), "sharedAttachments": []})
    if failure == "noncanonical":
        raw = json.dumps(json.loads(raw), indent=2).encode()
    ref = "sha256:" + hashlib.sha256(raw).hexdigest()
    blob = registry.blob_root / ref[7:]
    if failure == "wrong_digest":
        blob.write_bytes(b"{}")
    elif failure == "noncanonical":
        blob.write_bytes(raw)
    elif failure == "symlink":
        target = tmp_path / "target"
        target.write_bytes(raw)
        blob.symlink_to(target)
    result = asyncio.run(tools["campaign.inspect"].fn(campaignRef=ref))
    assert result.is_error
    assert "registryReadback" not in result.structured_content
    with pytest.raises(AgentAutomationRegistryError):
        registry.resolve(ref)


def test_current_inspection_remains_the_original_receipt(tmp_path):
    registry, tools = fixture_registry(tmp_path)
    registered = registry.register(current_spec())
    ref = registered["campaignRef"]
    result = asyncio.run(tools["campaign.inspect"].fn(campaignRef=ref))
    assert not result.is_error
    assert result.structured_content == registry.inspect(ref)
    assert "registryReadback" not in result.structured_content
    assert registry.list_registered()["registered"] == 1
