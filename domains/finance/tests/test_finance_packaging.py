"""Exercise the real archive commands without running any deployment steps."""

import json
import os
import runpy
import shutil
import subprocess
import sys
import tomllib
import venv
from pathlib import Path

import pytest

from ordivon_capital.applications import research_lab, research_release

DOMAIN = Path(__file__).resolve().parents[1]
CONFIG = Path("platform/network/consumers/finance/config/")
UNITS = Path("platform/network/consumers/finance/systemd/")
TASKFILE = Path("platform/network/consumers/finance/Taskfile.yml")
READY = Path("platform/network/consumers/finance/ready.sh")
CLASSIFIER = Path("platform/network/scripts/native-sourcecut.py")
TOOLS = Path("platform/network/mise.toml")
EGRESS = CONFIG / "egress.json"
CATALOG = "ordivon-capital-binance-catalog"


@pytest.fixture(scope="module")
def source_tree(tmp_path_factory):
    repo = tmp_path_factory.mktemp("finance-source")
    source = repo / "domains/finance"
    for directory in (CONFIG, UNITS):
        shutil.copytree(DOMAIN.parents[1] / directory, repo / directory)
    (repo / TASKFILE.parent / "README.md").write_text("not an installed input")
    for path in (TASKFILE, READY, CLASSIFIER, TOOLS):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DOMAIN.parents[1] / path, repo / path)
    for directory in ("src", "scripts", "tools", "infra/systemd", "config/equity_perp_paper"):
        shutil.copytree(
            DOMAIN / directory,
            source / directory,
            ignore=shutil.ignore_patterns("__pycache__", ".venv", "node_modules", "target"),
        )
    for file in ("uv.lock", "pyproject.toml", "config/network_v2_public_data.json"):
        shutil.copyfile(DOMAIN / file, source / file)
    (source / "contracts").mkdir()
    (source / "contracts/example.json").write_text("{}")

    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, env={"PATH": "/usr/bin:/bin"}
        ).strip()

    git("init", "-q", "--object-format=sha1")
    git("add", "-f", ".")
    return repo, git("write-tree")


def stub_mise(repo, folder):
    # Simulate the installer tool resolver only; no host install/network access in CI.
    version = tomllib.loads((repo / TOOLS).read_text())["tools"]["task"]
    tool = folder / "task"
    tool.write_text(
        "#!/bin/sh\nset -eu\n"
        f'if [ "$1" = --version ]; then echo {version}; exit; fi\n'
        "test -r scripts/native-sourcecut.py\n"
        "test -r consumers/finance/Taskfile.yml\n"
        "echo MATCH\n"
    )
    tool.chmod(0o755)
    meta = json.dumps(
        dict(
            backend="aqua:go-task/task",
            config_source=dict(type="mise.toml", path=str(repo / TOOLS)),
            active_versions=[version],
            installed_versions=[version],
        )
    )
    mise = folder / "mise"
    mise.write_text(
        "#!/bin/sh\nset -eu\n"
        'test "$MISE_OFFLINE:$MISE_AUTO_INSTALL" = 1:0\n'
        'case "$1" in\n'
        f"tool) echo '{meta}';;\n"
        f"which) echo '{tool}';;\n"
        f"where) echo '{folder}';;\n"
        "*) exit 1;;\nesac\n"
    )
    mise.chmod(0o755)
    return tool


