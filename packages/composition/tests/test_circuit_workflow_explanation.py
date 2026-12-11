"""The public circuit explanation must retain declarations without asserting observed execution."""

import json
from pathlib import Path

import pytest

from ordivon_composition import cognitive_circuit_r1 as circuit

PROFILES = Path(__file__).resolve().parents[1] / "profiles" / "admission"


def explain(monkeypatch, capsys, manifest_path, *result_paths):
    import sys

    monkeypatch.setattr(
        sys,
        "argv",
        ["ordivon-circuit", "explain", str(manifest_path), *(str(path) for path in result_paths)],
    )
    assert circuit.main() == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("role", ["interactive", "workload"])
def test_explain_existing_workflow_without_inventing_evidence(role, monkeypatch, capsys):
    source = PROFILES / f"admission-{role}-circuit-r1.json"
    manifest = json.loads(source.read_bytes())
    out = explain(monkeypatch, capsys, source)
    assert out["objectiveRef"] == manifest["objectiveRef"]
    assert out["circuitId"] == manifest["circuitId"]
    assert out["stages"] == manifest["stages"]
    assert out["edges"] == manifest["edges"]
    assert out["obligations"] == [
        {"requirement": gate, "reportedResult": None} for gate in manifest["gateRequirements"]
    ]
    assert out["gateProjection"] == circuit.evaluate_gate_results(manifest, [])
    assert out["gateProjection"]["domainAcceptanceEstablished"] is False


def test_explain_binds_the_report_but_does_not_authenticate_it(tmp_path, monkeypatch, capsys):
    source = PROFILES / "admission-interactive-circuit-r1.json"
    manifest = json.loads(source.read_bytes())
    gate = manifest["gateRequirements"][0]
    report = {
        "schemaVersion": 1,
        "kind": "ordivon.composition-gate-result",
        "circuitId": manifest["circuitId"],
        "manifestDigest": circuit.canonical_digest(manifest),
        "gateId": gate["id"],
        "verifierOwnerId": gate["verifierOwnerId"],
        "supportScope": gate["supportScope"],
        "standing": "SATISFIED",
        "evidenceRefs": ["fixture:unverified-report"],
        "nonClaims": ["This test report is not a provider observation."],
    }
    result = tmp_path / "result.json"
    result.write_text(json.dumps(report))
    out = explain(monkeypatch, capsys, source, result)
    assert out["obligations"][0] == {"requirement": gate, "reportedResult": report}
    assert out["gateProjection"]["evidenceVerificationStanding"] == "UNKNOWN"
    with pytest.raises(SystemExit, match="duplicate composition gate result"):
        explain(monkeypatch, capsys, source, result, result)
    report["manifestDigest"] = "sha256:" + "0" * 64
    result.write_text(json.dumps(report))
    with pytest.raises(SystemExit, match="stale/different manifest digest"):
        explain(monkeypatch, capsys, source, result)
