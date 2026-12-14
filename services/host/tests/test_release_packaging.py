from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "packaging" / "install_release.sh"


def _run(
    *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def _git(repo: Path, *args: str) -> str:
    result = _run("git", *args, cwd=repo)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _fake_uv(path: Path) -> None:
    path.write_text(
        """#!/bin/sh
set -eu
if [ "$1" = "--version" ]; then
  printf 'uv %s\n' "${ORDIVON_TEST_UV_VERSION:-0.13.5}"
  exit 0
fi
if [ -n "${ORDIVON_TEST_UV_CALL_LOG:-}" ]; then
  printf '%s\n' "$*" >> "$ORDIVON_TEST_UV_CALL_LOG"
fi
if [ "$1" = "python" ] && [ "$2" = "install" ]; then
  exit 0
fi
if [ "$1" = "python" ] && [ "$2" = "find" ]; then
  printf '%s\\n' /usr/bin/python3
  exit 0
fi
if [ "$1" = "sync" ]; then
  case " $* " in *" --no-editable "*) ;; *) exit 74 ;; esac
  if [ "${ORDIVON_TEST_UV_REJECT_LOCK:-}" = "1" ]; then exit 42; fi
  project=""
  for arg in "$@"; do project="$arg"; done
  test -f "$project/packaging/verify_release.py"
  if [ "$2" = "--check" ]; then
    test -x "$project/.venv/bin/python"
    # Preserve the source metadata freshness regression check.
    test "$(stat -c %z "$project/pyproject.toml")" = "$(cat "$project/.venv/source-ctime")"
    exit 0
  fi
  mkdir -p "$project/.venv/bin"
  stat -c %z "$project/pyproject.toml" > "$project/.venv/source-ctime"
  cat > "$project/.venv/bin/python" <<'NATIVE_SDK_FAKE'
#!/bin/sh
set -eu
test -f "$1"
if [ "${ORDIVON_TEST_NATIVE_SDK_REJECT:-}" = "1" ]; then exit 73; fi
grep -q contractDigest "${1%/packaging/verify_release.py}/mcp-surface.json"
printf 'native-sdk-contract-checked\n' >> "$ORDIVON_TEST_SDK_CALL_LOG"
NATIVE_SDK_FAKE
  chmod +x "$project/.venv/bin/python"
  exit 0
fi
printf 'unexpected uv args: %s\\n' "$*" >&2
exit 64
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


def _fake_mise(path: Path, *, uv: Path, python: Path) -> None:
    path.write_text(
        "#!/bin/sh\nset -eu\n"
        "test -f mise.toml\n"
        'printf "%s\\n" "$*" >> "$MISE_CALL_LOG"\n'
        'if [ "$1" = which ] && [ "$2" = uv ]; then\n'
        f'  printf "%s\\n" {shlex.quote(str(uv))}\n'
        'elif [ "$1" = install ] && [ "$2" = python@3.15.1 ]; then\n'
        '  test -d "$MISE_DATA_DIR"\n'
        '  mkdir -p "$MISE_DATA_DIR/native-python"\n'
        'elif [ "$1" = where ] && [ "$2" = python ]; then\n'
        '  test -d "$MISE_DATA_DIR/native-python" || exit 1\n'
        '  printf "%s\\n" "$MISE_DATA_DIR/native-python"\n'
        'elif [ "$1" = which ] && [ "$2" = python ]; then\n'
        '  test -d "$MISE_DATA_DIR"\n'
        f'  printf "%s\\n" {shlex.quote(str(python))}\n'
        "else exit 66; fi\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def test_install_release_extracts_host_subtree_from_monorepo(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    host = repo / "services" / "host"
    package = host / "src" / "ordivon_host_v2"
    package.mkdir(parents=True)
    (host / ".python-version").write_text("3.15.1\n", encoding="utf-8")
    (host / "mise.toml").write_text('[tools]\npython = "3.15.1"\nuv = "0.13.5"\n', encoding="utf-8")
    (host / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (host / "pyproject.toml").write_text(
        '[project]\nname = "ordivon-host-v2"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (host / "mcp-surface.json").write_text(
        '{"schemaVersion":1,"kind":"ordivon.mcp-tool-surface","service":"ordivon-host-v2",'
        '"packageVersion":"0.1.0","surfaceEpoch":1,"tools":["host.status"],'
        '"contractDigest":"sha256:' + "0" * 64 + '"}\n',
        encoding="utf-8",
    )
    (host / "packaging").mkdir()
    (host / "packaging" / "verify_release.py").write_text(
        "# disposable SDK-check fixture; fake uv supplies this entrypoint\\n",
        encoding="utf-8",
    )
    (package / "__init__.py").write_text('VALUE = "monorepo-host"\n', encoding="utf-8")
    (repo / "README.md").write_text("monorepo root sentinel\n", encoding="utf-8")

    assert _run("git", "init", "-q", str(repo)).returncode == 0
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "fixture")
    commit = _git(repo, "rev-parse", "HEAD")

    fake_uv = tmp_path / "uv"
    _fake_uv(fake_uv)
    prefix = tmp_path / "installed"
    env = os.environ.copy()
    fake_python = tmp_path / "qualified-python"
    fake_python.write_text("#!/bin/sh\nprintf '3.15.1\\n'\n", encoding="utf-8")
    fake_python.chmod(0o755)
    fake_mise = tmp_path / "mise"
    _fake_mise(fake_mise, uv=fake_uv, python=fake_python)
    mise_log = tmp_path / "mise-calls.log"
    env["MISE_BIN"] = str(fake_mise)
    env["MISE_CALL_LOG"] = str(mise_log)
    env["ORDIVON_HOST_V2_PYTHON_INSTALL_DIR"] = str(tmp_path / "python")
    uv_call_log = tmp_path / "uv_calls.log"
    env["ORDIVON_TEST_UV_CALL_LOG"] = str(uv_call_log)
    sdk_log = tmp_path / "native-sdk-checks.log"
    env["ORDIVON_TEST_SDK_CALL_LOG"] = str(sdk_log)

    # Wrong Host source tree fails before files or toolchain side effects.
    expected_tree = _git(repo, "rev-parse", f"{commit}:services/host")
    wrong_tree = "0" * len(expected_tree)
    # Explicitly providing an empty expected ID must not silently opt out.
    empty = _run(str(INSTALL), str(repo), commit, str(prefix), "", env=env)
    assert empty.returncode == 2, empty.stderr
    assert "nonempty lowercase Git object ID" in empty.stderr
    assert not (prefix / "releases").exists()
    reject = _run(str(INSTALL), str(repo), commit, str(prefix), wrong_tree, env=env)
    assert reject.returncode == 2, reject.stderr
    assert "differs from expected reviewed tree" in reject.stderr
    assert not (prefix / "releases").exists()
    assert not uv_call_log.exists()
    assert not mise_log.exists()

    result = _run(str(INSTALL), str(repo), commit, str(prefix), expected_tree, env=env)
    assert result.returncode == 0, result.stderr

    release = prefix / "releases" / commit
    assert (release / ".python-version").read_text(encoding="utf-8") == "3.15.1\n"
    assert (release / "src" / "ordivon_host_v2" / "__init__.py").read_text(
        encoding="utf-8"
    ) == 'VALUE = "monorepo-host"\n'
    assert not (release / "services").exists()
    assert not (release / "README.md").exists()
    assert (prefix / "current").resolve() == release
    calls = uv_call_log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 1
    assert calls[0].startswith("sync --locked ")
    assert "--link-mode copy" in calls[0]
    assert "--no-editable" in calls[0]
    assert sdk_log.read_text(encoding="utf-8").splitlines() == ["native-sdk-contract-checked"]
    assert all(not call.startswith("python ") for call in calls)
    assert mise_log.read_text(encoding="utf-8").splitlines() == [
        "which uv",
        "where python",
        "install python@3.15.1",
        "where python",
        "which python",
    ]
    assert f"installed_release={commit}" in result.stdout
    assert "source_subtree=services/host" in result.stdout

    # A repeated install must accept the original immutable source. But an
    # already-created *different* release directory cannot bypass Git source
    # verification just because its name matches a valid commit.
    replay = _run(str(INSTALL), str(repo), commit, str(prefix), env=env)
    assert replay.returncode == 0, replay.stderr
    # Preparing the exact active release must verify without rebuilding it.
    runner = release / ".venv" / "bin" / "python"
    before_runner = runner.stat()
    before_link = (prefix / "current").lstat()
    before_uv = uv_call_log.read_text(encoding="utf-8").splitlines()
    before_mise = mise_log.read_text(encoding="utf-8").splitlines()
    same_prepare = _run(
        str(INSTALL), str(repo), commit, str(prefix), expected_tree, "--prepare-only", env=env
    )
    assert same_prepare.returncode == 0, same_prepare.stderr
    assert "activation=NOT_PERFORMED" in same_prepare.stdout
    assert runner.stat().st_mtime_ns == before_runner.st_mtime_ns
    assert runner.stat().st_ctime_ns == before_runner.st_ctime_ns
    assert (prefix / "current").lstat().st_ino == before_link.st_ino
    assert uv_call_log.read_text(encoding="utf-8").splitlines()[len(before_uv):][0].startswith(
        "sync --check --locked "
    )
    assert mise_log.read_text(encoding="utf-8").splitlines()[len(before_mise):] == [
        "which uv", "which python"
    ]
    stale = _run(
        str(INSTALL),
        str(repo),
        commit,
        str(prefix),
        env={**env, "ORDIVON_TEST_UV_REJECT_LOCK": "1"},
    )
    assert stale.returncode == 42, stale.stderr
    assert (prefix / "current").resolve() == release

    before_uv = uv_call_log.read_text(encoding="utf-8")
    wrong_uv = _run(
        str(INSTALL), str(repo), commit, str(prefix), env={**env, "ORDIVON_TEST_UV_VERSION": "0.13.6"}
    )
    assert wrong_uv.returncode == 2, wrong_uv.stderr
    assert "release uv differs from mise.toml" in wrong_uv.stderr
    assert uv_call_log.read_text(encoding="utf-8") == before_uv
    assert (prefix / "current").resolve() == release

    fake_python.write_text("#!/bin/sh\nprintf '3.15.2\\n'\n", encoding="utf-8")
    mismatched = _run(str(INSTALL), str(repo), commit, str(prefix), env=env)
    assert mismatched.returncode == 2, mismatched.stderr
    assert "differs from .python-version" in mismatched.stderr
    assert (prefix / "current").resolve() == release
    fake_python.write_text("#!/bin/sh\nprintf '3.15.1\\n'\n", encoding="utf-8")
    _git(repo, "commit", "--allow-empty", "-qm", "same tree, new release generation")
    next_commit = _git(repo, "rev-parse", "HEAD")
    staged_next = prefix / "releases" / next_commit
    # A real candidate preparation qualifies the locked package and exact
    # independently reviewed tree, while leaving the serving pointer intact.
    before_current = (prefix / "current").resolve()
    rejected_sdk = _run(
        str(INSTALL),
        str(repo),
        next_commit,
        str(prefix),
        expected_tree,
        "--prepare-only",
        env={**env, "ORDIVON_TEST_NATIVE_SDK_REJECT": "1"},
    )
    assert rejected_sdk.returncode == 73, rejected_sdk.stderr
    assert (prefix / "current").resolve() == before_current
    refused_activation = _run(
        str(INSTALL), str(repo), next_commit, str(prefix), expected_tree,
        env={**env, "ORDIVON_TEST_NATIVE_SDK_REJECT": "1"},
    )
    assert refused_activation.returncode == 73, refused_activation.stderr
    assert (prefix / "current").resolve() == before_current
    assert not (prefix / "current.next").exists()

    # Different release, same tool generation: no installer or chmod of
    # the shared interpreter generation after its initial creation.
    shared_python = tmp_path / "python" / "native-python"
    shared_before = shared_python.stat()
    install_count = mise_log.read_text(encoding="utf-8").count("install python@")
    staged = _run(
        str(INSTALL), str(repo), next_commit, str(prefix), expected_tree, "--prepare-only", env=env
    )
    assert shared_python.stat().st_ctime_ns == shared_before.st_ctime_ns
    assert mise_log.read_text(encoding="utf-8").count("install python@") == install_count
    assert staged.returncode == 0, staged.stderr
    assert staged_next.is_dir()
    assert (prefix / "current").resolve() == before_current
    assert f"prepared_release={next_commit}" in staged.stdout
    assert f"prepared_host_tree={expected_tree}" in staged.stdout
    assert "activation=NOT_PERFORMED" in staged.stdout
    assert "installed_release=" not in staged.stdout
    assert not (prefix / "current.next").exists()

    # The ordinary path can later activate the same Git-reviewed candidate.
    # Restore the old serving pointer immediately in this disposable fixture
    # so the drift and wrong-tree negative cases retain their original scope.
    prepared_before = (staged_next / ".venv/bin/python").stat()
    before_activation_calls = len(uv_call_log.read_text(encoding="utf-8").splitlines())
    activated = _run(str(INSTALL), str(repo), next_commit, str(prefix), expected_tree, env=env)
    assert activated.returncode == 0, activated.stderr
    activation_calls = uv_call_log.read_text(encoding="utf-8").splitlines()[before_activation_calls:]
    assert len(activation_calls) == 1 and activation_calls[0].startswith("sync --check --locked ")
    prepared_after = (staged_next / ".venv/bin/python").stat()
    assert (prepared_before.st_ino, prepared_before.st_ctime_ns) == (
        prepared_after.st_ino, prepared_after.st_ctime_ns
    )
    assert f"installed_release={next_commit}" in activated.stdout
    assert (prefix / "current").resolve() == staged_next
    reverted = _run(str(INSTALL), str(repo), commit, str(prefix), expected_tree, env=env)
    assert reverted.returncode == 0, reverted.stderr
    assert (prefix / "current").resolve() == before_current

    # Concurrent installers for the same new commit must converge through
    # one materialization and one read-only replay, not rebuild an active venv.
    _git(repo, "commit", "--allow-empty", "-qm", "concurrent release generation")
    concurrent_commit = _git(repo, "rev-parse", "HEAD")
    before_calls = len(uv_call_log.read_text(encoding="utf-8").splitlines())
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [
            pool.submit(_run, str(INSTALL), str(repo), concurrent_commit, str(prefix), expected_tree, env=env)
            for _ in range(2)
        ]
        outcomes = [future.result(timeout=30) for future in pending]
    assert all(result.returncode == 0 for result in outcomes), [result.stderr for result in outcomes]
    calls = uv_call_log.read_text(encoding="utf-8").splitlines()[before_calls:]
    assert len(calls) == 2
    assert sum(call.startswith("sync --locked ") for call in calls) == 1
    assert sum(call.startswith("sync --check --locked ") for call in calls) == 1
    assert (prefix / "current").resolve() == prefix / "releases" / concurrent_commit
    assert not (prefix / "current.next").exists()
    # Restore the original fixture pointer through the same native installer.
    restored = _run(str(INSTALL), str(repo), commit, str(prefix), expected_tree, env=env)
    assert restored.returncode == 0, restored.stderr

    # Unsupported bypass forms never run the installer body.
    call_log_before = uv_call_log.read_text(encoding="utf-8")
    for invalid in ("--force", "--skip-preflight", "--activate-prepared", "garbage"):
        denied = _run(
            str(INSTALL), str(repo), next_commit, str(prefix), expected_tree, invalid, env=env
        )
        assert denied.returncode == 2, denied.stderr
        assert (prefix / "current").resolve() == before_current
        assert uv_call_log.read_text(encoding="utf-8") == call_log_before

    # Pre-staging may never silently omit the independently pinned Git tree.
    denied_unpinned = _run(
        str(INSTALL), str(repo), next_commit, str(prefix), "--prepare-only", env=env
    )
    assert denied_unpinned.returncode == 2
    assert (prefix / "current").resolve() == before_current

    # Even an already-prepared release must be reverified against Git before
    # activation, including a tampered lockfile.
    (staged_next / "uv.lock").write_text("modified after creation\n", encoding="utf-8")
    uv_before = uv_call_log.read_text(encoding="utf-8")
    blocked = _run(str(INSTALL), str(repo), next_commit, str(prefix), env=env)
    assert blocked.returncode == 2, blocked.stderr
    assert "release source drift" in blocked.stderr
    assert (prefix / "current").resolve() == release
    assert uv_call_log.read_text(encoding="utf-8") == uv_before

    shutil.copyfile(release / "uv.lock", staged_next / "uv.lock")
    # Native import precedence allows an untracked package to shadow a
    # tracked Python file while all original Git blob checks remain green.
    shadow = staged_next / "src" / "ordivon_host_v2" / "__init__"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("SHADOW = True\n", encoding="utf-8")
    blocked_extra = _run(
        str(INSTALL), str(repo), next_commit, str(prefix), expected_tree, "--prepare-only", env=env
    )
    assert blocked_extra.returncode == 2, blocked_extra.stderr
    assert "unexpected release entry" in blocked_extra.stderr
    assert uv_call_log.read_text(encoding="utf-8") == uv_before
    shutil.rmtree(shadow)

    # An unchanged tracked leaf under a redirected parent is not the original
    # physical source carrier.
    parent = staged_next / "src" / "ordivon_host_v2"
    external = tmp_path / "redirected-source"
    parent.rename(external)
    parent.symlink_to(external, target_is_directory=True)
    redirected = _run(
        str(INSTALL), str(repo), next_commit, str(prefix), expected_tree, "--prepare-only", env=env
    )
    assert redirected.returncode == 2, redirected.stderr
    assert "not a real directory" in redirected.stderr
    assert uv_call_log.read_text(encoding="utf-8") == uv_before
    parent.unlink()
    external.rename(parent)

    cache = parent / "__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-315.pyc").write_bytes(b"generated fixture")
    valid_cache = _run(
        str(INSTALL), str(repo), next_commit, str(prefix), expected_tree, "--prepare-only", env=env
    )
    assert valid_cache.returncode == 0, valid_cache.stderr
    uv_before = uv_call_log.read_text(encoding="utf-8")
    (cache / "untracked.py").write_text("SHADOW = True", encoding="utf-8")
    invalid_cache = _run(
        str(INSTALL), str(repo), next_commit, str(prefix), expected_tree, "--prepare-only", env=env
    )
    assert invalid_cache.returncode == 2, invalid_cache.stderr
    assert "unexpected cache filename" in invalid_cache.stderr
    assert uv_call_log.read_text(encoding="utf-8") == uv_before
    shutil.rmtree(cache)
    assert (prefix / "current").resolve() == before_current

    # Git executable bits also belong to the immutable source contract.
    shutil.copyfile(release / "uv.lock", staged_next / "uv.lock")
    executable_drift = staged_next / "src" / "ordivon_host_v2" / "__init__.py"
    executable_drift.chmod(0o755)
    blocked_mode = _run(str(INSTALL), str(repo), next_commit, str(prefix), env=env)
    assert blocked_mode.returncode == 2, blocked_mode.stderr
    assert "release source drift" in blocked_mode.stderr
    assert (prefix / "current").resolve() == release
    assert uv_call_log.read_text(encoding="utf-8") == uv_before

    # Valid different Git commit with a different Host tree is also rejected
    # before any uv/mise or current-release pointer mutation.
    (package / "__init__.py").write_text("VALUE = 'wrong adjacent PR'\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "different host tree after reviewed release")
    wrong_commit = _git(repo, "rev-parse", "HEAD")
    blocked_tree = _run(str(INSTALL), str(repo), wrong_commit, str(prefix), expected_tree, env=env)
    assert blocked_tree.returncode == 2, blocked_tree.stderr
    assert "differs from expected reviewed tree" in blocked_tree.stderr
    assert not (prefix / "releases" / wrong_commit).exists()
    assert (prefix / "current").resolve() == release
    assert uv_call_log.read_text(encoding="utf-8") == uv_before


def test_install_release_rejects_standalone_repository_layout(tmp_path: Path) -> None:
    repo = tmp_path / "standalone"
    package = repo / "src" / "ordivon_host_v2"
    package.mkdir(parents=True)
    (repo / ".python-version").write_text("3.14.7\n", encoding="utf-8")
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "ordivon-host-v2"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (package / "__init__.py").write_text('VALUE = "standalone-host"\n', encoding="utf-8")

    assert _run("git", "init", "-q", str(repo)).returncode == 0
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "fixture")
    commit = _git(repo, "rev-parse", "HEAD")

    fake_uv = tmp_path / "uv"
    _fake_uv(fake_uv)
    prefix = tmp_path / "installed"
    env = os.environ.copy()
    env["ORDIVON_HOST_V2_RELEASE_UV"] = str(fake_uv)
    env["ORDIVON_HOST_V2_PYTHON_INSTALL_DIR"] = str(tmp_path / "python")

    result = _run(str(INSTALL), str(repo), commit, str(prefix), env=env)
    assert result.returncode == 2
    assert "release source must contain services/host/pyproject.toml" in result.stderr
    assert not (prefix / "current").exists()
