import copy
import json
import sys
from pathlib import Path
from unittest.mock import call, patch

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator
from test_readback_qualification import demand, sample

from ordivon_composition import canonical_digest, qualify_readbacks
from ordivon_composition import readback_qualification as rq
from ordivon_composition.interface_contract_r2 import main


def snapshot(data, **facts):
    return {"demand": demand(data, **facts), "observations": data}


def test_delta_reconstructs_fresh_evaluation_and_only_recomputes_changed_roles(monkeypatch):
    data = {f"r{i:03}": sample(str(i)) for i in range(64)}
    data["echo"] = data["r000"]
    before = snapshot(data, fact="supported")
    after = copy.deepcopy(before)
    del after["observations"]["r000"]
    del after["observations"]["echo"]
    del after["demand"]["roles"]["r001"]
    del after["observations"]["r001"]
    after["observations"]["added"] = sample("new")
    after["demand"]["roles"]["added"] = dict(
        binding=after["observations"]["added"]["binding"], facts={"fact": "supported"}
    )
    old = qualify_readbacks(**before)
    new = qualify_readbacks(**after)
    calls = []
    original = rq._qualify_role

    def counted(role, observation):
        calls.append(role)
        return original(role, observation)

    monkeypatch.setattr(rq, "_qualify_role", counted)
    with patch.object(Path, "read_bytes", autospec=True, side_effect=Path.read_bytes) as reads:
        result = rq.compare_readbacks(before, after)
    assert reads.call_args_list.count(call(rq.READBACK_SCHEMA)) == 1
    assert len(calls) == 65 + 3
    assert list(result["changes"]) == ["added", "echo", "r000", "r001"]
    assert len(result["retainedRoles"]) == 62
    assert result["changes"]["r001"]["kind"] == "removed"
    assert result["changes"]["added"]["kind"] == "added"
    assert result["changes"]["echo"]["kind"] == "changed"
    assert result["withdrawnSamples"] == sorted(set(old["samples"]) - set(new["samples"]))
    assert result["introducedSamples"] == sorted(set(new["samples"]) - set(old["samples"]))
    rebuilt = {role: old["roles"][role] for role in result["retainedRoles"]}
    for role, change in result["changes"].items():
        assert change["previous"] == old["roles"].get(role)
        assert change["current"] == new["roles"].get(role)
        if change["current"] is not None:
            rebuilt[role] = change["current"]
    assert rebuilt == new["roles"]
    for name, qualification in (("previous", old), ("current", new)):
        assert result[name] == {
            k: qualification[k]
            for k in ("demandDigest", "observationsDigest", "requirementsMet", "samples")
        }
    assert not any(
        result[k]
        for k in (
            "authorityGranted",
            "automaticRetryAdmissible",
            "domainAcceptanceEstablished",
            "currentnessEstablished",
            "proofReuseAdmissible",
        )
    )


def test_identity_is_canonical_not_python_numeric_equality():
    obs = sample("a")
    obs["values"]["number"] = 1
    del obs["binding"]["sample"]
    obs["binding"]["sample"] = canonical_digest(obs)
    before = snapshot({"a": obs}, fact="supported")
    after = copy.deepcopy(before)
    after["observations"]["a"]["values"]["number"] = 1.0
    assert after == before
    with pytest.raises(rq.QualificationError) as failure:
        rq.compare_readbacks(before, after)
    assert failure.value.reason == "invalid_sample"
    assert failure.value.path == ["current", "observations", "a"]


@given(
    st.lists(
        st.tuples(
            st.sampled_from(
                [None, "supported", "refuted", "unknown", "stale", "conflict", "unsupported"]
            ),
            st.sampled_from(["supported", "refuted"]),
            st.sampled_from(["same", "missing", "wrong", "effect", "change-demand", "remove"]),
        ),
        min_size=1,
        max_size=7,
    )
)
@settings(max_examples=64, deadline=None, derandomize=True)
def test_delta_matches_independent_replay(cases):
    data = {str(i): sample(str(i), status) for i, (status, _, _) in enumerate(cases)}
    # Keep at least one role in each valid snapshot.
    data["anchor"] = sample("anchor")
    before = snapshot(data, fact="supported")
    for i, (_, expected, _) in enumerate(cases):
        before["demand"]["roles"][str(i)]["facts"] = {"fact": expected}
    after = copy.deepcopy(before)
    for i, (status, expected, mode) in enumerate(cases):
        role = str(i)
        if mode == "missing":
            del after["observations"][role]
        elif mode == "wrong":
            after["observations"][role] = data["anchor"]
        elif mode == "effect":
            after["observations"][role] = sample(role, status, ("read", "reconcile"))
        elif mode == "change-demand":
            after["demand"]["roles"][role]["facts"]["fact"] = (
                "refuted" if expected == "supported" else "supported"
            )
        elif mode == "remove":
            del after["demand"]["roles"][role]
            del after["observations"][role]
    old, new = qualify_readbacks(**before), qualify_readbacks(**after)
    delta = rq.compare_readbacks(before, after)
    reconstructed = {r: old["roles"][r] for r in delta["retainedRoles"]}
    assert set(delta["retainedRoles"]) | set(delta["changes"]) == set(old["roles"]) | set(
        new["roles"]
    )
    for r, change in delta["changes"].items():
        assert change["previous"] == old["roles"].get(r)
        assert change["current"] == new["roles"].get(r)
        if change["current"] is not None:
            reconstructed[r] = change["current"]
    assert reconstructed == new["roles"]


def test_native_cli_and_schema(tmp_path, monkeypatch, capsys):
    old = snapshot({"a": sample("a")}, fact="supported")
    new = copy.deepcopy(old)
    new["observations"] = {}
    request = {"previous": old, "current": new}
    path = tmp_path / "request.json"

    def run(command, payload=None, code=0):
        args = ["ordivon-interface-contract", command]
        if payload is not None:
            path.write_text(json.dumps(payload))
            args.append(str(path))
        monkeypatch.setattr(sys, "argv", args)
        assert main() == code
        return json.loads(capsys.readouterr().out)

    schema = run("compare-readbacks-schema")
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(request)
    result = run("compare-readbacks", request)
    assert result == rq.compare_readbacks(old, new)
    validator = Draft202012Validator({**schema, "$ref": "#/$defs/comparisonResult"})
    validator.validate(result)
    assert not validator.is_valid(dict(result, authorityGranted=True))
    bad = copy.deepcopy(request)
    bad["current"]["observations"]["extra"] = old["observations"]["a"]
    err = run("compare-readbacks", bad, code=2)
    assert err["path"] == ["current", "observations", "extra"]
    Draft202012Validator({**schema, "$ref": "#/$defs/qualificationError"}).validate(err)
