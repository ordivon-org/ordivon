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
from agent_automation_mcp import (  # noqa: E402
    _conversation_turn_output,
    _conversation_turn_output_markers,
)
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


def test_observation_request_binds_turn_unique_markers():
    controller = _controller()
    common = dict(
        effect_id="effect-1",
        request_digest="sha256:" + "1" * 64,
        prompt_digest="sha256:" + "2" * 64,
        target_resource="https://chatgpt.com/c/abcdefghi",
    )
    base = controller._observation_request("observe", **common)
    exact = controller._observation_request(
        "observe",
        **common,
        output_begin_marker="ORDIVON_AGENT_OUTPUT_BEGIN_abcd",
        output_end_marker="ORDIVON_AGENT_OUTPUT_END_abcd",
    )
    assert base.request_id != exact.request_id
    assert "-OutputBeginMarker" in exact.args
    assert exact.args[exact.args.index("-OutputBeginMarker") + 1].endswith("_abcd")
    assert "-OutputEndMarker" in exact.args


def test_turn_output_markers_are_stable_and_distinct():
    first = _conversation_turn_output_markers("wake:child:a")
    assert first == _conversation_turn_output_markers("wake:child:a")
    assert first != _conversation_turn_output_markers("wake:child:b")
    assert first[0].startswith("ORDIVON_AGENT_OUTPUT_BEGIN_")
    assert first[1].startswith("ORDIVON_AGENT_OUTPUT_END_")


def test_conversation_turn_output_reuses_wake_mapping_and_unique_markers(tmp_path: Path):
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

    begin, end = _conversation_turn_output_markers(wake)
    controller.observe_output.assert_called_once_with(
        effect_id="effect-1",
        request_digest="sha256:" + "b" * 64,
        prompt_digest=prompt_digest,
        target_resource="https://chatgpt.com/c/abcdefghi",
        output_begin_marker=begin,
        output_end_marker=end,
    )
    assert value["turnRequestId"] == mapping["turnRequestId"]
    assert value["wakeIntentId"] == wake
    assert value["observation"]["standing"] == "CAPTURED"
