from __future__ import annotations

import os
import shutil

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--episode-require-complete-suite",
        action="store_true",
        help="Require every discovered Episode consumer test to pass.",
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


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not session.config.getoption("--episode-require-complete-suite"):
        return
    if exitstatus != pytest.ExitCode.OK:
        return
    terminal = session.config.pluginmanager.get_plugin("terminalreporter")
    stats = terminal.stats if terminal is not None else {}
    passed = len(stats.get("passed", ()))
    incomplete = sum(
        len(stats.get(kind, ()))
        for kind in ("skipped", "deselected", "xfailed", "xpassed")
    )
    if not session.testscollected or passed != session.testscollected or incomplete:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        if terminal is not None:
            terminal.write_line(
                "EPISODE_COMPLETE_SUITE_INCOMPLETE: "
                f"selected={session.testscollected} passed={passed} incomplete={incomplete}"
            )