@pytest.mark.parametrize(
    "installer,unit,end",
    [
        ("finance-agent", "ordivon-capital-usdm-observe.service", "chmod 0755"),
        ("binance-catalog-worker", CATALOG + ".service", "uv venv"),
        ("equity-perp-paper", "ordivon-capital-equity-perp-paper@.service", "runtime="),
    ],
)
def test_archive_release_layout(source_tree, tmp_path, monkeypatch, installer, unit, end):
    repo, revision = source_tree
    script = (DOMAIN / "scripts" / ("install-" + installer)).read_text()
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    # Only extract the staging block. Never execute service, credential or environment setup.
    block = script[script.index("    git -C ") :]
    block = block[: block.index("\n    " + end)]
    assert " archive " in block and "/etc/" not in block and "/opt/" not in block
    stage = tmp_path / revision
    release = stage if installer == "finance-agent" else stage / "release"
    release.mkdir(parents=True)
    if installer == "finance-agent":
        tool = stub_mise(repo, tmp_path)
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", f"units=({CATALOG}.service {CATALOG}.timer)\n" + block],
        cwd=repo,
        env=dict(
            PATH=f"{tmp_path}:/usr/bin:/bin",
            root=str(repo),
            repo=str(repo),
            rev=revision,
            commit=revision,
            stage=str(stage),
            unit=unit,
        ),
        check=True,
    )
    domain = release / "domains/capital"
    assert not (release / "domains/finance").exists()
    assert (domain / "infra/systemd" / unit).is_file()
    if installer == "finance-agent":
        monkeypatch.setattr(research_release, "RELEASES", tmp_path)
        spec = dict(revision=revision, contract=research_lab.contract())
        assert research_release.frozen_root(spec) == domain
        assert (domain / "scripts/run-finance-agent-mcp").is_file()
        files = [CLASSIFIER, READY, TASKFILE]
        for directory in (CONFIG, UNITS):
            files.extend(f.relative_to(repo) for f in (repo / directory).rglob("*") if f.is_file())
        for path in files:
            assert (release / path).read_bytes() == (repo / path).read_bytes()
        assert not (release / TASKFILE.parent / "README.md").exists()
        assert not (release / TOOLS).exists()
        binding = runpy.run_path(str(domain / "scripts/check-network-v2-public-data"))
        monkeypatch.setenv("PATH", "/usr/bin:/bin")
        check, net = binding["require_owner_match"], binding["NETWORK"]
        check(net)
        tool.write_text("#!/bin/sh\necho MATCH\n")
        with pytest.raises(RuntimeError, match="Task executable changed"):
            check(net)
        tool.unlink()
        with pytest.raises(RuntimeError, match="Task executable unavailable"):
            check(net)
        (domain / "uv.lock").write_bytes(b"changed")
        with pytest.raises(ValueError, match="FROZEN_SOURCE_CHANGED"):
            research_release.frozen_root(spec)
    elif installer == "binance-catalog-worker":
        assert "$commit:domains/finance/config/private_reality_policy.json" in script
        assert (domain / "infra/systemd/binance-catalog-requirements.lock").is_file()
        assert (domain / "tools/finance_catalog_refresh.py").is_file()
        assert not (domain / "src").exists()
        assert not (release / CLASSIFIER).exists()
    else:
        assert "$commit:domains/finance/config/equity_perp_paper/$symbol.json" in script
        assert (domain / "config/equity_perp_paper/QQQUSDT.json").is_file()
        assert (domain / "tools/nautilus_rc9/equity_perp_paper_service.py").is_file()
    if installer == "equity-perp-paper":
        assert not (release / EGRESS).exists()
    else:
        assert (release / EGRESS).read_bytes() == (DOMAIN.parents[1] / EGRESS).read_bytes()


@pytest.mark.parametrize("carrier", ["locked", "explicit", "missing-dsn", "failure"])
def test_paper_fault_task_consumes_one_native_carrier(tmp_path, carrier):
    """Execute the existing task body; never start a service or access a real database."""
    from ordivon_capital.research.perp_experiment import UNIVERSE

    assert UNIVERSE
    (tmp_path / "src").symlink_to(DOMAIN / "src", target_is_directory=True)
    scripts = tmp_path / "tools/nautilus_rc9"
    scripts.mkdir(parents=True)
    record = tmp_path / "calls.jsonl"
    uv_log = tmp_path / "uv.jsonl"
    # The actual child protocol is exercised, replacing only the physical test
    # fixture with a recorder; the real nonlive consumers are qualified separately.
    (scripts / "equity_perp_paper_faults.py").write_text(
        """import json, os, sys
with open(os.environ["PAPER_CALL_LOG"], "a") as log:
    log.write(json.dumps([sys.argv[1:], sys.executable, os.environ["PAPER_TEST_DSN"]]) + "\\n")
if os.environ.get("PAPER_FAIL") == "1":
    raise SystemExit(73)
"""
    )
    uv = tmp_path / "uv"
    uv.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        'with open(os.environ["PAPER_UV_LOG"], "a") as log:\n'
        '    log.write(json.dumps(sys.argv[1:]) + "\\n")\n'
        'assert sys.argv[1:] == ["run", "--isolated", "--locked", "--no-default-groups", '
        '"--group", "nonlive", "python", "-"]\n'
        'os.execv(os.environ["PAPER_TEST_PYTHON"], [os.environ["PAPER_TEST_PYTHON"], "-"])\n'
    )
    uv.chmod(0o755)
    env = dict(
        PATH=f"{tmp_path}:{os.environ['PATH']}",
        PAPER_CALL_LOG=str(record),
        PAPER_UV_LOG=str(uv_log),
        PAPER_TEST_PYTHON=sys.executable,
    )
    if carrier != "missing-dsn":
        env["PAPER_TEST_DSN"] = "dbname=synthetic_fixture"
    if carrier == "explicit":
        env["ORDIVON_FINANCE_PAPER_PYTHON"] = sys.executable
    if carrier == "failure":
        env["PAPER_FAIL"] = "1"
    task = tomllib.loads((DOMAIN / "mise.toml").read_text())["tasks"][
        "finance:paper:perpetual:faults"
    ]["run"]
    result = subprocess.run(
        ["bash", "-c", task], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30
    )
    if carrier == "missing-dsn":
        assert result.returncode != 0 and "PAPER_TEST_DSN" in result.stderr
        assert not uv_log.exists() and not record.exists()
        return
    assert result.returncode == (73 if carrier == "failure" else 0), result.stderr
    assert uv_log.exists() == (carrier != "explicit")
    if uv_log.exists():
        assert len(uv_log.read_text().splitlines()) == 1
    rows = [json.loads(line) for line in record.read_text().splitlines()]
    expected = UNIVERSE[:1] if carrier == "failure" else UNIVERSE
    assert [row[0] for row in rows] == [
        ["--config", f"config/equity_perp_paper/{symbol}.json"] for symbol in expected
    ]
    assert all(Path(row[1]).resolve() == Path(sys.executable).resolve() for row in rows)
    assert all(row[2] == "dbname=synthetic_fixture" for row in rows)

