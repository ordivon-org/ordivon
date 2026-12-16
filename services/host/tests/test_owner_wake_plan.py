from __future__ import annotations

import json
import string

import pytest
from ordivon_host_v2 import owner_wake_plan as op
from ordivon_host_v2.reserved_wake_scope import WAKE_SPACE, WAKE_SUBJECT, WAKE_TOPIC


def request(*rest):
    return [
        "--space",
        WAKE_SPACE,
        "--subject",
        WAKE_SUBJECT,
        "--topic",
        WAKE_TOPIC,
        "--store-system-id",
        "7719712500604745725",
        "--database-oid",
        "2",
        "--postmaster-start-micros",
        "1797000000000000",
        *rest,
    ]


def test_operator_default_plan_has_no_effect_or_authority(capsys):
    assert op.main(request("--expect-absent")) == 0
    assert json.loads(capsys.readouterr().out) == {
        "status": "READ_ONLY_PLAN",
        "reason": "NATIVE_OWNER_READ_SESSION_REQUIRED",
        "applyAllowed": False,
        "productionMutated": False,
    }


def test_apply_refuses_before_any_database_observation(monkeypatch, capsys):
    def forbidden(*_args, **_kwargs):
        pytest.fail("unqualified work reached a database call")

    monkeypatch.setattr(op, "inspect_native_plan", forbidden)
    for candidate in (["--apply"], request("--expect-generation", "9", "--apply")):
        assert op.main(candidate) == 3
        out = json.loads(capsys.readouterr().out)
        assert out["reason"] == "HOST_OWNER_GRANT_VERIFIER_UNAVAILABLE"
        assert out["applyAllowed"] is False and out["productionMutated"] is False


@pytest.mark.parametrize("value", [True, 0, -1, "3"])
def test_untrusted_generation_is_rejected(value):
    with pytest.raises(op.PlanRefused, match="INVALID_EXPECTED_GENERATION"):
        op.OwnerWakePlan(
            (WAKE_SPACE, WAKE_SUBJECT, WAKE_TOPIC),
            op.StoreAnchor("7719712500604745725", 2, 1797000000000000),
            value,
        )


def test_no_wildcard_or_caller_issuer(capsys):
    cli = request("--expect-absent")
    cli[cli.index("--topic") + 1] = "topic:" + string.ascii_letters
    assert op.main(cli) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "SCOPE_NOT_APPROVED"
    with pytest.raises(SystemExit):
        op.main(request("--expect-absent", "--verified-issuer", "synthetic-untrusted"))
