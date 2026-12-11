from __future__ import annotations
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TemporalAgentAutomationContractTests(unittest.TestCase):
    def test_worker_registers_current_temporal_workflows(self):
        text = (ROOT / "scripts/temporal_agent_automation.py").read_text()
        for name in (
            "CAMPAIGN_MATERIALIZE_WORKFLOW",
            "MATERIALIZE_WORKFLOW",
            "AGENT_RECONCILE_WORKFLOW",
            "AGENT_CONTINUE_WORKFLOW",
        ):
            self.assertIn(f"@workflow.defn(name={name})", text)
        for retired in (
            "CAMPAIGN_BIRTH_WORKFLOW",
            "CampaignBirthWorkflow",
            "CampaignBirthInput",
            "max_concurrent_births",
            "prompt_file",
        ):
            self.assertNotIn(retired, text)
        tree = ast.parse(text)
        run_worker = next(
            node
            for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_worker"
        )
        worker_call = next(
            node
            for node in ast.walk(run_worker)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Worker"
        )
        workflows = next(kw.value for kw in worker_call.keywords if kw.arg == "workflows")
        self.assertIsInstance(workflows, ast.List)
        self.assertEqual(
            [elt.id for elt in workflows.elts if isinstance(elt, ast.Name)],
            [
                "CampaignMaterializeWorkflow",
                "MaterializeWorkflow",
                "AgentReconcileWorkflow",
                "AgentContinueWorkflow",
            ],
        )

    def test_campaign_materialization_admits_one_durable_parent(self):
        path = ROOT / "scripts/temporal_agent_automation_launch.py"
        text = path.read_text()
        campaign = text[
            text.index('if a.operation == "campaign-materialize":') : text.index(
                'elif a.operation == "materialize":'
            )
        ]
        self.assertNotIn("asyncio.gather(", campaign)
        self.assertIn("CAMPAIGN_MATERIALIZE_WORKFLOW", campaign)
        self.assertIn('"campaign:" + a.campaign_ref.removeprefix("sha256:")', campaign)
        self.assertIn("MaterializationInput(", campaign)
        self.assertIn("WorkflowIDReusePolicy.REJECT_DUPLICATE", text)
        self.assertIn("WorkflowIDConflictPolicy.USE_EXISTING", text)
        self.assertIn("except WorkflowAlreadyStartedError as error:", text)
        self.assertIn('"disposition": "existing"', text)

    def test_failed_continue_retry_preserves_logical_turn_and_uses_fresh_execution_identity(self):
        path = ROOT / "scripts/temporal_agent_automation_launch.py"
        text = path.read_text()
        tree = ast.parse(text)
        retry_fn = next(
            node
            for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_admit_failed_continue_retry"
        )
        uuid7_call = next(
            node
            for node in ast.walk(retry_fn)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "uuid"
            and node.func.attr == "uuid7"
        )
        self.assertIsNotNone(uuid7_call)
        retry_segment = ast.get_source_segment(text, retry_fn) or ""
        self.assertIn("WorkflowExecutionStatus.FAILED", retry_segment)
        self.assertIn('"retryStanding": "admitted-after-failed"', retry_segment)
        self.assertIn('"logicalWorkflowId": logical_workflow_id', retry_segment)
        self.assertIn("logical_workflow_id=turn_request_id", text.replace(" ", ""))
        self.assertIn("turn_request_id=turn_request_id", text.replace(" ", ""))
        self.assertIn('a.operation == "continue-retry"', text)
        self.assertIn('"continue-retry"', text)

    def test_effect_workflows_are_deterministic_shells_around_activities(self):
        path = ROOT / "scripts/temporal_agent_automation.py"
        text = path.read_text()
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name in {
                "OccurrenceMaterializeWorkflow",
                "AgentReconcileWorkflow",
                "AgentHumanResumeWorkflow",
                "AgentContinueWorkflow",
            }:
                segment = ast.get_source_segment(text, node) or ""
                self.assertNotIn("subprocess.", segment)
                self.assertNotIn("playwright", segment.lower())
                self.assertNotIn("BrowserlessAutomationService(", segment)
        self.assertIn("retry_policy=EFFECT_FENCED_RETRY", text)

    def test_activity_provider_effects_reenter_current_config_each_time(self):
        text = (ROOT / "scripts/temporal_agent_automation.py").read_text()
        segment = text[
            text.index("class BrowserlessActivities:") : text.index("EFFECT_FENCED_RETRY =")
        ]
        self.assertIn("self.config_path = config_path.resolve()", segment)
        self.assertIn(
            "return BrowserlessAutomationConfig.from_dict(_read_json(self.config_path))", segment
        )
        self.assertNotIn("self.effects =", segment)
        self.assertIn("with self._endpoint_lock(endpoint_id):", segment)
        self.assertIn("with _carrier_lease(candidate, endpoint_id, blocking=True):", segment)

    def test_only_narrow_transport_pre_effect_failures_auto_retry(self):
        path = ROOT / "scripts/temporal_agent_automation.py"
        tree = ast.parse(path.read_text())
        cls = next(
            n
            for n in tree.body
            if isinstance(n, ast.ClassDef) and n.name == "BrowserlessActivities"
        )
        fn = next(
            n
            for n in cls.body
            if isinstance(n, ast.FunctionDef) and n.name == "_pre_effect_auto_retryable"
        )
        fn.decorator_list = []
        ns = {}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), ns)
        retryable = ns["_pre_effect_auto_retryable"]
        self.assertTrue(
            retryable("Browserless/ChatGPT blocked before SEND: browserless-connect:TimeoutError")
        )
        self.assertTrue(
            retryable("Browserless/ChatGPT blocked before SEND: provider-navigation:TimeoutError")
        )
        for detail in (
            "Browserless/ChatGPT blocked before SEND: conversation-history-rate-limit-modal",
            "Browserless/ChatGPT blocked before SEND: composer-not-empty",
            "Browserless/ChatGPT blocked before SEND: already-generating",
            None,
        ):
            self.assertFalse(retryable(detail), detail)

    def test_temporal_sdk_is_pinned(self):
        self.assertEqual(
            (ROOT / "config/agent-automation-temporal-requirements.txt").read_text().splitlines(),
            [
                "temporalio==1.32.0",
                "rfc8785==0.1.4",
                "mcp==2.2.0",
                "httpx==0.28.1",
            ],
        )


