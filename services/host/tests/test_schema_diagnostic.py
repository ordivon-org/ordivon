"""Behavioral schema readiness oracle at the Host connection boundary."""

from contextlib import nullcontext
from unittest.mock import Mock

import psycopg
import pytest

from ordivon_host_v2.service import REQUIRED_SCHEMA_VERSION, HostV2


@pytest.mark.parametrize(
    "observed",
    [None, REQUIRED_SCHEMA_VERSION - 1, REQUIRED_SCHEMA_VERSION, REQUIRED_SCHEMA_VERSION + 1],
)
def test_schema_readiness_from_observed_version(monkeypatch, observed) -> None:
    host = HostV2("unused")
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (
        None if observed is None else {"schema_version": observed}
    )
    monkeypatch.setattr(host, "_connect", lambda: nullcontext(conn))
    if observed == REQUIRED_SCHEMA_VERSION:
        host.initialize()
    else:
        with pytest.raises(RuntimeError) as exc:
            host.initialize()
        assert f"required version {REQUIRED_SCHEMA_VERSION} (observed={observed})" in str(exc.value)
        assert "alembic upgrade head" in str(exc.value)


@pytest.mark.parametrize(
    "error",
    [psycopg.errors.UndefinedTable("missing schema"), psycopg.OperationalError("connection lost")],
)
def test_schema_readiness_distinguishes_missing_table_from_transport(monkeypatch, error) -> None:
    host = HostV2("unused")
    conn = Mock()
    conn.execute.side_effect = error
    monkeypatch.setattr(host, "_connect", lambda: nullcontext(conn))
    if isinstance(error, psycopg.errors.UndefinedTable):
        with pytest.raises(RuntimeError, match="schema is not initialized") as exc:
            host.initialize()
        assert exc.value.__cause__ is error
        assert "alembic upgrade head" in str(exc.value)
    else:
        with pytest.raises(psycopg.OperationalError) as exc:
            host.initialize()
        assert exc.value is error
