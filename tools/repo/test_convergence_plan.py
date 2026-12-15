#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
from itertools import combinations
from contextlib import contextmanager
from functools import cache, wraps
import os
import subprocess
import sys
import tempfile
import tomllib
import textwrap
import unittest
from unittest import mock
from pathlib import Path

MODULE_PATH = Path(__file__).with_name("convergence_plan.py")
SPEC = importlib.util.spec_from_file_location("convergence_plan", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def _seed_subject_projects(repo: Path):
    # The subject needs its own committed endpoints for the real seam policy.
    config = tomllib.loads(MODULE.ROOT_TASKS_PATH.read_text(encoding="utf-8"))
    roots = config["monorepo"]["config_roots"]
    delegates = MODULE.affected_owners.root_delegates(config["tasks"])
    selected = set()
    runners = []
    for project in MODULE.affected_owners.verification_projects():
        root = project.root.rstrip("/")
        directory = repo / root
        directory.mkdir(parents=True, exist_ok=True)
        if project.task.startswith("//"):
            source = directory / "mise.toml"
            tasks = sorted({project.task, project.queue_task})
            selected.update(tasks)
            source.write_text("".join(
                f'[tasks.{task.rsplit(":", 1)[1]}]\nrun = "false"\n'
                + ('alias = "ci:verify"\n' if task.endswith((":queue", ":ci")) else "")
                for task in tasks
            ), encoding="utf-8")
        else:
            (directory / "input.txt").touch()
            runners.append(f'[tasks."{project.task}"]\ndir = "{root}"\nrun = "false"\n')
    (repo / "mise.toml").write_text(
        f'monorepo_root = true\n[monorepo]\nconfig_roots = {json.dumps(roots)}\n'
        '[tasks.check]\nrun = "true"\n' + "".join(runners) + "".join(
            f'[tasks."{alias}"]\ndepends = ["{task}"]\n'
            for alias, task in delegates.items() if task in selected
        ),
        encoding="utf-8",
    )


@contextmanager
def _standalone_runner(manifest):
    # Only replace the runner under test. The standalone TOML is not a Git
    # project catalog and the dependency policy still belongs to the selector.
    selector = MODULE.affected_owners
    with (
        mock.patch.object(selector, "verification_projects", return_value=selector.verification_projects()),
        mock.patch.object(MODULE, "ROOT_TASKS_PATH", manifest),
    ):
        yield


class NativeProjectQueueTests(unittest.TestCase):
    def test_deleted_project_routes_by_subject_tree_not_checkout_residue(self):
        from contextlib import chdir

        mapping = self.repo / "docs/architecture/structure-r2-transition-r1.json"
        mapping.parent.mkdir(parents=True)
        mapping.write_text(json.dumps({"mappings": [{
            "owner": "//services/runtime", "mode": "move", "standing": "DEPLOYED",
            "sourcePaths": ["services/retired/"], "targetPaths": ["services/runtime/"],
        }]}))
        old = self.repo / "services/retired/source.py"
        old.parent.mkdir()
        old.touch()
        previous = self.snapshot("old path")
        old.unlink()
        deleted = self.snapshot("retire path")
        old.touch()
        restored = self.snapshot("restore path")
        old.unlink()
        (old.parent / "cache").touch()
        with chdir(self.repo):
            for changed in (False, True):
                if changed:
                    mapping.write_text('{"mappings":[]}')
                plan = MODULE.build_plan(base=previous, head=deleted)
                self.assertEqual(plan["directOwners"], ["//services/runtime"])
                self.assertIn("//services/runtime:verify", plan["queueVerifyTasks"])
                with self.assertRaisesRegex(ValueError, "unregistered owner path"):
                    MODULE.build_plan(base=deleted, head=restored)

    def test_partition_checks_the_subject_tree_even_on_cross_cutting_changes(self):
        from contextlib import chdir

        policy = self.repo / "tools/repo/owners.toml"
        policy.parent.mkdir(parents=True)
        policy.write_bytes(MODULE.affected_owners.MANIFEST_PATH.read_bytes())
        base = self.snapshot("current policy")
        probes = ("catalogs/probe/mise.toml", "studies/experimental-episodes/probe/mise.toml",
                  "tools/probe/mise.toml")
        for name in probes:
            file = self.repo / name
            file.parent.mkdir(parents=True)
            file.write_text('[tasks.utility]\nrun = "false"\n')
        gap = self.snapshot("unclassified additions")
        self.root.write_text(self.root.read_text() + "\n# unrelated root change\n")
        mixed = self.snapshot("select every project")
        for name in probes:
            (self.repo / name).unlink()
        removed = self.snapshot("remove unclassified additions")
        with chdir(self.repo):
            for cut in (gap, mixed):
                with self.assertRaises(ValueError) as ex:
                    MODULE.build_plan(base=base, head=cut)
                self.assertEqual(json.loads(str(ex.exception)), {
                    "kind": "ordivon.source-registration-gaps",
                    "gaps": [{"path": p, "standing": "UNASSIGNED", "matches": []} for p in probes],
                })
            self.assertEqual(MODULE.build_plan(base=mixed, head=removed)["queueVerifyTasks"], [])

    def test_partition_tracks_exact_git_names_and_reports_overlapping_regions(self):
        from contextlib import chdir

        policy = self.repo / "tools/repo/owners.toml"
        policy.parent.mkdir(parents=True)
        policy.write_bytes(MODULE.affected_owners.MANIFEST_PATH.read_bytes())
        base = self.snapshot("current policy")
        path = "tools/probe/odd\tname\n.json"
        (self.repo / path).parent.mkdir(parents=True)
        (self.repo / path).touch()
        (self.repo / "mise.toml ").touch()
        policy.write_text(policy.read_text() + "".join(
            f'\n[[source_regions]]\nname = "{name}"\npaths = ["tools/probe/"]\n'
            for name in ("one", "two")
        ))
        invalid = self.snapshot("ambiguous regions")
        policy.write_bytes(MODULE.affected_owners.MANIFEST_PATH.read_bytes())
        with chdir(self.repo), self.assertRaises(ValueError) as ex:
            MODULE.build_plan(base=base, head=invalid)
        self.assertEqual(json.loads(str(ex.exception))["gaps"], [
            {"path": "mise.toml ", "standing": "UNASSIGNED", "matches": []},
            {"path": path, "standing": "AMBIGUOUS", "matches": ["REGION:one", "REGION:two"]},
        ])

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ordivon-mise-project-")
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name).resolve()
        self.root = self.repo / "mise.toml"
        _seed_subject_projects(self.repo)
        packages = self.repo / "packages"
        packages.mkdir(exist_ok=True)
        self.project = Path(tempfile.mkdtemp(prefix="probe-", dir=packages))
        root = self.project.relative_to(self.repo).as_posix()
        self.name = "//" + root
        self.task = self.name + ":verify"
        self.path = root + "/mise.toml"
        self.git("init", "-q")
        self.base = self.snapshot("root")
        self.enterContext(mock.patch.object(MODULE, "ROOT_TASKS_PATH", self.root))
        self.enterContext(mock.patch.dict(os.environ, {"MISE_TRUSTED_CONFIG_PATHS": str(self.repo)}))

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), "-c", "user.name=Test", "-c",
             "user.email=fixture@example.invalid", *args],
            env=MODULE.affected_owners._source_git_env(), text=True, stderr=subprocess.PIPE,
        ).strip()

    def snapshot(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def test_range_uses_project_at_requested_head_after_its_removal(self):
        from contextlib import chdir

        manifest = self.repo / self.path
        manifest.write_text('[tasks.verify]\nrun = "false"\n', encoding="utf-8")
        added = self.snapshot("add project")
        manifest.unlink()
        removed = self.snapshot("remove project")
        with chdir(self.repo):
            plan = MODULE.build_plan(base=self.base, head=added)
            self.assertEqual(plan["directOwners"], [self.name])
            self.assertEqual(plan["verificationOwners"], [self.name])
            self.assertEqual(plan["queueVerifyTasks"], [self.task])
            self.assertEqual(plan["verifyTasks"], [self.task])
            with self.assertRaisesRegex(ValueError, "unregistered owner path"):
                MODULE.build_plan(base=added, head=removed)

    def test_missing_subject_endpoint_cannot_borrow_the_selectors_game_project(self):
        from contextlib import chdir

        endpoint = self.repo / "domains/game/mise.toml"
        endpoint.unlink()
        deleted = self.snapshot("delete seam endpoint")
        endpoint.write_text('[tasks.verify]\nrun = "false"\n', encoding="utf-8")
        with chdir(self.repo):
            # The current selector and even the subject's working tree still
            # have Game. Neither may supply the missing committed endpoint.
            with self.assertRaisesRegex(ValueError, "unregistered owner path"):
                MODULE.build_plan(base=self.base, head=deleted)
            with self.assertRaisesRegex(ValueError, "unknown owner: .*//domains/game"):
                MODULE.build_plan(base=deleted, head=deleted)
            previous = MODULE.build_plan(base=self.base, head=self.base)
            self.assertEqual(previous["queueVerifyTasks"], [])

    def test_historical_root_name_is_observable_but_cannot_supply_a_queue_runner(self):
        from contextlib import chdir
        from source_history_legos import source_owners

        owner = "chaoxing-autosign"
        old_task, new_task = "chaoxing:verify", owner + ":verify"
        root = "apps/" + owner
        policy = self.repo / "tools/repo/owners.toml"
        policy.parent.mkdir(parents=True, exist_ok=True)
        header = 'schema_version=1\ntruth_role="repository-mechanics-only-not-domain-authority"\n'
        policy.write_text(
            header + f'[[owners]]\nname="{owner}"\nroot="{root}/"\nverify_task="{old_task}"\n'
        )
        current = self.root.read_text()
        self.root.write_text(current.replace(
            f'[tasks."{new_task}"]\ndir = "{root}"', f'[tasks."{old_task}"]'
        ))
        previous = self.snapshot("legacy root task")
        (self.repo / root / "input.txt").write_text("changed")
        historical = self.snapshot("change in historical project")
        self.root.write_text(current)
        policy.write_text(header)
        migrated = self.snapshot("bind root task to the project directory")

        observed, = (p for p in source_owners(self.repo, historical) if p.name == owner)
        self.assertEqual((observed.root, observed.queue_task), (root + "/", old_task))
        live, = (p for p in source_owners(self.repo, migrated) if p.name == "//" + root)
        self.assertEqual((live.root, live.queue_task), (observed.root, new_task))
        with chdir(self.repo):
            with self.assertRaisesRegex(ValueError, "unregistered owner path"):
                MODULE.build_plan(base=previous, head=historical)
            plan = MODULE.build_plan(base=historical, head=migrated)
        self.assertIn(live.name, plan["verificationOwners"])
        self.assertNotIn(owner, plan["verificationOwners"])
        self.assertEqual(plan["queueVerifyTasks"].count(new_task), 1)
        self.assertNotIn(old_task, plan["queueVerifyTasks"])

    def test_root_runner_requires_committed_source_and_exact_directory(self):
        project = "//services/gateway"
        task = "gateway:verify"
        with mock.patch.dict(os.environ, {"GITHUB_SHA": self.base}):
            MODULE.validate_queue_task_selection([project], [task])
            with self.assertRaisesRegex(ValueError, "identity is unknown"):
                MODULE.validate_queue_task_selection(["gateway"], [task])
            rows = MODULE._mise_tasks(self.repo, "ls", "--all", "--hidden")
            row, = (r for r in rows if r["name"] == "//:" + task)
            self.assertEqual(row["dir"], str(self.repo / "services/gateway"))
            row["dir"] = str(self.repo / "packages/data")
            with mock.patch.object(MODULE, "_mise_tasks", return_value=rows):
                with self.assertRaisesRegex(ValueError, "root mise runner"):
                    MODULE.validate_queue_task_selection([project], [task])
            with self.root.open("a", encoding="utf-8") as stream:
                stream.write("# uncommitted change\n")
            with self.assertRaisesRegex(ValueError, "differs from Git"):
                MODULE.validate_queue_task_selection([project], [task])

    def test_root_runner_requires_a_real_project_directory(self):
        directory = self.repo / "services/gateway"
        moved = directory.rename(directory.with_name("another"))
        with mock.patch.dict(os.environ, {"GITHUB_SHA": self.base}):
            for state in ("absent", "redirected"):
                if state == "redirected":
                    directory.symlink_to(moved, target_is_directory=True)
                with self.subTest(state=state), self.assertRaisesRegex(ValueError, "working directory"):
                    MODULE.validate_queue_task_selection(["//services/gateway"], ["gateway:verify"])

    def test_host_queue_cannot_be_replaced_by_full_verify(self):
        project = "//services/host"
        with mock.patch.dict(os.environ, {"GITHUB_SHA": self.base}):
            MODULE.validate_queue_task_selection([project], [project + ":queue"])
            with self.assertRaisesRegex(ValueError, "canonical owner tasks"):
                MODULE.validate_queue_task_selection([project], [project + ":verify"])

    def test_file_task_is_a_runner_with_no_project_manifest(self):
        script = self.project / "mise-tasks/verify"
        script.parent.mkdir()
        script.write_text("#!/bin/sh\nexit 73\n")
        script.chmod(0o755)
        cut = self.snapshot("file-only verifier")
        with mock.patch.dict(os.environ, {"GITHUB_SHA": cut}):
            MODULE.validate_queue_task_selection(
                [self.name], [self.task], [script.relative_to(self.repo).as_posix()]
            )
            script.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "mode"):
                MODULE.validate_queue_task_selection([self.name], [self.task])
            script.chmod(0o755)
            script.write_text("#!/bin/sh\nexit 74\n")
            with self.assertRaisesRegex(ValueError, "differs from Git"):
                MODULE.validate_queue_task_selection([self.name], [self.task])

    def test_native_script_extension_does_not_authorize_another_directory_or_link(self):
        script = self.project / "mise-tasks/verify.sh"
        script.parent.mkdir()
        script.write_text("#!/bin/sh\nexit 73\n")
        script.chmod(0o755)
        with mock.patch.dict(os.environ, {"GITHUB_SHA": self.snapshot("named script")}):
            MODULE.validate_queue_task_selection([self.name], [self.task])
            other = script.with_name("original")
            script.rename(other)
            script.symlink_to(other)
            with self.assertRaisesRegex(ValueError, "nonregular"):
                MODULE.validate_queue_task_selection([self.name], [self.task])
            script.unlink()
            other.rename(script)
        script.write_text('#!/bin/sh\n#MISE dir=".."\nexit 73\n')
        with (mock.patch.dict(os.environ, {"GITHUB_SHA": self.snapshot("redirect")}),
              self.assertRaisesRegex(ValueError, "native project")):
            MODULE.validate_queue_task_selection([self.name], [self.task])

    def test_ci_alias_selects_the_local_toml_role_without_a_root_wrapper(self):
        verify = self.project / "mise-tasks/verify"
        verify.parent.mkdir()
        verify.write_text("#!/bin/sh\nexit 73\n")
        verify.chmod(0o755)
        manifest = self.project / ".mise.toml"
        for role, alias in (("queue", '["probe", "ci:verify"]'), ("ci", '"ci:verify"')):
            manifest.write_text(f'[tasks.{role}]\nalias = {alias}\nrun = "false"\n')
            task = f"{self.name}:{role}"
            with (self.subTest(role=role),
                  mock.patch.dict(os.environ, {"GITHUB_SHA": self.snapshot(role)})):
                MODULE.validate_queue_task_selection([self.name], [task])
                for other in (self.task, self.name + ":ci:verify"):
                    with self.assertRaisesRegex(ValueError, "canonical owner tasks"):
                        MODULE.validate_queue_task_selection([self.name], [other])

    def test_file_role_alias_cannot_redirect_a_local_verifier(self):
        (self.project / ".mise.toml").write_text('[tasks.verify]\nrun = "false"\n')
        for role in ("queue", "ci"):
            script = self.project / "mise-tasks" / role
            script.parent.mkdir(exist_ok=True)
            script.write_text("#!/bin/sh\nexit 73\n")
            script.chmod(0o755)
            task = f"{self.name}:{role}"
            with (self.subTest(role=role),
                  mock.patch.dict(os.environ, {"GITHUB_SHA": self.snapshot(role)})):
                MODULE.validate_queue_task_selection([self.name], [self.task])
                with self.assertRaisesRegex(ValueError, "canonical owner tasks"):
                    MODULE.validate_queue_task_selection([self.name], [task])
            script.write_text('#!/bin/sh\n#MISE alias="ci:verify"\nexit 73\n')
            with (self.subTest(file_alias=role),
                  mock.patch.dict(os.environ, {"GITHUB_SHA": self.snapshot("file alias")}),
                  self.assertRaisesRegex(ValueError, "native project.*ci:verify")):
                MODULE.validate_queue_task_selection([self.name], [self.task])
            script.unlink()

    def test_native_lookup_rejects_a_real_task_shadowing_the_alias(self):
        # Native validate permits this shadow. Exercise the runtime check
        # independently of the selector's own rejection of the TOML.
        project, = (p for p in MODULE.affected_owners.verification_projects(self.repo)
                    if p.name == "//services/host")
        with (self.repo / project.queue_source).open("a") as out:
            out.write('[tasks."ci:verify"]\nrun = "false"\n')
        with (mock.patch.dict(os.environ, {"GITHUB_SHA": self.snapshot("shadow")}),
              self.assertRaisesRegex(ValueError, "native project.*ci:verify")):
            MODULE._validate_task_bindings([project.queue_task], {project.queue_task: project})

    def test_ci_alias_requires_unique_scoped_listing_and_exact_reverse_lookup(self):
        project = "//services/host"
        task = project + ":queue"
        marker = project + ":ci:verify"
        native = MODULE._mise_tasks
        for error in ("absent", "duplicate", "other", "redirect", "source"):
            def read(directory, *args):
                row = native(directory, *args)
                if args[0] == "ls":
                    queue, = (r for r in row if r["name"] == task)
                    if error == "absent":
                        queue["aliases"] = []
                    elif error == "duplicate":
                        queue["aliases"].append("ci:verify")
                    elif error == "other":
                        other, = (r for r in row if r["name"] == project + ":verify")
                        other["aliases"].append("ci:verify")
                if args == ("info", marker):
                    if error == "redirect":
                        row["name"] = project + ":verify"
                    elif error == "source":
                        row["source"] = str(self.root)
                return row

            with (self.subTest(error=error), mock.patch.object(MODULE, "_mise_tasks", read),
                  mock.patch.dict(os.environ, {"GITHUB_SHA": self.base}),
                  self.assertRaisesRegex(ValueError, "native project.*ci:verify")):
                MODULE.validate_queue_task_selection([project], [task])

    def test_task_info_must_match_listing_and_committed_source(self):
        manifest = self.repo / self.path
        manifest.write_text('[tasks.verify]\nrun = "false"\n')
        cut = self.snapshot("regular manifest")
        native = MODULE._mise_tasks
        with mock.patch.dict(os.environ, {"GITHUB_SHA": cut}):
            for key, forged in (
                ("source", str(self.root)), ("dir", str(self.project) + "/."),
                ("file", str(manifest)), ("config_sources", [str(manifest), str(self.root)]),
                ("run", ["other"]), ("aliases", ["ci:verify"]),
            ):
                def read(directory, *args, key=key, forged=forged):
                    row = native(directory, *args)
                    if args == ("info", self.task):
                        row[key] = forged
                    return row

                with (self.subTest(key=key), mock.patch.object(MODULE, "_mise_tasks", read),
                      self.assertRaisesRegex(ValueError, "native project")):
                    MODULE.validate_queue_task_selection([self.name], [self.task])

    def test_file_drift_during_native_inspection_is_rejected(self):
        script = self.project / "mise-tasks/verify"
        script.parent.mkdir()
        script.write_text("#!/bin/sh\nexit 73\n")
        script.chmod(0o755)
        cut = self.snapshot("verified file")
        native = MODULE._mise_tasks

        def change_after_read(directory, *args):
            row = native(directory, *args)
            if args == ("info", self.task):
                script.write_text("#!/bin/sh\nexit 74\n")
            return row

        with (mock.patch.dict(os.environ, {"GITHUB_SHA": cut}),
              mock.patch.object(MODULE, "_mise_tasks", change_after_read),
              self.assertRaisesRegex(ValueError, "differs from Git")):
            MODULE.validate_queue_task_selection([self.name], [self.task])

    def test_witness_checks_task_files_hidden_manifests_and_mode(self):
        from ci_mise_source_witness import qualify

        manifest = self.project / ".mise.toml"
        manifest.write_text('[tasks.verify]\nrun = "false"\n')
        other = self.project / "mise-tasks/verify"
        other.parent.mkdir()
        other.write_text("#!/bin/sh\nexit 1\n")
        other.chmod(0o644)
        cut = self.snapshot("dormant nonexecutable file")
        with mock.patch.dict(os.environ, {"GITHUB_SHA": cut}):
            qualify(self.repo)
            original = manifest.read_bytes()
            manifest.write_bytes(original + b"# drift\n")
            with self.assertRaisesRegex(ValueError, "differs from Git"):
                qualify(self.repo)
            manifest.write_bytes(original)
            other.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "mode"):
                qualify(self.repo)
            other.chmod(0o644)
            shadow = other.with_suffix(".sh")
            shadow.write_bytes(other.read_bytes())
            shadow.chmod(0o755)
            with self.assertRaisesRegex(ValueError, "untracked"):
                qualify(self.repo)

    def test_queue_rejects_untracked_shadow_even_when_native_manifest_wins(self):
        manifest = self.repo / self.path
        manifest.write_text('[tasks.verify]\nrun = "false"\n', encoding="utf-8")
        revision = self.snapshot("verify")
        # The pinned and newer Mise releases resolve this collision differently.
        other = self.project / "mise-tasks/verify"
        other.parent.mkdir()
        other.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        other.chmod(0o755)
        rows = json.loads(subprocess.check_output(
            ["mise", "--cd", str(self.repo), "tasks", "ls", "--all", "--hidden", "--json"],
            text=True,
        ))
        source, = (row["source"] for row in rows if row["name"] == self.task)
        self.assertIn(source, (str(manifest), str(other)))
        with (mock.patch.dict(os.environ, {"GITHUB_SHA": revision}),
              self.assertRaisesRegex(ValueError, "untracked")):
            MODULE.validate_queue_task_selection([self.name], [self.task])

    def test_queue_binds_native_project_name_source_directory_and_body(self):
        manifest = self.repo / self.path
        (self.repo / "packages/other").mkdir(exist_ok=True)
        for label, body, expected_error in (
            ("valid", 'run = "false"', None),
            ("wrong-task", 'run = "false"', "unregistered owner path"),
            ("redirected", 'dir = "../other"\nrun = "false"', "native project"),
            ("empty", 'run = ["  "]', "empty-script"),
            ("windows-only", 'run_windows = "false"', "no local execution"),
        ):
            with self.subTest(label=label):
                key = "another" if label == "wrong-task" else "verify"
                manifest.write_text(f"[tasks.{key}]\n{body}\n", encoding="utf-8")
                revision = self.snapshot(label)
                with mock.patch.dict(os.environ, {"GITHUB_SHA": revision}):
                    def validate():
                        MODULE.validate_queue_task_selection([self.name], [self.task], [self.path])

                    if expected_error:
                        with self.assertRaisesRegex(ValueError, expected_error):
                            validate()
                    else:
                        validate()
                        MODULE.validate_queue_task_selection([self.name], [self.task])
                        manifest.write_text('[tasks.verify]\nrun = "true"\n', encoding="utf-8")
                        with self.assertRaisesRegex(ValueError, "differs from Git"):
                            validate()


