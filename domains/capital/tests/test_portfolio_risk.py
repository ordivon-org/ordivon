import json
import math
import tempfile
import unittest
from fractions import Fraction
from itertools import product
from pathlib import Path

from ordivon_capital.risk.portfolio_risk import (
    PortfolioRiskError,
    analyze_dependence,
    build_exposure_ledger,
    build_factor_observatory,
    build_portfolio_risk_report,
    completed_log_returns,
    evaluate_risk_budget,
    historical_expected_shortfall,
    load_registered_risk_budget,
    validate_dependence_model,
)
from ordivon_capital.risk.tail_report import build_tail_risk_report


class PortfolioRiskTests(unittest.TestCase):
    def test_exposure_ledger_separates_gross_net_and_overlapping_factor_exposure(self):
        ledger = build_exposure_ledger(
            equity_usd="100",
            available_equity_usd="40",
            initial_margin_usd="25",
            maintenance_margin_usd="5",
            positions=[
                {
                    "instrumentId": "A",
                    "signedNotionalUsd": "150",
                    "factorLoadings": {"tech": "1", "semiconductor": "0.8"},
                },
                {
                    "instrumentId": "B",
                    "signedNotionalUsd": "-50",
                    "factorLoadings": {"tech": "0.5"},
                },
            ],
        )
        self.assertEqual(ledger["grossNotionalUsd"], "200.000000")
        self.assertEqual(ledger["netNotionalUsd"], "100.000000")
        self.assertEqual(ledger["grossToEquity"], "2.000000")
        self.assertEqual(ledger["largestPositionGrossShare"], "0.750000")
        factors = {x["factor"]: x["signedExposureUsd"] for x in ledger["factorExposure"]}
        self.assertEqual(factors["tech"], "125.000000")
        self.assertEqual(factors["semiconductor"], "120.000000")

    def test_exposure_ledger_preserves_micro_notional_after_large_cancellation(self):
        # Real-source counterexample to the default 28-digit Decimal context:
        # 1e20 + 1e-10 - 1e20 used to return zero, discarding exposure.
        ledger = build_exposure_ledger(
            equity_usd="1e20",
            available_equity_usd="0",
            positions=[
                {"instrumentId": "A", "signedNotionalUsd": "1e20",
                 "factorLoadings": {"EXACT": "1"}},
                {"instrumentId": "B", "signedNotionalUsd": "1e-10",
                 "factorLoadings": {"EXACT": "1"}},
                {"instrumentId": "C", "signedNotionalUsd": "-1e20",
                 "factorLoadings": {"EXACT": "1"}},
            ],
        )
        self.assertEqual(ledger["netNotionalUsd"], "0.0000000001")
        self.assertEqual(ledger["grossNotionalUsd"], "200000000000000000000.0000000001")
        self.assertEqual(ledger["factorExposure"][0]["signedExposureUsd"], "0.0000000001")

    def test_exposure_ledger_factor_product_is_exact_above_default_decimal_precision(self):
        # A 38-digit source product was silently rounded to 28 significant
        # digits by Decimal's ambient context.
        ledger = build_exposure_ledger(
            equity_usd="100",
            available_equity_usd="0",
            positions=[{
                "instrumentId": "A",
                "signedNotionalUsd": "1.234567890123456789",
                "factorLoadings": {"LONG_FACTOR": "9.876543210987654321"},
            }],
        )
        self.assertEqual(
            ledger["factorExposure"][0]["signedExposureUsd"],
            "12.193263113702179522374638011112635269",
        )

    def test_exposure_ledger_formats_large_finite_notionals_without_context_error(self):
        # Decimal.quantize previously raised InvalidOperation for this valid
        # 23-digit notional solely because display requested six places.
        ledger = build_exposure_ledger(
            equity_usd="1e22",
            available_equity_usd="0",
            positions=[{"instrumentId": "A", "signedNotionalUsd": "1e22"},
                       {"instrumentId": "B", "signedNotionalUsd": "-1e22"}],
        )
        self.assertEqual(ledger["netNotionalUsd"], "0.000000")
        self.assertEqual(ledger["grossNotionalUsd"], "20000000000000000000000.000000")
        self.assertEqual(ledger["grossToEquity"], "2.000000")

    def test_completed_log_returns_rejects_unsorted_prices(self):
        with self.assertRaises(PortfolioRiskError):
            completed_log_returns(
                instrument_id="X",
                observations=[
                    {"observedAtMs": 2, "close": "100"},
                    {"observedAtMs": 1, "close": "101"},
                ],
            )

    def test_dependence_reports_beta_instability_instead_of_one_static_ratio(self):
        base = {}
        proxy = {}
        # First half positively linked; second half flips proxy sign.
        for i in range(1, 81):
            x = 0.01 * math.sin(i / 3)
            y = x / 2 if i <= 40 else -x / 2
            base[i] = x
            proxy[i] = y
        out = analyze_dependence(
            base_instrument_id="A",
            base_returns=base,
            proxy_instrument_id="B",
            proxy_returns=proxy,
            short_window=20,
            medium_window=60,
            rolling_window=20,
        )
        self.assertIn("ROLLING_BETA_SIGN_CHANGE", out["structuralWarnings"])

    def test_dependence_output_has_no_unvalidated_local_classifier(self):
        base = {i: 0.01 * math.sin(i / 4) for i in range(1, 90)}
        proxy = {i: 0.008 * math.sin(i / 4 + 0.02) for i in range(1, 90)}
        out = analyze_dependence(
            base_instrument_id="A",
            base_returns=base,
            proxy_instrument_id="B",
            proxy_returns=proxy,
        )
        self.assertEqual(out["componentId"], "portfolio-dependence-analysis")
        self.assertNotIn("standing", out)
        self.assertNotIn("stabilityPolicy", out)


    def test_dependence_walk_forward_validation_uses_oot_and_challenger(self):
        base = {i: 0.002 + 1.5 * (0.001 * math.sin(i / 3)) for i in range(1, 121)}
        proxy = {i: 0.001 * math.sin(i / 3) for i in range(1, 121)}
        out = validate_dependence_model(
            base_instrument_id="A",
            base_returns=base,
            proxy_instrument_id="B",
            proxy_returns=proxy,
            n_splits=5,
        )
        self.assertEqual(out["validationMethod"], "SCIKIT_LEARN_WALK_FORWARD_TIME_SERIES_SPLIT")
        self.assertEqual(len(out["folds"]), 5)
        self.assertEqual(out["primaryEstimator"], "sklearn.linear_model.LinearRegression")
        self.assertEqual(out["challengerEstimator"], "sklearn.linear_model.HuberRegressor")
        for fold in out["folds"]:
            self.assertLess(fold["trainEndObservedAtMs"], fold["testStartObservedAtMs"])
        self.assertAlmostEqual(float(out["summary"]["primaryBeta"]["median"]), 1.5, places=3)

    def test_dependence_validation_rejects_too_little_history(self):
        with self.assertRaises(PortfolioRiskError):
            validate_dependence_model(
                base_instrument_id="A",
                base_returns={i: i / 1000 for i in range(20)},
                proxy_instrument_id="B",
                proxy_returns={i: i / 2000 for i in range(20)},
            )

    def test_historical_es_empirical_measure_laws(self):
        # Preserve all three historical regression inputs; extend with an
        # exhaustive size × loss-shape × confidence matrix.
        historical = [([0.01] * 19 + [-0.20], .95),
                      ([0.] * 18 + [-1., -2., -10.], .9), ([-.1] * 20, .975)]
        matrix = (([shape(i) for i in range(n)], q) for n, shape, q in product(
            (20, 21, 32), (lambda i: -2, lambda i: i % 3 - 1, lambda i: i - 10),
            (.5, .75, .875, .9375, .975)))
        for returns, q in (*historical, *matrix):
            with self.subTest(returns=returns, confidence=q):
                # Exact empirical CDF interval intersection, independently of
                # NumPy quantile, integer snapping, or tail slicing.
                losses = sorted(-Fraction(str(x)) for x in returns)
                cutoff = Fraction(str(q)) * len(losses)
                weights = [max(Fraction(0), min(1, i - cutoff))
                           for i in range(1, len(losses) + 1)]
                mass = sum(weights)
                var = losses[math.ceil(cutoff) - 1]
                es = sum(w * x for w, x in zip(weights, losses, strict=True)) / mass
                report = historical_expected_shortfall(returns, confidence=q)
                self.assertEqual(report["componentId"], "historical-expected-shortfall")
                self.assertEqual(report["method"], "EMPIRICAL_QUANTILE_INTEGRATED_TAIL")
                self.assertEqual(report["tailObservationCount"], sum(w > 0 for w in weights))
                self.assertEqual(report["effectiveTailObservationWeight"], format(float(mass), ".12g"))
                for field, expected in (("valueAtRiskLossFraction", var), ("expectedShortfallLossFraction", es)):
                    actual = report[field] if expected else report[field].lstrip("-")
                    self.assertEqual(actual, format(float(expected), ".8f"))
                self.assertGreaterEqual(es, var)
                self.assertFalse(report["liquidityHorizonScalingApplied"])
                self.assertFalse(report["regulatoryCapitalCalculation"])
                self.assertEqual(report, historical_expected_shortfall(returns[::-1], confidence=q))

    def test_factor_observatory_allows_multiple_proxies_per_factor_but_rejects_duplicate_pair(self):
        base = {i: 0.001 * math.sin(i / 5) for i in range(1, 70)}
        proxy_b = {i: 0.0008 * math.sin(i / 5) for i in range(1, 70)}
        proxy_c = {i: 0.0006 * math.sin(i / 5 + 0.1) for i in range(1, 70)}
        out = build_factor_observatory(
            base_instrument_id="A",
            base_returns=base,
            factor_proxies=[
                {"factor": "tech", "instrumentId": "B", "returns": proxy_b},
                {"factor": "tech", "instrumentId": "C", "returns": proxy_c},
            ],
        )
        self.assertEqual(out["factorCount"], 1)
        self.assertEqual(out["factorProxyCount"], 2)
        self.assertEqual(out["factors"][0]["proxyCount"], 2)

        with self.assertRaises(PortfolioRiskError):
            build_factor_observatory(
                base_instrument_id="A",
                base_returns=base,
                factor_proxies=[
                    {"factor": "tech", "instrumentId": "B", "returns": proxy_b},
                    {"factor": "tech", "instrumentId": "B", "returns": proxy_b},
                ],
            )

    def test_registered_risk_budget_defaults_to_owner_unset_without_inference(self):
        out = load_registered_risk_budget()
        self.assertEqual(out["standing"], "UNSET")
        self.assertEqual(out["owner"], "OWNER_PRINCIPAL")
        self.assertTrue(all(value is None for value in out["limits"].values()))

    def test_registered_risk_budget_rejects_active_missing_owner_limit(self):
        doc = {
            "schemaVersion": 2,
            "kind": "ordivon.capital.risk.portfolio-risk-budget-registration",
            "standing": "ACTIVE",
            "owner": "OWNER_PRINCIPAL",
            "limits": {
                "maxGrossToEquity": "2",
                "maxLargestPositionGrossShare": "0.5",
                "minAvailableEquityRatio": "0.2",
                "shockMagnitudePct": "10",
                "maxEquityLossPctAtShock": None,
            },
        }
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "budget.json"
            path.write_text(json.dumps(doc))
            with self.assertRaises(PortfolioRiskError):
                load_registered_risk_budget(path)

    def test_risk_budget_is_incomplete_not_inferred_when_inputs_missing(self):
        ledger = build_exposure_ledger(
            equity_usd="100",
            available_equity_usd="50",
            positions=[{"instrumentId": "A", "signedNotionalUsd": "100"}],
        )
        out = evaluate_risk_budget(exposure_ledger=ledger, budget={"maxGrossToEquity": "2"})
        self.assertEqual(out["standing"], "INCOMPLETE")

    def test_risk_budget_reports_named_breaches_without_recommending_trade(self):
        ledger = build_exposure_ledger(
            equity_usd="100",
            available_equity_usd="20",
            positions=[{"instrumentId": "A", "signedNotionalUsd": "300"}],
        )
        out = evaluate_risk_budget(
            exposure_ledger=ledger,
            budget={
                "maxGrossToEquity": "2",
                "maxLargestPositionGrossShare": "0.8",
                "minAvailableEquityRatio": "0.3",
                "shockMagnitudePct": "10",
                "maxEquityLossPctAtShock": "20",
            },
        )
        self.assertEqual(out["standing"], "BREACHED")
        self.assertEqual(
            set(out["breachedChecks"]),
            {
                "MAX_GROSS_TO_EQUITY",
                "MAX_LARGEST_POSITION_GROSS_SHARE",
                "MIN_AVAILABLE_EQUITY_RATIO",
                "MAX_EQUITY_LOSS_AT_NAMED_SHOCK",
            },
        )

    def test_risk_report_composes_without_allocation_fields(self):
        ledger = build_exposure_ledger(
            equity_usd="100",
            available_equity_usd="100",
            positions=[],
        )
        monitoring = {"componentId": "dependence-model-monitoring", "kind": "test-monitoring"}
        tail = {"componentId": "tail-risk-report", "kind": "test-tail"}
        out = build_portfolio_risk_report(exposure_ledger=ledger, model_monitoring=monitoring, tail_risk_report=tail)
        self.assertEqual(out["kind"], "ordivon.capital.risk.portfolio-risk-report")
        self.assertNotIn("allocationProduced", out)
        self.assertEqual(out["nodes"]["modelMonitoring"], monitoring)
        self.assertEqual(out["nodes"]["tailRisk"], tail)
        self.assertEqual(out["nodes"]["riskBudgetRegistration"]["standing"], "UNSET")
        self.assertEqual(out["nodes"]["riskLimitEvaluation"]["standing"], "INCOMPLETE")
        self.assertEqual(
            set(out["nodes"]["riskLimitEvaluation"]["missingBudgetInputs"]),
            {
                "maxGrossToEquity",
                "maxLargestPositionGrossShare",
                "minAvailableEquityRatio",
                "shockMagnitudePct",
                "maxEquityLossPctAtShock",
            },
        )


if __name__ == "__main__":
    unittest.main()

def test_risk_owned_tail_report_preserves_sample_and_horizon_metadata():
    returns = [0.01] * 39 + [-0.20]
    out = build_tail_risk_report(
        [{
            "seriesId": "A",
            "returns": returns,
            "returnHorizon": "1D_LOG_RETURN",
            "sampleLabel": "TEST_SAMPLE",
            "liquidityHorizonDays": 10,
        }],
        confidence=0.975,
    )
    row = out["series"][0]
    assert row["returnHorizon"] == "1D_LOG_RETURN"
    assert row["liquidityHorizonDays"] == 10
    assert out["liquidityHorizonScalingApplied"] is False
    assert float(row["calculation"]["expectedShortfallLossFraction"]) >= float(
        row["calculation"]["valueAtRiskLossFraction"]
    )
