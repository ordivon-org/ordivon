"""Two pinned cuts: exact derivation reuse is not evidence currentness."""

import json
import subprocess
import sys
from copy import deepcopy

import pytest
from test_claim_explanation import ids, request, sample

from ordivon_composition import CircuitContractError
from ordivon_composition.claim_explanation import explain_claim


def compare(old, new):
    from ordivon_composition.claim_explanation import compare_claims

    result = compare_claims(old, new)
    assert result["previous"] == explain_claim(old)
    assert result["current"] == explain_claim(new)
    assert result["authorityGranted"] is result["proofReuseAdmissible"] is False
    assert result["currentnessEstablished"] is result["domainAcceptanceEstablished"] is False
    return result


def base():
    q = request()
    q["samples"].append(sample({"X": "supported"}))
    q["rules"].append(dict(id="unrelated", when=["X"], then="Y"))
    return q


def test_replacement_of_cheapest_shared_sample_preserves_other_region():
    old = base()
    new = deepcopy(old)
    new["samples"].pop(2)
    result = compare(old, new)
    assert result["scopeRelation"] == "EXACT_MATCH"
    assert result["current"]["why"]["cost"] == 4
    assert result["changes"]["samples"]["removed"] == [ids(old)[2]]
    assert set(result["recomputedPredicates"]) == {"P", "Q", "G", "H"}
    assert set(result["retainedSupportPredicates"]) == {"X", "Y"}


def test_rule_edit_and_new_dependency_are_propagated():
    old = base()
    new = deepcopy(old)
    new["rules"][0]["when"] = ["X"]
    new["rules"].append(dict(id="downstream", when=["H"], then="Z"))
    result = compare(old, new)
    assert result["current"]["why"]["samples"] == [ids(old)[-1]]
    assert result["changes"]["rules"]["modified"] == ["combine"]
    assert result["changes"]["rules"]["added"] == ["downstream"]
    assert {"G", "H", "Z"} <= set(result["recomputedPredicates"])
    assert {"P", "Q", "X", "Y"} <= set(result["retainedSupportPredicates"])


def test_counterevidence_addition_and_removal_are_not_hidden():
    old = base()
    new = deepcopy(old)
    new["samples"].append(sample({"P": "refuted"}))
    result = compare(old, new)
    assert result["current"]["standing"] == "unknown"
    restored = compare(new, old)
    assert restored["current"]["standing"] == "supported"
    assert restored["current"]["counterevidence"] == {}


def test_cost_change_recomputes_ranking_not_supports():
    old = base()
    new = deepcopy(old)
    new["samples"][2]["cost"] = 10
    result = compare(old, new)
    assert result["current"]["why"]["cost"] == 4
    assert result["changes"]["samples"]["modified"] == [ids(old)[2]]
    assert result["recomputedPredicates"] == []
    assert set(result["retainedSupportPredicates"]) == {"P", "Q", "G", "H", "X", "Y"}


def test_cross_scope_and_unbound_cuts_do_not_inherit_support():
    old = base()
    new = deepcopy(old)
    new["samples"] = [
        sample(s["observation"]["facts"], s["cost"], generation=2) for s in old["samples"]
    ]
    result = compare(old, new)
    assert result["scopeRelation"] == "DIFFERENT"
    assert result["retainedSupportPredicates"] == []
    empty = dict(goal="G", samples=[], rules=old["rules"])
    result = compare(empty, empty)
    assert result["scopeRelation"] == "UNBOUND"
    assert result["retainedSupportPredicates"] == []


def test_invalid_current_sample_is_rejected_even_if_unused():
    old = base()
    new = deepcopy(old)
    new["samples"][-1]["expectation"]["binding"]["subject"] = "other"
    with pytest.raises(CircuitContractError):
        compare(old, new)


def test_polarity_changes_and_hypotheticals_match_clean_explanation():
    old = base()
    new = deepcopy(old)
    new["polarities"] = {"P": "refuted"}
    new["withdraw"] = [ids(new)[0]]
    result = compare(old, new)
    assert result["current"]["standing"] == "unknown"
    assert result["current"]["whatIf"] == explain_claim(new)["whatIf"]
    assert result["changes"]["polarities"] == ["P"]


def test_cli_uses_existing_request_contract_and_rejects_invalid_inputs(tmp_path):
    old = base()
    new = deepcopy(old)
    new["samples"].pop(2)
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(old))
    b.write_text(json.dumps(new))
    cmd = [sys.executable, "-m", "ordivon_composition.cognitive_circuit_r1", "compare-claims"]
    p = subprocess.run([*cmd, str(a), str(b)], capture_output=True)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == compare(old, new)
    b.write_text('{"goal":"duplicate",' + json.dumps(new)[1:])
    p = subprocess.run([*cmd, str(a), str(b)], capture_output=True)
    assert p.returncode == 2 and json.loads(p.stdout)["error"] == "INVALID_CLAIM"


def test_complete_incremental_explanations_match_clean_cuts_under_combinations():
    # Independently recompute both explanations. The choices cover root changes,
    # negative evidence, cycles, rule additions/removals and cost-only ranking.
    seed = base()

    def cut(mask):
        q = deepcopy(seed)
        if mask & 1:
            q["samples"].pop(2)
        if mask & 2:
            q["samples"].append(sample({"P": "refuted"}))
        if mask & 4:
            q["rules"][0]["when"] = ["X"]
        if mask & 8:
            q["rules"].pop(1)
        if mask & 16:
            q["rules"].append(dict(id="new-cycle", when=["Y"], then="X"))
        if mask & 32:
            q["samples"][0]["cost"] = 0
        if mask & 64:
            q["rules"].append(dict(id="new-head", when=["H"], then="Z"))
        return q

    for mask in range(128):
        # Nontrivial transitions between modified cuts, not just against baseline.
        left, right = cut(mask), cut(mask ^ 93)
        for a, b in ((left, right), (right, left)):
            out = compare(a, b)
            assert out["scopeRelation"] == "EXACT_MATCH"
            assert not set(out["retainedSupportPredicates"]) & set(out["recomputedPredicates"])


def test_reused_indices_are_not_recomputed_for_cost_or_rule_label_changes(monkeypatch):
    import ordivon_composition.claim_explanation as module

    q = base()
    current = deepcopy(q)
    current["samples"][0]["cost"] = 100
    current["rules"][0]["id"] = "new-label"
    real = module.supports
    calls = []

    def observe(roots, rules, *, previous=None, affected=None):
        calls.append(None if affected is None else set(affected))
        return real(roots, rules, previous=previous, affected=affected)

    monkeypatch.setattr(module, "supports", observe)
    result = module.compare_claims(q, current)
    assert calls == [None, None, set(), set()]
    assert result["current"]["how"] == module.explain_claim(current)["how"]
