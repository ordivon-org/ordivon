"""Behavioral laws at the actual repository verification selector and sharder."""
from collections import Counter
from pathlib import Path
import sys
import tomllib

import pytest

from hypothesis import example, given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ci_owner_shards
import convergence_plan
import convergence_pressure

# Read the existing declarations independently of the selector under test.
# Never derive a generator or expected consumer list from the very graph
# construction whose omission we want to detect.
HERE = Path(__file__).resolve().parent
OWNERS = tomllib.loads((HERE / "owners.toml").read_text(encoding="utf-8"))["owners"]
SEAMS = tomllib.loads((HERE / "dependency_contracts.toml").read_text(encoding="utf-8"))["seams"]
SOURCE_CONTRACTS = tuple(
    seam for seam in SEAMS if seam["kind"] == "TEST_ONLY_SOURCE_CONTRACT"
)
ROOTS = {owner["name"]: owner["root"] for owner in OWNERS}
TASKS_BY_OWNER = {
    owner["name"]: owner.get("queue_verify_task", owner["verify_task"])
    for owner in OWNERS
}
TASKS = tuple(TASKS_BY_OWNER.values())
EXACT_SEAMS = tuple(
    seam for seam in SOURCE_CONTRACTS if seam.get("selection_scope") == "PATH"
)
PATH_CASES = tuple(sorted({
    seam["allowed_fragment"] + (
        "verification-probe.py" if seam["allowed_fragment"].endswith("/") else ""
    )
    for seam in EXACT_SEAMS
} | {root + "verification-probe.py" for root in ROOTS.values()}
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


def expected_source_consumers(paths):
    """Independent finite set oracle for the declared source-contract scope."""
    expected = set()
    for seam in SOURCE_CONTRACTS:
        fragment = seam["allowed_fragment"]
        provider_root = ROOTS[seam["to_owner"]]
        if seam.get("selection_scope", "OWNER") == "OWNER":
            relevant = any(path.startswith(provider_root) for path in paths)
        else:
            relevant = any(
                path == fragment or (fragment.endswith("/") and path.startswith(fragment))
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


def test_exact_finance_consumer_survives_equivalent_path():
    path = "domains/capital/scripts/strategic_contribution_brief.py"
    original = selection([path])
    assert "composition:verify" in original[3]
    assert selection(["./" + path]) == original


@settings(max_examples=80, deadline=None, derandomize=True)
@given(st.lists(st.sampled_from(PATH_CASES), min_size=1, max_size=5, unique=True),
       st.sampled_from(["prefix", "inner-dot", "double-slash"]))
def test_path_alias_preserves_consumer_selection(paths, alias):
    def transform(path):
        if alias == "prefix":
            return "./" + path
        if alias == "inner-dot":
            return path.replace("/", "/./", 1)
        return path.replace("/", "//", 1)
    assert selection([transform(path) for path in paths]) == selection(paths)


@settings(max_examples=80, deadline=None, derandomize=True)
@given(st.lists(st.sampled_from(TASKS), unique=True),
       st.integers(min_value=1, max_value=ci_owner_shards.MAX_SHARDS),
       st.booleans())
def test_sharding_is_a_lossless_order_independent_partition(tasks, count, formal):
    selected = tasks + (["formal:verify"] if formal else [])
    rows = ci_owner_shards.shard_queue(selected, count)["include"]
    assert 1 <= len(rows) <= count
    assert len({row["shard"] for row in rows}) == len(rows)
    assert Counter(task for row in rows for task in row["tasks"]) == Counter(tasks)
    assert rows == ci_owner_shards.shard_queue(list(reversed(selected)), count)["include"]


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
    assert all(arg.endswith(".py") or arg == "studies/data-lifecycle/tests"
               for arg in lane[first_test:])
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

# SourceCut evidence is a partial equivalence relation over a typed provider
# observation.  Test the partition law independently of the implementation.
PR_STATES = ("OPEN", "CLOSED", "MERGED")
PR_OIDS = tuple(f"{value:040x}" for value in (0, 10, 11, 12))


def source_snapshot(rows, complete):
    return {
        "kind": "ordivon.gh-pr-sourcecut-snapshot",
        "observedAt": "2026-10-25T14:20:00Z",
        "coverage": {"complete": complete, "stateFilter": "all"},
        "pullRequests": rows,
    }


@settings(max_examples=150, deadline=None, derandomize=True)
@given(st.lists(st.tuples(st.sampled_from(PR_OIDS), st.sampled_from(PR_OIDS),
                          st.sampled_from(PR_STATES)), max_size=12),
       st.booleans())
@example([(PR_OIDS[1], PR_OIDS[2], "OPEN"),
          (PR_OIDS[2], PR_OIDS[2], "OPEN")], True)
@example([(PR_OIDS[1], PR_OIDS[2], "OPEN"),
          (PR_OIDS[1], PR_OIDS[2], "MERGED")], False)
@example([(PR_OIDS[1], PR_OIDS[2], "OPEN")], False)
def test_sourcecut_partition_is_exact_and_representation_invariant(cuts, complete):
    rows = [
        {"number": index, "baseRefOid": base, "headRefOid": head, "state": state}
        for index, (base, head, state) in enumerate(cuts, 1)
    ]
    # Independent pairwise relation, not a duplicate of the grouping algorithm.
    expected_pairs = {
        (i + 1, j + 1)
        for i, left in enumerate(cuts)
        for j, right in enumerate(cuts)
        if i < j and left[:2] == right[:2]
    }
    expected_status = ("PROVEN" if expected_pairs else
                       "NOT_PROVEN" if complete else "INSUFFICIENT_EVIDENCE")
    original = convergence_pressure.pr_source_duplication_gate(source_snapshot(rows, complete))
    transformed = [{**row, "baseRefOid": row["baseRefOid"].upper(),
                    "headRefOid": row["headRefOid"].upper()} for row in reversed(rows)]
    assert convergence_pressure.pr_source_duplication_gate(
        source_snapshot(transformed, complete)) == original
    groups = original["evidence"]["duplicateGroups"]
    seen = set()
    for group in groups:
        members = group["pullRequests"]
        assert len(members) >= 2
        for member in members:
            number = member["number"]
            assert number not in seen
            seen.add(number)
            base, head, state = cuts[number - 1]
            assert (group["baseRefOid"], group["headRefOid"], member["state"]) == (base, head, state)
    actual_pairs = {
        (left["number"], right["number"])
        for group in groups
        for left in group["pullRequests"]
        for right in group["pullRequests"]
        if left["number"] < right["number"]
    }
    assert actual_pairs == expected_pairs
    assert original["status"] == expected_status
    assert original["evidence"]["deleteAuthority"] == "NONE"
    assert original["allowedExperiments"] == []


JSON_ATOMS = st.none() | st.booleans() | st.integers() | st.text(max_size=20)
JSON_VALUES = st.recursive(JSON_ATOMS, lambda children:
    st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=8), children, max_size=3),
    max_leaves=8)


@settings(max_examples=250, deadline=None, derandomize=True)
@given(st.sampled_from(("state", "stateFilter", "number", "headRefOid",
                        "baseRefOid", "observedAt", "complete", "coverage")), JSON_VALUES)
@example("state", "READY")
@example("coverage", None)
@example("state", [])
@example("stateFilter", {})
@example("number", True)
@example("number", 2)
@example("headRefOid", "unresolved")
@example("observedAt", "2026-10-25T14:20:00")
@example("observedAt", "yesterday")
@example("observedAt", "")
def test_sourcecut_json_boundary_returns_typed_unknown_not_exception(field, value):
    # Two real duplicate identities; any malformed field must invalidate the
    # entire observation, even though the remaining records prove a collision.
    rows = [{"number": n, "baseRefOid": PR_OIDS[1], "headRefOid": PR_OIDS[2],
             "state": "MERGED"} for n in (1, 2)]
    snapshot = source_snapshot(rows, True)
    if field == "coverage":
        snapshot.pop("coverage")
        valid = False
    elif field in ("stateFilter", "complete"):
        snapshot["coverage"][field] = value
        valid = type(value) is bool if field == "complete" else value in ("all", "open")
    elif field == "observedAt":
        from datetime import datetime
        try:
            time = datetime.fromisoformat(value)
            valid = time.utcoffset() is not None
        except (ValueError, TypeError, AttributeError):
            valid = False
        snapshot[field] = value
    else:
        rows[0][field] = value
        if field == "number":
            valid = type(value) is int and value > 0 and value != 2
        elif field == "state":
            valid = value in PR_STATES
        else:
            import re
            valid = isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{40}", value) is not None
    result = convergence_pressure.pr_source_duplication_gate(snapshot)
    assert result["status"] in ("PROVEN", "NOT_PROVEN", "INSUFFICIENT_EVIDENCE")
    assert result["allowedExperiments"] == []
    if not valid:
        assert result["status"] == "INSUFFICIENT_EVIDENCE"