class GatewayObservationSelectionTests(unittest.TestCase):
    def test_gateway_tlc_suite_selects_exact_model_and_configuration_inputs(self):
        # Use the tracked formal suite as the independent oracle. A removed
        # input must still select the suite when present only in the diff.
        files = subprocess.check_output(
            ["git", "-C", str(MODULE_PATH.parents[2]), "ls-files", "-z", "--",
             ":(glob)services/gateway/formal/*.tla",
             ":(glob)services/gateway/formal/*.cfg"],
            text=True,
        ).strip("\0").split("\0")
        self.assertTrue(any(path.endswith(".tla") for path in files))
        self.assertTrue(any(path.endswith(".cfg") for path in files))
        for path in files:
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertIs(plan["gatewayOwnerObservationFormal"], True)
                self.assertEqual(plan["queueVerifyTasks"], ["gateway:verify"])

    def test_gateway_observation_follows_the_project_even_when_its_old_name_is_reused(self):
        projects = MODULE.affected_owners.verification_projects()
        owner = MODULE.affected_owners.Owner
        others = tuple(project for project in projects if project.root != "services/gateway/")
        edge = owner("//services/gateway", "services/gateway/", "edge:verify", "edge:queue")
        unrelated = owner("//services/unrelated", "services/unrelated/", "gateway:verify", "gateway:verify")
        for path, required in (("services/runtime/scripts/tla-formal", True),
                               ("services/gateway/formal/GatewayRoutingR1.tla", True),
                               ("services/gateway/mcp-surface.json", False),
                               ("services/harness/src/ordivon_harness/agent_run.py", False),
                               ("platform/security/services/gateway-authzen/README.md", False)):
            original = MODULE.build_plan(changed_files=[path])
            for extra in ((), (unrelated,)):
                with self.subTest(extra=extra, path=path):
                    plan = MODULE.build_plan(changed_files=[path], owners=(*others, edge, *extra))
                    for key in ("dependencyContractDigest", "declaredInteractionEdges", "directOwners",
                                "taskLocalTestConsumers", "verificationOwners", "scopeIds"):
                        self.assertEqual(plan[key], original[key], key)
                    self.assertIs(plan["gatewayOwnerObservationFormal"], required)
                    self.assertIn(edge.name, plan["verificationOwners"])
                    self.assertIn(edge.task, plan["verifyTasks"])
                    self.assertIn(edge.queue_task, plan["queueVerifyTasks"])
                    self.assertNotIn(unrelated.queue_task, plan["queueVerifyTasks"])

    def test_gateway_witness_runs_on_its_inputs_not_on_its_entire_owner(self):
        for path, want in (
            ("services/gateway/formal/GatewayOwnerObservationR1.reachability.cfg", True),
            ("services/gateway/src/ordivon_gateway/logic/runtime_status.py", True),
            ("services/runtime/formal/toolchain.lock.json", True),
            ("services/gateway/mcp-surface.json", False),
            ("services/gateway/formal/GatewayRoutingR1.tla.bak", False),
            ("services/gateway/formal/GatewayRoutingR1.unused.cfg", False),
            ("services/gateway/formal/evidence/GatewayRoutingR1-20261107.json", False),
            ("services/gateway/formal/Other.cfg", False),
            ("README.md", False),
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertIs(plan["gatewayOwnerObservationFormal"], want)
                if want or path.startswith("services/gateway/"):
                    self.assertIn("gateway:verify", plan["queueVerifyTasks"])


    def test_source_explanation_preserves_exact_gateway_checker_decision(self):
        cut = MODULE._git("rev-parse", "HEAD")
        for name, want in (("GatewayRoutingR1.tla", True), ("Other.cfg", False)):
            plan = MODULE.build_plan(changed_files=["services/gateway/formal/" + name])
            with self.subTest(name=name):
                result = MODULE.explain_source_impacts(plan, source_cut=cut)
                self.assertIs(result.get("gatewayOwnerObservationFormal"), want)
                self.assertEqual(result["queueVerifyTasks"], ["gateway:verify"])
                self.assertEqual(result["verificationStanding"], "REQUIRED_NOT_EXECUTED_BY_PROJECTION")
            for value in (not want, int(want), None):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    MODULE.explain_source_impacts(
                        dict(plan, gatewayOwnerObservationFormal=value), source_cut=cut
                    )


class EpisodeVerificationSelectionTests(unittest.TestCase):
    def test_episode_verifier_follows_package_and_consumed_data_not_the_entire_study(self):
        root = "studies/experimental-episodes/"
        task = "//studies/experimental-episodes/episode-store:verify"
        for path in (
            root + "episode-store/pyproject.toml",
            root + "episode-store/tests/test_ingest_contract.py",
            root + "episode-store/src/ordivon_experimental_episode_store/ingest.py",
            root + "evidence/acceptance/experimental-episode-rw5-bindings.json",
            root + "evidence/corpus-r1/manifest.json",
            root + "evidence/data-products/experimental-episode-analysis-r1/receipt.json",
            "catalogs/data-products/experimental-episode-corpus-r1/odcs.json",
            "studies/data-lifecycle/evidence/data-products-r2/federated-catalog.dcat.jsonld",
            "capabilities/artifact/artifact-delivery/shadow-contracts/dataset-contract-v1.schema.json",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertEqual(plan["queueVerifyTasks"].count(task), 1)
                self.assertNotIn(task + ":postgres", plan["queueVerifyTasks"])
        for path in (
            root + "experiments/evidence-consumer-pilot-r1/pilot.py",
            root + "evidence/analysis/experimental-system-analysis-r1.json",
            root + "evidence/corpus-r1/manifest.json.bak",
            "services/runtime/crates/ordivon-runtime-core/src/lib.rs",
            "catalogs/data-products/unrelated/odcs.json",
        ):
            with self.subTest(path=path):
                self.assertNotIn(task, MODULE.build_plan(changed_files=[path])["queueVerifyTasks"])


class CandidateSourceRedundancyTests(unittest.TestCase):
    """Independent immutable-Git oracle; no operational deletion side effects."""

    def test_distinguishes_same_source_from_different_history_and_real_unique_values(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ordivon-semantic-gc-") as tmp:
            repo = Path(tmp)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    text=True, stderr=subprocess.PIPE, timeout=20,
                ).strip()

            git("init", "-q")
            git("config", "user.email", "gc-oracle@example.invalid")
            git("config", "user.name", "Source value oracle")
            (repo / "consumer.py").write_text("VALUE = 0\n")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")

            (repo / "consumer.py").write_text("VALUE = 1\n")
            git("add", ".")
            git("commit", "-qm", "candidate behavior")
            candidate = git("rev-parse", "HEAD")

            git("checkout", "--detach", "-q", base)
            (repo / "consumer.py").write_text("VALUE = 1\n")
            (repo / "another_owner.py").write_text("NEW = 1\n")
            git("add", ".")
            git("commit", "-qm", "different history same consumer bytes")
            equal_main = git("rev-parse", "HEAD")

            equal = MODULE.assess_candidate_source_redundancy(
                candidate=candidate, main=equal_main, repo=repo,
            )
            self.assertEqual(equal["sourceStanding"], "CANDIDATE_TOUCHED_BLOBS_EQUAL_MAIN")
            self.assertEqual(equal["candidateChangePaths"], ["consumer.py"])
            self.assertEqual(equal["mainDifferingPaths"], [])
            self.assertFalse(equal["candidateInMainHistory"])
            self.assertFalse(equal["retirementAdmissible"])
            self.assertEqual(equal["consumerStanding"], "UNKNOWN_NOT_EXHAUSTIVELY_TRACED")

            (repo / "consumer.py").write_text("VALUE = 2\n")
            git("add", ".")
            git("commit", "-qm", "main has different semantics")
            different_main = git("rev-parse", "HEAD")
            differing = MODULE.assess_candidate_source_redundancy(
                candidate=candidate, main=different_main, repo=repo,
            )
            self.assertEqual(
                differing["sourceStanding"], "CANDIDATE_TOUCHED_BLOBS_DIFFER_FROM_MAIN"
            )
            self.assertEqual(differing["mainDifferingPaths"], ["consumer.py"])
            self.assertFalse(differing["retirementAdmissible"])

            # Changing executable mode changes the Git tree even if blob bytes match.
            git("checkout", "--detach", "-q", equal_main)
            (repo / "consumer.py").chmod(0o755)
            git("add", ".")
            git("commit", "-qm", "mode change in main")
            mode_main = git("rev-parse", "HEAD")
            mode = MODULE.assess_candidate_source_redundancy(
                candidate=candidate, main=mode_main, repo=repo,
            )
            self.assertEqual(mode["mainDifferingPaths"], ["consumer.py"])

            # Historical containment is distinct from current file equality.
            git("checkout", "--detach", "-q", candidate)
            (repo / "consumer.py").write_text("VALUE = 99\n")
            git("add", ".")
            git("commit", "-qm", "revert/change after candidate")
            later = git("rev-parse", "HEAD")
            old = MODULE.assess_candidate_source_redundancy(
                candidate=candidate, main=later, repo=repo,
            )
            self.assertTrue(old["candidateInMainHistory"])
            self.assertEqual(old["mainDifferingPaths"], ["consumer.py"])
            self.assertEqual(
                old["comparisonBasis"], "FIRST_PARENT_ONLY_NOT_FULL_PR_DELTA"
            )

            # An attacker-controlled replace ref must not alter immutable
            # source accounting or introduce an extra candidate-owned path.
            git("replace", candidate, equal_main)
            try:
                sealed = MODULE.assess_candidate_source_redundancy(
                    candidate=candidate, main=different_main, repo=repo,
                )
                self.assertEqual(sealed["candidateChangePaths"], ["consumer.py"])
                self.assertEqual(sealed["mainDifferingPaths"], ["consumer.py"])
            finally:
                git("replace", "-d", candidate)

            for bad in ("main", "0" * 39, "Z" * 40, "x\nHEAD"):
                with self.subTest(candidate=bad):
                    with self.assertRaises(ValueError):
                        MODULE.assess_candidate_source_redundancy(
                            candidate=bad, main=later, repo=repo,
                        )

    def test_historical_head_does_not_certify_full_multicommit_pr_delta(self) -> None:
        # Last-commit equality cannot establish that earlier PR commits
        # remained in main: original branch changes may have been reverted.
        with tempfile.TemporaryDirectory(prefix="ordivon-pr-scope-counterexample-") as tmp:
            repo = Path(tmp)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                    stderr=subprocess.PIPE, timeout=20,
                ).strip()

            git("init", "-q")
            git("config", "user.email", "historical-pr@example.invalid")
            git("config", "user.name", "Historical PR oracle")
            (repo / "early.py").write_text("VALUE = 0\n")
            (repo / "late.py").write_text("VALUE = 0\n")
            git("add", ".")
            git("commit", "-qm", "base")
            (repo / "early.py").write_text("VALUE = 1\n")
            git("add", ".")
            git("commit", "-qm", "earlier branch commit")
            (repo / "late.py").write_text("VALUE = 1\n")
            git("add", ".")
            git("commit", "-qm", "later branch commit")
            candidate = git("rev-parse", "HEAD")
            (repo / "early.py").write_text("VALUE = 0\n")
            git("add", ".")
            git("commit", "-qm", "post-merge revert of earlier feature")
            main = git("rev-parse", "HEAD")

            receipt = MODULE.assess_candidate_source_redundancy(
                candidate=candidate, main=main, repo=repo,
            )
            self.assertTrue(receipt["candidateInMainHistory"])
            self.assertEqual(receipt["candidateChangePaths"], ["late.py"])
            self.assertEqual(receipt["mainMatchingPaths"], ["late.py"])
            self.assertFalse(receipt["fullCandidateDeltaQualified"])
            self.assertEqual(
                receipt["sourceStanding"],
                "HISTORICAL_FIRST_PARENT_ONLY_NO_FULL_PR_REDUNDANCY_JUDGMENT",
            )
            self.assertFalse(receipt["retirementAdmissible"])

    def test_explicit_repository_scope_rejects_ambient_git_dir(self) -> None:
        # git -C repo is not a repository identity fence when Git's location
        # environment is inherited: an unrelated repository can be selected.
        with tempfile.TemporaryDirectory(prefix="ordivon-git-scope-") as tmp:
            repo_a, repo_b = (Path(tmp) / name for name in ("a", "b"))

            def git(repo: Path, *args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    text=True, stderr=subprocess.PIPE, timeout=20,
                ).strip()

            for repo in (repo_a, repo_b):
                repo.mkdir()
                git(repo, "init", "-q")
                git(repo, "config", "user.email", "scope@example.invalid")
                git(repo, "config", "user.name", "Source identity oracle")
                (repo / "source.py").write_text("VALUE = 0\\n")
                git(repo, "add", ".")
                git(repo, "commit", "-qm", "base")

            (repo_b / "source.py").write_text("VALUE = 1\\n")
            git(repo_b, "add", ".")
            git(repo_b, "commit", "-qm", "second")
            foreign_candidate = git(repo_b, "rev-parse", "HEAD")
            (repo_b / "source.py").write_text("VALUE = 2\\n")
            git(repo_b, "add", ".")
            git(repo_b, "commit", "-qm", "third")
            foreign_main = git(repo_b, "rev-parse", "HEAD")

            for ambient in (
                {"GIT_DIR": str(repo_b / ".git")},
                {"GIT_OBJECT_DIRECTORY": str(repo_b / ".git" / "objects")},
            ):
                with self.subTest(ambient=tuple(ambient)):
                    with mock.patch.dict(os.environ, ambient):
                        # Explicit repo A MUST be the source universe,
                        # regardless of inherited repository/object locations.
                        with self.assertRaises(subprocess.CalledProcessError):
                            MODULE.assess_candidate_source_redundancy(
                                candidate=foreign_candidate,
                                main=foreign_main, repo=repo_a,
                            )
                        actual_b = MODULE.assess_candidate_source_redundancy(
                            candidate=foreign_candidate,
                            main=foreign_main, repo=repo_b,
                        )
                        self.assertTrue(actual_b["candidateInMainHistory"])

    def test_native_gitlink_changes_cannot_be_hidden_by_diff_preferences(self) -> None:
        """The immutable tree delta is independent of presentation defaults."""
        with tempfile.TemporaryDirectory(prefix="ordivon-gitlink-delta-") as tmp:
            repo = Path(tmp)
            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                    stderr=subprocess.PIPE, timeout=20,
                ).strip()

            git("init", "-q")
            git("config", "user.email", "source-oracle@example.invalid")
            git("config", "user.name", "Source oracle")
            (repo / "value").write_text("old")
            git("add", ".")
            git("commit", "-qm", "old nested identity")
            nested_old = git("rev-parse", "HEAD")
            (repo / "value").write_text("new")
            git("add", ".")
            git("commit", "-qm", "new nested identity")
            nested_new = git("rev-parse", "HEAD")
            git("update-index", "--add", "--cacheinfo",
                "160000," + nested_old + ",vendor/lib")
            git("commit", "-qm", "fork")
            fork = git("rev-parse", "HEAD")

            git("update-index", "--cacheinfo",
                "160000," + nested_new + ",vendor/lib")
            git("commit", "-qm", "candidate nested dependency")
            candidate = git("rev-parse", "HEAD")
            git("checkout", "--detach", "-q", fork)
            (repo / "main").write_text("main")
            git("add", "main")
            git("commit", "-qm", "independent main")
            main = git("rev-parse", "HEAD")

            git("update-index", "--cacheinfo",
                "160000," + nested_new + ",vendor/lib")
            git("commit", "-qm", "other candidate same dependency")
            other = git("rev-parse", "HEAD")
            git("config", "diff.ignoreSubmodules", "all")
            git("config", "diff.relative", "true")
            self.assertEqual(git("diff", "--name-only", fork, candidate), "")
            self.assertEqual(git("diff", "--ignore-submodules=none",
                                 "--no-relative", "--name-only", fork, candidate),
                             "vendor/lib")
            self.assertEqual(
                MODULE.affected_owners.changed_paths(fork, candidate, source_repo_root=repo),
                ("vendor/lib",),
            )

            receipt = MODULE.assess_candidate_source_redundancy(
                candidate=candidate, main=main, repo=repo)
            self.assertEqual(receipt["candidateChangePaths"], ["vendor/lib"])
            self.assertEqual(receipt["mainDifferingPaths"], ["vendor/lib"])
            self.assertEqual(receipt["sourceStanding"],
                             "CANDIDATE_TOUCHED_BLOBS_DIFFER_FROM_MAIN")
            self.assertFalse(receipt["retirementAdmissible"])
            pair = MODULE.assess_candidate_pair_confluence(
                left=candidate, right=other, repo=repo)
            self.assertEqual(pair["sharedChangedPaths"], ["vendor/lib"])
            self.assertFalse(pair["semanticConfluenceQualified"])
            self.assertFalse(pair["integrationAdmissible"])

    def test_native_cli_on_real_source_cuts_denies_deletion(self) -> None:
        repo = MODULE_PATH.parents[2]
        main = MODULE._git("rev-parse", "HEAD")
        parent = MODULE._git("rev-parse", "HEAD^")
        # A real first-parent change can legitimately exceed the CLI's 256-path
        # independent-review budget (for example an entire S5 catalog move).
        # Select the nearest actual bounded historical pair instead of treating
        # that correct fail-closed budget rejection as a retirement outcome.
        for _ in range(32):
            candidate_base = MODULE._git("rev-parse", f"{parent}^")
            source_paths = MODULE._git(
                "diff", "--no-renames", "--name-only", candidate_base, parent
            )
            if len(source_paths.splitlines()) <= 256:
                break
            main, parent = parent, candidate_base
        else:
            self.fail("no bounded historical Git SourceCut pair available")
        output = subprocess.check_output(
            [sys.executable, str(MODULE_PATH),
             "--retirement-candidate", parent, "--retirement-main", main],
            cwd=repo, text=True, timeout=30,
        )
        import json
        receipt = json.loads(output)
        self.assertEqual(receipt["sourceCuts"]["candidate"], parent)
        self.assertFalse(receipt["retirementAdmissible"])
        self.assertEqual(receipt["installedStanding"], "UNKNOWN")
        proc = subprocess.run(
            [sys.executable, str(MODULE_PATH),
             "--retirement-candidate", parent, "--retirement-main", main,
             "--changed-file", "tools/repo/convergence_plan.py"],
            cwd=repo, text=True, capture_output=True, timeout=30,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("requires only both exact Git cuts", proc.stderr)



class CandidatePairConfluenceTests(unittest.TestCase):
    """Native three-way Git oracle: clean syntax is NOT semantic agreement."""

    def test_shared_consumer_clean_merge_still_requires_independent_review(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ordivon-hk02-merge-") as tmp:
            repo = Path(tmp)
            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    text=True, stderr=subprocess.PIPE, timeout=20,
                ).strip()
            git("init", "-q")
            git("config", "user.email", "hk02@example.invalid")
            git("config", "user.name", "HK02 verifier")
            source = repo / "consumer.py"
            lines = [f"VALUE_{i} = 0\n" for i in range(12)]
            source.write_text("".join(lines))
            git("add", ".")
            git("commit", "-qm", "common base")
            base = git("rev-parse", "HEAD")

            # Two distinct changes to one file merge cleanly at text level.
            lines_a = list(lines)
            lines_a[1] = "VALUE_1 = 101\n"
            source.write_text("".join(lines_a))
            git("commit", "-qam", "A modifies consumer first clause")
            left = git("rev-parse", "HEAD")

            git("checkout", "--detach", "-q", base)
            lines_b = list(lines)
            lines_b[10] = "VALUE_10 = 202\n"
            source.write_text("".join(lines_b))
            git("commit", "-qam", "B modifies consumer last clause")
            right = git("rev-parse", "HEAD")

            receipt = MODULE.assess_candidate_pair_confluence(
                left=left, right=right, repo=repo,
            )
            self.assertEqual(receipt["gitMergeStanding"], "CLEAN")
            self.assertEqual(receipt["sharedChangedPaths"], ["consumer.py"])
            self.assertEqual(receipt["consumerCompatibilityStanding"],
                             "UNKNOWN_UNOBSERVED_CONSUMERS")
            self.assertFalse(receipt["semanticConfluenceQualified"])
            self.assertFalse(receipt["integrationAdmissible"])
            self.assertEqual(git("status", "--porcelain"), "")

            # Different semantic requirements for the same clause must
            # yield a textual conflict, not a false clean result.
            git("checkout", "--detach", "-q", base)
            lines_conflict = list(lines)
            lines_conflict[1] = "VALUE_1 = 303\n"
            source.write_text("".join(lines_conflict))
            git("commit", "-qam", "C conflicts on A clause")
            conflict = git("rev-parse", "HEAD")
            conflicting = MODULE.assess_candidate_pair_confluence(
                left=left, right=conflict, repo=repo,
            )
            self.assertEqual(conflicting["gitMergeStanding"], "CONFLICT")
            self.assertFalse(conflicting["integrationAdmissible"])

            # Independent file changes can merge textually, but a transitive
            # consumer or environmental effect remains unobserved.
            git("checkout", "--detach", "-q", base)
            (repo / "other.py").write_text("VALUE = 3\n")
            git("add", ".")
            git("commit", "-qm", "D touches a different file")
            independent = git("rev-parse", "HEAD")
            disjoint = MODULE.assess_candidate_pair_confluence(
                left=left, right=independent, repo=repo,
            )
            self.assertEqual(disjoint["gitMergeStanding"], "CLEAN")
            self.assertEqual(disjoint["sharedChangedPaths"], [])
            self.assertFalse(disjoint["integrationAdmissible"])
            for bad in ("HEAD", "0" * 39, "F" * 40, "x\nHEAD"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    MODULE.assess_candidate_pair_confluence(
                        left=bad, right=right, repo=repo,
                    )



    def test_two_individually_valid_disjoint_changes_can_break_merged_consumer(self) -> None:
        """Independent semantic counterexample against Git-clean=>compatible."""
        with tempfile.TemporaryDirectory(prefix="ordivon-hk02-consumer-cex-") as tmp:
            repo = Path(tmp) / "source"
            repo.mkdir()
            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                    stderr=subprocess.PIPE, timeout=20,
                ).strip()
            def consumer_passes(root: Path) -> bool:
                return subprocess.run(
                    [sys.executable, "-B", "-c",
                     "from consumer import run; assert run() == 2"],
                    cwd=root, capture_output=True, timeout=15,
                ).returncode == 0
            git("init", "-q")
            git("config", "user.name", "HK02 CEX")
            git("config", "user.email", "hk02-cex@example.invalid")
            provider = repo / "provider.py"
            consumer = repo / "consumer.py"
            provider.write_text("def value(x):\n    return x + 1\n")
            consumer.write_text("from provider import value\ndef run():\n    return value(1)\n")
            git("add", ".")
            git("commit", "-qm", "base provider consumer")
            base = git("rev-parse", "HEAD")
            self.assertTrue(consumer_passes(repo))

            # Candidate A narrows the provider behavior but old consumer
            # stays correct. Candidate B changes only the call pattern
            # but is correct against the base provider.
            provider.write_text(
                "def value(x):\n    return x + 1 if x == 1 else 0\n"
            )
            git("commit", "-qam", "A valid provider change")
            left = git("rev-parse", "HEAD")
            self.assertTrue(consumer_passes(repo))
            git("checkout", "--detach", "-q", base)
            consumer.write_text(
                "from provider import value\ndef run():\n    return value(0) + 1\n"
            )
            git("commit", "-qam", "B valid call pattern change")
            right = git("rev-parse", "HEAD")
            self.assertTrue(consumer_passes(repo))

            receipt = MODULE.assess_candidate_pair_confluence(
                left=left, right=right, repo=repo
            )
            self.assertEqual(receipt["gitMergeStanding"], "CLEAN")
            self.assertEqual(receipt["sharedChangedPaths"], [])
            self.assertFalse(receipt["semanticConfluenceQualified"])
            self.assertFalse(receipt["integrationAdmissible"])

            # Build actual Git's proposed merged tree, not an AST or
            # synthetic expectation. Read its two real files and execute
            # the same consumer oracle against the merged candidate.
            merge_tree = git("merge-tree", "--write-tree", left, right)
            merged = Path(tmp) / "merged"
            merged.mkdir()
            for path in ("provider.py", "consumer.py"):
                (merged / path).write_bytes(
                    subprocess.check_output(
                        ["git", "-C", str(repo), "show",
                         f"{merge_tree}:{path}"], timeout=20,
                    )
                )
            self.assertFalse(
                consumer_passes(merged),
                "Git CLEAN can still violate actual consumer behavior",
            )
            self.assertEqual(git("status", "--porcelain"), "")

    def test_crisscross_best_ancestors_use_native_git_resolution(self) -> None:
        """Do not reject Git-supported virtual-ancestor merge topologies."""
        with tempfile.TemporaryDirectory(prefix="ordivon-hk02-crisscross-") as tmp:
            repo = Path(tmp)
            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                    stderr=subprocess.PIPE, timeout=20,
                ).strip()
            git("init", "-q")
            git("config", "user.name", "HK02 merge base")
            git("config", "user.email", "hk02-base@example.invalid")
            (repo / "one.txt").write_text("zero\n")
            git("add", ".")
            git("commit", "-qm", "O")
            o = git("rev-parse", "HEAD")
            (repo / "one.txt").write_text("A\n")
            git("commit", "-qam", "A")
            a = git("rev-parse", "HEAD")
            git("checkout", "--detach", "-q", o)
            (repo / "two.txt").write_text("B\n")
            git("add", ".")
            git("commit", "-qm", "B")
            b = git("rev-parse", "HEAD")

            # Two histories share incomparable A and B best ancestors.
            # git commit-tree constructs source-only fixture commits
            # without a real working-tree merge or branch mutation.
            tree = git("rev-parse", o + "^{tree}")
            left = git("commit-tree", tree, "-p", a, "-p", b, "-m", "M1")
            right = git("commit-tree", tree, "-p", b, "-p", a, "-m", "M2")
            bases = set(git("merge-base", "--all", left, right).splitlines())
            self.assertEqual(bases, {a, b})
            # Some installed Git versions fail to evaluate this unusual
            # but valid commit DAG. Preserve the fail-closed owner boundary:
            # return a conservative preview or raise an explicit error,
            # never infer integration from a native merge failure.
            try:
                receipt = MODULE.assess_candidate_pair_confluence(
                    left=left, right=right, repo=repo,
                )
            except ValueError as exc:
                self.assertIn("native merge-tree could not inspect", str(exc))
            else:
                self.assertEqual(
                    set(receipt["sourceCuts"]["allBestMergeBases"]), {a, b}
                )
                self.assertIsNone(receipt["sourceCuts"]["commonMergeBase"])
                self.assertEqual(
                    receipt["sourcePathStanding"],
                    "MULTIPLE_MERGE_BASES_CONSERVATIVE_UNION",
                )
                self.assertFalse(receipt["integrationAdmissible"])
                self.assertFalse(receipt["semanticConfluenceQualified"])

