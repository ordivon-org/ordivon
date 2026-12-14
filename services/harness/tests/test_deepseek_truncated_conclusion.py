"""A conclusory output truncated by the Provider has no executable authority."""

from __future__ import annotations

import json
import unittest

from anc_canonical import canonical_bytes
from ordivon_harness.api import AgentTurnRequest, DeepSeekSettings, DeepSeekTurnAdapter, RunBudget
from ordivon_harness.domain_tools import DomainToolLoopPlan, DomainToolLoopRunner
from tests.deepseek_turn_fixtures import SequenceTransport, response
from tests.test_deepseek_mixed_turn import COMPLETION, CountingBridge, TOOL


def conclusion(answer: str):
    return {
        "status": "candidate_completed",
        "result": {"answer": answer},
        "artifact_refs": [],
        "evidence_refs": [],
        "unresolved_unknowns": [],
    }


def truncated(*calls, broken=True):
    value = json.loads(response(*calls))
    choice = value["choices"][0]
    choice["finish_reason"] = "length"
    if broken:
        choice["message"]["tool_calls"][0]["function"]["arguments"] = (
            '{"status":"candidate_completed","result":'
        )
    value["usage"] = {"prompt_tokens": 20, "completion_tokens": 256, "total_tokens": 276}
    return canonical_bytes(value)


def adapter(*replies):
    return DeepSeekTurnAdapter(
        DeepSeekSettings(api_key="k" * 40, max_output_tokens=256),
        transport=SequenceTransport(list(replies)),
        completion_contract=COMPLETION,
    )


def request():
    return AgentTurnRequest(
        harness_run_id="harness-run:truncation",
        turn_id="turn:truncation:1",
        sequence=1,
        assignment_id="assignment:truncation",
        context_digest="sha256:" + "a" * 64,
        tool_catalog_digest="sha256:" + "b" * 64,
        messages=({"role": "user", "content": "Return the verified result."},),
        tools=(TOOL,),
        remaining_budget={"modelCalls": 2, "toolCalls": 1, "totalTokens": 4096},
    )


