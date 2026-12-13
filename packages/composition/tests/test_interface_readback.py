import json
import sys
from itertools import product

import pytest
from jsonschema import Draft202012Validator

from ordivon_composition import CircuitContractError, canonical_digest, evaluate_readback
from ordivon_composition.interface_contract_r2 import READBACK_SCHEMA, main


def sample(effects, facts):
    binding = dict(
        owner="producer", operation="get", subject="operation-1", source="cut", context="epoch"
    )
    row = dict(
        kind="ordivon.interface-readback",
        schemaVersion=1,
        binding=binding,
        effects=effects,
        facts=facts,
        values={"attempt": 1},
    )
    binding["sample"] = canonical_digest(row)
    return row, {"binding": dict(binding), "requires": ["identity", "observed"]}


def test_readback_decision_table():
    schema = json.loads(READBACK_SCHEMA.read_bytes())
    Draft202012Validator.check_schema(schema)
    statuses = [None, *schema["$defs"]["status"]["enum"]]
    for a, b, effects, bound in product(
        statuses,
        statuses,
        [["read"], ["read", "write"], ["reconcile"], ["read", "opaque"]],
        [True, False],
    ):
        obs, exp = sample(
            effects, {k: v for k, v in [("identity", a), ("observed", b), ("other", "stale")] if v}
        )
        if not bound:
            exp["binding"]["subject"] = "operation-2"
        result = evaluate_readback(obs, exp)
        assert result["requirementsMet"] is (
            bound and a == b == "supported" and effects == ["read"]
        )
        assert result["unmet"] == {
            k: v or "unknown" for k, v in (("identity", a), ("observed", b)) if v != "supported"
        }
        assert not any(
            result[k]
            for k in (
                "authorityGranted",
                "currentnessEstablished",
                "automaticRetryAdmissible",
                "domainAcceptanceEstablished",
            )
        )


def test_exact_binding_and_nonvacuity():
    obs, exp = sample(["read"], {"identity": "supported", "observed": "supported"})
    for key, original in exp["binding"].items():
        exp["binding"][key] = canonical_digest("another")
        result = evaluate_readback(obs, exp)
        assert result["bindingMismatches"] == [key] and not result["requirementsMet"]
        exp["binding"][key] = original
    for change in (
        {"effects": []},
        {"effects": ["read", "read"]},
        {"schemaVersion": True},
        {"schemaVersion": 1.0},
        {"values": {"attempt": 2}},
        {"facts": {"identity": "supported"}},
        {"authorityGranted": True},
    ):
        with pytest.raises(CircuitContractError):
            evaluate_readback({**obs, **change}, exp)
    for req in ([], ["identity", "identity"]):
        with pytest.raises(CircuitContractError):
            evaluate_readback(obs, {**exp, "requires": req})


def test_strict_cli(tmp_path, monkeypatch, capsys):
    obs, exp = sample(["read"], {"identity": "supported", "observed": "supported"})
    a, b = tmp_path / "o", tmp_path / "e"
    a.write_text(json.dumps(obs))
    b.write_text(json.dumps(exp))
    monkeypatch.setattr(sys, "argv", ["ordivon-interface-contract", "readback", str(a), str(b)])
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == evaluate_readback(obs, exp)
    b.write_text('{"requires":[],' + json.dumps(exp)[1:])
    assert main() == 2
    assert json.loads(capsys.readouterr().out)["error"] == "INVALID_READBACK"
