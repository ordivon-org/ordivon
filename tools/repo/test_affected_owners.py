#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

_MANIFEST_HEADER = 'schema_version = 1\ntruth_role = "repository-mechanics-only-not-domain-authority"\n'
_LEGACY_MANIFEST = _MANIFEST_HEADER + """
[[owners]]
name = "legacy"
root = "apps/legacy/"
verify_task = "legacy:verify"
queue_verify_task = "legacy:queue"
[[owners]]
name = "other"
root = "services/other/"
verify_task = "other:verify"
"""

MODULE_PATH = Path(__file__).with_name("affected_owners.py")
SPEC = importlib.util.spec_from_file_location("affected_owners", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def _seed_runtime_project(repo: Path) -> None:
    (repo / "mise.toml").write_text(
        'monorepo_root = true\n[monorepo]\nconfig_roots = ["services/*"]\n',
        encoding="utf-8",
    )
    project = repo / "services/runtime"
    project.mkdir(parents=True, exist_ok=True)
    (project / "mise.toml").write_text('[tasks.verify]\nrun = "exit 97"\n', encoding="utf-8")


class ProjectRoleTests(unittest.TestCase):
    def test_mise_sources_follow_git_and_both_selected_roles(self):
        project = self.repo / "services/runtime/mise.toml"
        project.write_text(
            '[tasks.verify]\nrun = "exit 97"\nsources = ["../../prior/input"]\noutputs = []\n'
            '[tasks.queue]\nalias = "ci:verify"\nrun = "exit 97"\n'
            'sources = ["../../shared/**/test_*.py"]\noutputs = []\n'
            '[tasks.other]\nrun = "exit 97"\nsources = ["../../unrelated"]\n'
        )
        first = self.snapshot()
        project.write_text(project.read_text().replace("prior/input", "later/input"))
        second = self.snapshot()
        project.write_text("invalid =")
        def selected(cut, *paths):
            return [p.name for p in MODULE.select_changes(paths, repo=self.repo, revision=cut)[1]]

        for path in ["prior/input", "./shared/test_a.py", "shared/.hidden/n/test_b.py"]:
            self.assertEqual(selected(first, path), ["//services/runtime"])
        self.assertEqual(selected(second, "prior/input"), [])
        self.assertEqual(selected(second, "later/input"), ["//services/runtime"])
        self.assertEqual(selected(first, "unrelated", "prior/input/child", "shared/test_a.py.bak"), [])
        self.assertEqual(selected(first, "prior/input", "shared/test_c.py", "services/runtime/a"),
                         ["//services/runtime"])

    def test_archived_reader_keeps_explicit_git_project_sources(self):
        project = self.repo / "services/runtime/mise.toml"
        project.write_text(project.read_text() + 'sources = ["../../outside/lock"]\noutputs = []\n')
        projects = MODULE.verification_projects(self.repo, self.snapshot())
        with tempfile.TemporaryDirectory() as archive:
            _, selected = MODULE.select_changes(("outside/lock",), repo=Path(archive), owners=projects)
            self.assertEqual([p.name for p in selected], ["//services/runtime"])

    def test_mise_root_sources_and_unselected_role(self):
        self.config.write_text(self.config.read_text() +
            '[tasks."probe:verify"]\ndir = "services/probe"\nrun = "exit 97"\n'
            'sources = ["./**/*", "../../outside/lock"]\noutputs = []\n')
        file = self.repo / "services/probe/file.py"
        file.parent.mkdir()
        file.touch()
        revision = self.snapshot()
        _, selected = MODULE.select_changes(("outside/lock",), repo=self.repo, revision=revision)
        self.assertEqual([p.name for p in selected], ["//services/probe"])
        self.assertFalse(MODULE.select_changes(("outside/lock.bak",), repo=self.repo, revision=revision)[1])

    def test_removing_all_sources_never_resurrects_a_historical_input(self):
        def version(n):
            self.policy.write_text(_MANIFEST_HEADER.replace("= 1", f"= {n}"))
            return self.snapshot()

        old, current = version(2), version(3)
        deployed = ".github/workflows/runtime-release.yml"
        def consumers(cut):
            return [p.name for p in MODULE.select_changes((deployed,), repo=self.repo, revision=cut)[1]]

        self.assertEqual(consumers(old), ["//services/runtime"])
        self.assertEqual(consumers(current), [])
        project = self.repo / "services/runtime/mise.toml"
        source = f'sources = ["../../{deployed}"]\noutputs = []\n'
        project.write_text(project.read_text() + source)
        self.assertEqual(consumers(self.snapshot()), ["//services/runtime"])

    def test_mise_sources_cannot_make_verification_fresh_by_default(self):
        project = self.repo / "services/runtime/mise.toml"
        project.write_text(project.read_text() + 'sources = ["../../outside/lock"]\n')
        with self.assertRaisesRegex(ValueError, "outputs"):
            MODULE.verification_projects(self.repo, self.snapshot())

    def test_unsupported_verification_sources_are_not_silently_skipped(self):
        project = self.repo / "services/runtime/mise.toml"
        for value in ('"../../input"', '[42]', '["../../../escape"]', '["/absolute"]',
                      '["!negated"]', '["{{config_root}}/a"]', '["../../input/**x"]'):
            with self.subTest(value=value):
                project.write_text('[tasks.verify]\nrun="exit 97"\noutputs=[]\nsources=' + value)
                with self.assertRaisesRegex(ValueError, "sources"):
                    MODULE.verification_projects(self.repo, self.snapshot())

    def test_discovery_does_not_require_a_move_manifest(self):
        mapping = self.repo / "docs/architecture/structure-r2-transition-r1.json"
        mapping.parent.mkdir(parents=True)
        for raw in ("{}", '{"mappings":[null]}', "invalid"):
            with self.subTest(raw=raw):
                mapping.write_text(raw)
                cut = self.snapshot()
                projects = MODULE.verification_projects(self.repo, cut)
                self.assertEqual([p.name for p in projects], ["//services/runtime"])
                paths = ("services/runtime/mise.toml",)
                if raw == "{}":
                    self.assertEqual(MODULE.select_changes(paths, repo=self.repo, revision=cut),
                                     (projects, projects))
                else:
                    with self.assertRaises(ValueError):
                        MODULE.select_changes(paths, repo=self.repo, revision=cut)

    def test_invalid_v2_regions_cannot_classify_a_path_or_hide_a_project(self):
        prefix = _MANIFEST_HEADER.replace("= 1", "= 2") + "[[source_regions]]\n"
        for row in ('paths = ["tools/"]', 'name = "x"', 'name = "x"\npaths = "tools/"',
                    'name = "x"\npaths = [0]', 'name = "x"\npaths = ["tools/"]\nexclude = "/"'):
            with self.subTest(row=row):
                self.policy.write_text(prefix + row + "\n")
                cut = self.snapshot()
                with self.assertRaisesRegex(ValueError, "source_regions"):
                    MODULE.select_changes(("tools/repo/owners.toml",), repo=self.repo, revision=cut)

    def test_removing_a_project_entry_cannot_strand_its_unchanged_sources(self):
        self.policy.write_bytes(MODULE_PATH.with_name("owners.toml").read_bytes())
        self.config.write_text(self.config.read_text().replace('"services/*"', '"services/*","tools/*"'))
        root = self.repo / "tools/probe"
        root.mkdir()
        file = root / "module.py"
        file.touch()
        for name in ("mise.toml", ".mise.toml", "mise-tasks/verify.sh"):
            entry = root / name
            entry.parent.mkdir(exist_ok=True)
            entry.write_text('[tasks.verify]\nrun = "false"\n' if name.endswith("toml") else "exit 97")
            entry.chmod(0o755)
            path = "tools/probe/" + name
            MODULE.select_changes((path,), repo=self.repo, revision=self.snapshot())
            entry.unlink()
            with self.assertRaisesRegex(ValueError, "tools/probe/module.py"):
                MODULE.select_changes((path,), repo=self.repo, revision=self.snapshot())
        file.unlink()
        self.assertEqual(MODULE.select_changes((path,), repo=self.repo, revision=self.snapshot())[1], ())

    def test_partition_cannot_disappear_with_the_mise_root_or_policy_file_type(self):
        self.policy.write_bytes(MODULE_PATH.with_name("owners.toml").read_bytes())
        gap = "tools/probe/mise.toml"
        target = self.repo / gap
        target.parent.mkdir(parents=True)
        target.write_text('[tasks.other]\nrun = "false"\n')
        valid_root = self.config.read_text()
        self.config.write_text("monorepo_root = false\n")
        disabled = self.snapshot()
        with self.assertRaisesRegex(ValueError, "UNASSIGNED"):
            MODULE.select_changes((gap,), repo=self.repo, revision=disabled)
        self.config.write_text(valid_root)
        enabled = self.snapshot()
        projects = MODULE.verification_projects(self.repo, enabled)
        with self.assertRaisesRegex(ValueError, "UNASSIGNED"):
            MODULE.select_changes((gap,), repo=self.repo, owners=projects)
        with self.assertRaisesRegex(ValueError, "Git project"):
            MODULE.select_changes(("services/runtime/mise.toml",), repo=self.repo,
                                  revision=enabled, owners=())
        self.policy.rename(self.policy.with_suffix(".copy"))
        self.policy.symlink_to("owners.copy")
        indirect = self.snapshot()
        with self.assertRaisesRegex(ValueError, "regular Git file"):
            MODULE.select_changes((gap,), repo=self.repo, revision=indirect)

    def test_explicit_workspace_discovery_needs_no_git_and_never_claims_a_commit(self):
        import os
        import shutil

        for name in ("affected_owners.py", "selector_source_contract.py", "ci_mise_source_witness.py"):
            shutil.copyfile(MODULE_PATH.with_name(name), self.policy.with_name(name))
        script = self.policy.with_name("affected_owners.py")
        project = self.repo / "services/runtime/mise.toml"
        project.write_text(
            '[tasks.verify]\nrun="touch forbidden"\n'
            '[tasks.queue]\nalias="ci:verify"\nrun="touch forbidden"\n'
            'sources=["../../shared/input"]\noutputs=[]\n'
        )
        task = self.repo / "services/extra/mise-tasks/verify"
        task.parent.mkdir(parents=True)
        task.write_text("#!/bin/sh\ntouch forbidden\n")
        task.chmod(0o755)
        revision = self.snapshot()
        expected = json.loads(subprocess.check_output(
            [sys.executable, "-ESB", str(script), "--all", "--head", revision]
        ))
        self.assertEqual(len(expected["owners"]), 2)

        def local(*args):
            return subprocess.run(
                [sys.executable, "-ESB", str(script), *args], cwd=self.repo,
                env={**os.environ, "PATH": ""}, text=True, capture_output=True,
            )

        # The Git file can exist even when its external object store is not visible.
        (self.repo / ".git").rename(self.repo / "hidden")
        (self.repo / ".git").write_text("gitdir: unavailable\n")
        result = local("--workspace", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "owners": expected["owners"], "changedPaths": [], "sourceCut": None,
            "projectRevision": None, "selectionBasis": "WORKSPACE_DECLARATIONS",
        })
        args = ("--workspace", "--changed-file", "shared/input")
        for fmt, value in (("names", "//services/runtime"), ("tasks", "//services/runtime:verify"),
                           ("queue-tasks", "//services/runtime:queue")):
            result = local(*args, "--format", fmt)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), [value])
        project.write_text(project.read_text().replace("shared/input", "shared/later"))
        self.assertEqual(json.loads(local(*args).stdout)["owners"], [])
        for flags in (("--all",), ("--workspace", "--all", "--head", revision),
                      ("--workspace", "--base", revision, "--head", revision)):
            result = local(*flags)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
        self.assertIn("--workspace", local("--all").stderr)
        self.assertFalse(list(self.repo.rglob("forbidden")))

    def test_workspace_rejects_indirect_and_ambiguous_declarations(self):
        project = self.repo / "services/runtime/mise.toml"
        other = project.with_name(".mise.toml")
        other.write_bytes(project.read_bytes())
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            MODULE.workspace_projects(self.repo)
        other.unlink()
        other.symlink_to("mise.toml")
        with self.assertRaisesRegex(ValueError, "nonregular"):
            MODULE.workspace_projects(self.repo)
        other.unlink()
        self.config.write_text(self.config.read_text().replace("services/*", "../escape/*"))
        with self.assertRaisesRegex(ValueError, "unsupported"):
            MODULE.workspace_projects(self.repo)

    def test_partition_cli_uses_git_presence_and_never_runs_a_project(self):
        import shutil

        for name in ("affected_owners.py", "selector_source_contract.py", "ci_mise_source_witness.py"):
            shutil.copyfile(MODULE_PATH.with_name(name), self.policy.with_name(name))
        mapping = self.repo / "docs/architecture/structure-r2-transition-r1.json"
        mapping.parent.mkdir(parents=True)
        mapping.write_text('{"mappings":[]}')
        self.policy.write_bytes(MODULE_PATH.with_name("owners.toml").read_bytes())
        self.config.write_text(self.config.read_text().replace('"services/*"', '"services/*","tools/*"'))
        base = self.snapshot()
        path = "tools/new/mise.toml"
        file = self.repo / path
        file.parent.mkdir()
        file.write_text('[tasks.utility]\nrun = "false"\n')
        gap = self.snapshot()

        def select(*args):
            return subprocess.run(
                [sys.executable, str(self.policy.with_name("affected_owners.py")), *args],
                capture_output=True, text=True, check=False,
            )

        def rejected(*args):
            proc = select(*args)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(proc.stdout)
            self.assertTrue(proc.stderr.startswith("{"), proc.stderr)
            self.assertEqual(json.loads(proc.stderr), {
                "kind": "ordivon.source-registration-gaps",
                "gaps": [{"path": path, "standing": "UNASSIGNED", "matches": []}],
            })

        file.write_text('[tasks.verify]\nrun = "exit 97"\nsources = ["../../shared/**"]\noutputs = []\n')
        rejected("--changed-file", path)
        valid = self.snapshot()
        rejected("--base", base, "--head", gap)
        chosen = select("--base", gap, "--head", valid)
        self.assertEqual(chosen.returncode, 0, chosen.stderr)
        self.assertEqual([x["task"] for x in json.loads(chosen.stdout)["owners"]],
                         ["//tools/new:verify"])
        file.unlink()
        removed = self.snapshot()
        self.assertEqual(json.loads(select("--base", valid, "--head", removed).stdout)["owners"], [])

        # One read-only CLI, three distinct claims. Pin project declarations
        # independently of whether Git or a caller supplied the changed paths.
        for options, basis in [
            (("--all",), "ALL_OWNERS"),
            (("--changed-file", path), "CALLER_DECLARED_PATHS"),
            (("--base", gap), "GIT_COMMIT_RANGE"),
        ]:
            proc = select(*options, "--head", valid)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertEqual(result["selectionBasis"], basis)
            self.assertEqual(result["projectRevision"], valid)
            self.assertEqual(result["sourceCut"] is None, basis != "GIT_COMMIT_RANGE")
            owner = next(o for o in result["owners"] if o["name"] == "//tools/new")
            self.assertEqual(owner["taskSource"], path)
            self.assertEqual(owner["queueTaskSource"], path)
            self.assertEqual(owner["selectionInputs"], ["shared/**"])
        self.assertEqual(json.loads(select("--all").stdout)["projectRevision"], removed)
        match = select("--changed-file", "shared/a/b.py", "--head", valid, "--format", "tasks")
        self.assertEqual(match.stdout.splitlines(), ["//tools/new:verify"])
        for options in [
            ("--all", "--changed-file", path), ("--all", "--base", gap, "--head", valid),
            ("--changed-file", path, "--base", gap), ("--all", "--head", "missing"),
            ("--changed-file", path, "--head", "missing"), ("--all", "--head", ""),
            ("--changed-file", ""), ("--base", gap), ("--head", valid),
        ]:
            failed = select(*options)
            self.assertNotEqual(failed.returncode, 0, options)
            self.assertFalse(failed.stdout)
            self.assertNotIn("Traceback", failed.stderr)
        # A nested source export cannot borrow an enclosing checkout's HEAD.
        export = self.repo / "export/tools/repo"
        shutil.copytree(self.policy.parent, export)
        proc = subprocess.run(
            [sys.executable, str(export / "affected_owners.py"), "--all", "--head", valid],
            capture_output=True, text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(proc.stdout)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git("init", "-q")
        _seed_runtime_project(self.repo)
        self.config = self.repo / "mise.toml"
        self.policy = self.repo / "tools/repo/owners.toml"
        self.policy.parent.mkdir(parents=True)

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.repo), "-c", "user.name=Test", "-c",
             "user.email=test@example.invalid", *args], text=True,
        ).strip()

    def snapshot(self):
        self.git("add", ".")
        self.git("commit", "-qm", "roles")
        return self.git("rev-parse", "HEAD")

    def test_committed_local_roles_survive_removed_renamed_and_swapped_shortcuts(self):
        verify = '[tasks.verify]\nrun="false"\n'
        queue = '[tasks.queue]\nrun="false"\n'
        ci = '[tasks.ci]\nrun="false"\n'
        mark = 'alias="ci:verify"\n'
        for name, body in {
            "split": verify, "portable": verify + ci + mark,
            "only": ci + mark, "private": verify + queue + ci,
            "utility": queue, "local": ci,
        }.items():
            directory = self.repo / "services" / name
            directory.mkdir()
            (directory / "mise.toml").write_text(body)
        (self.repo / "services/split/.mise.toml").write_text(queue + 'alias=["local", "ci:verify"]\n')
        bare = self.snapshot()
        root = self.config.read_text()
        self.policy.write_text(_MANIFEST_HEADER.replace("= 1", "= 2"))
        shortcuts = (
            '[tasks."a:verify"]\ndepends=["//services/split:verify"]\n'
            '[tasks."a:queue"]\ndepends=["//services/split:queue"]\n'
            '[tasks."b:ci"]\ndepends=["//services/local:ci"]\n'
        )
        self.config.write_text(root + shortcuts)
        current = self.snapshot()
        self.config.write_text(root + shortcuts.replace("a:", "other:").replace("/split:", "/private:"))
        swapped = self.snapshot()
        self.policy.write_text(_MANIFEST_HEADER)
        legacy = self.snapshot()

        def routes(cut):
            return {p.name: (p.task, p.queue_task) for p in MODULE.verification_projects(self.repo, cut)}

        expected = {
            "//services/" + name: ("//services/" + name + ":" + task, "//services/" + name + ":" + selected)
            for name, task, selected in (
                ("runtime", "verify", "verify"), ("private", "verify", "verify"),
                ("split", "verify", "queue"), ("portable", "ci", "ci"), ("only", "ci", "ci"),
            )
        }
        for cut in (bare, current, swapped):
            with self.subTest(cut=cut):
                self.assertEqual(routes(cut), expected)
                split, = (p for p in MODULE.verification_projects(self.repo, cut) if p.name == "//services/split")
                self.assertEqual(split.task_source, "services/split/mise.toml")
                self.assertEqual(split.queue_source, "services/split/.mise.toml")
        previous = routes(legacy)
        self.assertEqual(previous["//services/private"][1], "//services/private:queue")
        self.assertEqual(previous["//services/split"][1], "//services/split:verify")
        self.assertIn("//services/local", previous)
        self.assertNotIn("//services/only", previous)

    def test_ambiguous_or_unbound_local_alias_never_selects_a_fallback(self):
        verify = '[tasks.verify]\nrun="false"\n'
        queue = '[tasks.queue]\nrun="false"\n'
        mark = 'alias="ci:verify"\n'
        path = self.repo / "services/runtime/mise.toml"
        for body in (
            verify + mark, verify + '[tasks.other]\nrun="false"\n' + mark, queue + mark,
            verify + queue + 'alias=["ci:verify", "ci:verify"]\n',
            verify + queue + mark + '[tasks.ci]\nrun="false"\n' + mark,
            verify + queue + mark + '[tasks."ci:verify"]\nrun="false"\n',
        ):
            path.write_text(body)
            cut = self.snapshot()
            path.write_text(verify)
            with self.subTest(body=body), self.assertRaises(ValueError):
                MODULE.verification_projects(self.repo, cut)


