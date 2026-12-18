"""Native pytest inputs for the AuthZEN release contract."""

from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("authzen-release")
    group.addoption(
        "--gateway-enforcement-surface",
        type=Path,
        help="Gateway release's enforcement-surface.json (requires its expected SHA-256).",
    )
    group.addoption(
        "--gateway-enforcement-surface-sha256",
        help="Expected SHA-256 of that file from the paired Gateway release evidence.",
    )
