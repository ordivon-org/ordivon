from __future__ import annotations

import os
import shutil
from collections import Counter

import psycopg
import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--episode-require-complete-suite",
        action="store_true",
        help="Require every discovered Episode consumer test to pass.",
    )


class _NativeQualification:
    """Compare native discovery, selection, and completed call identities."""

    def __init__(self) -> None:
        self.discovered: Counter[str] = Counter()

    def pytest_itemcollected(self, item: pytest.Item) -> None:
        self.discovered[item.nodeid] += 1

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus != pytest.ExitCode.OK:
            return
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        stats = terminal.stats if terminal is not None else {}
        selected = Counter(item.nodeid for item in session.items)
        completed = Counter(
            report.nodeid
            for report in stats.get("passed", ())
            if report.when == "call" and not hasattr(report, "wasxfail")
        )
        incomplete = sum(
            len(stats.get(kind, ()))
            for kind in ("skipped", "deselected", "xfailed", "xpassed")
        )
        inventory_mismatch = (
            self.discovered != selected
            or selected != completed
            or any(count != 1 for count in selected.values())
        )
        if not selected or inventory_mismatch or incomplete:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            if terminal is not None:
                terminal.write_line(
                    "EPISODE_COMPLETE_SUITE_INCOMPLETE: "
                    f"discovered={sum(self.discovered.values())} "
                    f"selected={sum(selected.values())} "
                    f"completed={sum(completed.values())} "
                    f"inventory_mismatch={inventory_mismatch} incomplete={incomplete}"
                )


def pytest_configure(config: pytest.Config) -> None:
    if not config.getoption("--episode-require-complete-suite"):
        return
    if not os.environ.get("ORDIVON_EPISODE_PG_TEST_DSN"):
        raise pytest.UsageError(
            "Episode qualification requires a disposable PostgreSQL test DSN"
        )
    if not shutil.which("7z"):
        raise pytest.UsageError("Episode qualification requires native 7z")
    config.pluginmanager.register(
        _NativeQualification(), "episode-native-qualification"
    )


@pytest.fixture
def pg_dsn() -> str:
    dsn = os.environ.get("ORDIVON_EPISODE_PG_TEST_DSN")
    if not dsn:
        pytest.skip("separate disposable Episode PostgreSQL test DSN is required")
    with psycopg.connect(dsn) as conn:
        if (
            conn.execute("SELECT current_database()").fetchone()[0]
            != "ordivon_episode_test"
        ):
            raise ValueError(
                "PG tests require a dedicated disposable ordivon_episode_test DB"
            )
        assert (
            conn.execute("SELECT to_regclass('projection_ingests')").fetchone()[0]
            is not None
        ), "Alembic migration required"
    return dsn


@pytest.fixture
def native_7z() -> str:
    executable = shutil.which("7z")
    if executable is None:
        pytest.skip("upstream 7z is required for native archive acceptance")
    return executable
