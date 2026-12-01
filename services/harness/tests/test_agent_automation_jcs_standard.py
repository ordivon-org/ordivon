from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import agent_automation_release, temporal_agent_automation_deploy
from scripts.campaign_materialization import canonical_digest
from scripts.conversation_relay_carrier import CarrierMaterializationRequest


def digest_bytes(value: bytes) -> str:
    return "sha256:" + hashlib.sha256(value).hexdigest()


class AgentAutomationJcsStandardTests(unittest.TestCase):
    def test_effect_identity_preserves_jcs_numeric_and_utf16_ordering(self) -> None:
        # Known canonical bytes: JCS orders keys by UTF-16, uses shortest
        # number representations, and emits UTF-8 without ASCII escapes.
        value = {"\ue000": 1.0, "\U00010000": -0.0, "name": "测试"}
        expected = '{"name":"测试","\U00010000":0,"\ue000":1}'.encode("utf-8")
        self.assertEqual(canonical_digest(value), digest_bytes(expected))
        self.assertEqual(canonical_digest(dict(reversed(list(value.items())))), digest_bytes(expected))

    def test_carrier_request_digest_preserves_public_wire_identity(self) -> None:
        preparation = "sha256:" + "a" * 64
        request = CarrierMaterializationRequest("request:one", preparation, "测试🙂")
        prompt_digest = digest_bytes('"测试🙂"'.encode("utf-8"))
        expected = (
            '{"bootstrapPromptDigest":"' + prompt_digest
            + '","kind":"ordivon.conversation-carrier-materialization-request"'
            + ',"preparationDigest":"' + preparation
            + '","requestId":"request:one","schemaVersion":2}'
        ).encode("utf-8")
        self.assertEqual(request.request_digest, digest_bytes(expected))

    def test_release_worker_dependencies_follow_candidate_freeze(self) -> None:
        observed = temporal_agent_automation_deploy.expected_runtime_versions()
        packages = ("temporalio", "rfc8785", "mcp", "httpx")
        prior = {name: observed[name] for name in packages}
        updated = {**prior, "temporalio": "99.0.0"}
        with tempfile.TemporaryDirectory() as directory:
            release = Path(directory)
            freeze = release / "config/agent-automation-temporal-requirements.txt"
            freeze.parent.mkdir()
            freeze.write_text("".join(
                f"{name}=={updated.get(name, observed[name])}\n"
                for name in temporal_agent_automation_deploy.RUNTIME_PACKAGES
            ), encoding="utf-8")
            def result(versions):
                return subprocess.CompletedProcess([], 0, stdout=json.dumps(versions), stderr="")
            with patch.object(agent_automation_release, "run", return_value=result(updated)):
                agent_automation_release.require_worker_runtime_importable(release)
            with patch.object(agent_automation_release, "run", return_value=result(prior)):
                with self.assertRaisesRegex(agent_automation_release.ReleaseError, "versions differ"):
                    agent_automation_release.require_worker_runtime_importable(release)
            freeze.write_text("temporalio>=99.0.0\n", encoding="utf-8")
            with patch.object(agent_automation_release, "run") as invoke:
                with self.assertRaises(agent_automation_release.ReleaseError):
                    agent_automation_release.require_worker_runtime_importable(release)
                invoke.assert_not_called()


if __name__ == "__main__":
    unittest.main()
