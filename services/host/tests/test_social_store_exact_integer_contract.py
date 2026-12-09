"""Host R3 K03 typed SocialStore boundary: only exact bounded int reaches SQL.

Consumer-side CEGAR oracle, reusing existing WorkStore and AttentionStore
validation semantics. No separate schema registry, dispatch engine or solver.
"""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from ordivon_host_v2 import social_store
from ordivon_host_v2.social_store import SocialStore

# Public consumer contracts, not derived from production validation predicates.
JSON_MAX = 2**53 - 1
BIGINT_MAX = 2**63 - 1
CONSUMERS = (
    ("list_message_relations", ("message:test",), {}, "limit", 1, 500),
    ("get_space", ("space:test",), {}, "participant_limit", 1, 200),
    ("get_space", ("space:test",), {}, "topic_limit", 1, 200),
    ("list_space_subjects", ("space:test",), {}, "limit", 1, 500),
    ("list_participations", ("space:test",), {}, "limit", 1, 500),
    ("list_topics", ("space:test",), {}, "limit", 1, 500),
    ("list_spaces", (), {}, "limit", 1, 200),
    ("search_messages", ("needle",), {}, "limit", 1, 200),
    ("resume_topic", ("topic:test",), {}, "limit", 1, 500),
    ("list_message_relations", ("message:test",), {}, "after_change_sequence", 0, JSON_MAX),
    ("search_messages", ("needle",), {}, "before_sequence", 1, BIGINT_MAX),
    ("resume_topic", ("topic:test",), {}, "after_sequence", 0, JSON_MAX),
    (
        "ack_topic_cursor",
        (),
        {
            "actor_ref": "actor:agent:test",
            "topic_ref": "topic:test",
            "client_request_id": "host-int-contract:ack",
        },
        "cursor",
        0,
        JSON_MAX,
    ),
)


class SQLBoundaryReached(RuntimeError):
    """Sentinel distinguishing a validated request from a rejected one."""


@pytest.mark.parametrize("operation,args,extras,parameter,lower,upper", CONSUMERS)
@settings(max_examples=40, derandomize=True, deadline=None)
@given(value=st.one_of(st.integers(), st.floats(), st.text(max_size=8), st.none()))
@example(value=True)
@example(value=False)
@example(value=1.0)
@example(value=3.0)
@example(value=100.0)
@example(value=float("nan"))
@example(value=float("inf"))
@example(value=Decimal("1"))
@example(value=Decimal("NaN"))
@example(value=Fraction(1, 1))
@example(value="1")
@example(value=None)
@example(value=-1)
@example(value=0)
@example(value=1)
@example(value=200)
@example(value=201)
@example(value=500)
@example(value=501)
@example(value=JSON_MAX)
@example(value=JSON_MAX + 1)
@example(value=BIGINT_MAX)
@example(value=BIGINT_MAX + 1)
def test_social_exact_integer_interval_at_sql_boundary(
    operation, args, extras, parameter, lower, upper, value
):
    calls = []

    def connection(*_args, **_kwargs):
        calls.append(True)
        raise SQLBoundaryReached

    valid = (type(value) is int and lower <= value <= upper) or (
        parameter == "before_sequence" and value is None
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(social_store.psycopg, "connect", connection)
        invoke = getattr(SocialStore("postgresql://not-used/host"), operation)
        if valid:
            with pytest.raises(SQLBoundaryReached):
                invoke(*args, **extras, **{parameter: value})
            assert calls == [True]
        else:
            with pytest.raises(
                ValueError,
                match=parameter
                if parameter != "participant_limit" and parameter != "topic_limit"
                else "limit",
            ):
                invoke(*args, **extras, **{parameter: value})
            assert calls == []


def test_host_search_preserves_cjk_literal_substring_and_english_fts(monkeypatch) -> None:
    """Agent retrieval must find a Chinese phrase embedded in a larger token.

    No test database is needed for checking the SQL and bound argument; a
    separate PostgreSQL consumer test checks the actual substring behavior.
    """
    observed: list[tuple[str, tuple[object, ...]]] = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def transaction(self):
            return self

        def execute(self, statement, parameters=None):
            if parameters is not None:
                observed.append((statement, parameters))
            return self

        def fetchall(self):
            return []

    monkeypatch.setattr(social_store.psycopg, "connect", lambda *_args, **_kw: FakeConnection())
    store = SocialStore("postgresql://not-used/host")
    for query, mode in (
        ("终端消费", "trigram"),
        ("中", "strpos"),
        ("终端_%#消费", "trigram"),
        ("LEGO", "fts"),
        ("中文 LEGO", "fts"),
    ):
        observed.clear()
        result = store.search_messages(query)
        assert result["messages"] == []
        assert len(observed) == 1
        sql, args = observed[0]
        if mode == "trigram":
            assert "host_cjk_sparse_ngrams3_v1(body) @> host_cjk_sparse_ngrams3_v1(%s)" in sql
            assert "AND strpos(body,%s)>0" in sql
            assert args[0] == query and args[1] == query
        elif mode == "strpos":
            assert "strpos(body,%s)>0" in sql
            assert args[0] == query
        else:
            assert "websearch_to_tsquery" in sql
            assert args[0] == query
        assert query not in sql  # No user query is interpolated into SQL text.
