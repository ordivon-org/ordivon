from __future__ import annotations

import json
import os
import subprocess
import shutil
import textwrap
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import affected_owners
import ci_owner_shards
import ci_owner_toolroots


def task_group_fixture():
    run = {"id": 7, "run_attempt": 2, "head_sha": "a"*40,
           "path": ".github/workflows/ci.yml", "status": "completed", "conclusion": "success"}
    job = {"id": 8, "run_id": 7, "run_attempt": 2, "head_sha": "a"*40,
           "name": "owner-shard-0", "status": "completed", "conclusion": "success",
           "started_at": "2026-11-26T00:00:00Z", "completed_at": "2026-11-26T00:00:08Z",
           "steps": [{"number": 12, "name": "Verify affected owners",
                      "status": "completed", "conclusion": "success",
                      "started_at": "2026-11-26T00:00:02Z",
                      "completed_at": "2026-11-26T00:00:07Z"}]}
    plan = {"shard": 0, "tasks": ["data:verify", "web:verify"]}
    log = (b"2026-11-26T00:00:02.0000000Z ##[group]mise run data:verify\n"
           b"2026-11-26T00:00:02.5000000Z private sentinel\n"
           b"2026-11-26T00:00:03.2500000Z ##[endgroup]\n"
           b"2026-11-26T00:00:03.2500000Z ##[group]mise run web:verify\n"
           b"2026-11-26T00:00:06.0000000Z ##[endgroup]\n")
    return run, job, plan, log


