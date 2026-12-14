import asyncio
import json
from unittest import TestCase
from unittest.mock import Mock

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError


class SignalTests(TestCase):
    def test_signal_calls_are_effect_and_subject_bound(self):
        from finance_signal_mcp import register_signal

        server = MCPServer("test")
        query = Mock()
        register_signal(server, query)
        eid = "a" * 64
        cfg = dict(
            symbol="UVXYUSDT",
            entry_ms=1000,
            exit_ms=6500,
            entry_limit="1",
            exit_limit="2",
            planned_risk_usdt="1",
            latency_ms=0,
            max_gap_ms=12,
            depth_fraction="1",
        )
        for patch in (dict(side="SHORT"), dict(quantity="100"), dict(latency_ms=True)):
            with self.assertRaises(Exception):
                asyncio.run(
                    server.call_tool("finance_signal", dict(experiment=eid, config=cfg | patch))
                )
            assert not query.called
        args = dict(experiment=eid, config=cfg, expected=eid, binding=eid)
        for effects in ([], ["RESEARCH_PG"], ["PUBLIC_CAPTURE"], ["RESEARCH_PG", "RESEARCH_PG"]):
            try:
                asyncio.run(
                    server.call_tool("finance_signal_register", args | dict(allowedEffects=effects))
                )
            except Exception:
                pass
            assert not query.called

    def test_agent_schema_and_program_counterexamples(self):
        from finance_goal_mcp import Query

        shape = json.dumps(Query.model_json_schema())
        assert "POSTFIX" in shape and "Z_ABOVE" in shape
        p = dict(
            version=1,
            rebalanceHours=6,
            conflict="FLAT",
            neutral="FLAT",
            long=[dict(op="BREAK_HIGH", hours=24)],
            short=[dict(op="BREAK_LOW", hours=24)],
        )
        assert Query(hypothesis="PROGRAM_V1", program=p, target="PAPER").program == p
        for corrupt in [
            p | dict(version=True),
            p | dict(extra=1),
            p | dict(short=[{"op": "AND"}]),
            p | dict(rebalanceHours="1"),
            None,
        ]:
            with self.assertRaises(ValidationError):
                Query(hypothesis="PROGRAM_V1", program=corrupt, target="PAPER")
        with self.assertRaises(ValidationError):
            Query(hypothesis="REVERSAL_24H", program=p, target="PAPER")
