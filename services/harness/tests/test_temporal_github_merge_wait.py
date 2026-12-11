from __future__ import annotations

import asyncio
import concurrent.futures
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from github_merge_wait_contract import (
    GITHUB_PR_OBSERVE_ACTIVITY, GitHubMergeWaitInput, qualify_observation,
)

HEAD = "a" * 40
MERGE = "b" * 40
INPUT = GitHubMergeWaitInput("ordivon-org/ordivon", 3569, HEAD, 60, 2)


def raw(state="OPEN", head=HEAD, **kwargs):
    return {"number": INPUT.number, "url": f"https://github.com/{INPUT.repository}/pull/{INPUT.number}",
            "headRefOid": head, "state": state, "mergeCommit": None, **kwargs}


class QualifiedObservationTests(unittest.TestCase):
    def test_exact_identity_and_standing(self):
        self.assertEqual(qualify_observation(INPUT, raw())["standing"], "OPEN")
        self.assertEqual(qualify_observation(INPUT, raw("CLOSED"))["standing"], "CLOSED")
        self.assertEqual(qualify_observation(INPUT, raw("MERGED", "c" * 40))["standing"], "HEAD_CHANGED")
        merged = raw("MERGED")
        merged["mergeCommit"] = {"oid": MERGE}
        self.assertEqual(qualify_observation(INPUT, merged)["mergeCommit"], MERGE)
        for data in (raw("MERGED"), raw("UNKNOWN"), raw(head="x"), {**raw(), "number": 3572},
                     {**raw(), "url": "https://github.com/another/repo/pull/3569"}):
            with self.assertRaises(ValueError):
                qualify_observation(INPUT, data)

    def test_restrict_scope_and_history(self):
        for args in (("another/repo", 1, HEAD, 30, 1),
                     (INPUT.repository, 0, HEAD, 30, 1),
                     (INPUT.repository, 1, "main", 30, 1),
                     (INPUT.repository, 1, HEAD, 86400, 1)):
            with self.assertRaises(ValueError):
                GitHubMergeWaitInput(*args)


