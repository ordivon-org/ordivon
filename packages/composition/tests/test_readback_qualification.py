import json
import sys
from itertools import product

import pytest
from jsonschema import Draft202012Validator

from ordivon_composition import CircuitContractError, canonical_digest, qualify_readbacks
from ordivon_composition.interface_contract_r2 import main, readback_standing


def sample(name, status="supported", effects=("read",)):
    binding = dict(
        owner="runtime", operation="job.get", subject=name, source="cut", context="epoch"
    )
    row = dict(
        kind="ordivon.interface-readback",
        schemaVersion=1,
        binding=binding,
        effects=list(effects),
        facts={"fact": status} if status else {"other": "supported"},
        values={},
    )
    binding["sample"] = canonical_digest(row)
    return row


def demand(data, **requires):
    return dict(
        kind="ordivon.readback-demand",
        schemaVersion=1,
        roles={role: dict(binding=obs["binding"], facts=requires) for role, obs in data.items()},
    )


def test_qualification_decision_table():
    for fact, expected, mode in product(
        [None, "unknown", "stale", "unsupported", "supported", "refuted", "conflict"],
        ["supported", "refuted"],
        ["ok", "wrong", "write", "both", "missing"],
    ):
        data = {
            "a": sample("a", fact, ("read", "write") if mode in ("both", "write") else ("read",))
        }
        request = demand(data, fact=expected)
        if mode in ("wrong", "both"):
            data["a"] = sample("b", fact, data["a"]["effects"])
        if mode == "missing":
            data = {}
        out = qualify_readbacks(request, data)
        row = out["roles"]["a"]
        assert out["requirementsMet"] is (mode == "ok" and fact == expected)
        assert row["requirementsMet"] == out["requirementsMet"]
        assert bool(row["bindingMismatches"]) == (mode in ("wrong", "both"))
        assert bool(row["effectsOutsideBudget"]) == (mode in ("write", "both"))
        check = row["facts"]["fact"]
        if mode == "ok":
            standing = fact or "unknown"
            if fact in ("supported", "refuted"):
                standing = "supported" if fact == expected else "refuted"
            assert check["observed"] == fact and check["standing"] == standing
        else:
            assert check["observed"] is None and check["standing"] == "unbound"
        assert (check["nextCheck"] is None) == out["requirementsMet"]
        assert not any(
            out[k]
            for k in (
                "authorityGranted",
                "currentnessEstablished",
                "domainAcceptanceEstablished",
                "automaticRetryAdmissible",
            )
        )
    for args in [("bad", "refuted"), (None, "unknown"), ("supported", None)]:
        with pytest.raises(CircuitContractError):
            readback_standing(*args)


def test_product_is_pinned_per_role_and_does_not_count_aliases():
    data = dict(a=sample("a"), b=sample("b", "refuted"))
    data["echo"] = data["a"]
    req = demand(data, fact="supported")
    req["roles"]["b"]["facts"] = {"fact": "refuted"}
    out = qualify_readbacks(req, data)
    assert out["requirementsMet"]
    assert out["samples"] == sorted({v["binding"]["sample"] for v in data.values()})
    assert out["demandDigest"] == canonical_digest(req)
    assert out["observationsDigest"] == canonical_digest(data)
    assert qualify_readbacks(req, dict(reversed(data.items()))) == out
    for role in data:
        missing = qualify_readbacks(req, {k: v for k, v in data.items() if k != role})
        assert not missing["requirementsMet"]
        assert missing["roles"][role]["facts"]["fact"]["nextCheck"] == "supply_sample"
    swapped = qualify_readbacks(req, dict(data, b=data["a"]))
    assert not swapped["requirementsMet"]
    assert swapped["roles"]["b"]["bindingMismatches"] == ["sample", "subject"]


def test_reject_bad_ids_vacuity_drift_and_unbound_input():
    data = {"a": sample("a")}
    req = demand(data, fact="supported")
    for change in (
        dict(schemaVersion=1.0),
        dict(authorityGranted=True),
        dict(roles={}),
        dict(roles={"a": dict(req["roles"]["a"], facts={})}),
        dict(roles={"a": dict(req["roles"]["a"], facts={"fact": "unknown"})}),
        dict(roles={" ": req["roles"]["a"]}),
    ):
        with pytest.raises(CircuitContractError):
            qualify_readbacks(dict(req, **change), data)
    for invalid in (
        dict(data, z=data["a"]),
        {"a": None},
        {"a": dict(data["a"], values={"tampered": True})},
    ):
        with pytest.raises(CircuitContractError):
            qualify_readbacks(req, invalid)


def test_cli_schema_and_failure_wire(tmp_path, monkeypatch, capsys):
    data = {"a": sample("a")}
    req = demand(data, fact="supported")
    a, b = tmp_path / "demand", tmp_path / "samples"
    a.write_text(json.dumps(req))
    b.write_text(json.dumps(data))

    def run(*args, exit_code=0):
        monkeypatch.setattr(sys, "argv", ["ordivon-interface-contract", *map(str, args)])
        assert main() == exit_code
        return json.loads(capsys.readouterr().out)

    schema = run("qualify-readbacks-schema")
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate({"demand": req, "observations": data})
    out = run("qualify-readbacks", a, b)
    assert out == qualify_readbacks(req, data)
    validator = Draft202012Validator({**schema, "$ref": "#/$defs/qualificationResult"})
    validator.validate(out)
    assert not validator.is_valid(dict(out, authorityGranted=True))
    b.write_text('{"a":null,' + json.dumps(data)[1:])
    error = run("qualify-readbacks", a, b, exit_code=2)
    assert error["error"] == "INVALID_READBACK_DEMAND" and not error["requirementsMet"]
    validator = Draft202012Validator({**schema, "$ref": "#/$defs/qualificationError"})
    validator.validate(error)
    assert error["path"] == ["observations"]
    for invalid, reason in (
        ({"a": dict(data["a"], values={"other": 1})}, "invalid_sample"),
        ({"b": data["a"]}, "undeclared_role"),
        ({"a": None}, "schema_violation"),
    ):
        b.write_text(json.dumps(invalid))
        error = run("qualify-readbacks", a, b, exit_code=2)
        validator.validate(error)
        assert error["reason"] == reason and error["path"] == ["observations", next(iter(invalid))]
