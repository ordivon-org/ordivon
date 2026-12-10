"""Native OPA decisions with test-only Finance policy data. No probe, UID or credential is issued."""

import copy
import json
import shutil
import time

from ordivon_security_gateway_authzen.policy_evaluation import EvaluationUnavailable
from pathlib import Path

import pytest

from ordivon_security_gateway_authzen.policy_evaluation import evaluate_policy

POLICY = Path(__file__).resolve().parents[1] / "policies" / "gateway_artifact.rego"
ACTION = "finance.binance.read_account_configuration"


def test_account_read_requires_current_operator_and_exact_subject_and_resource(
    tmp_path, monkeypatch
):
    opa = shutil.which("opa")
    if not opa:
        pytest.skip("requires native OPA")
    now = int(time.time())
    issuer = "https://example-issuer.test"
    subject = {
        "type": "user",
        "id": "principal:cf-access:" + "a" * 64,
        "properties": {"issuer": issuer},
    }
    props = {
        "nodeId": "linux-pg",
        "purpose": "futures_account_configuration",
        "requestId": "c" * 32,
        "carrierGeneration": "e" * 32,
        "workerRelease": "sha256:" + "b" * 64,
    }
    resource = {
        "type": "ordivon.finance.binance-observer-read",
        "id": "finance:binance:usdm:read:v1:" + props["requestId"],
        "properties": props,
    }
    request = {
        "subject": subject,
        "action": {"name": ACTION, "properties": {"gatewayTool": ACTION}},
        "resource": resource,
    }
    grant = {
        "active": True,
        "role": "operator",
        "principalId": subject["id"],
        "issuer": issuer,
        "action": ACTION,
        "validFrom": now - 5,
        "validUntil": now + 75,
        **props,
    }
    path = tmp_path / "test-owned-policy.json"

    def decide(grants, req=request):
        path.write_text(
            json.dumps(
                {
                    "ordivon": {
                        "security": {
                            "gateway_artifact_config": {"cf_issuer": issuer},
                            "gateway_finance_binance_observer_grants": grants,
                        }
                    }
                }
            )
        )
        return evaluate_policy(
            json.dumps(req).encode(), opa, str(POLICY), str(path), b"test-key-unrelated-to-provider"
        ).decision

    assert not decide([])
    assert decide([grant])
    # OPA checks permission; repeated ALLOW is not exactly-once dispatch.
    assert decide([grant])
    local = copy.deepcopy(request)
    local["subject"]["id"] = "principal:local-service:harness"
    local["subject"]["properties"]["issuer"] = "ordivon-local-service"
    assert not decide(
        [{**grant, "principalId": local["subject"]["id"], "issuer": "ordivon-local-service"}], local
    )
    for mutation in (
        {"active": False},
        {"validUntil": now - 1},
        {"validFrom": now + 7},
        {"validUntil": now + 300},
        {"role": "agent"},
        {"principalId": "principal:cf-access:" + "d" * 64},
        {"issuer": "https://other.test"},
        {"nodeId": "windows"},
        {"purpose": "other"},
        {"action": "runtime.release.apply"},
        {"requestId": "d" * 32},
        {"carrierGeneration": "f" * 32},
        {"workerRelease": "sha256:" + "a" * 64},
    ):
        assert not decide([{**grant, **mutation}]), tuple(mutation)
    for section, field, value in (
        ("properties", "url", "not-admitted"),
        ("properties", "requestId", "x" * 32),
        ("resource", "id", "wrong"),
        ("action", "name", "runtime.release.apply"),
        ("subject", "id", "principal:local-service:harness"),
    ):
        req = copy.deepcopy(request)
        dest = req["resource"]["properties"] if section == "properties" else req[section]
        dest[field] = value
        assert not decide([grant], req), (section, field)

    # If two records claim the same original request, arbitrary ordering must not re-enable it.
    assert not decide([grant, {**grant, "active": False}])
    assert not decide([{**grant, "carrierGeneration": "f" * 32}, grant])
    extra = tmp_path / "finance-observer-request"
    monkeypatch.setenv("ORDIVON_SECURITY_AUTHZEN_FINANCE_GRANT_FILE", str(extra))
    assert not decide([])
    extra.write_text(json.dumps(grant))
    assert decide([])
    for legacy in (grant, {**grant, "active": False}, {**grant, "carrierGeneration": "f" * 32}):
        assert not decide([legacy])
    assert decide([{**grant, "requestId": "d" * 32}])
    extra.write_text('{"active":true,"active":false}')
    with pytest.raises(EvaluationUnavailable):
        decide([])
    unrelated = copy.deepcopy(request)
    unrelated["action"]["name"] = "not-a-finance-action"
    assert not decide([], unrelated)  # no 503 outside the Finance boundary