class SourceCutGitEnvironmentTests(unittest.TestCase):
    def test_sourcecut_git_resolve_uses_current_repo_not_foreign_git_dir(self) -> None:
        # build_plan uses _git before calling affected_owners.changed_paths.
        # Both edges must bind the same actual repository.
        with tempfile.TemporaryDirectory(prefix="ordivon-repo-git-env-") as tmp:
            root = Path(tmp)
            local, foreign = root / "local", root / "foreign"
            for repo in (local, foreign):
                repo.mkdir()
                subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
                subprocess.run(["git", "-C", str(repo), "config",
                                "user.email", "test@example.invalid"], check=True)
                subprocess.run(["git", "-C", str(repo), "config",
                                "user.name", "Owner Git testcase"], check=True)
                (repo / "manifest.txt").write_text(repo.name + "\n")
                subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
                subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)

            original = Path.cwd()
            try:
                os.chdir(local)
                intended = MODULE._git("rev-parse", "HEAD")
                with mock.patch.dict(os.environ, {
                    "GIT_DIR": str(foreign / ".git"),
                    "GIT_OBJECT_DIRECTORY": str(foreign / ".git" / "objects"),
                }):
                    self.assertEqual(MODULE._git("rev-parse", "HEAD"), intended)
            finally:
                os.chdir(original)


def _reuse_fixed_native_mise_validation(test):
    """Recheck the same native facts on both sides of a fixed Git fixture sweep."""
    import ci_mise_source_witness as witness

    @wraps(test)
    def wrapped(self):
        repo = MODULE.ROOT_TASKS_PATH.parent
        inventory = MODULE.affected_owners.verification_projects
        projects = inventory(repo)
        source = MODULE.ROOT_TASKS_PATH.read_bytes()
        native = MODULE._mise_tasks
        calls = {}

        def read(*args):
            if args not in calls:
                calls[args] = native(*args)
            return calls[args]

        qualify = cache(witness.qualify)
        with (
            mock.patch.object(MODULE.affected_owners, "verification_projects", cache(inventory)),
            mock.patch.object(witness, "qualify", qualify),
            mock.patch.object(MODULE, "_mise_tasks", read),
        ):
            test(self)
        self.assertEqual(projects, inventory(repo))
        self.assertEqual(MODULE.ROOT_TASKS_PATH.read_bytes(), source)
        if qualify.cache_info().currsize:
            witness.qualify(repo)
        self.assertIn((repo, "ls", "--all", "--hidden"), calls)
        self.assertIn((repo, "validate"), calls)

        # Concurrent runs update top-level Mise execution telemetry without
        # changing task definitions. Keep full validation diagnostics and
        # every other field, including any nested key named history.
        def binding(command, value):
            def definition(row):
                return {key: item for key, item in row.items() if key != "history"}

            if command == "ls":
                return [definition(row) for row in value]
            if command == "info":
                return definition(value)
            return value

        for args, expected in calls.items():
            self.assertEqual(binding(args[1], expected), binding(args[1], native(*args)))

    return wrapped


