"""Behavior contracts for the independent GitHub governance capabilities.

These tests execute real Git inventory and mutate policies; they do not require
functions to remain in a historical source file.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from tools.repo.github_governance.codeowners import active_rooted_codeowners
from tools.repo.github_governance.codeql import validate_monorepo_codeql
from tools.repo.github_governance.dependency_coverage import (
    configured_dirs,
    update_for,
    validate_renovate_ownership,
)
from tools.repo.github_governance.git_paths import dirs_for_lock, tracked

ROOT = Path(__file__).resolve().parents[2]


class GitHubGovernanceModuleContracts(unittest.TestCase):
    def test_codeowners_root_and_later_override_contract(self) -> None:
        self.assertEqual(
            active_rooted_codeowners("* @team\n/services/runtime/ @maintainer\n"),
            {"/services/runtime/": ("@maintainer",)},
        )
        for invalid in (
            "/services/runtime/\n",
            "/services/runtime/ @maintainer\n",
            "* @team\n* @other\n/services/runtime/ @maintainer\n",
            "/services/runtime/ @maintainer\n* @team\n",
            "/services/ @maintainer\n/services/runtime/ @other\n",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(AssertionError):
                    active_rooted_codeowners(invalid)

    def test_dependabot_source_coverage_rejects_ambiguous_owner(self) -> None:
        config = {"updates": [
            {"package-ecosystem": "npm", "directories": ["/a", "/b"]},
            {"package-ecosystem": "cargo", "directory": "/rust"},
        ]}
        self.assertEqual(configured_dirs(update_for(config, "npm")), {"/a", "/b"})
        self.assertEqual(configured_dirs(update_for(config, "cargo")), {"/rust"})
        config["updates"].append({"package-ecosystem": "npm", "directory": "/other"})
        with self.assertRaises(AssertionError):
            update_for(config, "npm")

    def test_go_updater_partition_tracks_real_git_paths(self) -> None:
        base = {"enabledManagers": ["pep621", "mise"]}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-qb", "main", str(repo)], check=True)
            validate_renovate_ownership(repo, {"updates": []}, base)
            for rel in ("go.mod", "owned/service/go.mod", "external-copy/go.mod"):
                path = repo / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("module example.org/qualified\n", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo), "add", "--", "go.mod", "owned/service/go.mod"], check=True
            )
            native = {"package-ecosystem": "gomod", "directory": "/"}
            hybrid = {
                "enabledManagers": [*base["enabledManagers"], "gomod"],
                "gomod": {"includePaths": ["owned/service/go.mod"]},
            }
            validate_renovate_ownership(repo, {"updates": [native]}, hybrid)
            dependabot = {"package-ecosystem": "gomod", "directories": ["/", "/owned/service"]}
            validate_renovate_ownership(repo, {"updates": [dependabot]}, base)

            for name, updates, renovate in (
                ("no updater", [], base),
                ("duplicate across updaters", [dependabot], hybrid),
                ("duplicate native directories", [native, native], hybrid),
                ("duplicate renovate paths", [native], {**hybrid, "gomod": {
                    "includePaths": ["owned/service/go.mod", "owned/service/go.mod"],
                }}),
                ("on disk but not tracked", [dependabot], {**hybrid, "gomod": {
                    "includePaths": ["external-copy/go.mod"],
                }}),
                ("not a literal include", [native], {**hybrid, "gomod": {"includePaths": ["**/go.mod"]}}),
                ("empty scope", [native], {**hybrid, "gomod": {"includePaths": []}}),
                ("disabled Go manager", [native], {**hybrid, "gomod": {
                    "includePaths": ["owned/service/go.mod"], "enabled": False,
                }}),
                ("duplicate npm manager", [dependabot], {"enabledManagers": ["pep621", "mise", "npm"]}),
            ):
                with self.subTest(name=name), self.assertRaises(AssertionError):
                    validate_renovate_ownership(repo, {"updates": updates}, renovate)

            subprocess.run(
                ["git", "-C", str(repo), "rm", "--cached", "-f", "owned/service/go.mod"], check=True,
                stdout=subprocess.DEVNULL,
            )
            # The updater must be removed when the tracked manifest goes away.
            with self.assertRaisesRegex(AssertionError, "untracked="):
                validate_renovate_ownership(repo, {"updates": [native]}, hybrid)
            validate_renovate_ownership(repo, {"updates": [native]}, base)

    def test_quadlet_updater_owns_only_the_tracked_pinned_g1_manifest(self) -> None:
        g1 = "platform/network/providers/gluetun/quadlet/network-v2-gluetun-owned.container"
        scope = {"includePaths": [g1], "pinDigests": True}
        config = {"enabledManagers": ["pep621", "mise", "quadlet"], "quadlet": scope}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-qb", "main", str(repo)], check=True)
            manifest = repo / g1
            manifest.parent.mkdir(parents=True)
            manifest.write_text("[Container]\nPull=never\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "--", g1], check=True)
            validate_renovate_ownership(repo, {"updates": []}, config)

            for bad in (
                {**scope, "includePaths": [g1, "other/container.container"]},
                {**scope, "includePaths": ["**/*.container"]},
                {**scope, "pinDigests": False},
                {**scope, "pinDigests": 1},
            ):
                with self.subTest(bad=bad), self.assertRaisesRegex(AssertionError, "Quadlet.*exact"):
                    validate_renovate_ownership(repo, {"updates": []}, {**config, "quadlet": bad})

            with self.assertRaisesRegex(AssertionError, "enabledManagers"):
                validate_renovate_ownership(repo, {"updates": []}, {
                    **config, "enabledManagers": ["pep621", "mise", "quadlet", "dockerfile"],
                })
            subprocess.run(["git", "-C", str(repo), "rm", "--cached", "--", g1],
                           check=True, stdout=subprocess.DEVNULL)
            with self.assertRaisesRegex(AssertionError, "tracked regular G1"):
                validate_renovate_ownership(repo, {"updates": []}, config)


    def test_galaxy_updater_owns_only_the_tracked_workstation_requirements(self) -> None:
        requirements = "platform/workstation/ansible/requirements.ansible.yml"
        base = {"enabledManagers": ["pep621", "mise"]}
        scope = {"includePaths": [requirements]}
        config = {
            "enabledManagers": [*base["enabledManagers"], "ansible-galaxy"],
            "ansible-galaxy": scope,
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-qb", "main", str(repo)], check=True)
            manifest = repo / requirements
            manifest.parent.mkdir(parents=True)
            manifest.write_text("collections: []\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "--", requirements], check=True)
            self.assertEqual(validate_renovate_ownership(repo, {"updates": []}, config), [])

            for bad, expected in (
                (base, "Galaxy.*exact"),
                ({**base, "ansible-galaxy": scope}, "enabledManagers"),
                ({**config, "ansible-galaxy": {"includePaths": ["**/requirements.ansible.yml"]}},
                 "Galaxy.*exact"),
                ({**config, "ansible-galaxy": {"includePaths": [requirements, "other/galaxy.yml"]}},
                 "Galaxy.*exact"),
            ):
                with self.subTest(bad=bad), self.assertRaisesRegex(AssertionError, expected):
                    validate_renovate_ownership(repo, {"updates": []}, bad)

            subprocess.run(["git", "-C", str(repo), "rm", "--cached", "--", requirements],
                           check=True, stdout=subprocess.DEVNULL)
            with self.assertRaisesRegex(AssertionError, "Galaxy.*tracked regular"):
                validate_renovate_ownership(repo, {"updates": []}, config)
            self.assertEqual(validate_renovate_ownership(repo, {"updates": []}, base), [])

            manifest.unlink()
            manifest.mkdir()
            unrelated = manifest / "unrelated.txt"
            unrelated.touch()
            subprocess.run(["git", "-C", str(repo), "add", "--", str(unrelated)], check=True)
            with self.assertRaisesRegex(AssertionError, "Galaxy.*tracked regular"):
                validate_renovate_ownership(repo, {"updates": []}, config)
            self.assertEqual(validate_renovate_ownership(repo, {"updates": []}, base), [])

    def test_node_runtime_updater_cannot_take_over_dependency_or_lock_updates(self) -> None:
        artifact = "capabilities/artifact/artifact-delivery"
        media = "capabilities/media"
        web = "apps/web"
        security = "platform/security"
        workstation = "platform/workstation"
        verifier = f"{security}/contracts/agent-request-verifier-v1/package.json"
        admission = f"{security}/labs/agent-admission-rs/package.json"
        packages = [
            f"{web}/package.json", f"{artifact}/node/package.json", f"{media}/package.json",
            verifier, admission, f"{workstation}/providers/cloudflare/package.json",
        ]
        idiomatic = f"{media}/.node-version"
        selectors = [
            *packages, idiomatic,
            *(f"{owner}/mise.toml" for owner in (web, artifact, media, security, workstation)),
        ]
        dependabot = {"updates": [{
            "package-ecosystem": "npm",
            "directories": [f"/{Path(manifest).parent.as_posix()}" for manifest in packages],
        }]}
        config = json.loads((ROOT / "renovate.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-qb", "main", str(repo)], check=True)
            for rel in selectors:
                manifest = repo / rel
                manifest.parent.mkdir(parents=True, exist_ok=True)
                if rel in packages:
                    contents = '{"engines":{"node":"26.15.1"}}\n'
                elif rel == idiomatic:
                    contents = "26.15.1\n"
                else:
                    contents = '[tools]\nnode = "26.15.1"\n'
                manifest.write_text(contents, encoding="utf-8")
            g1 = repo / "platform/network/providers/gluetun/quadlet/network-v2-gluetun-owned.container"
            g1.parent.mkdir(parents=True, exist_ok=True)
            g1.write_text("[Container]\nPull=never\n", encoding="utf-8")
            galaxy = repo / config["ansible-galaxy"]["includePaths"][0]
            galaxy.parent.mkdir(parents=True)
            galaxy.write_text("collections: []\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "--all"], check=True)
            ordinary_rules = validate_renovate_ownership(repo, dependabot, config)
            self.assertEqual(ordinary_rules, [
                {"matchManagers": ["pep621"], "groupName": "Python {{depName}}"},
                {"matchManagers": ["mise"], "groupName": "Mise {{depName}}"},
            ])
            overlapping = deepcopy(config)
            mixed_rule = {"matchManagers": ["mise", "npm"], "groupName": "Mixed scope"}
            overlapping["packageRules"].insert(0, mixed_rule)
            self.assertEqual(
                validate_renovate_ownership(repo, dependabot, overlapping),
                [mixed_rule, *ordinary_rules],
            )

            for which, value, expected in (
                ("npm.includePaths", ["**/package.json"], "npm.*exact"),
                ("npm.includePaths", [
                    path for path in config["npm"]["includePaths"] if path != verifier
                ], "npm.*exact"),
                ("group.matchFileNames", [
                    path for path in config["packageRules"][-1]["matchFileNames"]
                    if path != f"{web}/mise.toml"
                ], "Node.*ordered"),
                ("npm.lockFileMaintenance", {"enabled": True}, "npm.*exact"),
                ("npm.skipArtifactsUpdate", False, "npm.*exact"),
                ("nodenv.includePaths", ["**/.node-version"], "nodenv.*exact"),
                ("allow.matchDepTypes", ["engines", "dependencies"], "Node.*ordered"),
                ("allow.matchDatasources", ["node-version", "npm"], "Node.*ordered"),
                ("group.skipArtifactsUpdate", False, "Node.*ordered"),
                ("group.groupSlug", "unrelated-group", "Node.*ordered"),
            ):
                with self.subTest(mutant=which):
                    bad = deepcopy(config)
                    scope, key = which.split(".")
                    entry = bad["packageRules"][-2] if scope == "allow" else (
                        bad["packageRules"][-1] if scope == "group" else bad[scope]
                    )
                    entry[key] = value
                    with self.assertRaisesRegex(AssertionError, expected):
                        validate_renovate_ownership(repo, dependabot, bad)

            omitted = deepcopy(config)
            omitted["enabledManagers"] = [m for m in omitted["enabledManagers"] if m not in {"npm", "nodenv"}]
            del omitted["npm"], omitted["nodenv"]
            omitted["packageRules"] = omitted["packageRules"][:-3]
            with self.assertRaisesRegex(AssertionError, "nodenv.*exact"):
                validate_renovate_ownership(repo, dependabot, omitted)

            wrong_order = deepcopy(config)
            wrong_order["packageRules"].append({"matchManagers": ["npm"], "enabled": True})
            with self.assertRaisesRegex(AssertionError, "Node.*ordered"):
                validate_renovate_ownership(repo, dependabot, wrong_order)

            with self.assertRaisesRegex(AssertionError, "Dependabot.*lock"):
                validate_renovate_ownership(repo, {"updates": []}, config)

            (repo / idiomatic).write_text("26.14.0\n", encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "Node.*same exact"):
                validate_renovate_ownership(repo, dependabot, config)

            (repo / idiomatic).write_text("26.15.1\n", encoding="utf-8")
            (repo / admission).write_text('{"engines":{"node":"26.12.1"}}\n', encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "Node.*same exact"):
                validate_renovate_ownership(repo, dependabot, config)
            (repo / admission).write_text('{"engines":{"node":"26.15.1"}}\n', encoding="utf-8")

            subprocess.run(["git", "-C", str(repo), "rm", "--cached", "--", idiomatic],
                           check=True, stdout=subprocess.DEVNULL)
            with self.assertRaisesRegex(AssertionError, "Node.*tracked regular"):
                validate_renovate_ownership(repo, dependabot, config)

    def test_codeql_actual_behavior_and_fault_injection(self) -> None:
        source = (ROOT / ".github/workflows/codeql.yml").read_text(encoding="utf-8")
        validate_monorepo_codeql(source)
        for corrupted in (
            source.replace("python, javascript-typescript, rust", "python, rust", 1),
            source.replace("  merge_group:\n", "  omitted_merge_group:\n", 1),
            source.replace("security-events: write", "security-events: read", 1),
        ):
            self.assertNotEqual(corrupted, source)
            with self.subTest(mutant=corrupted[:50]), self.assertRaises(AssertionError):
                    validate_monorepo_codeql(corrupted)

    def test_real_git_inventory_handles_non_utf8_and_newline_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            names = ["part/line\nbreak/Cargo.lock"]
            if os.name != "nt":
                names.append(os.fsdecode(b"part/nonutf-\xff/Cargo.lock"))
            for rel in names:
                file = repo / rel
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("example", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "--all"], check=True)
            self.assertEqual(set(tracked(repo, "**/Cargo.lock")), set(names))
            self.assertEqual(
                dirs_for_lock(repo, "**/Cargo.lock", "Cargo.lock"),
                {"/" + str(Path(name).parent) for name in names},
            )


if __name__ == "__main__":
    unittest.main()
