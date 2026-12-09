"""Shared synthetic DeepSeek response and transport fixtures."""

from __future__ import annotations

import hashlib
import json
from anc_canonical import canonical_bytes


class SequenceTransport:
    def __init__(self, responses: list[bytes]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, object]] = []

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: float,
        max_response_bytes: int,
    ) -> bytes:
        self.requests.append(json.loads(body))
        if not self.responses:
            raise AssertionError("unexpected Provider call")
        return self.responses.pop(0)


def response(*calls: tuple[str, str, dict[str, object]]) -> bytes:
    return canonical_bytes(
        {
            "id": "provider-call:" + hashlib.sha256(repr(calls).encode()).hexdigest()[:12],
            "model": "deepseek-v4-flash",
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(arguments, separators=(",", ":")),
                                },
                            }
                            for call_id, name, arguments in calls
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        }
    )
