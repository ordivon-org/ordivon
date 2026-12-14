import unittest
from unittest.mock import Mock, patch

from finance_next_mcp import Ask, Reply, Summary, register_next
from finance_tape_mcp import register_tape
from jsonschema import Draft202012Validator
from pydantic import ValidationError
from test_finance_next import Server

OID = "bc438f6da395301eaa2e61a9d1e6df591717d5d82a9dbb4158e029491149e376"
REV = "b" * 64
SPEC = "791d74d7e1211ebff9423ae984ff35766affbd564d158879986fc43090c3970b"
SYMBOL = "BUSDT"


def inspect(**kwargs):
    return dict(tool="finance_next", effect="READ", args=dict(query=dict(goal="EFFECTS", **kwargs)))


def preview():
    return dict(
        goal="PAPER_IOC",
        state="PREVIEW",
        symbol=SYMBOL,
        screenDigest=REV,
        reasons=[],
        quote=dict(
            tickerMs=100,
            quoteMs=105,
            bid="100",
            ask="100.01",
            minQuantity="0.1",
            minimumTicketUSDT="10.001",
            tick="0.01",
            step="0.1",
        ),
        requestedEntryNotionalUSDT="10",
        call=dict(
            tool="finance_opportunity_register",
            effect="CAPTURE_AND_RESEARCH_PG",
            effects=["PUBLIC_CAPTURE", "RESEARCH_PG"],
            args=dict(
                symbol=SYMBOL,
                experiment="c" * 64,
                side="SHORT",
                quantity="0.1",
                entry_ms=500,
                exit_ms=1000,
                entry_limit="100",
                exit_limit="100.01",
                planned_risk_usdt="1",
            ),
        ),
        operation=dict(opportunity=OID, specDigest=SPEC, inspect=inspect(opportunity=OID)),
    )


def effects():
    return dict(
        goal="EFFECTS",
        revision=REV,
        nowMs=500,
        total=2,
        entries=[
            dict(
                opportunity=OID,
                specDigest=SPEC,
                symbol=SYMBOL,
                untilMs=700,
                phase="PENDING",
                ledger="UNOBSERVED",
                state="PENDING_RECHECK",
                nextAction="WAIT_FOR_SWEEP",
                receipt=None,
            ),
        ],
        nextPage=inspect(offset=1, limit=1, revision=REV),
        counts={"PENDING_RECHECK": 1, "CONFIRMED": 1},
        legacyActive=0,
        automaticRetryAdmissible=False,
    )