class ConvergencePlanTests(unittest.TestCase):
    def test_sweep_ignores_only_native_task_run_history(self):
        repo = MODULE.ROOT_TASKS_PATH.parent
        listing = (repo, "ls", "--all", "--hidden")
        info = (repo, "info", "//demo:verify")
        validate = (repo, "validate")

        @_reuse_fixed_native_mise_validation
        def sweep(case):
            for args in (listing, info, validate):
                MODULE._mise_tasks(*args)

        task = {"source": "mise.toml", "run": ["test"], "history": {"runs": 1}}
        latest = {**task, "history": {"runs": 2}}
        for listing_row, info_row, issues, valid in [
            (latest, latest, [], True),
            ({**latest, "source": "other.toml"}, latest, [], False),
            (latest, {**latest, "run": ["false"]}, [], False),
            (latest, latest, [{"category": "empty-script"}], False),
        ]:
            with mock.patch.object(MODULE, "_mise_tasks", side_effect=[
                [task], task, {"issues": []}, [listing_row], info_row, {"issues": issues},
            ]):
                if valid:
                    sweep(self)
                else:
                    with self.assertRaises(AssertionError):
                        sweep(self)

    def test_original_issuer_locator_runs_once_per_graph_evaluation(self) -> None:
        original = MODULE._original_harness_issuer_behavior_source
        with mock.patch.object(
            MODULE, "_original_harness_issuer_behavior_source", wraps=original,
        ) as locate:
            first_consumers = []
            first = MODULE.load_dependency_graph(test_only_consumers=first_consumers)
            self.assertEqual(locate.call_count, 1)
            second_consumers = []
            second = MODULE.load_dependency_graph(test_only_consumers=second_consumers)
            self.assertEqual(locate.call_count, 2)
        self.assertEqual(first, second)
        self.assertEqual(first_consumers, second_consumers)

    @_reuse_fixed_native_mise_validation
    def test_all_native_owner_combinations_preserve_mandatory_queue_closure(self) -> None:
        """A finite consumer CDC bridge for existing R2.1 monotone-impact laws.

        The Lean ImpactReach/demand_monotone laws apply to qualified roots and
        edges, not arbitrary Python. Protect the actual CI-facing queue against
        omissions for every currently declared natural Owner and ordered pair.
        Future Owners extend this finite fixture without new registry metadata.
        This is source/selected-task evidence, never implementation refinement
        or installed effect acceptance.
        """
        repo = MODULE_PATH.parents[2]
        native_owners = MODULE.affected_owners.verification_projects()
        self.assertTrue(native_owners)
        actual_paths: dict[str, str] = {}
        plans: dict[str, dict[str, object]] = {}
        for owner in native_owners:
            git_paths = subprocess.check_output(
                ["git", "ls-files", "-z", "--", owner.root],
                cwd=repo, timeout=20,
            ).split(b"\0")
            candidates = [os.fsdecode(path) for path in git_paths if path]
            self.assertTrue(candidates, f"no real tracked source for {owner.name}")
            source = candidates[0]
            self.assertTrue((repo / source).is_file(), source)
            actual_paths[owner.name] = source
            plan = MODULE.build_plan(changed_files=[source])
            plans[owner.name] = plan
            self.assertIn(owner.name, plan["verificationOwners"])
            self.assertIn(owner.queue_task, plan["queueVerifyTasks"])
            with self.assertRaisesRegex(ValueError, "queue source impact"):
                MODULE.validate_queue_task_selection([], [], [source])
            MODULE.validate_queue_task_selection(
                plan["verificationOwners"], plan["queueVerifyTasks"], [source]
            )

        # All ordered two-Owner source changes preserve both closures.
        for left in native_owners:
            for right in native_owners:
                paths = [actual_paths[left.name], actual_paths[right.name]]
                plan = MODULE.build_plan(changed_files=paths)
                expected = (
                    set(plans[left.name]["queueVerifyTasks"])
                    | set(plans[right.name]["queueVerifyTasks"])
                )
                self.assertLessEqual(expected, set(plan["queueVerifyTasks"]))
                MODULE.validate_queue_task_selection(
                    plan["verificationOwners"], plan["queueVerifyTasks"], paths
                )

        # The separately real Formal task must survive any Owner change.
        for owner in native_owners:
            paths = [actual_paths[owner.name], "tools/formal/Proof.qnt"]
            plan = MODULE.build_plan(changed_files=paths)
            self.assertEqual(plan["queueVerifyTasks"].count("formal:verify"), 1)
            MODULE.validate_queue_task_selection(
                plan["verificationOwners"], plan["queueVerifyTasks"], paths
            )

        cross_cutting = ["tools/repo/owners.toml"]
        plan = MODULE.build_plan(changed_files=cross_cutting)
        self.assertEqual(set(plan["verificationOwners"]),
                         {owner.name for owner in native_owners})
        with self.assertRaisesRegex(ValueError, "queue source impact"):
            MODULE.validate_queue_task_selection([], [], cross_cutting)
        # Manual/scheduled complete verification has no scoped source delta.
        MODULE.validate_queue_task_selection(
            [owner.name for owner in native_owners],
            [owner.queue_task for owner in native_owners],
        )

    def test_real_project_skill_change_retains_skills_verification_consumer(self) -> None:
        # extensions/chatgpt-skills-mcp/tests/test_recursive_lego_math_discovery.py reads this source.
        path = ".agents/skills/recursive-lego-calculus/SKILL.md"
        plan = MODULE.build_plan(changed_files=[path])
        self.assertIn("//extensions/chatgpt-skills-mcp", plan["verificationOwners"])
        self.assertIn("//extensions/chatgpt-skills-mcp:verify", plan["queueVerifyTasks"])
        with self.assertRaisesRegex(ValueError, "queue source impact"):
            MODULE.validate_queue_task_selection([], [], [path])
        MODULE.validate_queue_task_selection(
            plan["verificationOwners"], plan["queueVerifyTasks"], [path]
        )
        self.assertEqual(
            MODULE.build_plan(changed_files=["docs/agent-skills-example.md"])[
                "queueVerifyTasks"
            ],
            [],
        )

    def test_runtime_release_workflow_retains_actual_runtime_gate(self) -> None:
        path = ".github/workflows/runtime-release.yml"
        plan = MODULE.build_plan(changed_files=[path])
        self.assertIn("//services/runtime", plan["verificationOwners"])
        self.assertIn("//services/runtime:verify", plan["queueVerifyTasks"])
        with self.assertRaisesRegex(ValueError, "queue source impact"):
            MODULE.validate_queue_task_selection([], [], [path])

    def test_exact_git_replace_cannot_erase_formal_source_queue_or_spoof_tree(self) -> None:
        """LEGO 2.1 source identity must not follow mutable Git replacement refs.

        Run the actual native CLI with a disposable, independently constructed
        Git commit DAG. Do not touch the worktree's shared Git replacement refs.
        """
        with tempfile.TemporaryDirectory(prefix="ordivon-queue-git-replace-") as temp:
            repo = Path(temp)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    text=True, stderr=subprocess.PIPE,
                ).strip()

            git("init", "-q")
            git("config", "user.email", "formal-cut-fixture@example.invalid")
            git("config", "user.name", "Ordivon source-cut fixture")
            _seed_subject_projects(repo)
            (repo / "tools/formal").mkdir(parents=True)
            (repo / "docs").mkdir()
            (repo / "tools/formal/Proof.qnt").write_text("version 1\\n")
            (repo / "docs/note.md").write_text("version 1\\n")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")

            (repo / "tools/formal/Proof.qnt").write_text("version 2\\n")
            git("add", ".")
            git("commit", "-qm", "real formal proof change")
            real = git("rev-parse", "HEAD")
            real_tree = git("--no-replace-objects", "rev-parse", real + "^{tree}")

            git("checkout", "--detach", "-q", base)
            (repo / "docs/note.md").write_text("version 2\\n")
            git("add", ".")
            git("commit", "-qm", "docs-only decoy")
            decoy = git("rev-parse", "HEAD")
            git("checkout", "--detach", "-q", real)
            git("replace", real, decoy)

            output = subprocess.check_output(
                [
                    sys.executable, str(MODULE_PATH),
                    "--base", base, "--head", real, "--format", "json",
                ],
                cwd=repo, text=True, stderr=subprocess.PIPE, timeout=30,
            )
            plan = __import__("json").loads(output)
            self.assertEqual(plan["headRevision"], real)
            self.assertEqual(plan["headTree"], real_tree)
            self.assertEqual(plan["changedPaths"], ["tools/formal/Proof.qnt"])
            self.assertEqual(plan["queueVerifyTasks"], ["formal:verify"])

    def test_git_graft_cannot_hide_required_formal_task_from_real_queue(self) -> None:
        """Exact Git SourceCut ancestors cannot be rewritten by local grafts."""
        with tempfile.TemporaryDirectory(prefix="ordivon-queue-git-graft-") as temp:
            repo = Path(temp)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args],
                    text=True, stderr=subprocess.PIPE,
                ).strip()

            git("init", "-q")
            git("config", "user.email", "formal-cut-fixture@example.invalid")
            git("config", "user.name", "Ordivon source-cut fixture")
            _seed_subject_projects(repo)
            (repo / "tools/formal").mkdir(parents=True)
            (repo / "tools/formal/Proof.qnt").write_text("before\n")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")

            (repo / "tools/formal/Proof.qnt").write_text("after\n")
            git("add", ".")
            git("commit", "-qm", "real formal proof source delta")
            head = git("rev-parse", "HEAD")
            real_tree = git("--no-replace-objects", "rev-parse", head + "^{tree}")

            # Construct a different root with exactly the new head's tree.
            # Forging a common ancestor can make a three-dot Git diff empty
            # even with --no-replace-objects unless grafts are also disabled.
            graft_parent = git("commit-tree", real_tree, "-m", "false common ancestor")
            grafts = repo / ".git/info/grafts"
            grafts.write_text(
                base + " " + graft_parent + "\n"
                + head + " " + graft_parent + "\n"
            )

            output = subprocess.check_output(
                [
                    sys.executable, str(MODULE_PATH),
                    "--base", base, "--head", head, "--format", "json",
                ],
                cwd=repo, text=True, stderr=subprocess.PIPE, timeout=30,
            )
            plan = __import__("json").loads(output)
            self.assertEqual(plan["headRevision"], head)
            self.assertEqual(plan["headTree"], real_tree)
            self.assertEqual(plan["changedPaths"], ["tools/formal/Proof.qnt"])
            self.assertEqual(plan["queueVerifyTasks"], ["formal:verify"])
    def test_phase2_temporal_git_frontier_composes_with_canonical_consumers(self) -> None:
        """Two Git cuts -> exact changed members -> mandatory native verifier.

        Source & task-selection contract only, NOT runtime effect or theorem.
        """
        # Materialize the exact current source in an isolated local clone.
        # The oracle owns its two-commit interval: no unrelated repository
        # history, network fetch, or permanent workspace state is necessary.
        temp = tempfile.TemporaryDirectory(prefix="ordivon-temporal-")
        self.addCleanup(temp.cleanup)
        original = MODULE_PATH.parents[2]
        root = Path(temp.name) / "checkout"
        subprocess.run(
            ["git", "clone", "--quiet", "--shared", "--no-checkout",
             str(original), str(root)],
            check=True, capture_output=True, timeout=30,
        )

        def git(*args: str) -> str:
            return subprocess.check_output(
                ["git", "-C", str(root), "--no-replace-objects", *args],
                text=True, stderr=subprocess.PIPE, timeout=30,
            ).strip()

        source_cut = MODULE._git("rev-parse", "HEAD")
        git("checkout", "--quiet", "--detach", source_cut)
        git("config", "user.name", "Temporal consumer fixture")
        git("config", "user.email", "temporal-fixture@example.invalid")
        base = git("rev-parse", "HEAD")
        formal = root / "tools/formal/mise.toml"
        formal.write_bytes(formal.read_bytes() + b"\n# controlled temporal source change\n")
        docs = root / "docs/architecture/temporal-impact-fixture.md"
        self.assertFalse(docs.exists())
        docs.write_text("Independent repository-only fixture change.\n")
        git("add", "--", "tools/formal/mise.toml",
            "docs/architecture/temporal-impact-fixture.md")
        git("commit", "--quiet", "-m", "controlled scoped and unscoped source changes")
        head = git("rev-parse", "HEAD")
        self.assertEqual(git("rev-parse", "HEAD^"), base)
        env = {**os.environ, "MISE_TRUSTED_CONFIG_PATHS": str(root)}
        cli = [sys.executable, str(root / "tools/repo/convergence_plan.py")]

        def invoke(*, base: str, head: str, prefixes: list[str]) -> dict:
            command = [*cli, "--base", base, "--head", head]
            for prefix in prefixes:
                command.extend(("--impact-prefix", prefix))
            return json.loads(subprocess.check_output(
                command, cwd=root, env=env, text=True, stderr=subprocess.PIPE,
                timeout=120,
            ))

        receipt = invoke(base=base, head=head, prefixes=["tools/formal/"])
        self.assertEqual(receipt["sourceCuts"]["current"], head)
        self.assertIn("tools/formal/mise.toml", receipt["selectedChangedPaths"])
        self.assertEqual(receipt["queueVerifyTasks"], ["formal:verify"])
        self.assertFalse(receipt["proofReuseAdmissible"])
        self.assertEqual(
            receipt["verificationStanding"],
            "SCOPE_INCOMPLETE_NO_COMPLETE_QUEUE_ADMISSION",
        )
        coverage = receipt["gitDeltaCoverage"]
        self.assertFalse(coverage["allTrackedGitChangesObserved"])
        self.assertEqual(
            coverage["observedChangedPathCount"] +
            coverage["unobservedChangedPathCount"],
            coverage["exactChangedPathCount"],
        )
        self.assertGreater(coverage["unobservedChangedPathCount"], 0)
        self.assertLessEqual(len(coverage["unobservedChangedPathWitness"]), 8)
        self.assertEqual(receipt["runtimeCallStanding"], "UNKNOWN")
        self.assertEqual(receipt["installedEffectStanding"], "UNKNOWN")
        self.assertEqual(receipt["sourceConsumerEvidence"]["queueVerifyTasks"], ["formal:verify"])
        self.assertFalse(receipt["sourceConsumerEvidence"]["impactClosureAdmissible"])
        self.assertEqual(receipt["sourceConsumerEvidence"]["sourceCut"], head)
        args = [
            *cli, "--base", base, "--head", head,
            "--impact-prefix", "tools/formal/"
        ]
        actual = __import__("json").loads(subprocess.check_output(args, cwd=root, env=env, text=True, timeout=120))
        self.assertEqual(actual["selectedChangedPaths"], receipt["selectedChangedPaths"])
        partial_queue = subprocess.run(
            [*args, "--format", "queue-tasks"],
            cwd=root, env=env, text=True, capture_output=True, check=False, timeout=120,
        )
        self.assertNotEqual(partial_queue.returncode, 0)
        self.assertEqual(partial_queue.stdout, "")
        self.assertIn("unobserved Git source changes", partial_queue.stderr)
        empty = invoke(
            base=base, head=head, prefixes=["tools/formal/not-a-real-subtree/"]
        )
        self.assertEqual(empty["queueVerifyTasks"], [])
        self.assertEqual(empty["sourceConsumerEvidence"]["changedSourceInputs"], [])
        self.assertEqual(empty["sourceConsumerEvidence"]["sourceCut"], head)
        self.assertFalse(empty["sourceConsumerEvidence"]["proofReuseAdmissible"])
        self.assertFalse(empty["proofReuseAdmissible"])
        self.assertEqual(empty["gitDeltaCoverage"]["observedChangedPathCount"], 0)
        self.assertGreater(empty["gitDeltaCoverage"]["unobservedChangedPathCount"], 0)
        self.assertFalse(empty["gitDeltaCoverage"]["allTrackedGitChangesObserved"])
        # Exact no-change interval is complete in Git SOURCE space only.
        # It is not evidence that current code/installation is correct.
        unchanged = invoke(
            base=head, head=head, prefixes=["tools/repo/"]
        )
        self.assertTrue(unchanged["gitDeltaCoverage"]["allTrackedGitChangesObserved"])
        self.assertEqual(unchanged["gitDeltaCoverage"]["exactChangedPathCount"], 0)
        self.assertEqual(unchanged["sourceConsumerEvidence"]["changedSourceInputs"], [])
        self.assertEqual(unchanged["sourceConsumerEvidence"]["sourceCut"], head)
        self.assertFalse(unchanged["proofReuseAdmissible"])
        for wrong in (
            dict(base=base, head=base, prefixes=["tools/formal/"]),
            dict(base=base, head=head, prefixes=["tools/formal/", "tools/formal/"]),
            dict(base=base, head=head, prefixes=["../unbounded/"]),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                invoke(**wrong)
        forged = subprocess.run(
            [*args, "--changed-file", "docs/README.md"],
            text=True, capture_output=True, check=False
        )
        self.assertNotEqual(forged.returncode, 0)
        self.assertIn("no competing", forged.stderr)

    def test_empty_temporal_change_still_rejects_dirty_producer_and_policy(self) -> None:
        """No Git delta never certifies a drifted live verification contract."""
        head = MODULE._git("rev-parse", "HEAD")
        root = MODULE_PATH.parents[2]
        for relative, expected_error in (
            ("tools/repo/owners.toml", "verification contract differs"),
            ("tools/repo/convergence_plan.py", "executed producer source differs"),
        ):
            source = root / relative
            original = source.read_bytes()
            try:
                source.write_bytes(original + b"\\n# synthetic sourcecut drift fixture\\n")
                with self.assertRaisesRegex(ValueError, expected_error):
                    MODULE.build_qualified_temporal_impact(
                        base=head, head=head, prefixes=["tools/repo/"]
                    )
            finally:
                source.write_bytes(original)

    def test_impact_without_a_present_python_provider_needs_no_ast_scan(self) -> None:
        cut = MODULE._git("rev-parse", "HEAD")
        lean = "tools/formal/RecursiveLegoRefinement.lean"
        missing = "tools/repo/definitely-absent.py"
        for plan in (
            MODULE.build_plan(base=cut, head=cut),
            MODULE.build_plan(changed_files=[lean, missing]),
        ):
            with self.subTest(paths=plan["changedPaths"]), mock.patch(
                "ast.parse", side_effect=AssertionError("unrelated Python source parsed")
            ):
                result = MODULE.explain_source_impacts(plan, source_cut=cut)
                self.assertEqual(result["staticPythonCandidateCount"], 0)
                self.assertEqual(result["queueVerifyTasks"], plan["queueVerifyTasks"])
                self.assertEqual(result["unindexedChangedPaths"],
                                 [missing] if plan["changedPaths"] else [])
                self.assertFalse(result["impactClosureAdmissible"])
                self.assertFalse(result["proofReuseAdmissible"])

    def test_self_hosted_impact_explanation_binds_real_source_and_verification(self) -> None:
        source = "tools/repo/affected_owners.py"
        plan = MODULE.build_plan(changed_files=[source])
        explanation = MODULE.explain_source_impacts(plan, source_cut=MODULE._git("rev-parse", "HEAD"))
        self.assertEqual(explanation["sourceCut"], MODULE._git("rev-parse", "HEAD"))
        self.assertEqual(explanation["sourceTree"], MODULE._git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(explanation["queueVerifyTasks"], plan["queueVerifyTasks"])
        self.assertEqual(explanation["verificationStanding"], "REQUIRED_NOT_EXECUTED_BY_PROJECTION")
        target = next(item for item in explanation["changedSourceInputs"] if item["path"] == source)
        self.assertTrue(target["sourceCellRef"].startswith("source-cell:sha256:"))
        self.assertTrue(target["gitSourceIdentity"].startswith(("100644:blob:", "100755:blob:")))
        self.assertTrue(target["candidateConsumers"])
        self.assertIn(
            "tools/repo/convergence_plan.py",
            {c["consumerPath"] for c in target["candidateConsumers"]},
        )
        self.assertTrue(all(
            c["relation"] == "STATIC_PYTHON_IMPORT_CANDIDATE_NOT_RUNTIME_CALL"
            and c["runtimeCallStanding"] == "UNKNOWN"
            for c in target["candidateConsumers"]
        ))
        self.assertFalse(explanation["impactClosureAdmissible"])
        self.assertFalse(explanation["proofReuseAdmissible"])

    def test_self_hosted_empty_queue_is_not_a_required_unexecuted_task(self) -> None:
        """R2.1 nonvacuity: no scoped task is not an unexecuted required one."""
        cut = MODULE._git("rev-parse", "HEAD")
        source = "docs/architecture/ORDIVON_COMPOSITION_ARCHITECTURE_R1.md"
        plan = MODULE.build_plan(changed_files=[source])
        self.assertEqual(plan["queueVerifyTasks"], [])
        result = MODULE.explain_source_impacts(plan, source_cut=cut)
        self.assertEqual(result["queueVerifyTasks"], [])
        self.assertEqual(result["verificationOwners"], [])
        self.assertEqual(
            result["verificationStanding"], "NO_NATIVE_QUEUE_TASK_SELECTED_IN_SCOPE"
        )
        self.assertFalse(result["proofReuseAdmissible"])
        self.assertFalse(result["impactClosureAdmissible"])
        self.assertEqual(result["runtimeCallStanding"], "UNKNOWN")
        cli = subprocess.check_output(
            [sys.executable, str(MODULE_PATH),
             "--changed-file", source, "--explain-impacts"],
            cwd=MODULE_PATH.parents[2], text=True, timeout=45,
        )
        result_cli = __import__("json").loads(cli)
        self.assertEqual(result_cli["verificationStanding"],
                         result["verificationStanding"])

    def test_self_hosted_formal_source_impact_preserves_existing_real_task(self) -> None:
        plan = MODULE.build_plan(changed_files=["tools/formal/RecursiveLegoRefinement.lean"])
        explanation = MODULE.explain_source_impacts(
            plan, source_cut=MODULE._git("rev-parse", "HEAD")
        )
        self.assertEqual(explanation["queueVerifyTasks"], ["formal:verify"])
        self.assertEqual(explanation["verificationStanding"],
                         "REQUIRED_NOT_EXECUTED_BY_PROJECTION")
        self.assertEqual(explanation["verificationOwners"], [])
        self.assertEqual(explanation["unindexedChangedPaths"], [])
        self.assertEqual(explanation["changedSourceInputs"][0]["candidateConsumers"], [])
        self.assertEqual(explanation["nonPythonConsumerStanding"], "NOT_ANALYZED")

    def test_self_hosted_impact_rejects_mismatched_source_cut_and_forged_tasks(self) -> None:
        cut = MODULE._git("rev-parse", "HEAD")
        plan = MODULE.build_plan(changed_files=["tools/formal/verify.py"])
        pinned = {**plan, "headRevision": cut}
        with self.assertRaisesRegex(ValueError, "SourceCut mismatch"):
            MODULE.explain_source_impacts(pinned, source_cut="0" * 40)
        forged = {**plan, "queueVerifyTasks": []}
        with self.assertRaisesRegex(ValueError, "queue source impact|queue .*task|queue task selection"):
            MODULE.explain_source_impacts(forged, source_cut=cut)

    def test_self_hosted_root_task_change_composes_formal_and_owner_tasks(self) -> None:
        """Peer Formal root-entrypoint rule and source evidence compose in one call."""
        plan = MODULE.build_plan(changed_files=["mise.toml"])
        evidence = MODULE.explain_source_impacts(
            plan, source_cut=MODULE._git("rev-parse", "HEAD")
        )
        owner_count = len(MODULE.affected_owners.verification_projects())
        self.assertEqual(len(evidence["verificationOwners"]), owner_count)
        self.assertEqual(len(evidence["queueVerifyTasks"]), owner_count + 1)
        self.assertEqual(evidence["queueVerifyTasks"].count("formal:verify"), 1)
        self.assertEqual(evidence["queueVerifyTasks"], plan["queueVerifyTasks"])
        self.assertEqual(
            evidence["changedSourceInputs"][0]["sourceStanding"],
            "EXACT_GIT_SOURCE_PRESENT",
        )
        self.assertFalse(evidence["proofReuseAdmissible"])

    def test_self_hosted_impact_rejects_forged_owner_selection_even_with_valid_tasks(self) -> None:
        """Never accept a caller-manufactured reduced queue as canonical impact."""
        source = "services/runtime/formal/RuntimeDispatchR1.trace-r1.json"
        plan = MODULE.build_plan(changed_files=[source])
        self.assertEqual(plan["verificationOwners"], ["//packages/composition", "//services/runtime"])
        cut = MODULE._git("rev-parse", "HEAD")
        for owners, tasks in (
            ([], []),
            (["//services/runtime"], ["//services/runtime:verify"]),
        ):
            with self.subTest(owners=owners, tasks=tasks):
                forged = {**plan, "verificationOwners": owners, "queueVerifyTasks": tasks}
                with self.assertRaisesRegex(ValueError, "queue source impact|noncanonical source impact"):
                    MODULE.explain_source_impacts(forged, source_cut=cut)

    def test_self_hosted_impact_rejects_uncommitted_executed_producer_bytes(self) -> None:
        """A source-bound explanation must not hide mutable producer code drift."""
        plan = MODULE.build_plan(changed_files=["tools/formal/verify.py"])
        cut = MODULE._git("rev-parse", "HEAD")
        root = MODULE_PATH.parents[2]
        for relative in (
            "tools/repo/convergence_plan.py",
            "tools/repo/affected_owners.py",
            "tools/repo/exhaustive_coverage.py",
        ):
            with self.subTest(producer=relative):
                file = root / relative
                exact = file.read_bytes()
                try:
                    file.write_bytes(exact + b"\n# drift injected only for source-qualification test\n")
                    with self.assertRaisesRegex(ValueError, "executed producer source"):
                        MODULE.explain_source_impacts(plan, source_cut=cut)
                finally:
                    file.write_bytes(exact)

    def test_self_hosted_impact_rejects_uncommitted_root_task_manifest(self) -> None:
        """Chosen task commands are consumed from root mise, not just Owner names."""
        plan = MODULE.build_plan(
            changed_files=["tools/formal/RecursiveLegoRefinement.lean"]
        )
        cut = MODULE._git("rev-parse", "HEAD")
        root_task = MODULE_PATH.parents[2] / "mise.toml"
        exact = root_task.read_bytes()
        try:
            root_task.write_bytes(
                exact + b"\n# injected uncommitted task source drift\n"
            )
            with self.assertRaisesRegex(ValueError, "verification contract differs"):
                MODULE.explain_source_impacts(plan, source_cut=cut)
        finally:
            root_task.write_bytes(exact)

    def test_self_hosted_impact_refuses_stale_native_contract_and_old_cut(self) -> None:
        cut = MODULE._git("rev-parse", "HEAD")
        plan = MODULE.build_plan(changed_files=["tools/formal/verify.py"])
        with self.assertRaisesRegex(ValueError, "SourceCut mismatch"):
            MODULE.explain_source_impacts(
                plan, source_cut=MODULE._git("rev-parse", "HEAD^")
            )
        with tempfile.TemporaryDirectory() as folder:
            shadow = Path(folder) / "dependency_contracts.toml"
            shadow.write_text("schema_version = 1\n", encoding="utf-8")
            with mock.patch.object(MODULE, "DEPENDENCY_PATH", shadow):
                with self.assertRaisesRegex(ValueError, "outside active Git"):
                    MODULE.explain_source_impacts(plan, source_cut=cut)

    def test_directory_validation_preserves_selection_order_on_concurrent_failures(self):
        import threading
        from collections import Counter
        from unittest.mock import patch

        repo = MODULE.ROOT_TASKS_PATH.parent
        projects = [p for p in MODULE.affected_owners.verification_projects(repo)
                    if p.queue_task.startswith("//")][:2]
        self.assertEqual(len(projects), 2)
        first, second = [repo / p.root for p in projects]
        finished = threading.Event()
        seen = []

        def read(directory, command):
            self.assertEqual(command, "validate")
            seen.append(directory)
            if directory == repo:
                return {"issues": []}
            if directory == first:
                self.assertTrue(finished.wait(timeout=3))
                return {"issues": [{"task": "check", "category": "empty-script"}]}
            self.assertEqual(directory, second)
            finished.set()
            raise ValueError("later invalid project")

        with (patch.object(MODULE, "_validate_task_bindings", return_value=(None, [])),
              patch.object(MODULE, "_mise_tasks", read),
              self.assertRaises(ValueError) as failure):
            MODULE.validate_queue_task_selection(
                [p.name for p in projects], [p.queue_task for p in projects]
            )
        self.assertEqual(str(failure.exception), f"{first}: native mise empty-script warning")
        self.assertEqual(seen[0], repo)
        self.assertEqual(Counter(seen), Counter([repo, first, second]))

    def test_self_hosted_impact_cli_returns_same_bounded_contract(self) -> None:
        output = subprocess.check_output([
            sys.executable, str(MODULE_PATH),
            "--changed-file", "tools/repo/affected_owners.py",
            "--explain-impacts",
        ], cwd=MODULE_PATH.parents[2], text=True, timeout=30)
        payload = __import__("json").loads(output)
        self.assertEqual(
            payload["changedSourceInputs"][0]["path"], "tools/repo/affected_owners.py"
        )
        self.assertEqual(payload["sourceCut"], MODULE._git("rev-parse", "HEAD"))
        self.assertFalse(payload["impactClosureAdmissible"])
        self.assertGreaterEqual(payload["staticPythonCandidateCount"], 1)

    def test_self_hosted_impact_does_not_silently_claim_deleted_or_missing_source(self) -> None:
        plan = MODULE.build_plan(changed_files=["docs/architecture/definitely-absent.md"])
        result = MODULE.explain_source_impacts(
            plan, source_cut=MODULE._git("rev-parse", "HEAD")
        )
        self.assertEqual(
            result["unindexedChangedPaths"], ["docs/architecture/definitely-absent.md"]
        )
        self.assertEqual(result["changedSourceInputs"][0]["sourceStanding"],
                         "NOT_IN_SOURCE_CUT_OR_DELETED")
        self.assertFalse(result["impactClosureAdmissible"])

    def test_runtime_change_stays_in_isolated_owner_component(self) -> None:
        plan = MODULE.build_plan(
            changed_files=["services/runtime/crates/ordivon-runtime-core/src/lib.rs"]
        )
        self.assertEqual(plan["directOwners"], ["//services/runtime"])
        self.assertEqual(plan["verificationOwners"], ["//services/runtime"])
        self.assertEqual(plan["taskLocalTestConsumers"], [])
        self.assertEqual(plan["verifyTasks"], ["//services/runtime:verify"])
        self.assertEqual(plan["queueVerifyTasks"], ["//services/runtime:verify"])
        self.assertEqual(plan["scopeIds"], ["owner-component://services/runtime"])
        self.assertEqual(plan["queueClass"], "SCOPED")
        self.assertEqual(
            plan["independenceClaim"],
            "NOT_ESTABLISHED_BY_THIS_PROJECTION",
        )

    def test_composition_uses_exact_runtime_trace_and_readback_inputs(self) -> None:
        for path in (
            "services/runtime/formal/RuntimeDispatchR1.trace-r1.json",
            "services/runtime/scripts/pg_readback.py",
        ):
            with self.subTest(path=path):
                selected = MODULE.build_plan(changed_files=[path])
                self.assertEqual(selected["taskLocalTestConsumers"], ["//packages/composition"])
                self.assertEqual(selected["queueVerifyTasks"], [
                    "//packages/composition:verify", "//services/runtime:verify",
                ])
                neighbor = MODULE.build_plan(changed_files=[path + ".bak"])
                self.assertEqual(neighbor["queueVerifyTasks"], ["//services/runtime:verify"])

    def test_original_harness_pg_issuer_test_seams_do_not_merge_product_components(self) -> None:
        """Original Run test fixture is a path-scoped consumer, not runtime authority."""
        ordinary = MODULE.build_plan(
            changed_files=["services/runtime/crates/ordivon-runtime-core/src/lib.rs"]
        )
        self.assertEqual(ordinary["verificationOwners"], ["//services/runtime"])
        fixture = MODULE.build_plan(
            changed_files=["services/harness/tests/original_pg_issuer_native_fixture.py"]
        )
        self.assertIn("//services/runtime", fixture["verificationOwners"])
        self.assertNotIn("//packages/composition", fixture["verificationOwners"])

    def test_original_harness_pg_issuer_test_seam_cannot_be_widened(self) -> None:
        """An arbitrary Runtime file cannot opt out of real dependency closure."""
        with tempfile.TemporaryDirectory() as directory:
            policy = Path(directory) / "dependency_contracts.toml"
            original = MODULE.DEPENDENCY_PATH.read_text(encoding="utf-8")
            exact = 'source_glob = "services/runtime/crates/ordivon-runtime-core/src/pg_admission/"'
            self.assertIn(exact, original)
            policy.write_text(
                original.replace(
                    exact,
                    'source_glob = "services/runtime/crates/ordivon-runtime-core/src/*.rs"',
                    1,
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "unapproved original Harness test-only"):
                MODULE.load_dependency_graph(path=policy)

    def test_original_harness_pg_issuer_follows_actual_business_test_not_its_filename(self) -> None:
        """A Rust test module may move; fake consumers cannot claim its edge."""
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            root = repo / MODULE._RUNTIME_PG_CORE_ROOT
            nested = root / "new_domain" / "further_split.rs"
            nested.parent.mkdir(parents=True)
            body = chr(10).join((
                '#[test]',
                '#[ignore = "requires explicit PG18 fixture"]',
                'fn pg18_original_harness_store_real_issuer_same_job_late_revoke() {',
                'let x = root.join("services/harness/tests/original_pg_issuer_native_fixture.py");',
                'let y = root.join("services/harness/src");',
                'let z = root.join("services/harness");',
                '}',
            )) + chr(10)
            nested.write_text(body, encoding="utf-8")
            self.assertEqual(
                MODULE._original_harness_issuer_behavior_source(repo),
                nested.relative_to(repo).as_posix(),
            )
            # Consumer disappears: no static file path may falsely establish it.
            nested.write_text(body.replace("fn pg18_original_harness_store_real_issuer", "fn retired_issuer"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unapproved original Harness"):
                MODULE._original_harness_issuer_behavior_source(repo)
            nested.write_text(body, encoding="utf-8")
            # A second source pretending to be the same test is ambiguous.
            impostor = root / "rogue.rs"
            impostor.write_text(body, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unapproved original Harness"):
                MODULE._original_harness_issuer_behavior_source(repo)
            impostor.unlink()
            # The test must actually consume the original Harness issuer.
            nested.write_text(body.replace('root.join("services/harness/src")', '"unrelated"'), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unapproved original Harness"):
                MODULE._original_harness_issuer_behavior_source(repo)
            nested.write_text(body, encoding="utf-8")
            # A refactor may share the exact same-file fixture helper with
            # another annotated receiver case. An unrelated later test or
            # disconnected helper must never supply the original references.
            delegated = body[:body.index("let x")] + (
                "original_harness_store_issuer_revoke(false);\n}\n"
                '#[test]\n#[ignore = "requires PG18"]\n'
                "fn another_test() { original_harness_store_issuer_revoke(true); }\n"
                "fn original_harness_store_issuer_revoke(receiver: bool) {\n"
                + body[body.index("let x"):]
            )
            nested.write_text(delegated, encoding="utf-8")
            self.assertEqual(
                MODULE._original_harness_issuer_behavior_source(repo),
                nested.relative_to(repo).as_posix(),
            )
            for invalid in (
                delegated.replace("original_harness_store_issuer_revoke(false);", "other();"),
                delegated.replace("original_harness_store_issuer_revoke(false);", "original_harness_store_issuer_revoke(true);"),
                delegated + delegated[delegated.index("fn original_harness_store_issuer_revoke(receiver: bool)"):],
                delegated.replace('root.join("services/harness/src")', '"unrelated"'),
            ):
                nested.write_text(invalid, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "unapproved original Harness"):
                    MODULE._original_harness_issuer_behavior_source(repo)
            nested.write_text(body, encoding="utf-8")
            # A symlink to a foreign source is not an approved native consumer.
            nested.unlink()
            nested.symlink_to(Path(directory) / "other.rs")
            with self.assertRaisesRegex(ValueError, "unapproved original Harness"):
                MODULE._original_harness_issuer_behavior_source(repo)

    def test_authority_catalog_queue_projection_uses_native_verification(self) -> None:
        plan = MODULE.build_plan(changed_files=["catalogs/authorities/README.md"])
        self.assertIn("//catalogs/authorities:verify", plan["verifyTasks"])
        self.assertIn("//catalogs/authorities:verify", plan["queueVerifyTasks"])

    def test_authority_verifier_reads_the_package_without_a_product_edge(self):
        project = "//catalogs/authorities"
        for path in (
            "packages/composition/pyproject.toml",
            "packages/composition/src/ordivon_composition/standard_native_enterprise_r2.py",
            "packages/composition/src/ordivon_composition/schemas/standard-native-profile-projection-v1.schema.json",
        ):
            plan = MODULE.build_plan(changed_files=[path])
            self.assertIn(project, plan["taskLocalTestConsumers"])
            self.assertEqual(plan["queueVerifyTasks"].count(project + ":verify"), 1)
        for other in ("catalogs/knowledge/README.md", "tools/repo/source_history_legos.py"):
            self.assertNotIn(project, MODULE.build_plan(changed_files=[other])["verificationOwners"])
        self.assertNotIn("//packages/composition", MODULE.build_plan(
            changed_files=["catalogs/authorities/README.md"]
        )["verificationOwners"])

    def test_root_verifier_inputs_add_only_the_executing_consumers(self) -> None:
        plugin = "tools/repo/agent_plugin/source.py"
        manifest = "packages/composition/pyproject.toml"
        lock = "packages/composition/uv.lock"
        selected = MODULE.build_plan(changed_files=[plugin])
        self.assertEqual(selected["verificationOwners"], ["//extensions/ordivon-control-plane"])
        self.assertEqual(selected["queueVerifyTasks"], ["control-plugin:verify"])
        adjacent = MODULE.build_plan(changed_files=["packages/composition/tests/test_reasoning.py"])
        self.assertNotIn("//catalogs/capabilities", adjacent["verificationOwners"])
        for path in (manifest, lock):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertCountEqual(plan["queueVerifyTasks"],
                                      [*adjacent["queueVerifyTasks"], "capability-catalog:verify"])
                self.assertEqual(plan["taskLocalTestConsumers"], adjacent["taskLocalTestConsumers"])
        paths = [plugin, "./" + lock, manifest, "tools/repo/agent_plugin/test_materialize.py"]
        plan = MODULE.build_plan(changed_files=paths)
        self.assertCountEqual(plan["queueVerifyTasks"], [
            *adjacent["queueVerifyTasks"], "capability-catalog:verify", "control-plugin:verify",
        ])
        with self.assertRaisesRegex(ValueError, "queue source impact"):
            MODULE.validate_queue_task_selection(
                adjacent["verificationOwners"], adjacent["queueVerifyTasks"], paths
            )

    def test_authority_checker_uses_declared_package_in_the_native_verify_task(self):
        import ast

        root = MODULE_PATH.parents[2] / "catalogs/authorities"
        task = tomllib.loads((root / "mise.toml").read_text(encoding="utf-8"))["tasks"]["verify"]
        self.assertIn("python scripts/check_authority_catalog_r1.py", task["run"])
        tree = ast.parse((root / "scripts/check_authority_catalog_r1.py").read_text(encoding="utf-8"))
        self.assertTrue(any(
            isinstance(node, ast.ImportFrom) and node.level == 0
            and node.module == "ordivon_composition.standard_native_enterprise_r2"
            and any(item.name == "authority_decision_ids" for item in node.names)
            for node in tree.body
        ))

    def test_authority_package_requires_the_declared_uv_source_and_real_verifier(self):
        manifest = MODULE_PATH.parents[2] / "catalogs/authorities/pyproject.toml"
        read = Path.read_text
        for file, actual, other in (
            (manifest, 'dependencies = ["ordivon-composition"]', 'dependencies = []'),
            (manifest, "package = false", "package = true"),
            (manifest, "../../packages/composition", "../../packages/composition-other"),
            (manifest, 'path = "../../packages/composition"', 'path = "../../packages/composition", editable = true'),
            (MODULE.DEPENDENCY_PATH, 'contract_ref = "catalogs/authorities/scripts/check_authority_catalog_r1.py"',
             'contract_ref = "catalogs/authorities/scripts/authority_catalog.py"'),
            (MODULE.DEPENDENCY_PATH, 'allowed_fragment = "packages/composition"',
             'allowed_fragment = "packages/composition/"'),
            (MODULE.DEPENDENCY_PATH, 'selection_scope = "PATH"\ncontract_ref = "catalogs/authorities/',
             'selection_scope = "OWNER"\ncontract_ref = "catalogs/authorities/'),
        ):
            with self.subTest(file=file, mutation=other):
                self.assertIn(actual, read(file))
                def mutated(path, *args, **kwargs):
                    text = read(path, *args, **kwargs)
                    return text.replace(actual, other) if path == file else text

                with mock.patch.object(Path, "read_text", mutated):
                    with self.assertRaisesRegex(ValueError, "unapproved test-only source contract"):
                        MODULE.load_dependency_graph()

    def test_ele_source_research_projection_is_not_execution_coupling(self) -> None:
        plan = MODULE.build_plan(
            changed_files=["catalogs/capabilities/ele/studies.py"]
        )
        self.assertEqual(plan["directOwners"], ["//catalogs/capabilities"])
        self.assertEqual(plan["verificationOwners"], ["//catalogs/capabilities"])
        self.assertEqual(plan["queueVerifyTasks"], ["capability-catalog:verify"])

    def test_unapproved_source_only_kind_cannot_suppress_live_owner_edge(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            shadow = Path(directory) / "dependency_contracts.toml"
            source = MODULE.DEPENDENCY_PATH.read_text(encoding="utf-8")
            assert 'source_glob = "catalogs/capabilities/ele/studies.py"' in source
            shadow.write_text(
                source.replace(
                    'source_glob = "catalogs/capabilities/ele/studies.py"',
                    'source_glob = "services/harness/scripts/rogue.py"',
                    1,
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "unapproved source-only"):
                MODULE.load_dependency_graph(path=shadow)

    def test_media_change_expands_only_to_real_product_and_test_consumers(self) -> None:
        plan = MODULE.build_plan(
            changed_files=["capabilities/media/src/ordivon_studio/agent_surface.py"]
        )
        self.assertEqual(plan["directOwners"], ["//capabilities/media"])
        self.assertEqual(
            plan["verificationOwners"],
            ["//capabilities/artifact", "//capabilities/media"],
        )
        self.assertEqual(plan["taskLocalTestConsumers"], [])
        self.assertEqual(plan["scopeIds"], ["owner-component://capabilities/artifact+//capabilities/media"])
        self.assertEqual(plan["verifyTasks"], [
            "//capabilities/artifact:verify", "//capabilities/media:verify",
            "formal:verify",
        ])
        self.assertEqual(plan["queueVerifyTasks"], [
            "//capabilities/artifact:queue", "//capabilities/media:verify",
            "formal:verify",
        ])

    def test_workstation_reads_only_the_project_package_manager_inputs(self):
        task = "//platform/workstation:ci"
        for root in ("domains/game/", "capabilities/media/"):
            for name in ("package.json", "mise.toml", ".mise.toml"):
                with self.subTest(path=root + name):
                    for suffix, count in (("", 1), (".bak", 0)):
                        plan = MODULE.build_plan(changed_files=[root + name + suffix])
                        self.assertEqual(plan["queueVerifyTasks"].count(task), count)
            for name in ("sub/package.json", "docs/notes.md", "new.py"):
                self.assertNotIn(task, MODULE.build_plan(changed_files=[root + name])["queueVerifyTasks"])

    def test_no_implicit_project_wide_test_consumer_scope(self):
        policy = MODULE.DEPENDENCY_PATH.read_text()
        target = 'selection_scope = "PATH"\ncontract_ref = "platform/workstation/README.md"'
        self.assertIn(target, policy)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "dependencies.toml"
            for replacement in ('selection_scope = "OWNER"\n', ''):
                updated = policy.replace(target, replacement + 'contract_ref = "platform/workstation/README.md"', 1)
                path.write_text(updated)
                with self.assertRaisesRegex(ValueError, "selection scope"):
                    MODULE.load_dependency_graph(path=path)

    def test_native_migration_impact_is_exact_and_bidirectional(self) -> None:
        migration = (
            "services/runtime/crates/ordivon-runtime-core/sql/"
            "pg_workspace_activity_generation_r1.sql"
        )
        playbook = "platform/workstation/ansible/postgresql-backup.yml"
        graph = MODULE.load_dependency_graph()
        self.assertNotIn("//services/runtime", graph["//platform/workstation"])
        self.assertNotIn("//platform/workstation", graph["//services/runtime"])
        for path in (migration, playbook):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertTrue({"//services/runtime", "//platform/workstation"} <= set(plan["verificationOwners"]))
                self.assertIn("//services/runtime:verify", plan["queueVerifyTasks"])
                self.assertIn("//platform/workstation:ci", plan["queueVerifyTasks"])
                self.assertNotIn("//platform/workstation", plan["taskLocalTestConsumers"])
                MODULE.validate_queue_task_selection(
                    plan["verificationOwners"], plan["queueVerifyTasks"], [path],
                )
        for path, absent in (
            ("services/runtime/crates/ordivon-runtime-core/src/lib.rs", "//platform/workstation"),
            ("platform/workstation/tests/test_workstation_consequences.py", "//services/runtime"),
        ):
            with self.subTest(unrelated=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertNotIn(absent, plan["verificationOwners"])

    def test_workstation_environment_fixtures_are_directed_test_consumers(self) -> None:
        """Test-only Game/Media path readings do not create product SCCs."""
        graph = MODULE.load_dependency_graph()
        self.assertIn("//domains/game", graph)
        self.assertNotIn("//domains/game", graph["//platform/workstation"])
        self.assertIn("//capabilities/media", graph)
        self.assertNotIn("//capabilities/media", graph["//platform/workstation"])
        game = MODULE.build_plan(changed_files=["domains/game/package.json"])
        self.assertEqual(game["verificationOwners"], ["//domains/game", "//platform/workstation"])
        self.assertEqual(game["queueVerifyTasks"], ["//domains/game:verify", "//platform/workstation:ci"])
        self.assertEqual(game["taskLocalTestConsumers"], ["//platform/workstation"])
        rows = MODULE._mise_tasks(MODULE_PATH.parents[2], "ls", "--all", "--hidden")
        alias, = (row for row in rows if row["name"] == "//:game:verify")
        self.assertEqual(alias["depends"], ["//domains/game:verify"])
        with self.assertRaisesRegex(ValueError, "queue source impact"):
            MODULE.validate_queue_task_selection(
                game["verificationOwners"], ["game:verify", "//platform/workstation:ci"], game["changedPaths"],
            )
        workstation = MODULE.build_plan(
            changed_files=["platform/workstation/tests/test_workstation_consequences.py"]
        )
        self.assertEqual(workstation["verificationOwners"], ["//capabilities/distribution", "//platform/workstation"])
        self.assertEqual(workstation["queueVerifyTasks"], ["//capabilities/distribution:verify", "//platform/workstation:ci"])
        self.assertEqual(workstation["taskLocalTestConsumers"], [])

    def test_gateway_test_only_consumers_are_directed_not_product_dependencies(self) -> None:
        """Provider changes invoke real tests; unrelated consumer edits do not."""
        gateway = MODULE.build_plan(changed_files=[
            "services/gateway/src/ordivon_gateway/mcp_server.py"
        ])
        self.assertEqual(gateway["verificationOwners"], ["//services/gateway"])
        self.assertEqual(gateway["taskLocalTestConsumers"], [])

        # This exact Gateway surface is read by a Security-owned test.
        surface = MODULE.build_plan(changed_files=[
            "services/gateway/enforcement-surface.json"
        ])
        self.assertEqual(surface["directOwners"], ["//services/gateway"])
        self.assertEqual(surface["verificationOwners"], ["//platform/security", "//services/gateway"])
        self.assertEqual(surface["taskLocalTestConsumers"], ["//platform/security"])
        self.assertEqual(surface["queueVerifyTasks"], ["//platform/security:verify", "gateway:verify"])

        # Harness is a genuine Gateway TEST consumer; its changed source
        # must still select Gateway and Runtime original test dependents.
        harness = MODULE.build_plan(changed_files=[
            "services/harness/src/ordivon_harness/agent_run.py"
        ])
        self.assertEqual(harness["directOwners"], ["//services/harness"])
        self.assertEqual(
            harness["verificationOwners"],
            ["//services/gateway", "//services/harness", "//services/runtime"],
        )
        self.assertEqual(harness["taskLocalTestConsumers"], ["//services/gateway", "//services/runtime"])
        self.assertEqual(harness["queueVerifyTasks"], [
            "gateway:verify",
            "//services/harness:queue", "//services/runtime:verify",
        ])

        security = MODULE.build_plan(changed_files=[
            "platform/security/services/gateway-authzen/README.md"
        ])
        self.assertEqual(security["directOwners"], ["//platform/security"])
        self.assertEqual(
            security["verificationOwners"],
            ["//apps/web", "//platform/security", "//services/gateway", "//services/harness"],
        )
        self.assertEqual(security["taskLocalTestConsumers"], ["//services/gateway"])

    def test_gateway_selects_native_python_and_disposable_postgres_inputs(self) -> None:
        for provider in ("services/host/", "services/harness/"):
            for item in ("README.md", ".python-version", "mise.toml", "pyproject.toml", "uv.lock", "src/new.py"):
                with self.subTest(path=provider + item):
                    plan = MODULE.build_plan(changed_files=[provider + item])
                    self.assertEqual(plan["queueVerifyTasks"].count("gateway:verify"), 1)
            for item in ("docs/notes.md", "planning/lego-plan-r1.json", "uv.lock.bak", "src-other/x.py"):
                with self.subTest(path=provider + item):
                    plan = MODULE.build_plan(changed_files=[provider + item])
                    self.assertNotIn("gateway:verify", plan["queueVerifyTasks"])
                    self.assertIn("//" + provider.rstrip("/"), plan["directOwners"])
        for path in (
            "services/host/tests/wake_host.py",
            "services/host/alembic.ini",
            "services/host/migrations/versions/new.py",
            "services/harness/rust-migration/consumer-acceptance/real_pg_fenced_gateway_source.py",
            "services/harness/rust-migration/consumer-acceptance/real_pg_fenced_gateway_receipt.py",
            "services/harness/rust-migration/consumer-acceptance/real_pg_fenced_gateway_supersede.py",
            "tools/repo/check_host_gateway_mcp_consumer_surface.py",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertEqual(plan["queueVerifyTasks"].count("gateway:verify"), 1)
        for path in (
            "services/host/tests/wake_host.py.bak",
            "services/harness/research/experiment.json",
            "services/harness/evidence/receipt.json",
            "tools/repo/check_host_gateway_mcp_consumer_surface.py.bak",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertNotIn("gateway:verify", plan["queueVerifyTasks"])

    def test_gateway_build_only_host_projection_is_directed(self) -> None:
        """The standalone Gateway verifies Host native schemas, not Host product state."""
        for path in (
            "services/gateway/packaging/project_host_reads.py",
            "services/gateway/formal/GatewayRoutingR1.tla",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertEqual(plan["queueVerifyTasks"], ["gateway:verify"])
                self.assertEqual(plan["taskLocalTestConsumers"], [])

        for path in (
            "services/host/src/ordivon_host_v2/social_contracts.py",
            "services/host/src/ordivon_host_v2/work_contracts.py",
            "services/host/src/ordivon_host_v2/mcp_work_tools.py",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertEqual(plan["queueVerifyTasks"], ["gateway:verify", "//services/host:queue"])
                self.assertEqual(plan["taskLocalTestConsumers"], ["//services/gateway"])

    def test_gateway_build_only_projection_cannot_hide_unrelated_import(self) -> None:
        policy = MODULE.DEPENDENCY_PATH.read_text(encoding="utf-8")
        needle = 'allowed_fragment = "ordivon_host_v2.social_contracts"'
        self.assertEqual(policy.count(needle), 1)
        with tempfile.TemporaryDirectory() as folder:
            candidate = Path(folder) / "dependency_contracts.toml"
            candidate.write_text(
                policy.replace(needle, 'allowed_fragment = "ordivon_host_v2.work_store"', 1),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "unapproved build-only typed contract projection"):
                MODULE.load_dependency_graph(path=candidate)

    def test_gateway_harness_test_import_exception_cannot_hide_foreign_import(self) -> None:
        policy = MODULE.DEPENDENCY_PATH.read_text(encoding="utf-8")
        needle = 'allowed_fragment = "ordivon_harness.runtime_port"'
        self.assertEqual(policy.count(needle), 1)
        with tempfile.TemporaryDirectory() as folder:
            candidate = Path(folder) / "dependency_contracts.toml"
            for forbidden in (
                "ordivon_harness.unverified_runtime_port",
                "ordivon_host_v2.work_store",
            ):
                candidate.write_text(
                    policy.replace(needle, f'allowed_fragment = "{forbidden}"', 1),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, "unapproved Gateway Harness test-only import"):
                    MODULE.load_dependency_graph(path=candidate)

    def test_security_change_expands_to_actual_gateway_harness_web_consumers(self) -> None:
        for adjacent in ("README.md", "services/gateway-authzen.old/policy.rego", "mise.toml.bak"):
            plan = MODULE.build_plan(changed_files=["platform/security/" + adjacent])
            self.assertNotIn("gateway:verify", plan["queueVerifyTasks"])
            self.assertIn("//platform/security:verify", plan["queueVerifyTasks"])
        for name in ("mise.toml", "services/gateway-authzen/new.rego"):
            plan = MODULE.build_plan(changed_files=["platform/security/" + name])
            self.assertEqual(plan["queueVerifyTasks"].count("gateway:verify"), 1)
        plan = MODULE.build_plan(changed_files=["platform/security/services/gateway-authzen/README.md"])
        self.assertEqual(plan["directOwners"], ["//platform/security"])
        self.assertEqual(
            plan["verificationOwners"],
            ["//apps/web", "//platform/security", "//services/gateway", "//services/harness"],
        )
        self.assertEqual(plan["taskLocalTestConsumers"], ["//services/gateway"])
        self.assertEqual(plan["verifyTasks"], [
            "//apps/web:verify", "//platform/security:verify", "gateway:verify", "//services/harness:verify",
        ])
        self.assertEqual(plan["queueVerifyTasks"], [
            "//apps/web:verify", "//platform/security:verify", "gateway:verify", "//services/harness:queue",
        ])

    def test_consumer_changes_do_not_select_providers_or_siblings(self):
        for path, project in (
            ("apps/web/src/security-agent-verifier.ts", "//apps/web"),
            ("studies/experimental-episodes/episode-store/src/ordivon_experimental_episode_store/ingest.py",
             "//studies/experimental-episodes/episode-store"),
            ("catalogs/authorities/README.md", "//catalogs/authorities"),
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertEqual(plan["verificationOwners"], [project])
                self.assertEqual(plan["queueVerifyTasks"], [project + ":verify"])
                self.assertEqual(plan["taskLocalTestConsumers"], [])

    def test_venue_profile_selects_its_actual_reader_only(self):
        profile = "catalogs/authorities/venues/fse-2027-research-r1.json"
        for path, expected in ((profile, ["//capabilities/artifact"]), (profile + ".old", [])):
            plan = MODULE.build_plan(changed_files=[path])
            self.assertEqual(plan["verificationOwners"], [*expected, "//catalogs/authorities"])
            self.assertEqual(plan["taskLocalTestConsumers"], expected)
            self.assertEqual("//capabilities/artifact:queue" in plan["queueVerifyTasks"], bool(expected))

    def test_package_selects_study_even_when_study_does_not_select_package(self):
        plan = MODULE.build_plan(changed_files=["packages/composition/README.md"])
        self.assertEqual(plan["verificationOwners"], [
            "//catalogs/authorities", "//packages/composition", "//studies/experimental-episodes/episode-store",
        ])

    def test_agent_projection_describes_selection_without_granting_execution(self):
        paths = ["platform/security/README.md", "packages/composition/README.md"]
        plan = MODULE.build_plan(changed_files=paths)
        self.assertEqual(plan["selectionEffect"], "VERIFICATION_ONLY")
        selections = plan["verificationProjects"]
        self.assertEqual([p["project"] for p in selections], plan["verificationOwners"])
        self.assertEqual([p["queueTask"] for p in selections], plan["queueVerifyTasks"])
        rows = {p["project"]: (p["scope"], p["reason"]) for p in selections}
        self.assertEqual(rows["//services/harness"], ("core_service", "dependency"))
        self.assertEqual(rows["//apps/web"], ("pilot", "dependency"))
        self.assertEqual(rows["//catalogs/authorities"], ("reference_catalog", "test"))
        self.assertEqual(rows["//studies/experimental-episodes/episode-store"], ("study", "dependency"))
        self.assertEqual(rows["//platform/security"], ("platform", "direct"))
        self.assertIn(["//platform/security", "//apps/web"], plan["directedVerificationEdges"])
        with mock.patch.object(MODULE, "_project_scope", return_value="pilot"):
            changed = MODULE.build_plan(changed_files=paths)
        self.assertEqual({**plan, "verificationProjects": changed["verificationProjects"]}, changed)

    def test_cross_cutting_change_requires_all_owner_verification(self) -> None:
        plan = MODULE.build_plan(
            changed_files=["tools/repo/dependency_contracts.toml"]
        )
        self.assertTrue(plan["crossCutting"])
        self.assertEqual(plan["queueClass"], "CROSS_CUTTING")
        self.assertEqual(
            plan["verificationOwners"],
            sorted(owner.name for owner in MODULE.affected_owners.verification_projects()),
        )
        self.assertEqual(plan["scopeIds"], ["owner-component:ALL"])

    def test_unregistered_executable_path_refuses_to_skip_consumer_verification(self) -> None:
        with self.assertRaisesRegex(ValueError, "unregistered owner path"):
            MODULE.build_plan(changed_files=["services/new-owner/src/main.py"])

    def test_repository_only_change_does_not_invent_domain_impact(self) -> None:
        plan = MODULE.build_plan(changed_files=["docs/architecture/EXAMPLE.md"])
        self.assertEqual(plan["queueClass"], "REPOSITORY_ONLY")
        self.assertEqual(plan["directOwners"], [])
        self.assertEqual(plan["verificationOwners"], [])
        self.assertEqual(plan["scopeIds"], [])

    def test_formal_task_definition_change_rechecks_native_verifier(self) -> None:
        plan = MODULE.build_plan(changed_files=["mise.toml"])
        self.assertIn("formal:verify", plan["verifyTasks"])
        self.assertEqual(plan["queueVerifyTasks"][-1], "formal:verify")
        MODULE.validate_queue_task_selection(
            list(plan["verificationOwners"]),
            list(plan["queueVerifyTasks"]),
            list(plan["changedPaths"]),
        )
        # This is the real command-line queue contract, not a invented
        # substitute for the native formal toolchain.
        result = subprocess.check_output([
            sys.executable, str(MODULE_PATH), "--changed-file", "mise.toml",
            "--format", "queue-tasks",
        ], text=True)
        self.assertEqual(result.splitlines()[-1], "formal:verify")

    def test_exact_impact_ignores_unrelated_git_cwd(self):
        from contextlib import chdir

        repo = MODULE_PATH.parents[2]
        cut = MODULE._git("-C", str(repo), "rev-parse", "HEAD")
        plan = MODULE.build_plan(base=cut, head=cut)
        with tempfile.TemporaryDirectory() as temp, chdir(temp):
            subprocess.run(["git", "init", "-q"], check=True)
            result = MODULE.explain_source_impacts(plan, source_cut=cut, repo=repo)
            self.assertEqual(result["sourceCut"], cut)
            self.assertEqual(result["queueVerifyTasks"], [])

    def test_formal_z3_pin_projects_only_its_finance_consumer(self) -> None:
        from contextlib import chdir
        from ci_owner_shards import shard_queue

        source = "tools/formal/mise.toml"
        pin = '"pypi:z3-solver" = "5.5.0.0"\n'
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            def git(*args):
                return subprocess.check_output(["git", *args], text=True).strip()

            git("init", "--quiet")
            git("config", "user.name", "Formal selection fixture")
            git("config", "user.email", "fixture@example.invalid")
            _seed_subject_projects(Path(tmp))
            git("add", ".")
            Path(source).parent.mkdir(parents=True, exist_ok=True)

            def revision(tools):
                Path(source).write_text("[tools]\n" + tools)
                git("add", "--", source)
                git("commit", "--quiet", "-m", "formal tool configuration")
                return git("rev-parse", "HEAD")

            base = revision(pin)
            for tools, required in (
                (pin.replace("5.5.0.0", "5.4.1.0"), True),
                ("", True),
                ('"github:Z3Prover/z3" = "5.3.2"\n', True),
                (pin + "# comment\n", False),
                (pin + '"github:informalsystems/quint" = "0.35.0"\n', False),
            ):
                with self.subTest(tools=tools):
                    head = revision(tools)
                    # Selection reads the two Git objects, not the checkout.
                    Path(source).write_text("[tools]\n" + pin)
                    with tempfile.TemporaryDirectory() as other, chdir(other):
                        plan = MODULE.build_plan(base=base, head=head, source=(Path(tmp), head))
                    consumers = ["//domains/finance:verify"] if required else []
                    tasks = [*consumers, "formal:verify"]
                    self.assertEqual(plan["queueVerifyTasks"], tasks)
                    self.assertEqual(plan["directOwners"], [])
                    self.assertEqual(
                        [task for lane in shard_queue(tasks)["include"] for task in lane["tasks"]],
                        consumers,
                    )
                    MODULE.validate_queue_task_selection(
                        plan["verificationOwners"], tasks, [source], base=base, head=head
                    )
                    if required:
                        with self.assertRaisesRegex(ValueError, "queue source impact"):
                            MODULE.validate_queue_task_selection(
                                [], ["formal:verify"], [source], base=base, head=head
                            )
            self.assertEqual(MODULE.build_plan(changed_files=[source])["queueVerifyTasks"],
                             ["//domains/finance:verify", "formal:verify"])

            # CI must not mistake a scoped projection for an entire Git delta.
            other = "tools/formal/Proof.qnt"
            Path(other).write_text("// also changed\n")
            git("add", "--", other)
            mixed = revision(pin.replace("5.5.0.0", "5.4.1.0"))
            for changed, tasks in (([other], ["formal:verify"]), ([], [])):
                with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "Git changes"):
                    MODULE.validate_queue_task_selection([], tasks, changed, base=base, head=mixed)

            for removal in ("delete", "rename"):
                with self.subTest(removal=removal):
                    git("switch", "--quiet", "--detach", base)
                    if removal == "rename":
                        git("mv", source, "tools/formal/moved.toml")
                    else:
                        git("rm", "-q", source)
                    git("commit", "-qm", removal)
                    deleted = MODULE.build_plan(base=base, head=git("rev-parse", "HEAD"))
                    self.assertIn(source, deleted["changedPaths"])
                    self.assertEqual(deleted["queueVerifyTasks"], ["//domains/finance:verify", "formal:verify"])

    def test_formal_source_change_queues_existing_formal_verifier_without_owner(self) -> None:
        """Mathematical source changes need the real formal task, not just REPOSITORY_ONLY."""
        for path in (
            "tools/formal/RecursiveLegoRefinement.lean",
            "tools/formal/Proof.qnt",
            "tools/formal/verify.py",
        ):
            plan = MODULE.build_plan(changed_files=[path])
            self.assertEqual(plan["queueClass"], "REPOSITORY_ONLY")
            self.assertEqual(plan["directOwners"], [])
            self.assertEqual(plan["verificationOwners"], [])
            self.assertEqual(plan["verifyTasks"], ["formal:verify"])
            self.assertEqual(plan["queueVerifyTasks"], ["formal:verify"])

        output = subprocess.check_output([
            sys.executable, str(MODULE_PATH),
            "--changed-file", "tools/formal/RecursiveLegoRefinement.lean",
            "--format", "queue-tasks",
        ], text=True)
        self.assertEqual(output.strip(), "formal:verify")

    def test_formal_source_change_composes_with_real_owner_verification(self) -> None:
        plan = MODULE.build_plan(changed_files=[
            "tools/formal/RecursiveLegoRefinement.lean",
            "services/runtime/formal/RuntimeDispatchR1.trace-r1.json",
        ])
        self.assertEqual(plan["queueClass"], "SCOPED")
        self.assertEqual(plan["verificationOwners"], ["//packages/composition", "//services/runtime"])
        self.assertEqual(
            plan["queueVerifyTasks"],
            ["//packages/composition:verify", "//services/runtime:verify", "formal:verify"],
        )
        self.assertEqual(plan["scopeIds"], ["owner-component://services/runtime"])

    def test_repository_docs_do_not_enqueue_formal_tools(self) -> None:
        plan = MODULE.build_plan(changed_files=["docs/architecture/EXAMPLE.md"])
        self.assertEqual(plan["queueVerifyTasks"], [])
        self.assertEqual(plan["verifyTasks"], [])

    def test_formal_source_extra_task_is_admitted_by_real_queue_contract(self) -> None:
        MODULE.validate_queue_task_selection(
            [], ["formal:verify"],
            ["tools/formal/RecursiveLegoRefinement.lean"],
        )
        MODULE.validate_queue_task_selection(
            ["//packages/composition", "//services/runtime"],
            ["//packages/composition:verify", "//services/runtime:verify", "formal:verify"],
            ["services/runtime/formal/RuntimeDispatchR1.trace-r1.json",
             "tools/formal/Proof.qnt"],
        )

    def test_queue_consumer_rejects_omitted_actual_change_impact(self) -> None:
        """Real queue validator must enforce changed-source impact, not just list consistency."""
        runtime = "services/runtime/formal/RuntimeDispatchR1.trace-r1.json"
        changes = (
            ([runtime], [], []),
            ([runtime], ["//services/runtime"], ["//services/runtime:verify"]),
            (["tools/repo/owners.toml"], [], []),
            (["tools/repo/owners.toml"], ["//services/runtime"], ["//services/runtime:verify"]),
        )
        for paths, selected, tasks in changes:
            with self.subTest(paths=paths, selected=selected):
                with self.assertRaisesRegex(ValueError, "source impact"):
                    MODULE.validate_queue_task_selection(selected, tasks, paths)

        for paths in (
            [runtime],
            ["tools/repo/owners.toml"],
            ["tools/formal/Proof.qnt"],
            ["tools/formal/Proof.qnt", runtime],
            ["docs/architecture/EXAMPLE.md"],
        ):
            with self.subTest(accepted=paths):
                plan = MODULE.build_plan(changed_files=paths)
                MODULE.validate_queue_task_selection(
                    plan["verificationOwners"], plan["queueVerifyTasks"], paths
                )
        # Manual/schedule with no planned change remain governed by complete
        # canonical Owner->task consistency, not an invented empty source delta.
        projects = MODULE.affected_owners.verification_projects()
        all_owners = [item.name for item in projects]
        all_tasks = [item.queue_task for item in projects]
        MODULE.validate_queue_task_selection(all_owners, all_tasks)

    @_reuse_fixed_native_mise_validation
    def test_every_real_single_and_pair_owner_source_change_rejects_queue_omissions(self) -> None:
        """R2.1 finite source-consumer closure: all registered owner roots, every pair.

        This is a test of the actual native policy and tracked Git inputs,
        not a proof that unknown dynamic/installed consumers are complete.
        Extending the Owner universe deliberately requires requalifying this
        explicitly bounded one-/two-owner consumer closure.
        """
        root = MODULE_PATH.parents[2]
        tracked = subprocess.check_output(
            ["git", "--no-replace-objects", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=root, text=True,
        ).splitlines()
        samples = {}
        projects = MODULE.affected_owners.verification_projects()
        for owner in projects:
            real_paths = [path for path in tracked if path.startswith(owner.root)]
            self.assertTrue(real_paths, f"unmaterialized owner source: {owner.name}")
            code_paths = [
                path for path in real_paths
                if path.endswith((".rs", ".py", ".ts", ".go", ".json"))
                and "/test" not in path
            ]
            samples[owner.name] = (code_paths or real_paths)[0]
        owner_count = len(projects)
        self.assertEqual(len(samples), owner_count)
        self.assertEqual(len(samples), len(set(samples.values())))
        groups = [(name,) for name in samples] + list(combinations(samples, 2))
        self.assertEqual(len(groups), owner_count + owner_count * (owner_count - 1) // 2)
        checks = 0
        multi_task_groups = 0
        for group in groups:
            changed = [samples[name] for name in group]
            plan = MODULE.build_plan(changed_files=changed)
            owners = plan["verificationOwners"]
            tasks = plan["queueVerifyTasks"]
            self.assertTrue(tasks, f"no native task selected for real consumer {group}")
            with self.subTest(owner_group=group, case="exact-required"):
                MODULE.validate_queue_task_selection(owners, tasks, changed)
            checks += 1
            invalid = {
                "omit-first-task": (owners, tasks[1:]),
                "omit-all-consumers": ([], []),
                "add-unknown-task": (owners, tasks + ["forged:verify"]),
                "duplicate-task": (owners, tasks + [tasks[0]]),
                "omit-first-owner": (owners[1:], tasks),
            }
            if len(tasks) > 1:
                multi_task_groups += 1
                invalid["reorder"] = (owners, list(reversed(tasks)))
            for case, (selected, requested) in invalid.items():
                with self.subTest(owner_group=group, case=case):
                    with self.assertRaises(ValueError):
                        MODULE.validate_queue_task_selection(
                            selected, requested, changed
                        )
                checks += 1
        # One exact positive and five mandatory negative controls per actual
        # single/pair Owner cohort; multi-task queues additionally reject
        # task reordering. No global installed-consumer coverage inferred.
        self.assertEqual(checks, 6 * len(groups) + multi_task_groups)

    def test_root_and_formal_selection_reject_each_individual_missing_task(self) -> None:
        root_path = ["mise.toml"]
        root_plan = MODULE.build_plan(changed_files=root_path)
        all_tasks = root_plan["queueVerifyTasks"]
        # The optional Formal obligation is independent of the project set.
        formal_root = MODULE.affected_owners.requires_core_formal_verification(root_path)
        self.assertEqual(
            len(all_tasks), len(MODULE.affected_owners.verification_projects()) + int(formal_root)
        )
        self.assertEqual(all_tasks.count("formal:verify"), int(formal_root))
        MODULE.validate_queue_task_selection(
            root_plan["verificationOwners"], all_tasks, root_path
        )
        for index in range(len(all_tasks)):
            with self.subTest(omitted_task=all_tasks[index]):
                with self.assertRaises(ValueError):
                    MODULE.validate_queue_task_selection(
                        root_plan["verificationOwners"],
                        all_tasks[:index] + all_tasks[index+1:],
                        root_path,
                    )
        changed = ["tools/formal/Proof.qnt"]
        formal = MODULE.build_plan(changed_files=changed)
        self.assertEqual(formal["queueVerifyTasks"], ["formal:verify"])
        MODULE.validate_queue_task_selection([], ["formal:verify"], changed)
        with self.assertRaises(ValueError):
            MODULE.validate_queue_task_selection([], [], changed)

    def test_formal_source_task_queue_validation_denies_missing_or_forged_tasks(self) -> None:
        for owners, requested, changed in (
            ([], [], ["tools/formal/Proof.qnt"]),
            ([], ["formal:verify"], ["docs/architecture/EXAMPLE.md"]),
            ([], ["formal:verify", "formal:verify"], ["tools/formal/Proof.qnt"]),
            ([], ["//services/runtime:verify"], ["tools/formal/Proof.qnt"]),
            (["//services/runtime"], ["formal:verify"], ["tools/formal/Proof.qnt"]),
            (["//services/runtime", "//services/runtime"], ["//services/runtime:verify", "//services/runtime:verify"], []),
            (["made-up-owner"], ["formal:verify"], ["tools/formal/Proof.qnt"]),
        ):
            with self.subTest(owners=owners, requested=requested, changed=changed):
                with self.assertRaises(ValueError):
                    MODULE.validate_queue_task_selection(owners, requested, changed)

    def test_selected_queue_tasks_must_resolve_in_current_root_mise_source(self) -> None:
        """An allowlisted queue task name is not enough if its runner disappears."""
        import tomllib
        root = MODULE_PATH.parents[2]
        original = tomllib.loads((root / "mise.toml").read_text(encoding="utf-8"))
        declared = original["tasks"]
        expected = {
            o.queue_task for o in MODULE.affected_owners.verification_projects()
            if not o.queue_task.startswith("//")
        }
        expected.add("formal:verify")
        self.assertTrue(expected.issubset(declared.keys()))
        for name in expected:
            with self.subTest(working=name):
                self.assertTrue(declared[name].get("run") or declared[name].get("depends"))

        root_source = "services/gateway/src/ordivon_gateway/mcp_server.py"
        formal_source = "tools/formal/RecursiveLegoRefinement.lean"

        rows = MODULE._mise_tasks(root, "ls", "--all", "--hidden")
        for missing, changed in (
            ("gateway:verify", [root_source]),
            ("formal:verify", [formal_source]),
        ):
            plan = MODULE.build_plan(changed_files=changed)
            self.assertIn(missing, plan["queueVerifyTasks"])
            selected = plan["verificationOwners"], plan["queueVerifyTasks"], changed
            MODULE.validate_queue_task_selection(*selected)
            # Preserve every other native runner and all committed declarations.
            remaining = [row for row in rows if row["name"] not in (missing, "//:" + missing)]
            self.assertEqual(len(remaining), len(rows) - 1)
            with (
                self.subTest(missing=missing),
                mock.patch.object(MODULE, "_mise_tasks", return_value=remaining),
            ):
                with self.assertRaisesRegex(ValueError, "root mise runner"):
                    MODULE.validate_queue_task_selection(*selected)

    def test_root_alias_does_not_replace_the_canonical_queue_task(self):
        owner = "//apps/chaoxing-autosign"
        MODULE.validate_queue_task_selection([owner], ["chaoxing-autosign:verify"])
        with self.assertRaisesRegex(ValueError, "canonical owner tasks"):
            MODULE.validate_queue_task_selection([owner], ["chaoxing:verify"])

    def test_selected_queue_task_matches_native_mise_admission(self) -> None:
        """A truthy TOML field is not an executable task contract in real mise."""

        changed = ["tools/formal/Proof.qnt"]
        cases = {
            "invalid-boolean-run": 'run = true\n',
            "invalid-integer-run": 'run = 42\n',
            "unknown-dependency": 'depends = ["missing:task"]\n',
            "empty-dependency": 'depends = [""]\n',
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task_path = root / "mise.toml"
            for name, body in cases.items():
                with self.subTest(name=name):
                    task_path.write_text(
                        '[tasks."formal:verify"]\n' + body, encoding="utf-8"
                    )
                    native = subprocess.run(
                        ["mise", "--cd", str(root), "tasks", "validate"],
                        capture_output=True, text=True, timeout=20,
                    )
                    self.assertNotEqual(native.returncode, 0)
                    with _standalone_runner(task_path):
                        with self.assertRaisesRegex(
                            ValueError, "native mise task validation"
                        ):
                            MODULE.validate_queue_task_selection(
                                [], ["formal:verify"], changed,
                            )

    def test_selected_queue_native_empty_script_warning_is_not_runnable(self) -> None:
        """Mise exits zero for empty-script warnings: CI cannot treat that as a runner."""
        import json

        changed = ["tools/formal/Proof.qnt"]
        with tempfile.TemporaryDirectory(prefix="ordivon-mise-empty-script-") as temp:
            manifest = Path(temp) / "mise.toml"
            manifest.write_text(
                '[tasks."formal:verify"]\nrun = ["   "]\n',
                encoding="utf-8",
            )
            native = subprocess.run(
                ["mise", "--cd", str(manifest.parent), "tasks", "validate", "--json"],
                capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(native.returncode, 0)
            issues = json.loads(native.stdout)["issues"]
            self.assertTrue(any(
                issue["task"] == "formal:verify"
                and issue["category"] == "empty-script"
                for issue in issues
            ))
            with _standalone_runner(manifest):
                with self.assertRaisesRegex(ValueError, "empty-script"):
                    MODULE.validate_queue_task_selection(
                        [], ["formal:verify"], changed
                    )

    def test_queue_native_empty_script_warning_covers_root_task_composition(self) -> None:
        """The native warning is on a transitive task, not necessarily its caller.

        A direct inline command has no native task edges. Composed tasks
        must retain diagnostics from their callees, including run objects.
        """
        import json

        selected = ["formal:verify"]
        changed = ["tools/formal/Proof.qnt"]
        cases = {
            "depends": 'depends = ["helper"]',
            "run-task": 'run = [{task = "helper"}]',
            "run-parallel": 'run = [{tasks = ["helper"]}]',
            "post": 'run = "echo selected"\ndepends_post = ["helper"]',
            "unrelated": 'run = "echo selected"',
        }
        with tempfile.TemporaryDirectory(prefix="ordivon-mise-closure-") as temp:
            manifest = Path(temp) / "mise.toml"
            for relation, body in cases.items():
                with self.subTest(relation=relation):
                    manifest.write_text(
                        '[tasks.helper]\nrun = ["   "]\n'
                        '[tasks."formal:verify"]\n' + body + "\n",
                        encoding="utf-8",
                    )
                    result = subprocess.run(
                        ["mise", "--cd", str(manifest.parent),
                         "tasks", "validate", "--json"],
                        capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(result.returncode, 0)
                    self.assertTrue(any(
                        issue.get("task") == "helper"
                        and issue.get("category") == "empty-script"
                        for issue in json.loads(result.stdout)["issues"]
                    ))
                    with _standalone_runner(manifest):
                        if relation == "unrelated":
                            MODULE.validate_queue_task_selection([], selected, changed)
                        else:
                            with self.assertRaisesRegex(ValueError, "empty-script"):
                                MODULE.validate_queue_task_selection([], selected, changed)

    def test_selected_queue_preserves_native_mise_task_object_forms(self) -> None:
        """Do not replace the real Mise type system with a string-only validator."""

        changed = ["tools/formal/Proof.qnt"]
        admitted = (
            'run = [{task = "helper"}]',
            'run = [{tasks = ["helper"]}]',
            'depends = [["helper", "--flag"]]',
            'depends = [{task = "helper", args = ["--flag"], optional = true}]',
        )
        with tempfile.TemporaryDirectory(prefix="ordivon-mise-native-types-") as temp:
            manifest = Path(temp) / "mise.toml"
            for task in admitted:
                with self.subTest(task=task):
                    manifest.write_text(
                        '[tasks.helper]\nrun = "echo helper"\n'
                        '[tasks."formal:verify"]\n' + task + '\n',
                        encoding="utf-8",
                    )
                    with _standalone_runner(manifest):
                        MODULE.validate_queue_task_selection(
                            [], ["formal:verify"], changed
                        )

    def test_github_queue_uses_same_strict_formal_source_task_validation(self) -> None:
        workflow = (MODULE_PATH.parents[2] / ".github/workflows/ci.yml").read_text()
        self.assertIn("convergence_plan.validate_queue_task_selection(", workflow)
        self.assertIn("ordivon-convergence-plan.json", workflow)
        self.assertIn('mise run "$task"', workflow)

    @_reuse_fixed_native_mise_validation
    def test_real_github_queue_inline_validator_rejects_forged_formal_tasks(self) -> None:
        """Execute the exact inline Python consumer, not a duplicate example."""
        from contextlib import chdir
        root = MODULE_PATH.parents[2]
        workflow = (root / ".github/workflows/ci.yml").read_text()
        marker = (
            '          python3 - "$owners_file" "$tasks_file" '
            '"$RUNNER_TEMP/ordivon-convergence-plan.json" "${base:-}" "${head:-}" <<' + "'PY'"
        )
        self.assertEqual(workflow.count(marker), 1)
        body = workflow.split(marker, 1)[1].split("          PY", 1)[0]
        code = "\n".join(line[10:] for line in body.splitlines() if line.strip())
        self.assertIn("convergence_plan.validate_queue_task_selection(", code)
        self.assertNotIn(
            "Selected verification owners and executable tasks disagree", workflow
        )
        examples = (
            ([], ["formal:verify"], ["tools/formal/Proof.qnt"], True),
            (["//packages/composition", "//services/runtime"], ["//packages/composition:verify", "//services/runtime:verify"],
             ["services/runtime/formal/RuntimeDispatchR1.trace-r1.json"], True),
            ([], [], ["services/runtime/crates/ordivon-runtime-core/src/lib.rs"], False),
            (["//services/runtime"], ["//services/runtime:verify"], ["services/runtime/crates/ordivon-runtime-core/src/lib.rs"], True),
            (["//services/runtime"], ["//services/runtime:verify"],
             ["services/runtime/formal/RuntimeDispatchR1.trace-r1.json"], False),
            ([], [], ["tools/repo/owners.toml"], False),
            (["//packages/composition", "//services/runtime"],
             ["//packages/composition:verify", "//services/runtime:verify", "formal:verify"],
             ["services/runtime/formal/RuntimeDispatchR1.trace-r1.json",
              "tools/formal/RecursiveLegoRefinement.lean"], True),
            ([], ["formal:verify"], ["docs/architecture/EXAMPLE.md"], False),
            ([], [], ["tools/formal/Proof.qnt"], False),
            (["//services/runtime"], ["//services/runtime:verify", "unexpected-task"],
             ["tools/formal/Proof.qnt"], False),
        )
        # Validate the *actual* GitHub inline consumer as well as the Python
        # producer for every registered Owner one-/two-owner source cohort.
        # This is still only a bounded source task contract, not runtime proof.
        git_paths = subprocess.check_output(
            ["git", "--no-replace-objects", "ls-tree", "-r", "--name-only", "HEAD"],
            cwd=root, text=True,
        ).splitlines()
        samples = {}
        projects = MODULE.affected_owners.verification_projects()
        for owner in projects:
            paths = [path for path in git_paths if path.startswith(owner.root)]
            self.assertTrue(paths)
            code_paths = [
                path for path in paths
                if path.endswith((".rs", ".py", ".ts", ".go", ".json"))
                and "/test" not in path
            ]
            samples[owner.name] = (code_paths or paths)[0]
        owner_count = len(projects)
        self.assertEqual(len(samples), owner_count)
        cohorts = [(name,) for name in samples] + list(combinations(samples, 2))
        self.assertEqual(len(cohorts), owner_count * (owner_count + 1) // 2)
        original_cases = len(examples)
        for group in cohorts:
            changed = [samples[name] for name in group]
            selected = MODULE.build_plan(changed_files=changed)
            examples += (
                (selected["verificationOwners"], selected["queueVerifyTasks"], changed, True),
                ([], [], changed, False),
            )
        self.assertEqual(len(examples) - original_cases, 2 * len(cohorts))
        compiled = compile(code, "<github-queue-inline>", "exec")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            owners_path = folder / "owners.txt"
            tasks_path = folder / "tasks.txt"
            plan_path = folder / "plan.json"
            for index, (owners, tasks, changed, accepted) in enumerate(examples):
                with self.subTest(owners=owners, tasks=tasks, changed=changed):
                    owners_path.write_text("\n".join(owners) + "\n")
                    tasks_path.write_text("\n".join(tasks) + "\n")
                    plan_path.write_text(__import__("json").dumps({
                        "changedPaths": changed,
                    }))
                    arguments = [str(owners_path), str(tasks_path), str(plan_path), "", ""]
                    if index < original_cases:
                        # Preserve the original fresh-process CLI integration cases.
                        result = subprocess.run(
                            [sys.executable, "-c", code, *arguments],
                            cwd=root, capture_output=True, text=True, timeout=20,
                        )
                        self.assertEqual(
                            result.returncode == 0, accepted,
                            result.stdout + result.stderr,
                        )
                    else:
                        # All finite cohorts still execute the exact compiled CI
                        # source with fresh globals and newly written input files.
                        # The fixed-manifest native validator is bracketed by
                        # the existing before/after native validation witness.
                        with chdir(root), mock.patch.object(
                            sys, "argv", ["-c", *arguments]
                        ), mock.patch.object(sys, "path", list(sys.path)):
                            if accepted:
                                exec(compiled, {"__name__": "__main__"})
                            else:
                                with self.assertRaisesRegex(SystemExit, "queue source impact"):
                                    exec(compiled, {"__name__": "__main__"})

    def test_explicit_owner_universe_is_used_for_direct_selection(self) -> None:
        # Scoped owner sets must not leak global owner identities into plans.
        scoped_owner = MODULE.affected_owners.Owner(
            name="scoped-runtime",
            root="services/runtime/",
            task="scoped-runtime:verify",
            queue_task="scoped-runtime:verify",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dependencies.toml"
            path.write_text(
                'schema_version = 1\n'
                'truth_role = "repository-boundary-policy-not-domain-authority"\n',
                encoding="utf-8",
            )
            plan = MODULE.build_plan(
                changed_files=["services/runtime/crates/ordivon-runtime-core/src/lib.rs"],
                owners=(scoped_owner,),
                dependency_path=path,
            )
            self.assertEqual(plan["directOwners"], ["scoped-runtime"])
            self.assertEqual(plan["verificationOwners"], ["scoped-runtime"])
            self.assertEqual(plan["verifyTasks"], ["scoped-runtime:verify"])
            cross_cutting = MODULE.build_plan(
                changed_files=["tools/repo/owners.toml"],
                owners=(scoped_owner,),
                dependency_path=path,
            )
            self.assertEqual(cross_cutting["queueClass"], "CROSS_CUTTING")
            self.assertEqual(cross_cutting["verificationOwners"], ["scoped-runtime"])
            scoped = MODULE.build_plan(changed_files=["mise.toml"], owners=(scoped_owner,),
                                       dependency_path=path)
            self.assertFalse(scoped["gatewayOwnerObservationFormal"])
            self.assertEqual(scoped["verificationOwners"], ["scoped-runtime"])

    def test_pinned_upstream_formal_tool_is_not_a_runtime_business_owner_dependency(self) -> None:
        """A public mathematical tool may be shared without merging owner scopes."""
        graph = MODULE.load_dependency_graph()
        self.assertNotIn("//services/runtime", graph["//packages/composition"])
        self.assertNotIn("//packages/composition", graph["//services/runtime"])
        self.assertNotIn("//services/runtime", graph["//services/harness"])
        self.assertNotIn("//services/harness", graph["//services/runtime"])
        # The retired Next catalog-to-composition shim is gone. No
        # synthetic cross-owner edge should be inherited from that shim.
        self.assertNotIn("//catalogs/authorities", graph["//packages/composition"])
        runtime = MODULE.build_plan(changed_files=["services/runtime/formal/RuntimeDispatchR1.trace-r1.json"])
        # The direct test witness is selected without merging the operational
        # composition/harness/security/web owner component into Runtime.
        self.assertEqual(runtime["verificationOwners"], ["//packages/composition", "//services/runtime"])
        self.assertEqual(runtime["taskLocalTestConsumers"], ["//packages/composition"])

    def test_pinned_tool_changes_select_only_their_real_queue_consumers(self) -> None:
        # Directory and command evidence are independent of dependency graph construction.
        repo = MODULE_PATH.parents[2]
        inputs = ["services/runtime/scripts/tla-formal", "services/runtime/formal/toolchain.lock.json"]
        self.assertIn('LOCK="$ROOT/formal/toolchain.lock.json"', (repo / inputs[0]).read_text())
        consumers = set()
        for directory, role in (("services/harness", "queue"), ("packages/composition", "verify")):
            tasks = tomllib.loads((repo / directory / "mise.toml").read_text())["tasks"]
            run = tasks[role]["run"]
            if directory == "services/harness":
                self.assertEqual(run, f"bash scripts/verify-harness {role}")
                run = (repo / directory / "scripts/verify-harness").read_text()
            self.assertIn("mise run formal:verify", run)
            self.assertIn('scripts/tla-formal" ensure', tasks["formal:verify"]["run"])
            consumers.add("//" + directory)
        for paths in ([inputs[0]], [inputs[1]], inputs, list(reversed(inputs))):
            with self.subTest(paths=paths):
                plan = MODULE.build_plan(changed_files=paths)
                self.assertEqual(set(plan["taskLocalTestConsumers"]), consumers)
                self.assertEqual(sorted(plan["queueVerifyTasks"]), [
                    "//packages/composition:verify", "//services/harness:queue",
                    "//services/runtime:verify", "gateway:verify",
                ])
                self.assertTrue(plan["gatewayOwnerObservationFormal"])
        for path in inputs:
            adjacent = MODULE.build_plan(changed_files=[path + ".bak"])
            self.assertNotIn("//services/harness:queue", adjacent["queueVerifyTasks"])
            self.assertFalse(adjacent["gatewayOwnerObservationFormal"])

    def test_formal_toolchain_exception_rejects_unapproved_consumer_paths(self) -> None:
        """The tool-only exemption is an exact named file, not owner authority."""
        policy = MODULE.DEPENDENCY_PATH.read_text(encoding="utf-8")
        known = 'source_glob = "services/harness/mise.toml"'
        assert known in policy
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dependency_contracts.toml"
            path.write_text(
                policy.replace(
                    known,
                    'source_glob = "services/harness/src/ordivon_harness/standalone.py"',
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "unapproved upstream toolchain-only seam"):
                MODULE.load_dependency_graph(path=path)

    def test_test_only_runtime_source_contract_cannot_be_widened_to_wildcard(self) -> None:
        policy = MODULE.DEPENDENCY_PATH.read_text(encoding="utf-8")
        mutations = [
            (
                'source_glob = "packages/composition/tests/test_verification_obligation_r1.py"',
                'source_glob = "packages/composition/**"',
            ),
            (
                'allowed_fragment = "services/runtime/formal/RuntimeDispatchR1.trace-r1.json"',
                'allowed_fragment = "services/runtime/formal/unqualified.json"',
            ),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dependency_contracts.toml"
            for original, widened in mutations:
                self.assertIn(original, policy)
                path.write_text(policy.replace(original, widened), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "unapproved test-only source contract"):
                    MODULE.load_dependency_graph(path=path)


    def test_dependency_graph_rejects_unknown_owner(self) -> None:
        content = """schema_version = 1
kind = "ordivon.repo-owner-dependency-contracts"
truth_role = "repository-boundary-policy-not-domain-authority"
[[seams]]
from_owner = "//services/runtime"
to_owner = "missing"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dependencies.toml"
            path.write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unknown owner"):
                MODULE.load_dependency_graph(path=path)


class OwnerVerificationExecutionTests(unittest.TestCase):
    @staticmethod
    def actual_owner_runner() -> str:
        # Execute the real GitHub workflow's shell, never a copied imitation.
        workflow = (MODULE_PATH.parents[2] / ".github/workflows/ci.yml").read_text(
            encoding="utf-8"
        )
        section = workflow.split("      - name: Verify affected owners\n", 1)[1]
        # This consumer runs only the Owner step. Including the following
        # Formal YAML step changes textwrap's indentation and makes nested
        # Bash heredocs appear malformed even though Actions parses them.
        section = section.split("  # Preserve the repository", 1)[0]
        return textwrap.dedent(section.split("        run: |\n", 1)[1]).rstrip()

    @staticmethod
    def verify_tasks(tasks: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # The matrix shard receives canonical Owner task IDs as JSON.
            tasks_array = tasks.splitlines()
            if tasks_array != ["//capabilities/artifact:queue", "//packages/data:verify"]:
                raise ValueError("unexpected Owner verification fixture")
            fake = root / "mise"
            fake.write_text(
                '#!/bin/sh\n'
                'if [ "$1" = "--cd" ] && [ "$3" = "config" ]; then echo "[]"; exit 0; fi\n'
                'printf "%s\\n" "$2" >> "$RUNNER_TEMP/called"\n'
                'cat >/dev/null\n'
                'if [ "$2" = "//packages/data:verify" ]; then exit 29; fi\n',
                encoding="utf-8",
            )
            fake.chmod(0o755)
            proc = subprocess.run(
                ["/bin/bash", "-c", OwnerVerificationExecutionTests.actual_owner_runner()],
                cwd=MODULE_PATH.parents[2],
                env={
                    **os.environ,
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "RUNNER_TEMP": str(root),
                    "OWNER_TASKS_JSON": json.dumps(tasks_array),
                },
                capture_output=True,
                text=True,
                timeout=15,
            )
            called = (
                (root / "called").read_text(encoding="utf-8").splitlines()
                if (root / "called").exists()
                else []
            )
            return proc, called

    def test_earlier_owner_consuming_stdin_cannot_skip_failing_next_owner(self) -> None:
        proc, called = self.verify_tasks("//capabilities/artifact:queue\n//packages/data:verify\n")
        self.assertEqual(proc.returncode, 29, proc.stdout + proc.stderr)
        self.assertEqual(called, ["//capabilities/artifact:queue", "//packages/data:verify"])

    def test_final_task_without_newline_must_not_be_skipped(self) -> None:
        proc, called = self.verify_tasks("//capabilities/artifact:queue\n//packages/data:verify")
        self.assertEqual(proc.returncode, 29, proc.stdout + proc.stderr)
        self.assertEqual(called, ["//capabilities/artifact:queue", "//packages/data:verify"])

class PullRequestExecutionRangeTests(unittest.TestCase):
    def test_native_merge_cut_and_conservative_scope(self):
        import ci_pr_execution_range as ranges

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                    stderr=subprocess.PIPE, timeout=15,
                ).strip()
            git("init", "-q")
            git("config", "user.name", "fixture")
            git("config", "user.email", "fixture@local.invalid")
            def commit(name, value):
                (repo / name).write_text(value)
                git("add", ".")
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")
            base = commit("base.txt", "base")
            git("switch", "-qc", "pr")
            head = commit("feature.txt", "feature")
            git("switch", "--detach", "-q", base)
            parent = commit("advanced.txt", "main advanced")
            git("merge", "--no-ff", "--no-edit", head)
            cut = git("rev-parse", "HEAD")
            self.assertEqual(ranges.resolve(repo, base, head, cut), (parent, cut))
            # The original Base can be stale but cannot be divergent.
            for b, h, c in ((head, head, cut), (base, parent, cut),
                            (base, head, head), (base, head, "HEAD"),
                            ("0" * 40, head, cut)):
                with self.subTest(b=b, h=h, c=c), self.assertRaises(ValueError):
                    ranges.resolve(repo, b, h, c)
            # A merge resolution can change an additional path, invisible
            # in original PR diff. Both orders of parent must be conserved.
            (repo / "merge-only.txt").write_text("resolution")
            git("add", ".")
            git("commit", "--amend", "--no-edit", "-q")
            extra = git("rev-parse", "HEAD")
            self.assertIsNone(ranges.resolve(repo, base, head, extra))
            # A different real merge cut, with valid parent identities,
            # must not be accepted as the current execution checkout.
            with self.assertRaisesRegex(ValueError, "checkout mismatch"):
                ranges.resolve(repo, base, head, cut)
            # Original PR change already present on new base: do not
            # silently shrink prior obligation even if merge is a no-op.
            git("switch", "--detach", "-q", base)
            commit("feature.txt", "feature")
            # Distinguish coincident same-second commit identities.
            git("commit", "--amend", "-qm", "independent main copy")
            git("merge", "--no-ff", "--no-edit", head)
            self.assertIsNone(ranges.resolve(repo, base, head, git("rev-parse", "HEAD")))
            # Raw immutable parents remain authoritative despite replace refs.
            git("switch", "--detach", "-q", cut)
            git("replace", cut, extra)
            try:
                self.assertEqual(ranges.resolve(repo, base, head, cut), (parent, cut))
            finally:
                git("replace", "-d", cut)


    def test_actual_workflow_uses_execution_cut_or_all_obligations(self):
        source = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(prefix="ordivon-pr-execution-") as td:
            root = Path(td)
            repo = root / "repo"
            subprocess.run(
                ["git", "clone", "-q", "--shared", str(source), str(repo)],
                check=True, timeout=35, capture_output=True,
            )
            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                    stderr=subprocess.PIPE, timeout=15,
                ).strip()
            git("config", "user.name", "CI fixture")
            git("config", "user.email", "fixture@local.invalid")
            base = git("rev-parse", "HEAD")
            git("switch", "-qc", "fixture-pr")
            (repo / "domains/game/r5-ci-fixture.txt").write_text("feature")
            git("add", ".")
            git("commit", "-qm", "feature")
            head = git("rev-parse", "HEAD")
            git("switch", "--detach", "-q", base)
            (repo / "r5-ci-fixture.txt").write_text("advanced base")
            git("add", ".")
            git("commit", "-qm", "base advance")
            parent = git("rev-parse", "HEAD")
            git("merge", "--no-ff", "--no-edit", head)
            cut = git("rev-parse", "HEAD")
            env = dict(os.environ, EVENT_NAME="pull_request", PR_BASE=base, PR_HEAD=head,
                       MISE_TRUSTED_CONFIG_PATHS=str(repo),
                       RUNNER_TEMP=str(root), GITHUB_OUTPUT=str(root / "output"),
                       GITHUB_STEP_SUMMARY=str(root / "summary"))
            def invoke(c):
                (root / "output").write_text("")
                result = subprocess.run(
                    ["bash", "-c", OwnerSelectorFailClosedRegression.selection_shell()],
                    cwd=repo, env=dict(env, EVENT_HEAD=c, GITHUB_SHA=c),
                    capture_output=True, text=True, timeout=30,
                )
                return result, (root / "output").read_text()
            result, outputs = invoke(cut)
            self.assertEqual(result.returncode, 0, result.stderr)
            plan = json.loads((root / "ordivon-convergence-plan.json").read_text())
            self.assertEqual(plan["baseRevision"], parent)
            self.assertEqual(plan["headRevision"], cut)
            self.assertEqual(plan["queueVerifyTasks"], ["//domains/game:verify"])
            # Deliberately leave the prior plan in place; fallback must
            # clear it rather than silently reuse a stale exact-range plan.
            (repo / "services/runtime/r5-ci-fixture.txt").write_text("merge-only")
            git("add", ".")
            git("commit", "--amend", "--no-edit", "-q")
            extra = git("rev-parse", "HEAD")
            result, outputs = invoke(extra)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse((root / "ordivon-convergence-plan.json").exists())
            self.assertIn("formal=true", outputs)
            tasks = (root / "ordivon-affected-tasks.txt").read_text().splitlines()
            projects = MODULE.affected_owners.verification_projects(repo, extra)
            self.assertCountEqual(tasks, [project.queue_task for project in projects])
            result, outputs = invoke(cut)
            self.assertEqual(result.returncode, 43, result.stderr)
            self.assertEqual(outputs, "")


class OwnerSelectorFailClosedRegression(unittest.TestCase):
    """Run the actual protected GitHub Actions shell, not a Python stand-in."""

    @staticmethod
    def selection_shell():
        import textwrap
        path = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
        workflow = path.read_text(encoding="utf-8")
        start = workflow.index("      - name: Select affected owners\n")
        end = workflow.index("      - name: Verify changed core Formal source\n", start)
        section = workflow[start:end]
        assert section.count("        run: |\n") == 1
        return textwrap.dedent(section.split("        run: |\n", 1)[1])

    def run_selection(self, event, program):
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as scratch:
            folder = Path(scratch)
            fake = folder / "python3"
            fake.write_text("#!/bin/sh\n" + program, encoding="utf-8")
            fake.chmod(0o755)
            env = {
                **os.environ,
                "PATH": str(folder) + os.pathsep + os.environ["PATH"],
                "EVENT_NAME": event,
                "PR_BASE": "a" * 40,
                "PR_HEAD": "b" * 40,
                "EVENT_HEAD": "c" * 40,
                "RUNNER_TEMP": str(folder),
                "GITHUB_OUTPUT": str(folder / "output"),
                "GITHUB_STEP_SUMMARY": str(folder / "summary"),
            }
            return subprocess.run(
                ["/usr/bin/bash", "-c", self.selection_shell()],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=12,
            )

    def test_plan_admission_requires_event_range(self):
        shell = self.selection_shell()
        admission = shell[shell.index("mapfile -t owners"):shell.index("# The native convergence plan")]
        with tempfile.TemporaryDirectory() as tmp:
            plan = Path(tmp) / "ordivon-convergence-plan.json"
            plan.write_text(json.dumps({"changedPaths": ["tools/formal/Proof.qnt"]}))
            owners, tasks = Path(tmp) / "owners", Path(tmp) / "tasks"
            owners.write_text("")
            tasks.write_text("formal:verify\n")
            result = subprocess.run(
                ["bash", "-ec", "unset base head\n" + admission],
                cwd=MODULE_PATH.parents[2], capture_output=True, text=True, timeout=20,
                env=dict(os.environ, RUNNER_TEMP=tmp, owners_file=str(owners), tasks_file=str(tasks)),
            )
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertIn("missing selection base", result.stderr)

    def test_failing_owner_selector_never_becomes_empty_green_scope(self):
        stub = (
            'if [ "$1" = "tools/repo/ci_pr_execution_range.py" ]; then\n'
            '  printf "%s %s\\n" "$PR_BASE" "$EVENT_HEAD"\n'
            '  exit 0\n'
            'fi\n'
            'if [ "$1" = "tools/repo/convergence_plan.py" ]; then\n'
            '  echo \'{"verificationOwners":["//services/runtime"],"queueVerifyTasks":["//services/runtime:verify"]}\'\n'
            '  exit 0\n'
            'fi\n'
            'exit 29\n'
        )
        for event in ("workflow_dispatch", "pull_request"):
            with self.subTest(event=event):
                outcome = self.run_selection(event, stub)
                self.assertNotEqual(outcome.returncode, 0, outcome.stdout+outcome.stderr)

    def test_selected_owner_without_executable_queue_task_is_rejected(self):
        stub = (
            'if [ "$1" = "tools/repo/ci_pr_execution_range.py" ]; then\n'
            '  printf "%s %s\\n" "$PR_BASE" "$EVENT_HEAD"\n'
            '  exit 0\n'
            'fi\n'
            'if [ "$1" = "tools/repo/convergence_plan.py" ]; then\n'
            '  echo \'{"verificationOwners":["//services/runtime"],"queueVerifyTasks":[],"changedPaths":[]}\'\n'
            '  exit 0\n'
            'fi\n'
            'exec /usr/bin/python3 "$@"\n'
        )
        result = self.run_selection("pull_request", stub)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)



class ScopedStudyAndCatalogTests(unittest.TestCase):
    def test_lifecycle_evidence_selects_its_native_consumer_once(self):
        prefix = "studies/data-lifecycle/"
        task = "//packages/data:verify"
        for path in (
            "data-lifecycle-census-r99.json",
            "evidence/temporal-evolution-r1/revision-ledger.json",
            "evidence/github-pilot-r1/source/acquisition-policy.json",
            "evidence/preservation-r1/ndsa-2.1-assessment.json",
            "evidence/data-products-r1/product-provenance.prov.jsonld",
            "evidence/data-products-r2/federated-catalog.dcat.jsonld",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[prefix + path, prefix + path + ".bak"])
                self.assertEqual(plan["queueVerifyTasks"].count(task), 1)
                self.assertNotIn(task, MODULE.build_plan(
                    changed_files=[prefix + path + ".bak"]
                )["queueVerifyTasks"])

    def test_candidate_references_keep_exact_catalog_checks(self):
        task = "capability-catalog:verify"
        for path in (
            ".agents/skills/skill-supply-chain-audit/SKILL.md",
            "catalogs/knowledge/lessons/worktrunk-workspace-native-git-r1.md",
            "packages/composition/docs/SUCCESSOR_CONTRACT_R1.md",
            "platform/workstation/workstation/playwright_cli_binding.py",
            "services/runtime/crates/ordivon-runtime-core/src/universal/workspace/records.rs",
            "profiles/research/tool-qualification/TOOL_QUALIFICATION_R1.md",
            "profiles/research/mechanical-components/research-mechanical-component-r1.schema.json",
            "profiles/research/research-evidence-r2.schema.json",
            "profiles/research/tool-qualification/tool-qualification-packet-r1.schema.json",
            "tests/catalogs/test_research_tool_and_mechanical_component_contracts.py",
        ):
            with self.subTest(path=path):
                self.assertEqual(MODULE.build_plan(changed_files=[path])["queueVerifyTasks"].count(task), 1)
                self.assertNotIn(task, MODULE.build_plan(changed_files=[path + ".bak"])["queueVerifyTasks"])

    def test_no_duplicate_study_and_catalog_test_lane_in_root(self):
        root = MODULE.ROOT_TASKS_PATH
        tasks = tomllib.loads(root.read_text())["tasks"]
        ci = tasks["repo:ci"]["run"]
        data = tomllib.loads((root.parent / "packages/data/mise.toml").read_text())["tasks"]["verify"]["run"]
        catalog = tasks["capability-catalog:verify"]["run"]
        for path in ("studies/data-lifecycle/tests", "catalogs/capabilities/tests", "tests/catalogs/test_research_tool_and_mechanical_component_contracts.py", "worktrunk-candidate-"):
            self.assertNotIn(path, ci)
        self.assertIn("studies/data-lifecycle/tests", data)
        self.assertIn("catalogs/capabilities/tests", catalog)
        self.assertIn("tests/catalogs/test_research_tool_and_mechanical_component_contracts.py", catalog)
        self.assertIn("check-jsonschema --schemafile", catalog)
        self.assertIn("check_external_candidate_references.py", catalog)
        for path in ("services/host/src/ordivon_host_v2/work_store.py", "services/runtime/README.md"):
            tasks = MODULE.build_plan(changed_files=[path])["queueVerifyTasks"]
            self.assertNotIn("capability-catalog:verify", tasks)
            self.assertNotIn("//packages/data:verify", tasks)


class DataProducerToConsumerImpactTests(unittest.TestCase):
    """Protect the actual GitHub owner queue from missed Data consumers."""

    def test_data_native_external_discovery_and_scoped_inputs(self):
        pilot = "studies/experimental-episodes/experiments/evidence-consumer-pilot-r1/"
        lifecycle = "studies/data-lifecycle/tests/"
        tracked = subprocess.check_output(
            ["git", "-C", str(MODULE_PATH.parents[2]), "ls-files", "--",
             ":(glob)" + pilot + "test_*.py", ":(glob)" + lifecycle + "test_*.py"],
            text=True,
        ).splitlines()
        for directory in (pilot, lifecycle):
            self.assertTrue(any(path.startswith(directory) for path in tracked))
        for path in (
            *tracked, pilot + "test_removed.py", lifecycle + "test_removed.py",
            pilot + "pilot.py", pilot + "deliver_research.py", pilot + "task_outcome_pilot.py",
            pilot + "task-outcomes-20261109.json",
            "studies/experimental-episodes/evidence/analysis/experimental-system-analysis-r1.json",
            "services/harness/evals/harness-repository-repair-001/verifier/test_outcome.py",
            "services/harness/fixtures/harness-replacement-repository-repair-v1/SPEC.md",
        ):
            with self.subTest(path=path):
                plan = MODULE.build_plan(changed_files=[path])
                self.assertEqual(plan["queueVerifyTasks"].count("//packages/data:verify"), 1)
                if path.startswith((pilot, lifecycle)):
                    self.assertEqual(plan["queueVerifyTasks"], ["//packages/data:verify"])
        for path in (
            pilot + "README.md", pilot + "result-20261108.json", pilot + "delivery-20261109.json",
            pilot + "test_unused.py.bak", pilot + "unused.py", lifecycle + "unused.py",
            "services/harness/evals/harness-repository-repair-001/known-invalid/floor-only.py",
        ):
            with self.subTest(path=path):
                self.assertNotIn("//packages/data:verify", MODULE.build_plan(changed_files=[path])["queueVerifyTasks"])

    def test_native_readbacks_include_dot_manifest_and_allow_file_only_projects(self):
        from exhaustive_coverage import tree
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            (repo / "mise.toml").write_text(
                'monorepo_root = true\n[monorepo]\nconfig_roots = ["packages/*"]\n'
            )
            dot = repo / "packages/test/.mise.toml"
            dot.parent.mkdir(parents=True)
            dot.write_text('[tasks.verify]\nrun = "exit 1"\n[tasks.readback]\nrun = "exit 1"\n')
            script = repo / "packages/bare/mise-tasks/verify"
            script.parent.mkdir(parents=True)
            script.write_text("#!/bin/sh\nexit 1\n")
            script.chmod(0o755)

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

            git("init", "-q")
            git("add", ".")
            git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
            cut = git("rev-parse", "HEAD")
            indexed = {row["path"]: row for row in tree(repo, cut)}
            projects = MODULE.affected_owners.verification_projects(repo, cut, owners=())
            selected = ["//packages/test", "//packages/bare"]
            self.assertCountEqual(selected, [p.name for p in projects])
            result = MODULE._native_readbacks(repo, indexed, selected, projects)
            self.assertEqual(result[selected[0]][0]["standing"], "ARGUMENTS_REQUIRED")
            self.assertEqual(result[selected[1]], [])
            dot.write_text("")
            with self.assertRaisesRegex(ValueError, "differs from Git source"):
                MODULE._native_readbacks(repo, indexed, selected, projects)

    def test_readbacks_batch_exact_git_blobs_and_keep_declarations_distinct_from_live_tasks(self):
        from exhaustive_coverage import tree
        repo = MODULE_PATH.parents[2]
        cut = MODULE._git("rev-parse", "HEAD")
        indexed = {row["path"]: row for row in tree(repo, cut)}
        projects = MODULE.affected_owners.verification_projects(repo, cut)
        selected = [o.name for o in projects]
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as native:
            result = MODULE._native_readbacks(repo, indexed, selected, projects)
        commands = [call.args[0] for call in native.call_args_list]
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0][-2:], ["cat-file", "--batch"])
        self.assertEqual(result["//packages/data"][0]["operation"], "digest-source-refinement")
        path = "packages/data/mise.toml"
        # A non-blob masquerading as an existing regular path must not parse.
        for identity in ("100644:blob:" + cut, "120000:blob:" + cut):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                MODULE._native_readbacks(repo, {path: {"sourceIdentity": identity}}, ["//packages/data"], projects)

    def test_post_observation_rechecks_selected_manifest(self):
        manifest = MODULE_PATH.parents[2] / "packages/data/mise.toml"
        plan = MODULE.build_plan(changed_files=["packages/data/mise.toml"])
        cut = MODULE._git("rev-parse", "HEAD")
        read = MODULE._native_readbacks
        original = manifest.read_bytes()

        def drift(*args):
            result = read(*args)
            manifest.write_bytes(original + b"\n# changed after discovery\n")
            return result

        try:
            with mock.patch.object(MODULE, "_native_readbacks", side_effect=drift):
                with self.assertRaisesRegex(ValueError, "differs from exact Git SourceCut"):
                    MODULE.explain_source_impacts(plan, source_cut=cut)
        finally:
            manifest.write_bytes(original)

    def test_native_package_entry_and_nested_test_changes_affect_pilot_discovery(self):
        pilot = "studies/experimental-episodes/experiments/evidence-consumer-pilot-r1/"
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "data_pilot_test_fixtures" / "cases"
            folder.mkdir(parents=True)
            (folder.parent / "__init__.py").touch()
            test = folder / "test_nested.py"
            test.write_text("import unittest\\nclass T(unittest.TestCase):\\n def test_one(self): pass\\n")
            package = folder / "__init__.py"

            def count():
                return unittest.TestLoader().discover(td, pattern="test_*.py").countTestCases()

            def check(file, expected):
                path = pilot + file.relative_to(td).as_posix()
                self.assertEqual(count(), expected)
                self.assertEqual(MODULE.build_plan(changed_files=[path])["queueVerifyTasks"], ["//packages/data:verify"])

            with mock.patch.dict(sys.modules), mock.patch.object(sys, "path", sys.path.copy()):
                self.assertEqual(count(), 0)
                package.touch()
                check(package, 1)
                package.unlink()
                check(package, 0)
                package.touch()
                test.unlink()
                check(test, 0)
            for path in ("examples/cases/helper.py", "examples/test_pkg/notes.txt"):
                self.assertEqual(MODULE.build_plan(changed_files=[pilot + path])["queueVerifyTasks"], [])

    def test_projection_discovers_only_selected_native_readback_tasks_without_running_them(self):
        plan = MODULE.build_plan(changed_files=[
            "packages/data/mise.toml", "services/runtime/mise.toml", "services/gateway/mise.toml",
        ])
        cut = MODULE._git("rev-parse", "HEAD")
        evidence = MODULE.explain_source_impacts(plan, source_cut=cut)
        self.assertEqual(evidence["queueVerifyTasks"], plan["queueVerifyTasks"])
        routes = evidence["nativeReadbacks"]
        self.assertEqual(set(routes), set(plan["verificationOwners"]))
        self.assertNotIn("//platform/workstation", routes)
        self.assertEqual(routes["//services/gateway"], [])
        data, = routes["//packages/data"]
        self.assertEqual(data["operation"], "digest-source-refinement")
        self.assertEqual(data["argv"], ["mise", "--cd", "packages/data", "run", "verify:digest"])
        native = json.loads(subprocess.check_output(
            ["mise", "--cd", str(MODULE_PATH.parents[2]), "tasks", "--all", "--json"], text=True,
        ))
        task, = [row for row in native if row["name"] == "//packages/data:verify:digest"]
        self.assertIn("readback-no-args:" + data["operation"], task["aliases"])
        runtime, = routes["//services/runtime"]
        self.assertNotIn("argv", runtime)
        self.assertEqual(runtime["argvPrefix"], ["mise", "--cd", "services/runtime", "run", "readback", "--"])
        self.assertEqual(runtime["helpArgv"], [*runtime["argvPrefix"], "--help"])
        self.assertIs(evidence["proofReuseAdmissible"], False)
        self.assertEqual(evidence["verificationStanding"], "REQUIRED_NOT_EXECUTED_BY_PROJECTION")

    def test_capital_odps_change_requires_data_consumer_without_reverse_edge(self) -> None:
        upstream = MODULE.build_plan(
            changed_files=["domains/finance/data-products/crypto-public-shadow-r2/odps.json"]
        )
        self.assertEqual(upstream["directOwners"], ["//domains/finance"])
        self.assertEqual(upstream["verificationOwners"], ["//domains/finance", "//packages/data"])
        self.assertEqual(upstream["taskLocalTestConsumers"], ["//packages/data"])
        self.assertIn("//packages/data:verify", upstream["queueVerifyTasks"])

        downstream = MODULE.build_plan(
            changed_files=["packages/data/src/ordivon_data/odps_projection.py"]
        )
        self.assertEqual(downstream["verificationOwners"], ["//packages/data"])
        self.assertNotIn("//domains/finance", downstream["taskLocalTestConsumers"])

    def test_finance_composition_consumer_is_selected_only_for_its_actual_inputs(self) -> None:
        for source in (
            "domains/finance/scripts/strategic_contribution_brief.py",
            "domains/finance/src/ordivon_capital/portfolio/strategic_contribution.py",
            "domains/finance/examples/strategic_contribution_r1.json",
            "domains/finance/scripts/finance_lego.py",
            "domains/finance/src/ordivon_capital/research/experiment_protocol.py",
        ):
            plan = MODULE.build_plan(changed_files=[source])
            self.assertIn("//packages/composition", plan["taskLocalTestConsumers"])
            self.assertIn("//packages/composition:verify", plan["queueVerifyTasks"])

        unrelated = MODULE.build_plan(
            changed_files=["domains/finance/data-products/crypto-public-shadow-r2/odps.json"]
        )
        self.assertEqual(unrelated["taskLocalTestConsumers"], ["//packages/data"])
        self.assertNotIn("//packages/composition", unrelated["verificationOwners"])

    def test_test_only_consumer_source_must_be_actual_exact_registered_file(self) -> None:
        policy = MODULE.DEPENDENCY_PATH.read_text(encoding="utf-8")
        source = 'source_glob = "packages/data/tests/test_odps_projection.py"'
        self.assertEqual(policy.count(source), 1)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "contract.toml"
            for fake in (
                "packages/data/tests/*.py",
                "packages/data/tests/nonexistent.py",
                "packages/data/README.md",
            ):
                with self.subTest(fake=fake):
                    target.write_text(
                        policy.replace(source, f'source_glob = "{fake}"'),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(
                        ValueError, "unapproved test-only source contract"
                    ):
                        MODULE.load_dependency_graph(path=target)


if __name__ == "__main__":
    unittest.main()
