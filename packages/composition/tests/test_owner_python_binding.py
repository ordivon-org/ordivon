"""Consumer execution must use the interpreter declared by the owner mise.toml."""

import os
import subprocess
import sys
import tomllib
from pathlib import Path


def test_uv_python_matches_mise_owner_interpreter():
    root = Path(__file__).resolve().parents[1]
    selected = subprocess.run(
        ["mise", "which", "python"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    expected = subprocess.run(
        [selected, "-c", "import sys; print('.'.join(map(str,sys.version_info[:3])))"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    observed = ".".join(map(str, sys.version_info[:3]))
    assert observed == expected, (
        f"uv consumer interpreter {observed} != owner-selected mise Python {expected}"
    )


def _observe_task(name: str) -> list[list[str]]:
    root = Path(__file__).resolve().parents[1]
    tasks = tomllib.loads((root / "mise.toml").read_text())["tasks"]
    # Execute the real shell task with recording substitutes at external command boundaries.
    prelude = r"""
mise() {
    if [[ "$#" == 2 && "$1" == which && "$2" == python ]]; then
        printf '/selected/python\n'
    else
        printf 'mise'; printf '\t%s' "$@"; printf '\n'
    fi
}
uv() {
    printf 'uv\t%s\t%s\t%s\t%s' "${UV_PYTHON-<unset>}" "${PYTEST_ADDOPTS-<unset>}" "${PYTEST_PLUGINS-<unset>}" "${PYTEST_DISABLE_PLUGIN_AUTOLOAD-<unset>}"
    printf '\t%s' "$@"; printf '\n'
}
"""
    env = {
        **os.environ,
        "UV_PYTHON": "/stale/python",
        "PYTEST_ADDOPTS": "-k nothing",
        "PYTEST_PLUGINS": "caller_plugin",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "0",
    }
    proc = subprocess.run(
        ["bash", "-c", prelude + tasks[name]["run"]],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line.split("\t") for line in proc.stdout.splitlines()]


def test_verify_binds_uv_python_before_lock_sync_and_tests():
    rows = [row for row in _observe_task("verify") if row[0] == "uv"]
    commands = [row[5:] for row in rows]
    lock = commands.index(["lock", "--check"])
    sync = commands.index(["sync", "--locked"])
    assert lock < sync
    assert all(row[1] == "/selected/python" for row in rows)


def test_required_owner_pytest_binds_native_selection_and_plugin_policy():
    for name, target in (
        ("verify", "tests"),
        ("pacti:verify", "tests/test_pacti_timeout_obligation_r1.py"),
    ):
        rows = [
            row for row in _observe_task(name) if row[0] == "uv" and "pytest" in row[5:]
        ]
        assert len(rows) == 1
        row = rows[0]
        assert row[1:5] == ["/selected/python", "<unset>", "<unset>", "1"]
        args = row[5:]
        assert args[:2] == ["run", "--locked"]
        assert args[args.index("-p") + 1] == "hypothesis.extra.pytestplugin"
        assert args[args.index("-o") + 1] == "addopts="
        assert args[-1] == target
