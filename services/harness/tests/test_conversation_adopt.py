from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_automation_browserless import (  # noqa: E402
    BrowserlessAutomationConfig,
    BrowserlessAutomationConflict,
    BrowserlessAutomationHold,
    BrowserlessAutomationService,
)

from tests.conversation_binding_fixtures import (  # noqa: E402
    SESSION_ID,
    config,
    exact_match,
    proof,
    session,
    spec_path,
)


def test_exact_match_resolves_durable_session_and_adopts_without_send(tmp_path: Path) -> None:
    service = BrowserlessAutomationService(BrowserlessAutomationConfig.from_dict(config(tmp_path)))
    with (
        mock.patch(
            "agent_automation_browserless.resolve_session", return_value=session()
        ) as resolve,
        mock.patch(
            "agent_automation_browserless.discover_exact_marker", return_value=exact_match()
        ) as discover,
        mock.patch.object(service, "launch_campaign") as materialize,
        mock.patch.object(service, "launch_continue") as cont,
    ):
        value = service.adopt_conversation(
            spec_path(tmp_path),
            "sha256:" + "a" * 64,
            "A01",
            adoption_request_id="adoption:1",
            marker_proof=proof(),
        )
    resolve.assert_called_once_with(SESSION_ID)
    discover.assert_called_once_with(
        {"sessionId": SESSION_ID, "cdpEndpoint": "http://127.0.0.1:19241"}, proof()["markerDigest"]
    )
    materialize.assert_not_called()
    cont.assert_not_called()
    assert value["standing"] == "ADOPTED"
    assert value["providerResource"] == "https://chatgpt.com/c/existing-1"
    assert value["sessionId"] == SESSION_ID
    assert value["providerEffectAttempted"] is False
    assert value["sendAttempted"] is False
    assert "cdpEndpoint" not in json.dumps(value)


def test_zero_match_holds_without_binding(tmp_path: Path) -> None:
    service = BrowserlessAutomationService(BrowserlessAutomationConfig.from_dict(config(tmp_path)))
    row = {**exact_match(), "standing": "NO_MATCH", "matchCount": 0}
    row.pop("providerResource")
    with (
        mock.patch("agent_automation_browserless.resolve_session", return_value=session()),
        mock.patch("agent_automation_browserless.discover_exact_marker", return_value=row),
    ):
        with pytest.raises(BrowserlessAutomationHold, match="no exact provider conversation"):
            service.adopt_conversation(
                spec_path(tmp_path),
                "sha256:" + "a" * 64,
                "A01",
                adoption_request_id="adoption:1",
                marker_proof=proof(),
            )


def test_stale_session_holds_before_discovery(tmp_path: Path) -> None:
    service = BrowserlessAutomationService(BrowserlessAutomationConfig.from_dict(config(tmp_path)))
    with (
        mock.patch(
            "agent_automation_browserless.resolve_session",
            side_effect=RuntimeError("human session is not READY"),
        ),
        mock.patch("agent_automation_browserless.discover_exact_marker") as discover,
    ):
        with pytest.raises(BrowserlessAutomationHold, match="durable human session"):
            service.adopt_conversation(
                spec_path(tmp_path),
                "sha256:" + "a" * 64,
                "A01",
                adoption_request_id="adoption:1",
                marker_proof=proof(),
            )
    discover.assert_not_called()


def test_multiple_matches_conflict_without_binding(tmp_path: Path) -> None:
    service = BrowserlessAutomationService(BrowserlessAutomationConfig.from_dict(config(tmp_path)))
    row = {**exact_match(), "standing": "AMBIGUOUS_MATCH", "matchCount": 2}
    row.pop("providerResource")
    with (
        mock.patch("agent_automation_browserless.resolve_session", return_value=session()),
        mock.patch("agent_automation_browserless.discover_exact_marker", return_value=row),
    ):
        with pytest.raises(
            BrowserlessAutomationConflict, match="multiple exact provider conversations"
        ):
            service.adopt_conversation(
                spec_path(tmp_path),
                "sha256:" + "a" * 64,
                "A01",
                adoption_request_id="adoption:1",
                marker_proof=proof(),
            )


def test_unknown_agent_fails_before_session_resolution(tmp_path: Path) -> None:
    service = BrowserlessAutomationService(BrowserlessAutomationConfig.from_dict(config(tmp_path)))
    with mock.patch("agent_automation_browserless.resolve_session") as resolve:
        with pytest.raises(BrowserlessAutomationConflict, match="agentId"):
            service.adopt_conversation(
                spec_path(tmp_path),
                "sha256:" + "a" * 64,
                "A99",
                adoption_request_id="adoption:1",
                marker_proof=proof(),
            )
    resolve.assert_not_called()


def test_marker_proof_contract_contains_no_caller_supplied_cdp_endpoint() -> None:
    text = (ROOT / "scripts/agent_automation_mcp.py").read_text()
    model = text[
        text.index("class ConversationMarkerProofInput") : text.index(
            "@dataclass", text.index("class ConversationMarkerProofInput")
        )
    ]
    assert "sessionId" in model and "markerDigest" in model
    assert "cdpEndpoint" not in model
