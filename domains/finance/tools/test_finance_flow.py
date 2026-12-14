import asyncio
import json
import sys
from pathlib import Path
from unittest import TestCase

import finance_agent_mcp
from finance_flow_mcp import Commit, HoldoutQuery, Query
from pydantic import ValidationError


class FlowTests(TestCase):
    def test_holdout_is_typed_and_has_no_effect_declaration(self):
        valid = dict(experiment="a" * 64, trainBeforeMs=100, endExclusiveMs=300)
        assert HoldoutQuery(**valid).folds == 3
        for bad in (
            dict(trainBeforeMs=True),
            dict(folds=False),
            dict(endExclusiveMs=99),
            dict(allowedEffects=["RESEARCH_PG"]),
            dict(folds=0),
        ):
            with self.assertRaises(ValidationError):
                HoldoutQuery(**(valid | bad))

    def test_control_is_not_an_order(self):
        for c in (
            {"cycles": True},
            {"orders": []},
            {"intervalSec": 0},
            {"leadMs": 0},
            {"depthFraction": "NaN"},
        ):
            with self.assertRaises(ValidationError):
                Query(config=c)
        with self.assertRaises(ValidationError):
            Query(goal="RECOVER")
        with self.assertRaises(ValidationError):
            Query(allowedEffects=["PUBLIC_CAPTURE", "PUBLIC_CAPTURE"])
        with self.assertRaises(ValidationError):
            Commit(
                experiment="b" * 64,
                expected="a" * 64,
                allowedEffects=["RESEARCH_PG"],
                action="START",
                config={},
            )

    def test_discoverable(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
        try:
            from finance_erased import dispatch
        finally:
            sys.path.pop(0)

        def run(x):
            return asyncio.run(dispatch(finance_agent_mcp.server, x))

        d = run({})
        continuity = run(dict(tool=d["continuityEntry"]))
        assert "finance_print_continuity" not in json.dumps(continuity)
        assert all(
            k in json.dumps(continuity) for k in ("recovery", "start_ns", "end_ns", "missingIds")
        )
        residual = run(dict(tool=d["residualEntry"]))
        assert "finance_flow" not in json.dumps(residual) and "opportunity" in json.dumps(residual)
        holdout = run(dict(tool=d["holdoutEntry"]))
        assert "finance_flow" not in json.dumps(holdout)
        for key in ("trainBeforeMs", "endExclusiveMs", "foldNetUSDT", "completeNetUSDT"):
            assert key in json.dumps(holdout)
        schema = run(dict(tool=d["flowEntry"]))
        assert "finance_flow" not in json.dumps(schema)
        for name in (
            "cycles",
            "minPressureBps",
            "alphaPpm",
            "rotationMinutes",
            "probeRounds",
            "probeRoutes",
            "minFillBps",
            "missPenaltyBps",
            "maxAdverseBps",
            "holdsMs",
            "minSamples",
            "makerFee",
            "queueBps",
            "moveWeight",
            "PUBLIC_CAPTURE",
            "RESEARCH_PG",
        ):
            assert name in json.dumps(schema["inputSchema"])

        from finance_flow_mcp import Resume
        from jsonschema import Draft202012Validator

        resume = Resume.model_validate(
            dict(
                tool="finance_flow",
                args=dict(query=dict(goal="RECOVER", experiment="a" * 64)),
                effects=["READ"],
            )
        )
        Draft202012Validator(schema["inputSchema"]).validate(resume.model_dump(mode="json")["args"])
