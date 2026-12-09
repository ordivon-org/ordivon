from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_host_v2.work_inputs import (
    ActorKind,
    ActorRefInput,
    WorkCreateInput,
    WorkRelationInput,
    WorkRelationKind,
    WorkSnapshotInput,
)

ROOT = Path(__file__).parents[1]


def _snapshot() -> WorkSnapshotInput:
    return WorkSnapshotInput(
        objective="prove Work Graph semantics",
        frontier="SWF10-SWF13",
        established=["stable identity"],
        unresolved=["database vertical"],
        constraints=["no authority leakage"],
        next_actions=["run destroyers"],
        reference_refs=["runtime:job:example"],
    )


@given(revision=st.one_of(st.integers(), st.floats(), st.text(max_size=8), st.none()))
@settings(max_examples=100, deadline=None, derandomize=True)
@example(revision=True)
@example(revision=False)
@example(revision=1.0)
@example(revision=2.0)
@example(revision="1")
@example(revision=-1)
@example(revision=0)
@example(revision=1)
@example(revision=2)
@example(revision=None)
@example(revision=(1 << 53) - 2)
@example(revision=(1 << 53) - 1)
@example(revision=1 << 53)
def test_work_revision_interval_at_native_boundary(revision) -> None:
    from ordivon_host_v2 import work_store
    from ordivon_host_v2.work_queries import WorkReadQueries
    from ordivon_host_v2.work_store import WorkStore

    class ConnectionReached(Exception):
        pass

    def checkout(*_args, **_kwargs):
        raise ConnectionReached

    # Reads may select the current revision; CAS must leave room for its successor.
    exact = type(revision) is int
    read_valid = revision is None or (exact and 1 <= revision <= (1 << 53) - 1)
    cas_valid = exact and 1 <= revision < (1 << 53) - 1
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(work_store.psycopg, "connect", checkout)
        store = WorkStore("postgresql://unused.invalid/host")
        for read in (WorkReadQueries(checkout).get_work, store.get_work):
            with pytest.raises(
                ConnectionReached if read_valid else ValueError,
                match=None if read_valid else "revision",
            ):
                read("work:type-cas", revision=revision)
        with pytest.raises(
            ConnectionReached if cas_valid else ValueError,
            match=None if cas_valid else "expected_revision",
        ):
            store.commit_snapshot(
                "work:type-cas",
                expected_revision=revision,
                snapshot=_snapshot(),
                actor_ref="actor:agent:a17",
                client_request_id="typed-revision",
            )


def test_actor_ref_is_stable_reference_not_identity_claim() -> None:
    actor = ActorRefInput(actor_ref="actor:agent:a17", actor_kind=ActorKind.AGENT)
    assert actor.actor_ref == "actor:agent:a17"
    with pytest.raises(ValueError):
        ActorRefInput(actor_ref="anonymous", actor_kind=ActorKind.AGENT)


def test_work_snapshot_uses_complete_explicit_shape() -> None:
    payload = _snapshot().canonical_payload()
    assert payload["objective"] == "prove Work Graph semantics"
    assert payload["nextActions"] == ["run destroyers"]
    assert payload["referenceRefs"] == ["runtime:job:example"]
    assert "priority" not in payload
    assert "owner" not in payload
    assert "authority" not in payload


def test_work_create_does_not_embed_social_space() -> None:
    value = WorkCreateInput(
        work_ref="work:paper2:pilot-r6",
        kind="investigation",
        actor_ref="actor:agent:a17",
        initial_snapshot=_snapshot(),
    )
    dumped = value.model_dump(mode="json")
    assert "space" not in dumped
    assert "participants" not in dumped
    assert "messages" not in dumped


def test_work_relation_rejects_self_relation() -> None:
    relation = WorkRelationInput(
        source_work_ref="work:x",
        relation=WorkRelationKind.DEPENDS_ON,
        target_work_ref="work:x",
        actor_ref="actor:agent:a17",
    )
    with pytest.raises(ValueError):
        relation.validate_not_self_relation()


def test_work_relation_vocabulary_stays_small_and_non_authoritative() -> None:
    assert {item.value for item in WorkRelationKind} == {
        "parent_of",
        "depends_on",
        "blocks",
        "relates_to",
    }


