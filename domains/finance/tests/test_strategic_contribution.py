"""Read-only contribution-first investment consumer and integer conservation laws."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from fractions import Fraction
from itertools import combinations, product
from pathlib import Path

import pytest

from ordivon_capital.portfolio.strategic_contribution import (
    AllocationPolicyError,
    plan_strategic_contribution,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/strategic_contribution_r1.json"


def request() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def run_cli(raw: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/strategic_contribution_brief.py")],
        input=raw,
        text=True,
        capture_output=True,
        cwd=ROOT,
        env=env,
        check=False,
    )


def test_existing_portfolio_is_not_sold_to_chase_target_weights() -> None:
    result = plan_strategic_contribution(request())
    assert result["kind"] == "ordivon.finance.portfolio.strategic-contribution-plan"
    assert result["allocationsMinor"] == {"BOND_CORE": 10000, "INDEX_CORE": 0}
    assert result["projectedHoldingsMinor"] == {"BOND_CORE": 30000, "INDEX_CORE": 80000}
    assert result["cashAfterMinor"] == 40000
    assert result["protectedReserveMinor"] == 30000
    assert result["executionAuthorized"] is False
    assert result["riskStanding"] == "NOT_EVALUATED"
    assert result["dataStanding"] == "CALLER_SUPPLIED_UNATTESTED"


def _exact_allocation(amount: int, holdings: dict[str, int], weights: dict[str, int]) -> dict[str, int]:
    if amount == 0:
        return dict.fromkeys(holdings, 0)
    total = sum(holdings.values()) + amount
    gaps = {
        k: max(Fraction(0), Fraction(total * weights[k], 10000) - holdings[k])
        for k in holdings
    }
    denominator = sum(gaps.values())
    assert denominator >= amount > 0
    quota = {k: amount * gap / denominator for k, gap in gaps.items()}
    lower = {k: q.numerator // q.denominator for k, q in quota.items()}
    remaining = amount - sum(lower.values())
    # Reuse the conservation and remainder-bound obligations of
    # PortfolioApportionmentGeneral.lean; independently enumerate feasible
    # quota increments, rather than reproducing the production sort.
    assert 0 <= remaining < len(holdings)
    choices = combinations(sorted(k for k in quota if quota[k] != lower[k]), remaining)
    selected = min(
        choices,
        key=lambda keys: (-sum(quota[k] - lower[k] for k in keys), keys),
    )
    return {k: lower[k] + (k in selected) for k in holdings}


def _assert_allocation_refinement(
    holdings: dict[str, int], weights: dict[str, int], amount: int
) -> None:
    source = request()
    source.update(holdingsMinor=holdings, targetWeightsBps=weights, contributionMinor=amount)
    result = plan_strategic_contribution(source)
    allocated = result["allocationsMinor"]
    assert allocated == _exact_allocation(amount, holdings, weights)
    assert sum(allocated.values()) == amount
    assert all(type(x) is int and x >= 0 for x in allocated.values())
    assert result["projectedHoldingsMinor"] == {k: holdings[k] + allocated[k] for k in holdings}
    assert result["projectedInvestmentMinor"] == sum(holdings.values()) + amount
    assert result["cashAfterMinor"] == source["cashMinor"] - amount
    assert result["cashAfterMinor"] >= source["protectedReserveMinor"]
    source["holdingsMinor"] = dict(reversed(list(holdings.items())))
    source["targetWeightsBps"] = dict(reversed(list(weights.items())))
    assert plan_strategic_contribution(source) == result


def test_exact_apportionment_refines_quota_laws() -> None:
    weights_by_size = (
        ((10000,),),
        ((0, 10000), (5000, 5000), (6000, 4000), (10000, 0)),
        ((2500, 2500, 5000), (3333, 3333, 3334), (0, 5000, 5000)),
        ((2500, 2500, 2500, 2500), (0, 5000, 2500, 2500), (1000, 2000, 3000, 4000)),
    )
    for size, weight_vectors in enumerate(weights_by_size, 1):
        keys = tuple("ABCD"[:size])
        for weights, balances, amount in product(
            weight_vectors, product((0, 1, 3, 6), repeat=size), (0, 1, 2, 3, 5)
        ):
            _assert_allocation_refinement(
                dict(zip(keys, balances, strict=True)),
                dict(zip(keys, weights, strict=True)),
                amount,
            )
    for amount, balances in product(
        (0, 1, 2, 99, 101, 10001, 19999),
        ((60000, 40000), (100000, 0), (0, 0), (33333, 66667)),
    ):
        _assert_allocation_refinement(
            dict(zip(("INDEX_CORE", "BOND_CORE"), balances, strict=True)),
            {"INDEX_CORE": 6000, "BOND_CORE": 4000},
            amount,
        )
    _assert_allocation_refinement(
        {"BOND_CORE": 0, "INDEX_CORE": 0}, {"BOND_CORE": 5000, "INDEX_CORE": 5000}, 1
    )


def test_native_consumer_breaks_equal_deficit_ties_by_asset_id() -> None:
    """A fourth overweight asset makes the three-way 1-cent tie attainable."""
    source = request()
    source.update(
        cashMinor=3,
        protectedReserveMinor=2,
        contributionMinor=1,
        holdingsMinor={"ASSET_A": 0, "ASSET_B": 0, "ASSET_C": 0, "ASSET_D": 3},
        targetWeightsBps={
            "ASSET_A": 2500, "ASSET_B": 2500, "ASSET_C": 2500, "ASSET_D": 2500
        },
    )
    projection = plan_strategic_contribution(source)
    assert projection["allocationsMinor"] == {
        "ASSET_A": 1, "ASSET_B": 0, "ASSET_C": 0, "ASSET_D": 0
    }
    assert projection["cashAfterMinor"] == 2
    assert projection["executionAuthorized"] is False
    observed = run_cli(json.dumps(source))
    assert observed.returncode == 0, observed.stderr
    assert json.loads(observed.stdout) == projection


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d.update({"cashMinor": -1}),
        lambda d: d.update({"cashMinor": True}),
        lambda d: d.update({"cashMinor": 12.0}),
        lambda d: d.update({"contributionMinor": 20001}),
        lambda d: d.update({"protectedReserveMinor": 50001}),
        lambda d: d.update({"unrecognized": 1}),
        lambda d: d.update({"currency": "EUR"}),
        lambda d: d.update({"schemaVersion": True}),
        lambda d: d["holdingsMinor"].update({"OTHER": 1}),
        lambda d: d["holdingsMinor"].update({"INDEX_CORE": -1}),
        lambda d: d["targetWeightsBps"].update({"BOND_CORE": 9000}),
        lambda d: d["targetWeightsBps"].update({"INDEX_CORE": True}),
        lambda d: d["holdingsMinor"].update({"../unsafe": 0}),
    ],
)
def test_invalid_policy_cannot_produce_a_plan(mutation) -> None:
    source = request()
    mutation(source)
    with pytest.raises(AllocationPolicyError):
        plan_strategic_contribution(source)


def test_real_agent_cli_consumes_native_portfolio_lego() -> None:
    observed = run_cli(EXAMPLE.read_text(encoding="utf-8"))
    assert observed.returncode == 0, observed.stderr
    result = json.loads(observed.stdout)
    assert result["allocationsMinor"]["BOND_CORE"] == 10000
    assert result["contributionMinor"] == 10000
    assert result["executionAuthorized"] is False
    assert not any(key in result for key in ("orders", "broker", "credentials"))


@pytest.mark.parametrize(
    "raw",
    [
        '{"schemaVersion":1,"schemaVersion":2}',
        '{"schemaVersion":1,"cashMinor":NaN}',
        '{"schemaVersion":1,"cashMinor":Infinity}',
        'not-json',
    ],
)
def test_invalid_cli_never_emits_a_success_receipt(raw: str) -> None:
    observed = run_cli(raw)
    assert observed.returncode != 0
    assert observed.stdout == ""


def test_first_run_launcher_uses_pinned_stdlib_without_research_bootstrap() -> None:
    """New Agents must complete the read-only example without installing the research stack."""
    launcher = ROOT / "scripts/run-strategic-contribution-brief"
    observed = subprocess.run(
        [str(launcher)],
        input=EXAMPLE.read_text(encoding="utf-8"),
        text=True,
        capture_output=True,
        cwd=ROOT,
        env=dict(os.environ),
        timeout=25,
        check=False,
    )
    assert observed.returncode == 0, observed.stderr
    plan = json.loads(observed.stdout)
    assert plan["standing"] == "READ_ONLY_PROJECTION"
    assert plan["cashAfterMinor"] == 40000
    assert plan["executionAuthorized"] is False


def test_first_run_launcher_invokes_only_the_stdlib_entrypoint(tmp_path: Path) -> None:
    """Exercise the actual launcher with a minimal executable path and an argv witness."""
    launcher = ROOT / "scripts/run-strategic-contribution-brief"
    for name in ("bash", "dirname"):
        executable = shutil.which(name)
        assert executable is not None, name
        (tmp_path / name).symlink_to(executable)
    trace = tmp_path / "mise-argv.json"
    mise = tmp_path / "mise"
    mise.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['MISE_TRACE']).write_text(json.dumps(sys.argv[1:]))\n"
        "assert sys.argv[1:4] == ['exec', '--', 'python']\n"
        "os.execv(sys.executable, [sys.executable, '-S', *sys.argv[4:]])\n",
        encoding="utf-8",
    )
    mise.chmod(0o755)
    env = dict(os.environ, PATH=str(tmp_path), ORDIVON_CAPITAL_MISE=str(mise),
               MISE_TRACE=str(trace), PYTHONPATH="")
    observed = subprocess.run(
        [str(launcher)], input=EXAMPLE.read_text(encoding="utf-8"),
        text=True, capture_output=True, cwd=ROOT, env=env, timeout=25, check=False,
    )
    assert observed.returncode == 0, observed.stderr
    assert json.loads(trace.read_text()) == [
        "exec", "--", "python", str(ROOT / "scripts/strategic_contribution_brief.py")
    ]
    assert json.loads(observed.stdout) == plan_strategic_contribution(request())
