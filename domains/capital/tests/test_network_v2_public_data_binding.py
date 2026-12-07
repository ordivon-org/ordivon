from __future__ import annotations

import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_public_data_binding_delegates_to_network_owner():
    cfg = json.loads((ROOT / "config/network_v2_public_data.json").read_text())
    assert cfg["transportConfig"]["file"] == "/etc/network-v2/finance/egress.json"
    assert cfg["providerSelection"] == "fixed-shared-provider-carrier"
    assert "providerEndpoints" not in cfg
    assert "digest" not in cfg["transportConfig"]
    assert all("digest" not in a for a in cfg["authorities"].values())


def test_owner_sourcecut_and_running_generation_fail_closed(monkeypatch, tmp_path):
    m = runpy.run_path(str(ROOT / "scripts/check-network-v2-public-data"))
    check = m["require_owner_match"]
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/task")
    for failure in ("DRIFT", "UNKNOWN", ""):
        monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=failure))
        with pytest.raises(RuntimeError):
            check(tmp_path)
    monkeypatch.setattr("subprocess.run", lambda *a, **k: SimpleNamespace(returncode=2, stdout="MATCH"))
    with pytest.raises(RuntimeError):
        check(tmp_path)
    calls = []
    def run(args, **kwargs):
        assert kwargs["cwd"] == tmp_path
        calls.append(args[-1])
        return SimpleNamespace(returncode=0, stdout="MATCH\n")
    monkeypatch.setattr("subprocess.run", run)
    check(tmp_path)
    assert calls == ["consumer:finance:classify", "consumer:finance:process-fresh"]


def test_authority_requires_current_exact_bytes_and_consumer_semantics(tmp_path):
    m = runpy.run_path(str(ROOT / "scripts/check-network-v2-public-data"))
    check = m["verify_authority"]
    cfg = json.loads((ROOT / "config/network_v2_public_data.json").read_text())
    spec = dict(cfg["authorities"]["binanceUsdmRest"])
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = source_dir / Path(spec["file"]).name
    source.write_text(json.dumps({
        "kind": "ordivon.network-v2.scoped-egress-authority",
        "profile": spec["profile"],
        "proxy": spec["proxy"],
        "destination": {"host": spec["host"], "port": spec["port"]},
        "directFallback": False,
        "serviceUnit": cfg["serviceUnit"],
        "targetUnit": cfg["targetUnit"],
        "selectionPolicy": cfg["providerSelection"],
    }))
    installed = tmp_path / source.name
    spec["file"] = str(installed)
    installed.write_bytes(source.read_bytes())
    out = check("binanceUsdmRest", spec, cfg, source.parent)
    assert out["proxy"] == spec["proxy"]
    assert out["authorityDigest"].startswith("sha256:")
    installed.write_bytes(source.read_bytes() + b" ")
    with pytest.raises(RuntimeError, match="drift"):
        check("binanceUsdmRest", spec, cfg, source.parent)
    installed.write_bytes(source.read_bytes())
    spec["host"] = "example.invalid"
    with pytest.raises(RuntimeError, match="semantic"):
        check("binanceUsdmRest", spec, cfg, source.parent)

def test_owner_task_resolves_installed_mise_tool_without_path(monkeypatch, tmp_path):
    m = runpy.run_path(str(ROOT / "scripts/check-network-v2-public-data"))
    task = tmp_path / "task"
    task.write_text("#!/bin/sh\n")
    task.chmod(0o755)
    monkeypatch.setattr("shutil.which", lambda name: None)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if args == ["mise", "which", "task"]:
            return SimpleNamespace(returncode=0, stdout=str(task) + "\n")
        assert args[0] == str(task)
        assert kwargs["env"]["PATH"].split(":")[0] == str(tmp_path)
        return SimpleNamespace(returncode=0, stdout="MATCH\n")
    monkeypatch.setattr("subprocess.run", run)
    m["require_owner_match"](tmp_path)
    assert [c[-1] for c in calls[1:]] == ["consumer:finance:classify", "consumer:finance:process-fresh"]

def test_owner_task_rejects_unavailable_mise_resolution(monkeypatch, tmp_path):
    m = runpy.run_path(str(ROOT / "scripts/check-network-v2-public-data"))
    monkeypatch.setattr("shutil.which", lambda name: None)
    for result in (
        SimpleNamespace(returncode=1, stdout=""),
        SimpleNamespace(returncode=0, stdout="relative/task"),
        SimpleNamespace(returncode=0, stdout=str(tmp_path / "missing")),
    ):
        monkeypatch.setattr("subprocess.run", lambda *a, **k: result)
        with pytest.raises(RuntimeError, match="Task executable unavailable"):
            m["require_owner_match"](tmp_path)
