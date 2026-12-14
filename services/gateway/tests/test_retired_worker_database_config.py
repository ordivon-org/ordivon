"""The stateless Gateway does not load its retired SQLite worker transport."""

import pytest

from ordivon_gateway import mcp_server


def test_default_gateway_does_not_require_any_sqlite_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ORDIVON_GATEWAY_EXTERNAL_WORKER_DB", raising=False)
    mcp_server._reject_retired_worker_database_config()


@pytest.mark.parametrize(
    "legacy_value",
    [
        "/tmp/legacy-worker.db",
        "postgresql://localhost/ordivon_workers",
    ],
)
def test_retired_gateway_sqlite_transport_rejected_without_opening_database(
    monkeypatch: pytest.MonkeyPatch,
    legacy_value: str,
) -> None:
    monkeypatch.setenv("ORDIVON_GATEWAY_EXTERNAL_WORKER_DB", legacy_value)
    with pytest.raises(RuntimeError, match="SQLite External Worker was retired"):
        mcp_server._reject_retired_worker_database_config()
