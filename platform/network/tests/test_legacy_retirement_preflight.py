from __future__ import annotations

import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "legacy_retirement_preflight.py"


def run(root: Path) -> tuple[subprocess.CompletedProcess[str], dict]:
    result = subprocess.run(
        ["/usr/bin/python3", str(SCRIPT), "--root", str(root), "--source-only"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    payload = json.loads(result.stdout.strip()) if result.stdout.strip() else {}
    return result, payload


def minimal_tree(root: Path) -> None:
    registry = root / "providers" / "surfshark" / "config"
    registry.mkdir(parents=True)
    (registry / "carrier-realizations.json").write_text(json.dumps({
        "schemaVersion": 1,
        "kind": "ordivon.network-v2.provider-carrier-realizations",
        "activeRealizationId": "gluetun-v3.41.3-r1",
        "rollbackRealizationIds": ["legacy-wireguard-r1"],
        "candidateRealizationIds": [],
        "realizations": [
            {"realizationId": "legacy-wireguard-r1", "standing": "rollback"},
            {"realizationId": "gluetun-v3.41.3-r1", "standing": "active"},
        ],
    }))
    browserless = root / "consumers" / "browserless" / "systemd"
    browserless.mkdir(parents=True)
    (browserless / "network-v2-browserless.target").write_text(
        "[Unit]\nDescription=compatibility substrate\n"
        "Wants=network-v2-browserless-netns.service network-v2-browserless-forward.service\n"
    )
    (root / "Taskfile.yml").write_text("version: '3'\ntasks: {}\n")


def test_current_source_has_no_nonrollback_dependency_on_legacy_activation():
    result, data = run(ROOT)
    assert result.returncode == 0, result.stderr
    assert data["standing"] == "STRUCTURALLY_READY"
    assert data["blockers"] == []
    assert data["cleanupRefs"]
    assert "does-not-authorize-retirement" in data["nonClaims"]
    assert "does-not-prove-cold-boot" in data["nonClaims"]
    assert "does-not-prove-soak" in data["nonClaims"]


def test_consumer_runtime_dependency_on_legacy_unit_blocks_retirement(tmp_path: Path):
    minimal_tree(tmp_path)
    bad = tmp_path / "consumers" / "x-reality" / "systemd"
    bad.mkdir(parents=True)
    (bad / "network-v2-x-reality-egress.service").write_text(
        "[Unit]\nRequires=network-v2-browserless-wireguard.service\n"
    )
    result, data = run(tmp_path)
    assert result.returncode == 3
    assert data["standing"] == "HOLD_DEPENDENCY"
    assert any(b["code"] == "current-consumer-legacy-dependency" for b in data["blockers"])


def test_current_task_activation_of_legacy_outside_rollback_namespace_blocks(tmp_path: Path):
    minimal_tree(tmp_path)
    (tmp_path / "Taskfile.yml").write_text(
        "version: '3'\ntasks:\n"
        "  consumer:x-reality:verify:\n"
        "    cmds:\n"
        "      - systemctl restart network-v2-browserless-provider-carrier.service\n"
    )
    result, data = run(tmp_path)
    assert result.returncode == 3
    assert data["standing"] == "HOLD_DEPENDENCY"
    assert any(b["code"] == "current-task-legacy-activation" for b in data["blockers"])


def test_task_graph_exposes_source_and_live_retirement_preflight():
    task = (ROOT / "Taskfile.yml").read_text()
    assert "capability:gluetun:legacy-retirement:preflight:" in task
    assert "python scripts/legacy_retirement_preflight.py --source-only" in task
    assert "python scripts/legacy_retirement_preflight.py" in task
