import copy
import json
import sys

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator
from test_readback_qualification import demand, sample

from ordivon_composition import CircuitContractError, canonical_digest
from ordivon_composition.interface_contract_r2 import main
from ordivon_composition.work_readback_impact import (
    select_work_readback_impacts,
    work_impact_schema,
)

WORK_A = "work:source"
WORK_B = "work:consumer"
ROOT_A = "readback:source"
ROOT_B = "readback:other"
P = "proof:source"
Q = "proof:consumer"
S = "proof:independent"


def cut():
    data = {ROOT_A: sample("a"), ROOT_B: sample("b")}
    return {
        "readbacks": {"demand": demand(data, fact="supported"), "observations": data},
        "graph": {
            "authorityRefs": [ROOT_A, ROOT_B],
            "obligations": [
                {"id": P, "dependsOn": [ROOT_A], "dependenciesComplete": True},
                {"id": Q, "dependsOn": [P], "dependenciesComplete": True},
                {"id": S, "dependsOn": [ROOT_B], "dependenciesComplete": True},
            ],
        },
        "works": {
            WORK_A: {
                "revision": 1,
                "snapshotDigest": canonical_digest("a"),
                "members": [ROOT_A, P],
            },
            WORK_B: {
                "revision": 1,
                "snapshotDigest": canonical_digest("b"),
                "members": [ROOT_B, Q, S],
            },
        },
    }


def standings(result):
    return {x["id"]: x["standing"] for x in result["selection"]["standingByObligation"]}


def test_cross_work_withdrawal_and_unrelated_role_retention():
    old = cut()
    new = copy.deepcopy(old)
    del new["readbacks"]["observations"][ROOT_A]
    out = select_work_readback_impacts(old, new)
    assert standings(out) == {P: "RECHECK_REQUIRED", Q: "RECHECK_REQUIRED", S: "REUSE_CANDIDATE"}
    assert out["changedReadbackRefs"] == [ROOT_A]
    assert out["unqualifiedReadbackRefs"] == [ROOT_A]
    assert out["crossWorkDependencies"] == [
        {"dependency": P, "consumer": Q, "sourceWork": WORK_A, "targetWork": WORK_B}
    ]
    assert not out["proofReuseAdmissible"] and not out["currentnessEstablished"]
    assert out["recheckByWork"] == {WORK_A: [P], WORK_B: [Q]}


def test_unchanged_unqualified_and_missing_roots_never_become_reuse():
    old = cut()
    del old["readbacks"]["observations"][ROOT_A]
    assert standings(select_work_readback_impacts(old, old)) == {
        P: "UNKNOWN",
        Q: "UNKNOWN",
        S: "REUSE_CANDIDATE",
    }
    new = copy.deepcopy(old)
    del new["readbacks"]["demand"]["roles"][ROOT_A]
    assert standings(select_work_readback_impacts(new, new))[P] == "UNKNOWN"
    assert standings(select_work_readback_impacts(old, new))[Q] == "RECHECK_REQUIRED"


def test_work_snapshot_change_is_exact_scope_not_blanket_domain_invalidation():
    old = cut()
    old["graph"]["authorityRefs"].append(WORK_A)
    old["works"][WORK_A]["members"].append(WORK_A)
    old["graph"]["obligations"][0]["dependsOn"].append(WORK_A)
    new = copy.deepcopy(old)
    new["works"][WORK_A].update(revision=2, snapshotDigest=canonical_digest("a2"))
    out = select_work_readback_impacts(old, new)
    assert standings(out) == {P: "RECHECK_REQUIRED", Q: "RECHECK_REQUIRED", S: "REUSE_CANDIDATE"}
    assert out["changedWorkSnapshotRefs"] == [WORK_A]
    # A Work metadata change without a graph edge is not proof of a domain effect.
    new["graph"]["obligations"][0]["dependsOn"].remove(WORK_A)
    old["graph"]["obligations"][0]["dependsOn"].remove(WORK_A)
    assert set(standings(select_work_readback_impacts(old, new)).values()) == {"REUSE_CANDIDATE"}


