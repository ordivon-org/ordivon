#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import yaml
from affected_owners import verification_projects
from ci_mise_source_witness import check_project_source, project_script
from github_governance.codeowners import active_rooted_codeowners
from github_governance.codeql import validate_monorepo_codeql
from github_governance.dependency_coverage import configured_dirs, update_for
from github_governance.git_paths import dirs_for_lock as _dirs_for_lock
from github_governance.git_paths import tracked as _tracked

ROOT = Path(__file__).resolve().parents[2]
DEPENDABOT = ROOT / ".github" / "dependabot.yml"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
RUNTIME_RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "runtime-release.yml"
CODEOWNERS = ROOT / ".github" / "CODEOWNERS"
CODEQL_WORKFLOW = ROOT / ".github" / "workflows" / "codeql.yml"


def tracked(pattern: str) -> tuple[str, ...]:
    """Compatibility adapter: the source repository belongs to this entrypoint."""
    return _tracked(ROOT, pattern)


def dirs_for_lock(pattern: str, filename: str) -> set[str]:
    return _dirs_for_lock(ROOT, pattern, filename)


def main() -> int:
    validate_monorepo_codeql(CODEQL_WORKFLOW.read_text(encoding="utf-8"))
    # This verifier uses assertions for its native policy checks. Python -O removes
    # them; fail closed rather than incorrectly certifying an unchecked source tree.
    if not __debug__:
        raise RuntimeError("github governance cannot be verified under optimized Python (-O)")
    assert DEPENDABOT.is_file(), "missing root Dependabot config"
    assert WORKFLOW.is_file(), "missing root required workflow"
    assert RUNTIME_RELEASE_WORKFLOW.is_file(), "missing Runtime tagged-release workflow"
    assert CODEOWNERS.is_file(), "missing root CODEOWNERS"

    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    assert config["version"] == 2

    github_actions = update_for(config, "github-actions")
    # The root native updater scans workflows, not nested composite action
    # manifests. Derive the additional update locations from tracked sources.
    action_manifests = (
        *tracked(".github/actions/**/action.yml"),
        *tracked(".github/actions/**/action.yaml"),
    )
    action_dirs = {"/", *("/" + Path(path).parent.as_posix() for path in action_manifests)}
    assert configured_dirs(github_actions) == action_dirs, "GitHub Actions dependency coverage drift"
    action_groups = github_actions.get("groups", {})
    assert action_groups.get("same-dependency") == {
        "patterns": ["*"], "group-by": "dependency-name",
    }, "GitHub Actions shared dependency updates must use native grouping"
    assert (
        next(iter(action_groups), None) == "codeql-release"
        and action_groups.get("codeql-release") == {"patterns": ["github/codeql-action/*"]}
    ), "CodeQL release family must be grouped before per-dependency updates"

    # Dependabot's uv helper and Renovate PEP 621 must not both edit a lock.
    expected_uv = dirs_for_lock("**/uv.lock", "uv.lock")
    uv = update_for(config, "uv")
    native_uv = configured_dirs(uv)
    assert native_uv and native_uv <= expected_uv, "Dependabot uv must target tracked lock roots"
    assert len(native_uv) == len(uv["directories"]), "duplicate Dependabot uv directory"
    for row in config["updates"]:
        if row["package-ecosystem"] == "pip":
            assert configured_dirs(row).isdisjoint(expected_uv), "pip cannot share uv lock ownership"
    renovate = json.loads((ROOT / "renovate.json").read_text(encoding="utf-8"))
    remaining = {directory.lstrip("/") + "/pyproject.toml" for directory in expected_uv - native_uv}
    delegated = renovate.get("pep621", {}).get("includePaths", [])
    # An empty includePaths is an unrestricted manager, not an empty set.
    assert delegated and set(delegated) == remaining, (
        "Renovate pep621 must cover exactly the remaining uv roots"
    )
    assert "pep621" in renovate.get("enabledManagers", []), (
        "Renovate must own Python PEP 621 manifests"
    )
    assert "mise" in renovate.get("enabledManagers", []), (
        "Renovate must own Mise toolchain version manifests"
    )
    # No duplicate npm/Cargo dependency owner: those are Dependabot's job.
    assert set(renovate.get("enabledManagers", [])) == {"pep621", "mise", "gomod"}, (
        "Renovate must not duplicate Dependabot npm/Cargo/Nix ownership"
    )
    assert renovate.get("gomod", {}).get("includePaths") == [
        "platform/network/providers/surfshark/go.mod"
    ], "Go update discovery must stay within the opted-in Network module"
    assert renovate.get("lockFileMaintenance", {}).get("enabled") is True, (
        "Renovate must refresh uv.lock files"
    )
    assert renovate.get("lockFileMaintenance", {}).get("automerge", False) is False, (
        "Renovate uv.lock maintenance must not bypass consumer verification"
    )
    assert renovate.get("automerge", False) is False, (
        "Python dependency upgrades require consumer verification"
    )
    missing = sorted(
        directory for directory in expected_uv
        if not (ROOT / directory.lstrip("/") / "pyproject.toml").is_file()
    )
    assert not missing, f"uv locks without PEP 621 manifests: {missing}"

    npm_locks: set[str] = set()
    for pattern, name in (
        ("**/pnpm-lock.yaml", "pnpm-lock.yaml"),
        ("**/package-lock.json", "package-lock.json"),
        ("**/npm-shrinkwrap.json", "npm-shrinkwrap.json"),
    ):
        npm_locks |= dirs_for_lock(pattern, name)
    actual_npm = configured_dirs(update_for(config, "npm"))
    assert actual_npm == npm_locks, f"npm directories drift: expected={sorted(npm_locks)} actual={sorted(actual_npm)}"

    expected_cargo = dirs_for_lock("**/Cargo.lock", "Cargo.lock")
    actual_cargo = configured_dirs(update_for(config, "cargo"))
    assert actual_cargo == expected_cargo, f"cargo directories drift: expected={sorted(expected_cargo)} actual={sorted(actual_cargo)}"

    nested = [
        path
        for path in tracked("**/.github/dependabot.yml")
        if path != ".github/dependabot.yml"
    ]
    assert not nested, f"nested Dependabot configs are not active monorepo authority: {nested}"

    workflow = WORKFLOW.read_text(encoding="utf-8")
    jobs = yaml.safe_load(workflow)["jobs"]
    assert jobs["root-verification"]["name"] == "root-verification"
    assert "paths:" not in workflow
    assert "merge_group:" in workflow
    assert "github.event.merge_group.base_sha" in workflow
    assert "github.event.merge_group.head_sha" in workflow
    assert 'convergence_plan.py --base "$base" --head "$head"' in workflow
    assert '"verificationOwners"' in workflow
    assert '"queueVerifyTasks"' in workflow
    assert "affected_owners.py --base" not in workflow

    workflow_paths = sorted((ROOT / ".github" / "workflows").glob("*.yml")) + sorted(
        (ROOT / ".github" / "workflows").glob("*.yaml")
    )
    action_refs: list[tuple[str, str]] = []
    for workflow_path in workflow_paths:
        text = workflow_path.read_text(encoding="utf-8")
        refs = re.findall(r"^\s*-?\s*uses:\s*([^\s#]+)", text, flags=re.MULTILINE)
        action_refs.extend((workflow_path.name, ref) for ref in refs)
    # Local composite Actions can call external Actions; their transitively
    # consumed code has the same immutable source obligation as workflow steps.
    action_root = ROOT / ".github" / "actions"
    for action_path in sorted((*action_root.rglob("action.yml"), *action_root.rglob("action.yaml"))):
        action = yaml.safe_load(action_path.read_text(encoding="utf-8"))
        assert isinstance(action, dict) and isinstance(action.get("runs"), dict), (
            f"{action_path}: invalid Action metadata"
        )
        runs = action["runs"]
        if runs.get("using") != "composite":
            continue
        steps = runs.get("steps")
        assert isinstance(steps, list), f"{action_path}: composite steps must be a list"
        for step in steps:
            assert isinstance(step, dict), f"{action_path}: composite step must be a mapping"
            if "uses" in step:
                ref = step["uses"]
                assert isinstance(ref, str) and ref.strip(), (
                    f"{action_path}: composite uses must be a nonempty string"
                )
                action_refs.append((str(action_path), ref))
    assert action_refs, "root workflows have no external actions"
    floating = [
        f"{path}:{ref}"
        for path, ref in action_refs
        if not ref.startswith(("./", "$/")) and re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref) is None
    ]
    assert not floating, f"root workflows contain non-SHA action references: {floating}"
    assert "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in workflow
    # Root composite is a real consumer, not a duplicate historical version
    # registry. Keep full-SHA and cross-consumer coherence; a synchronized
    # reviewed native update can change the actual dependency.
    setup_ref = "./.github/actions/setup-root-verification"
    setup = yaml.safe_load((ROOT / setup_ref / "action.yml").read_text(encoding="utf-8"))
    assert setup["runs"]["using"] == "composite"
    mise_pins = [
        step["uses"] for step in setup["runs"]["steps"]
        if isinstance(step.get("uses"), str) and step["uses"].startswith("jdx/mise-action@")
    ]
    assert len(mise_pins) == 1 and re.fullmatch(r"jdx/mise-action@[0-9a-f]{40}", mise_pins[0]), (
        "root verification must use one SHA-pinned mise action"
    )
    mise_action_pin = mise_pins[0]
    mismatched_mise = [
        (path, ref) for path, ref in action_refs
        if ref.startswith("jdx/mise-action@") and ref != mise_action_pin
    ]
    assert not mismatched_mise, f"Mise action consumer pin drift: {mismatched_mise}"
    for job_name in ("root-preflight", "repo-mechanics", "owner-verification"):
        steps = jobs[job_name]["steps"]
        callers = [i for i, step in enumerate(steps) if step.get("uses") == setup_ref]
        assert len(callers) == 1, f"{job_name}: missing or duplicated setup consumer"
        assert not steps[callers[0]].get("if"), f"{job_name}: root setup must not be conditional"
        assert not steps[callers[0]].get("continue-on-error"), f"{job_name}: root setup failure must propagate"
        assert any(step.get("uses", "").startswith("actions/checkout@")
                   for step in steps[:callers[0]]), f"{job_name}: setup must follow checkout"
    assert "gitleaks/gitleaks-action@" not in workflow
    assert "run: mise run repo:secrets:verify" in workflow
    assert "run: tools/repo/check_tracked_secrets.sh" in workflow
    snapshot_scan = (ROOT / "tools/repo/check_tracked_secrets.sh").read_text()
    assert "archive --format=tar" in snapshot_scan
    assert "gitleaks dir --no-banner --redact=100 --timeout 120 ." in snapshot_scan

    runtime_release = RUNTIME_RELEASE_WORKFLOW.read_text(encoding="utf-8")
    assert (RUNTIME_RELEASE_WORKFLOW.name, mise_action_pin) in action_refs, (
        "Runtime release must consume the same SHA-pinned mise action"
    )
    for required in (
        'runtime-v*',
        'artifact-metadata: write',
        'attestations: write',
        'id-token: write',
        'services/runtime',
        'owner_commit',
        'ordivon-runtime-deploy prepare',
        'sourceOwnerPrefix',
        'actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6',
        'actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9',
    ):
        assert required in runtime_release, f"Runtime release workflow missing contract: {required}"

    refs = re.findall(
        r"(?m)^\s*uses:\s*anchore/sbom-action@([0-9a-f]{40})(?=\s|$)",
        runtime_release,
    )
    assert len(refs) == 1, "Runtime must use one SHA-pinned SBOM action"
    projects = verification_projects(ROOT)
    assert projects, "no verification projects discovered"
    # GitHub does not load CODEOWNERS files of 3 MB or more, even if every
    # textual rule is valid. Verify source bytes rather than false lexical
    # completeness over a file GitHub would ignore.
    assert CODEOWNERS.stat().st_size < 3_000_000, "CODEOWNERS exceeds GitHub 3 MB limit"
    codeowners = active_rooted_codeowners(CODEOWNERS.read_text(encoding="utf-8"))
    # The validated catch-all already covers every root; only explicit
    # overrides add routing information. Keep orphan overrides invalid.
    for root in codeowners:
        assert (ROOT / root.lstrip("/")).exists(), f"orphan CODEOWNERS rule: {root}"

    mise_path = ROOT / "mise.toml"
    mise = mise_path.read_text(encoding="utf-8")
    mise_config = tomllib.loads(mise)
    task_config = mise_config.get("task_config", {})
    assert task_config.get("cascade") is True, "root mise task config must cascade into owner configs"
    assert task_config.get("shell") == "bash -c", "root mise tasks must execute under Bash"
    assert 'gitleaks = "8.30.1"' in mise
    assert '[tasks."repo:secrets:verify"]' in mise
    assert "gitleaks git --no-banner --redact=100 --timeout 120 ." in mise
    assert "gitleaks dir --no-banner --redact=100 --timeout 120 ." in mise
    for project in projects:
        directory = ROOT / project.root
        assert directory.is_dir() and directory.resolve() == directory, (
            f"project root does not exist or is indirect: {project.name}={project.root}"
        )
        if project.name.startswith("//"):
            prefix = f"//{project.root.rstrip('/')}:"
            for task, source in dict.fromkeys((
                (project.task, project.task_source), (project.queue_task, project.queue_source)
            )):
                assert task.startswith(prefix), f"misbound native project task: {task}"
                role = task.removeprefix(prefix)
                path = ROOT / source
                check_project_source(path, directory, role)
                if not project_script(path):
                    tasks = tomllib.loads(path.read_text(encoding="utf-8")).get("tasks", {})
                    assert isinstance(tasks, dict) and isinstance(tasks.get(role), (str, list, dict)), (
                        f"missing native project task: {task}"
                    )
        else:
            for task in dict.fromkeys((project.task, project.queue_task)):
                row = mise_config.get("tasks", {}).get(task)
                assert isinstance(row, dict) and row.get("dir") == project.root.rstrip("/") and "run" in row, (
                    f"misbound root project task: {task}"
                )

    print(
        "github governance: valid "
        f"(uv={len(expected_uv)}, npm={len(npm_locks)}, cargo={len(expected_cargo)})"
    )
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