if __name__ == "__main__":
    unittest.main()



class FailedContinueRetryInputIdentityTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _retry_function():
        from dataclasses import dataclass
        from types import SimpleNamespace
        import uuid

        path = ROOT / "scripts/temporal_agent_automation_launch.py"
        source = path.read_text()
        tree = ast.parse(source)
        retry_fn = next(
            node
            for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_admit_failed_continue_retry"
        )

        @dataclass(frozen=True)
        class ContinueInput:
            spec_path: str
            agent_id: str
            turn_request_id: str
            prompt: str
            campaign_ref: str | None = None

        admissions = []

        async def admit_workflow(client, workflow, value, *, workflow_id, task_queue):
            admissions.append(
                {
                    "workflow": workflow,
                    "value": value,
                    "workflowId": workflow_id,
                    "taskQueue": task_queue,
                }
            )
            return {"workflowId": workflow_id, "disposition": "admitted"}

        namespace = {
            "Client": object,
            "AgentContinueInput": ContinueInput,
            "WorkflowExecutionStatus": SimpleNamespace(FAILED="FAILED"),
            "AGENT_CONTINUE_WORKFLOW": "ordivon.agent.continue",
            "_admit_workflow": admit_workflow,
            "uuid": uuid,
        }
        exec(
            compile(ast.Module(body=[retry_fn], type_ignores=[]), str(path), "exec"),
            namespace,
        )
        return namespace["_admit_failed_continue_retry"], ContinueInput, admissions

    @staticmethod
    def _client(original):
        from types import SimpleNamespace

        class Handle:
            async def describe(self):
                return SimpleNamespace(status="FAILED", run_id="prior-run")

            async def fetch_history(self):
                started = SimpleNamespace(
                    input=SimpleNamespace(payloads=("frozen-input",))
                )
                event = SimpleNamespace(
                    workflow_execution_started_event_attributes=started
                )
                return SimpleNamespace(events=[event])

        class Converter:
            async def decode(self, payloads, type_hints=None):
                assert tuple(payloads) == ("frozen-input",)
                return [original]

        class Client:
            data_converter = Converter()

            def get_workflow_handle(self, workflow_id):
                return Handle()

        return Client()

    async def test_failed_retry_changed_frozen_input_holds_without_new_workflow(self):
        retry, ContinueInput, admissions = self._retry_function()
        original = ContinueInput(
            spec_path="/spec.json",
            agent_id="A01",
            turn_request_id="019a9af0-7b00-7000-8000-000000000011",
            prompt="original",
            campaign_ref="sha256:" + "a" * 64,
        )
        changed = ContinueInput(
            spec_path=original.spec_path,
            agent_id=original.agent_id,
            turn_request_id=original.turn_request_id,
            prompt="changed",
            campaign_ref=original.campaign_ref,
        )
        result = await retry(
            self._client(original),
            changed,
            logical_workflow_id=original.turn_request_id,
            task_queue="ordivon-agent-automation",
        )
        self.assertEqual(result["retryStanding"], "hold-input-conflict")
        self.assertEqual(result["disposition"], "existing")
        self.assertEqual(admissions, [])

    async def test_failed_retry_missing_frozen_input_holds_unknown(self):
        from types import SimpleNamespace

        retry, ContinueInput, admissions = self._retry_function()
        current = ContinueInput(
            spec_path="/spec.json",
            agent_id="A01",
            turn_request_id="019a9af0-7b00-7000-8000-000000000011",
            prompt="current",
            campaign_ref="sha256:" + "a" * 64,
        )

        class Handle:
            async def describe(self):
                return SimpleNamespace(status="FAILED", run_id="prior-run")

            async def fetch_history(self):
                started = SimpleNamespace(input=SimpleNamespace(payloads=()))
                return SimpleNamespace(
                    events=[SimpleNamespace(workflow_execution_started_event_attributes=started)]
                )

        class Client:
            def get_workflow_handle(self, workflow_id):
                return Handle()

        result = await retry(
            Client(),
            current,
            logical_workflow_id=current.turn_request_id,
            task_queue="ordivon-agent-automation",
        )
        self.assertEqual(result["retryStanding"], "hold-original-input-unknown")
        self.assertEqual(result["disposition"], "existing")
        self.assertEqual(admissions, [])

    async def test_failed_retry_exact_frozen_input_uses_new_physical_identity(self):
        retry, ContinueInput, admissions = self._retry_function()
        original = ContinueInput(
            spec_path="/spec.json",
            agent_id="A01",
            turn_request_id="019a9af0-7b00-7000-8000-000000000011",
            prompt="original",
            campaign_ref="sha256:" + "a" * 64,
        )
        result = await retry(
            self._client(original),
            original,
            logical_workflow_id=original.turn_request_id,
            task_queue="ordivon-agent-automation",
        )
        self.assertEqual(result["retryStanding"], "admitted-after-failed")
        self.assertEqual(result["logicalWorkflowId"], original.turn_request_id)
        self.assertNotEqual(result["retryId"], original.turn_request_id)
        self.assertEqual(len(admissions), 1)
        self.assertEqual(admissions[0]["value"], original)