def test_membership_rebinding_and_cyclic_or_incomplete_dependencies():
    old = cut()
    new = copy.deepcopy(old)
    new["works"][WORK_A]["members"].remove(P)
    new["works"][WORK_B]["members"].append(P)
    assert standings(select_work_readback_impacts(old, new))[Q] == "RECHECK_REQUIRED"
    new = copy.deepcopy(old)
    new["graph"]["obligations"][0]["dependsOn"].append(Q)
    assert standings(select_work_readback_impacts(new, new))[P] == "UNKNOWN"
    new["graph"]["obligations"][2]["dependenciesComplete"] = False
    assert standings(select_work_readback_impacts(new, new))[S] == "UNKNOWN"


def test_reject_ambiguous_work_membership_and_revision_aliases():
    old = cut()
    mutations = [
        lambda x: x["works"][WORK_B]["members"].append(P),
        lambda x: x["works"][WORK_A]["members"].remove(P),
        lambda x: x["works"][WORK_A].update(revision=True),
        lambda x: x["works"][WORK_A].update(snapshotDigest=canonical_digest("other")),
        lambda x: x["graph"]["authorityRefs"].remove(ROOT_A),
    ]
    for mutate in mutations:
        new = copy.deepcopy(old)
        mutate(new)
        with pytest.raises(CircuitContractError):
            select_work_readback_impacts(old, new)


@given(
    st.lists(st.tuples(st.integers(0, 4), st.integers(0, 4)), unique=True, max_size=20),
    st.sets(st.integers(0, 4)),
)
@settings(max_examples=96, deadline=None, derandomize=True)
def test_transitive_changed_scope_matches_independent_graph_oracle(edges, seeds):
    old = cut()
    refs = [f"proof:n{i}" for i in range(5)]
    sources = [f"readback:n{i}" for i in range(5)]
    data = {r: sample(r) for r in sources}
    old["readbacks"] = {"demand": demand(data, fact="supported"), "observations": data}
    old["graph"] = {
        "authorityRefs": sources,
        "obligations": [
            {
                "id": r,
                "dependsOn": [sources[i]] + [refs[a] for a, b in edges if b == i],
                "dependenciesComplete": True,
            }
            for i, r in enumerate(refs)
        ],
    }
    old["works"][WORK_A]["members"] = sources + refs[:2]
    old["works"][WORK_B]["members"] = refs[2:]
    new = copy.deepcopy(old)
    for i in seeds:
        del new["readbacks"]["observations"][sources[i]]
    reached = set(seeds)
    while True:
        step = reached | {b for a, b in edges if a in reached}
        if step == reached:
            break
        reached = step
    out = standings(select_work_readback_impacts(old, new))
    assert {i for i, r in enumerate(refs) if out[r] == "RECHECK_REQUIRED"} == reached


def test_cli_schema_and_replay(tmp_path, capsys, monkeypatch):
    old = cut()
    new = copy.deepcopy(old)
    del new["readbacks"]["observations"][ROOT_A]
    request = {"previous": old, "current": new}
    p = tmp_path / "input.json"
    p.write_text(json.dumps(request))
    monkeypatch.setattr(sys, "argv", ["ordivon-interface-contract", "impact-readbacks-schema"])
    assert main() == 0
    schema = json.loads(capsys.readouterr().out)
    assert schema == work_impact_schema()
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(request)
    monkeypatch.setattr(sys, "argv", ["ordivon-interface-contract", "impact-readbacks", str(p)])
    assert main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out == select_work_readback_impacts(old, new)
    Draft202012Validator({**schema, "$ref": "#/$defs/workImpactResult"}).validate(out)


def test_unchanged_counterexample_and_missing_external_ref_remain_visible():
    old = cut()
    bad = sample("a", "refuted")
    old["readbacks"]["observations"][ROOT_A] = bad
    old["readbacks"]["demand"]["roles"][ROOT_A]["binding"] = bad["binding"]
    old["graph"]["authorityRefs"].append("installed:unobserved")
    old["works"][WORK_B]["members"].append("installed:unobserved")
    old["graph"]["obligations"][2]["dependsOn"].append("installed:unobserved")
    result = select_work_readback_impacts(old, old)
    assert result["changedReadbackRefs"] == []
    assert result["unqualifiedReadbackRefs"] == [ROOT_A]
    assert result["unobservedAuthorityRefs"] == ["installed:unobserved"]
    assert result["unqualifiedReadbacks"][ROOT_A]["facts"]["fact"]["standing"] == "refuted"
    assert (
        result["unqualifiedReadbacks"][ROOT_A]["facts"]["fact"]["nextCheck"]
        == "review_counterexample"
    )
    assert set(standings(result).values()) == {"UNKNOWN"}
    assert not result["automaticRetryAdmissible"]