@pytest.mark.parametrize(
    "fault",
    [
        "none", "inactive", "probe", "restart", "occupied", "sync", "unhealthy", "replay",
        "active-paper", "armed-opportunities", "state-error", "no-previous",
        "stage", "stage-no-core", "stage-no-sdk", "stage-damaged", "stage-dangling",
    ],
)
def test_observation_upgrade_preserves_operator_choices(source_tree, tmp_path, fault):
    """Real Git, shell and link switch; isolate the filesystem, SDK, PG and manager."""
    repo = shutil.copytree(source_tree[0], tmp_path / "repo")
    source = repo / "domains/finance"
    (source / ".venv/bin").mkdir(parents=True)
    (source / ".venv/bin/python").symlink_to("/usr/bin/python3")
    prefix = tmp_path / "opt/ordivon/capital-agent"
    units = tmp_path / "etc/systemd/system"
    old = prefix / "releases" / ("a" * 40)
    (old / "domains/capital").mkdir(parents=True)
    current = prefix / "current"
    if fault != "no-previous":
        current.symlink_to(old)
    units.mkdir(parents=True)
    for path in (source / "infra/systemd").glob("ordivon-capital-*.service"):
        shutil.copy(path, units)
    for file in ("usdm/observer.conf", "usdm/reader.conf", "paper/public-binding.json"):
        path = tmp_path / ("etc/ordivon-capital-" + file)
        path.parent.mkdir(exist_ok=True)
        path.touch()
    lab = tmp_path / "etc/ordivon-capital-research/lab.conf"
    lab.parent.mkdir()
    lab.write_text('echo LAB_READ >> "$TRACE"\n')
    tools = tmp_path / "bin"
    tools.mkdir()
    stub_mise(repo, tools)
    trace = tmp_path / "calls"
    trace.touch()
    env = dict(
        PATH=f"{tools}:/usr/bin:/bin",
        HOME=str(tmp_path),
        TRACE=str(trace),
        ORDIVON_FINANCE_CORE_CACHE=str(tmp_path / "cp315"),
        ORDIVON_FINANCE_SDK_CACHE=str(tmp_path / "cp314"),
        FAULT=fault,
        GIT_CONFIG_NOSYSTEM="1",
    )

    def stub(name, body):
        path = tools / name
        path.write_text('#!/bin/bash\nset -eu\necho "' + name + ' $*" >> "$TRACE"\n' + body)
        path.chmod(0o755)

    stub("python", """
if [[ ${!#} = --status ]]; then
    [[ $FAULT != probe && $PSYCOPG_IMPL = binary && -z $ORDIVON_CAPITAL_USDM_PG_DSN ]] || exit 42
    echo '{"phase":"UNCONFIGURED"}'
    exit 2
fi
""")
    stub("uv", """
[[ $* = *--no-python-downloads* ]] || exit 50
if [[ $FAULT = stage* || $* = *--check* ]]; then
    [[ $* = *--offline* ]] || exit 54
else
    [[ $* != *--offline* ]] || exit 55
fi
if [[ $1 = sync ]]; then
    [[ $* = *"--cache-dir $ORDIVON_FINANCE_CORE_CACHE"* && $* = *--locked* ]] || exit 51
    [[ $FAULT != sync && $FAULT != stage-no-core ]] || exit 39
    if [[ $* = *--check* ]]; then exit; fi
    mkdir -p .venv/bin
    ln -sf "$(command -v python)" .venv/bin/python
elif [[ $1 = pip && $2 = sync ]]; then
    [[ $* = *"--cache-dir $ORDIVON_FINANCE_SDK_CACHE"* && $* = *--require-hashes* ]] || exit 52
    [[ $FAULT != stage-no-sdk ]] || exit 40
    if [[ $* = *--check* ]]; then exit; fi
    mkdir -p .venv/observer-pg/{psycopg,psycopg_binary}
    touch .venv/observer-pg/{psycopg,psycopg_binary}/__init__.py
else
    exit 53
fi
""")
    stub("systemd-analyze", "exit 0\n")
    stub("systemctl", """
case "$1" in
    show)
        case "$2" in
            *opportunities*|*research-paper*)
                [[ $FAULT != state-error ]] || exit 1
                echo LoadState=loaded
                state=inactive
                enabled=disabled
                if [[ $2 = *research-paper.service ]]; then
                    enabled=static
                    if [[ $FAULT = active-paper ]]; then state=active; fi
                elif [[ $FAULT = armed-opportunities && $2 = *opportunities.timer ]]; then
                    enabled=enabled
                fi
                echo ActiveState="$state"
                echo UnitFileState="$enabled"
                exit 0 ;;
        esac
        if [[ $FAULT = inactive && $2 = *usdm-observe* ]]; then
            echo inactive
        else
            echo active
        fi ;;
    is-active)
        state=active
        if [[ $* = *opportunities* || $* = *research-paper* ||
               ($FAULT = inactive && $* = *usdm-observe*) ]]; then state=inactive; fi
        if [[ $FAULT = unhealthy && $1 = is-active && $* = *tape* && ! -e "$TRACE.once" ]]; then
            touch "$TRACE.once"; exit 3
        fi
        [[ $state = active ]] ;;
    try-restart)
        if [[ $FAULT = restart && $* = *usdm-observe* && ! -e "$TRACE.once" ]]; then
            touch "$TRACE.once"; exit 41
        fi ;;
esac
""")
    git = ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    config = Path("domains/finance/config/capability_dependencies.json")
    (repo / config).write_text(json.dumps({
        "capabilities": {"binanceUsdmFutures": {"interpreter": str(tools / "python")}}
    }))
    subprocess.run([*git, "add", str(config)], env=env, cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "fixture"], env=env, cwd=repo, check=True)
    rev = subprocess.check_output([*git, "rev-parse", "HEAD"], env=env, cwd=repo, text=True).strip()
    candidate = prefix / "releases" / rev
    if fault == "stage-dangling":
        current.unlink()
        current.symlink_to(candidate.relative_to(prefix))
    if current.is_symlink():
        pointer = (current.lstat().st_ino, current.readlink())
    if fault == "occupied":
        (candidate / "domains/capital").mkdir(parents=True)
        (candidate / "domains/capital/REVISION").write_text("other\n")
    script = source / "scripts/install-finance-agent"
    # Only relocate absolute filesystem roots in the disposable Git copy.
    script.write_text(script.read_text().replace("/opt/", f"{tmp_path}/opt/").replace(
        "/etc/", f"{tmp_path}/etc/"
    ))
    stage_only = fault.startswith("stage")
    command = ["bash", str(script)] + (["--stage"] if stage_only else [])
    result = subprocess.run(
        command, cwd=repo, env=env, text=True, capture_output=True, timeout=30
    )
    calls = trace.read_text().splitlines()
    assert not any("LAB_READ" in c or " -m " in c for c in calls), calls
    changes = [c for c in calls if c.startswith("systemctl ") and
               not c.startswith(("systemctl show ", "systemctl is-active "))]
    tape = "systemctl try-restart ordivon-capital-tape.service"
    observer = "systemctl try-restart ordivon-capital-usdm-observe.service"
    if stage_only:
        assert not any(c.startswith(("systemctl ", "systemd-analyze ")) for c in calls)
        assert (current.lstat().st_ino, current.readlink()) == pointer
        if fault == "stage-dangling":
            assert result.returncode != 0 and "current" in result.stderr
            assert not candidate.exists() and not current.exists() and not calls
            return
        assert current.resolve() == old and not list(prefix.glob("new-*"))
        if fault in {"stage-no-core", "stage-no-sdk"}:
            assert result.returncode == (39 if fault == "stage-no-core" else 40)
            assert not candidate.exists()
            return
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == f"STAGED {rev}"
        installed = candidate / "domains/capital"
        pg = installed / ".venv/observer-pg/psycopg_binary/__init__.py"
        assert pg.is_file()
        trace.write_text("")
        if fault == "stage-damaged":
            pg.unlink()
            # A damaged occupied release must not fall back to a host cache or be repaired.
            command = ["bash", str(script)]
        replay = subprocess.run(command, cwd=repo, env=env, timeout=30)
        assert (replay.returncode == 0) is (fault == "stage")
        assert pg.exists() is (fault == "stage")
        assert (current.lstat().st_ino, current.readlink()) == pointer
        calls = trace.read_text().splitlines()
        assert sum(c.startswith("uv ") and " --check" in c for c in calls) == 2
        assert not any(c.startswith(("systemctl ", "systemd-analyze ", "LAB_READ", "uv run")) for c in calls)
    elif fault in {"none", "inactive", "replay"}:
        assert result.returncode == 0, result.stderr
        assert current.resolve() == candidate
        assert changes == ([tape] if fault == "inactive" else [tape, observer])
        assert (candidate / "domains/capital/REVISION").read_text().strip() == rev
        if fault == "replay":
            trace.write_text("")
            subprocess.run(["bash", str(script)], cwd=repo, env=env, check=True, timeout=30)
            assert " --check" in trace.read_text()
            assert "try-restart" not in trace.read_text()
            assert "LAB_READ" not in trace.read_text()
        entry = candidate / "domains/capital/scripts/check-network-v2-public-data"
        binding = runpy.run_path(str(entry))
        binding["require_owner_match"](binding["NETWORK"])
    else:
        assert result.returncode != 0
        if fault == "no-previous":
            assert not current.is_symlink()
            assert "previous" in result.stderr
        else:
            assert current.resolve() == old
        if fault in {"active-paper", "armed-opportunities", "state-error"}:
            assert "Paper" in result.stderr
            assert not candidate.exists()
        if fault in {"sync", "probe"}:
            assert not candidate.exists()
            assert not any(c.startswith("systemctl ") for c in calls)
        if fault == "unhealthy":
            assert changes == [tape, tape]
        elif fault == "restart":
            assert changes[:2] == [tape, observer]
            assert tape in changes[2:]
        else:
            assert not changes
        if fault == "occupied":
            assert (candidate / "domains/capital/REVISION").read_text() == "other\n"
            assert not any(c.startswith("uv ") for c in calls)
    assert not list(prefix.glob("new-*"))


