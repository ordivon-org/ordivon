"""Both first ACKs must report the predecessor at their actual PG linearization point."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from attention_fixtures import DSN, make_attention_topic
from psycopg.rows import dict_row

from ordivon_host_v2.attention_store import AttentionStore
from ordivon_host_v2.collaboration_inputs import MessageInput, MessageKind
from ordivon_host_v2.errors import ConflictError
from ordivon_host_v2.social_store import SocialStore

pytestmark = [
    pytest.mark.skipif(not DSN, reason="ORDIVON_HOST_V2_TEST_DSN not set"),
    pytest.mark.usefixtures("host_test_db_ready"),
]


@pytest.mark.parametrize("domain", ["attention", "topic"])
@pytest.mark.parametrize("history", ["ascending", "equal", "descending", "rollback"])
def test_concurrent_first_ack_returns_actual_predecessor_and_replays_it(domain, history):
    assert DSN
    actor, topic, sequence, social = make_attention_topic()
    topic_data = social.resume_topic(topic)["topic"]
    token = uuid4().hex
    posted = social.post_message(
        MessageInput(
            message_ref=f"message:ack:{token}", client_request_id=f"post:ack:{token}",
            space_ref=topic_data["spaceRef"], topic_ref=topic, author_actor_ref=actor,
            message_kind=MessageKind.FINDING, body="second ACK horizon", recorded_at_ms=2,
        )
    )
    lower = 1
    upper = int(posted["sequence"]) if domain == "topic" else 2
    assert int(posted["sequence"]) > sequence >= 1
    assert upper > lower
    store_class = AttentionStore if domain == "attention" else SocialStore
    request1, request2 = f"ack1:{uuid4().hex}", f"ack2:{uuid4().hex}"

    def ack(store, cursor, request):
        if domain == "attention":
            return store.ack(actor, cursor=cursor, client_request_id=request)
        return store.ack_topic_cursor(
            actor_ref=actor, topic_ref=topic, cursor=cursor, client_request_id=request
        )

    first_value, second_value = {
        "ascending": (lower, upper),
        "equal": (upper, upper),
        "descending": (upper, lower),
        "rollback": (lower, upper),
    }[history]
    with (
        psycopg.connect(DSN, row_factory=dict_row) as first_conn,
        psycopg.connect(DSN, row_factory=dict_row) as second_conn,
        psycopg.connect(DSN, autocommit=True) as observer,
    ):
        first_conn.execute("SELECT 1")  # keep the real first ACK uncommitted

        class FirstWriter(store_class):
            def _connect(self):
                return nullcontext(first_conn)

        class SecondWriter(store_class):
            def _connect(self):
                return nullcontext(second_conn)

        first = ack(FirstWriter(DSN), first_value, request1)
        assert (first["previousCursor"], first["cursor"]) == (0, first_value)
        first_pid, second_pid = first_conn.info.backend_pid, second_conn.info.backend_pid
        with ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(ack, SecondWriter(DSN), second_value, request2)
            try:
                # Native lock graph, independent of SQL text or query plan.
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    blockers = observer.execute(
                        "SELECT pg_blocking_pids(%s)", (second_pid,)
                    ).fetchone()[0]
                    if first_pid in blockers:
                        break
                    assert not pending.done(), "second ACK completed without expected wait"
                    sleep(0.01)
                else:
                    pytest.fail("no native wait edge from second ACK to first transaction")
            finally:
                if history == "rollback":
                    first_conn.rollback()
                else:
                    first_conn.commit()
            if history == "descending":
                with pytest.raises(ConflictError, match="backwards"):
                    pending.result(timeout=15)
            else:
                second = pending.result(timeout=15)
                predecessor = 0 if history == "rollback" else first_value
                assert (second["previousCursor"], second["cursor"]) == (
                    predecessor, second_value
                )
                assert ack(store_class(DSN), second_value, request2) == {
                    **second, "admission": "existing"
                }
    if history == "descending":
        with pytest.raises(ConflictError, match="backwards"):
            ack(store_class(DSN), second_value, request2)
    with pytest.raises(ConflictError, match="backwards"):
        ack(store_class(DSN), 0, f"regress:{uuid4().hex}")
    with pytest.raises(ConflictError, match="beyond current"):
        ack(store_class(DSN), 1000000000, f"future:{uuid4().hex}")
    with psycopg.connect(DSN, row_factory=dict_row) as conn:
        if domain == "attention":
            stored = conn.execute(
                "SELECT cursor FROM attention_cursors WHERE actor_ref=%s", (actor,)
            ).fetchone()
        else:
            stored = conn.execute(
                "SELECT cursor FROM topic_consumption_cursors WHERE actor_ref=%s AND topic_ref=%s",
                (actor, topic),
            ).fetchone()
        assert stored["cursor"] == upper
    # Exact historical replay still returns its own original transition.
    if history == "rollback":
        with pytest.raises(ConflictError, match="backwards"):
            ack(store_class(DSN), first_value, request1)
    else:
        assert ack(store_class(DSN), first_value, request1) == {
            **first, "admission": "existing"
        }
