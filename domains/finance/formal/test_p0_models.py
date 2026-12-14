"""Existing Finance P0 model checks, collected explicitly by the Finance owner."""

import json
import os
import runpy
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

FORMAL = Path(__file__).resolve().parent
FINANCE = FORMAL.parent

EXPECTED = {
    "StrategyOracleR1": "sat unsat unsat unsat sat sat unsat",
    "SignalExecutionR1": "sat unsat unsat unsat sat sat",
    "FinanceFreezeR1": "sat unsat unsat unsat sat",
    "FinanceExperimentR1": "sat sat unsat unsat unsat unsat unsat sat sat sat",
    "FinanceConservationR1": "sat unsat unsat unsat unsat sat unsat sat unsat unsat sat unsat",
    "StoppingCausalityR1": "unsat unsat unsat sat sat",
    "FlowHoldoutR1": "unsat unsat sat sat",
    "FinanceNextR1": "unsat sat sat unsat sat unsat",
    "LinearPerpetualUniverseR1": "unsat unsat sat unsat",
    "OpportunityReceiptR1": "sat unsat unsat unsat sat unsat unsat",
}


@pytest.fixture(scope="module")
def z3() -> Path:
    # Verus also ships a z3. Even mise which --tool may fall back to it
    # when the selected release is missing. Check the actual installation.
    formal = FINANCE.parents[1] / "tools/formal"
    manifest = formal / "mise.toml"
    provider = "pypi:z3-solver"
    pin = tomllib.loads(manifest.read_text())["tools"][provider]
    mise = ["mise", "-C", formal]
    (release,) = json.loads(subprocess.check_output([*mise, "ls", "--current", "--json", provider]))
    assert release["source"]["path"] == str(manifest)
    assert release["installed"] and release["active"]
    assert release["version"] == release["requested_version"] == pin
    root = Path(release["install_path"]).resolve(strict=True)
    tool = subprocess.check_output([*mise, "which", "--tool", f"{provider}@{pin}", "z3"], text=True)
    binary = Path(tool.strip()).resolve(strict=True)
    assert binary.is_relative_to(root) and binary.samefile(root / "bin/z3")
    return binary


@pytest.mark.parametrize("model", EXPECTED)
def test_paper_obligations(model, z3):
    output = subprocess.check_output([z3, "-smt2", FORMAL / f"{model}.smt2"], text=True)
    assert output.splitlines() == EXPECTED[model].split()


@pytest.mark.parametrize(
    "name",
    (
        "flow-window",
        "flow-wake",
        "print-continuity",
        "joint-execution",
        "market-regime",
        "sequential-allocation",
        "optimal-stopping",
        "execution-routing",
        "flow-exit",
        "passive-queue",
        "coverage-rotation",
        "conditional-edge",
        "adaptive-paper",
        "flow-lifecycle",
        "flow-program",
        "flow-credibility",
        "strategy-program",
        "signal-admission",
        "finance-goal",
        "registration-model",
    ),
)
def test_python_refinement(name, z3, monkeypatch):
    script = FINANCE / "scripts" / f"verify-{name}.py"
    monkeypatch.setenv("PATH", str(z3.parent), prepend=os.pathsep)
    assert z3.samefile(shutil.which("z3"))
    monkeypatch.setattr(sys, "argv", [str(script)])
    # Preserve each script's own counterexample checks. A no-op script must
    # not pass: observe real solver calls, never simulate the solver result.
    with patch.object(subprocess, "run", wraps=subprocess.run) as commands:
        runpy.run_path(str(script), run_name="__main__")
    assert any(
        call.args[0] == ["z3", "-in", "-smt2"] and "(check-sat)" in call.kwargs["input"]
        for call in commands.call_args_list
    )