class TemporalCampaignParentStandardTests(unittest.TestCase):
    def test_independent_child_failure_does_not_preempt_siblings(self):
        # Exercise the actual workflow body with deterministic local stand-ins;
        # the native Temporal consumer experiment separately checks ParentClosePolicy.
        import asyncio
        from types import SimpleNamespace

        tree = ast.parse((ROOT / "scripts/temporal_agent_automation.py").read_text())
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
                   and n.name == "CampaignMaterializeWorkflow")
        run = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "run")
        run.decorator_list = []

        class ApplicationError(Exception):
            def __init__(self, message, *, non_retryable):
                super().__init__(message)
                self.non_retryable = non_retryable

        class ChildWorkflowError(Exception):
            pass

        class WorkflowAlreadyStartedError(Exception):
            pass

        issued = []
        settled = []

        async def start_child(_run, value, *, id, id_reuse_policy):
            issued.append(id)
            if value.agent_id == "conflict":
                raise WorkflowAlreadyStartedError(id)

            async def result():
                if value.agent_id == "bad":
                    raise ChildWorkflowError(id)
                await asyncio.sleep(0)
                settled.append(id)
                return {"agent": value.agent_id}
            return result()

        ns = {
            "MaterializationInput": object, "asyncio": asyncio,
            "workflow": SimpleNamespace(patched=lambda _marker: True, start_child_workflow=start_child),
            "MaterializeWorkflow": SimpleNamespace(run=object()),
            "WorkflowIDReusePolicy": SimpleNamespace(REJECT_DUPLICATE=object()),
            "ApplicationError": ApplicationError, "ChildWorkflowError": ChildWorkflowError,
            "WorkflowAlreadyStartedError": WorkflowAlreadyStartedError,
        }
        exec(compile(ast.Module(body=[run], type_ignores=[]), "<campaign>", "exec"), ns)
        def v(agent, identity):
            return SimpleNamespace(agent_id=agent, effect_id=identity)

        for invalid in ([], [v("a", "same"), v("b", "same")]):
            with self.assertRaises(ApplicationError) as caught:
                asyncio.run(ns["run"](None, invalid))
            self.assertTrue(caught.exception.non_retryable)
        self.assertEqual(issued, [])

        with self.assertRaises(ChildWorkflowError):
            asyncio.run(ns["run"](None, [v("bad", "bad"), v("good", "good")]))
        self.assertEqual(issued, ["bad", "good"])
        self.assertEqual(settled, ["good"])

        with self.assertRaises(WorkflowAlreadyStartedError):
            asyncio.run(ns["run"](None, [v("conflict", "existing"), v("good", "other")]))
        self.assertEqual(issued[-2:], ["existing", "other"])
        self.assertEqual(settled[-1], "other")

        result = asyncio.run(ns["run"](None, [v("a", "a"), v("b", "b")]))
        self.assertEqual(result["requested"], 2)
        self.assertEqual([row["agentId"] for row in result["effects"]], ["a", "b"])

    def test_campaign_fanout_is_owned_by_temporal_parent_child_workflows(self):
        worker = (ROOT / "scripts/temporal_agent_automation.py").read_text()
        launcher = (ROOT / "scripts/temporal_agent_automation_launch.py").read_text()
        self.assertIn("CAMPAIGN_MATERIALIZE_WORKFLOW", worker)
        self.assertIn("class CampaignMaterializeWorkflow", worker)
        self.assertIn("workflow.start_child_workflow(", worker)
        self.assertIn("id=value.effect_id", worker.replace(" ", ""))
        self.assertNotIn("OccurrenceInput", worker)
        self.assertNotIn("OccurrenceMaterializeWorkflow", worker)

        campaign = launcher[
            launcher.index('if a.operation == "campaign-materialize":') : launcher.index(
                'elif a.operation == "materialize":'
            )
        ]
        self.assertNotIn("asyncio.gather(", campaign)
        self.assertIn("CAMPAIGN_MATERIALIZE_WORKFLOW", campaign)
        self.assertIn("campaign_ref", campaign)


class ExplicitMaterializationCarrierTests(unittest.TestCase):
    def test_materialization_input_freezes_explicit_carrier(self):
        text = (ROOT / 'scripts/temporal_agent_automation.py').read_text()
        self.assertIn('carrier: str = "browserless"', text)
        self.assertIn('{"browserless", "windows-user-browser"}', text)
        self.assertNotIn('"automatic-failover"', text)

    def test_windows_user_browser_is_explicit_not_browserless_failover(self):
        text = (ROOT / 'scripts/temporal_agent_automation.py').read_text()
        self.assertIn('value.carrier == "windows-user-browser"', text)
        self.assertIn('materialize_user_browser(', text)
        launcher = (ROOT / 'scripts/temporal_agent_automation_launch.py').read_text()
        self.assertIn('--carrier', launcher)
        self.assertIn('choices=("browserless", "windows-user-browser")', launcher)
