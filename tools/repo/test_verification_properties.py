"""Behavioral laws at the actual repository verification selector and sharder."""
from collections import Counter
import json
from pathlib import Path
import sys
import tomllib

import pytest

from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_owner_shards
import convergence_plan

# Read the existing declarations independently of the selector under test.
# Never derive a generator or expected consumer list from the very graph
# construction whose omission we want to detect.
HERE = Path(__file__).resolve().parent
SEAMS = tomllib.loads((HERE / "dependency_contracts.toml").read_text(encoding="utf-8"))["seams"]
SOURCE_CONTRACTS = tuple(
    seam for seam in SEAMS if seam["kind"] in (
        "TEST_ONLY_SOURCE_CONTRACT", "BUILD_ONLY_TYPED_CONTRACT_PROJECTION",
    )
)
ROOTS: dict[str, str] = {}
TASKS_BY_OWNER: dict[str, str] = {}
# Root runners declare the project directory and canonical task together.
# Root aliases never add a queue obligation.
ROOT_TASKS = tomllib.loads((HERE.parents[1] / "mise.toml").read_text())["tasks"]
SOURCE_REGIONS = {
    path
    for region in tomllib.loads((HERE / "owners.toml").read_text())["source_regions"]
    for path in region["paths"]
}
for key, row in ROOT_TASKS.items():
    if key.partition(":")[2] == "verify" and isinstance(row, dict) and "dir" in row and "run" in row:
        if row["dir"] + "/" in SOURCE_REGIONS:
            continue
        project = "//" + row["dir"]
        assert project not in ROOTS, project
        ROOTS[project] = row["dir"] + "/"
        TASKS_BY_OWNER[project] = key
# A path-qualified dependency supplies its own expected project identity.
# Derive the oracle from both ends of the edge, independently of discovery.
for project in sorted({seam[end] for seam in SEAMS for end in ("from_owner", "to_owner")} - ROOTS.keys()):
    assert project.startswith("//"), project
    ROOTS[project] = project[2:] + "/"
    # Read the project declarations independently of both the selector and root shortcuts.
    marked = []
    for filename in ("mise.toml", ".mise.toml"):
        manifest = HERE.parents[1] / ROOTS[project] / filename
        if manifest.is_file():
            for role, row in tomllib.loads(manifest.read_text(encoding="utf-8")).get("tasks", {}).items():
                aliases = row.get("alias", []) if isinstance(row, dict) else []
                marked.extend(role for alias in ([aliases] if isinstance(aliases, str) else aliases)
                              if alias == "ci:verify")
    assert len(marked) <= 1 and set(marked) <= {"ci", "queue"}, project
    TASKS_BY_OWNER[project] = project + ":" + (marked[0] if marked else "verify")
TASKS = tuple(TASKS_BY_OWNER.values())
EXACT_SEAMS = tuple(
    seam for seam in SOURCE_CONTRACTS if seam.get("selection_scope") == "PATH"
)


def provider_fragment(seam):
    # Local package sources can name a directory without a trailing slash.
    # A build projection names an imported module and its physical source
    # separately. The latter is the independent path witness.
    literal = (
        seam["contract_ref"]
        if seam["kind"] == "BUILD_ONLY_TYPED_CONTRACT_PROJECTION"
        else seam["allowed_fragment"]
    )
    root = ROOTS[seam["to_owner"]]
    return root if literal == root.rstrip("/") else literal


PATH_CASES = tuple(sorted({
    fragment + ("verification-probe.py" if fragment.endswith("/") else "")
    for fragment in map(provider_fragment, EXACT_SEAMS)
} | {root + "verification-probe.py" for root in ROOTS.values()}
  | {root + name for root in ("domains/game/", "capabilities/media/")
     for name in ("package.json", "mise.toml", ".mise.toml", "mise.toml.bak")}
  | {"platform/security/services/gateway-authzen/sample.rego",
     "platform/security/services/gateway-authzen.backup/sample.rego"}
  | {"tools/repo/agent_plugin/test_materialize.py", "packages/composition/uv.lock"}
  | {seam["contract_ref"] for seam in SOURCE_CONTRACTS
     if seam["kind"] == "BUILD_ONLY_TYPED_CONTRACT_PROJECTION"}
  | {seam["source_glob"] for seam in SOURCE_CONTRACTS
     if seam["kind"] == "BUILD_ONLY_TYPED_CONTRACT_PROJECTION"}
  | {seam["contract_ref"] for seam in SEAMS
     if seam["kind"] == "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"}))