class ShardQueueTests(unittest.TestCase):
    def test_native_task_group_observation_exact_scope(self) -> None:
        from ci_owner_task_observation import observe_task_groups
        run, job, plan, log = task_group_fixture()
        result = observe_task_groups(run, job, plan, log)
        self.assertEqual(result["standing"], "DESCRIPTIVE_GROUP_SPANS_NOT_RECEIPTS")
        self.assertEqual(result["taskMilliseconds"], {"data:verify": 1250, "web:verify": 2750})
        self.assertEqual(result["fixedObservedMs"], 3000)
        self.assertEqual(result["namedStepMs"], 5000)
        self.assertEqual(result["groupObservedMs"], 4000)
        self.assertEqual(result["providerHeadSha"], "a"*40)
        self.assertEqual(result["jobId"], 8)
        self.assertEqual(result["runAttempt"], 2)
        self.assertEqual(result["expectedTasks"], plan["tasks"])
        import hashlib
        self.assertEqual(result["logSha256"], hashlib.sha256(log).hexdigest())
        self.assertNotIn("private sentinel", json.dumps(result))

    def test_qualified_mise_task_spans_preserve_the_project_path(self) -> None:
        from ci_owner_task_observation import observe_task_groups
        def observe(names):
            run, job, plan, log = task_group_fixture()
            for old, new in zip(plan["tasks"], names, strict=True):
                log = log.replace(old.encode(), new.encode())
            return observe_task_groups(run, job, dict(plan, tasks=names), log)

        for names in (
            ["//packages/probe:verify", "//services/probe:verify"],
            ["root.app:verify", "//services/peer.v2:verify"],
            ["//studies/experimental-episodes/episode-store:verify", "//catalogs/authorities:verify"],
            ["//services/harness:queue", "//platform/network:ci"],
        ):
            with self.subTest(names=names):
                self.assertEqual(observe(names)["taskMilliseconds"], dict(zip(names, [1250, 2750])))
        for bad in ("//packages/probe:other", "//packages/*:verify", "//../probe:verify",
                    "//packages/probe:queue:verify", "//packages/../probe:ci", "//services/*:queue",
                    "//packages//probe:verify", "//packages/probe:verify extra"):
            with self.subTest(task=bad), self.assertRaises(ValueError):
                observe([bad, "//services/probe:verify"])

    def test_qualified_mise_task_requires_its_native_manifest(self) -> None:
        task = "//packages/probe:verify"
        with self.assertRaisesRegex(ValueError, "required native tool manifest absent"):
            probe = affected_owners.Owner("//packages/probe", "packages/probe/", task, task,
                                          queue_source="packages/probe/mise.toml")
            ci_owner_toolroots.project([task], {task: probe}, {}.get)
        with self.assertRaisesRegex(ValueError, "unknown selected"):
            ci_owner_shards.shard_queue(["//services/host:verify"])

    def test_native_task_group_observation_rejects_unqualified_frames(self) -> None:
        from ci_owner_task_observation import observe_task_groups
        for fault in ("run-alias", "job-attempt", "head", "workflow", "job-name",
                      "step-duplicate", "step-skipped", "job-failed", "step-outside",
                      "missing", "duplicate", "nested-task", "order", "reverse",
                      "unclosed", "late", "naive", "wrong-plan", "formal",
                      "bad-utf8", "foreign-group", "truncated-marker", "malformed-end", "empty-label"):
            with self.subTest(fault=fault):
                run, job, plan, log = task_group_fixture()
                a = b"2026-11-26T00:00:02.0000000Z ##[group]mise run data:verify"
                b = b"2026-11-26T00:00:03.2500000Z ##[endgroup]"
                c = b"2026-11-26T00:00:03.2500000Z ##[group]mise run web:verify"
                if fault == "run-alias": run["id"] = True
                elif fault == "job-attempt": job["run_attempt"] = 1
                elif fault == "head": job["head_sha"] = "b"*40
                elif fault == "workflow": run["path"] = ".github/workflows/other.yml"
                elif fault == "job-name": job["name"] = "owner-shard-1"
                elif fault == "step-duplicate": job["steps"].append(dict(job["steps"][0]))
                elif fault == "step-skipped": job["steps"][0]["conclusion"] = "skipped"
                elif fault == "job-failed": job["conclusion"] = "failure"
                elif fault == "step-outside": job["steps"][0]["started_at"] = "2026-11-25T00:00:00Z"
                elif fault == "missing": log = log.replace(c, c.replace(b"mise run web:verify", b"ordinary group"))
                elif fault == "duplicate": log = log.replace(c, c.replace(b"web:verify", b"data:verify"))
                elif fault == "nested-task": log = log.replace(b, c+b"\n"+b)
                elif fault == "order": plan["tasks"].reverse()
                elif fault == "reverse": log = log.replace(b, b.replace(b"03.250", b"01.999"))
                elif fault == "unclosed": log = log.rsplit(b"##[endgroup]", 1)[0]
                elif fault == "late": log = log.replace(b"06.0000000Z", b"08.0000000Z")
                elif fault == "naive": log = log.replace(a, a.replace(b"Z ", b" "))
                elif fault == "wrong-plan": plan["tasks"].append("data:verify")
                elif fault == "formal": plan["tasks"].append("formal:verify")
                elif fault == "bad-utf8": log += bytes([255])
                elif fault == "foreign-group": log = log.replace(c, c.replace(b"web:verify", b"gateway:verify"))
                elif fault == "truncated-marker": log = log.replace(a, a.replace(b"data:verify", b"data:verify extra"))
                elif fault == "malformed-end": log = log.replace(b, b+b" unexpected")
                elif fault == "empty-label": log = log.replace(a, a.replace(b"mise run data:verify", b"mise run"))
                with self.assertRaises(ValueError):
                    observe_task_groups(run, job, plan, log)

    def test_native_task_group_observation_nested_nontask_and_precision(self) -> None:
        from ci_owner_task_observation import observe_task_groups
        run, job, plan, log = task_group_fixture()
        # Provider REST step times have whole-second precision, whereas log
        # events include fractional seconds. Completion within the reported
        # completion second is observable, not silently rounded to zero.
        log = log.replace(b"06.0000000Z", b"07.0010000Z")
        result = observe_task_groups(run, job, plan, log)
        self.assertEqual(result["taskMilliseconds"]["web:verify"], 3751)
        self.assertEqual(result["timestampScope"], "REST_SECOND_BUCKET_LOG_MICROSECOND")
        nested = b"2026-11-26T00:00:02.1000000Z ##[group]ordinary group\n" + \
                 b"2026-11-26T00:00:02.2000000Z ##[endgroup]\n"
        log = log.replace(b"2026-11-26T00:00:03.2500000Z ##[endgroup]", nested+
                          b"2026-11-26T00:00:03.2500000Z ##[endgroup]", 1)
        self.assertEqual(observe_task_groups(run, job, plan, log)["taskMilliseconds"],
                         result["taskMilliseconds"])

    def test_native_task_group_finite_microsecond_oracle(self) -> None:
        from datetime import datetime, timedelta, timezone
        from itertools import product
        from ci_owner_task_observation import observe_task_groups
        base = datetime(2026, 11, 26, tzinfo=timezone.utc)
        def stamp(micros, zone):
            return (base + timedelta(microseconds=micros)).astimezone(zone).isoformat()
        for offset, first, second, gap, zone_offset in product(
            (0, 1, 999), (1, 1000, 1001, 1_250_001), (1, 1000, 1999, 2_750_000), (0, 1, 1001), (0, 8)
        ):
            run, job, plan, _ = task_group_fixture()
            zone = timezone(timedelta(hours=zone_offset))
            a = 2_000_000 + offset
            b = a + first
            c = b + gap
            d = c + second
            raw = ("\n".join([
                stamp(a, zone) + " ##[group]mise run data:verify",
                stamp(b, zone) + " ##[endgroup]",
                stamp(c, zone) + " ##[group]mise run web:verify",
                stamp(d, zone) + " ##[endgroup]",
            ])+"\n").encode()
            report = observe_task_groups(run, job, plan, raw)
            expected = {"data:verify": (first+999)//1000, "web:verify": (second+999)//1000}
            self.assertEqual(report["taskMilliseconds"], expected)
            self.assertEqual(report["groupObservedMs"], sum(expected.values()))
            # ANSI decoration changes the byte digest, not the group semantics.
            decorated = raw.replace(b"mise run", b"\x1b[32mmise run").replace(b":verify", b":verify\x1b[0m")
            other = observe_task_groups(run, job, plan, decorated)
            self.assertEqual(other["groups"], report["groups"])
            self.assertNotEqual(other["logSha256"], report["logSha256"])

    def test_native_task_group_cli_context_and_bounds(self) -> None:
        from ci_owner_task_observation import MAX_CONTEXT_BYTES, observe_task_groups
        run, job, plan, log = task_group_fixture()
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            context, log_path = folder/"context.json", folder/"log.txt"
            original = json.dumps({"run":run, "job":job, "plan":plan})
            context.write_text(original)
            log_path.write_bytes(log)
            command = [sys.executable, str(root/"tools/repo/ci_owner_task_observation.py"),
                       str(context), str(log_path)]
            def invoke():
                return subprocess.run(command, capture_output=True, text=True, timeout=10)
            result = invoke()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), observe_task_groups(run, job, plan, log))
            context.write_text(original[:-1]+',"run":null}')
            self.assertNotEqual(invoke().returncode, 0)
            context.write_bytes(b" "*(MAX_CONTEXT_BYTES+1))
            self.assertNotEqual(invoke().returncode, 0)
            context.write_text(original)
            log_path.write_bytes(b"")
            self.assertNotEqual(invoke().returncode, 0)

    def test_native_cohort_conserves_tasks_and_produces_explicit_scenario(self) -> None:
        from ci_owner_task_observation import observe_task_cohort
        run, job, plan, log = task_group_fixture()
        second = {**job, "id":9, "name":"owner-shard-1",
                  "completed_at":"2026-11-26T00:00:10Z"}
        matrix = {"include":[plan, {"shard":1,"tasks":["gateway:verify","network:ci"]}]}
        second_log = log.replace(b"data:verify",b"gateway:verify").replace(b"web:verify",b"network:ci")
        result = observe_task_cohort(run, [second,job], matrix, {8:log,9:second_log})
        self.assertEqual(result["standing"], "DESCRIPTIVE_COHORT_NOT_EXECUTION_ATTESTATION")
        self.assertEqual(result["scenario"], {
            "tasks":["data:verify","web:verify","gateway:verify","network:ci"],
            "taskMilliseconds":{"data:verify":1250,"web:verify":2750,
                                "gateway:verify":1250,"network:ci":2750},
            "fixedMilliseconds":4000,
        })
        self.assertEqual(result["fixedObservedMs"], [3000,5000])
        self.assertEqual([row["jobId"] for row in result["shards"]], [8,9])
        self.assertNotIn("private sentinel",json.dumps(result))
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            context = folder/"context.json"
            context.write_text(json.dumps({"run":run,"jobs":[second,job],"matrix":matrix}))
            (folder/"8.log").write_bytes(log)
            (folder/"9.log").write_bytes(second_log)
            command = [sys.executable,str(root/"tools/repo/ci_owner_task_observation.py"),
                       str(context),str(folder)]
            process = subprocess.run(command,capture_output=True,text=True,timeout=10)
            self.assertEqual(process.returncode,0,process.stderr)
            self.assertEqual(json.loads(process.stdout),result)
        for fault in ("duplicate-task","missing-job","extra-job","duplicate-job-id",
                      "missing-log","extra-log","wrong-shard","empty-shard","duplicate-shard"):
            with self.subTest(fault=fault):
                import copy
                jobs, m, logs = [copy.deepcopy(job),copy.deepcopy(second)],copy.deepcopy(matrix),{8:log,9:second_log}
                if fault=="duplicate-task":
                    m["include"][1]["tasks"][0]="data:verify"
                    logs[9]=second_log.replace(b"gateway:verify",b"data:verify")
                elif fault=="missing-job": jobs.pop()
                elif fault=="extra-job": jobs.append({**second,"id":10,"name":"owner-shard-2"})
                elif fault=="duplicate-job-id": jobs[1]["id"]=8
                elif fault=="missing-log": logs.pop(9)
                elif fault=="extra-log": logs[10]=log
                elif fault=="wrong-shard": m["include"][1]["shard"]=2
                elif fault=="empty-shard": m["include"][1]["tasks"]=[]
                elif fault=="duplicate-shard": m["include"][1]["shard"]=0
                with self.assertRaises(ValueError):
                    observe_task_cohort(run,jobs,m,logs)

    def test_gateway_only_merge_queue_installs_security_native_opa(self) -> None:
        # Test the actual workflow's Owner-toolroot selection code. The
        # Gateway-only merge group must preinstall the Security-pinned OPA,
        # without adding unrelated Owner tools to other shards.
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        prefix = 'python3 tools/repo/ci_owner_toolroots.py "$selected_roots"'
        self.assertEqual(workflow.count(prefix), 1)
        security = "//platform/security:verify"
        security_roots = ["platform/security", "tools/formal"]
        for selected, wanted in (
            (["gateway:verify"], ["platform/security"]),
            (["gateway:verify", security], security_roots),
            ([security, "gateway:verify"], security_roots),
            ([security], security_roots),
            (["security:verify"], None),
            (["gateway:verify", "security:verify"], None),
            (["//packages/data:verify"], ["packages/data", "tools/formal"]),
            (["//services/harness:queue", "//services/host:queue"],
             ["services/harness", "tools/formal", "services/host"]),
            (["//platform/workstation:ci", "//platform/network:ci", "//capabilities/artifact:queue"],
             ["platform/workstation", "platform/network", "capabilities/artifact"]),
            (["//catalogs/authorities:verify", "//studies/experimental-episodes/episode-store:verify"],
             None),
            (["//studies/experimental-episodes/episode-store:verify"],
             ["studies/experimental-episodes/episode-store"]),
            (["//services/harness:verify"], None),
            (["//platform/workstation:verify"], None),
            (["harness:queue", "//services/harness:queue"], None),
            (["chaoxing-autosign:verify"], []),
            (["chaoxing:verify"], None),
            (["chaoxing:verify", "chaoxing-autosign:verify"], None),
            ([], []),
        ):
            with self.subTest(selected=selected), tempfile.TemporaryDirectory() as td:
                target = Path(td) / "toolroots.txt"
                env = os.environ.copy()
                env["OWNER_TASKS_JSON"] = json.dumps(selected)
                observed = subprocess.run(
                    [sys.executable, "tools/repo/ci_owner_toolroots.py", str(target)],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=12,
                    check=False,
                )
                if wanted is None:
                    self.assertEqual(observed.returncode, 43)
                    self.assertIn("unregistered selected Owner task", observed.stderr)
                    self.assertFalse(target.exists())
                    continue
                self.assertEqual(observed.returncode, 0, observed.stderr)
                roots = target.read_text(encoding="utf-8").splitlines()
                self.assertEqual(roots, wanted)
                self.assertEqual(len(roots), len(set(roots)))

    def test_full_toolroot_projection_uses_batched_native_reads(self) -> None:
        from unittest.mock import patch

        projects = affected_owners.verification_projects()
        tasks = [project.queue_task for project in projects]
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "toolroots.txt"
            with (
                patch.dict(os.environ, OWNER_TASKS_JSON=json.dumps(tasks)),
                patch("sys.argv", ["ci_owner_toolroots.py", str(target)]),
                patch.object(
                    ci_owner_toolroots.subprocess, "check_output",
                    wraps=subprocess.check_output,
                ) as native,
            ):
                # Exercise the actual cold CLI path before the warm transport
                # budget. Project discovery adds batched reads, never per-file Git.
                affected_owners._committed_verifiers.cache_clear()
                self.assertEqual(ci_owner_toolroots.main(), 0)
                cold = target.read_bytes()
                self.assertFalse(any("show" in call.args[0] for call in native.call_args_list))
                self.assertLessEqual(sum("--batch" in call.args[0] for call in native.call_args_list), 3)
                native.reset_mock()
                self.assertEqual(ci_owner_toolroots.main(), 0)
                self.assertEqual(target.read_bytes(), cold)
            self.assertLessEqual(native.call_count, 5)
            for switch in ("--batch-check", "--batch"):
                self.assertEqual(sum(switch in call.args[0] for call in native.call_args_list), 1)
            self.assertFalse(any("show" in call.args[0] for call in native.call_args_list))
            # Compare the batched transport with the existing scalar Git
            # reader on the same source cut, not an arbitrary root count.
            head = subprocess.check_output(
                ["git", "--no-replace-objects", "rev-parse", "--verify", "HEAD"],
                cwd=root, text=True,
            ).strip()
            tracked = {}
            for entry in subprocess.check_output(
                ["git", "--no-replace-objects", "ls-tree", "-r", "-z", "--full-tree", head],
                cwd=root,
            ).split(b"\0"):
                if entry:
                    meta, name = entry.split(b"\t", 1)
                    tracked[os.fsdecode(name)] = meta.split()[0]
            by_task = {project.queue_task: project for project in projects}
            expected = ci_owner_toolroots.project(
                tasks, by_task,
                lambda name: ci_owner_toolroots.read_at_checkout(root, head, tracked, name),
            )
            self.assertTrue(expected)
            self.assertEqual(target.read_text(encoding="utf-8").splitlines(), expected)

    def test_toolroot_batch_bytes_do_not_replace_live_checkout_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            root = repo / "a"
            root.mkdir()
            manifest = root / "mise.toml"
            original = b'[tools]\npython = "current"\n'
            manifest.write_bytes(original)
            read = lambda: ci_owner_toolroots.read_at_checkout(
                repo, "frozen", {"a/mise.toml": b"100644"}, "a/mise.toml",
                source_reader=lambda _: original,
            )
            self.assertEqual(read(), {"tools": {"python": "current"}})
            manifest.write_bytes(original + b"# drift")
            with self.assertRaisesRegex(ValueError, "differs from Git HEAD"):
                read()

    def test_shared_native_batch_rejects_invalid_frames(self) -> None:
        from ci_mise_source_witness import load_git_blobs

        oid = b"a" * 40
        frame = oid + b" blob 3\nabc\n"
        for invalid in (
            oid + b" missing\n",
            b"b" * 40 + frame[40:],
            frame[:-1],
            frame + b"unexpected",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                load_git_blobs(lambda *args, **kwargs: invalid, [oid], {})

    def test_toolroot_projection_contract(self) -> None:
        owner = affected_owners.Owner
        by_task = {project.queue_task: project for project in (
            owner("a", "a/", "a:verify", "a:verify"),
            owner("b", "b/", "b:verify", "b:verify"),
            owner("//services/gateway", "services/gateway/", "edge:verify", "edge:queue"),
            owner("//services/unrelated", "services/unrelated/", "gateway:verify", "gateway:verify"),
        )}
        manifests = {
            "a/mise.toml": {"tasks": {"verify": {"run": ["echo hello", "cd ../../tools/formal"]}}},
            "b/mise.toml": {"tasks": {"verify": {"run": "echo b"}}},
            "tools/formal/mise.toml": {"tools": {"lean": "current"}},
            "platform/security/mise.toml": {"tools": {"opa": "current"}},
        }
        read = manifests.get
        for tasks, expected in (
            ([], []),
            (["b:verify"], ["b"]),
            (["a:verify", "b:verify"], ["a", "tools/formal", "b"]),
            (["gateway:verify"], []),
            (["edge:queue"], ["platform/security"]),
            (["edge:queue", "a:verify"], ["a", "tools/formal", "platform/security"]),
        ):
            with self.subTest(tasks=tasks):
                self.assertEqual(ci_owner_toolroots.project(tasks, by_task, read), expected)
        for tasks in ({}, ["a:verify", "a:verify"], ["unknown"], [True]):
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                ci_owner_toolroots.project(tasks, by_task, read)
        for root, task in (("tools/formal", "a:verify"), ("platform/security", "edge:queue")):
            missing = dict(manifests)
            del missing[root + "/mise.toml"]
            with self.subTest(root=root), self.assertRaises(ValueError):
                ci_owner_toolroots.project([task], by_task, missing.get)
        for opa in ("", None, []):
            bad = dict(manifests, **{"platform/security/mise.toml": {"tools": {"opa": opa}}})
            security = "//platform/security:verify"
            for selected in (["edge:queue"], ["edge:queue", security]):
                with self.subTest(opa=opa, selected=selected), self.assertRaisesRegex(ValueError, "OPA"):
                    sec = owner("//platform/security", "platform/security/", security, security,
                                queue_source="platform/security/mise.toml")
                    ci_owner_toolroots.project(selected, {**by_task, security: sec}, bad.get)

    def test_toolroot_actual_git_source_contract(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            (repo / "a").mkdir()
            manifest = repo / "a/mise.toml"
            original = b'[tools]\npython = "current"\n'
            manifest.write_bytes(original)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                            "-c", "user.email=test@local.invalid", "commit", "-qm", "fixture"],
                           check=True)
            head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
            tracked = {"a/mise.toml": b"100644"}
            read = lambda root: ci_owner_toolroots.read_at_checkout(repo, head, tracked, root)
            self.assertEqual(read("a/mise.toml"), {"tools": {"python": "current"}})
            self.assertIsNone(read("missing/mise.toml"))
            with self.assertRaises(ValueError):
                ci_owner_toolroots.read_at_checkout(
                    repo, head, {"a/mise.toml": b"120000"}, "a/mise.toml"
                )
            for variant in ("dirty", "missing", "symlink", "untracked"):
                with self.subTest(variant=variant):
                    if manifest.exists() or manifest.is_symlink():
                        manifest.unlink()
                    if variant == "dirty":
                        manifest.write_bytes(original + b"# drift")
                    elif variant == "symlink":
                        target = repo / "original.toml"
                        target.write_bytes(original)
                        manifest.symlink_to(target)
                    elif variant == "untracked":
                        manifest.write_bytes(original)
                    with self.assertRaises(ValueError):
                        if variant == "untracked":
                            ci_owner_toolroots.read_at_checkout(repo, head, {}, "a/mise.toml")
                        else:
                            read("a/mise.toml")

    def test_actual_preinstall_rejects_drift_before_native_install(self) -> None:
        root = Path(__file__).resolve().parents[2]
        workflow = (root / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        section = workflow.split("      - name: Preinstall selected Owner tools with native mise\n", 1)[1]
        script = textwrap.dedent(section.split("        run: |\n", 1)[1].split(
            "\n      - name:", 1
        )[0])
        with tempfile.TemporaryDirectory() as td:
            temp = Path(td)
            repo = temp / "repo"
            registry = repo / "tools/repo"
            registry.mkdir(parents=True)
            for name in ("ci_owner_toolroots.py", "ci_mise_source_witness.py", "affected_owners.py", "owners.toml"):
                shutil.copy2(root / "tools/repo" / name, registry / name)
            (repo / "mise.toml").write_text(
                'monorepo_root = true\n[monorepo]\nconfig_roots = ["services/*"]\n'
            )
            runtime = repo / "services/runtime/mise.toml"
            runtime.parent.mkdir(parents=True)
            runtime.write_text('[tools]\npython = "current"\n[tasks.verify]\nrun = "true"\n')
            dot = repo / "services/dot/.mise.toml"
            dot.parent.mkdir()
            dot.write_bytes(runtime.read_bytes())
            script_only = repo / "services/script/mise-tasks/verify"
            for script_file in (script_only, repo / "services/with-tools/mise-tasks/verify"):
                script_file.parent.mkdir(parents=True)
                script_file.write_text("#!/bin/sh\nexit 91\n")
                script_file.chmod(0o755)
            (repo / "services/with-tools/.mise.toml").write_text('[tools]\npython = "current"\n')
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test",
                            "-c", "user.email=test@local.invalid", "commit", "-qm", "fixture"],
                           check=True)
            binary = temp / "bin"
            binary.mkdir()
            mock = binary / "mise"
            mock.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$TRACE"\n')
            mock.chmod(0o755)
            trace = temp / "trace"
            env = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ["PATH"],
                       RUNNER_TEMP=str(temp), TRACE=str(trace),
                       OWNER_TASKS_JSON=json.dumps(["//services/runtime:verify"]))
            env.pop("GITHUB_SHA", None)
            def invoke():
                trace.write_text("")
                result = subprocess.run(["bash", "-c", script], cwd=repo, env=env,
                                        capture_output=True, text=True, timeout=12)
                return result, trace.read_text().splitlines()
            result, calls = invoke()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(calls, ["--cd services/runtime install"])
            env["OWNER_TASKS_JSON"] = json.dumps([
                "//services/dot:verify", "//services/script:verify", "//services/with-tools:verify",
            ])
            result, calls = invoke()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(calls, ["--cd services/dot install", "--cd services/with-tools install"])
            for shadow in (dot, dot.with_name("mise.toml"), repo / "services/script/.mise.toml"):
                with self.subTest(shadow=shadow):
                    original = shadow.read_bytes() if shadow.exists() else None
                    shadow.write_text("# unqualified configuration")
                    result, calls = invoke()
                    self.assertEqual(result.returncode, 43, result.stderr)
                    self.assertEqual(calls, [])
                    if original is None:
                        shadow.unlink()
                    else:
                        shadow.write_bytes(original)
            env["OWNER_TASKS_JSON"] = json.dumps(["//services/runtime:verify"])
            for path in (runtime, repo / "mise.toml", registry / "ci_owner_toolroots.py",
                         registry / "ci_mise_source_witness.py", registry / "affected_owners.py", registry / "owners.toml"):
                with self.subTest(path=path.name):
                    original = path.read_bytes()
                    try:
                        path.write_bytes(original + b"\n# source drift\n")
                        result, calls = invoke()
                        self.assertEqual(result.returncode, 43, result.stderr)
                        self.assertEqual(calls, [])
                    finally:
                        path.write_bytes(original)
            env["GITHUB_SHA"] = "0" * 40
            result, calls = invoke()
            self.assertEqual(result.returncode, 43, result.stderr)
            self.assertEqual(calls, [])

    def test_workflow_task_file_projects_to_one_lossless_matrix_record(self) -> None:
        owners = [owner.queue_task for owner in affected_owners.verification_projects()]
        with tempfile.TemporaryDirectory() as folder:
            selected = Path(folder) / "queue-tasks.txt"

            def invoke(tasks):
                selected.write_text("".join(task + "\n" for task in tasks), encoding="utf-8")
                return subprocess.run(
                    [sys.executable, ci_owner_shards.__file__, str(selected)],
                    capture_output=True, text=True, timeout=10,
                )

            projections = {}
            for tasks in ([], ["formal:verify"], owners[:1], owners[::2], owners[1::2],
                          owners, ["formal:verify", *reversed(owners)]):
                with self.subTest(tasks=tasks):
                    actual = invoke(tasks)
                    self.assertEqual(actual.returncode, 0, actual.stderr)
                    # The workflow writes stdout as one GITHUB_OUTPUT record.
                    self.assertEqual(len(actual.stdout.splitlines()), 1)
                    matrix = json.loads(actual.stdout)
                    self.assertEqual(set(matrix), {"include"})
                    rows = matrix["include"]
                    for row in rows:
                        self.assertEqual(set(row), {"shard", "tasks"})
                        self.assertIs(type(row["shard"]), int)
                    expected = [task for task in tasks if task != "formal:verify"]
                    self.assertEqual(rows, projections.setdefault(frozenset(expected), rows))
                    if not expected:
                        self.assertEqual(rows, [{"shard": 0, "tasks": []}])
                        continue
                    self.assertEqual([row["shard"] for row in rows], list(range(len(rows))))
                    self.assertLessEqual(len(rows), 4)  # hosted owner-verification lane budget
                    self.assertTrue(all(row["tasks"] for row in rows))
                    self.assertCountEqual([task for row in rows for task in row["tasks"]], expected)

            for invalid in ([owners[0]] * 2, ["unknown:verify"], ["formal:verify"] * 2):
                with self.subTest(invalid=invalid):
                    actual = invoke(invalid)
                    self.assertNotEqual(actual.returncode, 0)
                    self.assertFalse(actual.stdout.strip())

    def test_cost_hints_change_placement_not_admission(self) -> None:
        tasks = [owner.queue_task for owner in affected_owners.verification_projects()]
        weights = ci_owner_shards.placement_seconds(tasks)
        for count in range(1, ci_owner_shards.MAX_SHARDS + 1):
            with self.subTest(count=count):
                canonical = ci_owner_shards.shard_queue(tasks, count)
                scaled = {task: value * 3 for task, value in weights.items()}
                self.assertEqual(canonical, ci_owner_shards.shard_queue(
                    list(reversed(tasks)), count, task_weights=scaled))
                rows = canonical["include"]
                self.assertLessEqual(len(rows), count)
                self.assertCountEqual([t for row in rows for t in row["tasks"]], tasks)
                loads = [sum(weights[t] for t in row["tasks"]) for row in rows]
                # List scheduling: the last finisher starts at no more than
                # the average load of the previously assigned jobs.
                self.assertLessEqual(count * max(loads),
                                     sum(weights.values()) + (count - 1) * max(weights.values()))
        with self.assertRaises(ValueError):
            ci_owner_shards.shard_queue(tasks, ci_owner_shards.MAX_SHARDS + 1)

    def test_only_unique_pure_delegates_inherit_measured_seconds(self) -> None:
        from unittest.mock import patch
        task = "//packages/probe:verify"
        pure = {"depends": [task]}
        for declared, expected in (
            ({"game:verify": pure}, 238),
            ({"game:verify": pure, "runtime:verify": pure}, ci_owner_shards.DEFAULT_SECONDS),
            ({"game:verify": {**pure, "run": "extra"}}, ci_owner_shards.DEFAULT_SECONDS),
            ({"game:verify": {"depends": [task, "more"]}}, ci_owner_shards.DEFAULT_SECONDS),
            ({}, ci_owner_shards.DEFAULT_SECONDS),
        ):
            with self.subTest(declared=declared), patch.object(
                ci_owner_shards.tomllib, "load", return_value={"tasks": declared}
            ):
                self.assertEqual(ci_owner_shards.placement_seconds([task]), {task: expected})

    def test_archive_aliases_require_unique_live_delegates_and_keep_original_labels(self) -> None:
        from unittest.mock import patch
        from ci_owner_cost_frontier import cost_frontier

        current = {p.queue_task for p in affected_owners.verification_projects()}
        migrated = {alias: target for alias, target in ci_owner_shards.root_delegates().items()
                    if target in current and alias not in current}
        self.assertTrue({"game:verify", "media:verify", "web:verify", "security:verify",
                         "runtime:verify", "finance:verify", "data:verify",
                         "composition:verify", "skills:verify",
                         "experimental-episodes:verify", "host:queue", "harness:queue",
                         "artifact:queue", "network:ci", "workstation:ci"} <= migrated.keys())
        self.assertNotIn("authority-catalog:verify", migrated)
        for alias, target in migrated.items():
            with self.subTest(alias=alias):
                seconds = ci_owner_shards.HISTORICAL_SECONDS.get(alias, ci_owner_shards.DEFAULT_SECONDS)
                self.assertEqual(ci_owner_shards.placement_seconds([target]), {target: seconds})
                with self.assertRaises(ValueError):
                    ci_owner_shards.shard_queue([alias])
                with self.assertRaises(ValueError):
                    ci_owner_shards.shard_queue([target, alias])
                self.assertEqual(ci_owner_shards.shard_queue([target])["include"][0]["tasks"], [target])
                with self.assertRaises(ValueError):
                    cost_frontier([alias, target], {alias: 1, target: 1}, 0)
                archived = cost_frontier([alias], {alias: 32}, 7)
                self.assertEqual(archived["taskMilliseconds"], {alias: 32})
                self.assertEqual(archived["candidates"][0]["matrix"]["include"][0]["tasks"], [alias])

        pure = {"depends": ["//apps/web:verify"]}
        for declared in (
            {}, {"web:verify": {**pure, "run": "extra"}},
            {"web:verify": {"depends": ["//apps/web:verify", "other"]}},
            {"web:verify": {"depends": ["//apps/missing:verify"]}},
            {"web:verify": {"depends": ["//services/host:verify"]}},
            {"web:verify": pure, "other:verify": pure},
        ):
            with self.subTest(declared=declared), patch.object(
                ci_owner_shards.tomllib, "load", return_value={"tasks": declared}
            ), self.assertRaises(ValueError):
                cost_frontier(["web:verify"], {"web:verify": 1}, 0)

    def test_root_mise_alias_is_a_historical_label_only(self) -> None:
        from unittest.mock import patch
        from ci_owner_cost_frontier import cost_frontier
        from ci_owner_task_observation import observe_task_cohort

        legacy, current = "chaoxing:verify", "chaoxing-autosign:verify"
        self.assertEqual(ci_owner_shards.shard_queue([current])["include"][0]["tasks"], [current])
        for rejected in ([legacy], [legacy, current], [current, legacy]):
            with self.subTest(tasks=rejected), self.assertRaises(ValueError):
                ci_owner_shards.shard_queue(rejected)
        for label in (legacy, current):
            run, job, plan, log = task_group_fixture()
            plan["tasks"][0] = label
            scenario = observe_task_cohort(
                run, [job], {"include": [plan]}, {job["id"]: log.replace(b"data:verify", label.encode())},
            )["scenario"]
            result = cost_frontier(scenario["tasks"], scenario["taskMilliseconds"], scenario["fixedMilliseconds"])
            self.assertEqual(result["taskMilliseconds"], {label: 1250, "web:verify": 2750})
            self.assertEqual(result["candidates"][0]["matrix"]["include"][0]["tasks"], ["web:verify", label])
        with self.assertRaisesRegex(ValueError, "duplicate measured"):
            cost_frontier([legacy, current], {legacy: 1, current: 2}, 0)
        for declared in (
            {current: {}},
            {current: {"alias": {legacy: "not a Mise alias"}}},
            {current: {"alias": [legacy, 1]}},
            {current: {"alias": legacy}, "gateway:verify": {"alias": [legacy]}},
            {current: {"alias": legacy}, legacy: {"run": "true"}},
            {"unknown:verify": {"alias": legacy}},
        ):
            with self.subTest(declared=declared), patch.object(
                ci_owner_shards.tomllib, "load", return_value={"tasks": declared}
            ), self.assertRaises(ValueError):
                cost_frontier([legacy], {legacy: 1}, 0)

    def test_game_delegation_inherits_only_placement_cost(self) -> None:
        from ci_owner_cost_frontier import cost_frontier
        from ci_owner_task_observation import observe_task_cohort
        legacy, native = "game:verify", "//domains/game:verify"
        self.assertEqual(ci_owner_shards.HISTORICAL_SECONDS[legacy], 238)
        self.assertNotIn(native, ci_owner_shards.HISTORICAL_SECONDS)
        selected = ["//services/runtime:verify", native, "//domains/finance:verify",
                    "//packages/composition:verify", "//platform/workstation:ci",
                    "//services/harness:queue", "//services/host:queue", "//platform/network:ci"]
        expected = dict(zip(selected, [285, 238, 89, 29, 12, 79, 54, 21], strict=True))
        self.assertEqual(ci_owner_shards.placement_seconds(selected), expected)
        for cap in range(1, ci_owner_shards.MAX_SHARDS + 1):
            self.assertEqual(ci_owner_shards.shard_queue(selected, cap),
                             ci_owner_shards.shard_queue(selected, cap, task_weights=expected))
        for rejected in ([legacy], [legacy, native]):
            with self.subTest(rejected=rejected), self.assertRaises(ValueError):
                ci_owner_shards.shard_queue(rejected, task_weights=dict.fromkeys(rejected, 1))
        for task in (legacy, native):
            with self.subTest(task=task):
                run, job, plan, log = task_group_fixture()
                plan["tasks"][0] = task
                observed = observe_task_cohort(
                    run, [job], {"include": [plan]}, {job["id"]: log.replace(b"data:verify", task.encode())},
                )["scenario"]
                self.assertEqual(observed["taskMilliseconds"], {task: 1250, "web:verify": 2750})
                report = cost_frontier(observed["tasks"], observed["taskMilliseconds"],
                                       observed["fixedMilliseconds"])
                self.assertEqual(report["taskMilliseconds"], observed["taskMilliseconds"])
                self.assertEqual(report["candidates"][0]["matrix"]["include"][0]["tasks"],
                                 ["web:verify", task])
        for rejected in ([legacy, native], ["missing:verify"], [legacy, legacy]):
            with self.subTest(rejected=rejected), self.assertRaises(ValueError):
                cost_frontier(rejected, dict.fromkeys(rejected, 1), 0)

    def test_explicit_cost_scenario_changes_placement_not_obligations(self) -> None:
        tasks = ["//services/runtime:verify", "//domains/game:verify", "//domains/finance:verify"]
        weights = dict(zip(tasks, (100, 900, 300)))
        result = ci_owner_shards.shard_queue(tasks, 2, task_weights=weights)
        self.assertEqual(result["include"], [
            {"shard": 0, "tasks": ["//domains/game:verify"]},
            {"shard": 1, "tasks": ["//domains/finance:verify", "//services/runtime:verify"]},
        ])
        self.assertEqual(result, ci_owner_shards.shard_queue(
            list(reversed(tasks)) + ["formal:verify"], 2, task_weights=weights))
        for bad in ({}, {**weights, "formal:verify": 1},
                    {**weights, "//services/runtime:verify": True},
                    {**weights, "//services/runtime:verify": -1},
                    {**weights, "//services/runtime:verify": 0},
                    {**weights, "//services/runtime:verify": 1.0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ci_owner_shards.shard_queue(tasks, 2, task_weights=bad)

    def test_cost_frontier_known_dominance_and_empty_sentinel(self) -> None:
        from ci_owner_cost_frontier import cost_frontier
        weights = {"runtime:verify": 285, "finance:verify": 89,
                   "harness:queue": 79, "host:queue": 54}
        report = cost_frontier(list(weights), weights, 93)
        self.assertEqual(report["frontierCaps"], [1, 2])
        self.assertEqual(report["candidates"][1]["modeledLatencyMs"], 378)
        self.assertEqual(report["candidates"][1]["modeledTotalMs"], 693)
        self.assertEqual(report["candidates"][3]["modeledTotalMs"], 879)
        self.assertEqual(report["scope"], "ADVISORY_LPT_SCENARIO_NOT_DISPATCH")
        empty = cost_frontier(["formal:verify"], {}, 93)
        self.assertEqual(empty["candidates"][0]["activeLanes"], 0)
        self.assertEqual(empty["candidates"][0]["modeledTotalMs"], 0)
        self.assertEqual(empty["candidates"][0]["matrix"], {"include": [{"shard": 0, "tasks": []}]})

    def test_cost_frontier_independent_finite_oracle(self) -> None:
        from itertools import combinations_with_replacement, product
        from ci_owner_cost_frontier import cost_frontier
        tasks = ["runtime:verify", "game:verify", "finance:verify", "host:queue"]
        # The independent optimum depends only on the cost multiset and lane
        # count: relabeling tasks bijects assignments, and fixed overhead adds
        # the same constant to every assignment. Keep every actual producer
        # input, but solve each immutable oracle equivalence class only once.
        optima = {
            (values, m): min(
                max(sum(v for v, k in zip(values, assignment) if k == j)
                    for j in range(m))
                for assignment in product(range(m), repeat=len(values))
            )
            for values in combinations_with_replacement((1, 2, 7), 4)
            for m in range(1, 5)
        }
        for values in product((1, 2, 7), repeat=4):
            weights = dict(zip(tasks, values))
            for fixed in (0, 1, 9):
                report = cost_frontier(tasks, weights, fixed)
                self.assertEqual(report, cost_frontier(list(reversed(tasks)), weights, fixed))
                rows = report["candidates"]
                self.assertEqual([r["cap"] for r in rows], [1, 2, 3, 4])
                points = []
                for row in rows:
                    lanes = [r["tasks"] for r in row["matrix"]["include"]]
                    self.assertCountEqual([t for lane in lanes for t in lane], tasks)
                    self.assertTrue(all(lanes))
                    loads = [sum(weights[t] for t in lane) for lane in lanes]
                    self.assertEqual(row["activeLanes"], len(lanes))
                    self.assertEqual(row["laneWorkMs"], loads)
                    self.assertEqual(row["modeledLatencyMs"], max(loads) + fixed)
                    self.assertEqual(row["modeledTotalMs"], sum(values) + len(lanes)*fixed)
                    # Independent exhaustive assignment oracle: LPT is an
                    # approximation; check its classical makespan bound.
                    m = row["cap"]
                    optimum = optima[tuple(sorted(values)), m]
                    self.assertGreaterEqual(max(loads), optimum)
                    self.assertLessEqual(3*m*max(loads), (4*m-1)*optimum)
                    points.append((row["modeledLatencyMs"], row["modeledTotalMs"], m))
                expected = [m for a,b,m in points if not any(
                    x<=a and y<=b and (x<a or y<b) for x,y,_ in points)]
                self.assertEqual(report["frontierCaps"], expected)

    def test_production_queue_requires_an_actual_task_list(self) -> None:
        for invalid in ("", {}, {"//domains/game:verify": 1}, None, True, [None]):
            with self.subTest(tasks=invalid), self.assertRaises(ValueError):
                ci_owner_shards.shard_queue(invalid)
        self.assertEqual(ci_owner_shards.shard_queue([]), {"include": [{"shard": 0, "tasks": []}]})

    def test_cost_cli_rejects_duplicate_fields_before_label_selection(self) -> None:
        cli = Path(__file__).with_name("ci_owner_cost_frontier.py")
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "scenario.json"

            def invoke(text):
                source.write_text(text, encoding="utf-8")
                return subprocess.run([sys.executable, str(cli), str(source)],
                                      text=True, capture_output=True, timeout=10)

            valid = ('{"tasks":["game:verify"],"taskMilliseconds":{"game:verify":238},'
                     '"fixedMilliseconds":0}')
            result = invoke(valid)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["taskMilliseconds"], {"game:verify": 238})
            for invalid in (
                '{"tasks":["//domains/game:verify","game:verify"],' + valid[1:],
                valid.replace('"game:verify":238', '"game:verify":99,"game:verify":238'),
                valid.replace('"fixedMilliseconds":0', '"fixedMilliseconds":1,"fixedMilliseconds":0'),
            ):
                with self.subTest(scenario=invalid):
                    rejected = invoke(invalid)
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn("duplicate", rejected.stderr)
                    self.assertFalse(rejected.stdout)

    def test_cost_scenario_rejects_invalid_fixed_overhead(self) -> None:
        from ci_owner_cost_frontier import cost_frontier
        for bad in (-1, True, 1.5, float("nan"), "93", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cost_frontier(["data:verify"], {"data:verify": 100}, bad)


if __name__ == "__main__":
    unittest.main()