@unittest.skipUnless(os.environ.get("ORDIVON_TEMPORAL_TEST_SERVER"), "native dev server not selected")
class NativeTemporalWaitTests(unittest.TestCase):
    def test_native_launcher_returns_before_worker_and_rejects_identity_drift(self):
        import json
        import uuid

        from temporal_github_merge_wait import GitHubMergeWaitWorkflow
        from temporalio import activity
        from temporalio.testing import WorkflowEnvironment
        from temporalio.worker import Worker

        async def scenario():
            async with await WorkflowEnvironment.start_local(
                dev_server_existing_path=os.environ["ORDIVON_TEMPORAL_TEST_SERVER"]
            ) as env:
                request_id = str(uuid.uuid7())
                address = env.client.service_client.config.target_host
                script = Path(__file__).resolve().parents[1] / "scripts" / "temporal_agent_automation_launch.py"

                async def launch(*extra):
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable, str(script),
                        "--operation", "github-merge-wait",
                        "--wait-request-id", request_id,
                        "--pr-number", "3569", "--head-sha", HEAD,
                        "--wait-timeout-seconds", "60", "--wait-interval-seconds", "2",
                        "--address", address, "--task-queue", "launcher-wait",
                        *extra, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    )
                    try:
                        out, err = await asyncio.wait_for(proc.communicate(), 15)
                    except TimeoutError:
                        proc.kill()
                        await proc.wait()
                        raise
                    return proc.returncode, out.decode(), err.decode()

                # No Worker exists yet. A blocking result wait cannot pass.
                code, out, err = await launch()
                assert code == 0, err
                first = json.loads(out)
                assert first["disposition"] == "admitted" and first["runId"]
                code, out, err = await launch()
                assert code == 0, err
                again = json.loads(out)
                assert again["disposition"] == "existing"
                assert again["runId"] == first["runId"]
                assert again["workflowId"] == first["workflowId"]
                for change in (("--head-sha", "c" * 40),
                               ("--wait-timeout-seconds", "61"),
                               ("--task-queue", "other-queue")):
                    code, out, err = await launch(*change)
                    assert code != 0 and "identity" in err, (code, out, err)
                calls = []

                @activity.defn(name=GITHUB_PR_OBSERVE_ACTIVITY)
                async def fixture(value: GitHubMergeWaitInput) -> dict:
                    calls.append(value)
                    return qualify_observation(value, raw("CLOSED"))

                async with Worker(env.client, task_queue="launcher-wait",
                                  workflows=[GitHubMergeWaitWorkflow], activities=[fixture]):
                    handle = env.client.get_workflow_handle(first["workflowId"], run_id=first["runId"])
                    result = await asyncio.wait_for(handle.result(), 15)
                    assert result["standing"] == "CLOSED"
                    assert calls == [INPUT]
                code, out, err = await launch()
                assert code == 0, err
                final = json.loads(out)
                assert final["disposition"] == "existing" and final["runId"] == first["runId"]
                print("NONBLOCKING_NATIVE_LAUNCH exact replay, 3 identity conflicts refused, one Activity", flush=True)

        asyncio.run(scenario())

    def test_native_retry_recovers_transient_observation_without_new_workflow(self):
        from temporal_github_merge_wait import GitHubMergeWaitWorkflow
        from temporalio import activity
        from temporalio.exceptions import ApplicationError
        from temporalio.testing import WorkflowEnvironment
        from temporalio.worker import Worker, Replayer

        async def scenario():
            async with await WorkflowEnvironment.start_local(
                dev_server_existing_path=os.environ["ORDIVON_TEMPORAL_TEST_SERVER"]
            ) as env:
                calls = []

                @activity.defn(name=GITHUB_PR_OBSERVE_ACTIVITY)
                async def fixture(value: GitHubMergeWaitInput) -> dict:
                    attempt = activity.info().attempt
                    calls.append((value.number, attempt))
                    if value.number == 3569 and attempt < 3:
                        raise ApplicationError("temporary provider outage", type="CalledProcessError")
                    if value.number == 3570:
                        raise ValueError("unqualified provider identity")
                    if value.number == 3571:
                        raise ApplicationError("persistent provider outage", type="TimeoutExpired")
                    merged = raw("MERGED")
                    merged["mergeCommit"] = {"oid": MERGE}
                    return qualify_observation(value, merged)

                # Distinct identities and exact one-workflow result per input;
                # native retries must not mint additional workflow executions.
                async with Worker(env.client, task_queue="native-retry",
                                  workflows=[GitHubMergeWaitWorkflow], activities=[fixture]):
                    recovered = await env.client.start_workflow(
                        GitHubMergeWaitWorkflow.run, INPUT, id="retry-transient",
                        task_queue="native-retry",
                    )
                    result = await asyncio.wait_for(recovered.result(), 20)
                    self.assertEqual(result["standing"], "MERGED")
                    self.assertEqual(result["mergeCommit"], MERGE)
                    self.assertEqual(result["observations"], 1)
                    self.assertEqual(calls, [(3569, 1), (3569, 2), (3569, 3)])
                    await Replayer(workflows=[GitHubMergeWaitWorkflow]).replay_workflow(
                        await recovered.fetch_history()
                    )
                    print("TRANSIENT_RECOVERED_NATIVE_ATTEMPTS", calls, flush=True)

                    for number, expected_attempts in ((3570, [1]), (3571, [1, 2, 3])):
                        handle = await env.client.start_workflow(
                            GitHubMergeWaitWorkflow.run,
                            GitHubMergeWaitInput(INPUT.repository, number, HEAD, 60, 2),
                            id=f"retry-{number}", task_queue="native-retry",
                        )
                        outcome = await asyncio.wait_for(handle.result(), 20)
                        self.assertEqual(outcome["standing"], "OBSERVATION_UNAVAILABLE")
                        self.assertIsNone(outcome["lastObservation"])
                        self.assertEqual(outcome["observations"], 0)
                        self.assertEqual([a for n, a in calls if n == number], expected_attempts)
                        print("NO_FALSE_SUCCESS", number, expected_attempts, flush=True)

        asyncio.run(scenario())

    def test_timer_releases_activity_and_survives_worker_restart(self):
        from temporal_github_merge_wait import GitHubMergeWaitWorkflow, observe_github_pr
        from temporalio import activity
        from temporalio.testing import WorkflowEnvironment
        from temporalio.worker import Worker, Replayer
        from temporalio.api.enums.v1 import EventType
        from temporalio.common import WorkflowIDReusePolicy

        async def scenario():
            async with await WorkflowEnvironment.start_local(
                dev_server_existing_path=os.environ["ORDIVON_TEMPORAL_TEST_SERVER"]
            ) as env:
                calls = []
                @activity.defn(name=GITHUB_PR_OBSERVE_ACTIVITY)
                async def fixture(value: GitHubMergeWaitInput) -> dict:
                    calls.append(value.head_sha)
                    data = raw("OPEN" if len(calls) == 1 else "MERGED")
                    if len(calls) > 1:
                        data["mergeCommit"] = {"oid": MERGE}
                    return qualify_observation(value, data)

                def worker(activities, executor=None, queue="exact-wait"):
                    return Worker(env.client, task_queue=queue, workflows=[GitHubMergeWaitWorkflow],
                                  activities=activities, activity_executor=executor)

                async with worker([fixture]):
                    handle = await env.client.start_workflow(
                        GitHubMergeWaitWorkflow.run, INPUT, id="exact-pr-head",
                        task_queue="exact-wait", id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    )
                    async with asyncio.timeout(10):
                        while True:
                            history = await handle.fetch_history()
                            if any(e.event_type == EventType.EVENT_TYPE_TIMER_STARTED for e in history.events):
                                break
                            await asyncio.sleep(.05)
                    desc = await handle.describe()
                    assert len(desc.raw_description.pending_activities) == 0
                    assert calls == [HEAD]
                    print("TIMER_DURABLE_NO_PENDING_ACTIVITY", flush=True)
                async with worker([fixture]):
                    result = await asyncio.wait_for(handle.result(), 15)
                    assert result["standing"] == "MERGED" and result["mergeCommit"] == MERGE
                    assert calls == [HEAD, HEAD]
                    history = await handle.fetch_history()
                    await Replayer(workflows=[GitHubMergeWaitWorkflow]).replay_workflow(history)
                    print("RESTART_AND_REPLAY", result, flush=True)

                # Real read-only native GitHub Activity, never a synthetic merge claim.
                live_head = os.environ.get("ORDIVON_TEST_PR_HEAD")
                if live_head:
                    live = GitHubMergeWaitInput(INPUT.repository, 3569, live_head, 26, 2)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                        async with worker([observe_github_pr], pool, "live-read"):
                            h = await env.client.start_workflow(
                                GitHubMergeWaitWorkflow.run, live, id="live-read", task_queue="live-read",
                            )
                            result = await asyncio.wait_for(h.result(), 40)
                            assert result["standing"] in {"WAIT_EXPIRED", "MERGED", "CLOSED", "HEAD_CHANGED"}, result
                            assert result["observations"] >= 1
                            # With a 26s horizon a second probe cannot be started
                            # after the first two-second interval.
                            assert result["observations"] == 1, result
                            print("LIVE_PROVIDER", result, flush=True)
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