class TestEffects(unittest.TestCase):
    def test_preview_has_both_effects_and_exact_read_only_inspection(self):
        server = Server()
        request = Mock(return_value=preview())
        register_next(server, request)
        result = server.finance_next(Ask(query=dict(goal="PAPER_IOC", symbol=SYMBOL)).query)
        raw = result.model_dump(mode="json")
        Draft202012Validator(Reply.model_json_schema()).validate(raw)
        self.assertEqual(raw["result"]["call"]["effects"], ["PUBLIC_CAPTURE", "RESEARCH_PG"])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args, ("next_market",))
        request.side_effect = ValueError("PG_UNAVAILABLE")
        unavailable = server.finance_next(result.result.operation.inspect.args.query)
        request.assert_called_with(
            "next_recovery", goal="EFFECTS", opportunity=OID, limit=10, offset=0
        )
        self.assertEqual(unavailable.result.goal, "UNAVAILABLE")
        self.assertEqual(unavailable.result.reason, "PG_UNAVAILABLE")

    def test_scope_and_identity_cannot_drift(self):
        for kwargs in [
            {"effect": "READ"},
            {"effect": "RESEARCH_PG"},
            {"effects": ["RESEARCH_PG"]},
            {"effects": ["PUBLIC_CAPTURE", "PUBLIC_CAPTURE"]},
        ]:
            value = preview()
            value["call"].update(kwargs)
            with self.assertRaises(ValidationError):
                Reply(result=value)
        for read in [
            inspect(opportunity=REV),
            inspect(opportunity=OID) | dict(effect="PUBLIC_CAPTURE"),
            inspect() | dict(args=dict(query=dict(goal="RECOVER", opportunity=OID))),
        ]:
            value = preview()
            value["operation"]["inspect"] = read
            with self.assertRaises(ValidationError):
                Reply(result=value)

    def test_preview_cannot_misbind_proposed_terms(self):
        for change in (dict(symbol="CUSDT"), dict(quantity="0.2"), dict(exit_ms=3000)):
            value = preview()
            value["call"]["args"].update(change)
            with self.assertRaises(ValidationError):
                Reply(result=value)
        value = preview()
        value["operation"].update(opportunity=REV, inspect=inspect(opportunity=REV))
        with self.assertRaises(ValidationError):
            Reply(result=value)

    def test_effects_page_round_trip_has_no_write_continuation(self):
        server = Server()
        request = Mock(return_value=effects())
        register_next(server, request)
        args = Ask(query={"goal": "EFFECTS", "limit": 1})
        Draft202012Validator(Ask.model_json_schema()).validate(args.model_dump(mode="json"))
        page = server.finance_next(args.query)
        self.assertNotIn("witness", page.model_dump(mode="json")["result"]["entries"][0])
        self.assertFalse(page.result.automaticRetryAdmissible)
        self.assertEqual(page.result.entries[0].state, "PENDING_RECHECK")
        server.finance_next(**dict(page.result.nextPage.args))
        request.assert_called_with("next_recovery", goal="EFFECTS", offset=1, limit=1, revision=REV)
        self.assertEqual(request.call_count, 2)
        for changes in [
            {"automaticRetryAdmissible": True},
            {"nextPage": inspect() | dict(effect="RESEARCH_PG")},
            {"entries": [effects()["entries"][0] | dict(nextAction="RETRY")]},
        ]:
            with self.assertRaises(ValidationError):
                Reply(result=effects() | changes)

    def test_witness_binds_both_capture_and_registration_to_original_identity(self):
        op = "finance:ioc:" + OID
        registration = "effect:" + op + ":registration"
        capture = "effect:" + op + ":capture"
        expected = {registration: "sha256:" + REV, capture: "sha256:" + SPEC}
        witness = dict(
            operationRef=op,
            effects=expected,
            observed={registration: None, capture: expected[capture]},
            goalRefs=[registration, capture],
        )
        data = effects()
        entry = data["entries"][0]
        entry["witness"] = witness
        out = Reply(result=data).model_dump(mode="json")
        Draft202012Validator(Reply.model_json_schema()).validate(out)
        self.assertEqual(out["result"]["entries"][0]["witness"], witness)
        for bad in [
            {"operationRef": "finance:ioc:" + REV},
            {"effects": {capture: expected[capture]}},
            {"effects": expected | {capture: SPEC}},
            {"observed": {"effect:other:capture": None}},
            {"goalRefs": [capture, capture]},
        ]:
            entry["witness"] = witness | bad
            with self.assertRaises(ValidationError):
                Reply(result=data)
        entry["witness"] = witness
        entry["opportunity"] = REV
        with self.assertRaises(ValidationError):
            Reply(result=data)

    def test_effects_rejects_incompatible_queries(self):
        for changes in [
            dict(limit=0),
            dict(limit=51),
            dict(offset=-1),
            dict(pending_only=True),
            dict(revision="old"),
            dict(opportunity="unknown"),
            dict(experiment="unknown"),
        ]:
            with self.assertRaises(ValidationError):
                Ask(query=dict(goal="EFFECTS", **changes))

    def test_recovery_preserves_legacy_and_exposes_orphaned_capture(self):
        raw = dict(
            goal="RECOVER",
            revision=REV,
            nowMs=123,
            counts={},
            total=0,
            matched=0,
            entries=[],
            nextPage=None,
        )
        self.assertNotIn("capture", Reply(result=raw).model_dump(mode="json")["result"])
        raw["capture"] = dict(counts={"PENDING_RECHECK": 1}, legacyActive=0, inspect=inspect())
        result = Reply(result=raw).result
        self.assertEqual(result.capture.counts["PENDING_RECHECK"], 1)
        self.assertEqual(result.capture.inspect.args.query.goal, "EFFECTS")

    def test_public_overview_needs_no_pg_to_report_pending(self):
        field = Summary.model_json_schema()["properties"]["pendingCapture"]
        self.assertEqual((field["type"], field["default"], field["minimum"]), ("integer", 0, 0))

    def test_missing_pg_cannot_become_empty_evidence(self):
        server = Server()
        register_tape(server)
        with (
            patch.dict("os.environ", {"ORDIVON_RESEARCH_DSN": ""}),
            patch("finance_tape_mcp.subprocess.run") as run,
        ):
            res = server.finance_next(Ask(query={"goal": "EFFECTS"}).query)
            run.assert_not_called()
        self.assertEqual(res.result.goal, "UNAVAILABLE")
        self.assertEqual(res.result.reason, "RESEARCH_PG_UNCONFIGURED")
