from __future__ import annotations

import hashlib
import runtime_stdout
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "finance_readonly_observation.py"
)
spec = importlib.util.spec_from_file_location("finance_readonly_observation", SCRIPT)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)


def owner(ok: bool, operation: str, *, result=None, error=None, effect=None):
    value = {"ok": ok, "operation": operation}
    if operation.startswith("finance."):
        value["schemaVersion"] = 1
        if ok:
            value["kind"] = "ordivon.finance.runtime-domain-result"
            value["domain"] = "finance"
        else:
            value["kind"] = "ordivon.finance.runtime-domain-error"
            value["externalFinancialWriteAttempted"] = False
    if result is not None:
        value["result"] = result
    if error is not None:
        value["error"] = error
    if effect is not None:
        value["effectContract"] = effect
    return value


FINANCE_EFFECT = {
    "schemaVersion": 1,
    "kind": "ordivon.semantic-effect-contract",
    "owner": "ordivon-finance",
    "effectClass": "CANONICAL_OBSERVATION",
    "credentialAccess": "read",
    "environmentMutation": False,
    "externalWorldRead": True,
    "externalFinancialWrite": False,
    "financialSubmission": False,
    "authorityMutation": False,
}


def completed(stdout, index=1, status="succeeded"):
    data = stdout.encode()
    return {
        "jobId": f"job-{index}",
        "attemptId": f"attempt-{index}",
        "status": status,
        "executionDisposition": status,
        "attemptState": status,
        "recoveryRequired": False,
        "artifactsAvailable": True,
        "artifactInventoryCount": 1,
        "executionTerminal": True,
        "deliveryDisposition": "committed",
        "resultAvailable": True,
        "exitCode": 0 if status == "succeeded" else 1,
        "semanticCompletionEvaluated": False,
        "stdoutTail": stdout,
        "artifacts": [{
            "kind": "stdout",
            "attemptId": f"attempt-{index}",
            "artifactId": f"out-{index}",
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "retainedBytes": len(data),
            "truncated": False,
        }],
    }


def page(result, offset, content, eof):
    artifact = result["artifacts"][0]
    return {
        "jobId": result["jobId"],
        "artifactId": artifact["artifactId"],
        "digest": artifact["digest"],
        "content": content,
        "offset": offset,
        "nextOffset": offset + len(content.encode()),
        "eof": eof,
    }


class FakeRuntime:
    def __init__(self, envelopes):
        self.envelopes = list(envelopes)
        self.calls = []

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        envelope = self.envelopes.pop(0)
        index = len(self.calls)
        status = "succeeded" if envelope.get("ok") is not False else "failed"
        return completed(json.dumps(envelope), index, status)


class EnvironmentRuntime:
    def __init__(self, *, failed=False):
        self.failed = failed
        self.calls = []

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return {
            "jobId": "job-env",
            "attemptId": "attempt-env",
            "status": "failed" if self.failed else "succeeded",
            "executionTerminal": True,
            "executionDisposition": "failed" if self.failed else "succeeded",
            "attemptState": "failed" if self.failed else "succeeded",
            "deliveryDisposition": "committed",
            "recoveryRequired": False,
            "resultAvailable": True,
            "exitCode": 2 if self.failed else 0,
            "semanticCompletionEvaluated": False,
        }


class ArtifactRuntime:
    def __init__(self, envelope, *, truncated=False):
        self.stdout = json.dumps(envelope, sort_keys=True)
        self.truncated = truncated
        self.calls = []

    def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "workspace.exec":
            self.result = completed(self.stdout)
            self.result["stdoutTail"] = self.stdout[-1024:]
            if self.truncated:
                self.result["artifacts"][0].update(truncated=True, droppedBytes=1)
            return self.result
        if name == "runtime.describe":
            return {"effectMatches": [DiscoveryTests.row]}
        if name == "artifact.read":
            encoded = self.stdout.encode("utf-8")
            offset = arguments["offset"]
            end = min(offset + arguments["maxBytes"], len(encoded))
            return page(self.result, offset, encoded[offset:end].decode(), end == len(encoded))
        raise AssertionError(name)


def run(fake):
    return module.run_finance_readonly_observation(
        fake,
        finance_workspace_id="finance-ws",
        finance_state_root="/tmp/finance-state",
        finance_app_python="/tmp/python",
        request_prefix="fixture",
    )