# Native Runtime/Harness test-only rules have a separate semantic
# declaration format. Restrict this independent oracle to the source
# contract provider roots, not those distinct native rules.
NATIVE_PROVIDER_ROOTS = tuple(sorted({
    ROOTS[seam["to_owner"]] for seam in SEAMS
    if seam["kind"] == "TEST_ONLY_NATIVE_RUNTIME_CONSUMER"
}))
SOURCE_CASES = tuple(
    path for path in PATH_CASES
    if any(path.startswith(ROOTS[seam["to_owner"]]) for seam in SOURCE_CONTRACTS)
    and not path.startswith(NATIVE_PROVIDER_ROOTS)
)


@pytest.mark.parametrize(("project", "root"), sorted(ROOTS.items()))
def test_declared_project_has_its_own_queue_route(project, root):
    path = root + ("mise.toml" if TASKS_BY_OWNER[project].startswith("//") else "verification-probe.py")
    plan = convergence_plan.build_plan(changed_files=[path])
    assert plan["directOwners"] == [project]
    selected = TASKS_BY_OWNER[project]
    verify = project + ":verify" if selected == project + ":queue" else selected
    assert plan["verifyTasks"].count(verify) == 1
    assert plan["queueVerifyTasks"].count(selected) == 1


def expected_source_consumers(paths):
    """Independent finite set oracle for the declared source-contract scope."""
    expected = set()
    for seam in SOURCE_CONTRACTS:
        fragment = provider_fragment(seam)
        provider_root = ROOTS[seam["to_owner"]]
        if seam["kind"] == "BUILD_ONLY_TYPED_CONTRACT_PROJECTION":
            # Gateway runs the native MCP server builder in addition to
            # projecting the two DTOs. Its imports cover the Host package,
            # including postgres_bounds.py, also consumed by Skills.
            assert seam["selection_scope"] == "PATH"
            package = Path(fragment).parent
            fragment = package.parent.as_posix() + "/"
            assert fragment == provider_root + "src/"
        assert seam["selection_scope"] == "PATH"
        if seam["source_glob"] == "platform/workstation/tests/test_workstation_consequences.py":
            inputs = {provider_root + name for name in ("package.json", "mise.toml", ".mise.toml")}
            relevant = bool(inputs.intersection(paths))
        else:
            location = HERE.parents[1] / fragment
            relevant = any(
                path == fragment or (location.is_dir() and location in (HERE.parents[1] / path).parents)
                for path in paths
            )
        if relevant:
            expected.add(seam["from_owner"])
    return expected


@pytest.mark.parametrize("path", SOURCE_CASES)
def test_every_declared_source_consumer_has_independent_witness(path):
    plan = convergence_plan.build_plan(changed_files=[path])
    expected = expected_source_consumers([path])
    assert set(plan["taskLocalTestConsumers"]) == expected
    assert {TASKS_BY_OWNER[owner] for owner in expected} <= set(plan["queueVerifyTasks"])


@settings(max_examples=80, deadline=None, derandomize=True)
@given(st.lists(st.sampled_from(SOURCE_CASES), min_size=1, max_size=6, unique=True))
def test_declared_source_consumers_compose_as_set_union(paths):
    expected = expected_source_consumers(paths)
    for variants in (paths, ["./" + path for path in reversed(paths)]):
        plan = convergence_plan.build_plan(changed_files=variants)
        assert set(plan["taskLocalTestConsumers"]) == expected
        assert {TASKS_BY_OWNER[owner] for owner in expected} <= set(plan["queueVerifyTasks"])
        assert plan["changedPaths"] == variants



def selection(paths):
    plan = convergence_plan.build_plan(changed_files=paths)
    return (
        plan["directOwners"], plan["verificationOwners"],
        plan["taskLocalTestConsumers"], plan["queueVerifyTasks"],
    )