class AffectedOwnersTests(unittest.TestCase):
    def names(self, *paths: str) -> list[str]:
        return [owner.name for owner in MODULE.owners_for_paths(paths)]

    def tasks(self, *paths: str) -> list[str]:
        return [owner.task for owner in MODULE.owners_for_paths(paths)]

    def queue_tasks(self, *paths: str) -> list[str]:
        return [owner.queue_task for owner in MODULE.owners_for_paths(paths)]

    def test_project_verify_is_selected_from_the_requested_git_tree(self) -> None:
        import shutil

        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            registry = repo / "tools/repo"
            registry.mkdir(parents=True)
            for file in ("affected_owners.py", "selector_source_contract.py",
                         "ci_mise_source_witness.py"):
                shutil.copyfile(MODULE_PATH.with_name(file), registry / file)
            # A historical row may describe a former route but cannot select it.
            manifest = registry / "owners.toml"
            manifest.write_text(
                'schema_version = 1\ntruth_role = "repository-mechanics-only-not-domain-authority"\n'
                '[[owners]]\nname = "legacy"\nroot = "apps/legacy/"\n'
                'verify_task = "legacy:verify"\nqueue_verify_task = "legacy:queue"\n'
                '[[source_regions]]\nname = "fixture"\npaths = ["apps/fixture/"]\n',
                encoding="utf-8",
            )
            mapping = repo / "docs/architecture/structure-r2-transition-r1.json"
            mapping.parent.mkdir(parents=True)
            mapping.write_text('{"mappings":[]}', encoding="utf-8")

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", folder, "-c", "user.name=Test", "-c",
                     "user.email=test@example.invalid", *args], text=True,
                ).strip()

            def select(*args: str) -> list[str]:
                return subprocess.check_output(
                    [sys.executable, str(registry / MODULE_PATH.name), "--format", "queue-tasks", *args],
                    text=True,
                ).splitlines()

            git("init", "-q")
            (repo / "mise.toml").write_text(
                'monorepo_root = true\n[monorepo]\nconfig_roots = [\n'
                '  "apps/*", "packages/*", "tools/*", "catalogs/*", "studies/experimental-episodes/*",\n'
                '  "libs/product/suite", "single",\n]\n',
                encoding="utf-8",
            )
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            roots = [
                "apps/demo", "catalogs/sample", "libs/product/suite", "packages/demo", "single",
                "studies/experimental-episodes/demo", "tools/example",
            ]
            for project in roots:
                (repo / project).mkdir(parents=True)
                (repo / project / "mise.toml").write_text('[tasks.verify]\nrun = "true"\n')
            git("add", *roots)
            git("commit", "-qm", "local verify")
            head = git("rev-parse", "HEAD")
            tasks = [f"//{project}:verify" for project in roots]
            self.assertEqual(select("--base", base, "--head", head), tasks)
            for project, task in zip(roots, tasks, strict=True):
                self.assertEqual(select("--changed-file", project + "/src/lib.rs"), [task])
            self.assertEqual(select("--all"), tasks)
            # Worktree and newer trees must not change an earlier selection.
            for project in ("packages/demo", "tools/formal", "apps/legacy", "apps/fixture",
                            "packages/deep/nested",
                            "services/outside", "packages/no#alias", "packages/a b"):
                (repo / project).mkdir(parents=True, exist_ok=True)
                (repo / project / "mise.toml").write_text('[tasks.verify]\nrun = "true"\n')
            (repo / "apps/demo/mise.toml").write_text('[tasks.lint]\nalias = "verify"\nrun = "true"\n')
            for key, body in enumerate(('tasks = "no-verify"', 'tasks = ["verify"]',
                                        '[tasks]\nverify = false')):
                project = repo / "apps" / f"bad-{key}"
                project.mkdir()
                (project / "mise.toml").write_text(body)
            (repo / "packages/link").mkdir()
            (repo / "packages/link/mise.toml").symlink_to("../demo/mise.toml")
            self.assertEqual(select("--all"), tasks)
            git("add", "apps", "tools/formal", "services", "packages")
            git("commit", "-qm", "alias and non-projects")
            self.assertEqual(select("--base", base, "--head", head), tasks)
            self.assertEqual(select("--all"), ["//apps/legacy:verify"] + tasks[1:])
            self.assertEqual(select("--changed-file", "apps/legacy/mise.toml"), ["//apps/legacy:verify"])
            with self.assertRaisesRegex(ValueError, "unregistered"):
                MODULE.require_registered_execution_paths(
                    ["apps/demo/old"],
                    owners=MODULE.verification_projects(repo, owners=MODULE.load_owners(manifest)),
                )

    def test_v1_native_task_sources_are_independent_per_role_and_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", tmp, "-c", "user.name=Test", "-c",
                     "user.email=test@example.invalid", *args], text=True,
                ).strip()

            def commit() -> str:
                git("add", "--force", ".")
                git("commit", "-qm", "fixture")
                return git("rev-parse", "HEAD")

            def source(path: str, text: str = "#!/bin/sh\nexit 99\n") -> Path:
                file = repo / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text)
                if "/mise-tasks/" in path:
                    file.chmod(0o755)
                return file

            git("init", "-q")
            git("config", "core.filemode", "true")
            source("tools/repo/owners.toml", _MANIFEST_HEADER)
            source("mise.toml", 'monorepo_root=true\n[monorepo]\nconfig_roots=["packages/*"]\n'
                   '[tasks."a:verify"]\ndepends=["//packages/a:verify"]\n'
                   '[tasks."a:queue"]\ndepends=["//packages/a:queue"]\n'
                   '[tasks."b:ci"]\ndepends=["//packages/b:ci"]\n')
            declaration = '[tasks.verify]\nrun = "exit 97"\n'
            source("packages/a/.mise.toml", declaration)
            source("packages/a/mise-tasks/queue")
            source("packages/b/mise-tasks/ci")
            source("packages/c/mise-tasks/verify")
            source("packages/d/mise-tasks/verify").chmod(0o644)
            source("packages/e/mise-tasks/queue")
            (repo / "packages/f/mise-tasks").mkdir(parents=True)
            (repo / "packages/f/mise-tasks/verify").symlink_to("../../c/mise-tasks/verify")
            source("packages/g/mise.toml", declaration)
            source("packages/g/mise-tasks/verify").chmod(0o644)
            source("outside/x/mise-tasks/verify")
            source("packages/h/mise-tasks/verify.sh")
            source("packages/i/mise-tasks/verify.sh.py")
            cut = commit()
            rows = MODULE.verification_projects(repo, cut)
            self.assertEqual([p.root for p in rows], [f"packages/{k}/" for k in "abcgh"])
            self.assertEqual([(p.task_source, p.queue_source) for p in rows], [
                ("packages/a/.mise.toml", "packages/a/mise-tasks/queue"),
                ("packages/b/mise-tasks/ci",) * 2,
                ("packages/c/mise-tasks/verify",) * 2,
                ("packages/g/mise.toml",) * 2,
                ("packages/h/mise-tasks/verify.sh",) * 2,
            ])
            self.assertEqual(rows[0].queue_task, "//packages/a:queue")
            self.assertEqual(rows[1].task, "//packages/b:ci")
            conflict = "ambiguous.*packages/a.*verify"
            file = source("packages/a/mise-tasks/verify")
            duplicate = commit()
            file.unlink()
            source("packages/a/mise.toml", declaration)
            for rev in (duplicate, commit()):
                with self.assertRaisesRegex(ValueError, conflict):
                    MODULE.verification_projects(repo, rev)
            self.assertEqual([p.task_source for p in MODULE.verification_projects(repo, cut)],
                             [p.task_source for p in rows])

    def test_declared_owner_selection_and_composition_matrix(self) -> None:
        import itertools

        # The source inventory and the queue must agree on every effective
        # project, including when the historical owners list is empty.
        repo = MODULE_PATH.resolve().parents[2]
        policy = tomllib.loads(MODULE.MANIFEST_PATH.read_text(encoding="utf-8"))
        rows = MODULE.verification_manifest(repo, "HEAD", policy)["owners"]
        projects = MODULE.verification_projects(repo)
        self.assertTrue(rows)
        paths = [row["root"] + "README.md" for row in rows]
        expected = [(row["name"], row["verify_task"],
                     row.get("queue_verify_task", row["verify_task"])) for row in rows]
        def projection(*indices):
            return [(o.name, o.task, o.queue_task)
                    for o in MODULE.owners_for_paths([paths[i] for i in indices], owners=projects)]
        for i, value in enumerate(expected):
            with self.subTest(owner=value[0]):
                self.assertEqual(projection(i), [value])
        for i, j in itertools.product(range(len(rows)), repeat=2):
            with self.subTest(pair=(i, j)):
                self.assertEqual(projection(i, j), [expected[k] for k in sorted({i, j})])
        self.assertEqual(projection(*reversed(range(len(rows)))), expected)

    def test_native_projects_select_their_own_verifier_and_queue_task(self) -> None:
        for root, relative in (
            ("apps/web", "src/app.ts"),
            ("capabilities/distribution", "mise.toml"),
            ("capabilities/media", "src/ordivon_studio/agent_surface.py"),
            ("domains/finance", "mise.toml"),
            ("domains/game", "mise.toml"),
            ("extensions/chatgpt-skills-mcp", "mise.toml"),
            ("packages/composition", "mise.toml"),
            ("packages/data", "mise.toml"),
            ("services/runtime", "mise.toml"),
            ("platform/security", "README.md"),
        ):
            with self.subTest(root=root):
                path = f"{root}/{relative}"
                self.assertEqual(self.names(path), [f"//{root}"])
                self.assertEqual(self.tasks(path), [f"//{root}:verify"])
                self.assertEqual(self.queue_tasks(path), [f"//{root}:verify"])

    def test_workstation_does_not_route_ci_to_host_verification(self) -> None:
        workstation, = MODULE.owners_for_paths(["platform/workstation/mise.toml"])
        self.assertEqual(workstation.delegated_by, "workstation:ci")
        self.assertEqual(workstation.task, "//platform/workstation:ci")
        self.assertEqual(workstation.queue_task, "//platform/workstation:ci")
        self.assertNotIn(
            "//platform/workstation:verify",
            [o.queue_task for o in MODULE.verification_projects()],
        )

    def test_native_identity_survives_label_reuse_and_preserves_deployed_moves(self) -> None:
        from dataclasses import replace

        projects = MODULE.verification_projects()
        self.assertEqual([p.name for p in projects], ["//" + p.root.rstrip("/") for p in projects])
        for former, root in (
            ("meta/next/plugins/ordivon-control-plane/", "extensions/ordivon-control-plane/"),
            ("meta/next/experiments/chaoxing-autosign-mvp/", "apps/chaoxing-autosign/"),
        ):
            current, = (p for p in projects if p.root == root)
            replacement = replace(current, task="renamed:verify", queue_task="renamed:verify")
            other = replace(current, name="//apps/reuser", root="apps/reuser/")
            for expected, candidates in ((current, projects), (replacement, (other, replacement))):
                with self.subTest(root=root, task=expected.task):
                    self.assertEqual(
                        MODULE.owners_for_paths([former + "deleted.py"], owners=candidates),
                        (expected,),
                    )
                    self.assertEqual(MODULE.owners_for_paths([root + "new.py"], owners=candidates), (expected,))
                    self.assertFalse(MODULE.owners_for_paths([former[:-1] + "-other/deleted.py"], owners=candidates))

    def test_deployed_single_file_routes_only_to_its_recorded_project(self) -> None:
        from unittest.mock import patch

        former = "meta/next/tests/test_chaoxing_autosign_mvp.py"
        name = "//apps/chaoxing-autosign"
        self.assertEqual(self.names(former), [name])
        for neighbor in (former + ".bak", former + "/nested", former[:-3] + "_other.py"):
            self.assertFalse(self.names(neighbor))

        with tempfile.TemporaryDirectory() as folder, patch.object(
            MODULE, "MANIFEST_PATH", Path(folder) / "tools/repo/owners.toml"
        ):
            repo = Path(folder)
            manifest = repo / "docs/architecture/structure-r2-transition-r1.json"
            manifest.parent.mkdir(parents=True)
            project = MODULE.Owner("//apps/p", "apps/p/", "edge:verify", "edge:verify")
            old, new = "services/retired/test.py", "apps/p/tests/check.py"
            row = {"mode": "move", "standing": "DEPLOYED", "sourcePaths": [old],
                   "targetPaths": [new], "owner": project.name, "verifyTasks": ["repo:ci"]}

            def selected(**changes):
                manifest.write_text(json.dumps({"mappings": [{**row, **changes}]}))
                return MODULE.owners_for_paths([old], owners=(project,))

            self.assertFalse(selected())
            (repo / new).parent.mkdir(parents=True)
            (repo / new).touch()
            self.assertEqual(selected(), (project,))
            MODULE.require_registered_execution_paths([old], owners=(project,))
            with self.assertRaisesRegex(ValueError, "unregistered owner path"):
                MODULE.require_registered_execution_paths([old + ".bak"], owners=(project,))
            for changed in (dict(owner="edge"), dict(owner="//apps/q"), dict(standing="PLANNED"),
                            dict(targetPaths=["apps/q/test.py"]), dict(sourcePaths=[old + "/"])):
                self.assertFalse(selected(**changed))
            (repo / old).parent.mkdir(parents=True)
            (repo / old).touch()
            self.assertFalse(selected())

    def test_root_task_directories_are_qualified_from_one_git_tree(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            policy = repo / "tools/repo/owners.toml"
            policy.parent.mkdir(parents=True)
            policy.write_text(_MANIFEST_HEADER + 'owners = []\n[[source_regions]]\npaths = ["services/data/"]\n')
            for directory in ("services/one", "services/two", "services/data", "services/group/nested",
                              "apps/unconfigured", "tools/other"):
                path = repo / directory
                path.mkdir(parents=True)
                (path / "source").touch()
            (repo / "services/link").symlink_to("one", target_is_directory=True)
            config = repo / "mise.toml"
            header = 'monorepo_root = true\n[monorepo]\nconfig_roots = ["services/*", "tools/*"]\n'
            task = '[tasks."one:verify"]\ndir = "services/one"\nrun = "exit 97"\n'

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", folder, "-c", "user.name=Test", "-c",
                     "user.email=test@example.invalid", *args], text=True,
                ).strip()

            def commit(body: str) -> str:
                config.write_text(header + body)
                git("add", ".")
                git("commit", "-qm", "root task")
                return git("rev-parse", "HEAD")

            git("init", "-q")
            original = commit(task)
            one = MODULE.Owner("//services/one", "services/one/", "one:verify", "one:verify")
            two = MODULE.Owner("//services/two", "services/two/", "one:verify", "one:verify")
            newer = commit(task.replace("services/one", "services/two"))
            config.write_text(header)
            self.assertEqual(MODULE.verification_projects(repo, original, owners=()), (one,))
            self.assertEqual(MODULE.verification_projects(repo, newer, owners=()), (two,))
            self.assertEqual(MODULE.verification_projects(repo, original, owners=(one,)), (one,))
            historical = MODULE.Owner("one", "services/one/", "one:verify", "one:verify")
            self.assertEqual(MODULE.verification_projects(repo, original, owners=(historical,)), (historical,))
            reused = commit(task.replace("one:verify", "renamed:verify") + task.replace("services/one", "services/two"))
            actual = MODULE.verification_projects(repo, reused)
            self.assertEqual([(p.name, p.task) for p in actual], [
                ("//services/one", "renamed:verify"), ("//services/two", "one:verify"),
            ])
            self.assertEqual(MODULE.verification_projects(repo, original), (one,))
            configured = commit(task.replace("services/one", "tools/other"))
            self.assertEqual([o.root for o in MODULE.verification_projects(repo, configured)], ["tools/other/"])
            for wrong in ("services/missing", "services/link", "services/one/", "services/*", "services/data",
                          "services/group/nested", "services/one/../two", "apps/unconfigured",
                          "/services/one", ["services/one"], False):
                with self.subTest(wrong=wrong):
                    cut = commit(task.replace('"services/one"', json.dumps(wrong)))
                    self.assertEqual(MODULE.verification_projects(repo, cut, owners=()), ())
            reserved = commit(task.replace("one:verify", "formal:verify"))
            with self.assertRaisesRegex(ValueError, "reserved.*formal:verify"):
                MODULE.verification_projects(repo, reserved)
            duplicate = commit(task + task.replace("one:verify", "other:verify"))
            with self.assertRaisesRegex(ValueError, "duplicate root"):
                MODULE.verification_projects(repo, duplicate, owners=())
            (repo / "services/one/mise.toml").write_text('[tasks.verify]\nrun = "exit 97"\n')
            overlap = commit(task)
            with self.assertRaisesRegex(ValueError, "conflicting project"):
                MODULE.verification_manifest(repo, overlap, {})
            standalone = commit("")
            self.assertEqual([o.task for o in MODULE.verification_projects(repo, standalone, owners=())],
                             ["//services/one:verify"])

    def test_delegate_description_cannot_mask_invalid_metadata_or_behavior(self) -> None:
        target = "//services/probe:queue"
        described = {"depends": [target], "description": "Portable queue"}
        for extra in (
            {"description": False}, {"description": ["queue"]}, {"description": {}},
            {"run": "false"}, {"depends_post": ["cleanup"]}, {"env": {"MODE": "other"}},
            {"depends": [target, "other"]}, {"unknown": "value"},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(MODULE.root_delegates({"probe:queue": {**described, **extra}}), {})
        self.assertEqual(MODULE.root_delegates({
            "probe:queue": described, "copy:queue": {"depends": [target]},
        }), {})

    def test_v1_git_delegates_select_only_exact_compatible_roles(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            policy = repo / "tools/repo/owners.toml"
            policy.parent.mkdir(parents=True)
            policy.write_text(
                _MANIFEST_HEADER + '[[source_regions]]\npaths = ["catalogs/content/", "tools/formal/", "tools/repo/", '
                '"libs/parent/docs/", "libs/region/", "LICENSE"]\n'
            )
            header = (
                'monorepo_root = true\n[monorepo]\n'
                'config_roots = ["services/*", "catalogs/public", "catalogs/content", '
                '"studies/experimental-episodes/*", "tools/*", "services/group/*", "libs/*", '
                '"libs/team/leaf", "libs/region/child", "bad parent/*", "unsafe...parent/*", "/*"]\n'
            )
            config = repo / "mise.toml"

            def commit(body: str) -> str:
                config.write_text(header + body)
                for args in (("add", "."), ("commit", "-qm", "routes"), ("rev-parse", "HEAD")):
                    cut = subprocess.check_output(
                        ["git", "-C", folder, "-c", "user.name=Test", "-c",
                         "user.email=test@example.invalid", *args], text=True,
                    ).strip()
                return cut

            subprocess.run(["git", "init", "-q", folder], check=True)
            for root, roles in (
                ("services/local", "verify queue ci"), ("services/split", "verify queue"),
                ("services/both", "verify ci"), ("services/only", "ci"),
                ("catalogs/public", "verify"), ("catalogs/content", "verify"),
                ("catalogs/other", "verify"),
                ("studies/experimental-episodes/sample", "verify"),
                ("services/group/nested", "verify"), ("tools/other", "verify"),
                ("tools/formal", "verify"), ("tools/repo", "verify"), ("tools/utility", "lint"),
                ("libs/demo", "verify ci queue"), ("libs/special", "ci queue"),
                ("libs/team/leaf", "verify"), ("libs/team/sibling", "verify"),
                ("libs/parent", "verify"), ("libs/region/child", "verify"),
                ("bad parent/child", "verify"), ("unsafe...parent/child", "verify"),
                ("libs/.config", "verify"), ("libs/.hidden", "verify"), ("LICENSE-tools", "verify"),
            ):
                project = repo / root
                project.mkdir(parents=True, exist_ok=True)
                (project / "mise.toml").write_text(
                    "".join(f'[tasks.{role}]\nrun = "exit 97"\n' for role in roles.split())
                )
            body = "".join(
                f'[tasks."{prefix}:{role}"]\ndepends = ["//{root}:{role}"]\n'
                for prefix, root, roles in (
                    ("a", "services/split", "verify queue"), ("b", "services/both", "verify ci"),
                    ("c", "services/only", "ci"), ("d", "catalogs/public", "verify"),
                    ("e", "studies/experimental-episodes/sample", "verify"),
                    ("f", "catalogs/content", "verify"), ("g", "tools/other", "verify"),
                    ("h", "catalogs/other", "verify"),
                )
                for role in roles.split()
            )
            expected = {
                "services/local": ("verify", "verify"), "services/split": ("verify", "queue"),
                "services/both": ("ci", "ci"), "services/only": ("ci", "ci"),
                "catalogs/public": ("verify", "verify"), "tools/other": ("verify", "verify"),
                "studies/experimental-episodes/sample": ("verify", "verify"),
                "services/group/nested": ("verify", "verify"),
                "libs/demo": ("verify", "verify"), "libs/team/leaf": ("verify", "verify"),
                "libs/.hidden": ("verify", "verify"),
            }

            def check(cut: str, wanted: dict[str, tuple[str, str]]) -> None:
                projects = MODULE.verification_projects(repo, cut, owners=())
                expected_rows = [
                    (f"//{root}", root + "/", f"//{root}:{task}", f"//{root}:{queue}")
                    for root, (task, queue) in sorted(wanted.items())
                ]
                self.assertEqual([(o.name, o.root, o.task, o.queue_task) for o in projects], expected_rows)
                rows = MODULE.verification_manifest(repo, cut, {})["owners"]
                self.assertEqual([(r["name"], r["root"], r["verify_task"],
                                   r.get("queue_verify_task", r["verify_task"])) for r in rows], expected_rows)

            good = commit(body)
            check(good, expected)
            described = body.replace("depends =", 'description = "Native task"\ndepends =')
            check(commit(described), expected)
            self.assertEqual(MODULE.root_delegates(tomllib.loads(described)["tasks"]),
                             MODULE.root_delegates(tomllib.loads(body)["tasks"]))
            local = body + '[tasks."local:verify"]\ndepends = ["//services/local:verify"]\n'
            check(commit(local), expected)
            for root, bad in (
                ("services/split", body.replace("a:queue", "wrong:queue")),
                ("services/split", body.replace("//services/split:queue", "//services/missing:queue")),
                ("services/split", body + '[tasks."extra:queue"]\ndepends = ["//services/split:queue"]\n'),
                ("services/split", body.replace('[tasks."a:queue"]', '[tasks."a:queue"]\nrun = "false"')),
                ("services/both", body.replace("b:ci", "b:other")),
                ("services/both", body.replace("b:ci", "wrong:ci")),
                ("services/only", body + '[tasks."c:verify"]\ndepends = ["//services/other:verify"]\n'),
                ("services/local", local + '[tasks."local:ci"]\ndepends = ["//services/local:ci"]\n'
                 '[tasks."local:queue"]\ndepends = ["//services/local:queue"]\n'),
            ):
                with self.subTest(root=root, delta=set(bad.splitlines()) - set(body.splitlines())):
                    cut = commit(bad)
                    config.write_text(header + body)
                    check(cut, {k: v for k, v in expected.items() if k != root})
            # A mislabeled shortcut cannot impersonate a historical route
            # or remove the independently callable project verification.
            for role in ("queue", "ci"):
                with self.subTest(role=role):
                    bad = body.replace("d:verify", f"d:{role}")
                    cut = commit(bad)
                    check(cut, expected)
                    delegates = MODULE.root_delegates(tomllib.loads(bad)["tasks"])
                    self.assertNotIn(f"d:{role}", delegates)
                    public, = (o for o in MODULE.verification_projects(repo, cut)
                               if o.root == "catalogs/public/")
                    self.assertIsNone(public.delegated_by)
            absent = commit("")
            # The root enables project discovery. Delegates only opt in to
            # alternate queue/CI roles; removing them leaves bare verify tasks.
            check(absent, {root: ("verify", "verify") for root in expected if root != "services/only"})
            header = header.replace('"/*"', '"*"')
            check(commit(body), {**expected, "LICENSE-tools": ("verify", "verify")})
            check(good, expected)
            MODULE.require_registered_execution_paths(["catalogs/other/doc", "studies/other/doc"], owners=())

    def test_existing_consumer_task_contract_matrix(self) -> None:
        for path, task, queue in (
            ("catalogs/authorities/README.md", "//catalogs/authorities:verify", "//catalogs/authorities:verify"),
            ("studies/experimental-episodes/episode-store/mise.toml",
             "//studies/experimental-episodes/episode-store:verify", None),
            ("services/host/README.md", "//services/host:verify", "//services/host:queue"),
            ("services/harness/README.md", "//services/harness:verify", "//services/harness:queue"),
            ("services/gateway/src/ordivon_gateway/service.py", "gateway:verify", "gateway:verify"),
            ("capabilities/artifact/README.md", "//capabilities/artifact:verify", "//capabilities/artifact:queue"),
            ("extensions/ordivon-control-plane/plugin.json", "control-plugin:verify", None),
            ("capabilities/preservation/SOURCE_BOUNDARY.json", "preservation:verify", None),
            ("platform/network/config/sing-box/direct.json", "//platform/network:ci", None),
            ("platform/workstation/tests/test_service_profiles.py", "//platform/workstation:ci", None),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.tasks(path), [task])
                self.assertEqual(self.queue_tasks(path), [queue or task])
        self.assertEqual(self.names("extensions/chatgpt-skills-mcp/src/ordivon_skills/catalog.py"), ["//extensions/chatgpt-skills-mcp"])
        self.assertEqual(self.names("domains/game/package.json",
                                    "services/runtime/crates/ordivon-runtime-core/src/lib.rs",
                                    "services/host/src/ordivon_host/api.py"), ["//domains/game", "//services/host", "//services/runtime"])

    def test_cross_cutting_contract_matrix(self) -> None:
        expected = [owner.name for owner in MODULE.verification_projects()]
        for path in ("mise.toml", ".github/workflows/ci.yml", "tools/repo/owners.toml",
                     "tools/repo/affected_owners.py", "tools/repo/dependency_contracts.toml",
                     "tools/repo/check_owner_boundaries.py"):
            with self.subTest(path=path):
                self.assertEqual(self.names(path), expected)

    def test_project_agent_skill_changes_select_existing_skills_consumer(self) -> None:
        # Real Skills test reads this canonical project Skill, not just extensions/chatgpt-skills-mcp source.
        source = ".agents/skills/recursive-lego-calculus/SKILL.md"
        self.assertEqual(self.names(source), ["//extensions/chatgpt-skills-mcp"])
        self.assertEqual(self.queue_tasks(source), ["//extensions/chatgpt-skills-mcp:verify"])
        self.assertEqual(
            self.names(".agents/skills/recursive-lego-calculus/references/formal-model.md"),
            ["//extensions/chatgpt-skills-mcp"],
        )
        self.assertEqual(self.names("docs/agent-skills-example.md"), [])

    def test_relocated_knowledge_selects_existing_next_consumer(self) -> None:
        self.assertEqual(
            self.names("catalogs/knowledge/lessons/temporal-durable-execution-kernel.md"),
            ["//packages/composition"],
        )
        self.assertEqual(
            self.queue_tasks("catalogs/knowledge/graphs/ordivon-agent-birth-r1.json"),
            ["//packages/composition:verify"],
        )
        self.assertEqual(self.names("catalogs/unknown.md"), [])

    def test_runtime_release_workflow_selects_actual_runtime_verifier(self) -> None:
        # Tagged release workflow builds Runtime binary, SBOM and attestations.
        source = ".github/workflows/runtime-release.yml"
        self.assertEqual(self.names(source), ["//services/runtime"])
        self.assertEqual(self.queue_tasks(source), ["//services/runtime:verify"])
        self.assertEqual(self.names(".github/workflows/release-notes-example.yml"), [])

    def test_root_mise_formal_task_contract_change_requires_formal_verifier(self) -> None:
        # Root mise.toml defines formal:verify itself. A change to the task
        # wiring invalidates the proof-invocation contract even if proof
        # source files have not changed.
        self.assertTrue(MODULE.requires_core_formal_verification(["mise.toml"]))
        self.assertFalse(MODULE.requires_core_formal_verification(["docs/mise.toml"]))

    def test_core_formal_source_requires_real_proof_task_without_new_owner(self) -> None:
        verify = MODULE.requires_core_formal_verification
        self.assertTrue(verify(("tools/formal/Proof.rs",)))
        self.assertTrue(verify(("tools/formal/RecursiveLegoRefinement.lean",)))
        self.assertTrue(verify(("apps/web/README.md", "tools/formal/verify.py")))
        self.assertFalse(verify(("tools/formalized/Proof.rs",)))
        self.assertFalse(verify(("tools/repo/check_architecture_docs.py",)))
        self.assertTrue(verify(("capabilities/media/formal/MediaNativeProcessingAdmission.lean",)))
        self.assertTrue(verify(("capabilities/media/src/ordivon_studio/agent_processing.py",)))
        self.assertTrue(verify(("capabilities/media/src/ordivon_studio/creative_index_library.py",)))
        self.assertTrue(verify(("capabilities/media/tests/test_creative_index.py",)))
        self.assertFalse(verify(("capabilities/media/docs/human-guide.md",)))
        with self.assertRaisesRegex(ValueError, "noncanonical"):
            verify(("tools/formal/../other.py",))
        self.assertEqual(
            self.queue_tasks("tools/formal/RecursiveLegoRefinement.lean"), []
        )

    def test_harness_timeout_proof_input_selects_existing_formal_task(self) -> None:
        # The native Formal source readset consumes this exact Harness adapter.
        # A Harness-only change must invalidate the proof task as well.
        source = "services/harness/src/ordivon_harness/plugin_gateway_effect.py"
        self.assertEqual(self.names(source), ["//services/harness"])
        self.assertTrue(MODULE.requires_core_formal_verification((source,)))
        self.assertFalse(MODULE.requires_core_formal_verification((
            "services/harness/README.md",
        )))

    def test_chaoxing_uses_canonical_name_and_retains_the_mise_alias(self) -> None:
        project, = MODULE.owners_for_paths(["apps/chaoxing-autosign/chaoxing_mvp/ledger.py"])
        task = "chaoxing-autosign:verify"
        self.assertEqual((project.name, project.task, project.queue_task), ("//apps/chaoxing-autosign", task, task))
        root = tomllib.loads(subprocess.check_output(
            ["git", "--no-replace-objects", "show", "HEAD:mise.toml"],
            cwd=MODULE.SOURCE_REPO_ROOT, text=True,
        ))["tasks"]
        self.assertEqual(root[task]["alias"], "chaoxing:verify")
        self.assertNotIn("mise run " + task, root["repo:ci"]["run"])
        self.assertNotIn("mise run chaoxing:verify", root["repo:ci"]["run"])
        MODULE.require_registered_execution_paths(
            ["apps/chaoxing-autosign/chaoxing_mvp/ledger.py"]
        )
        with self.assertRaisesRegex(ValueError, "unregistered owner path"):
            MODULE.require_registered_execution_paths(["apps/unregistered/unclaimed.py"])

    def test_root_verifiers_read_exact_external_inputs_even_on_removal(self) -> None:
        plugin = "tools/repo/agent_plugin/"
        for file in ("test_materialize.py", "materialize.py", "source.py"):
            with self.subTest(file=file):
                self.assertEqual(self.queue_tasks(plugin + file), ["control-plugin:verify"])
        for other in ("test_source.py", "test_materialize_other.py", "README.md",
                      "source.py.bak", "notes/materialize.py"):
            with self.subTest(other=other):
                self.assertEqual(self.queue_tasks(plugin + other), [])

        composition = "packages/composition/"
        for file in ("pyproject.toml", "uv.lock"):
            with self.subTest(file=file):
                self.assertCountEqual(self.queue_tasks(composition + file),
                                      ["//packages/composition:verify", "capability-catalog:verify"])
        for other in (
            "mise.toml", "uv.lock.bak", "docs/pyproject.toml", "tests/test_reasoning.py",
            "README.md", "src/ordivon_composition/__init__.py",
        ):
            with self.subTest(other=other):
                self.assertEqual(self.queue_tasks(composition + other), ["//packages/composition:verify"])

    def test_executed_shared_producer_selects_exact_known_owner_consumer(self) -> None:
        # The root repo:ci always checks the repository source tools.
        # Composition additionally *executes* the source-history producer.
        source = "tools/repo/source_history_legos.py"
        # ELE reads Git batch sizes and bodies; it never invokes the history producer.
        reader = "tools/repo/source_content_facets.py"
        self.assertCountEqual(self.names(reader), ["//packages/composition", "//catalogs/capabilities"])
        self.assertCountEqual(
            self.queue_tasks(reader), ["//packages/composition:verify", "capability-catalog:verify"],
        )
        self.assertEqual(self.queue_tasks(reader + ".bak"), [])
        self.assertEqual(self.queue_tasks("tools/repo/test_source_content_facets.py"), [])
        self.assertEqual(self.names(source), ["//packages/composition"])
        self.assertEqual(self.queue_tasks(source), ["//packages/composition:verify"])
        self.assertEqual(
            self.names("docs/architecture/EXAMPLE.md", source), ["//packages/composition"],
        )
        # An independent actual owner source composes without duplicates.
        self.assertEqual(
            self.names(source, "services/runtime/crates/ordivon-runtime-core/src/lib.rs"),
            ["//packages/composition", "//services/runtime"],
        )

    def test_source_history_inherits_full_transitive_composition_queue(self) -> None:
        # Assert the real CLI's TRANSITIVE consumers, not a fixed six-task
        # snapshot. New legitimate Composition dependents extend both sides.
        cli = MODULE_PATH.with_name("convergence_plan.py")

        def selected(path: str) -> dict:
            result = subprocess.run(
                [sys.executable, str(cli), "--changed-file", path],
                check=True, capture_output=True, text=True,
            )
            return json.loads(result.stdout)

        history = selected("tools/repo/source_history_legos.py")
        composition = selected(
            "packages/composition/src/ordivon_composition/verification_obligation_r1.py"
        )
        # Authority installs the physical package. It does not consume the
        # external source-history producer that Composition itself invokes.
        authority = "//catalogs/authorities"
        self.assertEqual(history["scopeIds"], composition["scopeIds"])
        self.assertEqual(history["taskLocalTestConsumers"], [])
        self.assertEqual(composition["taskLocalTestConsumers"], [authority])
        self.assertNotIn(authority, history["verificationOwners"])
        self.assertEqual(composition["verificationOwners"],
                         sorted([authority, *history["verificationOwners"]]))
        self.assertEqual(composition["queueVerifyTasks"],
                         sorted([authority + ":verify", *history["queueVerifyTasks"]]))
        self.assertIn("//packages/composition:verify", history["queueVerifyTasks"])
        self.assertNotIn("formal:verify", history["queueVerifyTasks"])

    def test_repo_inventory_producer_is_covered_by_unconditional_root_ci(self) -> None:
        # convergence_plan imports this module; the canonical root suite
        # already runs test_convergence_plan before affected-owner selection.
        self.assertEqual(self.names("tools/repo/exhaustive_coverage.py"), [])
        self.assertEqual(self.queue_tasks("tools/repo/exhaustive_coverage.py"), [])
        self.assertEqual(self.names("tools/repo/README.md"), [])
        self.assertEqual(self.names("tools/repo/test_source_history_legos.py"), [])

    def test_governance_or_docs_only_change_does_not_fake_owner_impact(self) -> None:
        self.assertEqual(
            self.names(
                ".github/CODEOWNERS",
                ".github/dependabot.yml",
                "docs/migration/acceptance/EXAMPLE.md",
            ),
            [],
        )

    def test_unknown_executable_root_fails_closed_at_verification_admission(self) -> None:
        self.assertEqual(self.names("services/unregistered/new.py"), [])
        with self.assertRaisesRegex(ValueError, "unregistered owner path"):
            MODULE.require_registered_execution_paths(["services/unregistered/new.py"])
        MODULE.require_registered_execution_paths(
            ["services/runtime/crates/ordivon-runtime-core/src/lib.rs"]
        )

    def test_deployed_s2c_source_removal_keeps_skills_owner_selected(self) -> None:
        # The PR diff legitimately contains both sides of the 100%-identical
        # relocation, but the present tree owns only the extension target.
        previous = "platform/skills/src/ordivon_skills/catalog.py"
        current = "extensions/chatgpt-skills-mcp/src/ordivon_skills/catalog.py"
        assert not (MODULE.MANIFEST_PATH.resolve().parents[2] / previous).exists()
        MODULE.require_registered_execution_paths([previous, current])
        self.assertEqual(self.names(previous), ["//extensions/chatgpt-skills-mcp"])
        self.assertEqual(self.names(previous, current), ["//extensions/chatgpt-skills-mcp"])

        for unknown in (
            "platform/skills-other/injected.py",
            "platform/unregistered/injected.py",
        ):
            with self.subTest(unknown=unknown):
                with self.assertRaisesRegex(ValueError, "unregistered owner path"):
                    MODULE.require_registered_execution_paths([unknown])

    def test_links_are_not_an_absent_origin_or_a_real_target(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            mapping = root / "docs/architecture/structure-r2-transition-r1.json"
            mapping.parent.mkdir(parents=True)
            mapping.write_text(json.dumps({"mappings": [{
                "owner": "finance", "mode": "move", "renamedFrom": "domains/capital/",
                "sourcePaths": ["domains/finance/"],"targetPaths": ["packages/finance/"],
                "verifyTasks": ["finance:verify"]}]}))
            current = root / "domains/finance"
            old = root / "domains/capital"
            current.mkdir(parents=True)
            name = "//domains/finance"
            owner = MODULE.Owner(name, "domains/finance/", name + ":verify", name + ":verify",
                                   delegated_by="finance:verify")

            def selected():
                return MODULE.owners_for_paths(["domains/capital/example.py"], owners=(owner,))

            with patch.object(MODULE, "MANIFEST_PATH", root / "tools/repo/owners.toml"):
                self.assertEqual(selected(), (owner,))
                old.symlink_to(root / "absent", target_is_directory=True)
                with self.subTest("broken old link"):
                    self.assertFalse(selected())
                old.unlink()
                current.rename(root / "redirect")
                current.symlink_to(root / "redirect", target_is_directory=True)
                with self.subTest("redirected current root"):
                    self.assertFalse(selected())

    def test_retired_path_needs_matching_unique_git_wrapper_and_move_task(self) -> None:
        from unittest.mock import patch

        former = ["services/retired/lib.rs"]
        row = {
            "owner": "before", "mode": "move", "standing": "DEPLOYED",
            "sourcePaths": ["services/retired/"], "targetPaths": ["services/runtime/"],
            "verifyTasks": ["before:verify"],
        }
        wrapper = '[tasks."before:verify"]\ndepends = ["//services/runtime:verify"]\n'
        with tempfile.TemporaryDirectory() as folder, patch.object(
            MODULE, "MANIFEST_PATH", Path(folder) / "tools/repo/owners.toml"
        ):
            repo = Path(folder)
            _seed_runtime_project(repo)
            mapping = repo / "docs/architecture/structure-r2-transition-r1.json"
            mapping.parent.mkdir(parents=True)
            mapping.write_text(json.dumps({"mappings": [row]}), encoding="utf-8")
            config = repo / "mise.toml"
            header = config.read_text(encoding="utf-8")

            def git(*args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", folder, "-c", "user.name=Test", "-c",
                     "user.email=test@example.invalid", *args], text=True,
                ).strip()

            def commit(body: str) -> str:
                config.write_text(header + body, encoding="utf-8")
                git("add", ".")
                git("commit", "-qm", "wrapper")
                return git("rev-parse", "HEAD")

            def check(cut: str, *, valid: bool) -> None:
                projects = MODULE.verification_projects(repo, cut, owners=())
                self.assertEqual([p.name for p in projects], ["//services/runtime"])
                selected = MODULE.owners_for_paths(former, owners=projects)
                self.assertEqual(selected, projects if valid else ())
                if valid:
                    MODULE.require_registered_execution_paths(former, owners=projects)
                else:
                    with self.assertRaisesRegex(ValueError, "unregistered owner path"):
                        MODULE.require_registered_execution_paths(former, owners=projects)

            git("init", "-q")
            good = commit(wrapper)
            for body in (
                "", wrapper.replace("before", "other"), wrapper.replace("runtime", "other"),
                wrapper + 'run = "false"\n', wrapper + wrapper.replace("before", "duplicate"),
                wrapper.replace('runtime:verify"', 'runtime:verify","//services/other:verify"'),
            ):
                with self.subTest(body=body):
                    bad = commit(body)
                    check(good, valid=True)
                    config.write_text(header + wrapper, encoding="utf-8")
                    check(bad, valid=False)
            for override in ({"verifyTasks": []}, {"verifyTasks": "before:verify"},
                             {"owner": "other"}, {"standing": "PLANNED"}):
                with self.subTest(override=override):
                    mapping.write_text(json.dumps({"mappings": [{**row, **override}]}))
                    check(good, valid=False)

    def test_external_consumer_identity_does_not_follow_reused_short_name(self) -> None:
        for old, actual, path in (
            ("runtime", "services/runtime/", ".github/workflows/runtime-release.yml"),
            ("composition", "packages/composition/", "tools/repo/source_history_legos.py"),
            ("data", "packages/data/", "studies/data-lifecycle/tests/test_probe.py"),
            ("skills", "extensions/chatgpt-skills-mcp/", ".agents/skills/probe/SKILL.md"),
            ("control-plugin", "extensions/ordivon-control-plane/", "tools/repo/agent_plugin/source.py"),
            ("capability-catalog", "catalogs/capabilities/", "packages/composition/uv.lock"),
        ):
            with self.subTest(old=old):
                other = MODULE.Owner(old, "apps/other/", old + ":verify", old + ":verify")
                target = MODULE.Owner("replacement", actual, "verify", "verify")
                selected = MODULE.owners_for_paths([path], owners=(other, target))
                self.assertEqual(selected, (target,))

    def test_noncanonical_paths_cannot_bypass_owner_verification(self) -> None:
        malformed = (
            "../services/runtime/src/lib.rs",
            "services/runtime/../../gateway/src/lib.rs",
            "/services/runtime/src/lib.rs",
            "services" + chr(92) + "runtime/src/lib.rs",
        )
        for path in malformed:
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, "noncanonical repository path"):
                    MODULE.require_registered_execution_paths([path])
                with self.assertRaisesRegex(ValueError, "noncanonical repository path"):
                    MODULE.owners_for_paths([path])

    def test_safe_relative_prefix_keeps_the_same_owner(self) -> None:
        self.assertEqual(self.names("./services/runtime/src/lib.rs"), ["//services/runtime"])

    def test_git_cross_owner_move_selects_both_endpoints(self) -> None:
        import os
        import subprocess
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", "-b", "main", directory], check=True)
            subprocess.run(["git", "-C", directory, "config", "user.name", "CDC"], check=True)
            subprocess.run(["git", "-C", directory, "config", "user.email", "cdc@example.invalid"], check=True)
            source = root / "services/runtime/src/example.txt"
            source.parent.mkdir(parents=True)
            source.write_text("consumer\n")
            subprocess.run(["git", "-C", directory, "add", "-A"], check=True)
            subprocess.run(["git", "-C", directory, "commit", "-qm", "base"], check=True)
            before = subprocess.check_output(["git", "-C", directory, "rev-parse", "HEAD"], text=True).strip()
            destination = root / "services/gateway/src/example.txt"
            destination.parent.mkdir(parents=True)
            source.rename(destination)
            subprocess.run(["git", "-C", directory, "add", "-A"], check=True)
            subprocess.run(["git", "-C", directory, "commit", "-qm", "move"], check=True)
            after = subprocess.check_output(["git", "-C", directory, "rev-parse", "HEAD"], text=True).strip()
            previous = Path.cwd()
            try:
                os.chdir(root)
                with patch.object(MODULE, "SOURCE_REPO_ROOT", root):
                    paths = MODULE.changed_paths(before, after)
            finally:
                os.chdir(previous)
            self.assertEqual(
                set(paths),
                {"services/runtime/src/example.txt", "services/gateway/src/example.txt"},
            )

    def test_exact_git_sourcecut_ignores_foreign_repository_environment(self) -> None:
        # CI and agents may inherit GIT_DIR from a separate git-worktree or
        # GIT_OBJECT_DIRECTORY from an alternate repository. Verify actual
        # source/consumer selection for the cwd repository, not the ambient one.
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="ordivon-owner-git-env-") as tmp:
            root = Path(tmp)
            local = root / "actual"
            foreign = root / "foreign"
            for repo in (local, foreign):
                repo.mkdir()
                subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
                subprocess.run(["git", "-C", str(repo), "config",
                                "user.email", "test@example.invalid"], check=True)
                subprocess.run(["git", "-C", str(repo), "config",
                                "user.name", "Owner Git testcase"], check=True)
                (repo / "file.txt").write_text("initial\n", encoding="utf-8")
                subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
                subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)

            def git(repo: Path, *args: str) -> str:
                return subprocess.check_output(
                    ["git", "-C", str(repo), *args], text=True,
                ).strip()

            before = git(local, "rev-parse", "HEAD")
            target = local / "services" / "runtime" / "src" / "consumer.py"
            target.parent.mkdir(parents=True)
            target.write_text("ENABLED = True\n", encoding="utf-8")
            git(local, "add", ".")
            git(local, "commit", "-qm", "introduce runtime consumer")
            after = git(local, "rev-parse", "HEAD")
            expected = ("services/runtime/src/consumer.py",)
            previous = Path.cwd()
            try:
                os.chdir(local)
                with patch.object(MODULE, "SOURCE_REPO_ROOT", local):
                    self.assertEqual(MODULE.changed_paths(before, after), expected)
                for env in (
                    {"GIT_DIR": str(foreign / ".git")},
                    {"GIT_OBJECT_DIRECTORY": str(foreign / ".git" / "objects")},
                    {"GIT_ALTERNATE_OBJECT_DIRECTORIES": str(foreign / ".git" / "objects")},
                ):
                    with self.subTest(env=tuple(env)):
                        with patch.dict(os.environ, env), patch.object(
                            MODULE, "SOURCE_REPO_ROOT", local
                        ):
                            self.assertEqual(
                                MODULE.changed_paths(before, after), expected
                            )
            finally:
                os.chdir(previous)

    def test_unknown_top_level_path_is_not_silently_attributed(self) -> None:
        self.assertEqual(self.names("README.md"), [])

    def test_all_owner_names_roots_and_tasks_are_unique(self) -> None:
        projects = MODULE.verification_projects()
        self.assertTrue(projects)
        names = [owner.name for owner in projects]
        roots = [owner.root for owner in projects]
        tasks = [owner.task for owner in projects]
        queue_tasks = [owner.queue_task for owner in projects]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(roots), len(set(roots)))
        self.assertEqual(len(tasks), len(set(tasks)))
        self.assertEqual(len(queue_tasks), len(set(queue_tasks)))

    def test_manifest_text_and_file_share_typed_contract(self) -> None:
        text = MODULE.MANIFEST_PATH.read_text(encoding="utf-8")
        self.assertEqual(MODULE.parse_owners(text), MODULE.load_owners())
        self.assertEqual(MODULE.parse_owners(_MANIFEST_HEADER + "owners = []"), ())
        self.assertEqual(MODULE.parse_owners(_MANIFEST_HEADER), ())
        for field in ("owners = false", "owners = {}"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "owners list"):
                MODULE.parse_owners(_MANIFEST_HEADER + field)
        invalid = _LEGACY_MANIFEST.replace('root = "apps/legacy/"', 'root = "services/other/"', 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owners.toml"
            path.write_text(_LEGACY_MANIFEST, encoding="utf-8")
            legacy = MODULE.load_owners(path)
            self.assertEqual(legacy, MODULE.parse_owners(_LEGACY_MANIFEST))
            self.assertEqual([o.queue_task for o in legacy], ["legacy:queue", "other:verify"])
            path.write_text(invalid, encoding="utf-8")
            for read in (lambda: MODULE.parse_owners(invalid),
                         lambda: MODULE.load_owners(path)):
                with self.assertRaisesRegex(ValueError, "duplicate root"):
                    read()

    def test_manifest_schema_version_requires_exact_integer(self) -> None:
        text = _MANIFEST_HEADER
        for version in ("true", "false", "1.0", "1e0", '"1"', "2.0", "2e0", '"2"', "0", "4", "[1]", "{value = 1}"):
            with self.subTest(version=version):
                invalid = text.replace("schema_version = 1\n", f"schema_version = {version}\n", 1)
                with self.assertRaisesRegex(ValueError, "schema_version"):
                    MODULE.parse_owners(invalid)
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "owners.toml"
                    path.write_text(invalid, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "schema_version"):
                        MODULE.load_owners(path)
        current = text.replace("schema_version = 1", "schema_version = 2")
        self.assertEqual(MODULE.parse_owners(current), ())
        self.assertEqual(MODULE.parse_owners(current + "owners = []"), ())
        with self.assertRaises(ValueError):
            MODULE.parse_owners(_LEGACY_MANIFEST.replace(text, current, 1))

    def test_source_region_cannot_admit_unregistered_executable_path(self) -> None:
        text = MODULE.MANIFEST_PATH.read_text(encoding="utf-8")
        path = "services/zero-prose-fixture/probe.py"
        row = (
            '\nname = "zero-prose-fixture"\n'
            'root = "services/zero-prose-fixture/"\n'
            'verify_task = "zero-prose-fixture:verify"\n'
        )
        region_text = text + "\n[[source_regions]]" + row + 'paths = ["services/zero-prose-fixture/"]\n'
        region = MODULE.parse_owners(region_text)
        self.assertEqual(region, MODULE.load_owners())
        self.assertEqual(MODULE.owners_for_paths([path], owners=region), ())
        with self.assertRaisesRegex(ValueError, "unregistered owner path"):
            MODULE.require_registered_execution_paths([path], owners=region)
        registered = MODULE.parse_owners(_MANIFEST_HEADER + "[[owners]]" + row)
        MODULE.require_registered_execution_paths([path], owners=registered)
        self.assertEqual(
            [o.name for o in MODULE.owners_for_paths([path], owners=registered)],
            ["zero-prose-fixture"],
        )

    def test_manifest_rejects_duplicate_names(self) -> None:
        content = """schema_version = 1
kind = "ordivon.repo-owner-manifest"
truth_role = "repository-mechanics-only-not-domain-authority"
[[owners]]
name = "x"
root = "x/"
verify_task = "x:verify"
[[owners]]
name = "x"
root = "y/"
verify_task = "y:verify"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owners.toml"
            path.write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate name"):
                MODULE.load_owners(path)

    def test_manifest_rejects_parent_traversal_root(self) -> None:
        content = _LEGACY_MANIFEST.replace("apps/legacy/", "apps/../legacy/", 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owners.toml"
            path.write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "noncanonical repository path"):
                MODULE.load_owners(path)

    def test_manifest_rejects_overlapping_roots(self) -> None:
        content = """schema_version = 1
kind = "ordivon.repo-owner-manifest"
truth_role = "repository-mechanics-only-not-domain-authority"
[[owners]]
name = "x"
root = "domains/"
verify_task = "x:verify"
[[owners]]
name = "y"
root = "domains/game/"
verify_task = "y:verify"
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owners.toml"
            path.write_text(content, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must not overlap"):
                MODULE.load_owners(path)

    def test_git_range_json_binds_exact_immutable_sourcecut(self) -> None:
        import contextlib
        import io
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="ordivon-admission-sourcecut-") as folder:
            root = Path(folder)
            subprocess.run(["git", "init", "-q", "-b", "main", folder], check=True)
            subprocess.run(["git", "-C", folder, "config", "user.name", "Sourcecut test"], check=True)
            subprocess.run(["git", "-C", folder, "config", "user.email", "sourcecut@example.invalid"], check=True)
            _seed_runtime_project(root)
            target = root / "services/runtime/src/example.py"
            target.parent.mkdir(parents=True)
            target.write_text("VALUE = 0\n")
            subprocess.run(["git", "-C", folder, "add", "."], check=True)
            subprocess.run(["git", "-C", folder, "commit", "-qm", "before"], check=True)
            base = subprocess.check_output(["git", "-C", folder, "rev-parse", "HEAD"], text=True).strip()
            target.write_text("VALUE = 1\n")
            subprocess.run(["git", "-C", folder, "commit", "-qam", "after"], check=True)
            head = subprocess.check_output(["git", "-C", folder, "rev-parse", "HEAD"], text=True).strip()
            previous = Path.cwd()
            try:
                os.chdir(folder)
                with patch.dict(os.environ, {"GIT_DIR": str(root / "wrong-repo.git")}), patch.object(
                    MODULE, "SOURCE_REPO_ROOT", root
                ):
                    with patch.object(sys, "argv", ["affected_owners.py", "--base", "HEAD~1", "--head", "HEAD"]):
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf):
                            self.assertEqual(MODULE.main(), 0)
                value = json.loads(buf.getvalue())
            finally:
                os.chdir(previous)
            self.assertEqual(value["selectionBasis"], "GIT_COMMIT_RANGE")
            self.assertEqual(value["sourceCut"], {"base": base, "head": head, "diffBase": base})
            self.assertIn("services/runtime/src/example.py", value["changedPaths"])
            self.assertIn("//services/runtime", [owner["name"] for owner in value["owners"]])

    def test_invalid_git_ref_cannot_emit_a_sourcecut_witness(self) -> None:
        import contextlib
        import io
        from unittest.mock import patch

        output = io.StringIO()
        with patch.object(sys, "argv", [
            "affected_owners.py", "--base", "invalid-sourcecut-ref-20261109", "--head", "HEAD",
        ]):
            with contextlib.redirect_stdout(output):
                with self.assertRaises(subprocess.CalledProcessError):
                    MODULE.main()
        self.assertEqual(output.getvalue(), "")

    def test_divergent_history_qualifies_actual_merge_base_not_requested_base(self) -> None:
        import contextlib
        import io
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="ordivon-diverged-sourcecut-") as folder:
            root = Path(folder)
            def git(*args: str) -> str:
                return subprocess.check_output(["git", "-C", folder, *args], text=True).strip()
            git("init", "-q", "-b", "main")
            git("config", "user.name", "Sourcecut test")
            git("config", "user.email", "sourcecut@example.invalid")
            _seed_runtime_project(root)
            (root / "README.md").write_text("base\n")
            git("add", ".")
            git("commit", "-qm", "common")
            common = git("rev-parse", "HEAD")
            (root / "README.md").write_text("baseline changed\n")
            git("commit", "-qam", "base divergence")
            base = git("rev-parse", "HEAD")
            git("switch", "-q", "-c", "feature", common)
            path = root / "services/runtime/src/consumer.py"
            path.parent.mkdir(parents=True)
            path.write_text("ENABLED = True\n")
            git("add", ".")
            git("commit", "-qm", "candidate")
            head = git("rev-parse", "HEAD")
            previous = Path.cwd()
            try:
                os.chdir(folder)
                with patch.object(MODULE, "SOURCE_REPO_ROOT", root), patch.object(sys, "argv", [
                    "affected_owners.py", "--base", base, "--head", head,
                ]):
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf):
                        self.assertEqual(MODULE.main(), 0)
                value = json.loads(buf.getvalue())
            finally:
                os.chdir(previous)
            self.assertEqual(value["sourceCut"], {
                "base": base, "head": head, "diffBase": common,
            })
            self.assertEqual(value["changedPaths"], ["services/runtime/src/consumer.py"])

    def test_non_git_selections_do_not_fabricate_sourcecut(self) -> None:
        import contextlib
        import io
        from unittest.mock import patch

        for args, basis in (
            (["--changed-file", "services/runtime/src/example.py"], "CALLER_DECLARED_PATHS"),
            (["--all"], "ALL_OWNERS"),
        ):
            with self.subTest(basis=basis):
                with patch.object(sys, "argv", ["affected_owners.py", *args]):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(MODULE.main(), 0)
                value = json.loads(output.getvalue())
                self.assertEqual(value["selectionBasis"], basis)
                self.assertIsNone(value["sourceCut"])


    def test_git_sourcecut_cannot_be_spoofed_by_foreign_cwd(self) -> None:
        """Repository-owned owner mapping must use the same Git object namespace."""
        import contextlib
        import io
        import os
        from unittest.mock import patch

        with tempfile.TemporaryDirectory(prefix="ordivon-sourcecut-root-") as folder:
            root = Path(folder)
            source = root / "project"
            foreign = root / "foreign"
            source.mkdir()
            foreign.mkdir()

            def two_commits(repo: Path, name: str) -> tuple[str, str]:
                def git(*args: str) -> str:
                    return subprocess.check_output(
                        ["git", "-C", str(repo), *args], text=True
                    ).strip()

                git("init", "-q", "-b", "main")
                git("config", "user.name", "SourceCut boundary test")
                git("config", "user.email", "sourcecut-test@example.invalid")
                if repo == source:
                    _seed_runtime_project(repo)
                target = repo / name
                target.parent.mkdir(parents=True)
                target.write_text("VALUE = 0\n")
                git("add", ".")
                git("commit", "-qm", "initial")
                base = git("rev-parse", "HEAD")
                target.write_text("VALUE = 1\n")
                git("commit", "-qam", "change")
                return base, git("rev-parse", "HEAD")

            base, head = two_commits(source, "services/runtime/src/right.py")
            two_commits(foreign, "platform/network/src/wrong.py")

            previous = Path.cwd()
            try:
                os.chdir(foreign)
                with patch.object(MODULE, "SOURCE_REPO_ROOT", source), patch.object(
                    sys, "argv", ["affected_owners.py", "--base", "HEAD~1", "--head", "HEAD"]
                ):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(MODULE.main(), 0)
            finally:
                os.chdir(previous)

            observed = json.loads(output.getvalue())
            self.assertEqual(observed["sourceCut"], {
                "base": base, "head": head, "diffBase": base,
            })
            self.assertEqual(
                observed["changedPaths"], ["services/runtime/src/right.py"]
            )
            self.assertIn("//services/runtime", [owner["name"] for owner in observed["owners"]])
            # A second legitimate consumer uses its own explicitly selected
            # source repository. Neither selector reads the foreign CWD.
            with patch.object(MODULE, "SOURCE_REPO_ROOT", foreign):
                self.assertEqual(
                    MODULE.changed_paths(base, head, source_repo_root=source),
                    ("services/runtime/src/right.py",),
                )


if __name__ == "__main__":
    unittest.main()