def test_work_graph_migration_has_no_legacy_task_or_board_dependency() -> None:
    text = (ROOT / "migrations" / "versions" / "0006_social_work_fabric_work_graph.py").read_text()
    schema = text.split('_SCHEMA_V6_DELTA = r"""', 1)[1].split('"""', 1)[0]
    assert "REFERENCES tasks" not in schema
    assert "REFERENCES board_messages" not in schema
    assert "CREATE TABLE actor_refs" in schema
    assert "CREATE TABLE works" in schema
    assert "CREATE TABLE work_snapshots" in schema
    assert "CREATE TABLE work_relations" in schema


def test_work_store_contract_never_claims_priority_assignment_or_effect_authority() -> None:
    text = "\n".join(
        (ROOT / "src" / "ordivon_host_v2" / name).read_text()
        for name in ("work_store.py", "work_queries.py")
    )
    forbidden_sql_fields = ("priority", "assignee", "winner", "vote_count", "effect_authority")
    sql_lines = [
        line.lower()
        for line in text.splitlines()
        if "select " in line.lower() or "insert " in line.lower() or "update " in line.lower()
    ]
    sql = "\n".join(sql_lines)
    for field in forbidden_sql_fields:
        assert field not in sql


def test_work_list_limit_requires_exact_integer_before_db(monkeypatch) -> None:
    """CEGAR counterexamples: numeric equivalence is not a typed limit."""
    from decimal import Decimal
    from fractions import Fraction

    from ordivon_host_v2 import work_store
    from ordivon_host_v2.work_store import WorkStore

    def forbidden_connection(*_args, **_kwargs):
        raise AssertionError("invalid Host Work list limit must not reach PostgreSQL")

    monkeypatch.setattr(work_store.psycopg, "connect", forbidden_connection)
    store = WorkStore("postgresql://unused.invalid/host")
    invalid_limits = (True, False, 1.0, 2.0, Decimal("1"), Fraction(1, 1), 0, -1, 201)
    for limit in invalid_limits:
        with pytest.raises(ValueError, match="limit must be"):
            store.list_works(limit=limit)


def test_work_list_limit_exact_integer_contract_property(monkeypatch) -> None:
    """Bounded exhaustive predicate plus actual no-database-entry check."""
    from ordivon_host_v2 import work_store
    from ordivon_host_v2.work_store import WorkStore

    class ConnectionReached(Exception):
        pass

    def witness_connection(*_args, **_kwargs):
        raise ConnectionReached

    monkeypatch.setattr(work_store.psycopg, "connect", witness_connection)
    store = WorkStore("postgresql://unused.invalid/host")
    for limit in range(-2, 204):
        if 1 <= limit <= 200:
            with pytest.raises(ConnectionReached):
                store.list_works(limit=limit)
        else:
            with pytest.raises(ValueError, match="limit must be"):
                store.list_works(limit=limit)


def test_work_list_limit_property_rejects_noninteger_numeric_aliases(monkeypatch) -> None:
    """Existing Hypothesis kernel explores the Python numeric abstraction."""
    from hypothesis import given, settings
    from hypothesis import strategies as st

    from ordivon_host_v2 import work_store
    from ordivon_host_v2.work_store import WorkStore

    def forbidden_connection(*_args, **_kwargs):
        raise AssertionError("noninteger limit must not reach the database")

    monkeypatch.setattr(work_store.psycopg, "connect", forbidden_connection)
    store = WorkStore("postgresql://unused.invalid/host")

    @settings(max_examples=65, deadline=None)
    @given(st.one_of(st.booleans(), st.floats(allow_nan=True, allow_infinity=True)))
    def check_noninteger(limit):
        with pytest.raises(ValueError, match="limit must be"):
            store.list_works(limit=limit)

    check_noninteger()


def test_unconsumed_work_relation_query_is_not_production_api() -> None:
    """Relation cycle law is tested against native SQL, not a test-only facade."""
    from ordivon_host_v2.work_store import WorkStore

    assert "list_relations" not in vars(WorkStore)


@pytest.mark.parametrize("field", ["objective", "frontier"])
def test_work_snapshot_rejects_postgres_unrepresentable_nul_text(field) -> None:
    values = {"objective": "objective", "frontier": "frontier"}
    values[field] = "bad\x00value"
    with pytest.raises(ValueError, match="NUL"):
        WorkSnapshotInput(**values)


@pytest.mark.parametrize(
    "field",
    ["established", "unresolved", "rejected", "constraints", "next_actions", "reference_refs"],
)
def test_work_snapshot_rejects_postgres_unrepresentable_nul_list_entry(field) -> None:
    values = {"objective": "objective", "frontier": "frontier", field: ["bad\x00value"]}
    with pytest.raises(ValueError, match="NUL"):
        WorkSnapshotInput(**values)
