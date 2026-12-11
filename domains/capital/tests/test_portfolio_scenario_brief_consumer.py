"""Real Agent CLI consumer: raw positions + thought laws + native what-if abilities.

The acceptance is a read-only portfolio brief, not a new trading framework.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples/portfolio_scenario_brief_r1.json"


def _run(document: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/portfolio_scenario_brief.py")],
        input=document,
        text=True,
        capture_output=True,
        cwd=ROOT,
        env=env,
        check=False,
    )


def test_agent_consumes_raw_thought_capability_into_actual_scenario_brief() -> None:
    result = _run(FIXTURE.read_text(encoding="utf-8"))
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output["kind"] == "ordivon.capital.portfolio.agent-scenario-brief"
    assert output["scenarioCount"] == 3
    assert output["exposureLedger"]["factorExposure"][0]["signedExposureUsd"] == "60.000000"
    assert output["riskReport"]["nodes"]["riskBudgetRegistration"]["standing"] == "UNSET"
    assert output["riskReport"]["nodes"]["riskLimitEvaluation"]["standing"] == "INCOMPLETE"
    rows = {row["scenarioId"]: row for row in output["counterfactualSet"]["scenarios"]}
    assert rows["reduce-quarter"]["deltas"]["grossNotionalUsd"] == "-30.000000"
    assert rows["reduce-quarter"]["shockProjection"]["afterEquityLossPctFirstOrder"] == "9.000000"
    assert rows["hedge-sector"]["hedgeMechanics"]["standing"] == (
        "TARGET_FACTOR_ABSOLUTE_EXPOSURE_REDUCED"
    )
    gates = {row["scenarioId"]: row for row in output["gateSet"]["gates"]}
    assert all(row["standing"] == "INCOMPLETE" for row in gates.values())
    assert all("RISK_BUDGET" in row["incompleteChecks"] for row in gates.values())
    assert output["executionAuthorized"] is False
    assert output["rankingProduced"] is False
    assert output["standing"] == "READ_ONLY_EVIDENCE_INCOMPLETE"
    assert not any(key in output for key in ("order", "orders", "brokerCredentials", "tradeSignal"))


@pytest.mark.parametrize(
    "mutate",
    (
        lambda d: d.update({"executionAuthorized": True}),
        lambda d: d.update({"brokerCredentials": "danger"}),
        lambda d: d.update({"scenarios": []}),
        lambda d: d["scenarios"].append(dict(d["scenarios"][0])),
        lambda d: d["positions"][0].update({"signedNotionalUsd": "NaN"}),
        lambda d: d["scenarios"][1].update({"sizingBasis": "SYSTEM_RECOMMENDED"}),
        lambda d: d.update({"equityUsd": "-1"}),
        lambda d: d.update({"scenarios": [42]}),
    ),
    ids=(
        "execution-flag",
        "credential",
        "empty-scenarios",
        "duplicate-scenario",
        "nonfinite",
        "unqualified-sizing",
        "negative-equity",
        "nonobject-scenario",
    ),
)
def test_bad_agent_inputs_fail_without_any_materialized_output(mutate) -> None:
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mutate(doc)
    result = _run(json.dumps(doc))
    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize(
    "raw",
    (
        '{"schemaVersion":1,"schemaVersion":2}',
        '{"schemaVersion":1,"positions":[{"instrumentId":"x","factorLoadings":{"a":1,"a":2}}]}',
        '{"schemaVersion":1,"equityUsd":NaN}',
        '{"schemaVersion":1,"equityUsd":Infinity}',
        "not-json",
    ),
)
def test_ambiguous_or_nonfinite_json_is_rejected_before_consumer(raw: str) -> None:
    result = _run(raw)
    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize("signed", ("-200", "-100", "100", "200"))
@pytest.mark.parametrize("fraction", ("0.25", "0.5", "0.75", "1"))
def test_bounded_derisk_algebra_is_a_consumed_mechanical_invariant(
    signed: str, fraction: str
) -> None:
    """Enumerate 16 actual source/ability interactions, no inferred alpha."""
    from decimal import Decimal

    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    doc["positions"][0]["signedNotionalUsd"] = signed
    doc["scenarios"] = [
        {
            "scenarioId": "derive",
            "action": "DE_RISK",
            "instrumentId": "SYNTHETIC-A",
            "reductionFraction": fraction,
        }
    ]
    result = _run(json.dumps(doc))
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    case = out["counterfactualSet"]["scenarios"][0]
    expected_reduction = -abs(Decimal(signed)) * Decimal(fraction)
    assert Decimal(case["deltas"]["grossNotionalUsd"]) == expected_reduction
    assert Decimal(case["projected"]["grossNotionalUsd"]) == (
        abs(Decimal(signed)) + expected_reduction
    )
    assert out["gateSet"]["gates"][0]["standing"] == "INCOMPLETE"
    assert out["executionAuthorized"] is False
    assert out["rankingProduced"] is False


@pytest.mark.provider_qualification
def test_installed_brief_runs_without_rust_toolchain(tmp_path: Path) -> None:
    """Exercise the actual launcher and locked sync; never sync the caller's environment."""
    import shutil

    project = tmp_path / "capital"
    project.mkdir()
    for name in ("scripts", "src", "config", "pyproject.toml", "uv.lock"):
        (project / name).symlink_to(ROOT / name)
    shutil.copyfile(ROOT / "mise.toml", project / "mise.toml")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "dirname", "mise", "python3", "uv"):
        binary = shutil.which(name)
        assert binary is not None, name
        (bin_dir / name).symlink_to(binary)
    env = dict(
        os.environ, PATH=str(bin_dir), ORDIVON_CAPITAL_MISE=str(bin_dir / "mise"),
        MISE_TRUSTED_CONFIG_PATHS=str(project), MISE_OFFLINE="1", UV_OFFLINE="1",
        UV_LINK_MODE="symlink", UV_PROJECT_ENVIRONMENT=str(project / ".venv"),
        PYTHONNOUSERSITE="1", PYTHONPATH="",
    )
    assert shutil.which("rustup", path=env["PATH"]) is None
    proc = subprocess.run([project / "scripts/run-portfolio-scenario-brief"],
                          input=FIXTURE.read_bytes(), capture_output=True, env=env, cwd=project)
    assert proc.returncode == 0, proc.stderr.decode()
    result = json.loads(proc.stdout)
    assert (result["scenarioCount"], result["standing"], result["executionAuthorized"]) == (
        3, "READ_ONLY_EVIDENCE_INCOMPLETE", False,
    )

    # The scoped exception must not widen the general capability launcher.
    generic = subprocess.run([project / "scripts/run-capability-python", "-c", "print('ran')"],
                             capture_output=True, env=env, cwd=project)
    assert generic.returncode != 0 and not generic.stdout
    assert b"rustup" in generic.stderr
