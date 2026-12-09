"""Storage-neutral tool store test fixtures; shared by native consumers."""

from __future__ import annotations

from dataclasses import replace


from ordivon_harness.core_contracts import HarnessPrivacyPolicy

from tests.fixtures.provider_store import contract


def private_contract():
    return replace(
        contract(),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=False,
        ),
    )


def private_tool_contract():
    return replace(
        contract(),
        privacy=HarnessPrivacyPolicy(
            content_policy="bounded-private-content",
            allow_model_content=True,
            allow_tool_content=True,
        ),
    )
