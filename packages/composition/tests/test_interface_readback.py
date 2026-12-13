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
    result = json.loads(capsys.readouterr().out)
    assert result == evaluate_readback(obs, exp)
    wire = json.loads(READBACK_SCHEMA.read_bytes())
    Draft202012Validator({"$defs": wire["$defs"], "$ref": "#/$defs/result"}).validate(result)
    b.write_text('{"requires":[],' + json.dumps(exp)[1:])
    assert main() == 2
    assert json.loads(capsys.readouterr().out)["error"] == "INVALID_READBACK"


def test_native_receipts_survive_the_public_json_boundary(tmp_path):
    # Run the producer CLIs in isolated interpreters. No importing another owner's code.
    import subprocess
    from pathlib import Path

    repo = Path(__file__).resolve().parents[3]
    runtime = repo / "services/runtime/scripts/pg_readback.py"
    workstation = repo / "platform/workstation/inventory/dependency_readback.py"

    def read(tool, *args):
        return json.loads(
            subprocess.check_output(
                [sys.executable, "-I", "-B", str(tool), *args, "--capture", "receipt-1"]
            )
        )

    source = "sha256:" + "c" * 64
    wire = {
        "workspaceId": "ws",
        "createdAtMs": 1,
        "sourceRepo": "/src",
        "headMode": "detached",
        "sourceRevision": "base",
        "currentHeadRevision": "head",
        "sourceStateDigest": source,
        "dirty": False,
        "activeJobIds": [],
        "closeObservation": {"kind": "recheck_at_close"},
        "closeBlockedPaths": [],
        "deferredCloseChecks": [
            "systemd_consumers",
            "dependent_workspaces",
            "retirement_policy",
            "source_preservation",
        ],
    }
    receipt = tmp_path / "receipt.json"

    def workspace():
        receipt.write_text(json.dumps(wire))
        return read(runtime, "workspace.get", "ws", str(receipt), "--platform", "linux")

    clean = workspace()
    expected = {"binding": clean["binding"], "requires": ["recheckAtClose"]}
    assert evaluate_readback(clean, expected)["requirementsMet"]
    wire["createdAtMs"] = 2
    rebuilt = evaluate_readback(workspace(), expected)
    assert not rebuilt["requirementsMet"] and rebuilt["bindingMismatches"] == ["sample"]
    wire["createdAtMs"] = 1
    wire.update(
        closeBlockedPaths=["delivery.bin"],
        closeObservation={
            "kind": "blocked",
            "blockers": ["ignored_paths"],
            "pathsTruncated": False,
        },
    )
    blocked = workspace()
    changed = evaluate_readback(blocked, expected)
    assert not changed["requirementsMet"] and changed["bindingMismatches"] == ["sample"]
    assert changed["unmet"] == {"recheckAtClose": "refuted"}
    assert evaluate_readback(
        blocked, dict(binding=blocked["binding"], requires=["blockersObserved"])
    )["requirementsMet"]
    assert not evaluate_readback(clean, dict(expected, requires=["closeAuthorized"]))[
        "requirementsMet"
    ]

    (tmp_path / "pyproject.toml").write_text("[project]")
    (tmp_path / "uv.lock").write_text('version=1\n[[package]]\nname="lib"\nversion="1"')
    absent = tmp_path / "missing"
    inv = read(workstation, "uv", "lib", "1", "--root", str(tmp_path), "--environment", str(absent))
    lock = {"binding": inv["binding"], "requires": ["lockEntry"]}
    assert evaluate_readback(inv, lock)["requirementsMet"]
    assert not evaluate_readback(inv, dict(lock, requires=["envSynchronized"]))["requirementsMet"]
    assert not absent.exists()

    from ordivon_composition import qualify_readbacks

    receipt.write_text(
        json.dumps(
            dict(
                schemaVersion=2,
                migrationVersion=0,
                generatedAtMs=3,
                attempts=[],
                attemptsTruncated=False,
                job=dict(
                    jobId="j",
                    workspaceId="ws",
                    clientRequestId="call",
                    createdAtMs=2,
                    sourceRevision="head",
                    workspaceSourceDigest=source,
                    operationDigest=source,
                    semanticCompletionEvaluated=False,
                    mechanicallyConverged=True,
                    resolution="succeeded",
                ),
            )
        )
    )
    job = read(runtime, "job.get", "j", str(receipt), "--platform", "linux")
    observations = {"run": job, "workspace": clean, "uv": inv}
    roles = {
        "run": dict(
            binding=job["binding"],
            facts={"mechanicallyConverged": "supported", "attemptsTruncated": "refuted"},
        ),
        "workspace": dict(
            binding=clean["binding"],
            facts={"activeJobs": "refuted", "dirty": "refuted", "blockersObserved": "refuted"},
        ),
        "uv": dict(
            binding=inv["binding"],
            facts={"lockEntry": "supported", "environmentPresent": "refuted"},
        ),
    }
    bundle = dict(kind="ordivon.readback-demand", schemaVersion=1, roles=roles)
    result = qualify_readbacks(bundle, observations)
    assert result["requirementsMet"] and not result["authorityGranted"]
    changed = qualify_readbacks(bundle, dict(observations, workspace=blocked))
    assert not changed["requirementsMet"]
    assert changed["roles"]["workspace"]["bindingMismatches"] == ["sample"]
    assert changed["roles"]["workspace"]["facts"]["dirty"]["standing"] == "unbound"
    assert changed["roles"]["run"] == result["roles"]["run"]
    for role, fact in [
        ("run", "claimReleased"),
        ("workspace", "closeAuthorized"),
        ("uv", "consumerPassed"),
    ]:
        roles[role]["facts"][fact] = "refuted"
        refused = qualify_readbacks(bundle, observations)
        assert not refused["requirementsMet"]
        assert refused["roles"][role]["facts"][fact]["nextCheck"] == "seek_owner_evidence"
        del roles[role]["facts"][fact]
    assert not absent.exists()