def test_shared_sample_does_not_invent_cross_work_dependency():
    old = cut()
    old["readbacks"]["observations"][ROOT_B] = old["readbacks"]["observations"][ROOT_A]
    old["readbacks"]["demand"]["roles"][ROOT_B]["binding"] = old["readbacks"]["observations"][
        ROOT_A
    ]["binding"]
    new = copy.deepcopy(old)
    del new["readbacks"]["observations"][ROOT_A]
    result = select_work_readback_impacts(old, new)
    assert result["readbackComparison"]["withdrawnSamples"] == []
    assert standings(result)[S] == "REUSE_CANDIDATE"
    assert standings(result)[Q] == "RECHECK_REQUIRED"


@pytest.mark.parametrize("side", ["previous", "current"])
@pytest.mark.parametrize("fault", ["sample", "duplicate", "revision"])
def test_impact_error_path_resolves_in_original_request(side, fault, tmp_path, capsys, monkeypatch):
    request = {"previous": cut(), "current": cut()}
    item = request[side]
    if fault == "sample":
        item["readbacks"]["observations"][ROOT_A]["values"]["extra"] = True
        path = [side, "readbacks", "observations", ROOT_A]
    elif fault == "duplicate":
        item["works"][WORK_B]["members"].append(ROOT_A)
        path = [side, "works", WORK_B, "members", 3]
    else:
        item["works"][WORK_A]["revision"] = 0
        path = [side, "works", WORK_A, "revision"]
    p = tmp_path / "input.json"
    p.write_text(json.dumps(request))
    monkeypatch.setattr(sys, "argv", ["ordivon-interface-contract", "impact-readbacks", str(p)])
    assert main() == 2
    err = json.loads(capsys.readouterr().out)
    schema = work_impact_schema()
    Draft202012Validator({**schema, "$ref": "#/$defs/qualificationError"}).validate(err)
    assert err["path"] == path
    assert (
        err["reason"]
        == {
            "sample": "invalid_sample",
            "duplicate": "invalid_input",
            "revision": "schema_violation",
        }[fault]
    )


def test_impact_schema_types_read_only_frontier_and_source():
    old = cut()
    del old["readbacks"]["observations"][ROOT_A]
    old["graph"]["obligations"][0]["dependsOn"].append(Q)
    old["graph"]["obligations"][2]["dependenciesComplete"] = False
    out = select_work_readback_impacts(old, old)
    schema = work_impact_schema()
    validator = Draft202012Validator({**schema, "$ref": "#/$defs/workImpactResult"})
    validator.validate(out)
    # Machine-only consumer: no prose is needed to distinguish these actions.
    actions = {c["kind"]: c["nextAction"] for c in out["selection"]["resolutionFrontier"]["causes"]}
    assert actions == {
        "OBSERVATION_UNRESOLVED": "REOBSERVE_EXACT_REFERENCES",
        "RECURSIVE_ASSUMPTION": "DISCHARGE_RECURSIVE_OBLIGATIONS",
        "DEPENDENCY_READSET_INCOMPLETE": "QUALIFY_DEPENDENCY_READSET",
    }
    for mutate in (
        lambda s: s.pop("resolutionFrontier"),
        lambda s: s.pop("truthRole"),
        lambda s: s.update(executionAuthorityGranted=True),
        lambda s: s.update(dependencyQualification="OWNER_CERTIFIED"),
        lambda s: s["resolutionFrontier"]["causes"][0].update(refs=[]),
        lambda s: s["resolutionFrontier"]["causes"][0].update(scope="ALL_OBLIGATIONS"),
        lambda s: s["resolutionFrontier"]["causes"][0].update(
            nextAction="DISCHARGE_RECURSIVE_OBLIGATIONS"
        ),
    ):
        bad = copy.deepcopy(out)
        mutate(bad["selection"])
        assert not validator.is_valid(bad)