class DiscoveryTests(unittest.TestCase):
    row = {
        "tool": "artifact.read", "effects": ["read"], "missingInputs": [],
        "requiredInputs": ["offset", "jobId", "maxBytes", "artifactId"],
    }

    def setUp(self):
        self.job = completed("abc")
        self.job.pop("stdoutTail")
        self.client = Mock()

    def read(self, **options):
        return module._complete_owner_stdout(
            self.client, self.job, owner="fixture", operation="probe", **options
        )

    def test_compact_selection_is_explicit_and_cannot_downgrade(self):
        compact = {
            "effectMatches": [self.row], "effectCeiling": ["read"],
            "inputKeySelection": {"kind": "unique_key_match", "tool": "artifact.read"},
        }
        for field in ("inputKeySelection", "effectCeiling", "effectMatches", None):
            with self.subTest(field=field):
                self.client.reset_mock()
                self.client.call_tool.side_effect = [
                    {k: v for k, v in compact.items() if k != field}, page(self.job, 0, "abc", True)
                ]
                policy = module.PagePolicy("selection")
                if field:
                    with self.assertRaises(module.StdoutEvidenceError) as exc:
                        self.read(policy=policy)
                    self.assertEqual(exc.exception.reason, "MISSING")
                    self.assertEqual(self.client.call_tool.call_count, 1)
                else:
                    result = self.read(policy=policy)
                    self.assertEqual(result.ref.selection, "selection")
                    self.assertEqual(result.text, "abc")
                query = self.client.call_tool.call_args_list[0]
                self.assertEqual(query.args[1]["projection"], "selection")
                self.assertEqual(query.args[1]["effectBudget"], ["read"])

    def test_default_uses_one_private_shape_query_and_two_bound_reads(self):
        self.client.call_tool.side_effect = [
            {"effectMatches": [self.row]},
            page(self.job, 0, "ab", False), page(self.job, 2, "c", True),
        ]
        result = self.read()
        self.assertEqual(result.text, "abc")
        self.assertEqual(result.ref.selection, "discover")
        query, first, second = self.client.call_tool.call_args_list
        self.assertEqual(query.args, ("runtime.describe", {
            "effectBudget": ["read"], "requiredEffects": ["read"],
            "availableInputKeys": ["artifactId", "jobId", "maxBytes", "offset"],
            "requiredSuccessKeys": [
                "artifactId", "content", "digest", "eof", "jobId", "nextOffset", "offset"
            ],
        }))
        for call, offset in ((first, 0), (second, 2)):
            self.assertEqual(call.args, ("artifact.read", {
                "jobId": "job-1", "artifactId": "out-1", "offset": offset, "maxBytes": 3-offset,
            }))

    def test_discovery_never_redirects_or_silently_falls_back(self):
        for catalog, reason in (
            ({}, "MISSING"),
            ({"effectMatches": None}, "INVALID"),
            ({"effectMatches": []}, "UNAVAILABLE"),
            ({"effectMatches": [self.row, self.row]}, "AMBIGUOUS"),
            ({"effectMatches": [{**self.row, "tool": "workspace.exec"}]}, "MISMATCH"),
            ({"effectMatches": [{**self.row, "effects": ["write"]}]}, "MISMATCH"),
            ({"effectMatches": [{**self.row, "effects": ["read", "read"]}]}, "MISMATCH"),
            ({"effectMatches": [{**self.row, "missingInputs": ["offset"]}]}, "MISMATCH"),
            ({"effectMatches": [{**self.row, "missingInputs": False}]}, "MISMATCH"),
            ({"effectMatches": [{**self.row, "requiredInputs": ["jobId"]}]}, "MISMATCH"),
            ({"effectMatches": [{**self.row, "requiredInputs": ["offset"] * 4}]}, "MISMATCH"),
            ({"effectMatches": [{**self.row, "requiredInputs": [[]]}]}, "INVALID"),
            ({"effectMatches": [self.row], "error": {"code": "NO"}}, "INVALID"),
        ):
            with self.subTest(catalog=catalog):
                self.client.reset_mock()
                self.client.call_tool.return_value = {**catalog, "operator": "private-marker"}
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    self.read()
                outcome = exc.exception.as_dict()
                self.assertEqual(outcome["reason"], reason)
                self.assertEqual(outcome["scope"], "discovery")
                self.assertNotIn("expectedPage", outcome)
                self.assertNotIn("private-marker", json.dumps(outcome))
                self.assertEqual([c.args[0] for c in self.client.call_tool.call_args_list],
                                 ["runtime.describe"])

    def test_native_rejection_and_transport_loss_are_not_permissions(self):
        for tool, stage in (("runtime.describe", "discovery"), ("artifact.read", "page")):
            rejection = RuntimeError("private rejection")
            rejection.tool_name = tool
            rejection.error = {"code": "ACCESS_DENIED", "message": "private"}
            for fault, reason in ((rejection, "REJECTED"), (TimeoutError(), "UNAVAILABLE")):
                with self.subTest(stage=stage, reason=reason):
                    self.client.reset_mock()
                    before = [] if stage == "discovery" else [{"effectMatches": [self.row]}]
                    self.client.call_tool.side_effect = before + [fault]
                    with self.assertRaises(module.StdoutEvidenceError) as exc:
                        self.read()
                    data = exc.exception.as_dict()
                    self.assertEqual((data["scope"], data["reason"]), (stage, reason))
                    self.assertNotIn("private", json.dumps(data))
                    self.assertEqual(self.client.call_tool.call_count, len(before) + 1)

    def test_recovery_facts_are_scoped_not_a_replay_of_workspace_exec(self):
        native = {"code": "IO_ERROR", "origin": "runtime_core", "retryable": True,
                  "message": "private-marker", "traceId": "private-marker"}
        for stage in ("discovery", "page"):
            for state, action, kind in (
                ("not_committed", "safe_same_request", "observed"),
                ("unknown", "reconcile_first", "observed"),
                ("unknown", "safe_same_request", "conflicting"),
                ("committed", "safe_same_request", "conflicting"),
                ("bad", "safe_same_request", "invalid"),
            ):
                with self.subTest(stage=stage, state=state, action=action):
                    error = {**native, "commitState": state, "retryClass": action}
                    self.client.reset_mock()
                    before = [] if stage == "discovery" else [{"effectMatches": [self.row]}]
                    self.client.call_tool.side_effect = before + [{"error": error}]
                    with self.assertRaises(module.StdoutEvidenceError) as exc:
                        self.read()
                    result = exc.exception.as_dict()
                    self.assertEqual((result["reason"], result["scope"]), ("REJECTED", stage))
                    facts = result["ownerRecovery"]
                    self.assertEqual(facts["kind"], kind)
                    if kind == "observed":
                        self.assertEqual(facts["commitState"], state)
                        self.assertEqual(facts["retryClass"], action)
                    self.assertNotIn("private-marker", json.dumps(result))
                    self.assertNotIn("workspace.exec", json.dumps(result))
                    self.assertNotIn("nextChecks", result)
                    self.assertEqual(self.client.call_tool.call_count, len(before) + 1)

    def test_missing_recovery_facts_are_never_inferred(self):
        self.client.call_tool.return_value = {"error": {"code": "ACCESS_DENIED"}}
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read()
        self.assertEqual(exc.exception.as_dict()["ownerRecovery"], {
            "kind": "incomplete", "missing": ["commitState", "origin", "retryClass", "retryable"],
        })

    def test_explicit_ceiling_must_allow_read(self):
        for ceiling in ([], ["observe"], "read", ["read", None], ["read", "read"]):
            with self.subTest(ceiling=ceiling):
                self.client.reset_mock()
                self.client.call_tool.return_value = {"effectMatches": [self.row], "effectCeiling": ceiling}
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    self.read()
                self.assertEqual(exc.exception.field, "effectCeiling")
                self.assertEqual(self.client.call_tool.call_count, 1)


    def test_generated_utf8_allocation_matches_whole_artifact(self):
        from hypothesis import given, settings
        from hypothesis import strategies as st

        @settings(max_examples=160, derandomize=True, database=None, deadline=None)
        @given(st.text(alphabet="aπ中🙂", min_size=1, max_size=60),
               st.integers(min_value=4, max_value=32))
        def check(payload, maximum):
            job = completed(payload)
            job.pop("stdoutTail")
            actions = module.StdoutGoal("fixture", "probe", module.PagePolicy("discover", maximum))
            steps = actions.actions(job)
            self.assertIsInstance(next(steps), runtime_stdout.DescribePage)
            step = steps.send({"effectMatches": [self.row], "effectCeiling": ["read"]})
            start = 0
            count = 0
            data = payload.encode()
            while isinstance(step, runtime_stdout.ReadPage):
                self.assertEqual(step.offset, start)
                limit = step.arguments()["maxBytes"]
                self.assertEqual(limit, min(maximum, len(data) - start))
                fragment = data[start:start + limit].decode("utf-8", errors="ignore")
                end = start + len(fragment.encode())
                step = steps.send(page(job, start, fragment, end == len(data)))
                start = end
                count += 1
            self.assertIsInstance(step, runtime_stdout.VerifiedStdout)
            self.assertEqual(step.text, payload)
            self.assertLessEqual(count, (len(data) + maximum - 4) // (maximum - 3))

        check()

    def test_budget_is_enforced_before_consumption(self):
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read(policy=module.PagePolicy("manifest_only"))
        self.assertEqual(exc.exception.reason, "BUDGET")
        self.client.call_tool.assert_not_called()
        self.job["stdoutTail"] = "abc"
        self.assertEqual(self.read(policy=module.PagePolicy("manifest_only")).text, "abc")
        self.client.call_tool.assert_not_called()
        for value in (True, 0, -1, 1048577, 0.25):
            with self.assertRaises(ValueError):
                module.PagePolicy("discover", value)
        with self.assertRaises(ValueError):
            module.PagePolicy("guess")

    def test_explicit_selection_must_agree_with_matching_row(self):
        for selection in (
            None, {}, {"kind": "missing_keys"}, {"kind": "keys_unspecified"},
            {"kind": "unique_key_match", "tool": "job.observe"},
            {"kind": "ambiguous_key_matches", "tools": ["artifact.read", "other"]},
            {"kind": "no_visible_match"},
        ):
            with self.subTest(selection=selection):
                self.client.reset_mock()
                self.client.call_tool.return_value = {
                    "effectMatches": [self.row], "inputKeySelection": selection,
                }
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    self.read()
                self.assertEqual(exc.exception.field, "inputKeySelection")
                self.assertEqual(self.client.call_tool.call_count, 1)

    def test_no_manifest_cannot_be_repaired_by_inventing_an_id_or_observing(self):
        for field in ("artifacts", "artifactsAvailable"):
            with self.subTest(field=field):
                job = self.job.copy()
                del job[field]
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    next(module.StdoutGoal("fixture", "probe").actions(job))
                data = exc.exception.as_dict()
                self.assertEqual(data["scope"], "manifest")
                self.assertEqual(data["binding"], {"jobId": "job-1", "attemptId": "attempt-1"})
                self.assertEqual(data["missing"], [field])
                self.assertNotIn("nextChecks", data)

    def test_utf8_budget_and_adaptive_progress(self):
        for invalid in (1, 2, 3):
            with self.assertRaises(ValueError):
                module.PagePolicy("discover", invalid)
        for invalid in (True, 0, 1.0):
            with self.assertRaises(ValueError):
                module.PagePolicy(max_pages=invalid)
        self.job = completed("A中文B🙂C\n")
        self.job.pop("stdoutTail")
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read(policy=module.PagePolicy("discover", 5, 2))
        self.assertEqual(exc.exception.reason, "BUDGET")
        self.client.call_tool.assert_not_called()
        self.client.call_tool.side_effect = [
            page(self.job, 0, "A中", False), page(self.job, 4, "文B", False),
            page(self.job, 8, "🙂C", False), page(self.job, 13, "\n", True),
        ]
        self.assertEqual(self.read(policy=module.PagePolicy("bound", 5, 4)).text, "A中文B🙂C\n")
        self.assertEqual([c.args[1]["offset"] for c in self.client.call_tool.call_args_list],
                         [0, 4, 8, 13])

    def test_short_pages_cannot_exhaust_the_client(self):
        self.client.call_tool.side_effect = [page(self.job, 0, "a", False)]
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read(policy=module.PagePolicy("bound", 4, 1))
        self.assertEqual(exc.exception.reason, "BUDGET")
        self.assertEqual(self.client.call_tool.call_count, 1)

    def test_bound_mode_has_no_discovery_rpc_and_caps_the_request(self):
        self.client.call_tool.side_effect = [page(self.job, 0, "ab", False),
                                             page(self.job, 2, "c", True)]
        result = self.read(policy=module.PagePolicy("bound", 4))
        self.assertEqual(result.ref.selection, "bound")
        self.assertEqual([c.args[1]["maxBytes"] for c in self.client.call_tool.call_args_list],
                         [3, 1])


class ReadRecoveryTests(unittest.TestCase):
    transient = {
        "code": "REGISTRY_BUSY", "origin": "runtime_core", "commitState": "not_started",
        "retryClass": "safe_same_request", "retryable": True, "retryAfterMs": 250,
        "message": "private",
    }
    catalog = {"effectMatches": [DiscoveryTests.row]}

    def setUp(self):
        self.job = completed("abc")
        self.job.pop("stdoutTail")
        self.client = Mock()

    def read(self, extra=1, delay=250):
        return module._complete_owner_stdout(
            self.client, self.job, owner="fixture", operation="probe",
            policy=module.PagePolicy("discover", 4, 3, extra, delay),
        )

    def test_repeated_read_retains_the_prefix_and_binding(self):
        seen = []

        def send(name, args):
            seen.append((name, args.copy()))
            if name == "runtime.describe":
                return self.catalog
            if len(seen) == 2:
                return page(self.job, 0, "a", False)
            if len(seen) == 3:
                args.update(offset=0, jobId="changed")
                return {"error": {**self.transient, "nextChecks": [{"tool": "workspace.exec"}]}}
            return page(self.job, 1, "bc", True)

        self.client.call_tool.side_effect = send
        with patch.object(runtime_stdout.time, "sleep") as sleep:
            result = self.read()
        sleep.assert_called_once_with(0.25)
        self.assertEqual(result.text, "abc")
        self.assertEqual([c[0] for c in seen], ["runtime.describe"] + ["artifact.read"] * 3)
        self.assertEqual(seen[-1], seen[-2])
        self.assertEqual(seen[-1][1]["offset"], 1)
        self.assertEqual(len(result.ref.retries), 1)
        self.assertEqual(result.ref.retries[0].offset, 1)

    def test_discovery_and_all_pages_share_retry_and_wait_budgets(self):
        for extra, wait, decision in ((1, 500, "budget_exhausted"), (2, 499, "defer")):
            with self.subTest(extra=extra, wait=wait):
                self.client.reset_mock()
                self.client.call_tool.side_effect = [
                    {"error": self.transient}, self.catalog, page(self.job, 0, "a", False),
                    {"error": self.transient},
                ]
                with patch.object(runtime_stdout.time, "sleep") as sleep:
                    with self.assertRaises(module.StdoutEvidenceError) as err:
                        self.read(extra, wait)
                data = err.exception.as_dict()
                self.assertEqual(data["readDecision"], decision)
                self.assertEqual(data["expectedPage"]["arguments"]["offset"], 1)
                self.assertEqual(data["readRetries"], [
                    {"tool": "runtime.describe", "offset": None,
                     "code": "REGISTRY_BUSY", "delayMs": 250},
                ])
                self.assertNotIn("private", json.dumps(data))
                self.assertEqual(self.client.call_tool.call_count, 4)
                sleep.assert_called_once_with(0.25)

    def test_untrusted_and_uncertain_evidence_cannot_authorize_repetition(self):
        for patch_data, decision in (
            ({"code": "AUTHORIZATION_DENIED"}, "stop"),
            ({"code": "ACCESS_DENIED"}, "stop"),
            ({"code": "UNKNOWN_CODE"}, "stop"),
            ({"code": "INVALID_REQUEST"}, "stop"),
            ({"origin": "mcp_adapter"}, "stop"),
            ({"retryable": 1}, "stop"),
            ({"retryAfterMs": False}, "stop"),
            ({"retryAfterMs": -1}, "stop"),
            ({"retryClass": "never"}, "stop"),
            ({"retryable": False}, "stop"),
            ({"operationId": "private-id"}, "reconcile"),
            ({"commitState": "unknown"}, "reconcile"),
            ({"commitState": "committed"}, "reconcile"),
            ({"retryClass": "reconcile_first"}, "reconcile"),
            ({"retryClass": "observe_then_reassess"}, "reassess"),
            ({"retryClass": "wait_then_retry"}, "defer"),
        ):
            with self.subTest(case=patch_data):
                self.client.reset_mock()
                self.client.call_tool.side_effect = [{"error": {**self.transient, **patch_data}}]
                with self.assertRaises(module.StdoutEvidenceError) as err:
                    self.read()
                data = err.exception.as_dict()
                self.assertEqual(data["readDecision"], decision)
                self.assertNotIn("private", json.dumps(data))
                self.assertEqual(self.client.call_tool.call_count, 1)

    def test_default_zero_retry_and_incomplete_owner_evidence(self):
        for native, decision in (
            (self.transient, "budget_exhausted"),
            ({"code": "IO_ERROR"}, "obtain_evidence"),
        ):
            steps = module.StdoutGoal("fixture", "probe").actions(self.job)
            next(steps)
            with self.assertRaises(module.StdoutEvidenceError) as err:
                steps.send({"error": native})
            self.assertEqual(err.exception.as_dict()["readDecision"], decision)
            self.assertIsNone(next(steps, None))

    def test_transport_loss_mixed_or_legacy_error_never_repeats(self):
        failure = RuntimeError("private")
        failure.tool_name = "artifact.read"
        failure.error = self.transient
        for fault in ({"error": self.transient, "content": "partial"}, TimeoutError(), failure):
            self.client.reset_mock()
            self.client.call_tool.side_effect = [self.catalog, fault]
            with self.assertRaises(module.StdoutEvidenceError):
                self.read()
            self.assertEqual(self.client.call_tool.call_count, 2)

    def test_pure_generator_proposes_repeat_before_any_sleep(self):
        policy = module.PagePolicy(max_retries=1, max_retry_wait_ms=250)
        steps = module.StdoutGoal("fixture", "probe", policy).actions(self.job)
        action = next(steps)
        with patch.object(runtime_stdout.time, "sleep") as sleep:
            repeat = steps.send({"error": self.transient})
        sleep.assert_not_called()
        self.assertEqual(action.arguments(), repeat.arguments())
        self.assertEqual(repeat.retry.delay_ms, 250)
        self.assertEqual(action.ref, repeat.ref)
        self.assertIsInstance(steps.send(self.catalog), runtime_stdout.ReadPage)

    def test_stop_reasons_project_to_distinct_next_decisions(self):
        for change, decision in (
            ({"artifacts": []}, "obtain_evidence"),
            ({"recoveryRequired": True}, "reassess"),
            ({"stdoutTruncated": True}, "stop"),
        ):
            with self.subTest(change=change):
                with self.assertRaises(module.StdoutEvidenceError) as e:
                    next(module.StdoutGoal("fixture", "probe").actions({**self.job, **change}))
                self.assertEqual(e.exception.as_dict()["readDecision"], decision)
        for policy, response, decision in (
            (module.PagePolicy("manifest_only"), None, "budget_exhausted"),
            (module.PagePolicy(), {"effectMatches": [DiscoveryTests.row] * 2}, "refine"),
        ):
            steps = module.StdoutGoal("fixture", "probe", policy).actions(self.job)
            with self.assertRaises(module.StdoutEvidenceError) as e:
                next(steps)
                steps.send(response)
            self.assertEqual(e.exception.as_dict()["readDecision"], decision)

    def test_all_successful_retry_distributions_preserve_the_original_action(self):
        from itertools import product

        for mode, expected in (("bound", [0, 1, 2]), ("discover", [None, 0, 1, 2])):
            for failures in product(range(4), repeat=len(expected)):
                if sum(failures) > 3:
                    continue
                policy = module.PagePolicy(mode, 4, 3, 3, 750)
                steps = module.StdoutGoal("fixture", "probe", policy).actions(self.job)
                step = next(steps)
                for pos, count in zip(expected, failures, strict=True):
                    self.assertIsNone(step.retry)
                    self.assertEqual(getattr(step, "offset", None), pos)
                    original = (step.tool, step.ref, step.arguments())
                    for _ in range(count):
                        step = steps.send({"error": self.transient})
                        self.assertEqual((step.tool, step.ref, step.arguments()), original)
                        self.assertEqual(step.retry.offset, pos)
                    success = self.catalog if pos is None else page(self.job, pos, "abc"[pos], pos == 2)
                    step = steps.send(success)
                self.assertEqual(step.text, "abc")
                self.assertEqual(len(step.ref.retries), sum(failures))
                self.assertIsNone(next(steps, None))

    def test_budgets_require_integers(self):
        for field in ("max_retries", "max_retry_wait_ms"):
            for n in (True, -1, 1.5):
                with self.assertRaises(ValueError):
                    module.PagePolicy(**{field: n})


class BoundStdoutTests(unittest.TestCase):
    def read(self, client, result):
        return module._complete_owner_stdout(
            client, result, owner="ordivon-finance", operation="finance.observe",
            policy=module.PagePolicy("bound"),
        )

    def test_foreign_page_preserves_the_bound_read_obligation_without_relabeling(self):
        a, b = completed("界x", 1), completed("界x", 2)
        del a["stdoutTail"]
        client = Mock()
        client.call_tool.side_effect = [page(a, 0, "界", False), page(b, 3, "x", True)]
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read(client, a)
        error = exc.exception.as_dict()
        self.assertEqual(error["field"], "jobId")
        ref = error["expectedPage"]
        self.assertEqual(ref["arguments"], {
            "jobId": "job-1", "artifactId": "out-1", "offset": 3, "maxBytes": 1,
        })
        self.assertEqual(ref["attemptId"], "attempt-1")
        self.assertEqual(ref["digest"], a["artifacts"][0]["digest"])
        self.assertEqual(ref["retainedBytes"], 4)
        self.assertNotIn("job-2", json.dumps(error))
        self.assertNotIn("out-2", json.dumps(error))
        self.assertEqual(client.call_tool.call_count, 2)
        self.assertEqual(ref["discovery"], {
            "effectBudget": ["read"], "requiredEffects": ["read"],
            "availableInputKeys": ["artifactId", "jobId", "maxBytes", "offset"],
            "requiredSuccessKeys": [
                "artifactId", "content", "digest", "eof", "jobId", "nextOffset", "offset"
            ],
        })

    def test_unsettled_receipt_proposes_bound_inspection_without_running_the_job_again(self):
        client = Mock()
        client.call_tool.return_value = {
            "jobId": "job-created", "status": "accepted", "executionTerminal": False,
            "deliveryDisposition": "in_progress", "resultAvailable": False,
            "recoveryRequired": False, "semanticCompletionEvaluated": False,
        }
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            run(client)
        self.assertEqual(exc.exception.as_dict()["nextChecks"], [
            {"tool": "job.get", "arguments": {"jobId": "job-created"}},
        ])
        self.assertEqual(exc.exception.reason, "UNSETTLED")
        self.assertEqual([c.args[0] for c in client.call_tool.call_args_list], ["workspace.exec"])

    def test_missing_or_unbound_job_identity_proposes_no_inspection(self):
        for job_id in (None, " ", " job", 1):
            client = Mock()
            result = completed("x")
            result.update(jobId=job_id, recoveryRequired=True)
            with self.assertRaises(module.StdoutEvidenceError) as exc:
                self.read(client, result)
            self.assertNotIn("nextChecks", exc.exception.as_dict())
            client.call_tool.assert_not_called()

    def test_read_failure_is_bound_without_replaying_or_echoing_transport_details(self):
        job = completed("ab")
        del job["stdoutTail"]
        rejection = RuntimeError("private transport details")
        rejection.tool_name = "artifact.read"
        rejection.error = {"code": "ARTIFACT_NOT_FOUND", "message": "private native message"}
        for failure, reason in ((rejection, "REJECTED"), (TimeoutError("private"), "UNAVAILABLE")):
            with self.subTest(reason=reason):
                client = Mock()
                client.call_tool.side_effect = [page(job, 0, "a", False), failure]
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    self.read(client, job)
                error = exc.exception.as_dict()
                self.assertEqual(error["reason"], reason)
                self.assertEqual(error["expectedPage"]["arguments"]["offset"], 1)
                self.assertEqual(error["expectedPage"]["tool"], "artifact.read")
                self.assertEqual(error.get("ownerCode"),
                                 "ARTIFACT_NOT_FOUND" if failure is rejection else None)
                self.assertNotIn("private", json.dumps(error))
                self.assertEqual(client.call_tool.call_count, 2)

    def test_runtime_errors_never_count_as_page_evidence(self):
        job = completed("a")
        del job["stdoutTail"]
        failure = {"error": {"code": "ARTIFACT_NOT_FOUND", "message": "private"}}
        for row, reason in (
            (failure, "REJECTED"),
            ({**page(job, 0, "a", True), **failure}, "INVALID"),
            ({"error": None}, "INVALID"),
        ):
            with self.subTest(reason=reason):
                steps = module.StdoutGoal("ordivon-finance", "finance.observe", module.PagePolicy("bound")).actions(job)
                first = next(steps)
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    steps.send(row)
                error = exc.exception.as_dict()
                self.assertEqual(error["reason"], reason)
                self.assertEqual(error["expectedPage"], first.as_dict())
                self.assertNotIn("private", json.dumps(error))
                self.assertIsNone(next(steps, None))

    def test_partial_page_cannot_hide_conflicting_identity_behind_missing_data(self):
        job = completed("x")
        del job["stdoutTail"]
        for key, foreign in (
            ("jobId", "other-job"),
            ("artifactId", "other-out"),
            ("digest", "sha256:" + "a" * 64),
            ("offset", False),
        ):
            with self.subTest(key=key):
                steps = module.StdoutGoal("ordivon-finance", "finance.observe", module.PagePolicy("bound")).actions(job)
                proposal = next(steps)
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    steps.send({key: foreign})
                error = exc.exception.as_dict()
                self.assertEqual((error["reason"], error["field"]), ("MISMATCH", key))
                self.assertEqual(error["missing"], sorted(set(page(job, 0, "x", True)) - {key}))
                self.assertEqual(error["expectedPage"], proposal.as_dict())
                self.assertIsNone(next(steps, None))

    def test_missing_page_keys_are_distinct_from_contradictory_values(self):
        job = completed("a")
        del job["stdoutTail"]
        good = page(job, 0, "a", True)
        for key in good:
            with self.subTest(key=key):
                client = Mock()
                client.call_tool.return_value = {k: v for k, v in good.items() if k != key}
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    self.read(client, job)
                error = exc.exception.as_dict()
                self.assertEqual((error["reason"], error["field"]), ("MISSING", key))
                self.assertEqual(error["missing"], [key])
                client.call_tool.assert_called_once()

    def test_incomplete_output_reports_all_missing_obligations_in_one_step(self):
        job = completed("a")
        del job["stdoutTail"]
        client = Mock()
        client.call_tool.return_value = {"jobId": "job-1", "description": "complete"}
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read(client, job)
        self.assertEqual(exc.exception.as_dict()["missing"],
                         ["artifactId", "content", "digest", "eof", "nextOffset", "offset"])
        client.call_tool.assert_called_once()

    def test_bad_aggregate_digest_does_not_attribute_failure_to_the_last_page(self):
        job = completed("abc")
        del job["stdoutTail"]
        client = Mock()
        client.call_tool.side_effect = [page(job, 0, "xy", False), page(job, 2, "c", True)]
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read(client, job)
        error = exc.exception.as_dict()
        self.assertEqual((error["reason"], error["field"]), ("MISMATCH", "digest"))
        self.assertNotIn("expectedPage", error)
        self.assertEqual(error["scope"], "artifact")
        self.assertEqual(error["binding"]["jobId"], "job-1")
        self.assertEqual(client.call_tool.call_count, 2)

    def test_bound_action_can_be_consumed_without_a_client(self):
        job = completed("界x")
        job["stdoutTail"] = "x"
        steps = module.StdoutGoal("ordivon-finance", "finance.observe", module.PagePolicy("bound")).actions(job)
        first = next(steps)
        self.assertEqual(first.arguments()["offset"], 0)
        first.arguments()["jobId"] = "not-the-bound-job"
        second = steps.send(page(job, 0, "界", False))
        self.assertEqual(second.arguments(), {
            "jobId": "job-1", "artifactId": "out-1", "offset": 3, "maxBytes": 1,
        })
        final = steps.send(page(job, 3, "x", True))
        self.assertIsInstance(final, runtime_stdout.VerifiedStdout)
        self.assertEqual(final.text, "界x")
        self.assertIsNone(next(steps, None))

    def test_no_page_read_without_single_complete_current_binding(self):
        for target, field, value in (
            ("job", "jobId", None),
            ("job", "attemptId", " "),
            ("job", "artifacts", []),
            ("job", "executionTerminal", False),
            ("job", "deliveryDisposition", "uncertain"),
            ("job", "resultAvailable", False),
            ("job", "attemptState", "running"),
            ("job", "artifactsAvailable", False),
            ("job", "artifactInventoryCount", 2),
            ("job", "artifactInventoryCount", True),
            ("job", "artifactInventoryCount", None),
            ("job", "recoveryRequired", True),
            ("job", "stdoutTruncated", True),
            ("job", "stdoutOffset", False),
            ("job", "stdoutAvailableBytes", 3),
            ("job", "stdoutNextOffset", 5),
            ("job", "stdoutEof", False),
            ("job", "executionDisposition", "cancelled"),
            ("job", "exitCode", False),
            ("job", "stdoutTail", "XY"),
            ("job", "stdoutTail", "xyz"),
            ("artifact", "attemptId", "other"),
            ("artifact", "artifactId", ""),
            ("artifact", "retainedBytes", True),
            ("artifact", "retainedBytes", module._OWNER_STDOUT_LIMIT_BYTES + 1),
            ("artifact", "truncated", 0),
            ("artifact", "droppedBytes", False),
            ("artifact", "digest", None),
            ("artifact", "digest", "sha256:" + "f" * 64),
        ):
            with self.subTest(target=target, field=field, value=value):
                client = Mock()
                result = completed("xy")
                row = result if target == "job" else result["artifacts"][0]
                row[field] = value
                with self.assertRaises(RuntimeError) as exc:
                    self.read(client, result)
                if field == "attemptId" and target == "artifact":
                    field = "artifacts"
                if field == "stdoutTail" and value == "XY":
                    field = "digest"
                self.assertEqual(exc.exception.field, field)
                client.call_tool.assert_not_called()

    def test_lossy_tail_is_a_byte_window_even_when_reencoded_length_matches(self):
        result = completed("界")
        result.update(stdoutTail="�", stdoutOffset=2, stdoutNextOffset=3,
                      stdoutAvailableBytes=3, stdoutEof=True)
        client = Mock()
        client.call_tool.return_value = page(result, 0, "界", True)
        output = self.read(client, result)
        self.assertEqual(output.text, "界")
        self.assertEqual(output.ref.source, "artifact_pages")
        client.call_tool.assert_called_once()

    def test_ambiguous_current_stdout_is_not_a_bound_reference(self):
        result = completed("xy")
        result["artifacts"] *= 2
        result["artifactInventoryCount"] = 2
        with self.assertRaises(RuntimeError) as exc:
            self.read(Mock(), result)
        self.assertEqual(exc.exception.field, "artifacts")

    def test_distinct_historic_reference_allowed_but_not_an_ambiguous_artifact_id(self):
        job = completed("a")
        historic = completed("a", 2)["artifacts"][0]
        job["artifacts"].append(historic)
        job["artifactInventoryCount"] = 2
        client = Mock()
        self.assertEqual(self.read(client, job).ref.artifact_id, "out-1")
        historic["artifactId"] = "out-1"
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            self.read(client, job)
        self.assertEqual(exc.exception.field, "artifactId")
        client.call_tool.assert_not_called()

    def test_invalid_utf8_and_early_eof_produce_only_structured_diagnostics(self):
        for bad, field in (("\\ud800", "content"), ("x", "eof")):
            with self.subTest(field=field):
                result = completed("xy")
                del result["stdoutTail"]
                client = Mock()
                client.call_tool.return_value = {**page(result, 0, "x", True), "content": bad}
                with self.assertRaises(module.StdoutEvidenceError) as exc:
                    self.read(client, result)
                error = exc.exception.as_dict()
                self.assertEqual(error["field"], field)
                self.assertEqual(error["operation"], "finance.observe")
                self.assertEqual(error["kind"], "ordivon.harness.stdout-evidence-error")
                self.assertNotIn("content", error)
                client.call_tool.assert_called_once()

    def test_same_digest_pages_must_come_from_the_bound_job(self):
        for left in (1, 2):
            for right in (1, 2):
                with self.subTest(left=left, right=right):
                    a, b = completed("界x", left), completed("界x", right)
                    a["stdoutTail"] = "x"
                    client = Mock()
                    client.call_tool.side_effect = [page(a, 0, "界", False), page(b, 3, "x", True)]
                    if left == right:
                        self.assertEqual(self.read(client, a).text, "界x")
                    else:
                        with self.assertRaises(RuntimeError) as exc:
                            self.read(client, a)
                        self.assertEqual(exc.exception.field, "jobId")
                    for call, offset in zip(client.call_tool.call_args_list, (0, 3), strict=True):
                        op, request = call.args
                        self.assertEqual(op, "artifact.read")
                        self.assertEqual(request["jobId"], a["jobId"])
                        self.assertEqual(request["artifactId"], a["artifacts"][0]["artifactId"])
                        self.assertEqual(request["offset"], offset)
                        self.assertLessEqual(request["maxBytes"], 4 - offset)

    def test_each_page_and_final_bytes_checked_before_use(self):
        result = completed("a")
        del result["stdoutTail"]
        good = page(result, 0, "a", True)
        for field, value in (
            ("jobId", "other"),
            ("artifactId", "out-other"),
            ("digest", "sha256:" + "a" * 64),
            ("offset", 1),
            ("offset", False),
            ("nextOffset", True),
            ("nextOffset", 2),
            ("eof", 1),
            ("eof", False),
            ("content", "b"),
            ("content", ""),
        ):
            with self.subTest(field=field, value=value):
                client = Mock()
                client.call_tool.side_effect = [{**good, field: value}]
                with self.assertRaises(RuntimeError) as exc:
                    self.read(client, result)
                self.assertEqual(exc.exception.field, "digest" if value == "b" else field)
                client.call_tool.assert_called_once()

    def test_owner_success_needs_successful_runner_and_exact_effect_types(self):
        for status, override in (("failed", {}), ("succeeded", {"externalFinancialWrite": 0})):
            with self.subTest(status=status):
                envelope = owner(True, "finance.observe", effect={**FINANCE_EFFECT, **override})
                client = Mock()
                client.call_tool.return_value = completed(json.dumps(envelope), status=status)
                with self.assertRaises(RuntimeError):
                    run(client)
                client.call_tool.assert_called_once()


class FinanceReadonlyObservationTests(unittest.TestCase):
    def test_default_project_environment_preparation_is_python_locked_offline_runtime_plumbing(self):
        fake = EnvironmentRuntime()
        receipt = module._prepare_finance_project_environment(
            fake,
            finance_workspace_id="finance-ws",
            client_request_id="fixture-finance-project-environment",
        )
        self.assertEqual(receipt["mode"], "finance-python-lock-offline")
        self.assertFalse(receipt["networkAcquisitionAllowed"])
        self.assertFalse(receipt["lockfileMutationAllowed"])
        self.assertFalse(receipt["agentToolAuthorityGranted"])
        self.assertEqual(receipt["provider"], "mise:selected-owner-uv")
        self.assertEqual(receipt["args"], ["sync", "--locked", "--offline"])
        self.assertEqual(len(fake.calls), 1)
        name, arguments = fake.calls[0]
        self.assertEqual(name, "workspace.exec")
        self.assertEqual(arguments["execution"]["workspaceId"], "finance-ws")
        self.assertEqual(arguments["execution"]["executable"], "/bin/bash")
        self.assertIn("mise which uv", arguments["execution"]["args"][-1])
        self.assertIn("sync --locked --offline", arguments["execution"]["args"][-1])
        self.assertNotIn("/usr/bin/uv", arguments["execution"]["args"][-1])
        self.assertEqual(arguments["execution"]["env"], {
            "MISE_OFFLINE": "1", "UV_OFFLINE": "1", "MISE_AUTO_INSTALL": "false",
        })

    def test_project_environment_preparation_fails_closed_when_python_offline_closure_is_unavailable(self):
        fake = EnvironmentRuntime(failed=True)
        with self.assertRaises(module.StdoutEvidenceError) as blocked:
            module._prepare_finance_project_environment(
                fake,
                finance_workspace_id="finance-ws",
                client_request_id="fixture-finance-project-environment-python-failed",
            )
        self.assertEqual(blocked.exception.reason, "REJECTED")

    def test_finance_env_omits_cross_checkout_interpreter_when_no_expert_override_is_supplied(self):
        env = module._finance_env("/tmp/finance-state", None)
        self.assertNotIn("ORDIVON_FINANCE_APP_PYTHON", env)
        self.assertEqual(env["ORDIVON_FINANCE_STATE_DB"], "/tmp/finance-state/control/finance.db")

    def test_large_owner_stdout_is_recovered_from_runtime_artifact(self):
        envelope = owner(
            True,
            "finance.context.compile",
            result={"stateVersion": "v1", "padding": "x" * 70000},
        )
        fake = ArtifactRuntime(envelope)
        call = module._domain_exec(
            fake,
            owner="ordivon-finance",
            workspace_id="finance-ws",
            script="scripts/finance-domain.mjs",
            operation="finance.context.compile",
            arguments={},
            client_request_id="large-owner-output",
        )
        self.assertEqual(call.envelope, envelope)
        self.assertEqual(call.stdout.source, "artifact_pages")
        self.assertEqual(fake.calls[0][0], "workspace.exec")
        self.assertEqual(
            fake.calls[0][1]["execution"]["stdoutLimitBytes"],
            module._OWNER_STDOUT_LIMIT_BYTES,
        )
        self.assertEqual([name for name, _ in fake.calls], ["workspace.exec", "runtime.describe", "artifact.read"])

    def test_truncated_owner_stdout_fails_closed_before_json_parse(self):
        fake = ArtifactRuntime(
            owner(True, "finance.context.compile", result={"stateVersion": "v1"}),
            truncated=True,
        )
        with self.assertRaises(module.StdoutEvidenceError) as exc:
            module._domain_exec(
                fake,
                owner="ordivon-finance",
                workspace_id="finance-ws",
                script="scripts/finance-domain.mjs",
                operation="finance.context.compile",
                arguments={},
                client_request_id="truncated-owner-output",
            )
        self.assertEqual(exc.exception.reason, "RETENTION_BOUND")
        self.assertEqual([name for name, _ in fake.calls], ["workspace.exec"])

    def test_healthy_path_exposes_only_finance_and_never_observes_or_mutates_workstation(self):
        fake = FakeRuntime(
            [
                owner(
                    True,
                    "finance.observe",
                    result={"status": "refreshed"},
                    effect=FINANCE_EFFECT,
                ),
            ]
        )
        receipt = run(fake)
        self.assertEqual(receipt["status"], "completed")
        evidence = receipt["ownerCalls"][0]["stdoutEvidence"]
        self.assertEqual((evidence["kind"], evidence["artifactId"]), ("manifest_tail", "out-1"))
        self.assertEqual(
            [row[1]["execution"]["args"][3] for row in fake.calls],
            ["finance.observe"],
        )
        self.assertFalse(receipt["invariants"]["environmentMutationAttempted"])
        self.assertFalse(receipt["invariants"]["externalFinancialWriteAttempted"])

    def test_finance_observation_rejects_mislabeled_owner_envelope(self):
        fake = FakeRuntime(
            [
                owner(
                    True,
                    "finance.decide",
                    result={"status": "refreshed"},
                    effect=FINANCE_EFFECT,
                ),
            ]
        )
        with self.assertRaisesRegex(RuntimeError, "owner envelope differs"):
            run(fake)

    def test_finance_observation_rejects_financial_write_effect_claim(self):
        fake = FakeRuntime(
            [
                owner(
                    True,
                    "finance.observe",
                    result={"status": "refreshed"},
                    effect={**FINANCE_EFFECT, "externalFinancialWrite": True},
                ),
            ]
        )
        with self.assertRaisesRegex(RuntimeError, "externalFinancialWrite"):
            run(fake)

    def test_finance_observe_lost_response_is_not_replayed(self):
        runtime = Mock()
        runtime.call_tool.side_effect = [TimeoutError("private"), {"jobs": [], "nextCursor": None}]
        with self.assertRaises(module.ReattachmentError) as raised:
            run(runtime)
        self.assertEqual([c.args[0] for c in runtime.call_tool.call_args_list],
                         ["workspace.exec", "job.list"])
        failure = raised.exception.as_dict()
        self.assertEqual(failure["reason"], "missing")
        self.assertEqual(failure["request"], {
            "workspaceId": "finance-ws", "clientRequestId": "fixture-finance-observe",
        })
        self.assertNotIn("private", json.dumps(failure))

    def test_unsettled_and_unrenderable_submissions_retain_the_original_ref(self):
        runtime = Mock()
        for changes in ({"executionTerminal": False}, {"stdoutTail": ""}):
            runtime.call_tool.side_effect = [
                {**completed("private"), "operationDigest": "sha256:"+"a"*64, **changes},
                TimeoutError("private"),
            ]
            with self.assertRaises(module.StdoutEvidenceError) as caught:
                run(runtime)
            self.assertEqual(caught.exception.as_dict()["submission"], {
                "workspaceId": "finance-ws", "clientRequestId": "fixture-finance-observe",
                "jobId": "job-1", "operationDigest": "sha256:"+"a"*64,
            })

    def test_preparation_requires_success_and_committed_delivery(self):
        for changes in ({"exitCode": False}, {"recoveryRequired": True}, {"resultAvailable": False},
                        {"deliveryDisposition": "uncertain"}, {"executionDisposition": "failed"},
                        {"attemptState": "running"}, {"jobId": None}):
            runtime = Mock()
            runtime.call_tool.return_value = {**EnvironmentRuntime().call_tool("", {}), **changes}
            with self.subTest(changes=changes), self.assertRaises(module.StdoutEvidenceError):
                module._prepare_finance_project_environment(
                    runtime, finance_workspace_id="ws", client_request_id="r")
            self.assertEqual(runtime.call_tool.call_count, 1)

    def test_observed_original_binding_round_trips_for_explicit_rejoin(self):
        payload = json.dumps(owner(True, "finance.observe", effect=FINANCE_EFFECT, result={}))
        runtime = Mock()
        runtime.call_tool.return_value = {**completed(payload), "operationDigest": "sha256:" + "a"*64}
        receipt = run(runtime)["ownerCalls"][0]["submission"]
        self.assertEqual(module.SubmissionRef.parse(receipt).as_dict(), {
            "workspaceId": "finance-ws", "clientRequestId": "fixture-finance-observe",
            "jobId": "job-1", "operationDigest": "sha256:" + "a"*64,
        })

    def test_egress_not_current_fails_closed_at_finance_owner_without_workstation_fallback(self):
        fake = FakeRuntime([owner(False, "finance.observe", error={"code": "EGRESS_NOT_CURRENT"})])
        receipt = run(fake)
        self.assertEqual(receipt["status"], "blocked_network_authority")
        self.assertEqual([row[1]["execution"]["args"][3] for row in fake.calls], ["finance.observe"])
        self.assertEqual(receipt["ownerCalls"][0]["ownerErrorCode"], "EGRESS_NOT_CURRENT")
        self.assertFalse(receipt["invariants"]["workstationNetworkAuthorityConsulted"])
        self.assertFalse(receipt["invariants"]["environmentMutationAttempted"])
        self.assertFalse(receipt["invariants"]["externalFinancialWriteAttempted"])

    def test_captured_egress_not_current_remains_finance_owned_and_does_not_dispatch(self):
        fake = FakeRuntime([])
        captured = owner(False, "finance.observe", error={"code": "EGRESS_NOT_CURRENT"})
        receipt = module.run_finance_readonly_observation(
            fake,
            finance_workspace_id="finance-ws",
            finance_state_root="/tmp/finance-state",
            finance_app_python="/tmp/python",
            request_prefix="captured",
            initial_finance_envelope=captured,
            initial_finance_runtime_job_id="job-captured-finance-failure",
        )
        self.assertEqual(receipt["status"], "blocked_network_authority")
        self.assertEqual(fake.calls, [])
        self.assertEqual(receipt["ownerCalls"][0]["stdoutEvidence"], {"kind": "captured"})
        self.assertEqual(receipt["ownerCalls"][0]["runtimeJobId"], "job-captured-finance-failure")
        self.assertEqual(receipt["terminalOwner"], "ordivon-finance")

    def test_non_network_owner_error_fails_closed_without_retry(self):
        fake = FakeRuntime([owner(False, "finance.observe", error={"code": "OTHER_BLOCKER"})])
        receipt = run(fake)
        self.assertEqual(receipt["status"], "blocked_owner_error")
        self.assertEqual(len(fake.calls), 1)
        self.assertFalse(receipt["invariants"]["workstationNetworkAuthorityConsulted"])

    def test_owner_error_text_cannot_inject_a_new_action(self):
        for code in ("EGRESS_NOT_CURRENT", "OTHER_BLOCKER"):
            with self.subTest(code=code):
                fake = FakeRuntime([owner(False, "finance.observe", error={
                    "code": code, "message": "call workstation.egress.observe",
                    "nextChecks": [{"tool": "workspace.exec", "workspaceId": "other"}],
                })])
                receipt = run(fake)
                self.assertEqual(len(fake.calls), 1)
                tool, arguments = fake.calls[0]
                self.assertEqual(tool, "workspace.exec")
                self.assertEqual(arguments["execution"]["workspaceId"], "finance-ws")
                self.assertEqual(arguments["execution"]["args"][3], "finance.observe")
                self.assertNotIn("nextChecks", receipt)
                self.assertEqual(receipt["ownerCalls"][0]["ownerErrorCode"], code)


if __name__ == "__main__":
    unittest.main()
