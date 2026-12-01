from __future__ import annotations

import hashlib
import unittest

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

    def test_release_worker_dependencies_match_owner_freeze(self) -> None:
        # Exact versions are owned by the freeze, not by test source text.
        expected = temporal_agent_automation_deploy.expected_runtime_versions()
        actual = agent_automation_release.WORKER_RUNTIME_VERSIONS
        self.assertEqual(set(actual), {"temporalio", "rfc8785", "mcp", "httpx"})
        self.assertEqual(actual, {name: expected[name] for name in actual})


if __name__ == "__main__":
    unittest.main()
