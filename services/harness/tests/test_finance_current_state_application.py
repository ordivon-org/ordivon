from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from anc_canonical import validate_json_value

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "finance_current_state_application.py"
spec = importlib.util.spec_from_file_location("finance_current_state_application", SCRIPT)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def context_result():
    return {
        "stateVersion": "v2",
        "contextId": "ctx-2",
        "goal": {"goalId": "goal:capital"},
        "portfolio": {"portfolioId": "portfolio:primary"},
        "portfolioState": {
            "status": {
                "snapshotRef": "snapshot://2",
                "snapshotObservedAt": "2026-08-23T19:00:00Z",
                "observationHealth": "ok",
                "latestAttempt": {"status": "success"},
                "latestAttemptFailedAfterSnapshot": False,
                "exposureProjectionCurrent": True,
            },
            "latestSnapshot": {
                "totalEquity": {
                    "value": 35.0,
                    "currency": "USD",
                    "basis": "owner-valuation",
                    "sourceField": "totalEq",
                }
            },
            "currentCapitalRationalityEvaluation": {
                "verdict": "clear",
                "hardBlockingReasons": [],
                "attentionItems": [],
            },
        },
        "decisionState": {
            "latestDecision": {"decisionId": "decision:1", "decision": "abstain"},
            "currentEvaluation": {
                "verdict": "needs_revision",
                "proposalEligibility": "not_applicable",
                "researchNeeds": ["review-decision-epoch"],
                "governanceNeeds": [],
            },
        },
        "obligations": [
            {
                "kind": "decision",
                "need": "review-decision-epoch",
                "status": "open",
                "candidateOperationRefs": ["agent-operation://finance.decide"],
            }
        ],
        "agentOperations": [
            {
                "operationId": "finance.observe",
                "operationRef": "agent-operation://finance.observe",
                "semanticRole": "observe",
                "purpose": "observe",
                "authorityModel": "owner-native",
                "effectBoundary": "canonical-state",
                "externalFinancialWritePotential": False,
                "governanceBoundary": False,
            },
            {
                "operationId": "finance.decide",
                "operationRef": "agent-operation://finance.decide",
                "semanticRole": "decide",
                "purpose": "record current capital conclusion",
                "authorityModel": "owner-native",
                "effectBoundary": "canonical-state",
                "externalFinancialWritePotential": False,
                "governanceBoundary": False,
            },
            {
                "operationId": "finance.execute",
                "operationRef": "agent-operation://finance.execute",
                "semanticRole": "execute",
                "purpose": "external effect capable",
                "authorityModel": "owner-native",
                "effectBoundary": "external-capital-capable",
                "externalFinancialWritePotential": True,
                "governanceBoundary": False,
            },
        ],
    }


class FakeComposition:
    def __init__(self, status="completed"):
        self.status = status
        self.domain_calls = []

    def run_finance_readonly_observation(self, client, **kwargs):
        return {
            "schemaVersion": 1,
            "kind": "ordivon.finance-readonly-observation-receipt",
            "status": self.status,
            "ownerCalls": [],
            "invariants": {
                "environmentMutationAttempted": False,
                "externalFinancialWriteAttempted": False,
                "runtimeSemanticCompletionClaimed": False,
            },
        }

    @staticmethod
    def _finance_env(state_root, app_python):
        return {"ORDIVON_FINANCE_STATE_ROOT": state_root}

    def _domain_exec(self, client, **kwargs):
        self.domain_calls.append(kwargs)
        return SimpleNamespace(
            envelope={"ok": True, "result": context_result()},
            stdout=None,
            runtime_job_id="job-current-context",
            runtime_attempt_id="attempt-current-context",
        )