@pytest.mark.parametrize("matches", [True, False])
def test_equity_paper_installer_reads_exact_native_lock(source_tree, tmp_path, matches):
    """Exercise only the version guard, with real Git and isolated package metadata."""
    repo, revision = source_tree
    lock = tomllib.loads((DOMAIN / "uv.lock").read_text())
    expected, = [
        row["version"] for row in lock["package"] if row["name"] == "nautilus-trader"
    ]
    runtime = tmp_path / "runtime"
    venv.EnvBuilder(with_pip=False, symlinks=True).create(runtime)
    python = runtime / "bin/python"
    purelib = Path(subprocess.check_output(
        [str(python), "-I", "-c", 'import sysconfig; print(sysconfig.get_paths()["purelib"])'],
        text=True,
    ).strip())
    observed = expected if matches else "0.0.0"
    metadata = purelib / f"nautilus_trader-{observed}.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: nautilus-trader\nVersion: {observed}\n"
    )
    installer = (DOMAIN / "scripts/install-equity-perp-paper").read_text()
    start = installer.index('    git -C "$repo" show "$commit:domains/finance/uv.lock"')
    end = installer.index('\n    ln -s "$runtime"', start)
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", installer[start:end]],
        env=dict(PATH=os.environ["PATH"], repo=str(repo), commit=revision, runtime=str(runtime)),
        text=True, capture_output=True, timeout=15,
    )
    assert (result.returncode == 0) is matches, result.stderr
    if not matches:
        assert "differs from the exact source lock" in result.stderr


def test_observer_overlay_tracks_locked_pg_versions():
    core = tomllib.loads((DOMAIN / "uv.lock").read_text())
    locked = {row["name"]: row["version"] for row in core["package"]}
    requirements = (DOMAIN / "scripts/usdm-observer-cp314.lock").read_text().splitlines()
    assert {line.split()[0] for line in requirements if line and not line.startswith("#")} == {
        f"{name}=={locked[name]}" for name in ("psycopg", "psycopg-binary")
    }
