"""Goal identity and bounded Work continuity through the native owner transaction."""

import os
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ordivon_host_v2.errors import InvalidArgumentError
from ordivon_host_v2.references.actor_store import ActorReferenceStore
from ordivon_host_v2.work_inputs import (
    ActorKind,
    ActorRefInput,
    WorkCreateInput,
    WorkSnapshotInput,
    WorkState,
    validate_goal_continuation,
)
from ordivon_host_v2.work_store import WorkStore

DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64


def snapshot(rounds, *, goal="frozen goal", digest=DIGEST):
    return WorkSnapshotInput.model_validate({
        "objective": goal,
        "frontier": "current evidence",
        "goalContinuation": {"obligationSetDigest": digest, "remainingRounds": rounds},
    })


def test_legacy_payload_unchanged_and_typed_payload_roundtrips():
    old = WorkSnapshotInput(objective="legacy", frontier="r1")
    assert "goalContinuation" not in old.canonical_payload()
    assert "goal_continuation" not in old.model_dump(mode="json")
    assert WorkSnapshotInput.model_validate(snapshot(2).canonical_payload()) == snapshot(2)
    for value in (True, -1, 1.0, "1", 1_000_001):
        with pytest.raises(ValidationError):
            snapshot(value)
    with pytest.raises(ValidationError):
        snapshot(1, digest="not-a-digest")


def test_goal_transition_preserves_identity_and_finite_budget():
    old = snapshot(2).canonical_payload()
    validate_goal_continuation(old, snapshot(1), WorkState.OPEN)
    for candidate in (
        WorkSnapshotInput(objective="frozen goal", frontier="r2"),
        snapshot(1, goal="different goal"),
        snapshot(1, digest=OTHER),
        snapshot(2),
        snapshot(0),
        snapshot(3),
    ):
        with pytest.raises(ValueError):
            validate_goal_continuation(old, candidate, WorkState.OPEN)
    zero = snapshot(0).canonical_payload()
    for state in (WorkState.OPEN, WorkState.COMPLETED):
        with pytest.raises(ValueError):
            validate_goal_continuation(zero, snapshot(0), state)
    validate_goal_continuation(zero, snapshot(0), WorkState.ABANDONED)


@pytest.mark.skipif(not os.getenv("ORDIVON_HOST_V2_TEST_DSN"), reason="disposable PG required")
def test_goal_continuation_native_work_store(host_test_db_ready):
    dsn = os.environ["ORDIVON_HOST_V2_TEST_DSN"]
    ref = "work:goal-continuity:" + uuid4().hex
    actor = "actor:" + ref
    ActorReferenceStore(dsn).declare_actor(
        ActorRefInput(actor_ref=actor, actor_kind=ActorKind.AGENT),
        client_request_id=ref + ":actor",
    )
    store = WorkStore(dsn)
    initial = store.create_work(
        WorkCreateInput(work_ref=ref, kind="goal-test", actor_ref=actor,
                        initial_snapshot=snapshot(2)),
        client_request_id=ref + ":create",
    )
    assert initial["snapshot"]["goalContinuation"]["remainingRounds"] == 2

    def commit(key, revision, value, state=WorkState.OPEN):
        return store.commit_snapshot(
            ref, expected_revision=revision, snapshot=value,
            actor_ref=actor, state=state, client_request_id=ref + ":" + key,
        )

    for i, invalid in enumerate((
        snapshot(3), snapshot(1, goal="changed"), snapshot(1, digest=OTHER),
        WorkSnapshotInput(objective="frozen goal", frontier="drop typed state"),
    )):
        with pytest.raises(InvalidArgumentError):
            commit(f"invalid-{i}", 1, invalid)
        assert store.get_work(ref)["revision"] == 1
    second = commit("advance", 1, snapshot(1))
    assert second["revision"] == 2
    assert commit("advance", 1, snapshot(1))["admission"] == "existing"
    assert store.get_work(ref)["snapshotDigest"] == second["snapshotDigest"]
    third = commit("exhaust", 2, snapshot(0))
    assert third["revision"] == 3
    with pytest.raises(InvalidArgumentError):
        commit("reset", 3, snapshot(1))
    with pytest.raises(InvalidArgumentError):
        commit("complete-without-slot", 3, snapshot(0), WorkState.COMPLETED)
    assert store.get_work(ref)["revision"] == 3
    assert commit("abandon", 3, snapshot(0), WorkState.ABANDONED)["state"] == "abandoned"
    assert store.get_work(ref, 1)["snapshot"] == initial["snapshot"]
