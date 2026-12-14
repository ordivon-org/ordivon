import asyncio
import json
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import finance_agent_mcp
from finance_goal_mcp import Plan, Query
from pydantic import ValidationError


class GoalTests(TestCase):
    def test_forbidden_and_contradictory_inputs(self):
        for extra in [
            dict(target="LIVE"),
            dict(allowedEffects=["DISPATCH"]),
            dict(closedDays=4),
            dict(allowedEffects=["RESEARCH_PG"] * 2),
        ]:
            with self.assertRaises(ValidationError):
                Query(**(dict(target="PAPER", hypothesis="REVERSAL_24H") | extra))
        with self.assertRaises(ValidationError):
            Query(target="PAPER")

    def test_erased_discovery_yields_a_legal_bound_call(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
        try:
            from finance_erased import ERASE, OPAQUE, dispatch
        finally:
            sys.path.pop(0)

        def run(data):
            return asyncio.run(dispatch(finance_agent_mcp.server, data))

        first = run({})
        recovery = run(dict(tool=OPAQUE["finance_next"]))
        shape = json.dumps(recovery)
        assert '"PAPER_IOC"' not in shape and '"OVERVIEW"' not in shape
        assert '"RECOVER"' in shape and '"EFFECTS"' in shape
        encoded = json.dumps(first)
        assert all(json.dumps(k) + ":" not in encoded for k in ERASE)
        assert "finance_lab_" not in encoded and "finance_goal" not in encoded
        eid = "a" * 64
        seed = dict(hypothesis="REVERSAL_24H", target="PAPER", allowedEffects=["RESEARCH_PG"])
        q = seed | dict(experiment=eid, closedDays=1)
        from ordivon_capital.research.paper_intent import intent

        data = dict(
            intent=intent(
                dict(
                    hypothesis=q["hypothesis"],
                    cut=86400000,
                    contract=dict(
                        configs={"QQQUSDT": dict(taker_fee="0.0004", lot="0.01", clip_lots=2)},
                        slippage="0.0002",
                    ),
                )
            ),
            target="PAPER",
            hypothesis=q["hypothesis"],
            experiment=eid,
            phase=None,
            state="OFFERED",
            step="PROPOSE",
            receipt=None,
            sequence=None,
            missingEffects=[],
            reasons=[],
            call=dict(
                tool="finance_lab_propose",
                args=dict(hypothesis=q["hypothesis"], expected_experiment=eid),
                effects=["RESEARCH_PG"],
            ),
            resume=dict(tool="finance_goal", args=dict(query=q), effects=["READ"]),
            snapshotDigest=None,
            modelDigest=None,
            validationSeal=None,
            testSeal=None,
            replayMatched=False,
            dataSource=None,
            paperStartMs=None,
            paperDays=0,
            nextObservationMs=None,
            ledgerDigest=None,
            financialWrites=False,
            submissionAllowed=False,
            automaticRetryAdmissible=False,
        )
        with patch("finance_goal_mcp.request", return_value=data) as req:
            decision = run(dict(tool=first["entry"], args=dict(query=seed)))["result"]
            assert req.call_count == 1 and req.call_args.args == ("goal",)
            assert decision["resume"]["tool"] == first["entry"]
            assert decision["call"]["tool"] in first["operations"]
            assert decision["readbacks"] == []
        archived = data | dict(
            phase="PAPER",
            sequence=4,
            receipt=eid,
            state="SATISFIED",
            step="SATISFIED",
            call=None,
            intent=None,
            replayMatched=True,
            independent=dict(
                matched=True,
                scope="FULL",
                windows=dict(validation=eid, historicalOOS=eid),
                digest=eid,
            ),
        )
        with patch("finance_goal_mcp.request", return_value=archived):
            state = run(dict(tool=first["entry"], args=dict(query=q)))["result"]
            assert {r["args"].get("window") for r in state["readbacks"]} == {
                None,
                "validation",
                "historicalOOS",
            }
            assert state["metricsTradesUnit"] == "NONZERO_QUANTITY_CHANGE"
            assert state["ledgerTradeCountUnit"] == "CLOSED_ROUND_TRIP"
        with self.assertRaises(ValidationError):
            Plan(**(archived | dict(readbacks=[], independent=None)))
        with self.assertRaises(ValidationError):
            Plan(**(archived | dict(readbacks=[], missingLedgers=["validation"])))
        data["readbacks"] = []
        with self.assertRaises(ValidationError):
            Plan(**(data | dict(call=data["call"] | dict(effects=[]))))
        with self.assertRaises(ValidationError):
            Plan(**(data | dict(state="SATISFIED", call=None, step="SATISFIED")))

    def test_schema_matches_enforced_query_constraints(self):
        import jsonschema

        schema = jsonschema.Draft202012Validator(Query.model_json_schema())
        for args in [
            {"target": "PAPER"},
            {"target": "PAPER", "hypothesis": None},
            {"target": "PAPER", "hypothesis": "DIRECTIONAL_V2", "closedDays": 2},
            {
                "target": "PAPER_LEDGER",
                "hypothesis": "DIRECTIONAL_V2",
                "allowedEffects": ["PUBLIC_READ", "PUBLIC_READ"],
            },
        ]:
            assert not schema.is_valid(args)
        assert schema.is_valid(dict(target="PAPER_LEDGER", experiment="1" * 64, closedDays=14))
        assert schema.is_valid(dict(target="PAPER", hypothesis="REVERSAL_24H"))

    def test_isolated_lab_does_not_report_the_host_timer(self):
        import finance_lab_mcp as lab

        with (
            patch.dict("os.environ", ORDIVON_RESEARCH_DSN="fake"),
            patch.object(lab.subprocess, "run") as run,
            patch.object(lab.subprocess, "check_output") as check,
        ):
            run.return_value.stdout = '{"hypothesis":"DIRECTIONAL_V2"}'
            check.return_value = "Result=success"
            result = lab.request("status")
            assert run.call_count == 1 and not check.called
            assert result.get("forwardTimerActive") is None

    def test_direct_unavailable_windows_are_typed_and_read_only(self):
        from unittest.mock import Mock

        from finance_opportunity_mcp import register_opportunities
        from jsonschema import Draft202012Validator
        from mcp.server.mcpserver import MCPServer

        eid = "3" * 64
        for reason, window, link in [
            ("UNKNOWN_EXECUTION_EXPERIMENT", "executionPaper", None),
            ("UNKNOWN_EXPERIMENT", None, None),
            ("UNAVAILABLE_WINDOW", "forwardPaper", "finance_goal"),
            ("SYNC_OPPORTUNITIES_REQUIRED", "historicalOOS", "finance_lab_status"),
        ]:
            server = MCPServer("test")
            query = Mock(side_effect=ValueError(reason))
            register_opportunities(server, query)
            tool = "finance_opportunity_distribution"
            schema = next(
                t.output_schema for t in asyncio.run(server.list_tools()) if t.name == tool
            )
            with patch(
                "finance_lab_mcp.request",
                return_value=dict(experiment=eid, receipt="f" * 64, sequence=4, phase="PAPER"),
            ) as inspect:
                r = asyncio.run(server.call_tool(tool, dict(experiment=eid, window=window)))
            d = r.structured_content
            Draft202012Validator(schema).validate(d)
            assert d["state"] == "UNAVAILABLE" and d["reason"] == reason and d["experiment"] == eid
            assert query.call_count == 1 and d["financialWrites"] is False
            if link is None:
                assert d["resume"] is None and d["syncPreview"] is None
                assert not inspect.called and not d["automaticRetryAdmissible"]
                assert "ledgerDigest" not in d and "distribution" not in d
                continue
            assert d["resume"]["effects"] == ["READ"] and d["resume"]["tool"] == link
            assert "ledgerDigest" not in d and "distribution" not in d
            if window == "forwardPaper":
                assert d["syncPreview"] is None and not inspect.called
            else:
                inspect.assert_called_once_with("status", experiment=eid)
                assert d["syncPreview"] == dict(
                    tool="finance_opportunity_sync",
                    effects=["RESEARCH_PG"],
                    args=dict(experiment=eid, expected="f" * 64),
                )
