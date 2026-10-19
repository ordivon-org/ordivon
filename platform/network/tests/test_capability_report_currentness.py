import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "capability-report.py"


def run_report(command, output):
    return subprocess.run(
        [sys.executable, str(SCRIPT), command, "--output", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


def generate_report(tmp_path):
    out = tmp_path / "current.json"
    proc = run_report("write-local", out)
    assert proc.returncode == 0, proc.stderr
    return out, json.loads(out.read_text())


def test_current_report_does_not_promote_historical_wsl_reboot_witness(tmp_path):
    _, report = generate_report(tmp_path)

    assert report["standing"] == "LOCAL_WSL_GRADUATED"
    assert "wslRebootRecovery" not in report["generic"]

    reboot = report["historicalEvidence"]["wslRebootRecovery"]
    assert reboot["standing"] == "HISTORICAL_PASS_NOT_CURRENTLY_REQUALIFIED"
    assert reboot["evidenceRef"] == "history/evidence/network-r12-20260912.json"
    assert reboot["observedDate"] == "2026-09-12"
    assert reboot["scope"] == "wsl-instance-reboot-recovery"


def test_capability_matrix_separates_current_and_historical_claims():
    matrix = json.loads((ROOT / "evidence" / "capability-matrix.json").read_text())
    local = matrix["localWsl"]

    assert "wslRebootRecovery" not in local["capabilities"]
    reboot = local["historicalEvidence"]["wslRebootRecovery"]
    assert reboot["standing"] == "HISTORICAL_PASS_NOT_CURRENTLY_REQUALIFIED"
    assert reboot["evidenceRef"] == "history/evidence/network-r12-20260912.json"


def test_verify_local_rejects_semantic_report_drift(tmp_path):
    out, report = generate_report(tmp_path)
    report["generic"]["ipv4"] = "FABRICATED_PASS"
    report["generic"]["fabricatedCurrentCapability"] = "PASS"
    out.write_text(json.dumps(report, indent=2) + "\n")

    proc = run_report("verify-local-candidate", out)
    assert proc.returncode != 0
    assert "reportProjection" in (proc.stdout + proc.stderr)


def test_verify_local_rejects_forged_source_revision(tmp_path):
    out, report = generate_report(tmp_path)
    report["authority"]["sourceRevision"] = "0" * 40
    out.write_text(json.dumps(report, indent=2) + "\n")

    proc = run_report("verify-local-candidate", out)
    assert proc.returncode != 0
    assert "sourceRevision" in (proc.stdout + proc.stderr)


def test_verify_local_candidate_is_distinct_from_committed_currentness(tmp_path):
    out, _ = generate_report(tmp_path)

    candidate = run_report("verify-local-candidate", out)
    assert candidate.returncode == 0
    assert "evidence-local-candidate=PASS" in candidate.stdout

    committed = run_report("verify-local", out)
    assert committed.returncode != 0
    assert "canonicalEvidencePath" in (committed.stdout + committed.stderr)
