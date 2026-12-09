"""Consumer invariants for the existing graphlib-backed LEGO DAG operator.

Native Hypothesis explores graph shapes and representation permutations;
independent exhaustive and long-chain witnesses retain their distinct coverage.
"""

import copy

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_cognitive_circuit_r1 import valid_manifest

from ordivon_composition import cognitive_circuit_r1 as compiler
from ordivon_composition.cognitive_circuit_r1 import (
    CircuitContractError,
    compile_manifest,
)


def _manifest_for_graph(count: int, edges: set[tuple[int, int]]) -> dict:
    manifest = valid_manifest()
    manifest["stages"] = [
        {
            "id": f"stage:{index:02d}",
            "ownerId": "research",
            "responsibility": f"Verify independent operator {index}.",
            "dependsOn": [
                f"stage:{parent:02d}" for child, parent in sorted(edges) if child == index
            ],
            "methodBindings": [],
            "capabilityBindings": [],
            "inputs": [],
            "outputs": [],
        }
        for index in range(count)
    ]
    manifest["edges"] = []
    manifest["gateRequirements"] = []
    return manifest


def _assert_valid_topological_projection(manifest: dict, order: list[str]) -> None:
    stages = manifest["stages"]
    expected = {stage["id"] for stage in stages}
    assert len(order) == len(expected)
    assert set(order) == expected
    positions = {stage_id: index for index, stage_id in enumerate(order)}
    for stage in stages:
        for parent in stage["dependsOn"]:
            assert positions[parent] < positions[stage["id"]]


@settings(max_examples=64, deadline=None)
@given(count=st.integers(min_value=1, max_value=24), data=st.data())
def test_dag_projection_respects_dependencies_and_representation(count, data):
    possible = [(child, parent) for child in range(count) for parent in range(child)]
    edges = data.draw(st.sets(st.sampled_from(possible))) if possible else set()
    manifest = _manifest_for_graph(count, edges)
    # Vertex labels need not encode the dependency order.
    labels = [row["id"] for row in manifest["stages"]]
    renaming = dict(zip(labels, data.draw(st.permutations(labels)), strict=True))
    for row in manifest["stages"]:
        row["id"] = renaming[row["id"]]
        row["dependsOn"] = [renaming[parent] for parent in row["dependsOn"]]
    order = compile_manifest(manifest)["stageOrder"]
    _assert_valid_topological_projection(manifest, order)
    # Check canonical priority independently of graphlib and heap operations.
    parents = {row["id"]: set(row["dependsOn"]) for row in manifest["stages"]}
    completed = set()
    for stage in order:
        ready = [
            name for name, deps in parents.items() if name not in completed and deps <= completed
        ]
        assert stage == min(ready)
        completed.add(stage)
    reshuffled = copy.deepcopy(manifest)
    reshuffled["stages"] = list(data.draw(st.permutations(reshuffled["stages"])))
    for stage in reshuffled["stages"]:
        stage["dependsOn"] = list(data.draw(st.permutations(stage["dependsOn"])))
    assert compile_manifest(reshuffled)["stageOrder"] == order


@settings(max_examples=32, deadline=None)
@given(count=st.integers(min_value=1, max_value=24), data=st.data())
def test_invalid_graph_dependencies_fail_closed(count, data):
    # A directed cycle of arbitrary length, including a self-loop.
    cyclic = _manifest_for_graph(count, {(i, (i - 1) % count) for i in range(count)})
    with pytest.raises(CircuitContractError):
        compile_manifest(cyclic)
    unknown = _manifest_for_graph(count, set())
    index = data.draw(st.integers(min_value=0, max_value=count - 1))
    unknown["stages"][index]["dependsOn"] = ["stage:missing"]
    with pytest.raises(CircuitContractError):
        compile_manifest(unknown)


def test_long_acyclic_lego_dependency_chain_is_valid_without_recursion() -> None:
    # The schema permits unbounded stage counts. A legal dependency chain must
    # not be rejected by the Python call-stack limit of a handwritten DFS.
    manifest = valid_manifest()
    manifest["edges"] = []
    manifest["gateRequirements"] = []
    manifest["stages"] = [
        {
            "id": f"stage:{n:04}",
            "ownerId": "research",
            "responsibility": f"Independent consumer {n}",
            "dependsOn": [f"stage:{n - 1:04}"] if n else [],
            "methodBindings": [],
            "capabilityBindings": [],
            "inputs": [],
            "outputs": [],
        }
        for n in range(1500)
    ]
    projection = compile_manifest(manifest)
    assert projection["stageOrder"] == [f"stage:{n:04}" for n in range(1500)]


def test_long_dependency_chain_cycle_fails_as_contract_error() -> None:
    manifest = _manifest_for_graph(1, set())
    manifest["stages"] = [
        {
            "id": f"stage:{n:04}",
            "ownerId": "research",
            "responsibility": f"Independent consumer {n}",
            "dependsOn": [f"stage:{n - 1:04}"] if n else [],
            "methodBindings": [],
            "capabilityBindings": [],
            "inputs": [],
            "outputs": [],
        }
        for n in range(1500)
    ]
    manifest["stages"][0]["dependsOn"] = ["stage:1499"]
    with pytest.raises(CircuitContractError, match="dependency cycle"):
        compile_manifest(manifest)


