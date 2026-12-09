"""Native PG materialization recovery and cutover contract."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
import sqlite3
from threading import Event, Lock
import psycopg
import pytest
from scripts.conversation_relay_carrier import (
    CarrierConflict, CarrierMaterializationRequest, MaterializationStanding as S,
    TargetMaterializationObservation, TargetPreEffectFailure,
)
from scripts.postgres_conversation_materializer import PostgresConversationMaterializer

DSN = os.environ.get("ORDIVON_PG_EFFECT_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="disposable PG authority not provided")
DIGEST = "sha256:" + "a" * 64


def request(key="materialization:one", prompt="Exact test request"):
    return CarrierMaterializationRequest(key, DIGEST, prompt)


class Target:
    def __init__(self, outcome=S.BOUND):
        self.outcome = outcome
        self.calls = self.reconciles = self.resumes = 0
        self.lock = Lock()

    def materialize(self, _request):
        with self.lock:
            self.calls += 1
        if self.outcome is S.UNKNOWN:
            raise RuntimeError("lost target response")
        if self.outcome is S.PRE_EFFECT_FAILED:
            raise TargetPreEffectFailure("before effect", evidence_digest=DIGEST)
        return self.observation(self.outcome)

    @staticmethod
    def observation(standing):
        return TargetMaterializationObservation(
            standing, provider_conversation_coordinate="test:coordinate" if standing is S.BOUND else None,
            evidence_digest=DIGEST, detail="test-only observation",
        )

    def reconcile(self, _request):
        self.reconciles += 1
        return self.observation(S.BOUND)

    def resume_after_human(self, _request):
        with self.lock:
            self.resumes += 1
        return self.observation(S.BOUND)


@pytest.fixture
def owner():
    assert DSN
    target = Target()
    store = PostgresConversationMaterializer(DSN, target)
    with psycopg.connect(DSN) as db:
        db.execute("TRUNCATE ordivon_harness.materialization_requests")
        db.execute("DELETE FROM ordivon_harness.materialization_cutover")
    try:
        yield store, target
    finally:
        with psycopg.connect(DSN) as db:
            db.execute("DROP TABLE ordivon_harness.materialization_requests")
            db.execute("DROP TABLE ordivon_harness.materialization_cutover")


def fresh(store, tmp_path):
    store.activate_empty_fresh(tmp_path / "absent.sqlite")


def test_pending_is_not_a_writer(owner, tmp_path):
    store, target = owner
    with pytest.raises(CarrierConflict, match="PENDING"):
        store.materialize(request())
    existing = tmp_path / "existing.sqlite"
    existing.touch()
    with pytest.raises(CarrierConflict, match="legacy source exists"):
        store.activate_empty_fresh(existing)
    assert target.calls == 0


def test_concurrent_same_identity_one_effect(owner, tmp_path):
    store, target = owner
    fresh(store, tmp_path)
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _: store.materialize(request()), range(24)))
    assert target.calls == 1
    assert all(r.standing in {S.UNKNOWN, S.BOUND} for r in results)
    assert store.materialize(request()).standing is S.BOUND
    with pytest.raises(CarrierConflict, match="changed request"):
        store.materialize(request(prompt="different"))
    assert target.calls == 1


def test_lost_response_recovers_without_new_effect(owner, tmp_path):
    store, target = owner
    fresh(store, tmp_path)
    target.outcome = S.UNKNOWN
    assert store.materialize(request()).standing is S.UNKNOWN
    replacement = PostgresConversationMaterializer(DSN, target)
    assert replacement.materialize(request()).standing is S.UNKNOWN
    assert replacement.reconcile(request()).standing is S.BOUND
    assert replacement.reconcile(request()).standing is S.BOUND
    assert (target.calls, target.reconciles) == (1, 1)


def test_known_pre_effect_failure_can_retry_same_identity(owner, tmp_path):
    store, target = owner
    fresh(store, tmp_path)
    target.outcome = S.PRE_EFFECT_FAILED
    assert store.materialize(request()).standing is S.PRE_EFFECT_FAILED
    target.outcome = S.BOUND
    assert store.materialize(request()).standing is S.BOUND
    assert store._load(request().request_id)["effect_generation"] == 2
    assert target.calls == 2


def test_human_resume_same_identity(owner, tmp_path):
    store, target = owner
    fresh(store, tmp_path)
    target.outcome = S.HUMAN_REQUIRED
    assert store.materialize(request()).standing is S.HUMAN_REQUIRED
    assert store.materialize(request()).standing is S.HUMAN_REQUIRED
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.resume_human(request()), range(16)))
    assert all(r.standing in {S.UNKNOWN, S.BOUND} for r in results)
    assert store.reconcile(request()).standing is S.BOUND
    assert (target.calls, target.resumes) == (1, 1)


def test_native_migration_preserves_identity_and_seals_old_writer(owner, tmp_path):
    from scripts.sqlite_conversation_materializer import SQLiteConversationMaterializer

    store, target = owner
    source = tmp_path / "legacy.sqlite"
    old_target = Target(S.UNKNOWN)
    old = SQLiteConversationMaterializer(source, old_target)
    assert old.materialize(request()).standing is S.UNKNOWN
    staged = store.stage_legacy(source)
    assert staged["rows"] == 1 and staged["standing"] == "PENDING"
    with pytest.raises(CarrierConflict, match="PENDING"):
        store.materialize(request())
    with pytest.raises(CarrierConflict, match="quiesced"):
        store.activate_staged_legacy(source)
    old_target.outcome = S.BOUND
    second = request("materialization:second")
    assert old.materialize(second).standing is S.BOUND
    with pytest.raises(CarrierConflict, match="changed"):
        store.activate_staged_legacy(source, old_writers_quiesced=True)
    refreshed = store.stage_legacy(source)
    assert refreshed["rows"] == 2
    assert refreshed["sourceDigest"] != staged["sourceDigest"]
    result = store.activate_staged_legacy(source, old_writers_quiesced=True)
    assert result["standing"] == "ACTIVE"
    with closing(sqlite3.connect(source)) as db:
        original = db.execute("SELECT * FROM requests ORDER BY request_id").fetchall()
        with pytest.raises(sqlite3.IntegrityError, match="retired"):
            db.execute("UPDATE requests SET detail='changed'")
    with psycopg.connect(DSN) as db:
        actual = db.execute("SELECT * FROM ordivon_harness.materialization_requests ORDER BY request_id").fetchall()
    assert actual == original
    assert store.materialize(request()).standing is S.UNKNOWN
    assert store.materialize(second).standing is S.BOUND
    assert store.reconcile(request()).standing is S.BOUND
    assert target.calls == 0 and target.reconciles == 1
    assert store.activate_staged_legacy(source, old_writers_quiesced=True) == result


@pytest.mark.parametrize("operation", ["INSERT", "UPDATE"])
def test_erased_receipt_rolls_back_native_transition(owner, tmp_path, operation):
    store, target = owner
    fresh(store, tmp_path)
    if operation == "UPDATE":
        store._record_intent(request(), now_ms=1)
    with psycopg.connect(DSN) as db:
        db.execute("""
            CREATE FUNCTION ordivon_harness.erase_materialization_receipt()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              DELETE FROM ordivon_harness.materialization_requests WHERE request_id=NEW.request_id;
              RETURN NULL;
            END $$""")
        db.execute(f"""CREATE TRIGGER erase_materialization_receipt AFTER {operation}
            ON ordivon_harness.materialization_requests FOR EACH ROW
            EXECUTE FUNCTION ordivon_harness.erase_materialization_receipt()""")
    try:
        with pytest.raises(CarrierConflict, match="receipt missing"):
            if operation == "INSERT":
                store._record_intent(request(), now_ms=1)
            else:
                store._claim_effect_attempt(request(), now_ms=2)
        row = store._load(request().request_id)
        if operation == "INSERT":
            assert row is None
        else:
            assert row["standing"] == S.PREPARED.value
        assert target.calls == 0
    finally:
        with psycopg.connect(DSN) as db:
            db.execute("DROP TRIGGER erase_materialization_receipt ON ordivon_harness.materialization_requests")
            db.execute("DROP FUNCTION ordivon_harness.erase_materialization_receipt()")


def test_late_reconciliation_cannot_reclassify_a_newer_effect_generation(owner, tmp_path):
    store, target = owner
    fresh(store, tmp_path)
    target.outcome = S.UNKNOWN
    req = request()
    assert store.materialize(req).standing is S.UNKNOWN
    entered, resume = Event(), Event()

    def late(_request):
        entered.set()
        assert resume.wait(5)
        return Target.observation(S.PRE_EFFECT_FAILED)

    target.reconcile = late
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(store.reconcile, req)
        try:
            assert entered.wait(5)
            target.reconcile = lambda _request: Target.observation(S.PRE_EFFECT_FAILED)
            assert store.reconcile(req).standing is S.PRE_EFFECT_FAILED
            assert store.materialize(req).standing is S.UNKNOWN
            assert store._load(req.request_id)["effect_generation"] == 2
        finally:
            resume.set()
        observed = future.result(timeout=5)
    assert observed.standing is S.UNKNOWN
    assert store._load(req.request_id)["effect_generation"] == 2
    assert store.materialize(req).standing is S.UNKNOWN
    assert target.calls == 2