class TruncatedConclusionTests(unittest.TestCase):
    def test_truncated_conclusion_never_admits_even_parseable_json(self):
        for broken in (True, False):
            with self.subTest(broken=broken):
                result = adapter(
                    truncated(
                        ("call:truncated", "submit_run_conclusion", conclusion("unsafe")),
                        broken=broken,
                    )
                ).invoke(request())
                self.assertEqual(result.finish_reason, "length")
                self.assertIsNone(result.conclusion)
                self.assertEqual(len(result.tool_calls), 1)
                self.assertIn("truncated", result.tool_calls[0].argument_error)
                self.assertEqual(result.tool_calls[0].arguments, {})
                self.assertEqual(result.usage["total_tokens"], 276)

    def test_existing_correction_budget_recovers_without_physical_tool(self):
        a = adapter(
            truncated(("call:truncated", "submit_run_conclusion", conclusion("unsafe"))),
            response(("call:corrected", "submit_run_conclusion", conclusion("verified"))),
        )
        bridge = CountingBridge()
        result = DomainToolLoopRunner(a, bridge).run(
            DomainToolLoopPlan(
                harness_run_id="harness-run:truncation-loop",
                assignment_id="assignment:truncation-loop",
                context_digest="sha256:" + "c" * 64,
                initial_messages=({"role": "user", "content": "Return the verified result."},),
                allowed_tools=("observe_fact",),
                budget=RunBudget(
                    max_model_calls=2,
                    max_tool_calls=1,
                    max_observation_bytes=32768,
                    max_wall_time_ms=30000,
                    max_total_tokens=4096,
                    max_conclusion_corrections=1,
                ),
            )
        )
        self.assertEqual(result.stop_code.value, "candidate_completed")
        self.assertEqual(bridge.executions, 0)
        self.assertEqual(result.model_calls, 2)
        self.assertEqual(result.tool_calls, 0)
        self.assertEqual(result.usage["conclusionCorrections"], 1)
        self.assertEqual(result.usage["totalTokens"], 306)
        self.assertEqual(result.conclusion.structured_result.value, {"answer": "verified"})

    def test_truncated_physical_and_mixed_turns_stay_rejected(self):
        physical = ("call:physical", "observe_fact", {"key": "x"})
        control = ("call:control", "submit_run_conclusion", conclusion("unsafe"))
        for calls in ((physical,), (physical, control), (control, physical)):
            with self.subTest(calls=calls):
                with self.assertRaisesRegex(ValueError, "inconsistent finish reason"):
                    adapter(truncated(*calls, broken=False)).invoke(request())

    def test_exhaustion_does_not_admit_partial_result_or_dispatch(self):
        a = adapter(truncated(("call:truncated", "submit_run_conclusion", conclusion("unsafe"))))
        bridge = CountingBridge()
        result = DomainToolLoopRunner(a, bridge).run(
            DomainToolLoopPlan(
                harness_run_id="harness-run:truncation-exhaustion",
                assignment_id="assignment:truncation-exhaustion",
                context_digest="sha256:" + "c" * 64,
                initial_messages=({"role": "user", "content": "Return the verified result."},),
                allowed_tools=("observe_fact",),
                budget=RunBudget(
                    max_model_calls=2,
                    max_tool_calls=1,
                    max_observation_bytes=32768,
                    max_wall_time_ms=30000,
                    max_total_tokens=4096,
                    max_conclusion_corrections=0,
                ),
            )
        )
        self.assertEqual(result.stop_code.value, "invalid_model_output")
        self.assertEqual(result.model_calls, 1)
        self.assertEqual(result.usage["totalTokens"], 276)
        self.assertIsNone(result.conclusion)
        self.assertEqual(bridge.executions, 0)

    def test_native_pg_stores_truncation_and_corrected_result_without_tools(self):
        from dataclasses import replace
        from ordivon_harness.completion import decode_structured_completion_result
        from ordivon_harness.core_contracts import HarnessPrivacyPolicy
        from ordivon_harness.ordivon.agent_bridge import HarnessAgentBridge
        from ordivon_harness.ordivon.run_continuity import EventSourcedRunContinuity
        from ordivon_harness.postgres_store import PostgresHarnessStore
        from ordivon_harness.standalone import StandaloneHarnessRunner
        from tests.pg_test_support import isolated_harness_schema
        from tests.run_fixtures import FixedClock, contract

        b = RunBudget(
            max_model_calls=2,
            max_tool_calls=0,
            max_observation_bytes=32768,
            max_wall_time_ms=30000,
            max_total_tokens=4096,
            max_conclusion_corrections=1,
        )
        a = adapter(
            truncated(("call:truncated", "submit_run_conclusion", conclusion("unsafe"))),
            response(("call:corrected", "submit_run_conclusion", conclusion("verified"))),
        )
        c = replace(
            contract("native-truncated-conclusion"),
            provider_id="provider:deepseek",
            adapter_id=a.adapter_id,
            requested_model_id=a.model_id,
            budget=b.to_contract_dict(),
            completion_contract=COMPLETION,
            privacy=HarnessPrivacyPolicy(
                content_policy="bounded-private-content",
                allow_model_content=True,
                allow_tool_content=False,
            ),
        )
        clock = FixedClock()
        with isolated_harness_schema() as (dsn, schema):
            with PostgresHarnessStore(dsn, schema=schema) as store:
                store.create_run(c)
                continuity = EventSourcedRunContinuity(store, c, clock_ms=clock)
                runner = StandaloneHarnessRunner(
                    c,
                    continuity,
                    a,
                    HarnessAgentBridge(c, continuity),
                    budget=b,
                    clock_ms=clock,
                    monotonic_ms=clock,
                )
                outcome = runner.run(({"role": "user", "content": "Return the verified result."},))
                result = outcome.loop_result
                self.assertEqual(result.stop_code.value, "candidate_completed")
                self.assertEqual(result.model_calls, 2)
                self.assertEqual(result.tool_calls, 0)
                self.assertEqual(result.usage["totalTokens"], 306)
                self.assertEqual(result.usage["conclusionCorrections"], 1)
                self.assertIsNotNone(outcome.terminal_result)
                self.assertEqual(
                    decode_structured_completion_result(c, result.conclusion),
                    {"answer": "verified"},
                )
                self.assertTrue(runner.doctor()["healthy"])
            with PostgresHarnessStore(dsn, schema=schema) as store:
                self.assertEqual(store.load_run(c.harness_run_id).status.value, "completed")
