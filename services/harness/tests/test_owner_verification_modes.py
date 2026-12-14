"""Execute the real mode entrypoints with isolated, recording tool substitutes."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[1]


def invoke_mode(tmp_path, mode, fail_phase="", pg=False):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/verify-harness", scripts / "verify-harness")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.tsv"
    log.touch()
    # Substitute only tool processes in this scratch checkout. The shared
    # production verification script itself runs without modification.
    stub = '''#!/bin/bash
set -eu
tool=${0##*/}
printf '%s' "$tool" >> "$GATE_LOG"
printf '\t%s' "$@" >> "$GATE_LOG"
printf '\n' >> "$GATE_LOG"
if [[ "$tool:$*" == "$GATE_FAIL_PHASE" ]]; then exit 17; fi
if [[ "$tool" == uv && "${1:-}" == build ]]; then
    while [[ "$1" != --out-dir ]]; do shift; done
    : > "$2/test-0-py3-none-any.whl"
fi
'''
    for name in ("uv", "uvx", "mise"):
        path = bin_dir / name
        path.write_text(stub)
        path.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "GATE_LOG": str(log),
        "GATE_FAIL_PHASE": fail_phase,
    }
    env.pop("HARNESS_PG_TEST_DSN", None)
    if pg:
        pg_script = tmp_path / "crates/harness-pg/tests/run_isolated_pg18.sh"
        pg_script.parent.mkdir(parents=True)
        pg_script.write_text(
            '#!/bin/bash\nprintf "pg-consumer\\t%s\\n" "$@" >> "$GATE_LOG"\n'
        )
        env["HARNESS_PG_TEST_DSN"] = "fixture-only-not-a-database"
    task = tomllib.loads((ROOT / "mise.toml").read_text())["tasks"][mode]["run"]
    result = subprocess.run(
        ["/bin/bash", "-c", task], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=20, check=False,
    )
    calls = [tuple(line.split("\t")) for line in log.read_text().splitlines()]
    return result, calls


@pytest.mark.parametrize("mode", ["queue", "verify"])
def test_native_modes_preserve_required_checks_once(tmp_path, mode):
    result, calls = invoke_mode(tmp_path, mode)
    assert result.returncode == 0, result.stdout + result.stderr
    for command in (
        ("uv", "sync", "--locked", "--group", "build"),
        ("uv", "lock", "--check"),
        ("mise", "run", "formal:source-refinement"),
        ("mise", "run", "rust:verify"),
        ("uv", "run", "python", "-m", "compileall", "-q", "src", "tests", "scripts", "evals"),
        ("uv", "run", "--locked", "ruff", "check", "src", "tests", "scripts"),
        ("mise", "run", "formal:verify"),
        ("uv", "run", "python", "scripts/check_dependencies.py"),
        ("uv", "export", "--locked", "--no-default-groups", "--no-emit-project",
         "--format", "requirements-txt"),
        ("uv", "run", "python", "scripts/check_docs.py"),
        ("uv", "run", "python", "scripts/check_evidence.py"),
        ("uv", "run", "python", "scripts/demo_deterministic_run.py"),
    ):
        assert calls.count(command) == 1, command
    audit = [c for c in calls if c[:2] == ("uvx", "pip-audit")]
    assert len(audit) == 1
    assert {"--require-hashes", "--strict", "--disable-pip"} <= set(audit[0])
    builds = [c for c in calls if c[:2] == ("uv", "build")]
    assert len(builds) == 1
    assert {"--offline", "--no-build-isolation", "--wheel"} <= set(builds[0])
    wheels = [c for c in calls if c[:4] == ("uv", "run", "python", "scripts/check_wheel.py")]
    assert len(wheels) == 1 and calls.index(builds[0]) < calls.index(wheels[0])
    test_calls = [c for c in calls if "pytest" in c]
    assert len(test_calls) == 1
    assert ("not node_qualification" in test_calls[0]) == (mode == "queue")
    assert (("uv", "run", "python", "scripts/check_runtime_search_profile.py") in calls) == (
        mode == "verify"
    )


def test_failure_stops_later_verification(tmp_path):
    result, calls = invoke_mode(tmp_path, "queue", "mise:run formal:verify")
    assert result.returncode == 17
    assert calls[-1] == ("mise", "run", "formal:verify")
    assert not any("pytest" in call or "check_wheel.py" in " ".join(call) for call in calls)


@pytest.mark.parametrize("mode", ["queue", "verify"])
def test_pg_consumer_stays_queue_only_when_configured(tmp_path, mode):
    result, calls = invoke_mode(tmp_path, mode, pg=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.count(("pg-consumer", "--pg-consumers")) == (mode == "queue")
