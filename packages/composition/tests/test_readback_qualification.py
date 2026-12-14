import json
import sys
from itertools import product

import pytest
from jsonschema import Draft202012Validator

from ordivon_composition import (
    CircuitContractError,
    canonical_digest,
    explain_readback,
    qualify_readbacks,
)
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
        selected = explain_readback(request, data, "a", "fact")
        assert selected["check"] == check
        assert bool(selected["support"]) == out["requirementsMet"]
        assert bool(selected["whatIf"]) == (mode == "ok")
        assert (
            selected["requirementsMet"] == selected["roleRequirementsMet"] == out["requirementsMet"]
        )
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


def test_selected_goal_has_a_local_witness_and_withdraws_all_aliases():

    data = dict(a=sample("a", "refuted"), b=sample("b"), c=sample("c"))
    data["echo"] = data["a"]
    req = demand(data, fact="supported")
    req["roles"]["a"]["facts"] = {"fact": "refuted", "absent": "supported"}
    req["roles"]["echo"]["facts"] = {"fact": "refuted"}
    out = explain_readback(req, data, "a", "fact")
    key = data["a"]["binding"]["sample"]
    assert out["check"] == dict(
        expected="refuted", observed="refuted", standing="supported", nextCheck=None
    )
    assert out["support"] == key
    assert not out["roleRequirementsMet"] and not out["requirementsMet"]
    assert out["whatIf"] == dict(
        withdraw=key,
        affectedRoles=["a", "echo"],
        retainedSatisfiedRoles=["b", "c"],
        standing="unbound",
        nextCheck="supply_sample",
    )
    reduced = {k: v for k, v in data.items() if v["binding"]["sample"] != key}
    replay = qualify_readbacks(req, reduced)
    assert out["whatIf"]["retainedSatisfiedRoles"] == [
        name for name, role in replay["roles"].items() if role["requirementsMet"]
    ]
    assert out["whatIf"]["standing"] == replay["roles"]["a"]["facts"]["fact"]["standing"]
    assert out["demandDigest"] == canonical_digest(req)
    assert out["observationsDigest"] == canonical_digest(data)
    assert not any(
        out[k]
        for k in (
            "authorityGranted",
            "automaticRetryAdmissible",
            "currentnessEstablished",
            "domainAcceptanceEstablished",
            "proofReuseAdmissible",
        )
    )
    assert explain_readback(req, data, "b", "fact")["roleRequirementsMet"]
    for role, goal in [("z", "fact"), ("a", "extra")]:
        with pytest.raises(CircuitContractError):
            explain_readback(req, data, role, goal)


def test_selected_readback_is_equivalent_to_a_direct_signed_claim():
    from ordivon_composition.claim_explanation import explain_claim

    for status, expected in product(
        [None, "unknown", "unsupported", "stale", "refuted", "supported", "conflict"],
        ["supported", "refuted"],
    ):
        data = {"a": sample("a", status), "b": sample("b", expected)}
        req = demand(data, fact=expected)
        out = explain_readback(req, data, "a", "fact")
        key = data["a"]["binding"]["sample"]
        claim = explain_claim(
            dict(
                goal="fact",
                samples=[
                    dict(
                        observation=data["a"],
                        cost=1,
                        expectation=dict(binding=req["roles"]["a"]["binding"], requires=["fact"]),
                    )
                ],
                polarities={"fact": expected},
                rules=[],
                withdraw=[key],
            )
        )
        assert out["support"] == (claim["why"]["samples"][0] if claim["why"] else None)
        assert out["check"]["standing"] == (
            status if status in ("unsupported", "stale") else claim["standing"]
        )
        assert out["whatIf"]["withdraw"] == key
        assert out["whatIf"]["standing"] == "unbound"
        assert claim["whatIf"]["why"] is None
        assert out["requirementsMet"] is (expected == status)


def test_agent_readback_selection_wire_and_refusal(tmp_path, monkeypatch, capsys):
    a, b = tmp_path / "demand", tmp_path / "observations"
    data = dict(a=sample("a"), b=sample("b"))
    req = demand(data, fact="supported")
    a.write_text(json.dumps(req))

    def run(*args, exit_code=0):
        monkeypatch.setattr(sys, "argv", ["ordivon-interface-contract", *map(str, args)])
        assert main() == exit_code
        return json.loads(capsys.readouterr().out)

    schema = run("explain-readback-schema")
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(
        dict(demand=req, observations=data, role="a", goal="fact")
    )
    result = Draft202012Validator({**schema, "$ref": "#/$defs/explanationResult"})
    for obs, gap in [
        (data["a"], None),
        (None, "supply_sample"),
        (data["b"], "match_binding"),
        (sample("a", effects=("read", "reconcile")), "require_read_only"),
    ]:
        if gap == "require_read_only":
            req["roles"]["a"]["binding"] = obs["binding"]
            a.write_text(json.dumps(req))
        b.write_text(json.dumps({"b": data["b"], **({"a": obs} if obs else {})}))
        out = run("explain-readback", a, b, "a", "fact")
        result.validate(out)
        assert not result.is_valid(dict(out, authorityGranted=True))
        assert out["check"]["nextCheck"] == gap
        assert (out["support"] is None) == (gap is not None)
        assert not result.is_valid(
            dict(out, support=data["a"]["binding"]["sample"] if gap else None)
        )
        assert not result.is_valid(dict(out, whatIf={} if gap else None))
        assert (out["whatIf"] is None) == (gap is not None)
        if gap:
            assert out["check"]["observed"] is None
    for role, goal, path in [
        ("a", "other", "goal"),
        ("b", "other", "goal"),
        ("no", "fact", "role"),
    ]:
        err = run("explain-readback", a, b, role, goal, exit_code=2)
        Draft202012Validator({**schema, "$ref": "#/$defs/qualificationError"}).validate(err)
        assert err["path"] == [path]


def test_complete_request_wire_never_interprets_names_as_arguments(tmp_path, monkeypatch, capsys):
    role, goal = "--help", "a\0b"
    obs = sample("a")
    obs["facts"] = {goal: "refuted"}
    del obs["binding"]["sample"]
    obs["binding"]["sample"] = canonical_digest(obs)
    data = {role: obs}
    req = demand(data, **{goal: "refuted"})
    full = dict(demand=req, observations=data, role=role, goal=goal)
    path = tmp_path / "input"

    def run(payload, code=0):
        path.write_text(json.dumps(payload))
        monkeypatch.setattr(
            sys, "argv", ["ordivon-interface-contract", "explain-readback", str(path)]
        )
        assert main() == code
        return json.loads(capsys.readouterr().out)

    assert run(full) == explain_readback(req, data, role, goal)
    for bad in (
        dict(full, authorityGranted=True),
        dict(full, role=None),
        dict(demand=req, observations=data),
    ):
        assert run(bad, 2)["reason"] == "schema_violation"
    assert run([], 2)["reason"] == "invalid_input"


def test_stdin_is_one_json_operand(tmp_path, monkeypatch, capsys):
    import io
    from types import SimpleNamespace

    monkeypatch.chdir(tmp_path)
    (tmp_path / "-").write_text("{}")
    data = {"agent": sample("one")}
    wanted = demand(data, fact="supported")
    (tmp_path / "wanted").write_text(json.dumps(wanted))
    monkeypatch.setattr(sys, "argv", ["interface", "qualify-readbacks", "wanted", "-"])
    stream = io.BytesIO(json.dumps(data).encode())
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stream))
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == qualify_readbacks(wanted, data)
