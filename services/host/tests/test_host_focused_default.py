"""Exercise the advertised focused task at its actual process boundary."""
import os
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("node", "exit_code"),
    [(None, 0), ("tests/test_contract_policy.py", 0), (None, 7)],
)
def test_focused_task_invokes_pytest_and_propagates_result(tmp_path, node, exit_code):
    runner = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"]["test:focused"]["run"]
    executable = tmp_path / "uv"
    executable.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$CALL_LOG"\nexit "$FAKE_EXIT"\n'
    )
    executable.chmod(0o700)
    log = tmp_path / "calls"
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}",
               CALL_LOG=str(log), FAKE_EXIT=str(exit_code))
    env.pop("HOST_PYTEST_NODE", None)
    if node is not None:
        env["HOST_PYTEST_NODE"] = node
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", runner],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == exit_code, result.stderr
    assert log.is_file(), "focused task never invoked its pytest consumer"
    assert log.read_text().splitlines() == [
        "run", "python", "-m", "pytest", "-q",
        node or "tests/test_canonical_json_property.py",
    ]
