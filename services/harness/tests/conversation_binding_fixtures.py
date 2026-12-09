"""Shared deterministic conversation-binding fixtures, independent of test modules."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SESSION_ID = "019a9af0-7b00-7000-8000-000000000001"


def config(root: Path) -> dict:
    token = root / "browserless.token"
    token.write_text("secret-token-value-long-enough-for-test")
    return {
        "schemaVersion": 1,
        "stateRoot": str(root / "state"),
        "playwrightPython": "/venv/bin/python",
        "browserlessSubmitScript": str(ROOT / "scripts/playwright_browserless_chatgpt_submit.py"),
        "browserlessReconcileScript": str(
            ROOT / "scripts/playwright_browserless_binding_reconcile.py"
        ),
        "browserlessTurnScript": str(ROOT / "scripts/playwright_browserless_turn_once.py"),
        "browserlessPreflightScript": str(
            ROOT / "scripts/playwright_browserless_provider_preflight.py"
        ),
        "temporalPython": "/temporal/bin/python",
        "temporalLaunchScript": str(ROOT / "scripts/temporal_agent_automation_launch.py"),
        "browserSubstrate": {
            "kind": "browserless",
            "endpoints": [
                {
                    "id": "carrier-a",
                    "websocketEndpoint": "ws://127.0.0.1:3011/chromium",
                    "httpEndpoint": "http://127.0.0.1:3011",
                    "tokenFile": str(token),
                }
            ],
        },
    }


def spec_path(root: Path) -> Path:
    path = root / "spec.json"
    path.write_text(
        json.dumps(
            {
                "campaignId": "campaign:adopt",
                "sharedPrompt": "Do one task.",
                "roster": [{"agentId": "A01", "roleCard": "Verifier."}],
            }
        )
    )
    return path


def proof() -> dict[str, str]:
    return {"sessionId": SESSION_ID, "markerDigest": "sha256:" + "3" * 64}


def session() -> dict:
    return {
        "sessionId": SESSION_ID,
        "standing": "READY",
        "sessionActive": True,
        "cdpEndpoint": "http://127.0.0.1:19241",
        "browserExecutableDigest": "sha256:" + "8" * 64,
    }


def exact_match() -> dict:
    return {
        "schemaVersion": 1,
        "kind": "ordivon.chatgpt-conversation-discovery",
        "standing": "EXACT_MATCH",
        "matchCount": 1,
        "providerResource": "https://chatgpt.com/c/existing-1",
        "evidenceDigest": "sha256:" + "4" * 64,
        "providerEffectAttempted": False,
        "sendAttempted": False,
        "sideEffectsAttempted": False,
    }