class FinanceCurrentStateApplicationTests(unittest.TestCase):
    def test_only_completed_permits_context_compilation(self):
        for status in ("completed_unknown", "completed_current_state", None, True):
            with self.subTest(status=status):
                composition = FakeComposition(status=status)
                receipt = module.run_finance_current_state_application(
                    object(), composition, finance_workspace_id="finance-ws",
                    finance_state_root="/tmp/state", finance_app_python=None,
                    request_prefix="test", consumer_episode_ref="episode", consumer_class="test",
                )
                self.assertEqual(composition.domain_calls, [])
                self.assertIsNone(receipt["currentState"])
                self.assertEqual(receipt["status"], "blocked_composition_status")

    def test_cli_uses_one_policy_for_both_owner_calls_and_blocks_on_second_denial(self):
        from test_finance_readonly_observation import (
            FINANCE_EFFECT, DiscoveryTests, completed, owner, page,
        )

        comp = module._load_composition(SCRIPT.with_name("finance_readonly_observation.py"))
        argv = [
            str(SCRIPT), "--finance-workspace", "fixture", "--finance-state-root", "/tmp/state",
            "--finance-app-python", "/tmp/fixture", "--request-prefix", "fixture",
            "--consumer-class", "test", "--consumer-episode-ref", "episode",
            "--stdout-mode", "discover", "--stdout-page-bytes", "137",
            "--stdout-max-retries", "1", "--stdout-max-retry-wait-ms", "0",
        ]
        for deny in (False, True):
            client = Mock()
            job = None
            queries = 0
            faults = set()

            def respond(name, args):
                nonlocal job, queries, payload
                if name == "workspace.exec":
                    self.assertIn("foreignReferences", args["execution"])
                    op = args["execution"]["args"][3]
                    payload = json.dumps(owner(True, op, effect=FINANCE_EFFECT, result=context_result()))
                    job = completed(payload, queries + 1)
                    job.pop("stdoutTail")
                    return job
                self.assertNotIn("foreignReferences", args)
                if name == "runtime.describe":
                    queries += 1
                    if queries == 2 and deny:
                        return {"error": {"code": "ACCESS_DENIED", "message": "private"}}
                    return {
                        "effectMatches": [DiscoveryTests.row],
                        "inputKeySelection": {"kind": "unique_key_match", "tool": "artifact.read"},
                    }
                self.assertEqual(name, "artifact.read")
                self.assertEqual(args["jobId"], f"job-{queries}")
                if queries not in faults:
                    faults.add(queries)
                    return {"error": {
                        "code": "IO_ERROR", "origin": "runtime_core", "retryable": True,
                        "commitState": "not_committed", "retryClass": "safe_same_request",
                    }}
                pos = args["offset"]
                self.assertEqual(args["maxBytes"], min(137, len(payload) - pos))
                chunk = payload[pos:pos + 137]
                return page(job, pos, chunk, pos + len(chunk) == len(payload))

            payload = ""
            client.call_tool.side_effect = respond
            with (
                self.subTest(deny=deny),
                patch.object(module, "_load_composition", return_value=comp),
                patch.object(comp, "_runtime_client", return_value=client),
                patch.object(sys, "argv", argv),
                patch.object(sys, "stdout", StringIO()) as out,
                patch.object(sys, "stderr", StringIO()) as err,
            ):
                self.assertEqual(module.main(), 2 if deny else 0)
                self.assertEqual(queries, 2)
                self.assertEqual(sum(c.args[0] == "workspace.exec" for c in client.call_tool.call_args_list), 2)
                if deny:
                    self.assertEqual(out.getvalue(), "")
                    self.assertEqual(json.loads(err.getvalue())["ownerCode"], "ACCESS_DENIED")
                    self.assertNotIn("private", err.getvalue())
                    self.assertEqual(client.call_tool.call_args.args[0], "runtime.describe")
                else:
                    receipt = json.loads(out.getvalue())
                    self.assertEqual(receipt["status"], "completed_current_state")
                    self.assertEqual(receipt["currentContextRuntimeJobId"], "job-2")
                    for evidence in (receipt["currentContextStdoutEvidence"],
                                     receipt["composition"]["ownerCalls"][0]["stdoutEvidence"]):
                        self.assertEqual(evidence["readRetries"], [
                            {"tool": "artifact.read", "offset": 0, "code": "IO_ERROR", "delayMs": 0}
                        ])
                    self.assertNotIn("readRetries", json.dumps(receipt["modelView"]))
                    self.assertNotIn("stdoutEvidence", receipt["modelView"])

    def test_cli_preparation_loss_and_resume_never_fall_through_to_new_work(self):
        from test_runtime_reattachment import BINDING, Native

        comp = module._load_composition(SCRIPT.with_name("finance_readonly_observation.py"))
        for mode in ("lookup", "stop", "resume", "invalid"):
            client = Native()
            resume = mode in ("resume", "invalid")
            args = ["--resume-stdout", json.dumps(BINDING if mode == "resume" else {})] if resume else [
                "--request-prefix", "p", "--finance-state-root", "/tmp/state",
                "--finance-workspace", "ws", "--consumer-class", "test",
                "--consumer-episode-ref", "episode", "--on-response-loss", mode,
            ]
            with (
                self.subTest(mode=mode),
                patch.object(module, "_load_composition", return_value=comp),
                patch.object(comp, "_runtime_client", return_value=client),
                patch.object(sys, "argv", [str(SCRIPT), *args]),
                patch.object(sys, "stdout", StringIO()) as out,
                patch.object(sys, "stderr", StringIO()) as err,
            ):
                self.assertEqual(module.main(), 0 if mode == "resume" else 2)
                if resume:
                    self.assertNotIn("workspace.exec", client.calls)
                    if mode == "invalid":
                        self.assertEqual(client.calls, [])
                    else:
                        evidence = json.loads(out.getvalue())
                        self.assertEqual(evidence["kind"], "ordivon.harness.verified-stdout")
                        self.assertEqual(evidence["submission"], BINDING)
                        self.assertIs(evidence["semanticCompletionEvaluated"], False)
                        self.assertNotIn("modelView", evidence)
                        self.assertNotIn("private", out.getvalue())
                else:
                    self.assertEqual(client.calls, ["workspace.exec"] + (["job.list"] if mode == "lookup" else []))
                    self.assertEqual(json.loads(err.getvalue())["operation"], "finance.project.prepare")
                    self.assertNotIn("private", err.getvalue())

    def test_projection_exposes_only_obligation_backed_current_affordance(self):
        value = module.compact_current_finance_context(context_result())
        self.assertEqual(value["decision"]["standing"], "abstain")
        self.assertEqual(value["decision"]["verdict"], "needs_revision")
        self.assertEqual(value["portfolioStanding"]["observationHealth"], "ok")
        self.assertEqual(value["portfolioStanding"]["totalEquity"]["valueJson"], "35.0")
        self.assertEqual(
            value["portfolioStanding"]["totalEquity"]["valueEncoding"],
            "application/json scalar; charset=utf-8",
        )
        validate_json_value(value)
        self.assertEqual(
            [item["operationId"] for item in value["currentAffordances"]],
            ["finance.decide"],
        )
        self.assertFalse(value["currentAffordances"][0]["externalFinancialWritePotential"])
        self.assertFalse(value["affordanceSelection"]["listOrderCarriesPriority"])
        self.assertFalse(value["affordanceSelection"]["singleNextOperationClaimed"])
        self.assertFalse(value["claims"]["ownerTruthMinted"])

    def test_owner_float_never_crosses_the_harness_json_boundary(self):
        current = context_result()
        current["portfolioState"]["latestSnapshot"]["totalEquity"]["value"] = 35.125
        value = module.compact_current_finance_context(current)
        self.assertEqual(value["portfolioStanding"]["totalEquity"]["valueJson"], "35.125")
        validate_json_value(value)

    def test_multiple_obligation_affordances_remain_unordered(self):
        current = context_result()
        current["obligations"].append(
            {
                "kind": "observation",
                "need": "refresh-portfolio-observation",
                "status": "open",
                "candidateOperationRefs": ["agent-operation://finance.observe"],
            }
        )
        value = module.compact_current_finance_context(current)
        self.assertEqual(
            {item["operationId"] for item in value["currentAffordances"]},
            {"finance.observe", "finance.decide"},
        )
        self.assertFalse(value["affordanceSelection"]["listOrderCarriesPriority"])
        self.assertFalse(value["affordanceSelection"]["singleNextOperationClaimed"])
        self.assertFalse(value["claims"]["priorityInferred"])

    def test_success_recompiles_after_observation_before_exposing_current_state(self):
        composition = FakeComposition()
        receipt = module.run_finance_current_state_application(
            object(),
            composition,
            finance_workspace_id="finance-ws",
            finance_state_root="/tmp/state",
            finance_app_python=None,
            request_prefix="ordinary-finance-current-state",
            consumer_episode_ref="consumer-episode:test-finance-current-state",
            consumer_class="test",
        )
        self.assertEqual(receipt["status"], "completed_current_state")
        self.assertEqual(receipt["currentContextRuntimeJobId"], "job-current-context")
        self.assertEqual(receipt["modelView"]["currentState"], receipt["currentState"])
        self.assertTrue(receipt["modelView"]["claims"]["diagnosticCompositionOmitted"])
        self.assertEqual(
            receipt["modelView"]["intent"],
            "finance.current-state-and-current-affordances",
        )
        self.assertFalse(receipt["modelView"]["claims"]["singleNextOperationClaimed"])
        self.assertNotIn("researchNeeds", receipt["currentState"]["decision"])
        self.assertEqual(len(composition.domain_calls), 1)
        call = composition.domain_calls[0]
        self.assertEqual(call["operation"], "finance.context.compile")
        self.assertEqual(call["arguments"], {})
        self.assertEqual(
            [item["operationId"] for item in receipt["currentState"]["currentAffordances"]],
            ["finance.decide"],
        )

    def test_blocked_composition_does_not_invent_or_recompile_current_state(self):
        composition = FakeComposition(status="blocked_network_authority")
        receipt = module.run_finance_current_state_application(
            object(),
            composition,
            finance_workspace_id="finance-ws",
            finance_state_root="/tmp/state",
            finance_app_python=None,
            request_prefix="ordinary-finance-current-state",
            consumer_episode_ref="consumer-episode:test-finance-current-state",
            consumer_class="test",
        )
        self.assertEqual(receipt["status"], "blocked_network_authority")
        self.assertIsNone(receipt["currentState"])
        self.assertEqual(composition.domain_calls, [])

    def test_application_foreign_references_are_explicit_and_bounded(self):
        refs = module.application_foreign_references(
            "consumer-episode:test-finance-current-state", "test"
        )
        self.assertEqual(
            {(item["type"], item["id"]) for item in refs},
            {
                ("application", "finance-current-state"),
                ("consumer_class", "test"),
                ("consumer_episode", "consumer-episode:test-finance-current-state"),
            },
        )
        with self.assertRaises(ValueError):
            module.application_foreign_references("consumer-episode:x", "unknown")

    def test_provenance_client_injects_only_workspace_exec(self):
        class Delegate:
            def __init__(self):
                self.calls = []

            def call_tool(self, name, arguments):
                self.calls.append((name, arguments))
                return {"ok": True}

        delegate = Delegate()
        refs = module.application_foreign_references("consumer-episode:x", "audit")
        client = module.ProvenanceRuntimeClient(delegate, refs)
        client.call_tool(
            "workspace.exec",
            {"clientRequestId": "r1", "execution": {"workspaceId": "w"}},
        )
        execution = delegate.calls[0][1]["execution"]
        self.assertEqual(execution["foreignReferences"], sorted(refs, key=lambda item: (item["namespace"], item["type"], item["id"])))
        client.call_tool("artifact.read", {"jobId": "j"})
        self.assertNotIn("foreignReferences", delegate.calls[1][1])


if __name__ == "__main__":
    unittest.main()
