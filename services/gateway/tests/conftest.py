import os
from pathlib import Path

import pytest


@pytest.fixture
def host_reads():
    """Synthetic wire replies, independent of the generated contract."""
    return {
        "message.get": {
            "schemaVersion": 1,
            "kind": "ordivon.host-message-read",
            "spaceRef": "space:demo:one",
            "topicRef": "topic:demo:one",
            "messageRef": "message:demo:one",
            "messageDigest": "sha256:" + "a" * 64,
            "authorActorRef": "actor:demo:one",
            "messageKind": "note",
            "sequence": (1 << 53) - 1,
            "body": "Original Host message",
            "recordedAtMs": 1,
            "createdAt": "2026-12-01T00:00:00Z",
            "truthBoundary": "fixture",
        },
        "work.list": {
            "schemaVersion": 1,
            "kind": "ordivon.host-work-list",
            "works": [{"workRef": "work:demo:one", "revision": 7}],
            "hasMore": True,
            "nextCursor": {
                "beforeUpdatedAt": "2026-12-01T00:00:00Z",
                "beforeWorkRef": "work:demo:one",
            },
            "rankingApplied": False,
            "truthBoundary": "fixture",
        },
    }


# Only the existing hosted physical wake invocation opts into this gate.
# Ordinary Gateway tests keep their existing optional-fixture/skip semantics.
_CI_WAKE_CASES = frozenset(
    {
        "test_native_wake_transport[same-schema]",
        "test_native_wake_transport[split-schema]",
        "test_native_wake_producer",
    }
)
_CI_WAKE_EXECUTABLES = (
    "ORDIVON_GATEWAY_PG_E2E_BINARY",
    "ORDIVON_GATEWAY_PG_E2E_RUNNER",
    "ORDIVON_GATEWAY_PG_E2E_HOST_PYTHON",
)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--ordivon-ci-pg-wake",
        action="store_true",
        help="require complete real Gateway wake owner qualification (never skip/xfail)",
    )


def pytest_configure(config: pytest.Config) -> None:
    if not config.getoption("--ordivon-ci-pg-wake"):
        return
    if not __debug__:
        raise pytest.UsageError("physical wake CI requires enabled Python assertions")
    if config.getoption("runxfail"):
        raise pytest.UsageError("physical wake CI must not suppress pytest xfail outcomes")
    for key in _CI_WAKE_EXECUTABLES:
        path = Path(os.environ.get(key, ""))
        if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
            raise pytest.UsageError(f"physical wake CI requires executable input: {key}")
    config.pluginmanager.register(_WakeCIReports(), "ordivon-ci-pg-wake-reports")


class _WakeCIReports:
    """Qualify native pytest outcomes, including non-strict XPASS."""

    def __init__(self) -> None:
        self.reports: dict[str, list[pytest.TestReport]] = {}
        self.unexpected = False

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        expected_file = Path(__file__).with_name("test_pg_real_runtime_owner.py").absolute()
        if (
            len(session.items) != len(_CI_WAKE_CASES)
            or {item.name for item in session.items} != _CI_WAKE_CASES
            or any(item.path.absolute() != expected_file for item in session.items)
            or len({item.nodeid for item in session.items}) != len(_CI_WAKE_CASES)
        ):
            raise pytest.UsageError("physical wake CI requires exactly its three owner test nodes")
        self.reports = {item.nodeid: [] for item in session.items}

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.nodeid not in self.reports:
            self.unexpected = True
        else:
            self.reports[report.nodeid].append(report)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if exitstatus != pytest.ExitCode.OK:
            return
        if (
            self.unexpected
            or len(self.reports) != len(_CI_WAKE_CASES)
            or any(
                tuple(report.when for report in phases) != ("setup", "call", "teardown")
                or any(not report.passed or hasattr(report, "wasxfail") for report in phases)
                for phases in self.reports.values()
            )
        ):
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            terminal = session.config.pluginmanager.get_plugin("terminalreporter")
            if terminal is not None:
                terminal.write_line(
                    "physical wake CI requires three unconditional completed test outcomes"
                )
