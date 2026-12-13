import unittest
from unittest.mock import Mock, patch

from finance_next_mcp import Ask, Reply, register_next
from finance_tape_mcp import register_tape
from pydantic import ValidationError


class Server:
    def tool(self, **kwargs):
        def register(f):
            setattr(self, f.__name__, f)
            return f

        return register


class TestNext(unittest.TestCase):
    def test_query_algebra(self):
        for q in [
            {"goal": "DEPTH"},
            {"goal": "DEPTH", "symbol": "ABCUSDT", "seconds": 2},
            {"goal": "TRADES", "symbol": "ABCUSDT", "seconds": 301},
            {"goal": "RECOVER", "symbol": "ABCUSDT"},
            {"goal": "LIVE"},
        ]:
            with self.assertRaises(ValidationError):
                Ask(query=q)
        self.assertEqual(
            Ask.model_json_schema()["properties"]["query"]["discriminator"]["propertyName"], "goal"
        )

    def test_effects_only_describe_calls(self):
        server = Server()
        request = Mock(side_effect=ValueError("NO_SCREEN"))
        register_next(server, request)
        result = server.finance_next()
        self.assertFalse(result.financialWrites)
        self.assertEqual(result.result.reason, "NO_SCREEN")
        request.assert_called_once_with("next_market", goal="OVERVIEW", seconds=30)
        server.finance_next(Ask(query={"goal": "RECOVER"}).query)
        self.assertEqual(request.call_args.args, ("next_recovery",))
        request.side_effect = None
        request.return_value = dict(
            goal="TRADES",
            state="FOCUS_REQUIRED",
            symbol="ABCUSDT",
            screenDigest="a" * 64,
            reasons=["REQUEST_FOCUS_FIRST"],
            call=dict(
                tool="finance_universe_focus",
                effect="PUBLIC_CAPTURE",
                args={"symbol": "ABCUSDT", "minutes": 30},
            ),
        )
        reply = server.finance_next(Ask(query={"goal": "TRADES", "symbol": "ABCUSDT"}).query)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(reply.result.call.effect, "PUBLIC_CAPTURE")
        bad = reply.model_dump()
        bad["result"]["call"]["effect"] = "READ"
        with self.assertRaises(ValidationError):
            Reply(**bad)

    def test_tape_continuation_preserves_ns_and_id(self):
        server = Server()
        register_tape(server)
        data = dict(
            symbol="ABCUSDT",
            kind="trade",
            entries=[],
            digest="e" * 64,
            nextStartNs="1800000000000000001",
            nextAfterId=17,
            financialWrites=False,
        )
        with patch("finance_tape_mcp.request", return_value=data) as read:
            page = server.finance_tape_read(
                "ABCUSDT", "trade", "1800000000000000000", "1800000000000000011", 1
            )
            args = page.nextArgs.model_dump()
            self.assertEqual(args["start_ns"], data["nextStartNs"])
            self.assertEqual(args["after_id"], 17)
            self.assertEqual(args["end_ns"], "1800000000000000011")
            server.finance_tape_read(**args)
            read.assert_called_with("read", **args)
