"""Entry-point contracts use the same packaged schemas as the evaluators."""

from __future__ import annotations

import io
import json
import sys
from importlib.metadata import distribution
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator
from verification_fixtures import _binding_set, _manifest

from ordivon_composition import compile_manifest, compile_verification_obligations


def _invoke(monkeypatch, capsys, name, *args, operand=None):
    dist = distribution("ordivon-composition")
    (entry,) = dist.entry_points.select(group="console_scripts", name="ordivon-" + name)
    monkeypatch.setattr(sys, "argv", [entry.name, *args])
    stream = io.BytesIO(json.dumps(operand).encode("utf-8"))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=stream))
    assert entry.load()() == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("name", "keys"),
    [
        ("circuit", {"manifest", "result"}),
        ("verification-obligations", {"manifest", "obligations", "bindings", "resolution"}),
        ("successor", {"contract", "result"}),
    ],
)
def test_discover_installed_schemas(monkeypatch, capsys, name, keys):
    catalog = _invoke(monkeypatch, capsys, name, "schema")
    assert set(catalog) == keys
    for key, schema in catalog.items():
        Draft202012Validator.check_schema(schema)
        assert schema == _invoke(monkeypatch, capsys, name, "schema", key)
    with pytest.raises(SystemExit) as rejected:
        _invoke(monkeypatch, capsys, name, "schema", "../../unknown")
    assert rejected.value.code == 2


def test_agent_pipeline_without_owner_labels(monkeypatch, capsys, tmp_path):
    manifest = _manifest()
    for item in manifest["stages"] + manifest["capabilityBindings"]:
        item.pop("ownerId", None)
    gate = manifest["gateRequirements"][0]
    del gate["verifierOwnerId"]
    gate["verifierRef"] = {"id": "verifier:producer-native-r1", "digest": "sha256:" + "c" * 64}
    cmd = "verification-obligations"
    catalog = _invoke(monkeypatch, capsys, cmd, "schema")
    Draft202012Validator(catalog["manifest"]).validate(manifest)
    compiled = _invoke(monkeypatch, capsys, "circuit", "compile", "-", operand=manifest)
    assert compiled == compile_manifest(manifest)
    obligations = _invoke(monkeypatch, capsys, cmd, "compile-obligations", "-", operand=manifest)
    assert obligations == compile_verification_obligations(manifest)
    bindings = _binding_set(obligations)
    bindings["bindings"][0]["verifierRef"] = gate["verifierRef"]
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps(bindings), encoding="utf-8")
    resolution = _invoke(
        monkeypatch, capsys, cmd, "resolve-bindings", "-", str(path), operand=obligations
    )
    for key, obj in [
        ("obligations", obligations),
        ("bindings", bindings),
        ("resolution", resolution),
    ]:
        Draft202012Validator(catalog[key]).validate(obj)
    assert resolution["standing"] == "VERIFIER_BINDINGS_RESOLVED"
    assert resolution["executionAuthorityGranted"] is False


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("successor", ["verify-gates", "-", "-"]),
        ("verification-obligations", ["resolve-bindings", "-", "-"]),
        (
            "verification-obligations",
            [
                "impact-manifests",
                "-",
                "current",
                "--git-repo",
                ".",
                "--previous-sourcecut",
                "a" * 40,
                "--current-sourcecut",
                "b" * 40,
            ],
        ),
    ],
)
def test_no_ambiguous_stream_or_git_evidence(monkeypatch, capsys, name, args):
    with pytest.raises(SystemExit) as rejected:
        _invoke(monkeypatch, capsys, name, *args)
    if "--git-repo" in args:
        assert "requires two repository paths" in str(rejected.value)
    else:
        assert rejected.value.code == 2
        assert "only one JSON operand" in capsys.readouterr().err


@pytest.mark.parametrize("adapter", ["web-security-gate", "research-artifact-gate"])
def test_native_verifier_describes_its_source_without_operands(monkeypatch, capsys, adapter):
    import hashlib
    import inspect
    from pathlib import Path

    (entry,) = distribution("ordivon-composition").entry_points.select(
        group="console_scripts", name="ordivon-" + adapter
    )
    source = Path(inspect.getfile(entry.load())).read_bytes()
    with pytest.raises(SystemExit) as exit_code:
        _invoke(monkeypatch, capsys, adapter, "--verifier-ref")
    assert exit_code.value.code == 0
    ref = json.loads(capsys.readouterr().out)
    assert ref == {
        "id": f"verifier:{adapter}-r3",
        "digest": "sha256:" + hashlib.sha256(source).hexdigest(),
    }
