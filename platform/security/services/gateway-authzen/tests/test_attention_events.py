"""A single owner/topic is opt in via trusted OPA data, never via an MCP argument."""

import json
import time

import pytest
from test_runtime_release_operator import ISSUER, OPA, PRINCIPAL, data, decide
from test_runtime_release_operator import endpoint as endpoint

pytestmark = pytest.mark.skipif(OPA is None, reason="native OPA required")
TOPIC = "topic:gateway:attention"
HOST = "connectors.api.openai.com"
METHODS = ["events/list", "events/subscribe", "events/deliver", "events/unsubscribe"]


def grant():
    now = int(time.time())
    return dict(
        active=True,
        role="attention-subscriber",
        principalId=PRINCIPAL,
        issuer=ISSUER,
        topicId=TOPIC,
        callbackHost=HOST,
        allowedTools=METHODS,
        notBeforeEpochSeconds=now - 10,
        expiresAtEpochSeconds=now + 120,
    )


def request(method):
    return {
        "subject": {"type": "user", "id": PRINCIPAL, "properties": {"issuer": ISSUER}},
        "action": {"name": "gateway.attention-events", "properties": {"gatewayTool": method}},
        "resource": {
            "type": "ordivon.attention-events",
            "id": TOPIC,
            "properties": {
                "name": "ordivon.attention_required",
                "operation": method,
                "topicId": TOPIC,
                "callbackHost": HOST,
                "subscriptionId": None if method == "events/list" else "sub_" + "a" * 64,
            },
        },
    }


def provision(path, entry):
    document = data([])
    document["ordivon"]["security"]["gateway_attention_event_grant"] = entry
    path.write_text(json.dumps(document))


def test_events_are_explicit_and_rechecked(endpoint):
    client, path = endpoint
    for method in METHODS:
        assert not decide(client, request(method))
    provision(path, grant())
    for method in METHODS:
        assert decide(client, request(method))
    provision(path, grant() | {"active": False})
    for method in METHODS:
        assert not decide(client, request(method))


def test_wrong_grant_or_action_denied(endpoint):
    client, path = endpoint
    for changed in (
        dict(active=False),
        dict(principalId="principal:cf-access:" + "b" * 64),
        dict(issuer="https://other.invalid"),
        dict(role="operator"),
        dict(topicId="topic:other"),
        dict(callbackHost="example.invalid"),
        dict(allowedTools=["events/subscribe"]),
        dict(expiresAtEpochSeconds=0),
        dict(notBeforeEpochSeconds=time.time() + 100),
        dict(allowedTools=["*"]),
    ):
        provision(path, grant() | changed)
        assert not decide(client, request("events/deliver")), changed
    provision(path, grant())
    for changed in (
        dict(name="other"),
        dict(topicId="topic:other"),
        dict(operation="events/list"),
        dict(callbackHost="other.invalid"),
        dict(subscriptionId=None),
        dict(subscriptionId="sub_123"),
        dict(extra="unknown"),
    ):
        payload = request("events/deliver")
        payload["resource"]["properties"].update(changed)
        assert not decide(client, payload), changed
    payload = request("events/list")
    payload["resource"]["id"] = "topic:other"
    assert not decide(client, payload)
    payload = request("events/list")
    payload["resource"]["properties"]["subscriptionId"] = "sub_" + "a" * 64
    assert not decide(client, payload)
    payload = request("events/subscribe")
    payload["subject"]["id"] = "principal:cf-access:" + "b" * 64
    assert not decide(client, payload)
    payload = request("events/list")
    payload["subject"]["properties"]["issuer"] = "https://other.invalid"
    assert not decide(client, payload)
    provision(path, grant() | {"allowedTools": ["events/other"]})
    assert not decide(client, request("events/other"))
