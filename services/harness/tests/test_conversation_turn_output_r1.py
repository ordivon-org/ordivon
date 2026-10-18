from __future__ import annotations

import hashlib
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_automation_browserless import BrowserlessAutomationService  # noqa: E402
from agent_automation_mcp import _conversation_turn_output  # noqa: E402
from sqlite_wake_turn_map import SQLiteWakeTurnMap  # noqa: E402

from ordivon_harness.user_browser_gateway import (  # noqa: E402
    UserBrowserGatewayConfig,
    UserBrowserGatewayController,
)


class _Port:
    def capability_standing(self, _capability):
        return SimpleNamespace(
            configured=True,
            available=True,
            contexts=("active_user",),
            projection_digest="sha256:" + "9" * 64,
        )


def _controller() -> UserBrowserGatewayController:
    return UserBrowserGatewayController(
        _Port(),
        UserBrowserGatewayConfig(
            workspace_id="ws-chat",
            powershell_path=r"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
            driver_path=r"C:\\ProgramData\\Ordivon\\windows_user_browser_chatgpt.ps1",
            proxy_url="http://127.0.0.1:19081",
            linux_stage_root="/mnt/c/ProgramData/Ordivon/chat-ingress",
            windows_stage_root=r"C:\\ProgramData\\Ordivon\\chat-ingress",
        ),
    )


def test_observation_request_has_no_dom_output_marker_protocol():
    controller = _controller()
    request = controller._observation_request(
        "observe",
        effect_id="effect-1",
        request_digest="sha256:" + "1" * 64,
        prompt_digest="sha256:" + "2" * 64,
        target_resource="https://chatgpt.com/c/abcdefghi",
    )
    assert "-OutputBeginMarker" not in request.args
    assert "-OutputEndMarker" not in request.args


def test_conversation_turn_output_reuses_wake_mapping_without_dom_markers(tmp_path: Path):
    wake = "wake:child:followup:1"
    prompt = "inspect one bounded thing"
    prompt_digest = "sha256:" + hashlib.sha256(prompt.encode()).hexdigest()
    turn_ledger = tmp_path / "turn-ledger.sqlite"
    mapping = SQLiteWakeTurnMap(
        turn_ledger,
        uuid7_factory=lambda: "019a9af0-7b00-7000-8000-000000000011",
        now_ms=lambda: 1,
    ).allocate(
        campaign_ref="sha256:" + "a" * 64,
        agent_id="A01",
        wake_intent_id=wake,
        prompt_digest=prompt_digest,
    )

    svc = BrowserlessAutomationService.__new__(BrowserlessAutomationService)
    svc.config = SimpleNamespace(
        materialization_carrier="windows-user-browser",
        turn_ledger=turn_ledger,
        ledger=tmp_path / "materialization.sqlite",
    )
    request = SimpleNamespace(
        request_id="effect-1",
        request_digest="sha256:" + "b" * 64,
    )
    controller = mock.Mock()
    controller.observe_output.return_value = {
        "standing": "CAPTURED",
        "assistantOutput": "answer",
        "providerEffectAttempted": False,
    }
    svc._materialization = mock.Mock(return_value=request)
    svc._turn_effect_row = mock.Mock(
        return_value={
            "promptDigest": prompt_digest,
            "targetCoordinate": "https://chatgpt.com/c/abcdefghi",
            "state": "COMPLETED",
        }
    )
    svc._user_browser_controller = mock.Mock(return_value=controller)
    svc.load_spec = mock.Mock(return_value=object())

    census = {
        "materializations": [
            {
                "agentId": "A01",
                "materializationStanding": "bound",
                "providerResource": "https://chatgpt.com/c/abcdefghi",
            }
        ]
    }
    svc.census = mock.Mock(return_value=census)
    with mock.patch(
        "agent_automation_mcp._user_browser_carrier_lease", return_value=nullcontext()
    ):
        value = _conversation_turn_output(
            svc,
            tmp_path / "spec.json",
            "sha256:" + "a" * 64,
            "A01",
            wake,
        )

    controller.observe_output.assert_called_once_with(
        effect_id="effect-1",
        request_digest="sha256:" + "b" * 64,
        prompt_digest=prompt_digest,
        target_resource="https://chatgpt.com/c/abcdefghi",
    )
    assert "outputBeginMarker" not in value
    assert "outputEndMarker" not in value
    assert value["turnRequestId"] == mapping["turnRequestId"]
    assert value["wakeIntentId"] == wake
    assert value["observation"]["standing"] == "CAPTURED"