def test_network_formal_consumes_only_exact_management_units():
    # Read the proof inputs independently of the declared dependency edges.
    bindings = HERE.parents[1] / "platform/network/tests/control-plane-source-bindings.json"
    units = json.loads(bindings.read_text(encoding="utf-8"))["managementUnits"]
    paths = {unit["sourcePath"] for unit in units}
    assert len(paths) == len(units) == 3
    network, = (name for name, root in ROOTS.items() if root == "platform/network/")
    for path in sorted(paths):
        exact = convergence_plan.build_plan(changed_files=[path])
        adjacent = convergence_plan.build_plan(changed_files=[path + ".old"])
        # OrdivonR21.impact_relabel_test_delta adds a test, never a product edge.
        for key in ("directOwners", "scopeIds", "declaredInteractionEdges"):
            assert exact[key] == adjacent[key]
        assert set(exact["taskLocalTestConsumers"]) == set(adjacent["taskLocalTestConsumers"]) | {network}
        assert exact["queueVerifyTasks"].count(TASKS_BY_OWNER[network]) == 1
        assert network not in adjacent["verificationOwners"]
        assert set(exact["verificationOwners"]) == set(adjacent["verificationOwners"]) | {network}


def test_exact_finance_consumer_survives_equivalent_path():
    path = "domains/finance/scripts/strategic_contribution_brief.py"
    original = selection([path])
    assert "//packages/composition:verify" in original[3]
    assert selection(["./" + path]) == original


@settings(max_examples=100, deadline=None, derandomize=True)
@given(
    st.lists(st.sampled_from(PATH_CASES), min_size=1, max_size=5, unique=True),
    st.lists(st.sampled_from(["prefix", "inner-dot", "double-slash"]), min_size=1, max_size=6),
)
def test_path_alias_preserves_consumer_selection(paths, aliases):
    # Equivalent path transformations compose. Test every prefix of the
    # generated trajectory, not only a single normalization example.
    expected = selection(paths)
    current = paths
    for alias in aliases:
        if alias == "prefix":
            current = ["./" + path for path in current]
        elif alias == "inner-dot":
            current = [path.replace("/", "/./", 1) for path in current]
        else:
            current = [path.replace("/", "//", 1) for path in current]
        assert selection(current) == expected
    assert selection(list(reversed(current))) == expected


@settings(max_examples=80, deadline=None, derandomize=True)
@given(st.lists(st.sampled_from(PATH_CASES), min_size=1, max_size=6, unique=True))
def test_verification_closure_is_invariant_under_project_relabeling(paths):
    # OrdivonR21.impact_relabel over the actual graph. Use physical roots as
    # labels and solve by set iteration independently of the production BFS.
    plan = convergence_plan.build_plan(changed_files=paths)
    assert plan["queueClass"] == "SCOPED"
    projects = convergence_plan.affected_owners.verification_projects()
    roots = {p.name: p.root for p in projects}
    tasks = {p.queue_task: p.root for p in projects}
    assert len(set(roots.values())) == len(roots) == len(tasks) == len(projects)
    graph = convergence_plan.load_dependency_graph(owners=projects)
    edges = {(roots[a], roots[b]) for a, neighbors in graph.items() for b in neighbors}
    reached = {roots[name] for name in plan["directOwners"]}
    while more := {b for a, b in edges if a in reached} - reached:
        reached.update(more)
    reached.update(roots[name] for name in plan["taskLocalTestConsumers"])
    assert sorted(reached) == sorted(roots[name] for name in plan["verificationOwners"])
    assert sorted(reached) == sorted(tasks[task] for task in plan["queueVerifyTasks"])


@settings(max_examples=50, deadline=None, derandomize=True)
@given(st.lists(st.sampled_from(PATH_CASES), min_size=1, max_size=4, unique=True),
       st.sets(st.sampled_from(("apps", "packages", "services")), min_size=1))
def test_isolated_verifiers_extend_impact_without_changing_other_consumers(paths, groups):
    # The OrdivonR21.impact_add_closed_roots case with no new dependency seams.
    selector = convergence_plan.affected_owners
    old = selector.verification_projects()
    roots = {p.root for p in old}
    suffix = 0
    while any(f"{g}/probe-{suffix}/" in roots for g in groups):
        suffix += 1
    added = tuple(
        selector.Owner(f"//{path}", f"{path}/", f"//{path}:verify", f"//{path}:verify")
        for path in (f"{g}/probe-{suffix}" for g in sorted(groups))
    )
    original = convergence_plan.build_plan(changed_files=paths, owners=old)
    extended = convergence_plan.build_plan(
        changed_files=paths + [p.root + "mise.toml" for p in added], owners=old + added,
    )
    assert extended["verificationOwners"] == sorted(
        original["verificationOwners"] + [p.name for p in added]
    )
    assert Counter(extended["queueVerifyTasks"]) == Counter(
        original["queueVerifyTasks"] + [p.queue_task for p in added]
    )
    assert extended["taskLocalTestConsumers"] == original["taskLocalTestConsumers"]