def test_ready_successor_precedes_unrelated_late_root() -> None:
    """Canonical topological priority must survive replacing the DAG engine."""
    manifest = _manifest_for_graph(3, set())
    manifest["stages"] = [
        {**manifest["stages"][0], "id": "stage:z", "dependsOn": []},
        {**manifest["stages"][1], "id": "stage:a", "dependsOn": []},
        {**manifest["stages"][2], "id": "stage:b", "dependsOn": ["stage:a"]},
    ]
    assert compile_manifest(manifest)["stageOrder"] == [
        "stage:a",
        "stage:b",
        "stage:z",
    ]


def test_all_three_node_directed_graphs_match_permutation_oracle() -> None:
    """Bounded exhaustive LEGO graph proof independent of graphlib's algorithm.

    All 2^(3*2) labeled directed loop-free relations are enumerated. A graph
    is a DAG iff a permutation can place each producer before its consumer.
    The production graphlib operator must accept exactly those cases and
    project their lexicographically minimal valid ordering.
    """
    from itertools import permutations

    names = ("stage:a", "stage:b", "stage:c")
    possible_edges = [(target, source) for target in names for source in names if target != source]
    template = valid_manifest()
    dag_count = 0
    cycle_count = 0
    for mask in range(1 << len(possible_edges)):
        edges = [edge for index, edge in enumerate(possible_edges) if mask & (1 << index)]
        manifest = copy.deepcopy(template)
        stages = []
        for name in names:
            stage = copy.deepcopy(template["stages"][0])
            stage.update(
                id=name,
                ownerId=name.replace("stage:", "owner:"),
                dependsOn=[source for target, source in edges if target == name],
            )
            stages.append(stage)
        manifest["stages"] = stages
        manifest["edges"] = []
        manifest["gateRequirements"] = []

        valid_orders = [
            permutation
            for permutation in permutations(names)
            if all(
                permutation.index(source) < permutation.index(target) for target, source in edges
            )
        ]
        if not valid_orders:
            cycle_count += 1
            with pytest.raises(CircuitContractError, match="dependency cycle"):
                compile_manifest(manifest)
            continue

        dag_count += 1
        expected = list(min(valid_orders))
        assert compile_manifest(manifest)["stageOrder"] == expected
        manifest["stages"].reverse()
        assert compile_manifest(manifest)["stageOrder"] == expected

    assert (dag_count, cycle_count) == (25, 39)


def test_compile_discharges_dag_validation_once_not_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    """One canonical validated linear extension feeds the compiled projection.

    The public standalone validation contract still returns None. A compiled
    manifest must not repeat its already-validated graph kernel unnecessarily.
    """
    native = compiler._topological_order
    calls: list[int] = []

    def bound_once(rows: list[dict]) -> list[str]:
        calls.append(len(rows))
        return native(rows)

    monkeypatch.setattr(compiler, "_topological_order", bound_once)
    manifest = _manifest_for_graph(24, {(i, i - 1) for i in range(1, 24)})
    assert compiler.validate_manifest(manifest) is None
    calls.clear()
    compiled = compiler.compile_manifest(manifest)
    _assert_valid_topological_projection(manifest, compiled["stageOrder"])
    assert calls == [len(manifest["stages"])]


@settings(max_examples=100, derandomize=True, database=None, deadline=None)
@given(count=st.integers(min_value=3, max_value=16), data=st.data())
def test_canonical_order_is_invariant_under_transitive_dependency_representation(count, data):
    # Force a nontrivial implied edge in every generated graph.
    possible = [(child, parent) for child in range(count) for parent in range(child)]
    edges = data.draw(st.sets(st.sampled_from(possible))) | {(2, 1), (1, 0)}
    # Independently compute reachability by set propagation in known DAG order.
    ancestors = [set() for _ in range(count)]
    for child in range(count):
        for target, parent in edges:
            if target == child:
                ancestors[child].add(parent)
                ancestors[child].update(ancestors[parent])
    closure = {(child, parent) for child, parents in enumerate(ancestors) for parent in parents}
    reduction = {
        (child, parent)
        for child, parent in closure
        if not any(parent in ancestors[mid] for mid in ancestors[child] if mid != parent)
    }
    labels = [f"stage:{index:02d}" for index in range(count)]
    renaming = dict(zip(labels, data.draw(st.permutations(labels)), strict=True))

    def order_for(relation):
        manifest = _manifest_for_graph(count, relation)
        for row in manifest["stages"]:
            row["id"] = renaming[row["id"]]
            row["dependsOn"] = [renaming[parent] for parent in row["dependsOn"]]
        order = compile_manifest(manifest)["stageOrder"]
        _assert_valid_topological_projection(manifest, order)
        return order

    original = order_for(edges)
    assert order_for(closure) == original
    assert order_for(reduction) == original
