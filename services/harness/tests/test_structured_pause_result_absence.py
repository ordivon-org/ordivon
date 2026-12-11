"""Structured success is not a prerequisite for an evidence-blocked pause."""
import unittest

from ordivon_harness.completion import structured_completion_conclusion_validator
from ordivon_harness.ordivon.deepseek_protocol import _parse_conclusion, _conclusion_tool
from tests import test_structured_completion as fixture

CONTRACT = fixture.StructuredCompletionTests().structured_contract().to_dict()["completionContract"]
CONTRACT = {**CONTRACT, "resultSchema": {**CONTRACT["resultSchema"],
    "$schema": "https://json-schema.org/draft/2020-12/schema"}}


def args(status, **extra):
    return {"status": status, "artifact_refs": [], "evidence_refs": [],
            "unresolved_unknowns": ["Independent production receipt not available"], **extra}


class StructuredPauseResultAbsenceTests(unittest.TestCase):
    def test_structured_pause_can_report_exact_unknown_without_inventing_result(self):
        conclusion = _parse_conclusion(args("needs_input"), completion_contract=CONTRACT)
        assert conclusion.status == "needs_input"
        assert conclusion.structured_result is None
        assert conclusion.unresolved_unknowns == ("Independent production receipt not available",)
        structured_completion_conclusion_validator(CONTRACT)(conclusion)


    def test_success_cannot_omit_structured_result(self):
        with self.assertRaises(ValueError):
            _parse_conclusion(args("candidate_completed"), completion_contract=CONTRACT)


    def test_pause_without_result_requires_specific_unknown(self):
        with self.assertRaises(ValueError):
            _parse_conclusion(args("needs_input", unresolved_unknowns=[]), completion_contract=CONTRACT)


    def test_candidate_result_still_requires_schema_and_valid_pause_payload_stays_valid(self):
        validator = structured_completion_conclusion_validator(CONTRACT)
        bad = _parse_conclusion(args("candidate_completed", result={"choice":"wrong"}), completion_contract=CONTRACT)
        with self.assertRaises(ValueError):
            validator(bad)
        good = _parse_conclusion(args("needs_input", result={"choice":"observe", "rationale":"read owner"}), completion_contract=CONTRACT)
        validator(good)
        assert good.structured_result.value == {"choice":"observe", "rationale":"read owner"}

    def test_advertised_schema_does_not_require_success_payload_on_pause(self):
        from jsonschema import Draft202012Validator
        schema = _conclusion_tool(CONTRACT["resultSchema"])["function"]["parameters"]
        validator = Draft202012Validator(schema)
        self.assertTrue(validator.is_valid(args("needs_input")))
        self.assertFalse(validator.is_valid(args("needs_input", unresolved_unknowns=[])))
        self.assertFalse(validator.is_valid(args("candidate_completed")))
        self.assertFalse(validator.is_valid(args("candidate_completed", result={"choice": "wrong"})))
        self.assertTrue(validator.is_valid(args("candidate_completed", result={"choice":"observe", "rationale":"verified"})))

    def test_pause_resume_uses_real_postgres_journal_and_independent_result(self):
        from dataclasses import replace
        from ordivon_harness.completion import structured_completion_contract_digest, decode_structured_completion_result
        from ordivon_harness.core_contracts import HarnessPrivacyPolicy
        from ordivon_harness.ordivon.agent_bridge import HarnessAgentBridge
        from ordivon_harness.ordivon.loop import RunStopCode
        from ordivon_harness.ordivon.model import ScriptedTurnAdapter
        from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
        from ordivon_harness.postgres_store import PostgresHarnessStore
        from ordivon_harness.store import HarnessRunStatus
        from tests.pg_test_support import isolated_harness_schema
        from tests.run_fixtures import FixedClock, contract, completed_result, budget
        from ordivon_harness.standalone import StandaloneHarnessRunner

        def runner(run_contract, continuity, adapter, bridge, clock):
            return StandaloneHarnessRunner(run_contract, continuity, adapter, bridge, budget=budget(), clock_ms=clock, monotonic_ms=clock)

        with isolated_harness_schema() as (dsn, schema):
            clock = FixedClock()
            run_contract = replace(
                contract("structured-evidence-pause"),
                completion_contract=CONTRACT,
                privacy=HarnessPrivacyPolicy(
                    content_policy="bounded-private-content",
                    allow_model_content=True,
                    allow_tool_content=False,
                ),
            )
            store = PostgresHarnessStore(dsn, schema=schema)
            store.create_run(run_contract)
            continuity = EventSourcedRunContinuity(store, run_contract, clock_ms=clock)
            blocked = _parse_conclusion(args("needs_input"), completion_contract=CONTRACT)
            paused_adapter = ScriptedTurnAdapter((replace(completed_result("pause"), conclusion=blocked),))
            paused_adapter.structured_completion_contract_digest = structured_completion_contract_digest(CONTRACT)
            try:
                execution = runner(
                    run_contract, continuity, paused_adapter, HarnessAgentBridge(run_contract, continuity), clock,
                ).run(({"role":"user", "content":"Produce a verified outcome; wait if no evidence exists."},))
                self.assertTrue(execution.paused)
                self.assertEqual(execution.loop_result.stop_code, RunStopCode.NEEDS_INPUT)
                self.assertIsNone(execution.terminal_result)
                self.assertEqual(store.load_run(run_contract.harness_run_id).status, HarnessRunStatus.PAUSED)
                self.assertIsNone(execution.loop_result.conclusion.structured_result)
            finally:
                store.close()

            with PostgresHarnessStore(dsn, schema=schema) as reopened_store:
                reopened = EventSourcedRunContinuity.open(reopened_store, run_contract.harness_run_id, clock_ms=clock)
                retained = reopened.load_current_snapshot()
                completed = _parse_conclusion(args("candidate_completed", result={"choice":"observe","rationale":"owner evidence supplied"}, unresolved_unknowns=[]), completion_contract=CONTRACT)
                resumed_adapter = ScriptedTurnAdapter((replace(completed_result("resume"), conclusion=completed),))
                resumed_adapter.structured_completion_contract_digest = structured_completion_contract_digest(CONTRACT)
                resumed_runner = runner(
                    run_contract, reopened, resumed_adapter,
                    HarnessAgentBridge(run_contract, reopened, provider_source=reopened.snapshot_provider_source(retained)), clock,
                )
                result = resumed_runner.resume(additional_messages=({"role":"user","content":"Owner evidence was independently supplied."},))
                self.assertFalse(result.paused)
                self.assertEqual(result.loop_result.stop_code, RunStopCode.CANDIDATE_COMPLETED)
                self.assertIsNotNone(result.terminal_result)
                self.assertEqual(decode_structured_completion_result(run_contract, result.loop_result.conclusion), {"choice":"observe","rationale":"owner evidence supplied"})
                self.assertTrue(resumed_runner.doctor()["healthy"])

    def test_existing_provider_adapter_accepts_resultless_pause(self):
        import json
        from anc_canonical import canonical_bytes
        from ordivon_harness.ordivon.deepseek import DeepSeekSettings, DeepSeekTurnAdapter
        from ordivon_harness.ordivon.model import AgentTurnRequest
        run_contract = fixture.StructuredCompletionTests().structured_contract()
        response = canonical_bytes({
            "id": "provider-call:structured-evidence-pause",
            "model": "deepseek-v4-flash",
            "choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "toolcall:pause", "type": "function", "function": {
                    "name": "submit_run_conclusion",
                    "arguments": json.dumps(args("needs_input")),
                }}],
            }}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        })
        transport = fixture.RecordingTransport(response)
        adapter = DeepSeekTurnAdapter(
            DeepSeekSettings(api_key="k" * 40, max_output_tokens=512),
            transport=transport, completion_contract=CONTRACT,
        )
        result = adapter.invoke(AgentTurnRequest(
            harness_run_id=run_contract.harness_run_id,
            turn_id="turn:structured-pause", sequence=1,
            assignment_id="assignment:structured-pause",
            context_digest=run_contract.context_refs[0].digest,
            tool_catalog_digest=run_contract.tool_catalog_digest,
            messages=({"role": "user", "content": "Do not invent missing evidence."},),
            tools=(),
            remaining_budget={"modelCalls": 1, "toolCalls": 0, "totalTokens": 4096},
        ))
        self.assertEqual(result.conclusion.status, "needs_input")
        self.assertIsNone(result.conclusion.structured_result)
        self.assertEqual(result.conclusion.unresolved_unknowns,
                         ("Independent production receipt not available",))