@settings(max_examples=160, deadline=None, derandomize=True)
@given(st.lists(st.sampled_from(TASKS), unique=True),
       st.integers(min_value=1, max_value=ci_owner_shards.MAX_SHARDS),
       st.booleans(), st.data(), st.integers(min_value=1, max_value=100))
def test_sharding_is_a_lossless_order_independent_partition(tasks, count, formal, data, scale):
    selected = tasks + (["formal:verify"] if formal else [])
    weights = data.draw(st.fixed_dictionaries({
        task: st.integers(min_value=1, max_value=10**6) for task in tasks
    }))
    permutation = list(data.draw(st.permutations(selected)))
    for scenario in (None, weights):
        rows = ci_owner_shards.shard_queue(selected, count, task_weights=scenario)["include"]
        assert 1 <= len(rows) <= count
        assert len({row["shard"] for row in rows}) == len(rows)
        assert all(0 <= row["shard"] < count for row in rows)
        assert Counter(task for row in rows for task in row["tasks"]) == Counter(tasks)
        assert rows == ci_owner_shards.shard_queue(list(reversed(selected)), count, task_weights=scenario)["include"]
        assert rows == ci_owner_shards.shard_queue(permutation, count, task_weights=scenario)["include"]
        if not tasks:
            assert rows == [{"shard": 0, "tasks": []}]
    rows = ci_owner_shards.shard_queue(selected, count, task_weights=weights)["include"]
    assert rows == ci_owner_shards.shard_queue(
        permutation, count, task_weights={task: weight * scale for task, weight in weights.items()}
    )["include"]
    if tasks:
        loads = [sum(weights[task] for task in row["tasks"]) for row in rows]
        assert sum(loads) == sum(weights.values())
        assert count * max(loads) <= sum(weights.values()) + (count - 1) * max(weights.values())


def test_root_pytest_lane_uses_native_execution_under_ambient_controls(tmp_path):
    """Exercise the actual declared invocation with an independent execution marker."""
    import os
    import shlex
    import subprocess
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    command = tomllib.loads((root / "mise.toml").read_text())["tasks"]["repo:ci"]["run"]
    lanes = [shlex.split(line) for line in command.splitlines()
             if "python -m pytest" in line]
    assert len(lanes) == 1
    lane = lanes[0]
    # Keep the native executable/flags as declared; substitute only the test
    # operand for a disposable independent oracle, not the runner itself.
    assert "tools/repo/test_verification_properties.py" in lane
    # The R1 lane can place other explicit test files before this file.
    first_test = min(i for i, arg in enumerate(lane) if arg.startswith("tools/repo/test_"))
    assert all(arg.endswith(".py") for arg in lane[first_test:])
    prefix = lane[:first_test]
    marker = tmp_path / "executed"
    fixture = tmp_path / "test_independent_oracle.py"
    fixture.write_text(
        "from pathlib import Path\n"
        "from hypothesis import given, strategies as st\n"
        "@given(st.integers(min_value=0, max_value=1))\n"
        "def test_actual_execution(value):\n"
        "    Path(" + repr(str(marker)) + ").write_text('executed')\n"
        "    assert value in (0, 1)\n"
    )
    hostile = {**os.environ, "PYTEST_ADDOPTS": "--collect-only",
               "PYTEST_PLUGINS": "nonexistent_ordivon_ambient_plugin",
               "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    good = subprocess.run(prefix + [str(fixture)], cwd=root, env=hostile,
                          capture_output=True, text=True, timeout=90)
    assert good.returncode == 0, good.stdout + good.stderr
    assert marker.read_text() == "executed"
    marker.unlink()
    with fixture.open("a") as out:
        out.write("\ndef test_independent_failing_sentinel():\n    assert False\n")
    bad = subprocess.run(prefix + [str(fixture)], cwd=root, env=hostile,
                         capture_output=True, text=True, timeout=90)
    assert bad.returncode == 1, bad.stdout + bad.stderr
    assert "test_independent_failing_sentinel" in bad.stdout
    assert marker.read_text() == "executed"
