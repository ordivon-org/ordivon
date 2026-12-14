"""Economic behavior at the existing agent CLI, plus exact reserve invariants."""

import json
import os
import subprocess
import sys
from itertools import product
from pathlib import Path

import pytest

from ordivon_capital.applications.goal_funded_contribution import plan_goal_funded_contribution
from ordivon_capital.portfolio.strategic_contribution import AllocationPolicyError

ROOT = Path(__file__).resolve().parents[1]


def example():
    return json.loads((ROOT / "examples/goal_funded_contribution_r1.json").read_text())


def test_actual_cli_caps_contribution_without_consuming_future_liability_cash():
    raw = example()
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/strategic_contribution_brief.py")],
        input=json.dumps(raw), text=True, capture_output=True,
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, check=True,
    )
    out = json.loads(result.stdout)
    assert out == plan_goal_funded_contribution(raw)
    assert out["standing"] == "CONTRIBUTION_CAPPED"
    assert out["projectedContributionMinor"] == 10000
    assert out["allocationPlan"]["cashAfterMinor"] == 40000
    assert out["liquidityReserve"]["outsideHorizonObligationsMinor"] == 80000
    assert out["executionAuthorized"] is False


def test_overdue_and_inclusive_horizon_are_protected_and_shortfall_visible():
    raw = example()
    raw["cashMinor"] = 30000
    raw["obligations"][0]["dueDate"] = "2026-11-23"
    raw["obligations"][1].update(dueDate=raw["reserveThroughDate"], amountMinor=100)
    out = plan_goal_funded_contribution(raw)
    assert out["standing"] == "RESERVE_SHORTFALL"
    assert out["allocationPlan"] is None
    assert out["projectedContributionMinor"] == 0
    assert out["liquidityReserve"]["overdueMinor"] == 30000
    assert out["liquidityReserve"]["reserveShortfallMinor"] == 10100


def assert_reserve_refinement(raw, *, exhaustive=False):
    # Refine PortfolioLiabilityReserve.lean against independently classified
    # calendar obligations and a maximal feasible contribution, not a fixed
    # historical reserve amount or an implementation-internal helper.
    cash = raw["cashMinor"]
    desired = raw["contributionMinor"]
    rows = raw["obligations"]
    included = [r for r in rows if r["dueDate"] <= raw["reserveThroughDate"]]
    outside = [r for r in rows if r["dueDate"] > raw["reserveThroughDate"]]
    required = raw["emergencyReserveMinor"] + sum(r["amountMinor"] for r in included)
    result = plan_goal_funded_contribution(raw)
    reserve = result["liquidityReserve"]
    amount = result["projectedContributionMinor"]

    assert reserve["requiredReserveMinor"] == required
    assert reserve["includedObligationIds"] == sorted(r["id"] for r in included)
    assert reserve["outsideHorizonObligationIds"] == sorted(r["id"] for r in outside)
    assert reserve["obligationsThroughHorizonMinor"] == sum(r["amountMinor"] for r in included)
    assert reserve["outsideHorizonObligationsMinor"] == sum(r["amountMinor"] for r in outside)
    assert reserve["overdueMinor"] == sum(
        r["amountMinor"] for r in included if r["dueDate"] < raw["asOfDate"]
    )
    assert reserve["reserveShortfallMinor"] - reserve["availableForContributionMinor"] == required - cash
    assert reserve["reserveShortfallMinor"] >= 0
    assert reserve["availableForContributionMinor"] >= 0
    assert reserve["reserveShortfallMinor"] * reserve["availableForContributionMinor"] == 0
    assert 0 <= amount <= desired
    assert result["unallocatedRequestedContributionMinor"] + amount == desired
    assert result["executionAuthorized"] is False
    if cash < required:
        assert amount == 0
        assert result["allocationPlan"] is None
        assert result["standing"] == "RESERVE_SHORTFALL"
    else:
        assert cash - amount >= required
        assert amount == desired or cash - amount == required
        assert sum(result["allocationPlan"]["allocationsMinor"].values()) == amount
        assert result["allocationPlan"]["cashAfterMinor"] == cash - amount
        assert result["standing"] == (
            "CONTRIBUTION_CAPPED" if amount < desired else "READ_ONLY_PROJECTION"
        )
    if exhaustive:
        # Independent finite optimization oracle: enumerate feasible choices.
        feasible = [x for x in range(desired + 1) if x + required <= cash]
        assert amount == max(feasible, default=0)
    return result


def test_finite_reserve_model_refines_lean_laws_and_native_allocation():
    raw = example()
    dates = ("2026-11-23", "2026-11-24", "2027-11-24", "2027-11-25")
    for d1, d2, a1, a2, emergency, cash, desired in product(
        dates, dates, (0, 2), (0, 2), (0, 1), range(7), range(5)
    ):
        raw.update(
            cashMinor=cash, contributionMinor=desired, emergencyReserveMinor=emergency,
            obligations=[
                {"id": "a", "dueDate": d1, "amountMinor": a1},
                {"id": "b", "dueDate": d2, "amountMinor": a2},
            ],
        )
        observed = assert_reserve_refinement(raw, exhaustive=True)
        reversed_raw = {**raw, "obligations": list(reversed(raw["obligations"]))}
        assert plan_goal_funded_contribution(reversed_raw) == observed

    # Retain the former boundary corpus as witnesses, not as separate test laws.
    for cash, desired in product((0, 39999, 40000, 40001, 60000, 90000), (0, 1, 20000, 50000)):
        raw = example()
        raw.update(cashMinor=cash, contributionMinor=desired)
        assert_reserve_refinement(raw)


@pytest.mark.parametrize("mutation", [
    lambda x: x.update(asOfDate="2028-01-01"),
    lambda x: x.update(reserveThroughDate="20271124"),
    lambda x: x.update(emergencyReserveMinor=True),
    lambda x: x["obligations"].append(x["obligations"][0]),
    lambda x: x["obligations"][0].update(amountMinor=-1),
    lambda x: x["obligations"][0].update(dueDate="2027-02-29"),
    lambda x: x["obligations"][0].update(amountMinor=2**63-1),
    lambda x: x.update(currency="EUR"),
    lambda x: x.update(projectedIncomeMinor=100000),
])
def test_bad_or_unmodeled_inputs_do_not_produce_projection(mutation):
    raw = example()
    mutation(raw)
    with pytest.raises(AllocationPolicyError):
        plan_goal_funded_contribution(raw)
